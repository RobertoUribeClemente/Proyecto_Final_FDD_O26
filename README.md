# Proyecto_Final_FDD_O26

Este es el repositorio del proyecto final de la materia Fuentes de Datos.

Integrantes:
- Natalia Agredo López - 213619
- José Roberto Uribe Clemente - 214129

## Desarrollo

Requisitos: [uv](https://docs.astral.sh/uv/) (instala Python 3.13 solo) y Docker con Compose.

```bash
uv sync                 # instala dependencias
uv run pytest -v        # corre las pruebas
cp .env.example .env    # variables locales (.env nunca se sube al repo)
docker compose config   # valida docker-compose.yml
```
