"""PostgreSQL persistence package for Heardle."""

from heardle.db.repo import (
    DeckNotFoundError,
    DuplicateTrackError,
    FrozenDeckError,
    RepoError,
    UnknownTrackError,
    create_or_replace_deck,
    freeze_deck,
    get_deck,
    is_frozen,
    upsert_song,
)

__all__ = [
    "DeckNotFoundError",
    "DuplicateTrackError",
    "FrozenDeckError",
    "RepoError",
    "UnknownTrackError",
    "create_or_replace_deck",
    "freeze_deck",
    "get_deck",
    "is_frozen",
    "upsert_song",
]
