"""save_game against a disposable Postgres (skipped without Docker)."""

from datetime import datetime, timedelta, timezone

import psycopg

from heardle.db.games import GuessRecord, save_game
from test_repo import _isolated_test_db, clean_db, db_conn  # noqa: F401  (fixtures)


def test_save_game_writes_the_game_and_its_guesses(db_conn: psycopg.Connection) -> None:  # noqa: F811
    started = datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc)
    ended = started + timedelta(minutes=2)
    guesses = [
        GuessRecord(1, "ana", "mal", False, 900, 0),
        GuessRecord(1, "ana", "Tití", True, 2000, 980),
    ]
    game_id = save_game(db_conn, "ABCD", started, ended, guesses)
    assert db_conn.execute("SELECT room_code, started_at, ended_at FROM games").fetchall() == [
        ("ABCD", started, ended)
    ]
    assert db_conn.execute(
        "SELECT game_id, round, player, text, correct, elapsed_ms, points FROM guesses ORDER BY id"
    ).fetchall() == [
        (game_id, 1, "ana", "mal", False, 900, 0),
        (game_id, 1, "ana", "Tití", True, 2000, 980),
    ]


def test_save_game_without_guesses(db_conn: psycopg.Connection) -> None:  # noqa: F811
    now = datetime.now(timezone.utc)
    save_game(db_conn, "ABCD", now, now, [])
    assert db_conn.execute("SELECT count(*) FROM games").fetchone() == (1,)
