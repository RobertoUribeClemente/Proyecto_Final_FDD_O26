# Heardle multijugador: plan de implementación

> **Para quien lo ejecute (persona o agente):** cada tarea tiene su propio ciclo de prueba. Marquen los pasos con `- [x]` conforme avancen. Si lo ejecuta un agente: usar superpowers:subagent-driven-development o superpowers:executing-plans.

**Objetivo:** tener el 16 de diciembre de 2026 un juego multijugador tipo Kahoot con previews de Apple, corriendo en la nube con Docker Compose, con pipeline de datos y harness de pruebas.

**Arquitectura:** un paquete de Python (`src/heardle/`) con tres partes que solo se tocan a través de la tabla `songs`: el pipeline de datos (Apple → crudo → limpio → Postgres), el juego (salas, rondas, puntos, audio) y el harness (bots contra un mock). Todo corre en un `docker-compose.yml` en una sola máquina.

**Tecnologías:** Python 3.13 con uv, FastAPI + Uvicorn (HTTP y WebSockets), Pydantic v2, httpx, psycopg 3, redis-py, rapidfuzz, Polars, boto3, ffmpeg, pytest + pytest-asyncio, Postgres 16, Redis 7.

**Diseño:** `docs/superpowers/specs/2026-12-08-heardle-apple-aws-design.md` (también está en la raíz del repo; sugerencia: dejar solo la copia en `docs/`).

## Reglas globales (aplican a todas las tareas)

- Python `>=3.13`, dependencias con `uv add`. Código en `src/heardle/`, pruebas en `tests/`.
- **Nunca** se escribe audio en disco, Redis, Postgres ni S3. El repo no lleva archivos de audio.
- El navegador **nunca** recibe `track_name`, `track_id` ni `preview_url` antes de que termine la ronda.
- Ni las partidas ni el harness llaman a `/search`, `/lookup` ni al RSS de Apple. Solo el pipeline lo hace, con un máximo de **15 llamadas por minuto** (4 s entre llamadas).
- Partida: **2 a 4 jugadores, 5 rondas, 15 segundos de audio por ronda**, revelación de unos 5 s, 30 s para reconectarse.
- Variable `AUDIO_PROVIDER` con valores `apple`, `mock` u `off`.
- Atribución en la revelación: botón "Listen on Apple Music" enlazado a `track_view_url` y el texto exacto **"provided courtesy of iTunes"**.
- Secretos (AWS, etc.) en `.env`, que está en `.gitignore`.
- Trabajen en ramas y abran PR a `main`, como ya lo hacen con `develop`: cada quien con sus propios commits, porque el curso revisa la evidencia de cada integrante.

## Puntos de revisión (fallas que ninguna prueba obvia cubre)

1. Un jugador escribe "titi me pregunto" y la canción es "Tití Me Preguntó": debe contar como correcto. Prueba en la Tarea 6.
2. Alguien manda su respuesta en el segundo 15.5: se rechaza y no suma puntos. Prueba en la Tarea 8.
3. Un jugador que ya acertó vuelve a mandar la respuesta correcta: no suma dos veces. Prueba en la Tarea 8.
4. Alguien revisa el mensaje de inicio de ronda o la respuesta del audio en la pestaña de red: no aparece el título ni el ID. Prueba en la Tarea 10.
5. Apple no responde al pedir un preview a media partida: el juego salta a otra canción y, tras 3 fallas seguidas, avisa. Prueba en la Tarea 10.

## Calendario y responsables

Cada quien trabaja por su cuenta; la única coordinación es por PR en GitHub. Solo hay **una reunión, el 15 de diciembre**, para ensayar. Ambos tienen examen de Probabilidad esos días, así que el plan marca qué es **opcional** para recortarlo sin culpa.

