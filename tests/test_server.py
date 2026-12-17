"""HTTP and WebSocket server, with a fake deck and no Apple, Postgres or Redis."""

import asyncio
import json
import time
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import psycopg
import pytest
from fastapi import WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient

from conftest import make_song, make_wikimedia_song
from heardle import DEFAULT_DECK
from heardle.audio.provider import AudioUnavailable, MockProvider, OffProvider
from heardle.db import repo
from heardle.models import Song
from heardle.server import SEED_PATH, Connection, FinishedGame, Lobby, Timing, create_app
from test_repo import _isolated_test_db, clean_db  # noqa: F401  (fixtures)

TITLES = ["Amanecer", "Bolero Triste", "Carretera", "Diluvio", "Estrella Fugaz", "Fuego Lento"]
DECK = [make_song(title, track_id=9_000_000 + i) for i, title in enumerate(TITLES)]
WIKIMEDIA_DECK = [make_wikimedia_song(title, track_id=-1 - i) for i, title in enumerate(TITLES)]
FAST = Timing(start_delay=0.0, reveal_seconds=0.05, tick_seconds=0.01, guess_cooldown=0.0)
CLIP = b"fake-mp3"


class FakeProvider:
    """Records the songs asked for and fails the first `failures` times."""

    source = "mock"

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.songs: list[Song] = []

    async def clip(self, song: Song, seconds: float = 15.0) -> bytes:
        self.songs.append(song)
        if len(self.songs) <= self.failures:
            raise AudioUnavailable("down")
        return CLIP


class Recorder:
    def __init__(self) -> None:
        self.games: list[FinishedGame] = []
        self.scores: list[tuple[str, dict[str, int]]] = []

    async def save_game(self, game: FinishedGame) -> None:
        self.games.append(game)

    async def save_scores(self, code: str, scores: dict[str, int]) -> None:
        self.scores.append((code, scores))


async def ignore(*_: object) -> None:
    return None


def client_for(provider: Any = None, *, deck: list[Song] = DECK, **kwargs: Any) -> TestClient:
    async def load_deck() -> list[Song]:
        return deck

    options: dict[str, Any] = {"timing": FAST, "save_game": ignore, "save_scores": ignore}
    options.update(kwargs)
    return TestClient(
        create_app(provider=provider or FakeProvider(), load_deck=load_deck, **options)
    )


def until(ws: Any, kind: str) -> dict[str, Any]:
    """Next message of the given type, discarding earlier ones."""
    while True:
        message = ws.receive_json()
        if message["type"] == kind:
            return message
        assert message["type"] != "error" or kind == "error", message


def new_room(client: TestClient) -> str:
    response = client.post("/rooms")
    assert response.status_code == 200
    return response.json()["code"]


def join(ws: Any, name: str) -> dict[str, Any]:
    ws.send_json({"type": "join", "name": name})
    return until(ws, "lobby")


def play(
    client: TestClient, body: Callable[[str, Any, Any, dict[str, Any]], None]
) -> None:
    """Run `body(code, ana, beto, round_start)` in a two-player game."""
    with client:
        code = new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                ana.send_json({"type": "start"})
                body(code, ana, beto, until(ana, "round_start"))


def both_guess(ana: Any, beto: Any, title: str) -> None:
    for ws in (ana, beto):
        ws.send_json({"type": "guess", "text": title})


# --- HTTP -------------------------------------------------------------------


def test_health() -> None:
    with client_for() as client:
        assert client.get("/health").json() == {"ok": True}


def test_room_code_is_four_letters() -> None:
    with client_for() as client:
        code = new_room(client)
    assert len(code) == 4 and code.isascii() and code.isupper() and code.isalpha()


def test_room_needs_a_deck_with_enough_songs() -> None:
    with client_for(deck=DECK[:4]) as client:
        assert client.post("/rooms").status_code == 503


