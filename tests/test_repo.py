"""Integration tests for the PostgreSQL repository layer."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import psycopg
from psycopg.conninfo import make_conninfo
import pytest
from psycopg.rows import dict_row
from pydantic import ValidationError

from conftest import make_wikimedia_song

from heardle.db import repo
from heardle.db.repo import (
    DeckNotFoundError,
    DuplicateTrackError,
    FrozenDeckError,
    UnknownTrackError,
    create_or_replace_deck,
    freeze_deck,
    get_deck,
    is_frozen,
    upsert_song,
)
from heardle.models import Song

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "src" / "heardle" / "db" / "schema.sql"
_ISOLATED_DB_PREFIX = "heardle_test_"
_TEST_DB_HOST = "127.0.0.1"
_TEST_DB_USER = "heardle_test"


@dataclass(frozen=True)
class _IsolatedDb:
    dsn: str
    db_name: str
    port: int
    container_id: str


def _strip_inherited_libpq_env() -> dict[str, str]:
    """Remove inherited PG* libpq variables so they cannot redirect test connections."""
    removed: dict[str, str] = {}
    for key in list(os.environ):
        if key.startswith("PG"):
            removed[key] = os.environ.pop(key)
    return removed


def _restore_env(saved: dict[str, str]) -> None:
    for key, value in saved.items():
        os.environ[key] = value


def _assert_isolated_db_identity(
    conn: psycopg.Connection,
    expected: _IsolatedDb,
) -> None:
    """Verify the actual connected database matches the session's disposable container."""
    if not expected.db_name.startswith(_ISOLATED_DB_PREFIX):
        raise RuntimeError(
            f"Refusing destructive operation on non-isolated database {expected.db_name!r}"
        )
    row = conn.execute("SELECT current_database()").fetchone()
    actual_db_name = row[0] if row is not None else None
    if (
        actual_db_name != expected.db_name
        or conn.info.dbname != expected.db_name
        or conn.info.host != _TEST_DB_HOST
        or conn.info.port != expected.port
        or conn.info.user != _TEST_DB_USER
    ):
        raise RuntimeError(
            "Connected database identity mismatch: "
            f"expected host={_TEST_DB_HOST!r} port={expected.port} user={_TEST_DB_USER!r} "
            f"db={expected.db_name!r}, got host={conn.info.host!r} port={conn.info.port} "
            f"user={conn.info.user!r} libpq_db={conn.info.dbname!r} server_db={actual_db_name!r}"
        )