| Día | Natalia (datos) | Roberto (juego e infraestructura) |
|---|---|---|
| Mié 9 | Abrir cuenta en la nube (o Roberto) | Tarea 1 (esqueleto y contrato de datos); abre PR para que Natalia lo revise |
| Jue 10 | Revisar PR de la Tarea 1 · Tarea 2 | Tareas 6 y 7 |
| Vie 11 | Tarea 3 | Tarea 8 |
| Sáb 12 | Tarea 4 | Tarea 9 |
| Dom 13 | Tarea 5 · `auditoria_mazo` de la Tarea 12 | Tareas 10 y 11 |
| Lun 14 | Congelar el mazo y subir el seed por PR (Tarea 13, paso 4) | Bots de la Tarea 12 · despliegue (Tarea 13) |
| Mar 15 | **Reunión:** Tarea 14 (README, bitácora, video de respaldo, PRs del curso, ensayo) | |
| Mié 16 | **Presentación** | |

**Cómo se coordinan sin reunirse:**
- El contrato entre las dos partes es la Tarea 1 (`Song`, `normalize`, `schema.sql`). Una vez fusionada, no se cambia sin avisar en el PR.
- Mientras el pipeline de Natalia no esté listo, Roberto prueba con un mazo falso de 6 canciones dentro de sus pruebas. Natalia prueba su pipeline sin servidor.
- Cada quien abre PR a `main` y el otro solo revisa que no rompa el contrato.

**Opcional (recortar primero si falta tiempo):** S3 (la capa cruda puede quedarse en disco local), el reporte de Polars, el workflow de GitHub Actions, el escenario `carrera_respuestas` y el estilo del frontend. **No se recorta:** antitrampas, interruptor de audio, mazo congelado y una partida completa en línea.

## Estructura de archivos

```
src/heardle/
  text.py               normalize(): texto en minúsculas, sin acentos ni signos (compartido)
  models.py             Song, ChartItem (Pydantic)
  db/schema.sql         tablas
  db/repo.py            leer/escribir canciones y mazos
  db/seed.py            cargar el mazo congelado si la BD está vacía
  apple/client.py       RSS + /lookup con límite de velocidad
  pipeline/clean.py     clean_title(), aliases()
  pipeline/raw_store.py guardar JSON crudo en S3 o en disco local
  pipeline/__main__.py  CLI: build, freeze, export-seed
  game/answers.py       is_correct()
  game/scoring.py       points()
  game/room.py          Room: lógica de sala y rondas, sin red
  audio/provider.py     AppleProvider, MockProvider, OffProvider
  server.py             FastAPI: /rooms, /ws, /audio, archivos estáticos
static/index.html, static/app.js
harness/                bots, escenarios, reporte
data/seed/mazo-congelado.json
Dockerfile, docker-compose.yml, Caddyfile, .github/workflows/harness.yml
```

---

### Tarea 1: Esqueleto, contrato de datos y Compose (Roberto; Natalia revisa el PR)

**Archivos:**
- Crear: `src/heardle/__init__.py`, `src/heardle/text.py`, `src/heardle/models.py`, `src/heardle/db/schema.sql`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `.gitignore`, `tests/fixtures/lookup_yonaguni.json`, `tests/test_models.py`, `tests/test_text.py`
- Modificar: `pyproject.toml` (cambiar el script a `heardle.server:main`, agregar dependencias)

**Interfaces:**
- Produce: `normalize(text: str) -> str`; `Song` con campos `track_id: int, track_name: str, artist_name: str, answer_title: str, aliases: list[str], artwork_url: str, track_view_url: str, genre: str, release_date: date, explicit: bool, preview_url: str`; `Song.from_lookup(result: dict, answer_title: str, aliases: list[str]) -> Song`; `ChartItem(id: int, name: str, artist_name: str)`.
- Tablas: `songs` (mismos campos que `Song` + `fetched_at timestamptz`, clave `track_id`), `decks(id serial, name text unique, source text, frozen bool default false, created_at)`, `deck_songs(deck_id, track_id, position)`, `games(id, room_code, started_at, ended_at)`, `guesses(game_id, round, player, text, correct, elapsed_ms, points)`.

- [ ] **Paso 1:** `uv add fastapi "uvicorn[standard]" pydantic httpx "psycopg[binary]" redis rapidfuzz polars boto3` y `uv add --dev pytest pytest-asyncio`.
- [ ] **Paso 2:** guardar en `tests/fixtures/lookup_yonaguni.json` la respuesta de `https://itunes.apple.com/lookup?id=1570323056&country=mx` (la que ya descargaron).
- [ ] **Paso 3: pruebas que fallan**

