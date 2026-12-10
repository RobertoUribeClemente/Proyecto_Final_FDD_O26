"""Text normalization shared by the pipeline and the game."""

import re
import unicodedata

_NON_WORD = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")


def normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation, and collapse whitespace.

    >>> normalize("Tití Me Preguntó")
    'titi me pregunto'
    """
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    no_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    no_punct = _NON_WORD.sub(" ", no_accents).replace("_", " ")
    return _SPACES.sub(" ", no_punct).strip()