@pytest.mark.parametrize(
    ("source", "deck"),
    [
        ("apple", WIKIMEDIA_DECK),
        ("wikimedia", DECK),
        ("wikimedia", [*WIKIMEDIA_DECK[:5], DECK[5]]),
    ],
)
def test_deck_from_another_source_is_a_503_that_the_log_explains(
    source: str, deck: list[Song], caplog: pytest.LogCaptureFixture
) -> None:
    """Better than rounds without sound in the middle of a game."""
    provider = FakeProvider()
    provider.source = source
    with client_for(provider, deck=deck) as client:
        assert client.post("/rooms").status_code == 503
    assert f"AUDIO_PROVIDER={source}" in caplog.text


@pytest.mark.parametrize("source", ["mock", "off"])
def test_sources_without_songs_accept_any_deck(source: str) -> None:
    provider = FakeProvider()
    provider.source = source
    with client_for(provider, deck=WIKIMEDIA_DECK) as client:
        new_room(client)


def test_static_files_are_served_at_root(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1>hola</h1>", encoding="utf-8")
    with client_for(static_dir=tmp_path) as client:
        assert "hola" in client.get("/").text
        assert client.get("/health").json() == {"ok": True}


@pytest.mark.parametrize("path", ["/", "/?sala=ABCD", "/app.js"])
def test_page_files_are_revalidated_on_every_load(tmp_path: Path, path: str) -> None:
    """Without it, Safari kept an old app.js after a deploy and the game broke."""
    (tmp_path / "index.html").write_text("<h1>hola</h1>", encoding="utf-8")
    (tmp_path / "app.js").write_text("// app", encoding="utf-8")
    with client_for(static_dir=tmp_path) as client:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"
        etag = response.headers["etag"]
        # no-cache still lets the browser keep the file: an unchanged one costs a 304.
        assert client.get(path, headers={"If-None-Match": etag}).status_code == 304


# --- Lobby ------------------------------------------------------------------


def test_unknown_room_sends_error() -> None:
    with client_for() as client, client.websocket_connect("/ws/ZZZZ") as ws:
        assert ws.receive_json()["type"] == "error"


def test_lobby_titles_has_more_than_game_songs() -> None:
    with client_for() as client:
        with client.websocket_connect(f"/ws/{new_room(client)}") as ws:
            lobby = join(ws, "ana")
    assert lobby["players"] == ["ana"]
    assert len(lobby["titles"]) > 5


@pytest.mark.parametrize("source", ["apple", "mock", "off", "wikimedia"])
def test_lobby_says_where_the_audio_comes_from(source: str) -> None:
    """The page credits iTunes only when the clips really are Apple's."""
    provider = FakeProvider()
    provider.source = source
    deck = WIKIMEDIA_DECK if source == "wikimedia" else DECK
    with client_for(provider, deck=deck) as client:
        with client.websocket_connect(f"/ws/{new_room(client)}") as ws:
            assert join(ws, "ana")["audio"] == source


def test_lobby_updates_when_players_come_and_go() -> None:
    with client_for() as client:
        code = new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                assert until(ana, "lobby")["players"] == ["ana", "beto"]
            assert until(ana, "lobby")["players"] == ["ana"]


def test_taken_name_can_be_retried_with_another() -> None:
    with client_for() as client:
        code = new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            with client.websocket_connect(f"/ws/{code}") as other:
                other.send_json({"type": "join", "name": " ana "})
                assert until(other, "error")
                assert join(other, "beto")["players"] == ["ana", "beto"]


def test_ping_returns_the_server_clock_before_joining() -> None:
    with client_for() as client, client.websocket_connect(f"/ws/{new_room(client)}") as ws:
        before = time.monotonic()
        ws.send_json({"type": "ping", "t": 1234.5})
        pong = until(ws, "pong")
        assert pong["t"] == 1234.5
        assert before <= pong["server_now"] <= time.monotonic()


@pytest.mark.parametrize("t", ["soon", None, "Infinity", "NaN"])
def test_ping_needs_a_finite_number(t: object) -> None:
    with client_for() as client, client.websocket_connect(f"/ws/{new_room(client)}") as ws:
        ws.send_json({"type": "ping", "t": t})
        assert until(ws, "error")["message"] == "Mensaje no válido."


def test_full_room_starts_and_reconnects_and_skips() -> None:
    timing = Timing(start_delay=0, reveal_seconds=5, skip_after=0, tick_seconds=0.01)
    provider = FakeProvider()
    with client_for(provider, timing=timing) as client, ExitStack() as stack:
        path = f"/ws/{new_room(client)}"
        players = [f"p{i}" for i in range(15)]
        sockets = []
        for i, name in enumerate(players):
            with_seat = ExitStack()
            stack.enter_context(with_seat)
            ws = with_seat.enter_context(client.websocket_connect(path))
            sockets.append(ws)
            assert join(ws, name)["players"] == players[:i + 1]
        assert client.get("/room-limits").json() == {"min_players": 2, "max_players": 15}
        host = sockets[0]
        with client.websocket_connect(path) as extra:
            extra.send_json({"type": "join", "name": "extra"})
            assert until(extra, "error")["message"] == "La sala está llena."
        host.send_json({"type": "start"})
        start = until(host, "round_start")
        assert start["round"] == 1

        with_seat.close()
        sockets[-1] = stack.enter_context(client.websocket_connect(path))
        lobby = join(sockets[-1], players[-1])
        assert lobby["players"] == players
        assert (lobby["min_players"], lobby["max_players"]) == (2, 15)
        assert until(sockets[-1], "round_start")["audio_url"] == start["audio_url"]

        title = provider.songs[0].answer_title
        for ws in sockets:
            ws.send_json({"type": "guess", "text": title})
            assert until(ws, "guess_result")["correct"]
        end = until(host, "round_end")
        assert set(end["results"]) == set(players)
        assert all(end["results"].values())
        started = time.monotonic()
        for ws in sockets[:-1]:
            ws.send_json({"type": "skip"})
        votes = until(host, "skipped")
        while len(votes["players"]) < 14:
            votes = until(host, "skipped")
        assert set(votes["players"]) == set(players[:-1])
        sockets[-1].send_json({"type": "skip"})
        assert set(until(host, "skipped")["players"]) == set(players)
        assert until(host, "round_start")["round"] == 2
        assert time.monotonic() - started < timing.reveal_seconds


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        '{"type": "nope"}',
        '{"type": "join", "name": "  "}',
        '{"type": "join", "name": "a\\u0000b"}',
        '{"type": "guess", "text": "before joining"}',
        '{"type": "start"}',
    ],
)
def test_bad_message_gets_error_and_keeps_the_connection(raw: str) -> None:
    with client_for() as client:
        with client.websocket_connect(f"/ws/{new_room(client)}") as ws:
            ws.send_text(raw)
            assert until(ws, "error")
            ws.send_bytes(b"\x00")
            assert until(ws, "error")
            assert join(ws, "ana")["players"] == ["ana"]


