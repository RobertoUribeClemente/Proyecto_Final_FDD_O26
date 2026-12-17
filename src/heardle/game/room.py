"""Room and round logic, with no networking and no real clock.

Every method that depends on time takes `now` (seconds, any monotonic origin),
so the server passes the real clock and the tests pass plain numbers.

Life cycle: LOBBY -> PLAYING -> REVEAL -> PLAYING -> ... -> FINISHED.
The server drives it: `start()` opens round 1, `tick()` closes rounds and ends
the game, and `next_round()` opens the next round after the reveal.
"""

import random
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from heardle.game.answers import is_correct
from heardle.game.scoring import points
from heardle.models import Song


MIN_PLAYERS = 2
MAX_PLAYERS = 15


class RoomFull(Exception):
    """The room already has `max_players` players."""


class GameAlreadyStarted(Exception):
    """Players can only join (and the game can only start) in the lobby."""


class NotEnoughPlayers(Exception):
    """`start()` needs at least `min_players` players."""


class DeckExhausted(Exception):
    """No unused songs left to play or to skip to."""


class Phase(Enum):
    LOBBY = "lobby"
    PLAYING = "playing"
    REVEAL = "reveal"
    FINISHED = "finished"


@dataclass(frozen=True)
class RoundStart:
    """Sent to the browser. Never carries song data: only an opaque token."""

    round: int
    round_token: str
    starts_at: float
    duration: float


@dataclass(frozen=True)
class RoundEnd:
    """The song is revealed only here, once the round is over."""

    round: int
    song: Song
    results: dict[str, int]  # points earned this round, per player


@dataclass(frozen=True)
class GameEnd:
    scores: dict[str, int]


@dataclass(frozen=True)
class GuessResult:
    correct: bool
    points: int


@dataclass
class _Player:
    score: int = 0
    disconnected_at: float | None = None


