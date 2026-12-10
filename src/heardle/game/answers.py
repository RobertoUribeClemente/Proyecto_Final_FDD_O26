"""Check a player's guess against the song being played."""

from rapidfuzz import fuzz

from heardle.models import Song
from heardle.text import normalize

SHORT_TITLE_MAX_LEN = 4


def _matches(normalized_guess: str, candidate: str, threshold: int) -> bool:
    """Exact match for short candidates; fuzzy match for longer ones."""
    normalized_candidate = normalize(candidate)
    if len(normalized_candidate) <= SHORT_TITLE_MAX_LEN:
        return normalized_guess == normalized_candidate
    return fuzz.ratio(normalized_guess, normalized_candidate) >= threshold


def is_correct(guess: str, song: Song, threshold: int = 85) -> bool:
    """True if the normalized guess matches the title or any alias.

    Titles and aliases of up to SHORT_TITLE_MAX_LEN normalized characters must
    match exactly ("one" vs "once" scores 85.7). Longer ones use rapidfuzz's
    `fuzz.ratio` (0-100) so small typos still count.
    """
    normalized_guess = normalize(guess)
    if not normalized_guess:
        return False
    candidates = (song.answer_title, *song.aliases)
    return any(_matches(normalized_guess, candidate, threshold) for candidate in candidates)
