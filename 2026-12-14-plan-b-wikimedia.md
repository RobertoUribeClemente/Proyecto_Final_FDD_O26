# Plan B con Wikimedia: diseño

**Estado:** diseño del 14 de diciembre de 2026, aprobado en el PR #28. El README explica cómo usarlo.
**Amplía:** la [sección 15 del diseño](2026-12-08-heardle-apple-aws-design.md#15-plan-b-para-la-fuente-de-música).

## Para qué

Tener lista una segunda fuente de música para la demo del 16 de diciembre. Apple sigue siendo la principal. Wikimedia se usa si el profesor no está de acuerdo con los previews, si no contesta a tiempo o si el audio de Apple falla.

**Debe lograr:**
- Cambiar de fuente en minutos, sin vaciar la base ni modificar código.
- Que la demo no dependa de Wikimedia mientras se juega.
- Que las piezas se reconozcan. Un mazo legal que nadie identifica no sirve.

**No incluye:** mezclar las dos fuentes en una partida, elegir la fuente desde la página, buscar piezas automáticamente ni reemplazar el pipeline de Apple.

## Qué se comprobó

El 14 de diciembre se consultó la API de Wikimedia Commons:
- Hay grabaciones marcadas como dominio público o CC0 de varias piezas muy conocidas, como la Quinta de Beethoven, *En la gruta del rey de la montaña*, *El Danubio azul* y un Nocturno de Chopin. Falta escucharlas y revisar su página.
- Son grabaciones completas, casi todas de 2 a 30 MB.
- De cuatro descargas casi seguidas, la primera funcionó y las otras tres respondieron `429`, con esperas de 9 a 15 segundos.
- El recorte actual con ffmpeg funcionó con esa grabación: 15 segundos ocupan 240 KB.

## Opciones

| Opción | A favor | En contra |
|---|---|---|
| **A. Guardar los fragmentos en el repo** | La demo no depende de Wikimedia; unos 7 MB en total | Cambia la regla de no guardar audio |
| B. Descargarlos a memoria al arrancar | Respeta la regla | Cada reinicio tarda minutos y puede fallar |
| C. Descargar en cada ronda, como con Apple | Casi no cambia el código | Los `429` pueden detener la partida |

**Elegida: A**, por Roberto, el 14 de diciembre.

## Regla de audio

La regla nació por el contenido de Apple. Quedaría así en `AGENTS.md`:

> El audio de Apple nunca se guarda en disco, Redis, Postgres ni S3. La única excepción para guardar audio son los fragmentos de `data/clips/`: grabaciones de dominio público o CC0, con su fuente y licencia registradas en el mazo.

`.gitignore` sigue bloqueando los archivos de audio, salvo `data/clips/*.mp3`.

## Cómo funciona

```text
data/wikimedia/pieces.json ──> build-clips ──> data/clips/<id>.mp3
 (lista elegida a mano)          (una vez)  └─> data/seed/clasica-wikimedia.json
                                                        │ load-seed
                                                        v
                              Postgres ──> juego con AUDIO_PROVIDER=wikimedia
```

### 1. Lista de piezas
`data/wikimedia/pieces.json` tiene 30 piezas. Se pensaron 12, pero con 30 hay 6 partidas sin repetir. Cada una lleva el archivo de Commons, el título en español, en su idioma original y en inglés (las tres respuestas valen), el compositor, otros nombres aceptados, el intérprete, el año de la obra y el segundo donde empieza la parte famosa.

### 2. Preparación de fragmentos
`python -m heardle.pipeline build-clips` se corre una vez, en una computadora del equipo:
1. Consulta cada archivo en la API de Commons y guarda la respuesta cruda con `RawStore`.
2. Rechaza toda licencia que no sea dominio público o CC0.
3. Descarga la grabación a memoria, una a la vez, y respeta la espera que pida un `429`.
4. Recorta 15 segundos, quita las etiquetas y guarda el MP3.
5. Exporta el mazo en el mismo formato que `export-seed`.

Si una pieza falla, el comando lo dice y no deja un mazo incompleto. Se identifica ante Wikimedia con un nombre genérico, sin datos personales.

### 3. Contrato `Song`
- Dos campos de texto nuevos, vacíos por omisión: `credit` (intérprete o fuente de la grabación) y `license`. Los mazos de Apple no cambian.
- `preview_url` acepta además `upload.wikimedia.org`, exactamente ese servidor. Para Wikimedia, guarda el enlace a la grabación original.
- Toda `Song` de Wikimedia debe traer `credit` y `license`.
- `track_id` es el número de página de Commons en negativo, para no chocar con los IDs de Apple.
- `track_view_url` es la página del archivo en Commons; `artwork_url`, un retrato del compositor o una imagen de la obra, también de dominio público o CC0.
- `release_date` es el 1 de enero del año de la obra. No se muestra en el juego.

`schema.sql` agrega las dos columnas con `ADD COLUMN IF NOT EXISTS`. Se puede volver a aplicar en la base del servidor sin perder partidas.

### 4. Cargar mazos sin vaciar la base
`python -m heardle.pipeline load-seed --file <mazo.json>` agrega un mazo exportado a una base que ya tiene otros y lo congela. Si ya existe uno con ese nombre y está congelado, falla sin cambiar nada.

También sirve para cargar `international-hits` sin borrar las partidas guardadas.

### 5. Proveedor de audio
`AUDIO_PROVIDER=wikimedia` lee `data/clips/<track_id>.mp3`. No usa la red. El fragmento se entrega por la misma ruta con clave de un solo uso y sin caché.

Cada proveedor acepta solo las canciones de su fuente. Si `AUDIO_PROVIDER` y `DECK_NAME` no corresponden, crear una sala responde 503 y el log explica por qué, en vez de fallar a media partida. `mock` y `off` aceptan cualquier mazo.

### 6. Página
Con Wikimedia:
- **Sala:** el aviso dice que suenan grabaciones de dominio público o CC0 de Wikimedia Commons.
- **Ronda:** el crédito es «Grabación de Wikimedia Commons», sin revelar la pieza.
- **Revelación:** muestra compositor, intérprete y licencia, con un enlace a Wikimedia Commons. No aparecen el badge ni las marcas de Apple.

`round_end` lleva dos campos nuevos, `credit` y `license`. Ningún mensaje anterior los incluye, porque podrían delatar la respuesta.

## Cómo se cambia de fuente

Con los dos mazos cargados, en el `.env` del servidor:

| Fuente | `AUDIO_PROVIDER` | `DECK_NAME` |
|---|---|---|
| Apple | `apple` | `international-hits` |
| Wikimedia | `wikimedia` | `clasica-wikimedia` |

Luego, `docker compose up -d game-server`. El cambio corta las partidas en curso.

## Cómo se comprueba

- **Pruebas automáticas, sin red:** licencias rechazadas, espera ante un `429`, servidores no permitidos, carga de un segundo mazo, mazo y proveedor que no corresponden, y créditos ausentes antes de la revelación.
- **Archivos del repo:** una prueba exige que cada pieza tenga su MP3, que dure unos 15 segundos, que no tenga etiquetas y que no sobren archivos.
- **En el navegador:** una partida de 5 rondas en Chromium y Firefox.
- **A mano:** Roberto y Natalia escuchan los 30 fragmentos, y se revisa la página de licencia de cada uno.
- **En el servidor:** pasar de una fuente a otra y regresar.

## Riesgos

- **La licencia puede estar mal puesta en Commons.** Por eso se revisa cada página y se guarda la respuesta original. No es asesoría legal.
- **Que la obra sea de dominio público no significa que la grabación lo sea.** Se revisa la licencia de la grabación.
- **La música clásica puede ser más difícil de nombrar.** Ayudan los títulos en español, los otros nombres aceptados y el autocompletado.
- **Queda poco tiempo.** Si falta tiempo, se reduce a 8 piezas; el juego necesita 5.

## Orden de trabajo

1. Contrato, esquema y `load-seed`.
2. `build-clips`, lista de piezas y fragmentos.
3. Proveedor de audio y página.
4. Prueba en el servidor.

Roberto lo construye y Natalia revisa, en especial el contrato y el pipeline, que son parte de su trabajo.