def test_start_needs_two_players_and_the_creator() -> None:
    with client_for() as client:
        code = new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            ana.send_json({"type": "start"})
            assert until(ana, "error")
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                beto.send_json({"type": "start"})
                assert until(beto, "error")
                ana.send_json({"type": "start"})
                assert until(beto, "round_start")["round"] == 1


# --- Rounds and anti-cheating -------------------------------------------------


def test_round_start_message_has_no_song_data() -> None:
    provider = FakeProvider()

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        assert set(start) == {
            "type", "round", "audio_url", "starts_at", "server_now", "duration"
        }
        song, raw = provider.songs[0], json.dumps(start, ensure_ascii=False)
        for secret in (song.answer_title, song.artist_name, str(song.track_id), song.preview_url):
            assert secret not in raw

    play(client_for(provider), body)


def test_audio_endpoint_no_store() -> None:
    client = client_for(MockProvider())

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        response = client.get(start["audio_url"])
        assert response.status_code == 200
        assert response.headers["content-type"] == "audio/mpeg"
        assert response.headers["cache-control"] == "no-store"
        assert len(response.content) > 1000

    play(client, body)


def test_audio_is_fetched_once_per_round() -> None:
    provider = FakeProvider()
    client = client_for(provider)

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        assert client.get(start["audio_url"]).content == CLIP
        assert client.get(start["audio_url"]).content == CLIP
        assert len(provider.songs) == 1

    play(client, body)


