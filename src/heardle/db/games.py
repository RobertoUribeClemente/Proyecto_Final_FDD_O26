"""Record finished games and their guesses, for statistics."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import astuple, dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import tuple_row


@dataclass(frozen=True)
class GuessRecord:
    round: int
    player: str
    text: str
    correct: bool
    elapsed_ms: int
    points: int


def save_game(
    conn: psycopg.Connection[Any],
    room_code: str,
    started_at: datetime,
    ended_at: datetime,
    guesses: Sequence[GuessRecord],
) -> int:
    """Insert a game with its guesses and return its id. The caller commits."""
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute(
            "INSERT INTO games (room_code, started_at, ended_at) VALUES (%s, %s, %s) RETURNING id",
            (room_code, started_at, ended_at),
        )
        row = cur.fetchone()
        assert row is not None
        game_id: int = row[0]
        cur.executemany(
            "INSERT INTO guesses (game_id, round, player, text, correct, elapsed_ms, points) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [(game_id, *astuple(guess)) for guess in guesses],
        )
    return game_id
