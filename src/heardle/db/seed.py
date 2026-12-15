"""Load exported decks into PostgreSQL."""

import json
from collections.abc import Set
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.rows import tuple_row

from heardle.db import repo
from heardle.models import Song


def load_seed_if_empty(conn: Connection[Any], path: Path) -> bool:
    """Load and freeze a seed deck, leaving any caller transaction open.

    Return False if songs or decks already exist. File, validation and database
    errors propagate to the caller after rolling back any seed changes.
    """
    with repo._atomic_unit(conn):
        _lock(conn)
        with conn.cursor(row_factory=tuple_row) as cur:
            cur.execute("SELECT EXISTS (SELECT 1 FROM songs) OR EXISTS (SELECT 1 FROM decks)")
            if cur.fetchone() == (True,):
                return False
        _store(conn, *_read(path))
    return True


def load_seed(conn: Connection[Any], path: Path) -> tuple[str, int]:
    """Add an exported deck to a database that may hold others, and freeze it.

    Return the deck's name and number of songs. An unfrozen deck with the same name is
    replaced. Raise ``FrozenDeckError`` if that deck is frozen, and ``FrozenSongError``
    if the file would change a song of any frozen deck. Errors leave the database as it
    was; any caller transaction stays open.
    """
    name, songs = _read(path)
    with repo._atomic_unit(conn):
        _lock(conn)
        if repo.is_frozen(conn, name):
            raise repo.FrozenDeckError(f"Deck {name!r} is frozen and cannot be modified")
        protected = _songs_in_frozen_decks(conn, songs)
        _store(conn, name, songs, skip=protected)
    return name, len(songs)


def _lock(conn: Connection[Any]) -> None:
    """Serialize loaders and block writes between a check and the load."""
    conn.execute("LOCK TABLE songs, decks IN SHARE ROW EXCLUSIVE MODE")


def _read(path: Path) -> tuple[str, list[Song]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Seed must be a JSON object")
    name = payload.get("deck")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Seed deck must be a non-blank string")
    entries = payload.get("songs")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Seed songs must be a non-empty list")

    songs = [Song.model_validate(entry) for entry in entries]
    repo._validate_track_ids([song.track_id for song in songs])
    return name, songs


def _songs_in_frozen_decks(conn: Connection[Any], songs: list[Song]) -> set[int]:
    """Return which of ``songs`` belong to a frozen deck, checking that none would change.

    Freezing protects a deck's membership and order, but its songs are shared rows.
    """
    by_id = {song.track_id: song for song in songs}
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute(
            """
            SELECT DISTINCT d.name
            FROM decks AS d
            JOIN deck_songs AS ds ON ds.deck_id = d.id
            WHERE d.frozen AND ds.track_id = ANY(%s::bigint[])
            ORDER BY d.name
            """,
            (list(by_id),),
        )
        decks = [row[0] for row in cur.fetchall()]

    shared: set[int] = set()
    changed: list[str] = []
    for deck in decks:
        for stored in repo.get_deck(conn, deck):
            if (new := by_id.get(stored.track_id)) is None:
                continue
            shared.add(stored.track_id)
            if new != stored:
                changed.append(f"{stored.track_id} ({stored.track_name!r}) in deck {deck!r}")
    if changed:
        raise repo.FrozenSongError(
            f"The file has different data for songs in frozen decks: {', '.join(changed)}"
        )
    return shared


def _store(
    conn: Connection[Any], name: str, songs: list[Song], skip: Set[int] = frozenset()
) -> None:
    for song in songs:
        if song.track_id not in skip:
            repo.upsert_song(conn, song)
    repo.create_or_replace_deck(conn, name, "seed", [song.track_id for song in songs])
    repo.freeze_deck(conn, name)