def test_audio_token_expires_after_round() -> None:
    client = client_for(timing=Timing(0.0, 5.0, 0.01, round_seconds=0.2))

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        until(ana, "round_end")
        assert client.get(start["audio_url"]).status_code == 404

    play(client, body)


def test_unknown_audio_token_is_404() -> None:
    client = client_for()

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        assert client.get("/audio/nope").status_code == 404
        assert client.get("/audio/ñ").status_code == 404

    play(client, body)


def test_guess_before_the_round_starts_does_not_count() -> None:
    provider = FakeProvider()

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        assert start["starts_at"] - start["server_now"] == pytest.approx(30.0, abs=0.5)
        ana.send_json({"type": "guess", "text": provider.songs[0].answer_title})
        result = until(ana, "guess_result")
        assert (result["correct"], result["points"]) == (False, 0)

    play(client_for(provider, timing=Timing(30.0, 0.05, 0.01)), body)


def test_correct_guess_is_announced_without_the_title() -> None:
    provider = FakeProvider()

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        title = provider.songs[0].answer_title
        ana.send_json({"type": "guess", "text": "nada que ver"})
        assert until(ana, "guess_result")["correct"] is False
        ana.send_json({"type": "guess", "text": title})
        result = until(ana, "guess_result")
        assert result["correct"] is True and result["points"] > 1000
        scored = until(beto, "player_scored")
        assert scored == {"type": "player_scored", "player": "ana", "points": result["points"]}

    play(client_for(provider), body)


def test_round_end_reveals_attribution_fields() -> None:
    provider = FakeProvider()

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        song = provider.songs[0]
        both_guess(ana, beto, song.answer_title)
        end = until(ana, "round_end")
        assert end["title"] == song.track_name
        assert end["artist"] == song.artist_name
        assert end["artwork_url"] == song.artwork_url
        assert end["track_view_url"] == song.track_view_url
        assert set(end["results"]) == {"ana", "beto"}
        assert end["scores"] == end["results"]
        assert (end["credit"], end["license"]) == ("", "")

    play(client_for(provider), body)


def test_credit_and_license_are_only_sent_with_the_answer() -> None:
    """The performer could give the piece away."""

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        assert not {"credit", "license"} & start.keys()
        both_guess(ana, beto, "x")
        while (message := ana.receive_json())["type"] != "round_end":
            assert not {"credit", "license"} & message.keys()
        assert (message["credit"], message["license"]) == ("Orquesta de Prueba", "CC0")

    timing = Timing(
        start_delay=0.0, reveal_seconds=0.05, tick_seconds=0.01, guess_cooldown=0.0,
        round_seconds=0.2,
    )
    play(client_for(deck=WIKIMEDIA_DECK, timing=timing), body)


def test_full_game_is_played_and_saved() -> None:
    provider, recorder = FakeProvider(), Recorder()
    client = client_for(
        provider, save_game=recorder.save_game, save_scores=recorder.save_scores
    )
    codes: list[str] = []

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        codes.append(code)
        for number in range(1, 6):
            assert start["round"] == number
            both_guess(ana, beto, provider.songs[-1].answer_title)
            until(ana, "round_end")
            if number < 5:
                start = until(ana, "round_start")
        end = until(ana, "game_end")
        assert end["scores"]["ana"] > 4000 and end["scores"]["beto"] > 4000
        assert recorder.scores[-1] == (code, end["scores"])

    play(client, body)
    assert len({song.track_id for song in provider.songs}) == 5
    (game,) = recorder.games
    assert game.room_code == codes[0]
    assert game.started_at <= game.ended_at
    assert len(game.guesses) == 10
    assert {g.round for g in game.guesses} == {1, 2, 3, 4, 5}
    assert all(g.correct and 0 <= g.elapsed_ms <= 15_000 for g in game.guesses)


def test_storage_failures_do_not_stop_the_game() -> None:
    async def broken(*_: object) -> None:
        raise ConnectionError("database is down")

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        assert until(ana, "game_end")

    timing = Timing(0.0, 0.01, 0.01, round_seconds=0.05)
    play(client_for(timing=timing, save_game=broken, save_scores=broken), body)