def _wait_for_postgres(dsn: str, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with psycopg.connect(dsn, connect_timeout=2) as conn:
                conn.execute("SELECT 1")
            return
        except psycopg.OperationalError as exc:
            last_error = exc
            time.sleep(0.25)
    raise RuntimeError(f"PostgreSQL test instance did not become ready: {last_error}")


def _apply_schema(isolated: _IsolatedDb) -> None:
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with psycopg.connect(isolated.dsn, autocommit=True) as conn:
        _assert_isolated_db_identity(conn, isolated)
        table_count_row = conn.execute(
            "SELECT COUNT(*) FROM pg_catalog.pg_tables WHERE schemaname = 'public'"
        ).fetchone()
        if table_count_row is not None and table_count_row[0] != 0:
            raise RuntimeError(
                f"Refusing to initialize schema on pre-populated database {isolated.db_name!r}"
            )
        conn.execute(schema_sql)


class _DockerUnavailableError(RuntimeError):
    """Raised when Docker cannot provision a disposable PostgreSQL container."""


@contextmanager
def _provision_docker_postgres() -> Iterator[_IsolatedDb]:
    if not shutil.which("docker"):
        raise _DockerUnavailableError("docker CLI is not available")

    container_name = f"heardle-repo-test-{uuid.uuid4().hex[:12]}"
    db_name = f"{_ISOLATED_DB_PREFIX}{uuid.uuid4().hex[:12]}"
    container_id: str | None = None
    saved_pg_env = _strip_inherited_libpq_env()
    try:
        try:
            start = subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--rm",
                    "--name",
                    container_name,
                    "-e",
                    f"POSTGRES_USER={_TEST_DB_USER}",
                    "-e",
                    "POSTGRES_PASSWORD=heardle_test",
                    "-e",
                    f"POSTGRES_DB={db_name}",
                    "-p",
                    f"{_TEST_DB_HOST}::5432",
                    "postgres:16",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            raise _DockerUnavailableError(f"Could not execute docker CLI: {exc}") from exc

        if start.returncode != 0:
            raise _DockerUnavailableError(
                f"Could not start ephemeral postgres:16 container: {start.stderr.strip()}"
            )
        container_id = start.stdout.strip() or container_name

        try:
            port_proc = subprocess.run(
                ["docker", "port", container_id, "5432/tcp"],
                capture_output=True,
                text=True,
                check=True,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise _DockerUnavailableError(
                f"Could not inspect ephemeral postgres:16 container port: {exc}"
            ) from exc

        host_port = int(port_proc.stdout.strip().splitlines()[0].rsplit(":", maxsplit=1)[1])
        dsn = make_conninfo(
            "",
            host=_TEST_DB_HOST,
            hostaddr=_TEST_DB_HOST,
            port=str(host_port),
            user=_TEST_DB_USER,
            password="heardle_test",
            dbname=db_name,
            sslmode="disable",
        )
        isolated = _IsolatedDb(
            dsn=dsn,
            db_name=db_name,
            port=host_port,
            container_id=container_id,
        )
        _wait_for_postgres(isolated.dsn)
        yield isolated
    finally:
        try:
            if container_id is not None:
                subprocess.run(
                    ["docker", "rm", "-f", container_id],
                    capture_output=True,
                    text=True,
                    check=False,
                )
        finally:
            _restore_env(saved_pg_env)


def _create_isolated_test_db() -> Iterator[_IsolatedDb]:
    """Provision an exclusively disposable Docker Postgres container or skip."""
    provisioned = False
    try:
        with _provision_docker_postgres() as isolated:
            provisioned = True
            _apply_schema(isolated)
            yield isolated
    except _DockerUnavailableError as exc:
        if provisioned:
            raise
        pytest.skip(
            "Skipping PostgreSQL integration tests because a disposable Docker "
            f"PostgreSQL container is unavailable: {exc}"
        )


@pytest.fixture(scope="session")
def _isolated_test_db() -> Iterator[_IsolatedDb]:
    yield from _create_isolated_test_db()


@pytest.fixture(scope="session")
def pg_dsn(_isolated_test_db: _IsolatedDb) -> str:
    """Provide the disposable PostgreSQL container DSN for the test session."""
    return _isolated_test_db.dsn


@pytest.fixture
def clean_db(_isolated_test_db: _IsolatedDb) -> Iterator[str]:
    """Reset all tables between tests after verifying connected database identity."""
    with psycopg.connect(_isolated_test_db.dsn, autocommit=True) as conn:
        _assert_isolated_db_identity(conn, _isolated_test_db)
        conn.execute(
            "TRUNCATE TABLE public.guesses, public.games, public.deck_songs, "
            "public.decks, public.songs RESTART IDENTITY CASCADE"
        )
    yield _isolated_test_db.dsn


@pytest.fixture
def db_conn(clean_db: str) -> Iterator[psycopg.Connection]:
    """Provide an autocommit=False connection for a single test."""
    with psycopg.connect(clean_db) as conn:
        yield conn


def _make_song(
    track_id: int,
    *,
    track_name: str | None = None,
    artist_name: str = "Bad Bunny",
    answer_title: str | None = None,
    aliases: tuple[str, ...] = (),
    explicit: bool = False,
    release_date: date = date(2022, 5, 6),
    genre: str = "Urbano latino",
    preview_suffix: str | None = None,
) -> Song:
    title = track_name or f"Song {track_id}"
    answer = answer_title or title
    suffix = preview_suffix or f"{track_id}.m4a"
    return Song(
        track_id=track_id,
        track_name=title,
        artist_name=artist_name,
        answer_title=answer,
        aliases=aliases,
        artwork_url=f"https://is1-ssl.mzstatic.com/image/thumb/Music/{track_id}/600x600bb.jpg",
        track_view_url=f"https://music.apple.com/mx/album/test/{track_id}",
        genre=genre,
        release_date=release_date,
        explicit=explicit,
        preview_url=f"https://audio-ssl.itunes.apple.com/itunes-assets/{suffix}",
    )


def test_isolated_db_identity_verifies_host_port_user_and_database(
    _isolated_test_db: _IsolatedDb,
) -> None:
    assert _isolated_test_db.db_name.startswith(_ISOLATED_DB_PREFIX)
    with psycopg.connect(_isolated_test_db.dsn, autocommit=True) as conn:
        _assert_isolated_db_identity(conn, _isolated_test_db)

        with pytest.raises(RuntimeError, match="mismatch"):
            _assert_isolated_db_identity(
                conn,
                _IsolatedDb(
                    dsn=_isolated_test_db.dsn,
                    db_name=f"{_ISOLATED_DB_PREFIX}other",
                    port=_isolated_test_db.port,
                    container_id=_isolated_test_db.container_id,
                ),
            )
        with pytest.raises(RuntimeError, match="mismatch"):
            _assert_isolated_db_identity(
                conn,
                _IsolatedDb(
                    dsn=_isolated_test_db.dsn,
                    db_name=_isolated_test_db.db_name,
                    port=_isolated_test_db.port + 1,
                    container_id=_isolated_test_db.container_id,
                ),
            )
        with pytest.raises(RuntimeError, match="non-isolated"):
            _assert_isolated_db_identity(
                conn,
                _IsolatedDb(
                    dsn=_isolated_test_db.dsn,
                    db_name="heardle",
                    port=_isolated_test_db.port,
                    container_id=_isolated_test_db.container_id,
                ),
            )


def test_inherited_libpq_env_cannot_redirect_disposable_docker_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    module = sys.modules[__name__]
    # Simulate hostile inherited libpq / external DB settings in the parent environment.
    monkeypatch.setenv("PGHOST", "prod-db.internal")
    monkeypatch.setenv("PGHOSTADDR", "10.0.0.99")
    monkeypatch.setenv("PGPORT", "6543")
    monkeypatch.setenv("PGDATABASE", "prod")
    monkeypatch.setenv("PGUSER", "prod_admin")
    monkeypatch.setenv("PGSERVICE", "prod_service")
    monkeypatch.setenv("PGSERVICEFILE", "/nonexistent/pg_service.conf")
    monkeypatch.setenv("PGOPTIONS", "-c default_transaction_read_only=on")
    monkeypatch.setenv("DATABASE_URL", "postgresql://prod:prod@prod-db.internal:5432/prod")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://prod:prod@prod-db.internal:5432/heardle_test")

    captured: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="cid-session-123\n", stderr="")
        if cmd[:2] == ["docker", "port"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="127.0.0.1:45432\n", stderr="")
        if cmd[:2] == ["docker", "rm"]:
            captured["removed"] = cmd
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    def fake_wait(dsn: str, timeout_s: float = 30.0) -> None:
        captured["wait_env_pg"] = {k: v for k, v in os.environ.items() if k.startswith("PG")}
        captured["dsn"] = dsn

    def fake_apply(isolated: _IsolatedDb) -> None:
        captured["isolated"] = isolated

    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "_wait_for_postgres", fake_wait)
    monkeypatch.setattr(module, "_apply_schema", fake_apply)

    with _provision_docker_postgres() as isolated:
        assert captured["wait_env_pg"] == {}
        assert isolated.container_id == "cid-session-123"
        assert isolated.port == 45432
        assert isolated.db_name.startswith(_ISOLATED_DB_PREFIX)
        assert "host=127.0.0.1" in isolated.dsn
        assert "hostaddr=127.0.0.1" in isolated.dsn
        assert "port=45432" in isolated.dsn
        assert f"dbname={isolated.db_name}" in isolated.dsn
        assert "prod" not in isolated.dsn

    # Cleanup removed only the session-created container ID, and restored outer env.
    assert captured["removed"] == ["docker", "rm", "-f", "cid-session-123"]
    assert os.environ.get("PGDATABASE") == "prod"
    assert os.environ.get("PGSERVICE") == "prod_service"


def test_cleanup_restricts_to_session_container_and_skips_when_docker_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    module = sys.modules[__name__]
    rm_calls: list[list[str]] = []

    def fake_run_fail(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "rm"]:
            rm_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="daemon unavailable")

    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://u:p@localhost:5432/heardle_test")
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(module.subprocess, "run", fake_run_fail)

    # Even with TEST_DATABASE_URL set, skips explicitly and never runs docker rm.
    with pytest.raises(pytest.skip.Exception, match="disposable Docker PostgreSQL container"):
        next(_create_isolated_test_db())
    assert rm_calls == []

    # When docker binary is missing altogether, skips explicitly without fallback.
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    with pytest.raises(pytest.skip.Exception, match="docker CLI is not available"):
        next(_create_isolated_test_db())
    assert rm_calls == []