class Room:
    def __init__(
        self,
        code: str,
        deck: list[Song],
        rng: random.Random,
        rounds: int = 5,
        round_seconds: float = 15.0,
        max_players: int = MAX_PLAYERS,
        min_players: int = MIN_PLAYERS,
        reconnect_seconds: float = 30.0,
    ) -> None:
        if rounds < 1:
            raise ValueError("rounds must be at least 1")
        if len(deck) < rounds:
            raise ValueError(f"deck has {len(deck)} songs, needs at least {rounds}")
        self.code = code
        self.rounds = rounds
        self.round_seconds = round_seconds
        self.max_players = max_players
        self.min_players = min_players
        self.reconnect_seconds = reconnect_seconds

        # Draw order is fixed up front: popping from it can never repeat a song.
        self._queue = list(deck)
        rng.shuffle(self._queue)

        self._players: dict[str, _Player] = {}
        self._phase = Phase.LOBBY
        self._round = 0
        self._song: Song | None = None
        self._token: str | None = None
        self._starts_at = 0.0
        self._round_points: dict[str, int] = {}  # who guessed right this round

    # --- Read-only state -------------------------------------------------

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def round_token(self) -> str | None:
        """Token of the round being played, or None outside a round."""
        return self._token

    @property
    def scores(self) -> dict[str, int]:
        return {name: player.score for name, player in self._players.items()}

    @property
    def upcoming(self) -> list[Song]:
        """The current song and those of the rounds left, if none has to be replaced."""
        left = self.rounds - self._round
        current = [self._song] if self._song is not None else []
        return current + self._queue[::-1][:left]

    def song_for_token(self, token: str) -> Song | None:
        """The song behind a round token, for the audio endpoint.

        Only the token of the round currently being played is valid.
        """
        if self._phase is not Phase.PLAYING or self._token is None or self._song is None:
            return None
        # As bytes: compare_digest raises TypeError on non-ASCII strings.
        if not secrets.compare_digest(token.encode(), self._token.encode()):
            return None
        return self._song

    # --- Lobby --------------------------------------------------------------

    def join(self, player: str, now: float) -> None:
        if self._phase is not Phase.LOBBY:
            raise GameAlreadyStarted
        if player in self._players:
            raise ValueError(f"player name already taken: {player}")
        if len(self._players) >= self.max_players:
            raise RoomFull
        self._players[player] = _Player()

    def start(self, now: float, rank: Mapping[int, int] | None = None) -> RoundStart:
        """Begin the game. Songs with a higher rank (by track id) are left for last."""
        if self._phase is not Phase.LOBBY:
            raise GameAlreadyStarted
        if len(self._players) < self.min_players:
            raise NotEnoughPlayers
        if rank:
            # Songs are popped from the end; the sort keeps the shuffled order within a rank.
            self._queue.sort(key=lambda song: -rank.get(song.track_id, 0))
        return self._begin_round(now)

    # --- Rounds -------------------------------------------------------------

    def guess(self, player: str, text: str, now: float) -> GuessResult:
        """Score a guess. Late, repeated or out-of-round guesses earn 0."""
        rejected = GuessResult(correct=False, points=0)
        state = self._players.get(player)
        if self._phase is not Phase.PLAYING or self._song is None or state is None:
            return rejected
        if state.disconnected_at is not None:
            return rejected
        elapsed = now - self._starts_at
        if elapsed < 0 or elapsed > self.round_seconds:
            return rejected
        if player in self._round_points:
            return GuessResult(correct=True, points=0)  # already scored this round
        if not is_correct(text, self._song):
            return rejected
        earned = points(elapsed, first=not self._round_points)
        self._round_points[player] = earned
        state.score += earned
        return GuessResult(correct=True, points=earned)

    def tick(self, now: float) -> RoundEnd | GameEnd | None:
        """Advance on time. Returns at most one event; None if nothing changed."""
        if self._phase in (Phase.LOBBY, Phase.FINISHED):
            return None
        self._drop_expired(now)
        if len(self._players) < self.min_players:
            return self._finish()
        if self._phase is Phase.PLAYING and (
            now - self._starts_at >= self.round_seconds or self._all_connected_guessed()
        ):
            return self._end_round()
        # Skipped songs can use up the deck before the last round: end the game
        # then, instead of waiting in the reveal for a round that cannot start.
        if self._phase is Phase.REVEAL and (self._round >= self.rounds or not self._queue):
            return self._finish()
        return None

    def next_round(self, now: float) -> RoundStart:
        """Open the next round. Only valid after a RoundEnd that was not the last.

        Raises DeckExhausted if skips used up the deck; the next tick ends the game.
        """
        if self._phase is not Phase.REVEAL or self._round >= self.rounds:
            raise RuntimeError("no round to start now")
        return self._begin_round(now)

    def skip_song(self, now: float) -> RoundStart:
        """Replace the current song (its audio failed) and restart the round timer.

        Keeps the round number; points earned on the failed song are undone.
        Raises DeckExhausted if no unused songs remain.
        """
        if self._phase is not Phase.PLAYING:
            raise RuntimeError("no round in progress")
        song = self._draw()
        for name, earned in self._round_points.items():
            if name in self._players:
                self._players[name].score -= earned
        return self._play(song, now)

    def schedule_round(self, starts_at: float) -> RoundStart:
        """Set when the current round really starts, once its audio is ready.

        Downloading the clip takes a while; without this it would eat into the
        round. Guesses before `starts_at` are rejected. Call it before anyone
        can guess.
        """
        if self._phase is not Phase.PLAYING or self._token is None:
            raise RuntimeError("no round in progress")
        self._starts_at = starts_at
        return RoundStart(
            round=self._round,
            round_token=self._token,
            starts_at=starts_at,
            duration=self.round_seconds,
        )

    # --- Disconnections -------------------------------------------------------

    def disconnect(self, player: str, now: float) -> None:
        """In the lobby the seat is freed; during the game it is held for 30 s."""
        state = self._players.get(player)
        if state is None:
            return
        if self._phase is Phase.LOBBY:
            del self._players[player]
        elif state.disconnected_at is None:
            state.disconnected_at = now

    def reconnect(self, player: str, now: float) -> bool:
        """True if the player still has their seat (and score)."""
        self._drop_expired(now)
        state = self._players.get(player)
        if state is None:
            return False
        state.disconnected_at = None
        return True

    # --- Internals --------------------------------------------------------------

    def _draw(self) -> Song:
        if not self._queue:
            raise DeckExhausted
        return self._queue.pop()

    def _begin_round(self, now: float) -> RoundStart:
        song = self._draw()
        self._round += 1
        return self._play(song, now)

    def _play(self, song: Song, now: float) -> RoundStart:
        self._song = song
        # From `secrets`, not the seeded rng: a predictable token would leak the song.
        self._token = secrets.token_urlsafe(16)
        self._starts_at = now
        self._round_points = {}
        self._phase = Phase.PLAYING
        return RoundStart(
            round=self._round,
            round_token=self._token,
            starts_at=now,
            duration=self.round_seconds,
        )

    def _all_connected_guessed(self) -> bool:
        connected = [n for n, p in self._players.items() if p.disconnected_at is None]
        return bool(connected) and all(n in self._round_points for n in connected)

    def _end_round(self) -> RoundEnd:
        assert self._song is not None
        self._phase = Phase.REVEAL
        self._token = None
        results = {name: self._round_points.get(name, 0) for name in self._players}
        return RoundEnd(round=self._round, song=self._song, results=results)

    def _finish(self) -> GameEnd:
        self._phase = Phase.FINISHED
        self._token = None
        return GameEnd(scores=self.scores)

    def _drop_expired(self, now: float) -> None:
        expired = [
            name
            for name, p in self._players.items()
            if p.disconnected_at is not None and now - p.disconnected_at > self.reconnect_seconds
        ]
        for name in expired:
            del self._players[name]
