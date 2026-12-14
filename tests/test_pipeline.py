"""Exercise deck ingestion with mocked Apple HTTP and disposable PostgreSQL."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from conftest import make_song
from heardle.apple.client import AppleClient, AppleResponseError
from heardle.db import repo
from heardle.pipeline import build_deck
from heardle.pipeline.raw_store import RawStore
from test_repo import _isolated_test_db, clean_db

DECK = "most-played-mx"


def _chart(*track_ids: int) -> dict[str, Any]:
    return {
        "feed": {
            "title": "Most Played",
            "results": [
                {"id": str(track_id), "name": f"Chart title {track_id}", "artistName": "Artist"}
                for track_id in track_ids
            ],
        },
        "extra": {"country": "mx"},
    }


def _lookup(template: dict[str, Any], track_id: int, **fields: Any) -> dict[str, Any]:
    result = {**template["results"][0], "trackId": track_id, **fields}
    return {"resultCount": 1, "results": [result], "extra": ["canción"]}


def _mock_apple(
    chart: dict[str, Any], lookups: dict[int, dict[str, Any]], *, country: str = "mx"
) -> tuple[AppleClient, list[str]]:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "rss.marketingtools.apple.com":
            requests.append("chart")
            return httpx.Response(200, json=chart)
        assert request.url.host == "itunes.apple.com"
        assert request.url.path == "/lookup"
        assert request.url.params["country"] == country
        track_id = int(request.url.params["id"])
        requests.append(f"lookup-{track_id}")
        return httpx.Response(200, json=lookups[track_id])

    return AppleClient(country=country, transport=httpx.MockTransport(handler), min_interval=0), requests


@pytest.fixture
def store(tmp_path: Path) -> RawStore:
    return RawStore(tmp_path, s3_bucket="")


def _saved_responses(store: RawStore) -> dict[str, Any]:
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in store.local_dir.glob(f"*/{store.run_id}/*.json")
    }


def test_build_persists_validated_songs_in_chart_order(
    clean_db: str, store: RawStore, yonaguni: dict[str, Any]
) -> None:
    chart = _chart(30, 10, 30, 20, 10)
    lookups = {
        30: _lookup(yonaguni, 30, trackName="Tití Me Preguntó (Live)"),
        10: _lookup(yonaguni, 10),
        20: _lookup(yonaguni, 20),
    }
    lookups[30]["results"].append({"trackId": 999, "extra": "unused result"})
    client, requests = _mock_apple(chart, lookups)

    with client, psycopg.connect(clean_db) as conn:
        assert build_deck(DECK, client, store, conn) == 3
        with psycopg.connect(clean_db) as reader:
            songs = repo.get_deck(reader, DECK)

    assert requests == ["chart", "lookup-30", "lookup-10", "lookup-20"]
    assert [song.track_id for song in songs] == [30, 10, 20]
    assert songs[0].track_name == "Tití Me Preguntó (Live)"
    assert songs[0].answer_title == "Tití Me Preguntó"
    assert songs[0].aliases == ("titi me pregunto", "titi me pregunto live")
    assert _saved_responses(store) == {
        "chart": chart,
        **{f"lookup-{track_id}": payload for track_id, payload in lookups.items()},
    }
    assert len(list(store.local_dir.glob(f"*/{store.run_id}"))) == 1


def test_curated_build_deduplicates_and_archives_in_input_order(
    clean_db: str, store: RawStore, yonaguni: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    track_ids = [30, 10, 30, 20, 50, 40, 60]
    lookups = {
        30: _lookup(yonaguni, 30, trackName="Canción - 2020 Remastered", artistName="Ártista Uno"),
        10: _lookup(yonaguni, 10, trackName="CANCION!", artistName="artista-uno"),
        20: _lookup(yonaguni, 20, trackName="Canción", artistName="Artista Dos"),
        50: _lookup(yonaguni, 50, trackName="Otra (Radio Edit)", previewUrl=None),
        40: _lookup(yonaguni, 40, trackName="Otra (Radio Edit)"),
        60: {"resultCount": 1, "results": ["invalid"]},
    }
    client, requests = _mock_apple(_chart(), lookups)

    with client, psycopg.connect(clean_db) as conn:
        assert build_deck(DECK, client, store, conn, track_ids=track_ids) == 3
        songs = repo.get_deck(conn, DECK)
        assert [song.track_id for song in songs] == [30, 20, 40]
        assert songs[0].track_name == "Canción - 2020 Remastered"
        assert songs[0].answer_title == "Canción"
        assert songs[2].track_name == "Otra (Radio Edit)"
        assert conn.execute("SELECT track_id FROM songs ORDER BY track_id").fetchall() == [
            (20,), (30,), (40,)
        ]
        assert conn.execute("SELECT source FROM decks").fetchone() == ("apple-curated",)

    assert requests == [f"lookup-{track_id}" for track_id in lookups]
    assert "Skipping track 10: same artist and title as track 30" in caplog.text
    assert _saved_responses(store) == {
        "curated-input": {"deck": DECK, "country": "mx", "track_ids": track_ids},
        **{f"lookup-{track_id}": payload for track_id, payload in lookups.items()},
    }
    assert len(list(store.local_dir.glob(f"*/{store.run_id}"))) == 1


def test_build_skips_logs_and_audits_empty_or_invalid_lookups(
    clean_db: str, store: RawStore, yonaguni: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    chart = _chart(10, 20, 30, 40, 50, 60, 70, 80)
    lookups = {
        10: {"resultCount": 0, "results": []},
        20: _lookup(yonaguni, 20),
        30: _lookup(yonaguni, 30, trackName=None),
        40: {"resultCount": 1, "results": ["malformed result"]},
        50: _lookup(yonaguni, 20),
        60: _lookup(yonaguni, 60, trackName="(Live)"),
        70: {"message": "no results list"},
        80: _lookup(yonaguni, 80),
    }
    del lookups[20]["results"][0]["previewUrl"]
    client, _ = _mock_apple(chart, lookups)

    with client, psycopg.connect(clean_db, autocommit=True) as conn:
        assert build_deck(DECK, client, store, conn) == 1
        assert [song.track_id for song in repo.get_deck(conn, DECK)] == [80]
        assert conn.execute("SELECT track_id FROM songs").fetchall() == [(80,)]

    assert [record.args[0] for record in caplog.records] == [10, 20, 30, 40, 50, 60, 70]
    assert "preview_url" in caplog.text
    assert _saved_responses(store) == {
        "chart": chart,
        **{f"lookup-{track_id}": payload for track_id, payload in lookups.items()},
    }


@pytest.mark.parametrize(
    ("track_ids", "existing_deck"),
    [
        pytest.param((), True, id="empty-chart-existing-deck"),
        pytest.param((1, 2), True, id="no-valid-lookups-existing-deck"),
        pytest.param((1, 2), False, id="no-valid-lookups-missing-deck"),
    ],
)
def test_build_rejects_zero_valid_songs(
    clean_db: str,
    store: RawStore,
    yonaguni: dict[str, Any],
    track_ids: tuple[int, ...],
    existing_deck: bool,
) -> None:
    chart = _chart(*track_ids)
    lookups = {
        1: _lookup(yonaguni, 1, previewUrl=None),
        2: {"resultCount": 0, "results": []},
    }
    client, _ = _mock_apple(chart, lookups)
    original = make_song("Original")

    with client, psycopg.connect(clean_db, autocommit=True) as conn:
        repo.upsert_song(conn, original)
        if existing_deck:
            repo.create_or_replace_deck(conn, DECK, "original", [original.track_id])

        with pytest.raises(ValueError, match=f"{DECK}.*no valid songs"):
            build_deck(DECK, client, store, conn)

        expected_decks = [(DECK, "original")] if existing_deck else []
        assert conn.execute("SELECT name, source FROM decks").fetchall() == expected_decks
        assert repo.get_deck(conn, DECK) == ([original] if existing_deck else [])
        assert conn.execute("SELECT track_id, track_name FROM songs").fetchall() == [
            (original.track_id, original.track_name)
        ]

    assert _saved_responses(store) == {
        "chart": chart,
        **{f"lookup-{track_id}": lookups[track_id] for track_id in track_ids},
    }


def test_build_rejects_frozen_deck_before_apple_or_storage(clean_db: str, store: RawStore) -> None:
    original = make_song("Original")
    client, requests = _mock_apple(_chart(), {})

    with client, psycopg.connect(clean_db, autocommit=True) as conn:
        repo.upsert_song(conn, original)
        repo.create_or_replace_deck(conn, DECK, "original", [original.track_id])
        repo.freeze_deck(conn, DECK)

        with pytest.raises(repo.FrozenDeckError, match=DECK):
            build_deck(DECK, client, store, conn)

        assert repo.get_deck(conn, DECK) == [original]
    assert requests == []
    assert _saved_responses(store) == {}


def test_build_audits_malformed_chart_and_aborts(clean_db: str, store: RawStore) -> None:
    chart = {"feed": {"results": None}, "extra": "unexpected response"}
    client, requests = _mock_apple(chart, {})

    with client, psycopg.connect(clean_db, autocommit=True) as conn:
        with pytest.raises(AppleResponseError, match="Chart response"):
            build_deck(DECK, client, store, conn)
        assert conn.execute("SELECT COUNT(*) FROM decks").fetchone() == (0,)

    assert requests == ["chart"]
    assert _saved_responses(store) == {"chart": chart}


@pytest.mark.parametrize("curated", [False, True], ids=["chart", "curated"])
@pytest.mark.parametrize("existing", [False, True])
def test_build_rolls_back_songs_and_deck_on_membership_failure(
    clean_db: str, store: RawStore, yonaguni: dict[str, Any], existing: bool, curated: bool
) -> None:
    chart = _chart(1, 13)
    lookups = {
        1: _lookup(yonaguni, 1),
        13: _lookup(yonaguni, 13, trackName="Another song"),
    }
    client, _ = _mock_apple(chart, lookups)
    original = make_song("Original")
    unrelated = make_song("Unrelated pending song", track_id=99)

    with client, psycopg.connect(clean_db) as conn:
        if existing:
            repo.upsert_song(conn, original)
            repo.create_or_replace_deck(conn, DECK, "original", [original.track_id])
            conn.commit()

        conn.execute("ALTER TABLE deck_songs ADD CHECK (track_id <> 13)")
        repo.upsert_song(conn, unrelated)
        with pytest.raises(psycopg.errors.CheckViolation):
            build_deck(DECK, client, store, conn, track_ids=[1, 13] if curated else None)

        assert repo.get_deck(conn, DECK) == ([original] if existing else [])
        expected_decks = [("original",)] if existing else []
        assert conn.execute("SELECT source FROM decks").fetchall() == expected_decks
        expected_ids = [(1,), (99,)] if existing else [(99,)]
        stored_ids = conn.execute("SELECT track_id FROM songs ORDER BY track_id").fetchall()
        assert stored_ids == expected_ids
        conn.rollback()

    expected = {"lookup-1": lookups[1], "lookup-13": lookups[13]}
    if curated:
        expected["curated-input"] = {"deck": DECK, "country": "mx", "track_ids": [1, 13]}
    else:
        expected["chart"] = chart
    assert _saved_responses(store) == expected


@pytest.mark.parametrize("failed_response", ["chart", "lookup-2"])
def test_storage_failure_aborts_build_and_keeps_previous_data(
    clean_db: str,
    store: RawStore,
    yonaguni: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    failed_response: str,
) -> None:
    chart = _chart(1, 2)
    lookups = {track_id: _lookup(yonaguni, track_id) for track_id in (1, 2)}
    client, requests = _mock_apple(chart, lookups)
    original = make_song("Original")
    save = store.save

    def fail_selected_response(name: str, payload: dict[str, Any], run_date: date) -> str:
        if name == failed_response:
            raise OSError("storage unavailable")
        return save(name, payload, run_date)

    monkeypatch.setattr(store, "save", fail_selected_response)

    with client, psycopg.connect(clean_db, autocommit=True) as conn:
        repo.upsert_song(conn, original)
        repo.create_or_replace_deck(conn, DECK, "original", [original.track_id])

        with pytest.raises(OSError, match="storage unavailable"):
            build_deck(DECK, client, store, conn)

        assert repo.get_deck(conn, DECK) == [original]
        assert conn.execute("SELECT track_id FROM songs").fetchall() == [(1,)]

    if failed_response == "chart":
        assert requests == ["chart"]
        assert _saved_responses(store) == {}
    else:
        assert requests == ["chart", "lookup-1", "lookup-2"]
        assert _saved_responses(store) == {"chart": chart, "lookup-1": lookups[1]}