def test_schema_initialization_error_propagates_and_cleans_up_container(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import sys

    module = sys.modules[__name__]
    monkeypatch.setenv("PGDATABASE", "outer_db")
    bad_schema = tmp_path / "bad_schema.sql"
    bad_schema.write_text("CREATE TABLE broken (;;);", encoding="utf-8")
    monkeypatch.setattr(module, "SCHEMA_PATH", bad_schema)

    removed_containers: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="cid-bad-schema-123\n", stderr="")
        if cmd[:2] == ["docker", "port"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="127.0.0.1:45432\n", stderr="")
        if cmd[:2] == ["docker", "rm"]:
            removed_containers.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    class FakeConn:
        def __init__(self, isolated_db_name: str) -> None:
            self._db = isolated_db_name

        def __enter__(self) -> FakeConn:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        @property
        def info(self) -> object:
            return type(
                "Info",
                (),
                {"dbname": self._db, "host": _TEST_DB_HOST, "port": 45432, "user": _TEST_DB_USER},
            )()

        def execute(self, query: str) -> object:
            if query == "SELECT current_database()":
                return type("Res", (), {"fetchone": lambda _res, db=self._db: (db,)})()  # type: ignore[attr-defined]
            if "pg_tables" in query:
                return type("Res", (), {"fetchone": lambda _res: (0,)})()  # type: ignore[attr-defined]
            if "CREATE TABLE broken" in query:
                raise psycopg.errors.SyntaxError('syntax error at or near ";"')
            raise AssertionError(f"Unexpected query: {query}")

    def fake_connect(dsn: str, **kwargs: object) -> FakeConn:
        db_name = [part.split("=", 1)[1] for part in dsn.split() if part.startswith("dbname=")][0]
        return FakeConn(db_name)

    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "_wait_for_postgres", lambda dsn, timeout_s=30.0: None)
    monkeypatch.setattr(module.psycopg, "connect", fake_connect)

    # Invalid schema SQL must fail (propagate SyntaxError), NOT skip.
    with pytest.raises(psycopg.errors.SyntaxError, match="syntax error"):
        next(_create_isolated_test_db())

    assert removed_containers == [["docker", "rm", "-f", "cid-bad-schema-123"]]
    assert os.environ.get("PGDATABASE") == "outer_db"


def test_upsert_song_inserts_and_updates_metadata_and_fetched_at(
    db_conn: psycopg.Connection,
) -> None:
    initial = _make_song(
        1570323056,
        track_name="Yonaguni",
        artist_name="Bad Bunny",
        answer_title="Yonaguni",
        aliases=("yonaguni",),
        explicit=True,
        release_date=date(2021, 6, 4),
        genre="Urbano latino",
        preview_suffix="old.m4a",
    )
    upsert_song(db_conn, initial)
    db_conn.commit()

    first_row = db_conn.execute(
        "SELECT fetched_at, preview_url FROM songs WHERE track_id = %s",
        (initial.track_id,),
    ).fetchone()
    assert first_row is not None
    first_fetched_at: datetime = first_row[0]
    assert first_row[1] == initial.preview_url

    time.sleep(0.02)

    refreshed = _make_song(
        1570323056,
        track_name="Yonaguni (Refreshed)",
        artist_name="Bad Bunny",
        answer_title="Yonaguni",
        aliases=("yonaguni", "yonaguni refreshed"),
        explicit=False,
        release_date=date(2021, 6, 5),
        genre="Latin Pop",
        preview_suffix="new.m4a",
    )
    upsert_song(db_conn, refreshed)
    create_or_replace_deck(db_conn, "refresh-check", "chart", [1570323056])
    db_conn.commit()

    count_row = db_conn.execute(
        "SELECT COUNT(*), fetched_at FROM songs WHERE track_id = %s GROUP BY fetched_at",
        (initial.track_id,),
    ).fetchone()
    assert count_row is not None
    assert count_row[0] == 1
    assert count_row[1] > first_fetched_at

    songs = get_deck(db_conn, "refresh-check")
    assert songs == [refreshed]

    # Updating twice inside the same transaction still refreshes fetched_at.
    time.sleep(0.02)
    upsert_song(db_conn, refreshed)
    in_tx_row = db_conn.execute(
        "SELECT fetched_at FROM songs WHERE track_id = %s",
        (initial.track_id,),
    ).fetchone()
    assert in_tx_row is not None
    assert in_tx_row[0] > count_row[1]


def test_supports_64bit_bigint_track_ids(db_conn: psycopg.Connection) -> None:
    large_id = 3_123_456_789
    song = _make_song(large_id, track_name="BigInt Track")
    upsert_song(db_conn, song)
    create_or_replace_deck(db_conn, "bigint-deck", "chart", [large_id])
    db_conn.commit()

    assert get_deck(db_conn, "bigint-deck") == [song]


def test_song_round_trip_preserves_all_fields_and_validates_on_read(
    db_conn: psycopg.Connection,
    yonaguni: dict,
) -> None:
    song_with_aliases = _make_song(
        101,
        track_name="Tití Me Preguntó",
        artist_name="Bad Bunny",
        answer_title="Tití Me Preguntó",
        aliases=("titi me pregunto", "titi"),
        explicit=True,
        release_date=date(2022, 5, 6),
        genre="Urbano latino",
    )
    song_empty_aliases = Song.from_lookup(
        yonaguni["results"][0],
        answer_title="Yonaguni",
        aliases=[],
    )

    upsert_song(db_conn, song_with_aliases)
    upsert_song(db_conn, song_empty_aliases)
    create_or_replace_deck(
        db_conn,
        "round-trip",
        "manual",
        [song_with_aliases.track_id, song_empty_aliases.track_id],
    )
    db_conn.commit()

    loaded = get_deck(db_conn, "round-trip")
    assert loaded == [song_with_aliases, song_empty_aliases]
    assert isinstance(loaded[0].aliases, tuple)
    assert loaded[0].aliases == ("titi me pregunto", "titi")
    assert isinstance(loaded[1].aliases, tuple)
    assert loaded[1].aliases == ()
    assert loaded[0].explicit is True
    assert loaded[1].release_date == date(2021, 6, 4)

    # Works even when caller connection uses a non-tuple row factory.
    db_conn.row_factory = dict_row
    assert get_deck(db_conn, "round-trip") == [song_with_aliases, song_empty_aliases]
    db_conn.row_factory = psycopg.rows.tuple_row

    # Corrupting a row directly in Postgres fails Song validation when read back.
    db_conn.execute(
        "UPDATE songs SET preview_url = 'https://evil.example.com/bad.m4a' WHERE track_id = %s",
        (song_empty_aliases.track_id,),
    )
    with pytest.raises(ValidationError):
        get_deck(db_conn, "round-trip")


def test_wikimedia_song_round_trip(db_conn: psycopg.Connection) -> None:
    song = make_wikimedia_song("Para Elisa", track_id=-961275)
    upsert_song(db_conn, song)
    create_or_replace_deck(db_conn, "classical", "seed", [song.track_id])
    assert get_deck(db_conn, "classical") == [song]

    updated = song.model_copy(update={"credit": "Otra pianista", "license": "Public domain"})
    upsert_song(db_conn, updated)
    assert get_deck(db_conn, "classical") == [updated]