# --- Audio failures -----------------------------------------------------------


def test_audio_failure_skips_song() -> None:
    provider = FakeProvider(failures=1)
    client = client_for(provider)

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        assert start["round"] == 1
        assert provider.songs[0] != provider.songs[1]
        assert client.get(start["audio_url"]).content == CLIP

    play(client, body)


@pytest.mark.parametrize("provider", [FakeProvider(failures=3), OffProvider()])
def test_three_audio_failures_send_error(provider: Any) -> None:
    with client_for(provider) as client:
        code = new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                ana.send_json({"type": "start"})
                for ws in (ana, beto):
                    assert until(ws, "error")["message"]
                    assert until(ws, "game_end")["scores"] == {"ana": 0, "beto": 0}
    if isinstance(provider, FakeProvider):
        assert len(provider.songs) == 3


# --- Disconnections -------------------------------------------------------------


@pytest.mark.parametrize("failure", [RuntimeError, WebSocketDisconnect, ValueError])
async def test_writer_failure_closes_the_connection_and_releases_the_seat(
    failure: type[Exception], caplog: pytest.LogCaptureFixture,
) -> None:
    async def load_deck() -> list[Song]:
        return DECK

    lobby = Lobby(FakeProvider(), load_deck, ignore, ignore, FAST)
    session = lobby.get(await lobby.create())
    assert session is not None
    read_blocked = asyncio.Event()
    read_cancelled = asyncio.Event()

    async def receive() -> dict[str, str]:
        if not read_blocked.is_set():
            read_blocked.set()
            return {"type": "websocket.receive", "text": '{"type":"join","name":"ana"}'}
        try:
            await asyncio.Future()
        finally:
            read_cancelled.set()

    websocket = AsyncMock(spec=WebSocket)
    websocket.receive.side_effect = receive
    websocket.send_json.side_effect = failure
    await asyncio.wait_for(Connection(websocket, lobby, session).serve(), timeout=2)

    websocket.close.assert_awaited_once_with(code=1011)
    assert read_cancelled.is_set() and session.is_empty
    if failure is not WebSocketDisconnect:
        assert "WebSocket writer failed" in caplog.text
    session.join("ana", lambda _: None)


def test_player_reconnects_to_the_round_with_their_score() -> None:
    provider = FakeProvider()
    client = client_for(provider)
    with client:
        code = new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                ana.send_json({"type": "start"})
                start = until(beto, "round_start")
                beto.send_json({"type": "guess", "text": provider.songs[0].answer_title})
                points = until(beto, "guess_result")["points"]
            with client.websocket_connect(f"/ws/{code}") as again:
                join(again, "beto")
                resumed = until(again, "round_start")
                assert resumed["audio_url"] == start["audio_url"]
                assert resumed["starts_at"] == start["starts_at"]
                ana.send_json({"type": "guess", "text": provider.songs[0].answer_title})
                assert until(again, "round_end")["scores"]["beto"] == points


def test_reconnecting_during_reveal_restores_the_deadlines_and_votes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 100.0
    monkeypatch.setattr("heardle.game.session.clock", lambda: now)
    provider = FakeProvider()
    client = client_for(provider, timing=reveal(15.0, skip_after=5.0))
    with client:
        code = new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                ana.send_json({"type": "start"})
                until(beto, "round_start")
                both_guess(ana, beto, provider.songs[-1].answer_title)
                end = until(ana, "round_end")
                assert end["round"] == 1 and end["skipped"] == []
                assert all(end["results"].values())

            now += 2
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                assert beto.receive_json() == end | {"skip_after": 3.0, "duration": 13.0}
                now += 3
                skip(beto)
                assert until(ana, "skipped")["players"] == ["beto"]

            now += 1
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                assert beto.receive_json() == end | {
                    "skip_after": 0.0, "duration": 9.0, "skipped": ["beto"],
                }
                skip(ana)
                assert until(beto, "round_start")["round"] == 2


