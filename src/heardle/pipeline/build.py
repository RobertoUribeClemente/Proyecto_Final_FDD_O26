"""Build a PostgreSQL deck from Apple's chart and lookup metadata."""

import logging
from datetime import UTC, datetime
from typing import Any

from psycopg import Connection
from pydantic import ValidationError

from heardle.apple.client import AppleClient, AppleResponseError
from heardle.db import repo
from heardle.models import Song
from heardle.pipeline.clean import aliases, clean_title
from heardle.pipeline.raw_store import RawStore

logger = logging.getLogger(__name__)


def build_deck(name: str, client: AppleClient, store: RawStore, conn: Connection[Any]) -> int:
    """Build a deck using a RawStore configured for this ingestion run.

    Commit the database changes together, or use a savepoint if the caller
    already has a transaction. Raw responses survive database rollback.
    """
    with conn.transaction():
        if repo.is_frozen(conn, name):
            raise repo.FrozenDeckError(f"Deck {name!r} is frozen and cannot be modified")

    run_date = datetime.now(UTC).date()
    try:
        chart = client.fetch_chart_with_raw()
    except AppleResponseError as exc:
        if exc.raw is not None:
            store.save("chart", exc.raw, run_date)
        raise
    store.save("chart", chart.raw, run_date)

    songs: list[Song] = []
    for track_id in dict.fromkeys(item.id for item in chart.items):
        raw_name = f"lookup-{track_id}"
        try:
            lookup = client.lookup_with_raw(track_id)
        except AppleResponseError as exc:
            if exc.raw is None:
                raise
            store.save(raw_name, exc.raw, run_date)
            logger.warning("Skipping track %d: %s", track_id, exc)
            continue

        store.save(raw_name, lookup.raw, run_date)
        if lookup.result is None:
            logger.warning("Skipping track %d: empty lookup result", track_id)
            continue

        title = lookup.result.get("trackName")
        if not isinstance(title, str):
            logger.warning("Skipping track %d: missing or invalid trackName", track_id)
            continue
        try:
            song = Song.from_lookup(lookup.result, clean_title(title), aliases(title))
        except ValidationError as exc:
            fields = ", ".join(str(error["loc"][0]) for error in exc.errors())
            logger.warning("Skipping track %d: invalid song fields (%s)", track_id, fields)
            continue
        if song.track_id != track_id:
            logger.warning("Skipping track %d: lookup returned track %d", track_id, song.track_id)
            continue
        songs.append(song)

    if not songs:
        raise ValueError(f"Cannot build deck {name!r}: no valid songs remain after validation")

    with conn.transaction():
        for song in songs:
            repo.upsert_song(conn, song)
        repo.create_or_replace_deck(
            conn, name, "apple-most-played", [song.track_id for song in songs]
        )

    return len(songs)