def test_schema_adds_credit_and_license_to_an_older_database(
    db_conn: psycopg.Connection,
) -> None:
    """The public server's database predates both columns and must keep its data."""
    song = _make_song(10)
    upsert_song(db_conn, song)
    create_or_replace_deck(db_conn, "old", "seed", [10])
    freeze_deck(db_conn, "old")
    db_conn.execute("ALTER TABLE songs DROP COLUMN credit, DROP COLUMN license")

    db_conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert get_deck(db_conn, "old") == [song]
    assert is_frozen(db_conn, "old")


def test_deck_creation_and_ordered_retrieval(db_conn: psycopg.Connection) -> None:
    s1 = _make_song(100, track_name="Alpha")
    s2 = _make_song(200, track_name="Beta")
    s3 = _make_song(300, track_name="Gamma")
    # Insert in a different order than the deck order.
    upsert_song(db_conn, s1)
    upsert_song(db_conn, s2)
    upsert_song(db_conn, s3)

    ordered_ids = [300, 100, 200]
    create_or_replace_deck(db_conn, "most-played-mx", "apple-rss-mx", ordered_ids)
    create_or_replace_deck(db_conn, "other-deck", "manual", [200, 300])
    db_conn.commit()

    assert [s.track_id for s in get_deck(db_conn, "most-played-mx")] == [300, 100, 200]
    assert [s.track_id for s in get_deck(db_conn, "other-deck")] == [200, 300]
    assert is_frozen(db_conn, "most-played-mx") is False


def test_deck_replacement_replaces_membership_order_and_source(
    db_conn: psycopg.Connection,
) -> None:
    s1 = _make_song(1)
    s2 = _make_song(2)
    s3 = _make_song(3)
    for song in (s1, s2, s3):
        upsert_song(db_conn, song)

    create_or_replace_deck(db_conn, "mx", "source-v1", [1, 2])
    db_conn.commit()

    create_or_replace_deck(db_conn, "mx", "source-v2", [3, 1])
    db_conn.commit()

    assert [s.track_id for s in get_deck(db_conn, "mx")] == [3, 1]
    row = db_conn.execute(
        "SELECT source, frozen FROM decks WHERE name = %s",
        ("mx",),
    ).fetchone()
    assert row == ("source-v2", False)

    # Removed song remains in the shared songs table.
    remaining = db_conn.execute("SELECT track_id FROM songs WHERE track_id = 2").fetchone()
    assert remaining == (2,)


def test_frozen_deck_protects_membership_and_order_while_song_metadata_stays_mutable(
    db_conn: psycopg.Connection,
) -> None:
    s1 = _make_song(10, preview_suffix="v1-10.m4a")
    s2 = _make_song(20, preview_suffix="v1-20.m4a")
    s3 = _make_song(30, preview_suffix="v1-30.m4a")
    for song in (s1, s2, s3):
        upsert_song(db_conn, song)

    create_or_replace_deck(db_conn, "demo-deck", "chart-v1", [20, 10])
    assert is_frozen(db_conn, "demo-deck") is False

    freeze_deck(db_conn, "demo-deck")
    assert is_frozen(db_conn, "demo-deck") is True
    # Freezing again is idempotent.
    freeze_deck(db_conn, "demo-deck")
    db_conn.commit()

    with pytest.raises(FrozenDeckError):
        create_or_replace_deck(db_conn, "demo-deck", "chart-v2", [10, 30])

    # Membership, order, and source remain unchanged.
    assert [s.track_id for s in get_deck(db_conn, "demo-deck")] == [20, 10]
    deck_row = db_conn.execute(
        "SELECT source, frozen FROM decks WHERE name = %s",
        ("demo-deck",),
    ).fetchone()
    assert deck_row == ("chart-v1", True)

    # Shared song metadata remains mutable under the frozen-deck policy.
    s2_updated = _make_song(20, preview_suffix="v2-20.m4a", answer_title="Song 20 Updated")
    upsert_song(db_conn, s2_updated)
    db_conn.commit()

    loaded = get_deck(db_conn, "demo-deck")
    assert [s.track_id for s in loaded] == [20, 10]
    assert loaded[0] == s2_updated


def test_rejects_duplicate_and_nonexistent_track_ids_without_modifying_existing_deck(
    db_conn: psycopg.Connection,
) -> None:
    s1 = _make_song(1)
    s2 = _make_song(2)
    upsert_song(db_conn, s1)
    upsert_song(db_conn, s2)
    create_or_replace_deck(db_conn, "stable", "v1", [1, 2])
    db_conn.commit()

    with pytest.raises(DuplicateTrackError):
        create_or_replace_deck(db_conn, "stable", "v2", [2, 1, 2])

    with pytest.raises(UnknownTrackError):
        create_or_replace_deck(db_conn, "stable", "v2", [2, 999999])

    # Original deck must still be intact.
    assert [s.track_id for s in get_deck(db_conn, "stable")] == [1, 2]
    row = db_conn.execute("SELECT source FROM decks WHERE name = 'stable'").fetchone()
    assert row == ("v1",)

    # Failed creations of a new deck must not leave an empty deck row behind.
    with pytest.raises(DuplicateTrackError):
        create_or_replace_deck(db_conn, "never-created-dup", "v1", [1, 1])
    with pytest.raises(UnknownTrackError):
        create_or_replace_deck(db_conn, "never-created-missing", "v1", [1, 888888])

    assert db_conn.execute("SELECT name FROM decks WHERE name LIKE 'never-created-%'").fetchall() == []


def test_rejects_invalid_inputs(db_conn: psycopg.Connection) -> None:
    with pytest.raises(ValueError):
        create_or_replace_deck(db_conn, "   ", "src", [])
    with pytest.raises(ValueError):
        create_or_replace_deck(db_conn, "deck", "   ", [])
    with pytest.raises(ValueError):
        get_deck(db_conn, "")
    with pytest.raises(ValueError):
        freeze_deck(db_conn, "")
    with pytest.raises(ValueError):
        is_frozen(db_conn, "")
    with pytest.raises(TypeError):
        create_or_replace_deck(db_conn, "deck", "src", [True])  # type: ignore[list-item]