def test_stranger_cannot_join_or_take_a_connected_seat_mid_game() -> None:
    client = client_for()

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        with client.websocket_connect(f"/ws/{code}") as other:
            for name in ("carla", "beto"):
                other.send_json({"type": "join", "name": name})
                assert until(other, "error")

    play(client, body)


def test_game_ends_when_a_player_does_not_come_back() -> None:
    client = client_for(timing=Timing(0.0, 0.05, 0.01, reconnect_seconds=0.1))
    with client:
        code = new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                ana.send_json({"type": "start"})
                until(beto, "round_start")
            assert set(until(ana, "game_end")["scores"]) == {"ana"}


def test_new_room_does_not_delete_a_game_whose_players_all_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("heardle.server.EMPTY_ROOM_SECONDS", -1.0)  # every room is old
    recorder = Recorder()
    timing = Timing(start_delay=0.0, tick_seconds=0.01, reconnect_seconds=0.5)
    with client_for(timing=timing, save_game=recorder.save_game) as client:
        code = new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            with client.websocket_connect(f"/ws/{code}") as beto:
                join(beto, "beto")
                ana.send_json({"type": "start"})
                until(ana, "round_start")
        new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ana:
            join(ana, "ana")
            until(ana, "game_end")  # beto never comes back
    assert [game.room_code for game in recorder.games] == [code]


def test_new_room_deletes_old_empty_lobbies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("heardle.server.EMPTY_ROOM_SECONDS", -1.0)
    with client_for() as client:
        code = new_room(client)
        new_room(client)
        with client.websocket_connect(f"/ws/{code}") as ws:
            assert ws.receive_json()["type"] == "error"


def test_guesses_after_the_correct_one_are_not_recorded() -> None:
    provider, recorder = FakeProvider(), Recorder()
    timing = Timing(
        start_delay=0.0, reveal_seconds=0.01, tick_seconds=0.01, reconnect_seconds=0.1,
        guess_cooldown=0.0,
    )

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        for text in ("mal", provider.songs[0].answer_title, provider.songs[0].answer_title, "mal"):
            ana.send_json({"type": "guess", "text": text})
            until(ana, "guess_result")
        beto.close()
        until(ana, "game_end")

    play(client_for(provider, timing=timing, save_game=recorder.save_game), body)
    (game,) = recorder.games
    assert [(g.round, g.correct) for g in game.guesses if g.round == 1] == [(1, False), (1, True)]


@pytest.mark.parametrize(("cooldown", "pause", "accepted"), [(5.0, 0.0, False), (0.05, 0.1, True)])
def test_guesses_need_a_pause_between_them(cooldown: float, pause: float, accepted: bool) -> None:
    provider, recorder = FakeProvider(), Recorder()
    timing = Timing(
        start_delay=0.0, tick_seconds=0.01, reconnect_seconds=0.1, guess_cooldown=cooldown
    )

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        title = provider.songs[0].answer_title
        ana.send_json({"type": "guess", "text": "mal"})
        assert until(ana, "guess_result")["too_soon"] is False
        time.sleep(pause)
        ana.send_json({"type": "guess", "text": title})
        result = until(ana, "guess_result")
        assert (result["correct"], result["too_soon"]) == (accepted, not accepted)
        if not accepted:  # the pause is per player
            beto.send_json({"type": "guess", "text": title})
            assert until(beto, "guess_result")["correct"] is True
        beto.close()
        until(ana, "game_end")

    play(client_for(provider, timing=timing, save_game=recorder.save_game), body)
    by_ana = [g for g in recorder.games[0].guesses if g.player == "ana"]
    assert len(by_ana) == (2 if accepted else 1)


# --- Skipping the reveal ----------------------------------------------------------


def seconds_until_round_2(
    timing: Timing, after_reveal: Callable[[Any, Any], None]
) -> float:
    """Time from the first `round_end` to the second `round_start`, as ana sees it."""
    provider = FakeProvider()
    waited = 0.0

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        nonlocal waited
        both_guess(ana, beto, provider.songs[-1].answer_title)
        until(ana, "round_end")
        until(beto, "round_end")
        since = time.monotonic()
        after_reveal(ana, beto)
        assert until(ana, "round_start")["round"] == 2
        waited = time.monotonic() - since

    play(client_for(provider, timing=timing), body)
    return waited