```python
def test_normalize():
    assert normalize("Tití Me Preguntó") == "titi me pregunto"
    assert normalize("  ¡Hola, Mundo!  ") == "hola mundo"

def test_song_from_lookup(yonaguni):
    s = Song.from_lookup(yonaguni["results"][0], answer_title="Yonaguni", aliases=[])
    assert s.track_id == 1570323056
    assert s.artist_name == "Bad Bunny"
    assert s.explicit is True
    assert s.artwork_url.endswith("600x600bb.jpg")   # se cambia 100x100bb por 600x600bb
```

- [ ] **Paso 4:** `uv run pytest tests/test_text.py tests/test_models.py -v` → FALLA.
- [ ] **Paso 5:** implementar `normalize` (con `unicodedata`, quitando signos y espacios repetidos), `Song`, `ChartItem` y `schema.sql`.
- [ ] **Paso 6:** `Dockerfile` (python:3.13-slim + `apt-get install ffmpeg` + uv) y `docker-compose.yml` con `game-server` (puerto 8000), `postgres:16` (monta `schema.sql` en `/docker-entrypoint-initdb.d/`), `redis:7`; `pipeline` y `harness` con `profiles: ["pipeline"]` y `profiles: ["harness"]`. `.env.example` con `AUDIO_PROVIDER=mock`, `DATABASE_URL`, `REDIS_URL`, `S3_BUCKET=` vacío.
- [ ] **Paso 7:** `uv run pytest -v` → PASA y `docker compose config` sin errores.
- [ ] **Paso 8:** commit `feat: esqueleto, modelo Song y compose`.

---

### Tarea 2: Cliente de Apple (Natalia)

**Archivos:** crear `src/heardle/apple/client.py`, `tests/test_apple_client.py`

**Interfaces:**
- Consume: `ChartItem` (Tarea 1).
- Produce: `class AppleClient(client: httpx.Client | None = None, *, country: str = "mx", chart_limit: int = 50, min_interval: float = 4.0, block_wait: float = 60.0, timeout: float | httpx.Timeout = 10.0, clock=time.monotonic, sleep=time.sleep, transport: httpx.BaseTransport | None = None)` con `fetch_chart(country: str | None = None, limit: int | None = None) -> list[ChartItem]`, `fetch_chart_with_raw(...) -> ChartResponse`, `lookup(track_id: int, country: str | None = None) -> dict | None` (regresa `results[0]` o `None`) y `lookup_with_raw(...) -> LookupResponse`. URL del chart: `https://rss.marketingtools.apple.com/api/v2/{country}/music/most-played/{limit}/songs.json` (seguir redirecciones). Si Apple responde 403: esperar 60 s y reintentar una vez; si vuelve a fallar, lanzar `AppleBlockedError`.

- [ ] **Paso 1: pruebas que fallan** (con `httpx.MockTransport`, sin red):

```python
def test_lookup_returns_first_result(): ...      # resultCount 1 → dict con trackId 1570323056
def test_lookup_returns_none_when_empty(): ...   # resultCount 0 → None
def test_waits_between_calls(): ...              # dos lookups → sleep llamado con >= 4.0
def test_403_twice_raises(): ...                 # 403, 403 → AppleBlockedError
def test_chart_parses_ids(): ...                 # feed.results[*].id (string) → ChartItem.id int
```

- [ ] **Paso 2:** `uv run pytest tests/test_apple_client.py -v` → FALLA.
- [ ] **Paso 3:** implementar `AppleClient`.
- [ ] **Paso 4:** `uv run pytest tests/test_apple_client.py -v` → PASA.
- [ ] **Paso 5:** commit `feat(datos): cliente de Apple con límite de velocidad`.

---

### Tarea 3: Limpieza de títulos (Natalia)

**Archivos:** crear `src/heardle/pipeline/clean.py`, `tests/test_clean.py`

**Interfaces:**
- Consume: `normalize` (Tarea 1).
- Produce: `clean_title(track_name: str) -> str` y `aliases(track_name: str) -> list[str]`.

- [ ] **Paso 1: pruebas que fallan**