def test_transaction_rollback_and_single_transaction_pipeline_atomicity(
    clean_db: str,
) -> None:
    s1 = _make_song(11)
    s2 = _make_song(22)

    # 1. Explicit rollback discards both song upserts and deck creation (no hidden commits).
    with psycopg.connect(clean_db) as conn:
        upsert_song(conn, s1)
        upsert_song(conn, s2)
        create_or_replace_deck(conn, "rolled-back", "src", [11, 22])
        conn.rollback()

    with psycopg.connect(clean_db) as verify_conn:
        assert verify_conn.execute("SELECT COUNT(*) FROM songs").fetchone() == (0,)
        assert verify_conn.execute("SELECT COUNT(*) FROM decks").fetchone() == (0,)
        assert get_deck(verify_conn, "rolled-back") == []

    # 2. If create_or_replace_deck runs first on an IDLE autocommit=False conn and rolls back,
    # nothing is committed.
    with psycopg.connect(clean_db) as conn:
        upsert_song(conn, s1)
        conn.commit()
    with psycopg.connect(clean_db) as conn:
        create_or_replace_deck(conn, "idle-then-rollback", "src", [11])
        conn.rollback()
    with psycopg.connect(clean_db) as verify_conn:
        assert verify_conn.execute("SELECT COUNT(*) FROM decks").fetchone() == (0,)

    # 3. Failure in create_or_replace_deck inside an outer transaction rolls back the whole unit.
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(UnknownTrackError):
            with conn.transaction():
                upsert_song(conn, s2)
                create_or_replace_deck(conn, "atomic-fail", "src", [22, 999999])

    with psycopg.connect(clean_db) as verify_conn:
        assert verify_conn.execute("SELECT track_id FROM songs WHERE track_id = 22").fetchone() is None
        assert get_deck(verify_conn, "atomic-fail") == []

    # 4. Catching a repo error inside an outer transaction leaves the outer transaction healthy.
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            upsert_song(conn, s2)
            with pytest.raises(UnknownTrackError):
                create_or_replace_deck(conn, "partial", "src", [22, 999999])
            create_or_replace_deck(conn, "recovered", "src", [11, 22])

    with psycopg.connect(clean_db) as verify_conn:
        assert [s.track_id for s in get_deck(verify_conn, "recovered")] == [11, 22]

    # 5. freeze_deck participates in caller's transaction and rolls back cleanly.
    with psycopg.connect(clean_db) as conn:
        freeze_deck(conn, "recovered")
        conn.rollback()
    with psycopg.connect(clean_db) as verify_conn:
        assert is_frozen(verify_conn, "recovered") is False

    # 6. Even with autocommit=True, failed replacement leaves existing deck intact.
    with psycopg.connect(clean_db, autocommit=True) as auto_conn:
        with pytest.raises(UnknownTrackError):
            create_or_replace_deck(auto_conn, "recovered", "broken", [11, 999999])
        assert [s.track_id for s in get_deck(auto_conn, "recovered")] == [11, 22]


def test_empty_and_nonexistent_decks(db_conn: psycopg.Connection) -> None:
    assert get_deck(db_conn, "does-not-exist") == []
    assert is_frozen(db_conn, "does-not-exist") is False
    with pytest.raises(DeckNotFoundError):
        freeze_deck(db_conn, "does-not-exist")

    # Empty deck can be created, queried, replaced, and frozen.
    create_or_replace_deck(db_conn, "empty-deck", "manual", [])
    assert get_deck(db_conn, "empty-deck") == []
    assert is_frozen(db_conn, "empty-deck") is False

    s1 = _make_song(50)
    upsert_song(db_conn, s1)
    create_or_replace_deck(db_conn, "empty-deck", "manual", [50])
    assert [s.track_id for s in get_deck(db_conn, "empty-deck")] == [50]

    # Replacing a non-empty deck with [] empties it.
    create_or_replace_deck(db_conn, "empty-deck", "manual", [])
    assert get_deck(db_conn, "empty-deck") == []

    freeze_deck(db_conn, "empty-deck")
    assert is_frozen(db_conn, "empty-deck") is True
    with pytest.raises(FrozenDeckError):
        create_or_replace_deck(db_conn, "empty-deck", "manual", [50])


def test_concurrent_freeze_blocks_replacement_and_rejects_after_commit(
    clean_db: str,
) -> None:
    s1 = _make_song(1)
    s2 = _make_song(2)
    with psycopg.connect(clean_db) as setup_conn:
        upsert_song(setup_conn, s1)
        upsert_song(setup_conn, s2)
        create_or_replace_deck(setup_conn, "race-deck", "v1", [1])
        setup_conn.commit()

    # Freeze starts first and holds the row lock until it commits.
    freeze_conn = psycopg.connect(clean_db)
    replace_started = threading.Event()
    replace_finished = threading.Event()
    errors: list[Exception] = []

    def run_replace() -> None:
        with psycopg.connect(clean_db, autocommit=True) as replace_conn:
            replace_started.set()
            try:
                create_or_replace_deck(replace_conn, "race-deck", "v2", [2])
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                replace_finished.set()

    try:
        freeze_deck(freeze_conn, "race-deck")
        thread = threading.Thread(target=run_replace)
        thread.start()
        assert replace_started.wait(timeout=5.0)
        # Replacement must still be blocked on the lock held by freeze_conn.
        time.sleep(0.15)
        assert not replace_finished.is_set()

        freeze_conn.commit()
        thread.join(timeout=5.0)
        assert replace_finished.is_set()
    finally:
        freeze_conn.close()

    assert len(errors) == 1
    assert isinstance(errors[0], FrozenDeckError)

    with psycopg.connect(clean_db) as verify_conn:
        assert is_frozen(verify_conn, "race-deck") is True
        assert [s.track_id for s in get_deck(verify_conn, "race-deck")] == [1]


def test_concurrent_replacement_completes_before_freeze_takes_effect(
    clean_db: str,
) -> None:
    s1 = _make_song(1)
    s2 = _make_song(2)
    with psycopg.connect(clean_db) as setup_conn:
        upsert_song(setup_conn, s1)
        upsert_song(setup_conn, s2)
        create_or_replace_deck(setup_conn, "race-deck", "v1", [1])
        setup_conn.commit()

    replace_conn = psycopg.connect(clean_db)
    freeze_started = threading.Event()
    freeze_finished = threading.Event()
    freeze_errors: list[Exception] = []

    def run_freeze() -> None:
        with psycopg.connect(clean_db, autocommit=True) as freeze_conn:
            freeze_started.set()
            try:
                freeze_deck(freeze_conn, "race-deck")
            except Exception as exc:  # noqa: BLE001
                freeze_errors.append(exc)
            finally:
                freeze_finished.set()

    try:
        create_or_replace_deck(replace_conn, "race-deck", "v2", [2])
        thread = threading.Thread(target=run_freeze)
        thread.start()
        assert freeze_started.wait(timeout=5.0)
        # Freeze must wait for the in-progress replacement transaction to finish.
        time.sleep(0.15)
        assert not freeze_finished.is_set()

        replace_conn.commit()
        thread.join(timeout=5.0)
        assert freeze_finished.is_set()
    finally:
        replace_conn.close()

    assert freeze_errors == []

    with psycopg.connect(clean_db) as verify_conn:
        assert is_frozen(verify_conn, "race-deck") is True
        assert [s.track_id for s in get_deck(verify_conn, "race-deck")] == [2]


