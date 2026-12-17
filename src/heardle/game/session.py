"""A live room: connects `Room` (pure logic) to players, audio and storage.

One asyncio task per game drives the rounds. Everything runs on one event loop,
so the code between two awaits never interleaves with another player's message.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from heardle.audio.provider import AudioProvider, AudioUnavailable
from heardle.db.games import GuessRecord
from heardle.game.room import (
    DeckExhausted,
    GameEnd,
    GuessResult,
    Phase,
    Room,
    RoundEnd,
    RoundStart,
)

logger = logging.getLogger(__name__)

MAX_AUDIO_FAILURES = 3
STORAGE_TIMEOUT = 10.0

Message = dict[str, Any]
Send = Callable[[Message], None]
clock = time.monotonic


@dataclass(frozen=True)
class Timing:
    start_delay: float = 3.0  # time for browsers to preload the clip
    reveal_seconds: float = 15.0  # at most: it ends early if everyone skips
    skip_after: float = 5.0
    tick_seconds: float = 0.1
    round_seconds: float = 15.0
    reconnect_seconds: float = 30.0
    guess_cooldown: float = 0.5  # so a script cannot try every title in one round


@dataclass(frozen=True)
class FinishedGame:
    room_code: str
    started_at: datetime
    ended_at: datetime
    guesses: tuple[GuessRecord, ...]


@dataclass(frozen=True)
class Reveal:
    end: RoundEnd
    started_at: float


SaveScores = Callable[[str, dict[str, int]], Awaitable[None]]


async def store(what: str, operation: Awaitable[None]) -> None:
    """Storage is secondary: a failure is logged and the game goes on."""
    try:
        async with asyncio.timeout(STORAGE_TIMEOUT):
            await operation
    except Exception:
        logger.exception("could not save %s", what)


class Session:
    def __init__(
        self,
        room: Room,
        titles: list[str],
        provider: AudioProvider,
        timing: Timing,
        save_scores: SaveScores,
    ) -> None:
        self.room = room
        self.created_at = clock()
        self._titles = titles
        self._provider = provider
        self._timing = timing
        self._save_scores = save_scores
        self._players: dict[str, Send] = {}
        self._current: RoundStart | None = None  # set only while the round can be heard
        self._clip: bytes | None = None
        self._guesses: list[GuessRecord] = []
        self._last_guess: dict[str, float] = {}
        self._current_reveal: Reveal | None = None
        self._skipped: set[str] = set()

    @property
    def is_empty(self) -> bool:
        return not self._players

    def audio(self, token: str) -> bytes | None:
        """The clip for the round being played; None for any other token."""
        return self._clip if self.room.song_for_token(token) is not None else None

    # --- Players --------------------------------------------------------------

    def join(self, name: str, send: Send) -> None:
        """Take a seat, or take back the seat lost in a disconnection."""
        if name in self._players:
            raise ValueError(f"player name already taken: {name}")
        if self.room.phase is Phase.LOBBY or not self.room.reconnect(name, clock()):
            self.room.join(name, clock())
        self._players[name] = send
        if self.room.phase is Phase.LOBBY:
            self._broadcast(self._lobby())
            return
        send(self._lobby())
        if self._current is not None:
            send(self._round_start(self._current))
        elif self._current_reveal is not None:
            send(self._round_end(self._current_reveal, clock()))

    def leave(self, name: str) -> None:
        self._players.pop(name, None)
        self.room.disconnect(name, clock())
        if self.room.phase is Phase.LOBBY:
            self._broadcast(self._lobby())

    def is_host(self, name: str) -> bool:
        """The host is the earliest player still in the lobby: at first, the creator."""
        return next(iter(self.room.scores), None) == name

    def guess(self, name: str, text: str) -> None:
        now = clock()
        current = self._current
        too_soon = now - self._last_guess.get(name, -math.inf) < self._timing.guess_cooldown
        if too_soon or current is None:
            result = GuessResult(correct=False, points=0)
        else:
            self._last_guess[name] = now
            result = self.room.guess(name, text, now)
            elapsed = now - current.starts_at
            repeated = result.correct and not result.points  # had already got it right
            if 0 <= elapsed <= current.duration and not repeated:
                self._guesses.append(
                    GuessRecord(
                        current.round, name, text, result.correct,
                        int(elapsed * 1000), result.points,
                    )
                )
        self._players[name](
            {
                "type": "guess_result",
                "correct": result.correct,
                "points": result.points,
                "too_soon": too_soon,
            }
        )
        if result.points:
            self._broadcast({"type": "player_scored", "player": name, "points": result.points})

    def skip(self, name: str) -> None:
        """Vote to end the reveal. Ignored outside it and before `skip_after`."""
        reveal = self._current_reveal
        if reveal is None or clock() - reveal.started_at < self._timing.skip_after:
            return
        self._skipped.add(name)
        self._broadcast({"type": "skipped", "players": sorted(self._skipped)})

    # --- Game -------------------------------------------------------------------

    async def run(self, start: RoundStart) -> FinishedGame:
        """Play the whole game, from the first `Room.start()` to `game_end`."""
        started_at = datetime.now(timezone.utc)
        try:
            scores = await self._play(start)
        except Exception:
            logger.exception("game %s crashed", self.room.code)
            self._error("La partida se interrumpió por un error del servidor.")
            scores = self.room.scores
        finally:
            self._close_round()
        await store("scores", self._save_scores(self.room.code, scores))
        self._broadcast({"type": "game_end", "scores": scores})
        return FinishedGame(
            self.room.code, started_at, datetime.now(timezone.utc), tuple(self._guesses)
        )

    async def _play(self, start: RoundStart) -> dict[str, int]:
        while True:
            if not await self._open_round(start):
                self._error("El audio no está disponible. La partida terminó.")
                return self.room.scores
            event = await self._wait_for_event()
            self._close_round()
            if isinstance(event, GameEnd):
                return event.scores
            await self._reveal(event)
            # After the reveal, a tick ends the game if this was the last round.
            last = self.room.tick(clock())
            if isinstance(last, GameEnd):
                return last.scores
            start = self.room.next_round(clock())

    async def _reveal(self, end: RoundEnd) -> None:
        """Wait until every connected player skips, or the time is up."""
        now = clock()
        until = now + self._timing.reveal_seconds
        self._skipped.clear()
        self._current_reveal = Reveal(end, now)
        try:
            self._broadcast(self._round_end(self._current_reveal, now))
            await store("scores", self._save_scores(self.room.code, self.room.scores))
            while clock() < until and not (self._players and self._players.keys() <= self._skipped):
                await asyncio.sleep(self._timing.tick_seconds)
        finally:
            self._current_reveal = None

    async def _open_round(self, start: RoundStart) -> bool:
        """Get the clip, skipping songs that fail, and announce the round."""
        failures = 0
        while True:
            song = self.room.song_for_token(start.round_token)
            assert song is not None
            try:
                clip = await self._provider.clip(song, self.room.round_seconds)
                break
            except AudioUnavailable as exc:
                failures += 1
                logger.warning("no audio for track %s: %s", song.track_id, exc)
                if failures >= MAX_AUDIO_FAILURES:
                    return False
                try:
                    start = self.room.skip_song(clock())
                except DeckExhausted:
                    return False
        self._clip = clip
        self._current = self.room.schedule_round(clock() + self._timing.start_delay)
        self._broadcast(self._round_start(self._current))
        return True

    def _close_round(self) -> None:
        self._clip = None
        self._current = None

    async def _wait_for_event(self) -> RoundEnd | GameEnd:
        while (event := self.room.tick(clock())) is None:
            await asyncio.sleep(self._timing.tick_seconds)
        return event

    # --- Messages -----------------------------------------------------------------

    def _broadcast(self, message: Message) -> None:
        for send in self._players.values():
            send(message)

    def _error(self, text: str) -> None:
        self._broadcast({"type": "error", "message": text})

    def _lobby(self) -> Message:
        return {
            "type": "lobby",
            "players": list(self.room.scores),
            "min_players": self.room.min_players,
            "max_players": self.room.max_players,
            "titles": self._titles,
            "audio": self._provider.source,
        }

    def _round_start(self, start: RoundStart) -> Message:
        # Both times come from the server's clock, so a browser whose clock is wrong
        # can still compute the wait: starts_at - server_now.
        return {
            "type": "round_start",
            "round": start.round,
            "audio_url": f"/audio/{start.round_token}",
            "starts_at": start.starts_at,
            "server_now": clock(),
            "duration": start.duration,
        }

    def _round_end(self, reveal: Reveal, now: float) -> Message:
        end = reveal.end
        elapsed = now - reveal.started_at
        return {
            "type": "round_end",
            "round": end.round,
            "title": end.song.track_name,
            "artist": end.song.artist_name,
            "artwork_url": end.song.artwork_url,
            "track_view_url": end.song.track_view_url,
            "credit": end.song.credit,
            "license": end.song.license,
            "results": end.results,
            "scores": self.room.scores,
            "skip_after": max(0.0, self._timing.skip_after - elapsed),
            "duration": max(0.0, self._timing.reveal_seconds - elapsed),
            "skipped": sorted(self._skipped),
        }
