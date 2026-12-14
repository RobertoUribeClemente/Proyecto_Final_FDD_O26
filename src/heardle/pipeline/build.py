"""Build a PostgreSQL deck from Apple lookup metadata."""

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
from heardle.text import normalize

logger = logging.getLogger(__name__)


def validate_curated_track_ids(value: object) -> list[int]:
    """Validate the input without changing its order or removing repeated IDs."""
    if not isinstance(value, list) or not value:
        raise ValueError("Curated track IDs must be a non-empty JSON array")

    track_ids: list[int] = []
    for position, track_id in enumerate(value, start=1):
        if type(track_id) is not int or not 0 < track_id < 2**63:
            raise ValueError(f"Track ID at position {position} must be a positive BIGINT integer")
        track_ids.append(track_id)
    return track_ids


def build_deck(
    name: str,
    client: AppleClient,
    store: RawStore,
    conn: Connection[Any],
    *,
    track_ids: list[int] | None = None,
) -> int:
    """Build a deck using a RawStore configured for this ingestion run.

    Commit the database changes together, or use a savepoint if the caller
    already has a transaction. Raw responses survive database rollback.
    Use the most-played chart when no curated track IDs are supplied.
    """
    curated = track_ids is not None
    if track_ids is not None:
        track_ids = validate_curated_track_ids(track_ids)

    with conn.transaction():
        if repo.is_frozen(conn, name):
            raise repo.FrozenDeckError(f"Deck {name!r} is frozen and cannot be modified")

    run_date = datetime.now(UTC).date()
    if track_ids is None:
        try:
            chart = client.fetch_chart_with_raw()
        except AppleResponseError as exc:
            if exc.raw is not None:
                store.save("chart", exc.raw, run_date)
            raise
        store.save("chart", chart.raw, run_date)
        track_ids = [item.id for item in chart.items]
        source = "apple-most-played"
    else:
        store.save(
            "curated-input",
            {"deck": name, "country": client.country, "track_ids": track_ids},
            run_date,
        )
        source = "apple-curated"

    songs: list[Song] = []
    ids_by_artist_title: dict[tuple[str, str], int] = {}
    for track_id in dict.fromkeys(track_ids):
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
        if curated:
            artist_title = (normalize(song.artist_name), normalize(song.answer_title))
            existing_id = ids_by_artist_title.get(artist_title)
            if existing_id is not None:
                logger.warning(
                    "Skipping track %d: same artist and title as track %d", track_id, existing_id
                )
                continue
            ids_by_artist_title[artist_title] = track_id
        songs.append(song)

    if not songs:
        raise ValueError(f"Cannot build deck {name!r}: no valid songs remain after validation")

    with conn.transaction():
        for song in songs:
            repo.upsert_song(conn, song)
        repo.create_or_replace_deck(conn, name, source, [song.track_id for song in songs])

    return len(songs)
