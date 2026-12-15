"""PostgreSQL repository for songs and decks."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from heardle.models import Song

_UPSERT_SONG_SQL = """
INSERT INTO songs (
    track_id,
    track_name,
    artist_name,
    answer_title,
    aliases,
    artwork_url,
    track_view_url,
    genre,
    release_date,
    explicit,
    preview_url,
    credit,
    license,
    fetched_at
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp())
ON CONFLICT (track_id) DO UPDATE SET
    track_name = EXCLUDED.track_name,
    artist_name = EXCLUDED.artist_name,
    answer_title = EXCLUDED.answer_title,
    aliases = EXCLUDED.aliases,
    artwork_url = EXCLUDED.artwork_url,
    track_view_url = EXCLUDED.track_view_url,
    genre = EXCLUDED.genre,
    release_date = EXCLUDED.release_date,
    explicit = EXCLUDED.explicit,
    preview_url = EXCLUDED.preview_url,
    credit = EXCLUDED.credit,
    license = EXCLUDED.license,
    fetched_at = clock_timestamp()
"""

_GET_DECK_SQL = """
SELECT
    s.track_id,
    s.track_name,
    s.artist_name,
    s.answer_title,
    s.aliases,
    s.artwork_url,
    s.track_view_url,
    s.genre,
    s.release_date,
    s.explicit,
    s.preview_url,
    s.credit,
    s.license
