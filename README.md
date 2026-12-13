# Proyecto_Final_FDD_O26

Heardle es el proyecto final de la materia Fuentes de Datos. El juego web
multijugador está diseñado para que de 2 a 4 personas compitan por adivinar lo
antes posible el título de una canción a partir de un fragmento de audio. El
objetivo del proyecto es construir, a partir de datos de Apple, los mazos de
canciones populares que se usarán en las partidas.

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

```mermaid
flowchart TD
    apple["Apple: chart RSS y /lookup"] --> build["Extracción (build)"]
    build --> raw["JSON crudos en disco local o S3"]
    build --> clean["Limpieza de títulos y generación de alias"]
    clean --> validate["Validación con Song"]
    validate --> db["PostgreSQL: songs, decks y deck_songs"]
    db --> freeze["Congelación (freeze)"]
    freeze --> seed["Exportación a JSON (export-seed)"]
```

1. **Extracción.** `build` obtiene el ranking de canciones más escuchadas y
   consulta `/lookup` una vez por cada ID distinto del ranking.
2. **Almacenamiento crudo.** Se guardan las respuestas JSON completas del chart
   y de los lookups por fecha y corrida. Estas respuestas contienen metadatos.
3. **Limpieza.** Se eliminan anotaciones como `feat.` o `Remastered` del título
   que se usará como respuesta y se generan variantes normalizadas para los alias.
4. **Validación.** `Song` comprueba los campos obligatorios y exige una URL HTTPS
   de Apple para el preview. El pipeline registra y omite los lookups vacíos,
   los registros inválidos y las canciones cuyo ID difiere del solicitado.
5. **Persistencia.** En una transacción, PostgreSQL inserta o actualiza las
   canciones por `track_id` y guarda el mazo en el orden del ranking.
6. **Congelación y exportación.** `freeze` fija las canciones del mazo y su orden.
   `export-seed` exporta sus metadatos ordenados a un archivo JSON.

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

## Música y derechos

El código del proyecto se publica bajo la [licencia MIT](LICENSE). Los derechos
sobre las canciones y sus fragmentos corresponden a sus respectivos titulares.

Al revelar la canción, la interfaz prevista mostrará el botón «Listen on Apple
Music», enlazado a `track_view_url`, y la leyenda «provided courtesy of iTunes».
El diseño prevé recortar el preview con `ffmpeg` en memoria, servirlo con
`Cache-Control: no-store` y descartarlo al terminar la ronda. El interruptor
`AUDIO_PROVIDER` permite seleccionar `apple` para previews, `mock` para tonos
sintéticos de prueba u `off` para desactivar el audio.

El diseño identifica restricciones de Apple sobre la finalidad promocional y la
reproducción en streaming de sus previews, así como sobre la descarga, el
almacenamiento y la caché. Queda por aclarar si el uso en un juego académico y
el recorte en memoria por parte del servidor encajan en esas condiciones.

## Documentación del proyecto

- Diseño: [2026-12-08-heardle-apple-aws-design.md](2026-12-08-heardle-apple-aws-design.md)
- Plan de implementación: [2026-12-09-heardle-implementacion.md](2026-12-09-heardle-implementacion.md)
- Contrato de datos (pipeline ↔ juego): `src/heardle/models.py` (`Song`, `ChartItem`), `src/heardle/text.py` (`normalize`) y `src/heardle/db/schema.sql`
