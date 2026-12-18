"""HTTP API, WebSockets and round audio.

Rooms live in this process's memory, so the server must run with one worker.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Literal

import httpx
import psycopg
import redis.asyncio as redis
import uvicorn
from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope
from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, field_validator

from heardle import DEFAULT_DECK
from heardle.audio.provider import AudioProvider, make_provider
from heardle.db import repo
from heardle.db.games import save_game as insert_game
from heardle.db.seed import load_seed_if_empty
from heardle.game.history import SongHistory
from heardle.game.room import (
    MAX_PLAYERS,
    MIN_PLAYERS,
    GameAlreadyStarted,
    NotEnoughPlayers,
    Phase,
    Room,
    RoomFull,
    RoundStart,
)
from heardle.game.session import (
    FinishedGame,
    Message,
    SaveScores,
    Session,
    Timing,
    clock,
    store,
)
from heardle.models import Song

logger = logging.getLogger(__name__)

PROJECT_DIR = Path(__file__).resolve().parents[2]
STATIC_DIR = PROJECT_DIR / "static"
SEED_PATH = PROJECT_DIR / "data" / "seed" / "mazo-congelado.json"
ROUNDS = 5
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # no I or O: they look like 1 and 0
EMPTY_ROOM_SECONDS = 600.0
SCORES_TTL_SECONDS = 3600
SHUTDOWN_GRACE_SECONDS = 5.0

LoadDeck = Callable[[], Awaitable[list[Song]]]
SaveGame = Callable[[FinishedGame], Awaitable[None]]


# --- Messages from the browser ------------------------------------------------


class JoinMessage(BaseModel):
    type: Literal["join"]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]

    @field_validator("name")
    @classmethod
    def _printable(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("name has control characters")
        return value


class StartMessage(BaseModel):
    type: Literal["start"]


class GuessMessage(BaseModel):
    type: Literal["guess"]
    text: Annotated[str, StringConstraints(max_length=200)]

    @field_validator("text")
    @classmethod
    def _without_nul(cls, value: str) -> str:
        return value.replace("\x00", "")  # Postgres rejects NUL in TEXT


class SkipMessage(BaseModel):
    type: Literal["skip"]


class PingMessage(BaseModel):
    """The page measures the server clock: it gets `t` back with `server_now`."""

    type: Literal["ping"]
    t: Annotated[float, Field(allow_inf_nan=False)]


ClientMessage = JoinMessage | StartMessage | GuessMessage | SkipMessage | PingMessage
_client_message: TypeAdapter[ClientMessage] = TypeAdapter(
    Annotated[ClientMessage, Field(discriminator="type")]
)


# --- Storage ------------------------------------------------------------------


def _load_seed(dsn: str, path: Path) -> None:
    """Fill an empty database. On failure the server still starts, without a deck."""
    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:  # commits on exit
            load_seed_if_empty(conn, path)
    except (psycopg.Error, OSError, ValueError):
        logger.exception("could not load the seed deck from %s", path)


def _postgres_storage(dsn: str, deck_name: str) -> tuple[LoadDeck, SaveGame]:
    """psycopg calls are synchronous, so they run in threads."""

    def load() -> list[Song]:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            return repo.get_deck(conn, deck_name)

    def save(game: FinishedGame) -> None:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            insert_game(conn, game.room_code, game.started_at, game.ended_at, game.guesses)

    async def load_deck() -> list[Song]:
        return await asyncio.to_thread(load)

    async def save_game(game: FinishedGame) -> None:
        await asyncio.to_thread(save, game)

    return load_deck, save_game


def _redis_scores(client: redis.Redis) -> SaveScores:
    async def save_scores(code: str, scores: dict[str, int]) -> None:
        await client.set(f"room:{code}", json.dumps(scores), ex=SCORES_TTL_SECONDS)

    return save_scores


async def _discard_scores(code: str, scores: dict[str, int]) -> None:
    """Used when REDIS_URL is empty."""


# --- Page files ------------------------------------------------------------------


class PageFiles(StaticFiles):
    """The page, its script and its styles, checked for a new version on every load.

    Without Cache-Control, browsers guess how long a file stays fresh: after a deploy,
    Safari kept running an old app.js against the new server and the game broke.
    no-cache still keeps the file; an unchanged one costs only a 304.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


# --- Rooms ----------------------------------------------------------------------


