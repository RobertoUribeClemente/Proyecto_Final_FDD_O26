# Proyecto_Final_FDD_O26

Heardle es el proyecto final de la materia Fuentes de Datos. El juego web
multijugador está diseñado para que de 2 a 15 personas compitan por adivinar lo
antes posible el título de una canción a partir de un fragmento de audio. El
objetivo del proyecto es construir, a partir de metadatos de Apple, los mazos
de canciones que se usarán en las partidas.

**Para jugar:** <https://3-23-239-35.sslip.io>. Las reglas, los puntos y cómo administrar
el servidor están en [COMO-SE-JUEGA.md](COMO-SE-JUEGA.md).

Integrantes:
- Natalia Agredo López
- José Roberto Uribe Clemente

## Desarrollo

Instala [uv](https://docs.astral.sh/uv/) (instala Python 3.13 automáticamente),
Docker con Docker Compose 2.24.0 o posterior y `ffmpeg` (las pruebas de audio
lo usan). En Ubuntu puedes instalar `ffmpeg` con `sudo apt install ffmpeg`.

```bash
uv sync                 # instala dependencias
uv run pytest -v        # corre las pruebas
cp .env.example .env    # variables locales (.env nunca se sube al repo)
docker compose config   # valida docker-compose.yml
```

## Servidor del juego

```bash
cp .env.example .env    # si aún no existe
docker compose up -d --build
curl http://localhost:8000/health    # {"ok":true}
```

Para jugar, abre <http://localhost:8000>, crea una sala y comparte el código, el enlace o
el QR de la sala de espera: quien lo escanea solo escribe su nombre. El QR usa la dirección
con la que abriste la página, así que con `localhost` no sirve para otro aparato.
Se necesitan de 2 a 15 jugadores; para probar en una sola computadora, usa dos pestañas.
El sonido se activa solo: el navegador lo permite desde que el jugador toca «Crear sala»,
«Unirme» o «Empezar». Si el navegador aún bloquea el sonido, otro toque o una tecla lo
desbloquea en el punto de la ronda que se está jugando. Si el sonido se pausa (pantalla
bloqueada, una llamada), la página intenta reanudarlo sola y, mientras no pueda, la ronda
dice «Toca la pantalla para escuchar la canción.».

`AUDIO_PROVIDER` elige el audio: `mock` (un tono, para pruebas), `apple` (previews reales),
`wikimedia` (música clásica del [plan B](#plan-b-música-clásica-de-wikimedia)) u `off` (lo retira). Después de cambiarlo, corre `docker compose up -d game-server`.
`DECK_NAME` selecciona el mazo que usan el servidor y el harness. El valor predeterminado
es `international-hits`. Para jugar, el mazo seleccionado necesita al menos 5 canciones.

Al arrancar sobre una base vacía, el servidor importa las 100 canciones del
[seed congelado](data/seed/mazo-congelado.json) y deja `international-hits` listo
para jugar. El audio simulado funciona con el seed incluido.

Una base con canciones o mazos conserva su contenido al arrancar. Para agregarle el
mazo del seed sin perder sus partidas, usa `load-seed`:

```bash
docker compose --profile pipeline run --rm --build pipeline load-seed --file data/seed/mazo-congelado.json
```

Después configura `DECK_NAME=international-hits` en `.env` y corre
`docker compose up -d game-server`, que corta las partidas en curso. Para seguir con el
mazo anterior, deja su nombre en `DECK_NAME`.

| Ruta | Uso |
| --- | --- |
| `POST /rooms` | Crea una sala: `{"code": "ABCD"}` |
| `WS /ws/{code}` | La partida; mensajes JSON con un campo `type` |
| `GET /audio/{round_token}` | Clip de la ronda en curso; 404 cuando termina |
| `GET /room-limits` | Límites de jugadores (`min_players` y `max_players`) |
| `GET /health` | `{"ok": true}` |

Mensajes del navegador: `join {name}`, `start` (solo quien creó la sala), `guess {text}`,
`skip` (pasar a la siguiente canción durante la revelación) y `ping {t}` (medir el reloj
del servidor; se puede mandar antes de `join`).

Mensajes del servidor:

| `type` | Campos |
| --- | --- |
| `lobby` | `players` (el primero puede iniciar), `min_players`, `max_players`, `titles`, `audio` (`apple`, `wikimedia`, `mock` u `off`) |
| `round_start` | `round`, `audio_url`, `starts_at`, `server_now`, `duration` |
| `guess_result` | `correct`, `points`, `too_soon` |
| `player_scored` | `player`, `points` |
| `round_end` | `round`, `title`, `artist`, `artwork_url`, `track_view_url`, `credit`, `license`, `results` (puntos de la ronda), `scores` (acumulado), `skip_after`, `duration`, `skipped` (quienes ya quieren seguir) |
| `skipped` | `players` (quienes ya quieren pasar a la siguiente canción) |
| `game_end` | `scores` |
| `pong` | `t` (el mismo del `ping`), `server_now` |
| `error` | `message` |

`starts_at` y `server_now` usan el reloj del servidor. Al conectarse, el navegador manda
cinco `ping` y luego uno cada 10 s. Con la respuesta de ida y vuelta más rápida calcula la
diferencia entre su reloj y el del servidor, y con ella convierte `starts_at` a su propia
hora. Así, un aparato con la red más lenta no empieza más tarde que los demás. Mientras no
tenga ningún `pong`, el audio empieza `starts_at - server_now` segundos después de recibir
el mensaje. Para reconectarse
hay 30 segundos: se abre otro WebSocket y se manda `join` con el mismo nombre.

Entre dos respuestas del mismo jugador debe pasar medio segundo. Si llega antes, no se
evalúa y `guess_result` trae `too_soon: true`.

Después de cada canción, la revelación dura `duration` segundos (15). A partir de
`skip_after` (5) se acepta `skip`; si lo mandan todos los jugadores conectados, la
siguiente canción empieza antes.
Al reconectarse durante la revelación, `round_end` incluye el tiempo restante para
votar y para que termine la revelación, junto con los votos que ya se registraron.

Una partida nunca repite canciones. Entre partidas, el servidor usa primero las que no han
sonado; cuando ya pasaron todas, deja para el final las más recientes. Con 100 canciones hay 20
partidas sin repetir. Ese registro se borra al reiniciar el servidor.

Las salas viven en la memoria del proceso, así que el servidor corre con un solo worker.

## Pruebas de navegador

```bash
uv run --group browser playwright install firefox
uv run --group browser pytest -v tests browser_tests
```

Las pruebas de navegador usan Firefox sin interfaz gráfica, mensajes WebSocket simulados
y audio de prueba local.

## Harness: partidas con bots

El harness juega partidas completas contra el servidor, como lo haría un navegador, y
termina con código 0 si todo pasa o 1 si algo falla. Necesita `AUDIO_PROVIDER=mock` en
`.env`; con otro valor no corre, para no descargar audio de Apple.

```bash
docker compose up -d --build
docker compose --profile harness run --rm --build harness
```

| Escenario | Qué comprueba |
| --- | --- |
| `auditoria_mazo` | El mazo tiene canciones válidas y sin repetir |
| `sin_spoilers` | Nada identifica la canción antes de `round_end` y su audio deja de servirse al terminar la ronda |
| `partida_completa_4_bots` | 4 bots juegan 5 rondas sin canciones repetidas y el marcador cuadra |
| `partida_completa_15_bots` | 15 bots juegan 5 rondas, cada uno descarga su audio y verifica el marcador final |
| `carrera_respuestas` | Con 4 aciertos simultáneos, solo uno recibe el bono |
| `desconexion_y_regreso` | Un bot se va 10 s y vuelve con sus puntos |
| `abandono` | En una sala de 2, si uno no vuelve en 30 s la partida termina |

El servidor no revela la canción a los bots: prueban los títulos del autocompletado.
Al final se imprime la tasa de éxito y la latencia de las respuestas por escenario, que
también quedan en `harness/out/report.csv`. Para repetir los escenarios, agrega
`--repeat 5` al final del comando. GitHub Actions corre el harness en cada PR.

## Servidor público con HTTPS

El perfil `cloud` agrega [Caddy](https://caddyserver.com/), que recibe las visitas por HTTPS
y las pasa a `game-server`. Caddy obtiene y renueva el certificado solo.

En un servidor Linux con Docker, una IP pública fija y los puertos 80 y 443 abiertos:

1. Clona el repositorio y crea `.env` con `cp .env.example .env`.
2. En `.env`, pon en `SITE_ADDRESS` el dominio del servidor. Sin dominio propio sirve
   [sslip.io](https://sslip.io): para la IP `1.2.3.4` es `1-2-3-4.sslip.io`.
3. Levanta todo y abre `https://` seguido de ese dominio:

```bash
docker compose --profile cloud up -d --build
docker compose --profile cloud logs caddy    # si la página no abre
```

No abras el puerto 8000 en el firewall: ahí el juego responde sin HTTPS. Los certificados
se guardan en el volumen `caddy_data`, que `docker compose down -v` también borra.

Para probar el perfil en tu computadora, deja `SITE_ADDRESS=localhost` y abre
<https://localhost>. El navegador avisará que el certificado es local.

## Arquitectura

Todo corre en una sola instancia EC2 (`t3.small`, `us-east-2`) con Docker Compose. Solo
están abiertos los puertos 80 y 443; no hay SSH y el servidor se administra con Session
Manager. Los detalles y costos están en [2026-12-13-despliegue-aws.md](2026-12-13-despliegue-aws.md).

```mermaid
flowchart LR
    players["Navegadores: celular o computadora"] -->|"HTTPS y WebSocket, puerto 443"| caddy
    subgraph ec2["EC2 en us-east-2, con Docker Compose"]
        caddy["Caddy: HTTPS con Let's Encrypt"] --> game["game-server, Python con FastAPI: salas, rondas, puntos y audio en memoria"]
        clips["data/clips: fragmentos de Wikimedia"] --> game
        game --> pg[("PostgreSQL: canciones, mazos y partidas")]
        game --> redis[("Redis: copia del marcador")]
        pipeline["pipeline: load-seed y otros comandos"] --> pg
    end
    game -->|"solo con AUDIO_PROVIDER=apple"| apple["Apple: previews"]
```

| Pieza | Qué hace |
| --- | --- |
| Caddy | Recibe las visitas por HTTPS, obtiene y renueva el certificado, y pasa todo a `game-server`. No guarda nada en caché. |
| `game-server` | Sirve la página, crea salas, manda los avisos por WebSocket, califica las respuestas y entrega el audio de cada ronda. |
| PostgreSQL | Guarda las canciones, los mazos congelados y las partidas con sus respuestas. Si falla a media partida, el juego sigue. |
| Redis | Guarda una copia del marcador de cada sala. También es opcional durante la partida. |
| `pipeline` | Construye y carga los mazos (perfil `pipeline`). No participa en las partidas. |

**En memoria, y se pierde al reiniciar `game-server`:** las salas, las rondas en curso, el
audio de la ronda y el registro de canciones usadas entre partidas.
**En disco:** Postgres (volumen `pgdata`), los certificados (`caddy_data`) y los fragmentos
de Wikimedia (`data/clips`). El audio de Apple nunca se guarda.

### Una ronda, de principio a fin

```mermaid
sequenceDiagram
    participant N as Navegador
    participant S as game-server
    participant A as Apple o data/clips
    N->>S: WebSocket: start (solo quien creó la sala)
    S->>S: Elige la canción y crea un token opaco para la ronda
    S->>A: Pide el audio
    A-->>S: Preview de Apple (ffmpeg lo recorta) o fragmento guardado
    S-->>N: round_start: /audio/{token}, starts_at y server_now
    N->>S: GET /audio/{token}, cuando el navegador permite reproducir sonido
    S-->>N: MP3 sin caché (no-store)
    Note over N,S: 3 s después de tener el audio empiezan los 15 s de la ronda
    N->>S: guess (como máximo uno cada medio segundo)
    S-->>N: guess_result, y player_scored a todos
    S-->>N: round_end: título, artista, crédito, licencia y marcador
```

- **Todos oyen lo mismo al mismo tiempo:** el servidor manda la hora de inicio (`starts_at`)
  en su propio reloj, y cada navegador lo convierte a su hora con la diferencia que midió
  con `ping` y `pong`. Ni un reloj mal puesto ni una red más lenta retrasan el audio.
- **Sin spoilers:** el navegador no recibe el título, el ID ni la dirección del audio antes
  de `round_end`. El token solo sirve durante la ronda; después, `/audio` responde 404.
- **Las canciones no se repiten:** dentro de una partida nunca, y entre partidas el servidor
  usa primero las que no han sonado.

## Pipeline de mazos

```mermaid
flowchart TD
    apple["Apple: chart RSS y /lookup"] --> build["Extracción (build)"]
    curated["Lista curada de IDs"] --> build
    build --> raw["JSON crudos en disco local o S3"]
    build --> clean["Limpieza de títulos y generación de alias"]
    clean --> validate["Validación con Song"]
    validate --> db["PostgreSQL: songs, decks y deck_songs"]
    db --> freeze["Congelación (freeze)"]
    freeze --> seed["Exportación a JSON (export-seed)"]
```

1. **Extracción.** `build` obtiene el ranking de canciones más escuchadas o lee
   un archivo de IDs con `--track-ids`. Consulta `/lookup` una vez por cada ID
   distinto, en el orden de su primera aparición.
2. **Almacenamiento crudo.** Se guardan las respuestas JSON completas del chart
   y de los lookups por fecha y corrida, incluso si se omite una canción.
   Las corridas curadas guardan `curated-input.json` junto a los lookups, con el
   nombre del mazo, el storefront y la lista original de IDs.
3. **Limpieza.** Se eliminan créditos y etiquetas de edición como `feat.`,
   `Remastered`, `Remasterizado` y `En Vivo` del título que se usará como
   respuesta y se generan alias normalizados.
4. **Validación.** `Song` comprueba los campos obligatorios y exige una URL HTTPS
   de Apple para el preview. El pipeline registra y omite los lookups vacíos,
   los registros inválidos y las canciones cuyo ID difiere del solicitado.
5. **Persistencia.** En una transacción, PostgreSQL inserta o actualiza las
   canciones por `track_id` y guarda el mazo en el orden de entrada. En un mazo
   curado se conserva la primera canción válida de cada par de artista y título
   limpio normalizados. Su origen en Postgres es `apple-curated`.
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
uv run python -m heardle.pipeline export-seed --deck most-played-mx --out data/chart-mx-seed.json
```

Con Docker Compose, configura `DATABASE_URL` en `.env` con el host `postgres`.
El contenedor inicializa el esquema al crear el volumen de Postgres por primera vez.

```bash
docker compose --profile pipeline run --rm pipeline build --deck most-played-mx
docker compose --profile pipeline run --rm pipeline freeze --deck most-played-mx
docker compose --profile pipeline run --rm pipeline export-seed --deck most-played-mx --out data/chart-mx-seed.json
```

Para construir un mazo curado, prepara un archivo UTF-8 con un arreglo JSON no
vacío de IDs de Apple, por ejemplo `[123456789, 987654321]`. Cada ID debe ser un
entero positivo dentro del rango `BIGINT` de PostgreSQL. `--country` también
configura el storefront de los lookups en este modo. `--limit` es exclusivo del
chart. El comando muestra el identificador de la corrida para localizar
`curated-input.json` y sus lookups.

```bash
uv run python -m heardle.pipeline build --deck mazo-curado --country mx --track-ids data/track-ids.json
docker compose --profile pipeline run --rm pipeline build --deck mazo-curado --country mx --track-ids data/track-ids.json
```

Con Compose, coloca el archivo en `data/` para que el contenedor pueda leerlo.
Revisa manualmente las versiones que quedaron en el mazo, incluidas las
remasterizaciones y ediciones de radio. Después usa `freeze` y `export-seed` con
`--deck mazo-curado`.

### Metodología del mazo final

El primer experimento usó 10 canciones del chart de México y mostró poca
diversidad de artistas. El segundo usó 50 canciones del chart de Estados Unidos
y mostró un fuerte sesgo estacional hacia la música navideña. Estos resultados
motivaron el abandono del ranking del momento. Para el mazo final se eligieron
canciones reconocibles de distintos géneros, décadas, idiomas y niveles de
dificultad para el juego.

`international-hits` reúne **100 canciones, 100 IDs de pista únicos y 84
créditos de artista distintos** según el campo `artist_name`. El repositorio
incluye el [archivo ordenado de IDs](data/track-ids-mx.json) y el
[seed final](data/seed/mazo-congelado.json). El manifiesto de entrada
(`curated-input.json`) y las 100 respuestas originales de `/lookup` suman
**101 objetos JSON originales**. Todos se archivaron de forma privada en S3
y se comprobó que cada objeto archivado coincidía byte por byte con su original.

El siguiente comando vuelve a consultar el catálogo de México usando la lista
versionada. Ejecútalo sobre una base de trabajo independiente, ya que
`international-hits` queda congelado al importar el seed.

```bash
uv run python -m heardle.pipeline build --deck international-hits --country mx --track-ids data/track-ids-mx.json
```

El mazo pasó `auditoria_mazo`. En una instancia temporal de PostgreSQL se
comprobó la carga de las 100 canciones en el orden exportado y que un segundo
intento conservaba los datos existentes. La revisión del seed final validó los
100 registros con `Song`, cotejó su orden con la lista de IDs y revisó las
ediciones y los créditos del catálogo. La revisión de metadatos no detectó
composiciones duplicadas dentro de la selección.

El juego admite diferencias de acentos, apóstrofes, puntuación y espaciado,
además de variantes como `Stayin Alive`, `Cha-La Head-Cha-La` y
`Tema de Pokémon (¡Atrápalos ya!)`. La auditoría aceptó 450 variantes de
título y obtuvo cero coincidencias con otras pistas del mazo en 44 550
comparaciones. Si se vuelve a generar el seed, conserva los alias editoriales
del seed versionado al revisar la exportación.

La selección y la dificultad responden a criterios editoriales y la muestra
carece de representatividad estadística. Los metadatos y la disponibilidad de
los previews dependen del catálogo de Apple en México. La verificación aislada
se limitó a los metadatos y la carga del mazo en PostgreSQL. Quedan pendientes
la integración en producción y la autorización para el uso previsto de los
previews de Apple en el juego.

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
| `credit`, `license` | Texto; vacío en las canciones de Apple |

El archivo contiene solo metadatos. `export-seed` crea los directorios necesarios
y reemplaza el archivo de destino si la exportación se completa.

`load-seed --file <archivo>` agrega el mazo a una base que puede tener otros y lo
congela. Reemplaza un mazo con el mismo nombre solo si no está congelado. Las canciones
son compartidas entre mazos: si el archivo trae datos distintos para una canción de un
mazo congelado, el comando indica cuál es. Ante cualquier error, la base queda como estaba.

El seed incluye las 100 pistas de `international-hits` y sus URLs de catálogo.
Usa `AUDIO_PROVIDER=mock` para ejecutar partidas con audio simulado.

## Plan B: música clásica de Wikimedia

Si no se pueden usar los previews de Apple, el juego tiene un segundo mazo, `clasica-wikimedia`, con 30 piezas:
grabaciones de dominio público o CC0 de [Wikimedia Commons](https://commons.wikimedia.org).
Los fragmentos de 15 segundos están en `data/clips/`, así que la partida no depende de Wikimedia.

### Cambiar de fuente

Carga el mazo una sola vez. Si la base se creó con una versión anterior del proyecto,
aplica antes el esquema para agregar las columnas nuevas y conservar los datos existentes.
La migración requiere que PostgreSQL esté en ejecución y listo para aceptar conexiones.

```bash
docker compose up -d --wait postgres
docker compose exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < src/heardle/db/schema.sql
```

Luego levanta el servidor y carga el mazo.

```bash
docker compose up -d --build game-server
docker compose --profile pipeline run --rm --build pipeline load-seed --file data/seed/clasica-wikimedia.json
```

Después, para pasar de una fuente a otra, cambia estas dos líneas de `.env` y corre
`docker compose up -d game-server`, que corta las partidas en curso:

| Fuente | `AUDIO_PROVIDER` | `DECK_NAME` |
| --- | --- | --- |
| Apple | `apple` | `international-hits` |
| Wikimedia | `wikimedia` | `clasica-wikimedia` |

Si no corresponden, el servidor no crea salas (503) y explica la causa en
`docker compose logs game-server`.

### Cambiar las piezas

[`data/wikimedia/pieces.json`](data/wikimedia/pieces.json) es la lista elegida a mano. Cada pieza
lleva `file` y `artwork` (archivos de Commons), `title` (español), `original`, `english`,
`aliases` (otros nombres aceptados), `composer`, `performer`,
`year` (de la obra) y `start` (segundo donde empieza el fragmento). Después de editarla:

```bash
uv run python -m heardle.pipeline build-clips
```

El comando consulta la licencia de cada archivo, rechaza las que no sean dominio público o CC0,
descarga las grabaciones a memoria, recorta los fragmentos y reescribe `data/clips/` y
`data/seed/clasica-wikimedia.json`. Si una pieza falla, no cambia nada. Wikimedia limita las
descargas seguidas, así que puede tardar varios minutos. No necesita `DATABASE_URL`.

## Música y derechos

El código del proyecto se publica bajo la [licencia MIT](LICENSE). `static/qrcode.js` es
[qrcode-generator](https://www.npmjs.com/package/qrcode-generator), de Kazuhiko Arase,
también MIT. Los derechos sobre las canciones y sus fragmentos corresponden a sus
respectivos titulares.

`static/apple-music-badge.svg` es el badge oficial de Apple Music, propiedad de Apple; la
licencia MIT no lo cubre y no se debe modificar.

### Previews de Apple

El audio son previews de Apple. En cada ronda, el servidor descarga el preview a memoria, lo
recorta con `ffmpeg`, lo sirve con `Cache-Control: no-store` y lo descarta al terminar. Nunca
se guarda en disco, Redis, Postgres ni S3.

**Este uso no cumple todos los [términos de Apple](https://performance-partners.apple.com/search-api).**
Permiten los previews «only to promote store content and not for entertainment purposes», y
esto es un juego. También piden que el audio sea «streamed only, and not downloaded, saved,
cached»; la copia temporal en memoria y el recorte son una interpretación nuestra, no algo que
Apple haya autorizado. Que el proyecto sea escolar y sin fines de lucro no cambia esos términos.

Para limitar ese uso:

- La sala de espera explica de dónde viene el audio antes de que suene. El navegador lo pide
  cuando recibe la ronda y el sonido está disponible. El audio se sirve con `no-store`.
- La leyenda «provided courtesy of iTunes» se ve en la sala, durante la ronda y en la
  revelación, que además muestra el badge oficial enlazado a la canción en Apple Music.
- `AUDIO_PROVIDER` es `mock` por defecto. `apple` se usa solo para la demo y sus ensayos, y
  `off` retira el audio si Apple lo pide.

### Grabaciones de Wikimedia

En el [plan B](#plan-b-música-clásica-de-wikimedia), tanto la obra como la grabación están marcadas
en Commons como dominio público o CC0. Esas marcas las pone quien sube el archivo; revisamos la
página de cada uno, pero no es asesoría legal. El mazo guarda el intérprete, la licencia y el enlace
a la página de cada grabación, y la revelación los muestra. La licencia MIT no cubre los fragmentos
de `data/clips/`.

## Documentación del proyecto

- Diseño: [2026-12-08-heardle-apple-aws-design.md](2026-12-08-heardle-apple-aws-design.md)
- Diseño del plan B: [2026-12-14-plan-b-wikimedia.md](2026-12-14-plan-b-wikimedia.md)
- Plan de implementación: [2026-12-09-heardle-implementacion.md](2026-12-09-heardle-implementacion.md)
- Despliegue en AWS (propuesta y costos): [2026-12-13-despliegue-aws.md](2026-12-13-despliegue-aws.md)
- Contrato de datos (pipeline ↔ juego): `src/heardle/models.py` (`Song`, `ChartItem`), `src/heardle/text.py` (`normalize`) y `src/heardle/db/schema.sql`
