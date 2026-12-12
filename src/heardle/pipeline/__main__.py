"""Command-line interface for building and exporting Heardle decks."""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from tempfile import NamedTemporaryFile

import psycopg
from botocore.exceptions import BotoCoreError, ClientError

from heardle.apple.client import DEFAULT_CHART_LIMIT, DEFAULT_COUNTRY, AppleClient, AppleError
from heardle.db import repo
from heardle.models import Song
from heardle.pipeline.build import build_deck
from heardle.pipeline.raw_store import RawStore, RawStoreError


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m heardle.pipeline",
        description="Manage Heardle decks in the PostgreSQL database set by DATABASE_URL.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="Build a deck from Apple's most-played chart")
    build.add_argument(
        "--country", default=DEFAULT_COUNTRY, help="Apple storefront (default: %(default)s)"
    )
    build.add_argument(
        "--limit",
        type=_positive_int,
        default=DEFAULT_CHART_LIMIT,
        help="Number of chart entries to request (default: %(default)s)",
    )
    freeze = commands.add_parser("freeze", help="Freeze a deck's membership and order")
    export = commands.add_parser("export-seed", help="Export ordered song metadata as JSON")
    export.add_argument("--out", type=Path, required=True, help="Path to the output JSON file")
    for command in (build, freeze, export):
        command.add_argument("--deck", required=True, help="Deck name")
    return parser


def _write_seed(out: Path, deck: str, songs: list[Song]) -> None:
    payload = {"deck": deck, "songs": [song.model_dump(mode="json") for song in songs]}
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write beside the destination so a failed export leaves any previous seed intact.
    file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=out.parent, delete=False)
    temp_path = Path(file.name)
    try:
        with file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
            file.write("\n")
        temp_path.chmod(0o644)
        temp_path.replace(out)
    finally:
        temp_path.unlink(missing_ok=True)


def _run(args: argparse.Namespace, dsn: str) -> str:
    with psycopg.connect(dsn) as conn:
        if args.command == "build":
            store = RawStore()
            with AppleClient(country=args.country, chart_limit=args.limit) as client:
                count = build_deck(args.deck, client, store, conn)
            return f"Built deck {args.deck!r} with {count} song(s)."
        if args.command == "freeze":
            repo.freeze_deck(conn, args.deck)
            return f"Froze deck {args.deck!r}."
        songs = repo.get_deck(conn, args.deck)

    if not songs:
        raise ValueError(f"Deck {args.deck!r} does not exist or has no songs")
    _write_seed(args.out, args.deck, songs)
    return f"Exported {len(songs)} song(s) from {args.deck!r} to {args.out}."


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        print("Error: set DATABASE_URL to the PostgreSQL connection string.", file=sys.stderr)
        return 1

    try:
        message = _run(args, dsn)
    except (
        AppleError, RawStoreError, BotoCoreError, ClientError, psycopg.Error,
        repo.RepoError, OSError, ValueError,
    ) as exc:
        print(f"Error ({args.command}): {exc}", file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