class Lobby:
    """All live rooms and the tasks playing their games."""

    def __init__(
        self,
        provider: AudioProvider,
        load_deck: LoadDeck,
        save_game: SaveGame,
        save_scores: SaveScores,
        timing: Timing,
    ) -> None:
        self._provider = provider
        self._load_deck = load_deck
        self._save_game = save_game
        self._save_scores = save_scores
        self._timing = timing
        self._sessions: dict[str, Session] = {}
        self._history = SongHistory()
        self._games: set[asyncio.Task[None]] = set()
        self._saves: set[asyncio.Task[None]] = set()

    def get(self, code: str) -> Session | None:
        return self._sessions.get(code.upper())

    async def create(self) -> str:
        """Open a room. Raises ValueError if the deck is too small or cannot be heard."""
        deck = await self._load_deck()
        self._check_source(deck)
        self._drop_abandoned()
        code = self._new_code()
        room = Room(
            code,
            deck,
            random.Random(secrets.randbits(128)),
            rounds=ROUNDS,
            round_seconds=self._timing.round_seconds,
            reconnect_seconds=self._timing.reconnect_seconds,
        )
        # Alphabetical, so the list says nothing about the order of the songs.
        titles = sorted({song.answer_title for song in deck})
        self._sessions[code] = Session(
            room, titles, self._provider, self._timing, self._save_scores
        )
        return code

    def start(self, session: Session) -> None:
        first_round = session.room.start(clock(), self._history.rank())
        # Now and not at the end, so that two games at once do not use the same songs.
        self._history.add(session.room.upcoming)
        task = asyncio.create_task(self._play(session, first_round))
        self._games.add(task)
        task.add_done_callback(self._games.discard)

    def audio(self, token: str) -> bytes | None:
        for session in self._sessions.values():
            if (clip := session.audio(token)) is not None:
                return clip
        return None

    async def close(self) -> None:
        """Cancel games in progress; let finished ones be saved."""
        for task in self._games:
            task.cancel()
        await asyncio.gather(*self._games, return_exceptions=True)
        if self._saves:
            await asyncio.wait(self._saves, timeout=SHUTDOWN_GRACE_SECONDS)

    async def _play(self, session: Session, first_round: RoundStart) -> None:
        try:
            finished = await session.run(first_round)
        finally:
            self._sessions.pop(session.room.code, None)
        save = asyncio.create_task(store("game", self._save_game(finished)))
        self._saves.add(save)
        save.add_done_callback(self._saves.discard)

    def _check_source(self, deck: list[Song]) -> None:
        """A provider only has audio for songs of its own source; mock and off take any."""
        source = self._provider.source
        if source not in ("apple", "wikimedia"):
            return
        foreign = sum(song.source != source for song in deck)
        if foreign:
            raise ValueError(
                f"AUDIO_PROVIDER={source} cannot play {foreign} of the deck's {len(deck)} songs: "
                "check that DECK_NAME matches"
            )

    def _new_code(self) -> str:
        while True:
            code = "".join(secrets.choice(CODE_LETTERS) for _ in range(4))
            if code not in self._sessions:
                return code

    def _drop_abandoned(self) -> None:
        limit = clock() - EMPTY_ROOM_SECONDS
        for code, session in list(self._sessions.items()):
            in_lobby = session.room.phase is Phase.LOBBY  # a game may get its players back
            if in_lobby and session.is_empty and session.created_at < limit:
                del self._sessions[code]


# --- Players ----------------------------------------------------------------------


