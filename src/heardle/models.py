"""Data contract shared by the pipeline, the game and the harness."""

from datetime import date
from typing import Annotated, Any
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints, field_validator

from heardle.text import normalize

# Required text: surrounding whitespace is stripped and the result cannot be empty.
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# iTunes `trackExplicitness` values. Anything else (missing, null, unknown) is rejected.
_EXPLICITNESS = {"explicit": True, "cleaned": False, "notExplicit": False}

# The server downloads preview_url itself, so only Apple hosts are allowed (avoids SSRF).
_PREVIEW_HOST_SUFFIX = ".apple.com"


def _https_url(value: str) -> str:
    """Accept only an absolute https URL with a hostname, no credentials and no custom port."""
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("must be an absolute https URL")
    if parts.username or parts.password or parts.port not in (None, 443):
        raise ValueError("credentials and custom ports are not allowed")
    return value


def _apple_preview_url(value: str) -> str:
    """An https URL whose host is apple.com or one of its subdomains."""
    host = urlsplit(_https_url(value)).hostname or ""
    if host != "apple.com" and not host.endswith(_PREVIEW_HOST_SUFFIX):
        raise ValueError("preview_url must point to an Apple host")
    return value


def _has_guessable_text(value: str) -> str:
    """Reject text that normalizes to "" (e.g. "!!!"): nobody could guess it."""
    if not normalize(value):
        raise ValueError("text is empty after normalization")
    return value


HttpsUrl = Annotated[NonEmptyStr, AfterValidator(_https_url)]
PreviewUrl = Annotated[NonEmptyStr, AfterValidator(_apple_preview_url)]
GuessText = Annotated[NonEmptyStr, AfterValidator(_has_guessable_text)]


class ChartItem(BaseModel):
    """One entry of Apple's most-played RSS chart."""

    id: int
    name: NonEmptyStr
    artist_name: NonEmptyStr


class Song(BaseModel):
    """A playable song. Mirrors the `songs` table (minus fetched_at)."""

    model_config = ConfigDict(frozen=True)

    track_id: int
    track_name: NonEmptyStr
    artist_name: NonEmptyStr
    answer_title: GuessText
    aliases: tuple[GuessText, ...]  # tuple, not list: a frozen model must be hashable
    artwork_url: HttpsUrl
    track_view_url: HttpsUrl
    genre: NonEmptyStr
    release_date: date
    explicit: bool
    preview_url: PreviewUrl

    @field_validator("explicit", mode="before")
    @classmethod
    def _parse_explicitness(cls, value: Any) -> bool:
        """Accept a bool (rows from Postgres) or a known iTunes explicitness string."""
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value in _EXPLICITNESS:
            return _EXPLICITNESS[value]
        raise ValueError(f"unknown trackExplicitness: {value!r}")

    @classmethod
    def from_lookup(cls, result: dict[str, Any], answer_title: str, aliases: list[str]) -> "Song":
        """Build a Song from one item of an iTunes /lookup `results` list.

        Raises pydantic.ValidationError if a required field is missing or invalid.
        """
        artwork = result.get("artworkUrl100")
        if isinstance(artwork, str):
            artwork = artwork.replace("100x100bb", "600x600bb")
        release = result.get("releaseDate")
        if isinstance(release, str):
            release = release[:10]  # "2021-06-04T07:00:00Z" -> "2021-06-04"
        return cls(
            track_id=result.get("trackId"),
            track_name=result.get("trackName"),
            artist_name=result.get("artistName"),
            answer_title=answer_title,
            aliases=aliases,
            artwork_url=artwork,
            track_view_url=result.get("trackViewUrl"),
            genre=result.get("primaryGenreName"),
            release_date=release,
            explicit=result.get("trackExplicitness"),
            preview_url=result.get("previewUrl"),
        )
