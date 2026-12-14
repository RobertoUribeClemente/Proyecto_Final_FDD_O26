"""Check a player's guess against the song being played."""

import re

from rapidfuzz import fuzz

from heardle.models import Song
from heardle.text import normalize, strip_answer_annotation

SHORT_TITLE_MAX_LEN = 4
_NUMBER = re.compile(r"\d+")


def _omits_words(guess: str, candidate: str) -> bool:
    # Consume candidate words in order to detect dropped words, including repeats.
    guess_words = guess.split()
    candidate_words = candidate.split()
    remaining_words = iter(candidate_words)
    return len(guess_words) < len(candidate_words) and all(word in remaining_words for word in guess_words)


def _numbers_differ(guess: str, candidate: str) -> bool:
    """Symphony 5 is not symphony 40, however similar the rest of the text is."""
    ours, theirs = _NUMBER.findall(guess), _NUMBER.findall(candidate)
    return bool(ours and theirs) and ours != theirs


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
        and not _numbers_differ(normalized_guess, candidate)
        for candidate in candidates
    )
