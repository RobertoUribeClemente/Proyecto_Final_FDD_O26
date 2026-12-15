"""Write decks to JSON in the format that the seed loader reads."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from heardle.models import Song


def write_seed(out: Path, deck: str, songs: list[Song]) -> None:
    payload = {"deck": deck, "songs": [song.model_dump(mode="json") for song in songs]}
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write beside the destination so a failed export leaves any previous seed intact.
    file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=out.parent, delete=False)
    temp_path = Path(file.name)
    try:
        with file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
            file.write("\n")
        temp_path.chmod(0o644)
        temp_path.replace(out)
    finally:
        temp_path.unlink(missing_ok=True)
