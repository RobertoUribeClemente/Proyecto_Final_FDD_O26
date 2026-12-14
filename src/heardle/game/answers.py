"""Check a player's guess against the song being played."""

from rapidfuzz import fuzz

from heardle.models import Song
from heardle.text import normalize, strip_answer_annotation

SHORT_TITLE_MAX_LEN = 4


def _omits_words(guess: str, candidate: str) -> bool:
    # Consume candidate words in order to detect dropped words, including repeats.
    guess_words = guess.split()
    candidate_words = candidate.split()
    remaining_words = iter(candidate_words)
    return len(guess_words) < len(candidate_words) and all(word in remaining_words for word in guess_words)


def is_correct(guess: str, song: Song, threshold: int = 85) -> bool:
    """True if the normalized guess matches the title or any alias.

    Titles and aliases of up to SHORT_TITLE_MAX_LEN normalized characters must
    match exactly after ignoring spacing ("one" vs "once" scores 85.7).
    Longer ones allow small typos while requiring every word in an otherwise exact guess.
    """
    normalized_guess = normalize(guess)
    if not normalized_guess:
        return False
    # Frozen decks may predate aliases for titles with these annotations.
    base_title = normalize(strip_answer_annotation(song.answer_title))
    candidates = {base_title, normalize(song.answer_title), *(normalize(alias) for alias in song.aliases)}
    compact_guess = normalized_guess.replace(" ", "")
    if any(compact_guess == candidate.replace(" ", "") for candidate in candidates):
        return True
    # Legacy aliases can split apostrophes into words and hide an omission from the base title.
    if _omits_words(normalized_guess, base_title):
        return False
    return any(
        len(candidate) > SHORT_TITLE_MAX_LEN
        and fuzz.ratio(normalized_guess, candidate) >= threshold
        and not _omits_words(normalized_guess, candidate)
        for candidate in candidates
    )
