"""Check a player's guess against the song being played."""

from rapidfuzz import fuzz

from heardle.models import Song
from heardle.text import normalize


def is_correct(guess: str, song: Song, threshold: int = 85) -> bool:
    """True if the normalized guess is close enough to the title or any alias.

    Uses rapidfuzz's `fuzz.ratio` (0-100) so small typos still count.
    """
    normalized_guess = normalize(guess)
    if not normalized_guess:
        return False
    candidates = (song.answer_title, *song.aliases)
    return any(
        fuzz.ratio(normalized_guess, normalize(candidate)) >= threshold
        for candidate in candidates
    )
