"""`python -m harness`: exit code 0 if every scenario passes, 1 otherwise."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import httpx
import psycopg

from harness.audit import auditoria_mazo
from harness.bots import BotError, Context
from harness.report import Run, publish
from harness.scenarios import SCENARIOS, Scenario
from heardle import DEFAULT_DECK
from heardle.db import repo
from heardle.models import Song

logger = logging.getLogger("harness")

REPORT_PATH = Path(__file__).parent / "out" / "report.csv"
SERVER_TIMEOUT = 60.0


async def wait_for_server(base_url: str, timeout: float = SERVER_TIMEOUT) -> bool:
    """The server loads the seed before answering, so healthy also means ready."""
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient(base_url=base_url, timeout=5) as http:
        while time.monotonic() < deadline:
            try:
                if (await http.get("/health")).status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
    return False


def audited_deck(dsn: str, name: str) -> list[Song] | None:
    """The deck, or None if it does not pass the audit."""
    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            return repo.get_deck(conn, name) if auditoria_mazo(conn, name) else None
    except psycopg.Error as exc:
        logger.error("No se pudo conectar a Postgres: %s", exc)
        return None


async def run_scenario(scenario: Scenario, context: Context) -> Run:
    """A crash counts as a failure and does not stop the other scenarios."""
    own = replace(context, latencies_ms=[])
    started = time.monotonic()
    try:
        passed = await scenario(own)
    except (BotError, httpx.HTTPError, OSError) as exc:
        logger.error("%s: %s", scenario.__name__, exc)
        passed = False
    except Exception:
        logger.exception("%s: error inesperado", scenario.__name__)
        passed = False
    return Run(scenario.__name__, passed, time.monotonic() - started, own.latencies_ms)


async def run(base_url: str, dsn: str, deck_name: str, repeat: int, report: Path) -> bool:
    if not await wait_for_server(base_url):
        logger.error("El servidor no respondió en %s", base_url)
        return False
    started = time.monotonic()
    deck = await asyncio.to_thread(audited_deck, dsn, deck_name)
    runs = [Run("auditoria_mazo", deck is not None, time.monotonic() - started)]
    if deck is not None:  # without a valid deck there is nothing to play
        context = Context(base_url, deck)
        for _ in range(repeat):
            # Together: the rooms are independent, and it loads the server a bit.
            runs += await asyncio.gather(*(run_scenario(s, context) for s in SCENARIOS))
    publish(runs, report)
    return all(r.passed for r in runs)


def _positive(text: str) -> int:
    if (value := int(text)) < 1:
        raise argparse.ArgumentTypeError("debe ser al menos 1")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="harness", description="Partidas simuladas con bots.")
    parser.add_argument("--repeat", type=_positive, default=1, help="veces que corre cada escenario")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    # Same .env as the server: with "apple", every round would download from Apple.
    if (provider := os.environ.get("AUDIO_PROVIDER") or "mock") != "mock":
        logger.error("El harness solo corre con AUDIO_PROVIDER=mock (está en %r)", provider)
        return 1
    if not (dsn := os.environ.get("DATABASE_URL")):
        logger.error("Falta DATABASE_URL (ver .env.example)")
        return 1
    passed = asyncio.run(
        run(
            os.environ.get("GAME_SERVER_URL") or "http://localhost:8000",
            dsn,
            os.environ.get("DECK_NAME") or DEFAULT_DECK,
            args.repeat,
            REPORT_PATH,
        )
    )
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
