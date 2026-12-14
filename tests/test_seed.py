"""Exercise seed loading against the disposable PostgreSQL test database."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import psycopg
import pytest
from pydantic import ValidationError

from heardle import DEFAULT_DECK
from heardle.db import repo
from heardle.db.seed import load_seed, load_seed_if_empty
from heardle.game.answers import is_correct
from heardle.models import Song
from heardle.pipeline.__main__ import main
from heardle.server import SEED_PATH
from heardle.text import normalize
from test_repo import _isolated_test_db, _make_song, clean_db

DECK = "most-played-mx"


@pytest.fixture
def songs() -> list[Song]:
    return [
        _make_song(30, track_name="Canción de prueba", aliases=("cancion",), explicit=True),
        _make_song(10),
    ]


@pytest.fixture
def seed_path(tmp_path: Path, songs: list[Song]) -> Path:
    path = tmp_path / "seed.json"
    path.write_text(
        json.dumps({"deck": DECK, "songs": [song.model_dump(mode="json") for song in songs]}),
        encoding="utf-8",
    )
    return path


def _assert_empty(conn: psycopg.Connection) -> None:
    assert conn.execute("SELECT count(*) FROM songs").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM decks").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM deck_songs").fetchone() == (0,)


def test_repo_seed_matches_curated_input() -> None:
    payload = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    track_ids = json.loads(
        (SEED_PATH.parent.parent / "track-ids-mx.json").read_text(encoding="utf-8")
    )
    songs = [Song.model_validate(row) for row in payload["songs"]]

    assert payload["deck"] == DEFAULT_DECK == "international-hits"
    assert len(track_ids) == len(set(track_ids)) == 100
    assert [song.track_id for song in songs] == track_ids
    for song in songs:
        assert song.aliases
        assert len(song.aliases) == len(set(song.aliases))
        assert all(alias == normalize(alias) for alias in song.aliases)
        assert is_correct(song.answer_title, song, threshold=100)


@pytest.mark.parametrize(
    ("track_id", "guess"),
    [
        (268284600, "Hit Me Baby One More Time"),
        (1443206642, "Bailando"),
        (1834061051, "Tema de Pokémon (¡Atrápalos ya!)"),
        (1787023936, "Debí Tirar Más Fotos"),
        (251127052, "Five Oh Five"),
        (926479724, "Cha-La Head-Cha-La"),
        (1445668462, "Stayin Alive"),
        (1445144527, "Oppa Gangnam Style"),
    ],
)
def test_repo_seed_accepts_curated_title_variants(track_id: int, guess: str) -> None:
    payload = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    song = Song.model_validate(next(row for row in payload["songs"] if row["track_id"] == track_id))

    assert is_correct(guess, song, threshold=100)


def test_load_seed_preserves_metadata_order_and_caller_transaction(
    clean_db: str, seed_path: Path, songs: list[Song]
) -> None:
    with psycopg.connect(clean_db) as conn:
        assert load_seed_if_empty(conn, seed_path) is True
        assert repo.get_deck(conn, DECK) == songs
        assert repo.is_frozen(conn, DECK)
        with psycopg.connect(clean_db) as observer:
            _assert_empty(observer)
        conn.rollback()
        _assert_empty(conn)


@pytest.mark.parametrize("existing", ["songs", "decks"])
def test_existing_data_is_untouched(
    clean_db: str, seed_path: Path, songs: list[Song], existing: str
) -> None:
    with psycopg.connect(clean_db) as conn:
        if existing == "songs":
            repo.upsert_song(conn, _make_song(songs[0].track_id, track_name="Existing title"))
        else:
            repo.create_or_replace_deck(conn, DECK, "existing", [])
        before_songs = conn.execute("SELECT * FROM songs").fetchall()
        before_decks = conn.execute("SELECT * FROM decks").fetchall()

        assert load_seed_if_empty(conn, seed_path) is False
        assert load_seed_if_empty(conn, seed_path.with_name("missing.json")) is False

        assert conn.execute("SELECT * FROM songs").fetchall() == before_songs
        assert conn.execute("SELECT * FROM decks").fetchall() == before_decks
        assert conn.execute("SELECT count(*) FROM deck_songs").fetchone() == (0,)


def test_repeated_startup_leaves_frozen_deck_unchanged(
    clean_db: str, seed_path: Path, songs: list[Song]
) -> None:
    with psycopg.connect(clean_db, autocommit=True) as conn:
        assert load_seed_if_empty(conn, seed_path) is True
        before = conn.execute("SELECT * FROM songs ORDER BY track_id").fetchall()

    with psycopg.connect(clean_db, autocommit=True) as conn:
        assert load_seed_if_empty(conn, seed_path) is False
        assert conn.execute("SELECT * FROM songs ORDER BY track_id").fetchall() == before
        assert conn.execute("SELECT count(*) FROM decks").fetchone() == (1,)
        with pytest.raises(repo.FrozenDeckError):
            repo.create_or_replace_deck(conn, DECK, "replacement", [])
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("DELETE FROM deck_songs")
        assert repo.get_deck(conn, DECK) == songs


def test_concurrent_startups_load_once(clean_db: str, seed_path: Path, songs: list[Song]) -> None:
    ready = Barrier(2, timeout=10)

    def load(_: int) -> bool:
        with psycopg.connect(clean_db, autocommit=True) as conn:
            ready.wait()
            return load_seed_if_empty(conn, seed_path)

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(load, range(2))) == [False, True]
    with psycopg.connect(clean_db) as conn:
        assert repo.get_deck(conn, DECK) == songs


def test_invalid_json(clean_db: str, seed_path: Path) -> None:
    seed_path.write_text('{"deck":', encoding="utf-8")
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(json.JSONDecodeError):
            load_seed_if_empty(conn, seed_path)
        _assert_empty(conn)


def test_invalid_song(clean_db: str, seed_path: Path) -> None:
    payload = json.loads(seed_path.read_text(encoding="utf-8"))
    del payload["songs"][1]["preview_url"]
    seed_path.write_text(json.dumps(payload), encoding="utf-8")
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ValidationError, match="preview_url"):
            load_seed_if_empty(conn, seed_path)
        _assert_empty(conn)


@pytest.mark.parametrize(
    "payload",
    [[], {}, {"deck": "  ", "songs": [{}]}, {"deck": DECK, "songs": {}},
     {"deck": DECK, "songs": []}],
)
def test_invalid_or_empty_dataset(clean_db: str, seed_path: Path, payload: object) -> None:
    seed_path.write_text(json.dumps(payload), encoding="utf-8")
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ValueError):
            load_seed_if_empty(conn, seed_path)
        _assert_empty(conn)


def test_duplicate_tracks(clean_db: str, seed_path: Path) -> None:
    payload = json.loads(seed_path.read_text(encoding="utf-8"))
    payload["songs"][1]["track_id"] = payload["songs"][0]["track_id"]
    seed_path.write_text(json.dumps(payload), encoding="utf-8")
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(repo.DuplicateTrackError):
            load_seed_if_empty(conn, seed_path)
        _assert_empty(conn)


def test_failed_freeze_rolls_back_seed_but_preserves_caller_work(
    clean_db: str, seed_path: Path
) -> None:
    with psycopg.connect(clean_db) as conn:
        conn.execute("ALTER TABLE decks ADD CONSTRAINT reject_freeze CHECK (NOT frozen)")
        conn.execute("INSERT INTO games (room_code, started_at) VALUES ('caller', now())")
        with pytest.raises(psycopg.errors.CheckViolation, match="reject_freeze"):
            load_seed_if_empty(conn, seed_path)
        _assert_empty(conn)
        assert conn.execute("SELECT room_code FROM games").fetchone() == ("caller",)
        with psycopg.connect(clean_db) as observer:
            assert observer.execute("SELECT count(*) FROM games").fetchone() == (0,)
        conn.rollback()


def test_load_actual_export_seed(
    clean_db: str, tmp_path: Path, songs: list[Song], monkeypatch: pytest.MonkeyPatch
) -> None:
    with psycopg.connect(clean_db) as conn:
        for song in songs:
            repo.upsert_song(conn, song)
        repo.create_or_replace_deck(conn, DECK, "test", [song.track_id for song in songs])

    path = tmp_path / "exported.json"
    monkeypatch.setenv("DATABASE_URL", clean_db)
    subprocess.run(
        [sys.executable, "-m", "heardle.pipeline", "export-seed", "--deck", DECK, "--out", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )

    with psycopg.connect(clean_db) as conn:
        conn.execute("DELETE FROM decks WHERE name = %s", (DECK,))
        conn.execute("DELETE FROM songs")
        assert load_seed_if_empty(conn, path) is True
        assert repo.get_deck(conn, DECK) == songs
        assert repo.is_frozen(conn, DECK)


# --- load_seed: add a deck to a database that already has others --------------------


def _add_deck(conn: psycopg.Connection, name: str, songs: list[Song], *, frozen: bool) -> None:
    for song in songs:
        repo.upsert_song(conn, song)
    repo.create_or_replace_deck(conn, name, "test", [song.track_id for song in songs])
    if frozen:
        repo.freeze_deck(conn, name)


def _snapshot(conn: psycopg.Connection) -> list[list[tuple]]:
    return [
        conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
        for table in ("songs", "decks", "deck_songs", "games")
    ]


def test_load_seed_adds_frozen_deck_and_keeps_existing_data(
    clean_db: str, seed_path: Path, songs: list[Song]
) -> None:
    existing = [_make_song(99)]
    with psycopg.connect(clean_db) as conn:
        _add_deck(conn, "existing", existing, frozen=True)
        conn.execute("INSERT INTO games (room_code, started_at) VALUES ('ABCD', now())")

        assert load_seed(conn, seed_path) == (DECK, len(songs))

        assert repo.get_deck(conn, DECK) == songs
        assert repo.is_frozen(conn, DECK)
        assert repo.get_deck(conn, "existing") == existing
        assert conn.execute("SELECT room_code FROM games").fetchall() == [("ABCD",)]


def test_load_seed_rejects_frozen_deck_with_same_name(clean_db: str, seed_path: Path) -> None:
    with psycopg.connect(clean_db) as conn:
        # A shared song also differs: the repeated deck is the error to report.
        _add_deck(conn, DECK, [_make_song(30, track_name="Other")], frozen=True)
        before = _snapshot(conn)

        with pytest.raises(repo.FrozenDeckError, match=DECK):
            load_seed(conn, seed_path)

        assert _snapshot(conn) == before


def test_load_seed_replaces_unfrozen_deck_with_same_name(
    clean_db: str, seed_path: Path, songs: list[Song]
) -> None:
    with psycopg.connect(clean_db) as conn:
        _add_deck(conn, DECK, [_make_song(30, track_name="Draft"), _make_song(99)], frozen=False)

        load_seed(conn, seed_path)

        assert repo.get_deck(conn, DECK) == songs
        assert repo.is_frozen(conn, DECK)


def test_load_seed_shares_identical_song_without_rewriting_it(
    clean_db: str, seed_path: Path, songs: list[Song]
) -> None:
    with psycopg.connect(clean_db) as conn:
        _add_deck(conn, "existing", [songs[0]], frozen=True)
        row = "SELECT * FROM songs WHERE track_id = 30"  # includes fetched_at
        before = conn.execute(row).fetchone()

        load_seed(conn, seed_path)

        assert repo.get_deck(conn, DECK) == songs
        assert conn.execute(row).fetchone() == before


@pytest.mark.parametrize(
    "change",
    [{"aliases": ("otra respuesta",)}, {"preview_url": "https://audio.apple.com/other.m4a"}],
)
def test_load_seed_rejects_changes_to_songs_in_frozen_decks(
    clean_db: str, seed_path: Path, songs: list[Song], change: dict[str, object]
) -> None:
    with psycopg.connect(clean_db) as conn:
        _add_deck(conn, "existing", [songs[0].model_copy(update=change)], frozen=True)
        before = _snapshot(conn)

        with pytest.raises(repo.FrozenSongError, match=r"30 .*Canción de prueba.*'existing'"):
            load_seed(conn, seed_path)

        assert _snapshot(conn) == before


def test_load_seed_rolls_back_everything_if_it_fails_midway(
    clean_db: str, seed_path: Path
) -> None:
    with psycopg.connect(clean_db) as conn:
        _add_deck(conn, "existing", [_make_song(99)], frozen=False)
        conn.execute("ALTER TABLE decks ADD CONSTRAINT reject_freeze CHECK (NOT frozen)")
        before = _snapshot(conn)

        with pytest.raises(psycopg.errors.CheckViolation, match="reject_freeze"):
            load_seed(conn, seed_path)

        assert _snapshot(conn) == before
        conn.rollback()


def test_cli_loads_repo_seed_next_to_another_deck_only_once(
    clean_db: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_db)
    with psycopg.connect(clean_db) as conn:
        _add_deck(conn, "existing", [_make_song(99)], frozen=True)

    assert main(["load-seed", "--file", str(SEED_PATH)]) == 0
    assert "Loaded and froze deck 'international-hits' with 100 song(s)." in capsys.readouterr().out
    with psycopg.connect(clean_db) as conn:
        assert len(repo.get_deck(conn, DEFAULT_DECK)) == 100
        before = _snapshot(conn)

    assert main(["load-seed", "--file", str(SEED_PATH)]) == 1
    assert "is frozen" in capsys.readouterr().err
    with psycopg.connect(clean_db) as conn:
        assert _snapshot(conn) == before


def test_cli_reports_missing_seed_file(
    clean_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_db)
    assert main(["load-seed", "--file", str(tmp_path / "missing.json")]) == 1
    assert "Error (load-seed)" in capsys.readouterr().err
