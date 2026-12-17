"""Full games played by bots. Each scenario returns True if the server behaved.

The server never says which song is playing and the harness gets no shortcut,
so bots find the answer like a player would: trying the autocomplete titles.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable

import httpx

from harness.bots import CLOCK_MARGIN, Bot, Context, Message, started_game
from heardle.game.scoring import FIRST_BONUS
from heardle.models import Song
from heardle.text import normalize

logger = logging.getLogger(__name__)

ROUNDS = 5
MAX_GAMES = 3  # with a large deck, one game may end before the right title is tried
AUDIO_URL = re.compile(r"/audio/[\w-]{22}")  # 128 random bits: nothing about the song

Scenario = Callable[[Context], Awaitable[bool]]


def _fail(scenario: str, reason: str) -> bool:
    logger.error("%s: %s", scenario, reason)
    return False


# --- Moves shared by the scenarios ------------------------------------------------


async def _start_round(bots: list[Bot]) -> Message:
    """Wait until the round can be answered."""
    starts = await asyncio.gather(*(bot.wait("round_start") for bot in bots))
    await asyncio.sleep(max(s["starts_at"] - s["server_now"] for s in starts) + CLOCK_MARGIN)
    return starts[0]


async def _end_round(bots: list[Bot]) -> Message:
    ends = await asyncio.gather(*(bot.wait("round_end") for bot in bots))
    return ends[0]


async def _skip_reveal(bots: list[Bot], round_end: Message) -> None:
    await asyncio.gather(*(bot.skip_reveal(round_end) for bot in bots))


def _shuffled_titles(bots: list[Bot]) -> list[str]:
    return random.sample(bots[0].titles, len(bots[0].titles))


async def _solve(context: Context, bots: list[Bot]) -> None:
    """Split the titles among the bots; when one is right, the rest repeat it."""
    titles = _shuffled_titles(bots)
    while titles and all(bot.in_round for bot in bots):
        batch = [titles.pop() for _ in range(min(len(bots), len(titles)))]
        results = await asyncio.gather(
            *(bot.guess(title) for bot, title in zip(bots, batch, strict=False))
        )
        await asyncio.sleep(context.guess_interval)
        for solver, title, result in zip(bots, batch, results, strict=False):
            if result["correct"]:
                await asyncio.gather(*(bot.guess(title) for bot in bots if bot is not solver))
                return


async def _race(context: Context, bots: list[Bot]) -> list[int] | None:
    """All bots send the same title at once. Their points when it is the right one."""
    titles = _shuffled_titles(bots)
    while titles and all(bot.in_round for bot in bots):
        title = titles.pop()
        results = await asyncio.gather(*(bot.guess(title) for bot in bots))
        if any(result["correct"] for result in results):
            return [result["points"] for result in results]
        await asyncio.sleep(context.guess_interval)
    return None


# --- Scenarios --------------------------------------------------------------------


async def partida_completa_4_bots(context: Context) -> bool:
    """Four bots play five rounds and the score always adds up."""
    return await _partida_completa(context, 4)


async def partida_completa_15_bots(context: Context) -> bool:
    """Fifteen bots play five rounds, each fetching audio in every round."""
    return await _partida_completa(context, 15)


async def _partida_completa(context: Context, players: int) -> bool:
    name = f"partida_completa_{players}_bots"
    totals: Counter[str] = Counter()
    songs: set[str] = set()
    async with httpx.AsyncClient(base_url=context.base_url) as http, started_game(context, players) as bots:
        for number in range(1, ROUNDS + 1):
            start = await _start_round(bots)
            if start["round"] != number:
                return _fail(name, f"se esperaba la ronda {number} y empezó la {start['round']}")
            clips = await asyncio.gather(*(http.get(start["audio_url"]) for _ in bots))
            if any(clip.status_code != 200 or not clip.content for clip in clips):
                return _fail(name, f"ronda {number}: el audio no llegó a todos")
            await _solve(context, bots)
            end = await _end_round(bots)
            totals.update(end["results"])
            songs.add(end["track_view_url"])
            if end["scores"] != dict(totals):
                return _fail(name, f"ronda {number}: el marcador no es la suma de los puntos")
            await _skip_reveal(bots, end)
        finals = await asyncio.gather(*(bot.wait("game_end") for bot in bots))

    if len(songs) != ROUNDS:
        return _fail(name, "se repitió una canción")
    if len(totals) != players or not all(totals.values()):
        return _fail(name, f"faltan jugadores o puntos en el marcador: {dict(totals)}")
    if any(final["scores"] != dict(totals) for final in finals):
        return _fail(name, "el marcador final no coincide con las rondas")
    return True


async def carrera_respuestas(context: Context) -> bool:
    """Four simultaneous right answers: everyone scores, only one gets the bonus."""
    name = "carrera_respuestas"
    for _ in range(MAX_GAMES):
        async with started_game(context, 4) as bots:
            for number in range(1, ROUNDS + 1):
                await _start_round(bots)
                points = await _race(context, bots)
                if points is not None:
                    return _one_bonus(name, points)
                end = await _end_round(bots)
                if number < ROUNDS:
                    await _skip_reveal(bots, end)
    return _fail(name, f"ningún título acertó en {MAX_GAMES} partidas")


def _one_bonus(name: str, points: list[int]) -> bool:
    # Answers sent together differ by a few points (60 per second); the bonus is 100.
    best, *others = sorted(points, reverse=True)
    tolerance = FIRST_BONUS / 2
    if min(others) > 0 and best - others[0] > tolerance and others[0] - others[-1] < tolerance:
        return True
    return _fail(name, f"debía haber exactamente un bono: {points}")


async def desconexion_y_regreso(context: Context) -> bool:
    """A bot with points drops out, comes back in time and keeps its score."""
    name = "desconexion_y_regreso"
    async with started_game(context, 3) as bots:
        traveler, *others = bots
        for number in range(1, ROUNDS + 1):
            await _start_round(bots)
            await _solve(context, bots)
            end = await _end_round(bots)
            if before := end["scores"][traveler.name]:
                break
            if number == ROUNDS:
                return _fail(name, "el bot no consiguió puntos en toda la partida")
            await _skip_reveal(bots, end)

        await traveler.leave()
        await asyncio.gather(_skip_reveal(others, end), asyncio.sleep(context.away_seconds))
        lobby = await traveler.join()
        if traveler.name not in lobby["players"]:
            return _fail(name, "el bot volvió, pero no está en la lista de jugadores")
        after = (await traveler.wait("round_end", "game_end"))["scores"].get(traveler.name)
    if after != before:
        return _fail(name, f"tenía {before} puntos y volvió con {after}")
    return True


async def abandono(context: Context) -> bool:
    """One of two bots leaves for good: the game ends, but not before its time to return."""
    name = "abandono"
    async with started_game(context, 2) as bots:
        stays, leaves = bots
        await _start_round(bots)
        left_at = time.monotonic()
        await leaves.leave()
        end = await stays.wait("game_end", timeout=context.reconnect_seconds + 30)
        waited = time.monotonic() - left_at
    if waited < context.reconnect_seconds:
        return _fail(name, f"la partida terminó a los {waited:.1f} s, sin esperar al jugador")
    if list(end["scores"]) != [stays.name]:
        return _fail(name, f"el marcador debía tener solo a {stays.name}: {end['scores']}")
    return True


async def sin_spoilers(context: Context) -> bool:
    """Nothing identifies the song before `round_end`, and its audio expires there."""
    name = "sin_spoilers"
    async with (
        httpx.AsyncClient(base_url=context.base_url) as http,
        started_game(context, 2) as bots,
    ):
        for _ in range(ROUNDS):
            url = (await _start_round(bots))["audio_url"]
            clip = await http.get(url)
            if clip.status_code != 200 or clip.headers.get("cache-control") != "no-store":
                return _fail(name, f"audio de la ronda: {clip.status_code}, {clip.headers}")
            await _solve(context, bots)
            end = await _end_round(bots)
            if (expired := await http.get(url)).status_code != 404:
                return _fail(name, f"el audio sigue vivo tras la ronda: {expired.status_code}")
            await _skip_reveal(bots, end)
        await asyncio.gather(*(bot.wait("game_end") for bot in bots))

    for bot in bots:
        if reason := find_spoiler(bot.log, context.deck):
            return _fail(name, reason)
    return True


def find_spoiler(log: list[Message], deck: list[Song]) -> str | None:
    """Describe the first message that gives a song away before its `round_end`."""
    songs = {song.track_view_url: song for song in deck}
    before_reveal: list[Message] = []
    for message in log:
        if message["type"] == "lobby":
            continue  # the autocomplete list has every title, by design
        if message["type"] != "round_end":
            before_reveal.append(message)
            continue
        song = songs.get(message["track_view_url"])
        if song is None:
            return f"la canción revelada no está en el mazo: {message['title']!r}"
        for earlier in before_reveal:
            if _reveals(earlier, song):
                return f"{earlier['type']} revela {song.track_name!r} antes de tiempo: {earlier}"
        before_reveal = []
    return None


def _reveals(message: Message, song: Song) -> bool:
    texts = [song.track_name, song.answer_title, song.artist_name, song.preview_url,
             song.artwork_url, song.track_view_url, song.credit]
    secrets = [f" {words} " for text in texts if (words := normalize(text))]
    for key, value in _fields(message):
        if key == "type":
            continue
        if key == "audio_url":
            if not AUDIO_URL.fullmatch(str(value)):
                return True
        elif isinstance(value, str):
            words = f" {normalize(value)} "
            if value == str(song.track_id) or any(secret in words for secret in secrets):
                return True
        elif type(value) is int and value == song.track_id:
            return True
    return False


def _fields(value: object, key: str = "") -> list[tuple[str, object]]:
    """Every (key, value) pair of a message, however nested."""
    if isinstance(value, dict):
        return [(key, k) for k in value] + [f for k, v in value.items() for f in _fields(v, k)]
    if isinstance(value, list):
        return [f for item in value for f in _fields(item, key)]
    return [(key, value)]


SCENARIOS: tuple[Scenario, ...] = (
    sin_spoilers,
    partida_completa_4_bots,
    partida_completa_15_bots,
    carrera_respuestas,
    desconexion_y_regreso,
    abandono,
)