```python
@pytest.mark.parametrize("raw, clean", [
    ("Yonaguni", "Yonaguni"),
    ("Peaches (feat. Daniel Caesar & Giveon)", "Peaches"),
    ("Bohemian Rhapsody (Remastered 2011)", "Bohemian Rhapsody"),
    ("Despacito (Remix) [feat. Justin Bieber]", "Despacito (Remix)"),
    ("Hotel California - Live", "Hotel California"),
    ("Ella Baila Sola", "Ella Baila Sola"),
])
def test_clean_title(raw, clean): assert clean_title(raw) == clean

def test_aliases_include_normalized_and_original():
    a = aliases("Tití Me Preguntó")
    assert "titi me pregunto" in a
```

- [ ] **Paso 2:** correr → FALLA.
- [ ] **Paso 3:** implementar con expresiones regulares: quitar `(feat. …)`, `[feat. …]`, `(with …)`, `(… Remaster…)`, `- Live`, `(Live)`, `- Single`. Conservar `(Remix)`. `aliases` regresa el título normalizado, el original normalizado y, si hay " / " o " - ", cada parte.
- [ ] **Paso 4:** correr → PASA.
- [ ] **Paso 5:** commit `feat(datos): limpieza de títulos`.

---

### Tarea 4: Pipeline de mazos con capa cruda (Natalia)

**Archivos:** crear `src/heardle/pipeline/raw_store.py`, `src/heardle/db/repo.py`, `src/heardle/pipeline/__main__.py`, `tests/test_pipeline.py`

**Interfaces:**
- Consume: `AppleClient` (T2), `clean_title`, `aliases` (T3), `Song` (T1).
- Produce:
  - `RawStore.save(name: str, payload: dict, run_date: date) -> str`: guarda en `s3://{S3_BUCKET}/raw/{run_date}/{run_id}/{name}.json` (con `IfNoneMatch="*"`) si `S3_BUCKET` tiene valor; si no, en `data/raw/{run_date}/{run_id}/{name}.json` de forma atómica sin sobrescribir. Si ya existe la respuesta para `(run_date, run_id, name)`, lanza `DuplicateRawResponseError`. Regresa la ruta.
  - `repo.upsert_song(conn, song: Song)`, `repo.create_or_replace_deck(conn, name: str, source: str, track_ids: list[int])`, `repo.get_deck(conn, name: str) -> list[Song]`, `repo.freeze_deck(conn, name: str)`, `repo.is_frozen(conn, name: str) -> bool`.
  - `build_deck(name: str, client: AppleClient, store: RawStore, conn) -> int` (cuántas canciones quedaron).
  - CLI: `python -m heardle.pipeline build --deck most-played-mx`, `freeze --deck most-played-mx`, `export-seed --deck most-played-mx --out data/seed/mazo-congelado.json`.

- [ ] **Paso 1: pruebas que fallan** (cliente falso y Postgres de prueba o `docker compose up postgres`):

```python
def test_build_skips_tracks_without_preview(): ...   # 3 del chart, 1 sin previewUrl → regresa 2
def test_build_saves_raw_chart_and_lookups(): ...    # RawStore local recibe chart + 3 lookups
def test_frozen_deck_is_not_rebuilt(): ...           # freeze y luego build → mismas canciones, sin llamar al cliente
def test_export_seed_has_no_audio(): ...             # el JSON exportado tiene preview_url (texto) y ningún campo binario
```

- [ ] **Paso 2:** correr → FALLA.
- [ ] **Paso 3:** implementar `RawStore`, `repo` (SQL directo con psycopg) y `build_deck`. Si un `lookup` regresa `None` o sin `previewUrl`, se omite. Validación con `Song`: si Pydantic falla, se omite y se registra en el log.
- [ ] **Paso 4:** correr → PASA.
- [ ] **Paso 5:** prueba real (una vez, a mano): `docker compose --profile pipeline run pipeline build --deck most-played-mx`. Esperado: unas 45-50 canciones, unos 4 minutos.
- [ ] **Paso 6:** commit `feat(datos): pipeline de mazos con capa cruda`.

---

### Tarea 5: Seed del mazo congelado (Natalia)

**Archivos:** crear `src/heardle/db/seed.py`, `tests/test_seed.py`, `data/seed/mazo-congelado.json`

