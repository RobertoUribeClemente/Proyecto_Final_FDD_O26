"""Text normalization shared by the pipeline and the game."""

import re
import unicodedata

_NON_WORD = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")
_APOSTROPHES = str.maketrans("", "", "'‘’")
_ANSWER_ANNOTATION = re.compile(
    r"\s*(?:"
    r"\(\s*from\s+[^()]+\s+soundtrack\s*\)"
    r"|\(\s*(?:opening|ending)\s+[^()]+\bversi[oó]n\b[^()]*\)"
    r"|\[\s*[^\[\]]+\s+version\s*\]"
    r")\s*\Z",
    re.IGNORECASE,
)


def normalize(text: str) -> str:
    """Fold case, strip accents and apostrophes, and treat other punctuation as spaces.

    >>> normalize("Tití Me Preguntó")
    'titi me pregunto'
    """
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    no_accents = "".join(c for c in decomposed if not unicodedata.combining(c)).translate(_APOSTROPHES)
    no_punct = _NON_WORD.sub(" ", no_accents).replace("_", " ")
    return _SPACES.sub(" ", no_punct).strip()


def strip_answer_annotation(title: str) -> str:
    """Remove a trailing soundtrack, theme or bracketed version credit from a title."""
    prefix = _ANSWER_ANNOTATION.sub("", title).rstrip()
    return prefix or title
