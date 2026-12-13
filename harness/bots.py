"""Simulated players: they speak the same WebSocket protocol as the browser."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from heardle.models import Song

Message = dict[str, Any]

MESSAGE_TIMEOUT = 60.0  # longer than a round plus its reveal
CLOCK_MARGIN = 0.05  # guesses and skips sent too early are ignored


class BotError(Exception):
    """The server did something a bot cannot continue from."""


@dataclass
class Context:
    """What every scenario needs. Times are in seconds."""

    base_url: str
    deck: list[Song]
    guess_interval: float = 0.6  # the server asks for 0.5 s between guesses
    away_seconds: float = 10.0
    reconnect_seconds: float = 30.0
    latencies_ms: list[float] = field(default_factory=list)


class Bot:
    def __init__(self, context: Context, code: str, name: str) -> None:
        self.name = name
        self.titles: list[str] = []
        self.log: list[Message] = []  # every message received, in order
        self.in_round = False
        self._context = context
        self._url = f"{context.base_url.replace('http', 'ws', 1)}/ws/{code}"
        self._socket: ClientConnection | None = None
        self._reader: asyncio.Task[None] | None = None
        # None marks a closed connection.
        self._inbox: asyncio.Queue[Message | None] = asyncio.Queue()
        self._results: asyncio.Queue[Message | None] = asyncio.Queue()

    # --- Connection -------------------------------------------------------------

    async def join(self) -> Message:
        """Connect and take a seat; also used to come back after `leave`."""
        self._inbox, self._results = asyncio.Queue(), asyncio.Queue()
        self._socket = await connect(self._url)
        self._reader = asyncio.create_task(self._read(self._socket))
        await self.send(type="join", name=self.name)
        lobby = await self.wait("lobby")
        self.titles = lobby["titles"]
        return lobby

    async def leave(self) -> None:
        if self._socket is not None:
            await self._socket.close()
        if self._reader is not None:
            await self._reader

    async def _read(self, socket: ClientConnection) -> None:
        with suppress(ConnectionClosed):
            async for raw in socket:
                message: Message = json.loads(raw)
                self.log.append(message)
                kind = message["type"]
                if kind == "round_start":
                    self.in_round = True
                elif kind in ("round_end", "game_end"):
                    self.in_round = False
                # Apart, because the round can end while a guess is on its way.
                queue = self._results if kind == "guess_result" else self._inbox
                queue.put_nowait(message)
        self.in_round = False
        self._inbox.put_nowait(None)
        self._results.put_nowait(None)

    async def send(self, **message: Any) -> None:
        assert self._socket is not None
        try:
            await self._socket.send(json.dumps(message))
        except ConnectionClosed as exc:
            raise BotError(f"{self.name}: se cerró la conexión") from exc

    async def wait(self, *kinds: str, timeout: float = MESSAGE_TIMEOUT) -> Message:
        """Next message of one of these types, discarding earlier ones."""
        return await self._next(self._inbox, kinds, timeout)

    async def _next(
        self, queue: asyncio.Queue[Message | None], kinds: tuple[str, ...], timeout: float
    ) -> Message:
        try:
            async with asyncio.timeout(timeout):
                while (message := await queue.get()) is not None:
                    if message["type"] in kinds:
                        return message
                    if message["type"] == "error":
                        raise BotError(f"{self.name}: error del servidor: {message['message']}")
        except TimeoutError as exc:
            raise BotError(f"{self.name}: no llegó {' ni '.join(kinds)} en {timeout:g} s") from exc
        raise BotError(f"{self.name}: se cerró la conexión")

    # --- Playing ------------------------------------------------------------------

    async def guess(self, title: str) -> Message:
        """Send a guess and return its result, recording how long it took."""
        while True:
            sent = time.perf_counter()
            await self.send(type="guess", text=title)
            result = await self._next(self._results, ("guess_result",), MESSAGE_TIMEOUT)
            self._context.latencies_ms.append((time.perf_counter() - sent) * 1000)
            if not result["too_soon"]:
                return result
            await asyncio.sleep(self._context.guess_interval)

    async def skip_reveal(self, round_end: Message) -> None:
        await asyncio.sleep(round_end["skip_after"] + CLOCK_MARGIN)
        await self.send(type="skip")


@asynccontextmanager
async def started_game(context: Context, players: int) -> AsyncIterator[list[Bot]]:
    """A new room with this many bots, already started by its host."""
    async with httpx.AsyncClient(base_url=context.base_url) as http:
        response = await http.post("/rooms")
        response.raise_for_status()
    bots = [Bot(context, response.json()["code"], f"bot-{n}") for n in range(1, players + 1)]
    try:
        for bot in bots:  # in order: the first one is the host
            await bot.join()
        await bots[0].send(type="start")
        yield bots
    finally:
        await asyncio.gather(*(bot.leave() for bot in bots), return_exceptions=True)
