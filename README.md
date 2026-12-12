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

## Pipeline de mazos

La CLI requiere `DATABASE_URL` con una conexión a Postgres donde ya se haya aplicado
`src/heardle/db/schema.sql`. `build` usa el chart de México con 50 entradas por defecto.
Puedes cambiar esos valores con `--country` y `--limit`. Si `S3_BUCKET` está vacío,
los JSON crudos se guardan en `data/raw/`. Con un bucket configurado, se guardan en S3
con las credenciales de AWS del entorno.

Con `DATABASE_URL` exportada en tu terminal, usa estos comandos en el entorno de `uv`.

```bash
uv run python -m heardle.pipeline --help
uv run python -m heardle.pipeline build --deck most-played-mx --country mx --limit 50
uv run python -m heardle.pipeline freeze --deck most-played-mx
uv run python -m heardle.pipeline export-seed --deck most-played-mx --out data/seed/mazo-congelado.json
```

Con Docker Compose, configura `DATABASE_URL` en `.env` con el host `postgres`.
El contenedor inicializa el esquema al crear el volumen de Postgres por primera vez.

```bash
docker compose --profile pipeline run --rm pipeline build --deck most-played-mx
docker compose --profile pipeline run --rm pipeline freeze --deck most-played-mx
docker compose --profile pipeline run --rm pipeline export-seed --deck most-played-mx --out data/seed/mazo-congelado.json
```

### Autenticación local de S3 con `aws login`

Si ejecutas el pipeline local con `uv` y guardas los JSON crudos en S3,
instala el extra `aws-login` para que Botocore pueda usar las credenciales
temporales del perfil de AWS CLI. Configura `S3_BUCKET` con el nombre de tu bucket
y ejecuta estos comandos en la misma terminal que usarás para el pipeline.

```bash
uv sync --locked --extra aws-login
aws login --profile heardle
export AWS_PROFILE=heardle
```

Al ejecutar el pipeline, incluye `--extra aws-login` para conservar el extra
durante la sincronización de `uv run`.

```bash
uv run --locked --extra aws-login python -m heardle.pipeline build --deck most-played-mx
```

### Seed congelado

El seed es un objeto JSON en UTF-8. `deck` contiene el nombre del mazo y `songs`
contiene una lista en el orden del mazo. Cada elemento contiene todos los campos
de `Song` y puede validarse con `Song.model_validate()`.

| Campos | Tipo JSON |
| --- | --- |
| `track_id` | Entero |
| `track_name`, `artist_name`, `answer_title`, `genre` | Texto |
| `artwork_url`, `track_view_url`, `preview_url` | URL como texto |
| `aliases` | Lista de textos |
| `release_date` | Fecha ISO `YYYY-MM-DD` como texto |
| `explicit` | Booleano |

El archivo contiene solo metadatos. `export-seed` crea los directorios necesarios
y reemplaza el archivo de destino si la exportación se completa.

El [seed provisional](data/seed/mazo-congelado.json) incluye 10 canciones sintéticas
en el mazo `most-played-mx`. Usa `AUDIO_PROVIDER=mock` para probar con audio
simulado. Las URLs son marcadores ficticios.

## Documentación del proyecto

- Diseño: [2026-12-08-heardle-apple-aws-design.md](2026-12-08-heardle-apple-aws-design.md)
- Plan de implementación: [2026-12-09-heardle-implementacion.md](2026-12-09-heardle-implementacion.md)
- Contrato de datos (pipeline ↔ juego): `src/heardle/models.py` (`Song`, `ChartItem`), `src/heardle/text.py` (`normalize`) y `src/heardle/db/schema.sql`
