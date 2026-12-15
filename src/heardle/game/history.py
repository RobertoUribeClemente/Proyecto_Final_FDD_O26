"""Which songs this server has played, so that the next games use others."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from heardle.models import Song


class SongHistory:
    """In memory: restarting the server forgets it."""

    def __init__(self) -> None:
        self._played: dict[int, None] = {}  # track ids, the latest at the end

    def add(self, songs: Iterable[Song]) -> None:
        for song in songs:
            self._played.pop(song.track_id, None)
            self._played[song.track_id] = None

    def rank(self) -> Mapping[int, int]:
        """1 for the older half of the played songs and 2 for the latest; new songs have none.

        Halves, and not the exact order: otherwise each lap of the deck would repeat
        the same games in the same order.
        """
        half = len(self._played) / 2
        return {track_id: 1 if i < half else 2 for i, track_id in enumerate(self._played)}