**Interfaces:**
- Consume: `repo` (T4).
- Produce: `load_seed_if_empty(conn, path: Path) -> bool` (True si cargó). El game-server lo llama al arrancar.

- [ ] **Paso 1: pruebas que fallan:** BD vacía → carga y `get_deck("most-played-mx")` tiene las canciones del JSON; BD con datos → no hace nada y regresa False.
- [ ] **Paso 2:** correr → FALLA. **Paso 3:** implementar. **Paso 4:** correr → PASA.
- [ ] **Paso 5:** exportar un seed provisional con el mazo de la Tarea 4 (el definitivo se exporta el 14).
- [ ] **Paso 6:** commit `feat(datos): seed del mazo`.

---

### Tarea 6: Validación de respuestas (Roberto)

**Archivos:** crear `src/heardle/game/answers.py`, `tests/test_answers.py`

**Interfaces:**
- Consume: `normalize` (T1), `Song` (T1).
- Produce: `is_correct(guess: str, song: Song, threshold: int = 85) -> bool` (compara `normalize(guess)` con `answer_title` normalizado y con cada alias, usando `rapidfuzz.fuzz.ratio`).

- [ ] **Paso 1: pruebas que fallan**

```python
def test_exact(): assert is_correct("Yonaguni", song("Yonaguni"))
def test_accents_and_case(): assert is_correct("titi me pregunto", song("Tití Me Preguntó"))
def test_small_typo(): assert is_correct("yonagni", song("Yonaguni"))
def test_wrong_song(): assert not is_correct("Despacito", song("Yonaguni"))
def test_empty(): assert not is_correct("   ", song("Yonaguni"))
def test_alias(): assert is_correct("despacito remix", song("Despacito (Remix)", aliases=["despacito remix"]))
```

- [ ] **Paso 2:** correr → FALLA. **Paso 3:** implementar. **Paso 4:** correr → PASA.
- [ ] **Paso 5:** commit `feat(juego): validación de respuestas`.

---

### Tarea 7: Puntos (Roberto)

**Archivos:** crear `src/heardle/game/scoring.py`, `tests/test_scoring.py`

**Interfaces:** produce `points(elapsed_s: float, first: bool) -> int`. Baja en línea recta de 1000 (segundo 0) a 100 (segundo 15), redondeado; +100 si fue el primero; 0 si `elapsed_s > 15`.

- [ ] **Paso 1: pruebas que fallan**

```python
assert points(0, first=False) == 1000
assert points(15, first=False) == 100
assert points(7.5, first=False) == 550
assert points(0, first=True) == 1100
assert points(15.01, first=True) == 0
```

- [ ] **Paso 2:** correr → FALLA. **Paso 3:** implementar. **Paso 4:** correr → PASA.
- [ ] **Paso 5:** commit `feat(juego): puntos por velocidad`.

---

### Tarea 8: Lógica de sala y rondas (Roberto)

**Archivos:** crear `src/heardle/game/room.py`, `tests/test_room.py`

**Interfaces:**
- Consume: `is_correct` (T6), `points` (T7), `Song` (T1).
- Produce: `class Room(code: str, deck: list[Song], rng: random.Random, rounds: int = 5, round_seconds: float = 15.0, max_players: int = 4, min_players: int = 2, reconnect_seconds: float = 30.0)`. Sin red ni reloj real: el tiempo `now: float` se pasa como argumento.
  - `join(player: str, now) -> None` (lanza `RoomFull` o `GameAlreadyStarted`)
  - `start(now) -> RoundStart` (lanza `NotEnoughPlayers`)
  - `guess(player: str, text: str, now) -> GuessResult(correct: bool, points: int)`
  - `tick(now) -> RoundEnd | GameEnd | None` (cierra la ronda si pasaron 15 s)
  - `disconnect(player, now)`, `reconnect(player, now) -> bool`
  - `skip_song(now) -> RoundStart` (cuando el audio falla)
  - Eventos: `RoundStart(round: int, round_token: str, starts_at: float, duration: float)` **sin datos de la canción**; `RoundEnd(round, song: Song, results: dict[str, int])`; `GameEnd(scores: dict[str, int])`.

