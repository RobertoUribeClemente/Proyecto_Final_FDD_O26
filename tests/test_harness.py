"""The harness against a real server with short rounds, healthy and sabotaged."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from conftest import make_song, make_wikimedia_song
from harness import __main__ as cli
from harness.bots import Context
from harness.report import Run, publish, summarize
from harness.scenarios import (
    SCENARIOS,
    Scenario,
    abandono,
    carrera_respuestas,
    desconexion_y_regreso,
    find_spoiler,
    partida_completa_4_bots,
    sin_spoilers,
)
from heardle.game import room as room_module
from heardle.game.room import Room
from heardle.game.session import Session, Timing
from heardle.server import create_app

TITLES = ["Amanecer", "Bolero Triste", "Carretera", "Diluvio", "Estrella Fugaz", "Fuego Lento"]
DECK = [
    make_song(title, 9_000_000 + i).model_copy(
        update={"track_view_url": f"https://music.apple.com/mx/song/{i}"}
    )
    for i, title in enumerate(TITLES)
]
TIMING = Timing(
    start_delay=0.05, reveal_seconds=0.5, skip_after=0.05, tick_seconds=0.01,
    round_seconds=1.5, reconnect_seconds=0.6, guess_cooldown=0.01,
)


class FakeProvider:
    source = "mock"

    async def clip(self, song: object, seconds: float = 15.0) -> bytes:
        return b"fake-mp3"


async def _ignore(*_: object) -> None:
    return None


async def _load_deck() -> list[Any]:
    return DECK


@pytest.fixture
async def context() -> AsyncIterator[Context]:
    app = create_app(
        provider=FakeProvider(), load_deck=_load_deck, save_game=_ignore, save_scores=_ignore,
        timing=TIMING,
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield Context(
        f"http://127.0.0.1:{port}", DECK,
        guess_interval=0.02, away_seconds=0.2, reconnect_seconds=0.6,
    )
    server.should_exit = True
    await task


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.__name__)
async def test_scenario_passes_on_a_healthy_server(scenario: Scenario, context: Context) -> None:
    run = await cli.run_scenario(scenario, context)

    assert run.passed
    assert run.latencies_ms or scenario is abandono  # the only one without guesses


# --- Each scenario notices what it is there for --------------------------------------


async def test_title_in_round_start_is_a_spoiler(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Session._round_start

    def leaky(self: Session, start: Any) -> dict[str, Any]:
        song = self.room.song_for_token(start.round_token)
        assert song is not None
        return {**original(self, start), "hint": f"Suena: {song.track_name.upper()}!"}

    monkeypatch.setattr(Session, "_round_start", leaky)
    assert await sin_spoilers(context) is False


async def test_audio_that_outlives_the_round_is_noticed(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Session, "audio", lambda self, token: b"still here")
    assert await sin_spoilers(context) is False


async def test_bonus_for_everyone_is_noticed(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = room_module.points
    monkeypatch.setattr(room_module, "points", lambda elapsed, first: original(elapsed, True))
    assert await carrera_respuestas(context) is False


async def test_score_lost_on_reconnection_is_noticed(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Room.reconnect

    def forgetful(self: Room, player: str, now: float) -> bool:
        back = original(self, player, now)
        self._players[player].score = 0
        return back

    monkeypatch.setattr(Room, "reconnect", forgetful)
    assert await desconexion_y_regreso(context) is False


async def test_game_that_does_not_wait_for_a_player_is_noticed(context: Context) -> None:
    context.reconnect_seconds = 10  # the server only waits 0.6 s
    assert await abandono(context) is False


async def test_repeated_song_is_noticed(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Room, "_draw", lambda self: DECK[0])
    assert await partida_completa_4_bots(context) is False


# --- Spoilers in a message log ---------------------------------------------------------


def _log(early: dict[str, Any]) -> list[dict[str, Any]]:
    song = DECK[0]
    end = {"type": "round_end", "title": song.track_name, "track_view_url": song.track_view_url}
    return [{"type": "lobby", "players": ["bot-1"], "titles": TITLES}, early, end]


@pytest.mark.parametrize(
    "leak",
    [
        {"hint": "¡AMANECER!"},
        {"nested": {"list": [{"artist": "Artista Prueba"}]}},
        {"nested": {"Amanecer": 1}},
        {"track_id": DECK[0].track_id},
        {"track_id": str(DECK[0].track_id)},
        {"preview": DECK[0].preview_url},
        {"audio_url": "/audio/amanecer"},
    ],
)
def test_find_spoiler_detects_leaks(leak: dict[str, Any]) -> None:
    assert find_spoiler(_log({"type": "round_start", "round": 1, **leak}), DECK)


def test_find_spoiler_accepts_normal_messages() -> None:
    start = {"type": "round_start", "round": 1, "audio_url": f"/audio/{'a-_4' * 5}xy"}
    assert find_spoiler(_log(start), DECK) is None
    # Part of a longer word is not the title.
    assert find_spoiler(_log({"type": "player_scored", "player": "amaneceres"}), DECK) is None


def test_find_spoiler_detects_the_performer() -> None:
    deck = [make_wikimedia_song("Amanecer")]
    end = {"type": "round_end", "title": "Amanecer", "track_view_url": deck[0].track_view_url}
    start = {"type": "round_start", "credit": "Orquesta de Prueba"}
    assert find_spoiler([start, end], deck)


def test_find_spoiler_rejects_a_song_outside_the_deck() -> None:
    assert find_spoiler(_log({"type": "round_start"}), DECK[1:])


# --- Report and command line ---------------------------------------------------------------


def test_report_has_success_rate_and_latency(tmp_path: Path) -> None:
    runs = [
        Run("a", True, 2.0, [1.0, 3.0]),
        Run("a", False, 4.0, [5.0]),
        Run("sin_respuestas", True, 1.0),
    ]
    rows = {row["escenario"]: row for row in summarize(runs).to_dicts()}

    assert list(rows) == ["a", "sin_respuestas", "TOTAL"]
    assert rows["a"]["tasa_exito"] == 0.5
    assert rows["a"]["segundos_promedio"] == 3.0
    assert rows["a"]["latencia_promedio_ms"] == 3.0
    assert rows["a"]["latencia_p95_ms"] == 5.0
    assert rows["sin_respuestas"]["respuestas"] == 0
    assert rows["sin_respuestas"]["latencia_promedio_ms"] is None
    assert rows["TOTAL"]["corridas"] == 3

    publish(runs, tmp_path / "out" / "report.csv")
    assert (tmp_path / "out" / "report.csv").read_text().startswith("escenario,")


async def test_crash_counts_as_failure(context: Context) -> None:
    async def broken(_: Context) -> bool:
        raise RuntimeError("boom")

    assert (await cli.run_scenario(broken, context)).passed is False


@pytest.mark.parametrize("passed", [True, False])
async def test_run_needs_every_scenario(
    passed: bool, context: Context, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def good(_: Context) -> bool:
        return True

    async def other(_: Context) -> bool:
        return passed

    monkeypatch.setattr(cli, "audited_deck", lambda dsn, name: DECK)
    monkeypatch.setattr(cli, "SCENARIOS", (good, other))
    assert await cli.run(context.base_url, "", "demo", 2, tmp_path / "r.csv") is passed


async def test_invalid_deck_fails_without_playing(
    context: Context, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "audited_deck", lambda dsn, name: None)
    monkeypatch.setattr(cli, "SCENARIOS", (pytest.fail,))
    assert await cli.run(context.base_url, "", "demo", 1, tmp_path / "r.csv") is False


async def test_wait_for_server_gives_up() -> None:
    assert await cli.wait_for_server("http://127.0.0.1:1", timeout=0.1) is False


@pytest.mark.parametrize("provider", ["apple", "off"])
def test_only_runs_with_mock_audio(provider: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUDIO_PROVIDER", provider)
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    assert cli.main([]) == 1


@pytest.mark.parametrize("passed", [True, False])
def test_exit_code(passed: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run(*_: object) -> bool:
        return passed

    monkeypatch.setenv("AUDIO_PROVIDER", "mock")
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setattr(cli, "run", run)
    assert cli.main([]) == (0 if passed else 1)