FROM decks AS d
JOIN deck_songs AS ds ON ds.deck_id = d.id
JOIN songs AS s ON s.track_id = ds.track_id
WHERE d.name = %s
ORDER BY ds.position ASC
"""


class RepoError(Exception):
    """Base error for repository operations."""


class FrozenDeckError(RepoError, RuntimeError):
    """Raised when attempting to modify a frozen deck."""


class FrozenSongError(RepoError, RuntimeError):
    """Raised when a load would change songs that belong to a frozen deck."""


class DeckNotFoundError(RepoError, LookupError):
    """Raised when an operation requires an existing deck that does not exist."""


class DuplicateTrackError(RepoError, ValueError):
    """Raised when a deck definition contains duplicate track IDs."""


class UnknownTrackError(RepoError, ValueError):
    """Raised when a deck references track IDs that are missing from songs."""


_PG_BIGINT_MIN = -(2**63)
_PG_BIGINT_MAX = 2**63 - 1


def _require_non_empty_str(value: str, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string, got {type(value).__name__}")
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or blank")
    return value


def _validate_track_id(track_id: int) -> int:
    if isinstance(track_id, bool) or not isinstance(track_id, int):
        raise TypeError(f"track_id must be an int, got {type(track_id).__name__}")
    if not (_PG_BIGINT_MIN <= track_id <= _PG_BIGINT_MAX):
        raise ValueError(
            f"track_id {track_id} is outside signed PostgreSQL BIGINT range "
            f"[{_PG_BIGINT_MIN}, {_PG_BIGINT_MAX}]"
        )
    return track_id


def _validate_track_ids(track_ids: list[int]) -> list[int]:
    if not isinstance(track_ids, list):
        raise TypeError(f"track_ids must be a list of ints, got {type(track_ids).__name__}")
    seen: set[int] = set()
    duplicates: list[int] = []
    for tid in track_ids:
        _validate_track_id(tid)
        if tid in seen:
            duplicates.append(tid)
        seen.add(tid)
    if duplicates:
        raise DuplicateTrackError(f"Duplicate track_id(s) in deck: {duplicates}")
    return list(track_ids)


@contextmanager
def _atomic_unit(conn: psycopg.Connection[Any]) -> Iterator[None]:
    """Run a multi-statement operation atomically without hidden outer commits.

    Caller owns top-level transaction boundaries when ``conn.autocommit`` is False:
    - On an ``autocommit=True`` connection, opens a top-level ``BEGIN ... COMMIT`` block.
    - On an ``autocommit=False`` connection, starts an uncommitted transaction if
      currently ``IDLE``, then uses a ``SAVEPOINT`` so failures roll back only this
      operation without committing or aborting the caller's outer transaction.
    """
    if conn.autocommit:
        with conn.transaction():
            yield
        return

    if conn.info.transaction_status == TransactionStatus.IDLE:
        conn.execute("SELECT 1")

    with conn.transaction():
        yield


def upsert_song(conn: psycopg.Connection[Any], song: Song) -> None:
    """Insert or update a validated Song keyed by ``track_id``.

    Refreshes ``fetched_at`` on updates and converts ``song.aliases`` to ``TEXT[]``.
    Participates in the caller's transaction without committing.
    """
    if not isinstance(song, Song):
        raise TypeError(f"song must be a Song instance, got {type(song).__name__}")
    _validate_track_id(song.track_id)

    with _atomic_unit(conn):
        conn.execute(
            _UPSERT_SONG_SQL,
            (
                song.track_id,
                song.track_name,
                song.artist_name,
                song.answer_title,
                list(song.aliases),
                song.artwork_url,
                song.track_view_url,
                song.genre,
                song.release_date,
                song.explicit,
                song.preview_url,
                song.credit,
                song.license,
            ),
        )


def create_or_replace_deck(
    conn: psycopg.Connection[Any],
    name: str,
    source: str,
    track_ids: list[int],
) -> None:
    """Create a deck or atomically replace an existing non-frozen deck.

    Preserves the supplied ``track_ids`` order. Raises ``DuplicateTrackError`` on
    duplicate IDs, ``UnknownTrackError`` if any track ID is missing from ``songs``,
    and ``FrozenDeckError`` if the deck is frozen. Existing data is left untouched
    if any validation or constraint check fails.
    """
    _require_non_empty_str(name, field_name="name")
    _require_non_empty_str(source, field_name="source")
    validated_ids = _validate_track_ids(track_ids)

    with _atomic_unit(conn):
        with conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                "SELECT id, frozen FROM decks WHERE name = %s FOR UPDATE",
                (name,),
            )
            row = cur.fetchone()
            if row is not None and row[1]:
                raise FrozenDeckError(f"Deck {name!r} is frozen and cannot be modified")

            if validated_ids:
                cur.execute(
                    "SELECT track_id FROM songs WHERE track_id = ANY(%s::bigint[])",
                    (validated_ids,),
                )
                existing_ids = {int(r[0]) for r in cur.fetchall()}
                missing = [tid for tid in validated_ids if tid not in existing_ids]
                if missing:
                    raise UnknownTrackError(f"Unknown track_id(s): {missing}")

            if row is None:
                cur.execute(
                    """
                    INSERT INTO decks (name, source)
                    VALUES (%s, %s)
                    ON CONFLICT (name) DO NOTHING
                    """,
                    (name, source),
                )
                cur.execute(
                    "SELECT id, frozen FROM decks WHERE name = %s FOR UPDATE",
                    (name,),
                )
                row = cur.fetchone()
                if row is None:  # pragma: no cover - defensive guard
                    raise RepoError(f"Failed to load or create deck {name!r}")
                if row[1]:
                    raise FrozenDeckError(f"Deck {name!r} is frozen and cannot be modified")

            deck_id = int(row[0])

            cur.execute(
                """
                UPDATE decks
                SET source = %s
                WHERE id = %s AND NOT frozen
                RETURNING id
                """,
                (source, deck_id),
            )
            if cur.fetchone() is None:
                raise FrozenDeckError(f"Deck {name!r} is frozen and cannot be modified")

            cur.execute("DELETE FROM deck_songs WHERE deck_id = %s", (deck_id,))
            if validated_ids:
                try:
                    cur.executemany(
                        """
                        INSERT INTO deck_songs (deck_id, track_id, position)
                        VALUES (%s, %s, %s)
                        """,
                        [(deck_id, tid, pos) for pos, tid in enumerate(validated_ids)],
                    )
                except psycopg.errors.ForeignKeyViolation as exc:
                    raise UnknownTrackError(
                        "Referenced song does not exist during deck replacement"
                    ) from exc


def get_deck(conn: psycopg.Connection[Any], name: str) -> list[Song]:
    """Return the validated songs of ``name`` in deck order, or ``[]`` if empty/missing."""
    _require_non_empty_str(name, field_name="name")
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute(_GET_DECK_SQL, (name,))
        rows = cur.fetchall()

    return [
        Song(
            track_id=row[0],
            track_name=row[1],
            artist_name=row[2],
            answer_title=row[3],
            aliases=tuple(row[4]),
            artwork_url=row[5],
            track_view_url=row[6],
            genre=row[7],
            release_date=row[8],
            explicit=row[9],
            preview_url=row[10],
            credit=row[11],
            license=row[12],
        )
        for row in rows
    ]


def freeze_deck(conn: psycopg.Connection[Any], name: str) -> None:
    """Freeze an existing deck's membership and order.

    Acquires the row lock on the deck without committing the caller's transaction.
    Raises ``DeckNotFoundError`` if the deck does not exist.
    """
    _require_non_empty_str(name, field_name="name")
    with _atomic_unit(conn):
        with conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                "UPDATE decks SET frozen = TRUE WHERE name = %s RETURNING id",
                (name,),
            )
            if cur.fetchone() is None:
                raise DeckNotFoundError(f"Deck {name!r} does not exist")


def is_frozen(conn: psycopg.Connection[Any], name: str) -> bool:
    """Return ``True`` if ``name`` exists and is frozen, ``False`` otherwise."""
    _require_non_empty_str(name, field_name="name")
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("SELECT frozen FROM decks WHERE name = %s", (name,))
        row = cur.fetchone()
    return bool(row[0]) if row is not None else False