- [ ] **Paso 1: pruebas que fallan**

```python
def test_needs_two_players(): ...            # start con 1 → NotEnoughPlayers
def test_fifth_player_rejected(): ...        # join del 5º → RoomFull
def test_round_start_has_no_song_data(): ... # RoundStart no tiene title, track_id ni preview_url
def test_round_ends_when_all_correct(): ...  # 2 aciertan → guess regresa y tick(now) da RoundEnd
def test_round_ends_at_15s(): ...            # tick(start+15.0) → RoundEnd
def test_late_guess_rejected(): ...          # guess en start+15.5 → correct False, points 0
def test_no_double_points(): ...             # acertar dos veces → puntos una sola vez
def test_first_gets_bonus(): ...             # primero en acertar en t=0 → 1100
def test_five_rounds_then_game_end(): ...    # tras la 5ª RoundEnd, el siguiente tick → GameEnd
def test_no_repeated_songs(): ...            # 5 rondas → 5 track_id distintos
def test_reconnect_within_30s_keeps_score(): ...
def test_leaves_after_30s_and_game_ends_below_two(): ...
```

- [ ] **Paso 2:** correr → FALLA. **Paso 3:** implementar. **Paso 4:** correr → PASA.
- [ ] **Paso 5:** commit `feat(juego): sala y rondas`.

---

### Tarea 9: Proveedores de audio (Roberto)

**Archivos:** crear `src/heardle/audio/provider.py`, `tests/test_audio.py`

**Interfaces:**
- Consume: `Song` (T1).
- Produce: protocolo `AudioProvider` con `async def clip(song: Song, seconds: float = 15.0) -> bytes`; clases `AppleProvider(http: httpx.AsyncClient)`, `MockProvider()`, `OffProvider()`; `make_provider(name: str) -> AudioProvider` según `AUDIO_PROVIDER`; excepción `AudioUnavailable`.
  - `AppleProvider`: descarga `song.preview_url` a memoria y la pasa por `ffmpeg -i pipe:0 -t 15 -map_metadata -1 -f mp3 pipe:1`. Si la descarga falla, lanza `AudioUnavailable`.
  - `MockProvider`: genera con ffmpeg un tono de 15 s (`-f lavfi -i sine=frequency=440:duration=15`) y lo devuelve en MP3.
  - `OffProvider`: siempre lanza `AudioUnavailable`.

- [ ] **Paso 1: pruebas que fallan**

```python
async def test_mock_returns_mp3_of_15s(): ...      # ffprobe sobre los bytes: duración entre 14.5 y 15.5
async def test_apple_strips_metadata(): ...        # m4a de prueba con tag title="Yonaguni" (generado con ffmpeg en la prueba) → salida sin "Yonaguni"
async def test_apple_download_error_raises(): ...  # MockTransport 404 → AudioUnavailable
async def test_off_raises(): ...
def test_factory(): ...                            # "mock" → MockProvider; valor raro → ValueError
```

- [ ] **Paso 2:** correr → FALLA. **Paso 3:** implementar (ffmpeg con `asyncio.create_subprocess_exec`, stdin/stdout, sin archivos temporales). **Paso 4:** correr → PASA.
- [ ] **Paso 5:** commit `feat(juego): proveedores de audio sin guardar en disco`.

---

### Tarea 10: Servidor HTTP y WebSockets (Roberto)

**Archivos:** crear `src/heardle/server.py`, `tests/test_server.py`

**Interfaces:**
- Consume: `Room` (T8), `make_provider` (T9), `load_seed_if_empty`, `repo.get_deck` (T4–T5).
- Produce:
  - `POST /rooms` → `{"code": "ABCD"}` (4 letras).
  - `WS /ws/{code}`. Cliente → servidor: `{"type":"join","name":…}`, `{"type":"start"}`, `{"type":"guess","text":…}`. Servidor → cliente: `lobby {players, titles}` (`titles`: todos los títulos del mazo, unos 50, para el autocompletado; como solo 5 sonarán, la lista no revela cuáles), `round_start {round, audio_url, starts_at, duration}`, `guess_result {correct, points}`, `player_scored {player, points}`, `round_end {title, artist, artwork_url, track_view_url, results}`, `game_end {scores}`, `error {message}`.
  - `GET /audio/{round_token}` → el clip de la ronda (descargado una vez al iniciar la ronda y guardado solo en memoria del proceso hasta `round_end`), con `Content-Type: audio/mpeg` y `Cache-Control: no-store`. Token desconocido o ronda terminada → 404.
  - `GET /health` → `{"ok": true}`. `/` sirve `static/`.
  - Al arrancar: `load_seed_if_empty`. Estado de salas en memoria del proceso y copia de marcadores en Redis (`room:{code}`); `games` y `guesses` se escriben en Postgres al terminar.

