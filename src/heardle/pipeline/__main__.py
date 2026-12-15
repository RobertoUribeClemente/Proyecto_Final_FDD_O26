"""Command-line interface for building and exporting Heardle decks."""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import psycopg
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import TypeAdapter

from heardle.apple.client import DEFAULT_CHART_LIMIT, DEFAULT_COUNTRY, AppleClient, AppleError
from heardle.db import repo
from heardle.db.seed import load_seed
from heardle.models import Song
from heardle.pipeline.build import build_deck, validate_curated_track_ids
from heardle.pipeline.clips import Piece, build_clips
from heardle.pipeline.export import write_seed
from heardle.pipeline.raw_store import RawStore, RawStoreError
from heardle.wikimedia.client import WikimediaClient, WikimediaError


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
    clips = commands.add_parser(
        "build-clips", help="Cut clips from public-domain recordings on Wikimedia Commons"
    )
    clips.add_argument("--pieces", type=Path, default=Path("data/wikimedia/pieces.json"),
                       help="Path to the list of pieces (default: %(default)s)")
    clips.add_argument("--clips", type=Path, default=Path("data/clips"),
                       help="Folder for the MP3 clips (default: %(default)s)")
    clips.add_argument("--out", type=Path, default=Path("data/seed/clasica-wikimedia.json"),
                       help="Path to the output deck (default: %(default)s)")
    clips.add_argument("--deck", default="clasica-wikimedia", help="Deck name (default: %(default)s)")
    load = commands.add_parser("load-seed", help="Add an exported deck to the database and freeze it")
    load.add_argument(
        "--file", type=Path, required=True, help="Path to a JSON file written by export-seed"
    )
    for command in (build, freeze, export):
        command.add_argument("--deck", required=True, help="Deck name")
    return parser


def _build_clips(args: argparse.Namespace) -> str:
    pieces = TypeAdapter(list[Piece]).validate_json(args.pieces.read_bytes())
    with WikimediaClient() as client:
        songs = build_clips(pieces, client, RawStore(), args.clips, args.out, args.deck)
    return f"Wrote {len(songs)} clip(s) to {args.clips} and deck {args.deck!r} to {args.out}."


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
    write_seed(args.out, args.deck, songs)
    return f"Exported {len(songs)} song(s) from {args.deck!r} to {args.out}."


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn and args.command != "build-clips":  # it only writes files
        print("Error: set DATABASE_URL to the PostgreSQL connection string.", file=sys.stderr)
        return 1

    try:
        message = _build_clips(args) if args.command == "build-clips" else _run(args, dsn)
    except (
        AppleError, RawStoreError, BotoCoreError, ClientError, psycopg.Error,
        repo.RepoError, WikimediaError, OSError, ValueError,
    ) as exc:
        print(f"Error ({args.command}): {exc}", file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
