# Proyecto_Final_FDD_O26

Este es el repositorio del proyecto final de la materia Fuentes de Datos.

Integrantes:
- Natalia Agredo López - 213619
- José Roberto Uribe Clemente - 214129

## Desarrollo

Requisitos: [uv](https://docs.astral.sh/uv/) (instala Python 3.13 solo), Docker con Compose y `ffmpeg` (las pruebas de audio lo usan; en Ubuntu: `sudo apt install ffmpeg`).

```bash
uv sync                 # instala dependencias
uv run pytest -v        # corre las pruebas
cp .env.example .env    # variables locales (.env nunca se sube al repo)
docker compose config   # valida docker-compose.yml
```

## Documentación del proyecto

- Diseño: [2026-12-08-heardle-apple-aws-design.md](2026-12-08-heardle-apple-aws-design.md)
- Plan de implementación: [2026-12-09-heardle-implementacion.md](2026-12-09-heardle-implementacion.md)
- Contrato de datos (pipeline ↔ juego): `src/heardle/models.py` (`Song`, `ChartItem`), `src/heardle/text.py` (`normalize`) y `src/heardle/db/schema.sql`