- [ ] **Paso 1: pruebas que fallan** (con `fastapi.testclient.TestClient`, `AUDIO_PROVIDER=mock`, un mazo de 6 canciones falsas):

```python
def test_round_start_message_has_no_song_data(): ...  # el JSON no contiene title, track_id, preview_url ni el nombre de la canción
def test_audio_endpoint_no_store(): ...                # 200, audio/mpeg, Cache-Control: no-store
def test_audio_token_expires_after_round(): ...        # tras round_end → 404
def test_round_end_reveals_attribution_fields(): ...   # round_end trae title, artist, artwork_url, track_view_url
def test_audio_failure_skips_song(): ...               # proveedor que falla 1 vez → round_start con otra canción
def test_three_audio_failures_send_error(): ...        # falla 3 veces seguidas → mensaje error
def test_lobby_titles_has_more_than_game_songs(): ...  # len(titles) > 5
```

- [ ] **Paso 2:** correr → FALLA. **Paso 3:** implementar. **Paso 4:** correr → PASA.
- [ ] **Paso 5:** `docker compose up` y abrir `http://localhost:8000/health` → `{"ok": true}`.
- [ ] **Paso 6:** commit `feat(juego): servidor con WebSockets y audio`.

---

### Tarea 11: Frontend mínimo (Roberto)

**Archivos:** crear `static/index.html`, `static/app.js`, `static/style.css`

**Interfaces:** consume el protocolo de la Tarea 10.

Pantallas: (1) crear o unirse a sala con nombre y código; (2) sala de espera con jugadores y botón "Empezar" (solo el creador); (3) ronda: cuenta regresiva de 15 s, campo de texto con autocompletado sobre `titles` del mensaje `lobby` y mensajes de acierto o error; (4) revelación: portada, título, artista, puntos de la ronda, botón "Listen on Apple Music" y el texto "provided courtesy of iTunes"; (5) marcador final. El audio se precarga con `fetch` y se reproduce en el `starts_at` que manda el servidor; el botón "Unirse" sirve como gesto del usuario para desbloquear el audio en Safari.

- [ ] **Paso 1:** implementar.
- [ ] **Paso 2: prueba manual:** dos pestañas (Chrome y Firefox o Safari), una partida completa de 5 rondas con `AUDIO_PROVIDER=mock`. Esperado: suena el tono, el marcador suma y la revelación muestra la atribución.
- [ ] **Paso 3:** commit `feat(juego): frontend mínimo`.

---

### Tarea 12: Harness (Natalia: auditoría · Roberto: bots y reporte)

**Archivos:** crear `harness/__main__.py`, `harness/bots.py`, `harness/audit.py`, `harness/report.py`, `.github/workflows/harness.yml`

**Interfaces:**
- Consume: servidor (T10) por WebSocket; `repo.get_deck` y `Song` (T1, T4).
- Produce: `python -m harness` → corre todos los escenarios contra `http://game-server:8000` con `AUDIO_PROVIDER=mock` y sale con **código 0 si todos pasan y 1 si alguno falla**.

Escenarios (cada uno es una función que regresa `bool`):
- `partida_completa_4_bots`: 4 bots, 5 rondas, termina en `game_end` con 4 marcadores.
- `carrera_respuestas`: 4 bots responden correcto en el mismo milisegundo → exactamente uno recibe bono.
- `desconexion_y_regreso`: un bot se desconecta 10 s y vuelve con su puntuación.
- `abandono`: en una sala de 2, uno se va más de 30 s → `game_end`.
- `sin_spoilers`: ningún mensaje antes de `round_end` contiene el título.
- `auditoria_mazo` (Natalia): todas las canciones del mazo pasan la validación de `Song`, tienen `preview_url` con `https://`, `answer_title` no vacío y no hay `track_id` repetidos.