class Connection:
    """One browser. Messages are queued so a slow browser never stalls the game."""

    def __init__(self, websocket: WebSocket, lobby: Lobby, session: Session) -> None:
        self._websocket = websocket
        self._lobby = lobby
        self._session = session
        self._outbox: asyncio.Queue[Message] = asyncio.Queue()
        self._name: str | None = None

    async def serve(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            reader = tasks.create_task(self._read())
            writer = tasks.create_task(self._write())
            try:
                done, _ = await asyncio.wait((reader, writer), return_when=asyncio.FIRST_COMPLETED)
            finally:
                reader.cancel()
                writer.cancel()
                if self._name is not None:
                    self._session.leave(self._name)

        if writer in done:
            with suppress(WebSocketDisconnect, RuntimeError, OSError):
                await self._websocket.close(code=1011)

    async def _read(self) -> None:
        with suppress(WebSocketDisconnect):
            while True:
                self._handle(await self._receive())

    async def _write(self) -> None:
        try:
            while True:
                await self._websocket.send_json(await self._outbox.get())
        except WebSocketDisconnect:
            pass
        except Exception:
            logger.exception("WebSocket writer failed for room %s", self._session.room.code)

    async def _receive(self) -> ClientMessage | None:
        """The next message, or None if it is not valid."""
        event = await self._websocket.receive()
        if event["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(event.get("code", 1000))
        try:
            return _client_message.validate_json(event.get("text") or "")
        except ValueError:
            return None

    def _handle(self, message: ClientMessage | None) -> None:
        if message is None:
            self._error("Mensaje no válido.")
        elif isinstance(message, PingMessage):
            self._outbox.put_nowait({"type": "pong", "t": message.t, "server_now": clock()})
        elif isinstance(message, JoinMessage):
            self._join(message.name)
        elif self._name is None:
            self._error("Primero únete a la sala.")
        elif isinstance(message, StartMessage):
            self._start(self._name)
        elif isinstance(message, SkipMessage):
            self._session.skip(self._name)
        else:
            self._session.guess(self._name, message.text)

    def _join(self, name: str) -> None:
        if self._name is not None:
            self._error("Ya estás en la sala.")
            return
        try:
            self._session.join(name, self._outbox.put_nowait)
        except RoomFull:
            self._error("La sala está llena.")
        except GameAlreadyStarted:
            self._error("La partida ya empezó.")
        except ValueError:
            self._error("Ese nombre ya está en uso.")
        else:
            self._name = name

    def _start(self, name: str) -> None:
        if not self._session.is_host(name):
            self._error("Solo quien creó la sala puede empezar.")
            return
        try:
            self._lobby.start(self._session)
        except NotEnoughPlayers:
            self._error(f"Se necesitan al menos {self._session.room.min_players} jugadores.")
        except GameAlreadyStarted:
            self._error("La partida ya empezó.")

    def _error(self, text: str) -> None:
        self._outbox.put_nowait({"type": "error", "message": text})


# --- App ----------------------------------------------------------------------------


def create_app(
    *,
    provider: AudioProvider | None = None,
    load_deck: LoadDeck | None = None,
    save_game: SaveGame | None = None,
    save_scores: SaveScores | None = None,
    timing: Timing = Timing(),
    static_dir: Path = STATIC_DIR,
    seed_path: Path = SEED_PATH,
) -> FastAPI:
    """Build the app. Anything not given is configured from the environment."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        deck_loader, game_saver, score_saver = load_deck, save_game, save_scores
        if deck_loader is None or game_saver is None:
            dsn = os.environ.get("DATABASE_URL")
            if not dsn:
                raise RuntimeError("DATABASE_URL is not set (see .env.example)")
            if deck_loader is None:
                await asyncio.to_thread(_load_seed, dsn, seed_path)
            from_db, to_db = _postgres_storage(dsn, os.environ.get("DECK_NAME") or DEFAULT_DECK)
            deck_loader, game_saver = deck_loader or from_db, game_saver or to_db

        redis_client: redis.Redis | None = None
        if score_saver is None:
            if url := os.environ.get("REDIS_URL"):
                redis_client = redis.from_url(url, socket_timeout=1, socket_connect_timeout=1)
                score_saver = _redis_scores(redis_client)
            else:
                score_saver = _discard_scores

        async with httpx.AsyncClient() as http:
            app.state.http = http
            audio = provider or make_provider(os.environ.get("AUDIO_PROVIDER") or "mock", http)
            lobby = Lobby(audio, deck_loader, game_saver, score_saver, timing)
            app.state.lobby = lobby
            try:
                yield
            finally:
                await lobby.close()
                if redis_client is not None:
                    await redis_client.aclose()

    app = FastAPI(title="Heardle", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/room-limits")
    async def room_limits() -> dict[str, int]:
        return {"min_players": MIN_PLAYERS, "max_players": MAX_PLAYERS}

    @app.post("/rooms")
    async def create_room() -> dict[str, str]:
        try:
            return {"code": await app.state.lobby.create()}
        except (psycopg.Error, ValueError) as exc:
            logger.exception("could not create a room")
            raise HTTPException(503, "No hay un mazo disponible.") from exc

    @app.get("/audio/{round_token}")
    async def audio(round_token: str) -> Response:
        headers = {"Cache-Control": "no-store"}
        clip = app.state.lobby.audio(round_token)
        if clip is None:
            raise HTTPException(404, "Audio no disponible.", headers=headers)
        return Response(clip, media_type="audio/mpeg", headers=headers)

    @app.websocket("/ws/{code}")
    async def play(websocket: WebSocket, code: str) -> None:
        await websocket.accept()
        session = app.state.lobby.get(code)
        if session is None:
            await websocket.send_json({"type": "error", "message": "Esa sala no existe."})
            await websocket.close()
            return
        await Connection(websocket, app.state.lobby, session).serve()

    if static_dir.is_dir():  # last: it catches every other path
        app.mount("/", PageFiles(directory=static_dir, html=True), name="static")
    return app


app = create_app()


def main() -> None:
    uvicorn.run(app, host="0.0.0.0", port=8000)