def test_parallel_race_between_freezing_and_multiple_replacements_preserves_invariant(
    clean_db: str,
) -> None:
    songs = [_make_song(i) for i in range(1, 6)]
    with psycopg.connect(clean_db) as setup_conn:
        for s in songs:
            upsert_song(setup_conn, s)
        create_or_replace_deck(setup_conn, "contended", "initial", [1])
        setup_conn.commit()

    workers = 5
    barrier = threading.Barrier(workers)

    def replacer(worker_id: int) -> str:
        with psycopg.connect(clean_db, autocommit=True) as conn:
            barrier.wait(timeout=5.0)
            try:
                create_or_replace_deck(
                    conn,
                    "contended",
                    f"worker-{worker_id}",
                    [worker_id, 5],
                )
                return f"replaced:{worker_id}"
            except FrozenDeckError:
                return "frozen"

    def freezer() -> str:
        with psycopg.connect(clean_db, autocommit=True) as conn:
            barrier.wait(timeout=5.0)
            freeze_deck(conn, "contended")
            return "froze"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(replacer, idx) for idx in range(1, workers)]
        futures.append(pool.submit(freezer))
        results = [fut.result(timeout=10.0) for fut in futures]

    assert "froze" in results
    assert all(r == "froze" or r == "frozen" or r.startswith("replaced:") for r in results)

    with psycopg.connect(clean_db) as verify_conn:
        assert is_frozen(verify_conn, "contended") is True
        snapshot = [s.track_id for s in get_deck(verify_conn, "contended")]
        assert len(snapshot) in (1, 2)
        positions = verify_conn.execute(
            """
            SELECT ds.position
            FROM deck_songs ds
            JOIN decks d ON d.id = ds.deck_id
            WHERE d.name = 'contended'
            ORDER BY ds.position
            """
        ).fetchall()
        assert [p[0] for p in positions] == list(range(len(snapshot)))
        with pytest.raises(FrozenDeckError):
            create_or_replace_deck(verify_conn, "contended", "after-freeze", [5])
        assert [s.track_id for s in get_deck(verify_conn, "contended")] == snapshot


def test_upsert_song_rejects_bigint_overflow_before_sql_and_preserves_transaction(
    clean_db: str,
) -> None:
    valid_min = _make_song(-(2**63), track_name="Min BigInt")
    valid_max = _make_song(2**63 - 1, track_name="Max BigInt")
    too_large = _make_song(2**63, track_name="Overflow")
    too_small = _make_song(-(2**63) - 1, track_name="Underflow")

    with psycopg.connect(clean_db) as conn:
        # On an IDLE connection, out-of-range track_id fails before touching SQL.
        for bad in (too_large, too_small):
            with pytest.raises(ValueError, match="BIGINT"):
                upsert_song(conn, bad)
            assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE

        # Boundary BIGINT values are accepted without committing.
        upsert_song(conn, valid_min)
        upsert_song(conn, valid_max)
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS

        # Out-of-range track_id inside an active transaction leaves the transaction healthy.
        with pytest.raises(ValueError, match="BIGINT"):
            upsert_song(conn, too_large)
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS

        # create_or_replace_deck also rejects out-of-range track_ids before SQL.
        with pytest.raises(ValueError, match="BIGINT"):
            create_or_replace_deck(conn, "bad-id-deck", "src", [2**63])
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS

        conn.commit()

    with psycopg.connect(clean_db) as verify_conn:
        rows = verify_conn.execute("SELECT track_id FROM songs ORDER BY track_id").fetchall()
        assert rows == [(-(2**63),), (2**63 - 1,)]


def test_upsert_song_constraint_failure_preserves_caller_transaction(
    clean_db: str,
) -> None:
    with psycopg.connect(clean_db, autocommit=True) as admin_conn:
        admin_conn.execute(
            "ALTER TABLE songs ADD CONSTRAINT songs_genre_len_chk CHECK (char_length(genre) <= 20)"
        )

    try:
        s1 = _make_song(1001, genre="Pop")
        bad_song = _make_song(1002, genre="A" * 25)
        s2 = _make_song(1003, genre="Rock")

        # 1. Failure after prior work in caller's transaction does not abort it.
        with psycopg.connect(clean_db) as conn:
            upsert_song(conn, s1)
            with pytest.raises(psycopg.errors.CheckViolation):
                upsert_song(conn, bad_song)
            assert conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS

            upsert_song(conn, s2)
            conn.commit()

        with psycopg.connect(clean_db) as verify_conn:
            ids = verify_conn.execute("SELECT track_id FROM songs ORDER BY track_id").fetchall()
            assert ids == [(1001,), (1003,)]

        # 2. Failure as the first statement on an IDLE autocommit=False connection
        #    keeps the connection usable and preserves caller transaction ownership.
        with psycopg.connect(clean_db) as conn:
            with pytest.raises(psycopg.errors.CheckViolation):
                upsert_song(conn, bad_song)
            s3 = _make_song(1004, genre="Jazz")
            upsert_song(conn, s3)
            # Not committed until caller explicitly commits.
            with psycopg.connect(clean_db) as other_conn:
                assert (
                    other_conn.execute("SELECT track_id FROM songs WHERE track_id = 1004").fetchone()
                    is None
                )
            conn.commit()

        with psycopg.connect(clean_db) as verify_conn:
            assert (
                verify_conn.execute("SELECT track_id FROM songs WHERE track_id = 1004").fetchone()
                == (1004,)
            )
    finally:
        with psycopg.connect(clean_db, autocommit=True) as admin_conn:
            admin_conn.execute("ALTER TABLE songs DROP CONSTRAINT IF EXISTS songs_genre_len_chk")


def test_direct_sql_cannot_modify_frozen_deck_membership_or_order(
    db_conn: psycopg.Connection,
) -> None:
    for tid in (10, 20, 30):
        upsert_song(db_conn, _make_song(tid))
    create_or_replace_deck(db_conn, "frozen-direct", "chart-v1", [10, 20])
    freeze_deck(db_conn, "frozen-direct")
    db_conn.commit()

    deck_id = db_conn.execute(
        "SELECT id FROM decks WHERE name = 'frozen-direct'"
    ).fetchone()[0]

    with db_conn.transaction():
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute(
                    "INSERT INTO deck_songs (deck_id, track_id, position) VALUES (%s, %s, %s)",
                    (deck_id, 30, 2),
                )
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute(
                    "UPDATE deck_songs SET position = 99 WHERE deck_id = %s AND track_id = %s",
                    (deck_id, 10),
                )
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute(
                    "UPDATE deck_songs SET track_id = %s WHERE deck_id = %s AND track_id = %s",
                    (30, deck_id, 10),
                )
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute(
                    "DELETE FROM deck_songs WHERE deck_id = %s AND track_id = %s",
                    (deck_id, 10),
                )

    assert [s.track_id for s in get_deck(db_conn, "frozen-direct")] == [10, 20]


