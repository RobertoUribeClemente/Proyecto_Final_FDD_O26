"""Exercise the module entry point and CLI wiring without external services."""

import json
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import psycopg
import pytest

from harness.audit import auditoria_mazo
from heardle.db import repo
from heardle.models import Song
from heardle.pipeline import __main__ as cli
from test_pipeline import DECK, _chart, _lookup, _mock_apple
from test_repo import _isolated_test_db, clean_db


def test_module_help() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "heardle.pipeline", "--help"],
        capture_output=True, text=True, check=True,
    )
    assert all(command in result.stdout for command in ("build", "freeze", "export-seed"))


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "required"),
        (["freeze"], "--deck"),
        (["export-seed", "--deck", DECK], "--out"),
        (["build", "--deck", DECK, "--limit", "0"], "positive integer"),
        (
            ["build", "--deck", DECK, "--limit", "50", "--track-ids", "ids.json"],
            "not allowed with argument",
        ),
    ],
)
def test_invalid_arguments(args: list[str], message: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(args)
    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


def test_missing_database_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert cli.main(["freeze", "--deck", DECK]) == 1
    assert "DATABASE_URL" in capsys.readouterr().err


def test_connection_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dsn = "postgresql://test@localhost/test"
    connect = Mock(side_effect=psycopg.OperationalError("connection refused"))
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setattr(cli.psycopg, "connect", connect)

    assert cli.main(["freeze", "--deck", DECK]) == 1
    connect.assert_called_once_with(dsn)
    result = capsys.readouterr()
    assert "connection refused" in result.err
    assert result.out == ""


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        (None, "No such file"),
        ("[1,", "Expecting value"),
        ("{}", "non-empty JSON array"),
        ("[]", "non-empty JSON array"),
        ('[1, "2"]', "position 2"),
        ("[true]", "positive BIGINT integer"),
        ("[1.0]", "positive BIGINT integer"),
        ("[0]", "positive BIGINT integer"),
        ("[-1]", "positive BIGINT integer"),
        ("[9223372036854775808]", "positive BIGINT integer"),
    ],
)
def test_invalid_track_id_file_fails_before_opening_connections(
    contents: str | None,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "ids.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://test@localhost/test")
    connect = Mock()
    apple = Mock()
    monkeypatch.setattr(cli.psycopg, "connect", connect)
    monkeypatch.setattr(cli, "AppleClient", apple)

    assert cli.main(["build", "--deck", DECK, "--track-ids", str(path)]) == 1
    assert message in capsys.readouterr().err
    connect.assert_not_called()
    apple.assert_not_called()


def test_build_freeze_and_export(
    clean_db: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    yonaguni: dict[str, Any],
) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_db)
    monkeypatch.setenv("S3_BUCKET", "")
    monkeypatch.chdir(tmp_path)
    client, requests = _mock_apple(
        _chart(30, 10),
        {30: _lookup(yonaguni, 30, trackName="Tití Me Preguntó"), 10: _lookup(yonaguni, 10)},
    )
    apple = Mock(return_value=client)
    monkeypatch.setattr(cli, "AppleClient", apple)
    build_args = ["build", "--deck", DECK, "--country", "us", "--limit", "25"]

    assert cli.main(build_args) == 0
    assert "2 song(s)" in capsys.readouterr().out
    apple.assert_called_once_with(country="us", chart_limit=25)
    assert requests == ["chart", "lookup-30", "lookup-10"]
    assert len(list(Path("data/raw").glob("*/*/*.json"))) == 3

    assert cli.main(["freeze", "--deck", DECK]) == 0
    assert "Froze deck" in capsys.readouterr().out
    with psycopg.connect(clean_db) as conn:
        assert repo.is_frozen(conn, DECK)
        songs = repo.get_deck(conn, DECK)

    assert cli.main(["build", "--deck", DECK]) == 1
    assert "is frozen" in capsys.readouterr().err
    apple.assert_called_with(country="mx", chart_limit=50)
    assert requests == ["chart", "lookup-30", "lookup-10"]

    out = tmp_path / "data" / "seed" / "deck.json"
    assert cli.main(["export-seed", "--deck", DECK, "--out", str(out)]) == 0
    assert str(out) in capsys.readouterr().out
    assert stat.S_IMODE(out.stat().st_mode) == 0o644
    raw = out.read_text(encoding="utf-8")
    seed = json.loads(raw)
    assert seed.keys() == {"deck", "songs"}
    assert seed["deck"] == DECK
    assert [song["track_id"] for song in seed["songs"]] == [30, 10]
    assert [Song.model_validate(song) for song in seed["songs"]] == songs
    first = seed["songs"][0]
    assert first.keys() == Song.model_fields.keys()
    assert first["release_date"] == songs[0].release_date.isoformat()
    assert first["aliases"] == list(songs[0].aliases)
    assert first["explicit"] is songs[0].explicit
    assert "Tití Me Preguntó" in raw

    assert cli.main(["export-seed", "--deck", DECK, "--out", str(out.parent)]) == 1
    assert "Error (export-seed)" in capsys.readouterr().err
    assert list(out.parent.iterdir()) == [out]
    assert out.read_text(encoding="utf-8") == raw


def test_curated_build_freeze_audit_and_export(
    clean_db: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    yonaguni: dict[str, Any],
) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_db)
    monkeypatch.setenv("S3_BUCKET", "")
    monkeypatch.chdir(tmp_path)
    deck = "curado"
    path = tmp_path / "ids.json"
    path.write_text("[30, 10, 30]", encoding="utf-8")
    client, requests = _mock_apple(
        _chart(), {30: _lookup(yonaguni, 30), 10: _lookup(yonaguni, 10, trackName="Otra canción")},
        country="us",
    )
    apple = Mock(return_value=client)
    monkeypatch.setattr(cli, "AppleClient", apple)
    build_args = ["build", "--deck", deck, "--country", "us", "--track-ids", str(path)]

    assert cli.main(build_args) == 0
    manifest, = Path("data/raw").glob("*/*/curated-input.json")
    assert manifest.parent.name in capsys.readouterr().out
    assert json.loads(manifest.read_text(encoding="utf-8")) == {
        "deck": deck, "country": "us", "track_ids": [30, 10, 30]
    }
    apple.assert_called_once_with(country="us", chart_limit=50)
    assert cli.main(["freeze", "--deck", deck]) == 0
    assert cli.main(build_args) == 1
    assert "is frozen" in capsys.readouterr().err
    assert requests == ["lookup-30", "lookup-10"]

    with psycopg.connect(clean_db) as conn:
        assert repo.is_frozen(conn, deck)
        assert auditoria_mazo(conn, deck)
        songs = repo.get_deck(conn, deck)

    out = tmp_path / "seed.json"
    assert cli.main(["export-seed", "--deck", deck, "--out", str(out)]) == 0
    seed = json.loads(out.read_text(encoding="utf-8"))
    assert seed["deck"] == deck
    assert [song["track_id"] for song in seed["songs"]] == [30, 10]
    assert [Song.model_validate(entry) for entry in seed["songs"]] == songs


def test_missing_deck_fails_without_creating_seed(
    clean_db: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_db)
    out = tmp_path / "seed.json"

    assert cli.main(["freeze", "--deck", DECK]) == 1
    assert "does not exist" in capsys.readouterr().err
    assert cli.main(["export-seed", "--deck", DECK, "--out", str(out)]) == 1
    assert "does not exist or has no songs" in capsys.readouterr().err
    assert not out.exists()