def reveal(seconds: float, skip_after: float = 0.0) -> Timing:
    return Timing(
        start_delay=0.0, reveal_seconds=seconds, skip_after=skip_after, tick_seconds=0.01
    )


def skip(*sockets: Any) -> None:
    for ws in sockets:
        ws.send_json({"type": "skip"})


def test_round_end_says_when_the_reveal_can_be_skipped() -> None:
    provider = FakeProvider()

    def body(code: str, ana: Any, beto: Any, start: dict[str, Any]) -> None:
        both_guess(ana, beto, provider.songs[-1].answer_title)
        end = until(ana, "round_end")
        assert (end["skip_after"], end["duration"]) == (0.0, 0.5)

    play(client_for(provider, timing=reveal(0.5)), body)


def test_reveal_ends_when_everyone_skips() -> None:
    assert seconds_until_round_2(reveal(5.0), skip) < 2.0


def test_reveal_waits_for_whoever_does_not_skip() -> None:
    def only_ana(ana: Any, beto: Any) -> None:
        skip(ana, ana)  # twice: she still counts once
        assert until(beto, "skipped")["players"] == ["ana"]

    assert seconds_until_round_2(reveal(0.6), only_ana) > 0.4


def test_skip_is_ignored_before_its_time() -> None:
    assert seconds_until_round_2(reveal(0.6, skip_after=5.0), skip) > 0.4


def test_reveal_does_not_wait_for_a_disconnected_player() -> None:
    def ana_skips_and_beto_leaves(ana: Any, beto: Any) -> None:
        skip(ana)
        until(ana, "skipped")
        beto.close()

    assert seconds_until_round_2(reveal(5.0), ana_skips_and_beto_leaves) < 2.0


# --- Start-up -------------------------------------------------------------------


def test_one_http_client_is_opened_and_closed_with_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUDIO_PROVIDER", "apple")
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")
    monkeypatch.delenv("REDIS_URL", raising=False)
    app = create_app()
    with TestClient(app):
        http = app.state.http
        assert not http.is_closed
    assert http.is_closed


def test_database_down_is_a_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUDIO_PROVIDER", "mock")
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")
    monkeypatch.delenv("REDIS_URL", raising=False)
    with TestClient(create_app()) as client:
        assert client.post("/rooms").status_code == 503


def test_empty_database_gets_the_repo_seed_on_startup(
    clean_db: str, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_db)
    monkeypatch.delenv("DECK_NAME", raising=False)
    with TestClient(create_app(provider=FakeProvider(), save_scores=ignore)) as client:
        new_room(client)
    payload = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    expected = [Song.model_validate(row) for row in payload["songs"]]
    with psycopg.connect(clean_db) as conn:
        assert repo.is_frozen(conn, DEFAULT_DECK)
        assert repo.get_deck(conn, DEFAULT_DECK) == expected


def test_unreadable_seed_does_not_stop_the_server(
    clean_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_db)
    app = create_app(
        provider=FakeProvider(), save_scores=ignore, seed_path=tmp_path / "missing.json"
    )
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.post("/rooms").status_code == 503


def test_consecutive_games_do_not_repeat_songs() -> None:
    deck = [make_song(f"Cancion {i}", track_id=9_100_000 + i) for i in range(30)]
    provider = FakeProvider()
    timing = Timing(
        round_seconds=0.02, start_delay=0.0, reveal_seconds=0.01, tick_seconds=0.005,
        guess_cooldown=0.0,
    )
    with client_for(provider, deck=deck, timing=timing) as client:
        for _ in range(6):
            code = new_room(client)
            with client.websocket_connect(f"/ws/{code}") as ana:
                join(ana, "ana")
                with client.websocket_connect(f"/ws/{code}") as beto:
                    join(beto, "beto")
                    ana.send_json({"type": "start"})
                    until(ana, "game_end")
    assert len(provider.songs) == 30
    assert len({song.track_id for song in provider.songs}) == 30