def test_direct_sql_cannot_move_members_into_or_out_of_frozen_deck(
    db_conn: psycopg.Connection,
) -> None:
    for tid in (10, 20, 30):
        upsert_song(db_conn, _make_song(tid))
    create_or_replace_deck(db_conn, "frozen-d", "chart-v1", [10])
    create_or_replace_deck(db_conn, "open-d", "manual", [20])
    freeze_deck(db_conn, "frozen-d")
    db_conn.commit()

    frozen_id = db_conn.execute("SELECT id FROM decks WHERE name = 'frozen-d'").fetchone()[0]
    open_id = db_conn.execute("SELECT id FROM decks WHERE name = 'open-d'").fetchone()[0]

    with db_conn.transaction():
        # Moving member OUT of frozen deck into non-frozen deck must fail.
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute(
                    "UPDATE deck_songs SET deck_id = %s, position = 1 WHERE deck_id = %s AND track_id = 10",
                    (open_id, frozen_id),
                )
        # Moving member INTO frozen deck from non-frozen deck must fail.
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute(
                    "UPDATE deck_songs SET deck_id = %s, position = 1 WHERE deck_id = %s AND track_id = 20",
                    (frozen_id, open_id),
                )

    assert [s.track_id for s in get_deck(db_conn, "frozen-d")] == [10]
    assert [s.track_id for s in get_deck(db_conn, "open-d")] == [20]


def test_direct_sql_cannot_unfreeze_mutate_or_delete_frozen_deck(
    db_conn: psycopg.Connection,
) -> None:
    upsert_song(db_conn, _make_song(10))
    create_or_replace_deck(db_conn, "frozen-parent", "chart-v1", [10])
    freeze_deck(db_conn, "frozen-parent")
    db_conn.commit()

    deck_id = db_conn.execute("SELECT id FROM decks WHERE name = 'frozen-parent'").fetchone()[0]

    with db_conn.transaction():
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute("UPDATE decks SET frozen = FALSE WHERE id = %s", (deck_id,))
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute("UPDATE decks SET source = 'tampered' WHERE id = %s", (deck_id,))
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute("UPDATE decks SET name = 'renamed' WHERE id = %s", (deck_id,))
        with pytest.raises(psycopg.errors.IntegrityError):
            with db_conn.transaction():
                db_conn.execute("DELETE FROM decks WHERE id = %s", (deck_id,))

    assert is_frozen(db_conn, "frozen-parent") is True
    assert [s.track_id for s in get_deck(db_conn, "frozen-parent")] == [10]


def test_non_frozen_deck_remains_modifiable_and_deletable(
    db_conn: psycopg.Connection,
) -> None:
    for tid in (10, 20, 30):
        upsert_song(db_conn, _make_song(tid))
    create_or_replace_deck(db_conn, "open-a", "v1", [10])
    create_or_replace_deck(db_conn, "open-b", "v1", [20])
    db_conn.commit()

    open_a_id = db_conn.execute("SELECT id FROM decks WHERE name = 'open-a'").fetchone()[0]
    open_b_id = db_conn.execute("SELECT id FROM decks WHERE name = 'open-b'").fetchone()[0]

    # Direct SQL insert, reorder, cross-deck move, and delete on non-frozen decks all work.
    db_conn.execute(
        "INSERT INTO deck_songs (deck_id, track_id, position) VALUES (%s, 30, 1)",
        (open_a_id,),
    )
    db_conn.execute(
        "UPDATE deck_songs SET deck_id = %s, position = 2 WHERE deck_id = %s AND track_id = 20",
        (open_a_id, open_b_id),
    )
    db_conn.commit()
    assert [s.track_id for s in get_deck(db_conn, "open-a")] == [10, 30, 20]

    # Deleting a non-frozen deck cascades cleanly to deck_songs.
    db_conn.execute("DELETE FROM decks WHERE id = %s", (open_a_id,))
    db_conn.commit()
    assert get_deck(db_conn, "open-a") == []


def test_concurrent_freeze_blocks_direct_sql_and_rejects_after_commit(
    clean_db: str,
) -> None:
    with psycopg.connect(clean_db) as setup_conn:
        upsert_song(setup_conn, _make_song(1))
        upsert_song(setup_conn, _make_song(2))
        create_or_replace_deck(setup_conn, "race-direct", "v1", [1])
        setup_conn.commit()
        deck_id = setup_conn.execute(
            "SELECT id FROM decks WHERE name = 'race-direct'"
        ).fetchone()[0]

    # 1. Freeze holds row lock; concurrent direct SQL INSERT blocks and fails once frozen.
    freeze_conn = psycopg.connect(clean_db)
    insert_started = threading.Event()
    insert_finished = threading.Event()
    insert_errors: list[Exception] = []

    def run_direct_insert() -> None:
        with psycopg.connect(clean_db, autocommit=True) as conn:
            insert_started.set()
            try:
                conn.execute(
                    "INSERT INTO deck_songs (deck_id, track_id, position) VALUES (%s, 2, 1)",
                    (deck_id,),
                )
            except Exception as exc:  # noqa: BLE001
                insert_errors.append(exc)
            finally:
                insert_finished.set()

    try:
        freeze_deck(freeze_conn, "race-direct")
        thread = threading.Thread(target=run_direct_insert)
        thread.start()
        assert insert_started.wait(timeout=5.0)
        time.sleep(0.15)
        assert not insert_finished.is_set()

        freeze_conn.commit()
        thread.join(timeout=5.0)
        assert insert_finished.is_set()
    finally:
        freeze_conn.close()

    assert len(insert_errors) == 1
    assert isinstance(insert_errors[0], psycopg.errors.IntegrityError)

    with psycopg.connect(clean_db) as verify_conn:
        assert [s.track_id for s in get_deck(verify_conn, "race-direct")] == [1]