Reporte con Polars: latencia de `guess` → `guess_result` (promedio, p95), tasa de éxito por escenario; se imprime en tabla y se guarda en `harness/out/report.csv` (en `.gitignore`).

- [ ] **Paso 1:** escribir `auditoria_mazo` y `sin_spoilers` primero; correr contra el servidor local → deben PASAR.
- [ ] **Paso 2:** escribir el resto de los escenarios.
- [ ] **Paso 3:** `docker compose --profile harness run harness` → código 0.
- [ ] **Paso 4:** romper algo a propósito (p. ej. mandar el título en `round_start`) y verificar que sale con código 1; deshacer el cambio.
- [ ] **Paso 5:** workflow de GitHub Actions que corre `docker compose --profile harness up --abort-on-container-exit --exit-code-from harness` en cada PR.
- [ ] **Paso 6:** commit `feat: harness con bots, auditoría y reporte`.

---

### Tarea 13: Despliegue en la nube (Roberto) y mazo congelado (Natalia), 14 dic

**Archivos:** crear `Caddyfile`; modificar `docker-compose.yml` (servicio `caddy`, puertos 80 y 443), `data/seed/mazo-congelado.json`.

- [ ] **Paso 1:** crear la máquina: AWS EC2 (Ubuntu 24.04, `t3.small` o similar, 20 GB) en plan gratuito, o VM Linux en Azure for Students. Abrir puertos 22, 80 y 443. En AWS, asignar Elastic IP.
- [ ] **Paso 2:** instalar Docker, clonar el repo, crear `.env` con `AUDIO_PROVIDER=apple`.
- [ ] **Paso 3:** `Caddyfile` con el dominio gratuito `<ip-con-guiones>.sslip.io` → `reverse_proxy game-server:8000` (HTTPS automático; los WebSockets pasan sin configuración extra).
- [ ] **Paso 4 (Natalia, desde su laptop):** correr el pipeline (`build`), revisar el mazo y quitar canciones repetidas o explícitas si así lo deciden; `freeze` y `export-seed`; subir `data/seed/mazo-congelado.json` por PR. El servidor lo carga al arrancar, así que no hace falta correr el pipeline en la nube.
- [ ] **Paso 5 (Roberto):** con el seed ya fusionado, `docker compose up -d`; abrir `https://<ip>.sslip.io` desde dos celulares y una laptop; jugar una partida completa con audio real.
- [ ] **Paso 6:** verificar el interruptor: cambiar a `AUDIO_PROVIDER=off`, reiniciar `game-server` y comprobar que el juego avisa en lugar de tronar.
- [ ] **Paso 7:** activar una alerta de presupuesto en la consola (si es AWS) y anotar en `BITACORA.md` la IP, la fecha y el costo estimado.

---

### Tarea 14: Documentación, respaldo y entrega (reunión del 15 dic)

- [ ] **README:** qué es; cómo correrlo local (`cp .env.example .env && docker compose up`); cómo correr el pipeline y el harness; diagrama de arquitectura; enlace a la demo; sección **"Música y derechos"** (la licencia MIT cubre solo el código; el audio son previews de Apple reproducidos en streaming, sin guardarse, con atribución "provided courtesy of iTunes" y enlace a Apple Music; uso escolar no comercial; zona gris documentada en la bitácora).
- [ ] **BITACORA.md:** entradas fechadas: elección de Apple y su zona gris, cuenta en la nube, primer despliegue, mazo congelado, resultados del harness.
- [ ] **Video de respaldo:** grabar una partida completa de 5 rondas con audio.
- [ ] **PRs del curso:** cada quien en su fork del repo del curso, rama `tarea-12-proyecto-final`, archivo `estudiantes/<login>/proyecto-final/proyecto.yaml` con los mismos valores de `proyecto` y `repo`.
- [ ] **Ensayo:** una presentación completa cronometrada con partida en vivo; acordar quién explica el pipeline (Natalia) y quién el juego y la nube (Roberto).
