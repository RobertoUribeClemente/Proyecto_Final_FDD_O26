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
from heardle.db.seed import load_seed
from heardle.models import Song
from heardle.pipeline.build import build_deck, validate_curated_track_ids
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
    build = commands.add_parser("build", help="Build a deck from Apple's chart or curated track IDs")
    build.add_argument(
        "--country", default=DEFAULT_COUNTRY, help="Apple storefront (default: %(default)s)"
    )
    source = build.add_mutually_exclusive_group()
    source.add_argument(
        "--limit",
        type=_positive_int,
        default=DEFAULT_CHART_LIMIT,
        help="Number of chart entries to request (default: %(default)s)",
    )
    source.add_argument(
        "--track-ids", type=Path, metavar="FILE", help="Path to a JSON array of Apple track IDs"
    )
    freeze = commands.add_parser("freeze", help="Freeze a deck's membership and order")
    export = commands.add_parser("export-seed", help="Export ordered song metadata as JSON")
    export.add_argument("--out", type=Path, required=True, help="Path to the output JSON file")
    load = commands.add_parser("load-seed", help="Add an exported deck to the database and freeze it")
    load.add_argument(
        "--file", type=Path, required=True, help="Path to a JSON file written by export-seed"
    )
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
    track_ids: list[int] | None = None
    if args.command == "build" and args.track_ids is not None:
        payload = json.loads(args.track_ids.read_text(encoding="utf-8"))
        track_ids = validate_curated_track_ids(payload)

    with psycopg.connect(dsn) as conn:
        if args.command == "build":
            store = RawStore()
            with AppleClient(country=args.country, chart_limit=args.limit) as client:
                count = build_deck(args.deck, client, store, conn, track_ids=track_ids)
            summary = f"Built deck {args.deck!r} with {count} song(s)."
            if track_ids is not None:
                summary += f" Raw run ID: {store.run_id}."
            return summary
        if args.command == "freeze":
            repo.freeze_deck(conn, args.deck)
            return f"Froze deck {args.deck!r}."
        if args.command == "load-seed":
            name, count = load_seed(conn, args.file)
            return f"Loaded and froze deck {name!r} with {count} song(s)."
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
