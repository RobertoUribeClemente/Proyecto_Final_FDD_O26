"""Auditoría del mazo para el harness."""

import logging
from typing import Any

from psycopg import Connection, Error
from pydantic import ValidationError

from heardle.db import repo
from heardle.models import Song

logger = logging.getLogger(__name__)


def auditoria_mazo(conn: Connection[Any], name: str) -> bool:
    """Comprueba que el mazo tenga canciones válidas con track_id únicos."""
    try:
        songs = repo.get_deck(conn, name)
    except ValidationError as exc:
        logger.error("El mazo %r contiene datos de canción inválidos: %s", name, exc)
        return False
    except (Error, ValueError) as exc:
        logger.error("No se pudo leer el mazo %r: %s", name, exc)
        return False

    if not songs:
        logger.error("El mazo %r no existe o está vacío", name)
        return False

    seen: set[int] = set()
    for position, song in enumerate(songs, start=1):
        try:
            # Pydantic puede omitir la validación de instancias ya construidas.
            validated = Song.model_validate(dict(song))
        except ValidationError as exc:
            logger.error("Canción inválida en el mazo %r, posición %d: %s", name, position, exc)
            return False

        if validated.track_id in seen:
            logger.error("El mazo %r repite el track_id %d", name, validated.track_id)
            return False
        seen.add(validated.track_id)

    return True