def test_concurrent_direct_sql_modification_completes_before_freeze(
    clean_db: str,
) -> None:
    with psycopg.connect(clean_db) as setup_conn:
        upsert_song(setup_conn, _make_song(1))
        upsert_song(setup_conn, _make_song(2))
        create_or_replace_deck(setup_conn, "race-direct-2", "v1", [1])
        setup_conn.commit()
        deck_id = setup_conn.execute(
            "SELECT id FROM decks WHERE name = 'race-direct-2'"
        ).fetchone()[0]

    sql_conn = psycopg.connect(clean_db)
    freeze_started = threading.Event()
    freeze_finished = threading.Event()
    freeze_errors: list[Exception] = []

    def run_freeze() -> None:
        with psycopg.connect(clean_db, autocommit=True) as conn:
            freeze_started.set()
            try:
                freeze_deck(conn, "race-direct-2")
            except Exception as exc:  # noqa: BLE001
                freeze_errors.append(exc)
            finally:
                freeze_finished.set()

    try:
        sql_conn.execute(
            "INSERT INTO deck_songs (deck_id, track_id, position) VALUES (%s, 2, 1)",
            (deck_id,),
        )
        thread = threading.Thread(target=run_freeze)
        thread.start()
        assert freeze_started.wait(timeout=5.0)
        time.sleep(0.15)
        assert not freeze_finished.is_set()

        sql_conn.commit()
        thread.join(timeout=5.0)
        assert freeze_finished.is_set()
    finally:
        sql_conn.close()

    assert freeze_errors == []
    with psycopg.connect(clean_db) as verify_conn:
        assert is_frozen(verify_conn, "race-direct-2") is True
        assert [s.track_id for s in get_deck(verify_conn, "race-direct-2")] == [1, 2]


def test_concurrent_opposite_cross_deck_moves_do_not_deadlock(
    clean_db: str,
) -> None:
    with psycopg.connect(clean_db) as setup_conn:
        upsert_song(setup_conn, _make_song(1))
        upsert_song(setup_conn, _make_song(2))
        create_or_replace_deck(setup_conn, "deck-a", "v1", [1])
        create_or_replace_deck(setup_conn, "deck-b", "v1", [2])
        setup_conn.commit()
        deck_a_id = setup_conn.execute(
            "SELECT id FROM decks WHERE name = 'deck-a'"
        ).fetchone()[0]
        deck_b_id = setup_conn.execute(
            "SELECT id FROM decks WHERE name = 'deck-b'"
        ).fetchone()[0]

    # Hold lock on deck-a while worker 2 tries to move deck-b -> deck-a,
    # and worker 1 moves deck-a -> deck-b, testing canonical lock ordering.
    conn_ab = psycopg.connect(clean_db)
    conn_ba = psycopg.connect(clean_db)
    try:
        # Both workers synchronize before executing opposite-direction cross-deck moves.
        barrier = threading.Barrier(2)
        errors: list[Exception] = []

        def move_a_to_b() -> None:
            try:
                barrier.wait(timeout=5.0)
                conn_ab.execute(
                    "UPDATE deck_songs SET deck_id = %s, position = 10 WHERE deck_id = %s AND track_id = 1",
                    (deck_b_id, deck_a_id),
                )
                conn_ab.commit()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        def move_b_to_a() -> None:
            try:
                barrier.wait(timeout=5.0)
                conn_ba.execute(
                    "UPDATE deck_songs SET deck_id = %s, position = 10 WHERE deck_id = %s AND track_id = 2",
                    (deck_a_id, deck_b_id),
                )
                conn_ba.commit()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t1 = threading.Thread(target=move_a_to_b)
        t2 = threading.Thread(target=move_b_to_a)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
    finally:
        conn_ab.close()
        conn_ba.close()

    assert errors == []
    with psycopg.connect(clean_db) as verify_conn:
        assert [s.track_id for s in get_deck(verify_conn, "deck-a")] == [2]
        assert [s.track_id for s in get_deck(verify_conn, "deck-b")] == [1]


def test_schema_sql_is_idempotent_on_existing_database_with_frozen_deck(
    db_conn: psycopg.Connection,
) -> None:
    upsert_song(db_conn, _make_song(10))
    create_or_replace_deck(db_conn, "existing-frozen", "v1", [10])
    freeze_deck(db_conn, "existing-frozen")
    db_conn.commit()

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    db_conn.execute(schema_sql)
    db_conn.commit()

    assert is_frozen(db_conn, "existing-frozen") is True
    assert [s.track_id for s in get_deck(db_conn, "existing-frozen")] == [10]


def test_frozen_deck_triggers_resist_search_path_and_temp_table_shadowing(
    db_conn: psycopg.Connection,
) -> None:
    upsert_song(db_conn, _make_song(10))
    upsert_song(db_conn, _make_song(20))
    create_or_replace_deck(db_conn, "ns-frozen", "v1", [10])
    freeze_deck(db_conn, "ns-frozen")
    db_conn.commit()

    deck_id = db_conn.execute(
        "SELECT id FROM public.decks WHERE name = 'ns-frozen'"
    ).fetchone()[0]

    # Create a rogue pg_temp.decks table and switch search_path to shadow `decks`.
    db_conn.execute(
        "CREATE TEMP TABLE decks (id INTEGER, frozen BOOLEAN) ON COMMIT DROP"
    )
    db_conn.execute("INSERT INTO pg_temp.decks (id, frozen) VALUES (%s, FALSE)", (deck_id,))
    db_conn.execute("SET LOCAL search_path = pg_temp, public")

    # Also verify trigger function has an explicit safe search_path configured.
    proconfig = db_conn.execute(
        """
        SELECT p.proconfig
        FROM pg_catalog.pg_proc AS p
        JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public'
          AND p.proname = 'prevent_frozen_deck_songs_modification'
        """
    ).fetchone()
    assert proconfig is not None
    assert proconfig[0] is not None
    assert any(entry.startswith("search_path=") for entry in proconfig[0])

    with pytest.raises(psycopg.errors.IntegrityError):
        with db_conn.transaction():
            db_conn.execute(
                "INSERT INTO public.deck_songs (deck_id, track_id, position) VALUES (%s, 20, 1)",
                (deck_id,),
            )

    with pytest.raises(psycopg.errors.IntegrityError):
        with db_conn.transaction():
            db_conn.execute(
                "DELETE FROM public.deck_songs WHERE deck_id = %s AND track_id = 10",
                (deck_id,),
            )

    with pytest.raises(psycopg.errors.IntegrityError):
        with db_conn.transaction():
            db_conn.execute(
                "UPDATE public.decks SET frozen = FALSE WHERE id = %s",
                (deck_id,),
            )

    db_conn.rollback()
    assert [s.track_id for s in get_deck(db_conn, "ns-frozen")] == [10]


def test_repo_module_exposes_required_functions() -> None:
    assert callable(repo.upsert_song)
    assert callable(repo.create_or_replace_deck)
    assert callable(repo.get_deck)
    assert callable(repo.freeze_deck)
    assert callable(repo.is_frozen)
