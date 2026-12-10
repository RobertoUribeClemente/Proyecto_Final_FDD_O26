"""Data contract shared by the pipeline, the game and the harness."""

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict


class ChartItem(BaseModel):
    """One entry of Apple's most-played RSS chart."""

    id: int
    name: str
    artist_name: str


class Song(BaseModel):
    """A playable song. Mirrors the `songs` table (minus fetched_at)."""

    model_config = ConfigDict(frozen=True)

    track_id: int
    track_name: str
    artist_name: str
    answer_title: str
    aliases: list[str]
    artwork_url: str
    track_view_url: str
    genre: str
    release_date: date
    explicit: bool
    preview_url: str

    @classmethod
    def from_lookup(cls, result: dict[str, Any], answer_title: str, aliases: list[str]) -> "Song":
        """Build a Song from one item of an iTunes /lookup `results` list.

        Raises pydantic.ValidationError if a required field is missing.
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
            explicit=result.get("trackExplicitness") == "explicit",
            preview_url=result.get("previewUrl"),
        )
