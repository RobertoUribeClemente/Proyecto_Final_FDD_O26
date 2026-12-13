"""Load an exported deck into an empty PostgreSQL database."""

import json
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
        with conn.cursor(row_factory=tuple_row) as cur:
            # Serialize startup loaders and block writes between the check and load.
            cur.execute("LOCK TABLE songs, decks IN SHARE ROW EXCLUSIVE MODE")
            cur.execute("SELECT EXISTS (SELECT 1 FROM songs) OR EXISTS (SELECT 1 FROM decks)")
            if cur.fetchone() == (True,):
                return False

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
        track_ids = repo._validate_track_ids([song.track_id for song in songs])
        for song in songs:
            repo.upsert_song(conn, song)
        repo.create_or_replace_deck(conn, name, "seed", track_ids)
        repo.freeze_deck(conn, name)

    return True
