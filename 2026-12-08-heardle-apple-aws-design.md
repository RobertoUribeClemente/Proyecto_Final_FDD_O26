# Diseño: Heardle multijugador con previews de Apple en AWS

**Fecha:** 8 de diciembre de 2026
**Equipo:** Natalia Agredo López y José Roberto Uribe Clemente (ITAM, Fuentes de Datos, otoño 2026)
**Presentación y demo en vivo:** 16 de diciembre de 2026

## 1. Intención

Un juego web donde de 2 a 4 personas, en una sala en línea, escuchan fragmentos cada vez más largos de canciones **conocidas** y compiten por adivinar el título primero. La gracia del juego es reconocer canciones populares; por eso se descartaron Jamendo (música poco conocida) y Audiomack (negó el acceso a su API).

El profesor pidió que el peso del proyecto esté en el **backend** y recomendó usar AWS. El curso es de Fuentes de Datos, así que el corazón del proyecto es el flujo de datos: obtener datos de una API externa, guardar la respuesta cruda, limpiarla, validarla y usarla en un servicio en tiempo real.

## 2. Objetivos, no-objetivos y anti-objetivos

**Objetivos**
- Una partida multijugador completa funcionando en línea en AWS el 16 de diciembre.
- Un pipeline que arme mazos con las canciones más escuchadas en México desde la API pública de Apple.
- Un harness en contenedor que simule partidas con bots y salga con código 0/1.
- Cumplir los requisitos del curso: repo público con licencia, README, `BITACORA.md` y Docker Compose válido.

**No-objetivos (fuera de alcance)**
- Modo diario, cuentas de usuario, ranking global, app móvil.
- Un frontend elaborado: basta una página sencilla que funcione.
- Monetización de cualquier tipo.

**Anti-objetivos (aunque funcione, sería un fracaso)**
- Guardar archivos de audio en disco, base de datos, Redis o S3.
- Que el navegador reciba el título, el `trackId` o el `previewUrl` antes de que termine la ronda.
- Que las partidas o el harness llamen a la API de búsqueda/lookup de Apple (riesgo de bloqueo de IP). La descarga del audio desde el CDN de Apple sí ocurre en vivo, una vez por ronda (ver sección 9), porque el audio no se puede guardar.
- Que la demo dependa de que Apple responda en ese momento para tener la lista de canciones: el mazo congelado ya está en Postgres.

## 3. Restricciones

- **Tiempo:** 8 días (8 al 16 de diciembre). Equipo de 2.
- **Curso** ([lineamientos](https://rayalucaria.org/fdd_o26/proyectos/proyecto-final/index.html)): repo público con licencia, README con instrucciones cortas y Docker/Compose; el compose debe ser válido y la demo debe responder; los juegos multijugador deben estar en línea; cada integrante abre su PR en `tarea-12-proyecto-final` con `proyecto.yaml` (mismos `proyecto` y `repo`); trabajo fuera de commits va en `BITACORA.md`.
- **API de Apple (iTunes Search/Lookup + RSS):** sin llave ni registro; aproximadamente 20 llamadas por minuto, con bloqueo por IP (respuesta 403) si se rebasa. `/search` omite canciones explícitas desde 2025; `/lookup` sí las devuelve.
- **Términos de Apple para el contenido promocional:** solo para promover el catálogo; el audio se reproduce en streaming, sin descargarlo, guardarlo ni cachearlo; debe ir junto a un badge de la tienda con la atribución "provided courtesy of iTunes"; hay que retirarlo de inmediato si Apple lo pide. Además, el contenido es «not for entertainment purposes», así que **un juego va en contra del texto**; no es solo una zona gris, como decía la primera versión de este documento (corregido el 13 de diciembre). Se documenta en la bitácora y se comenta con el profesor. El plan B está en la sección 15. Detalle en el reporte "Inconvenientes previews de Apple".
- **Presupuesto cero:** cuenta nueva de AWS en el **plan gratuito** (100 USD de crédito; sin cargos mientras no se pase a un plan de pago; puede pedir tarjeta solo para verificar, con una retención de 1 USD). **Respaldo:** si no se puede usar tarjeta, **Azure for Students** con el correo del ITAM (100 USD, sin tarjeta), con el mismo Docker Compose en una VM Linux. Se le preguntará al profesor si tiene AWS Academy Learner Lab.
- **Stack existente:** `pyproject.toml` con Python 3.13 y uv.

## 4. Enfoques considerados

**Fuente de música**
1. *Internet Archive:* canciones completas sin llave, pero las canciones conocidas son subidas no autorizadas de usuarios, pueden desaparecer, sus metadatos son desordenados y los nombres de archivo revelan la canción.
2. *Previews oficiales de Apple (elegido):* audio oficial, catálogo estable, metadatos limpios, charts de México. Sus términos excluyen el uso como entretenimiento: se eligió por ser la opción menos mala para usar canciones conocidas, no por estar permitida.
3. *Deezer sin aprobación:* sus términos lo prohíben de forma explícita. Descartado.

**Hosting en AWS**
- A. *Una EC2 con el Docker Compose tal cual (elegido):* cumple directo el requisito de compose y demo en línea, los WebSockets funcionan sin trucos, se monta en un día y lo local es igual a lo de AWS. Se agrega S3 para guardar las respuestas crudas de Apple.
- B. *Servicios administrados (ECS/RDS/Lambda/EventBridge):* más vistoso, pero de 3 a 4 servicios por configurar en 8 días; el compose solo serviría para correr local.
- C. *Sin servidores (API Gateway WebSocket + Lambda + DynamoDB):* implica reescribir la lógica de salas; no da tiempo.

Posible extra si sobra tiempo: mover solo el pipeline a Lambda + EventBridge.

**Entrega del audio (antitrampas vs. regla de "solo streaming")**
- *Reproducir el `previewUrl` directo en el navegador:* cumple la regla al pie de la letra, pero cualquiera ve la canción en la pestaña de red.
- *Recortar y guardar clips en disco/S3:* viola la regla de no guardar audio.
- *Proxy en streaming, en memoria (elegido):* el servidor pide el preview a Apple y lo recorta al vuelo sin escribir nada; el navegador solo ve un enlace opaco. Es una interpretación propia, no una autorización de Apple: los términos piden no descargar el audio, y el servidor lo descarga a memoria.

## 5. Arquitectura

Una instancia EC2 con IP elástica corre el `docker-compose.yml`:

```
Navegadores ──HTTPS/WSS──▶ EC2 (Docker Compose)
                            ├─ game-server  (API HTTP + WebSockets + archivos del frontend)
                            ├─ redis        (estado vivo de salas y rondas)
                            ├─ postgres     (canciones, mazos, estadísticas de partidas)
                            ├─ pipeline     (arma mazos; se corre a mano o programado)
                            └─ harness      (perfil aparte; bots contra un mock de Apple)
                                   │
                                   └─▶ S3: respuestas crudas de Apple (JSON, sin audio)
```

- **Lenguaje:** Python 3.13 con uv, como ya está en el repo.
- El frontend son archivos estáticos (HTML/JS) servidos por el game-server.
- Las credenciales de AWS y cualquier secreto van en `.env` (en `.gitignore`), nunca en el repo público.

## 6. Datos

**Respuesta de Apple que se usa** (de `/lookup?id=…&country=mx`): `trackId`, `trackName`, `artistName`, `previewUrl`, `artworkUrl100` (se puede cambiar `100x100bb` por `600x600bb`), `trackViewUrl`, `primaryGenreName`, `releaseDate`, `trackExplicitness`. Se ignora `collectionName` como respuesta, porque trae sufijos como "- Single".

**Tablas en Postgres (mínimas)**
- `songs`: `track_id` (clave), `track_name`, `artist_name`, `answer_title` (título limpio), `aliases` (otras formas válidas), `artwork_url`, `track_view_url`, `genre`, `release_date`, `explicit`, `preview_url`, `fetched_at`.
- `decks`: `id`, `name`, `source` (p. ej. "most-played MX"), `frozen` (booleano), `created_at`.
- `deck_songs`: `deck_id`, `track_id`, `position`.
- `games` y `guesses`: registro de partidas y respuestas, para estadísticas y para el benchmark del harness.

**Capa cruda:** cada corrida del pipeline guarda el JSON del RSS y de cada `/lookup` en S3 (`raw/AAAA-MM-DD/…`). Nunca audio.

## 7. Pipeline de mazos

1. Descarga el chart: `https://rss.marketingtools.apple.com/api/v2/mx/music/most-played/50/songs.json` (sigue redirecciones). Guarda el JSON crudo.
2. Para cada `id`, llama a `https://itunes.apple.com/lookup?id=…&country=mx`, con un tope de 15 llamadas por minuto y espera larga si recibe 403. Guarda cada respuesta cruda.
3. Valida con Pydantic v2: descarta canciones sin `previewUrl` o con campos faltantes.
4. Limpia el título para la respuesta: quita "(feat. …)", "(Remastered …)", "- Single", "(Live)" y similares, y guarda variantes como `aliases`.
5. Inserta o actualiza en Postgres y arma el mazo.
6. **Congelar:** el 14 o 15 de diciembre se marca un mazo como `frozen`; la demo usa ese mazo y el pipeline ya no lo modifica.

Como el `previewUrl` podría cambiar con el tiempo, el pipeline lo vuelve a resolver en cada corrida, y la clave estable es `track_id`.

**Correr sin AWS (decisión de Claude):** si no hay credenciales de AWS, el pipeline guarda la capa cruda en un volumen local en vez de S3. El mazo congelado se exporta a `data/seed/mazo-congelado.json` (solo metadatos, sin audio) y se sube al repo; al arrancar con Postgres vacío, el game-server lo carga. Así `docker compose up` funciona en cualquier máquina sin correr el pipeline. El harness en GitHub Actions usa ese mismo seed con `AUDIO_PROVIDER=mock`.

## 8. Partida

Mecánica tipo Kahoot, con ronda compartida (decidido por el equipo):

- **Sala:** un jugador crea la sala y comparte un código o su QR, que abre la página con la sala ya puesta; entran de 2 a 4 jugadores; el creador inicia.
- **Partida:** **5 canciones** (5 rondas), unos 2 minutos en total.
- **Ronda:** el servidor elige una canción del mazo y todos escuchan el mismo audio al mismo tiempo durante **15 segundos**, continuo (no por etapas). Cada jugador escribe su respuesta cuando quiera y puede intentar varias veces hasta acertar o hasta que se acabe el tiempo.
- **Fin de ronda:** cuando todos aciertan o se cumplen los 15 segundos.
- **Puntos por velocidad:** acertar al inicio vale más (por ejemplo, unos 1000 puntos que bajan hasta unos 100 en el segundo 15), con un bono pequeño para el primero en acertar. Quien no acierta recibe 0.
- **Sincronía:** el servidor anuncia por WebSocket el momento de inicio; los clientes precargan el audio y empiezan juntos.
- **Validación de respuestas:** normalización (minúsculas, sin acentos ni signos) y comparación difusa contra `answer_title` y `aliases`. Autocompletado solo contra el mazo local, con espera entre teclas.
- **Revelación (unos 5 segundos):** se muestra la canción, el artista, la portada, quién acertó y en cuánto tiempo, el badge oficial "Escúchalo en Apple Music" (enlazado a `trackViewUrl`), la leyenda "provided courtesy of iTunes" y la línea de marcas de Apple.
- **Fin de partida:** marcador final.
- **Desconexiones (decisión de Claude):** un jugador que se desconecta tiene 30 segundos para volver con el mismo lugar y puntos; si no vuelve, sale de la partida. Si quedan menos de 2 jugadores, la partida termina y se muestra el marcador. El harness verifica este comportamiento.

## 9. Audio y antitrampas

- El navegador pide `GET /audio/{round_token}`. El `round_token` es aleatorio, vale solo durante esa ronda y no revela la canción.
- Al iniciar la ronda, el servidor descarga el preview desde Apple **una sola vez**, lo recorta a 15 segundos con `ffmpeg -t 15 -map_metadata -1`, lo mantiene en la memoria del proceso solo durante esa ronda y lo descarta al terminarla. Responde con `Cache-Control: no-store`. No se escribe audio en disco, Redis, Postgres ni S3. *(Decisión de Claude: una descarga por ronda, compartida por todos los jugadores de la sala; mantenerla en memoria unos segundos se considera parte del streaming, no un caché.)*
- **Si Apple falla** al descargar el preview: el servidor salta a otra canción del mazo sin interrumpir la partida; si fallan 3 seguidas, avisa en pantalla y la demo pasa al plan B (video). *(Decisión de Claude.)*
- El título, la portada y el enlace se envían por WebSocket solo al terminar la ronda.
- **Sonido apagado por defecto:** la sala de espera explica de dónde viene el audio y cada jugador pulsa «Activar sonido»; antes de eso, su navegador no lo descarga. La atribución también se ve durante la ronda. Esto informa a los jugadores, pero no sustituye el permiso de Apple.
- **Interruptor:** variable `AUDIO_PROVIDER=apple|mock|off`. `mock` genera tonos sintéticos (para el harness y pruebas locales); `off` desactiva el audio si Apple pide retirarlo. El valor por defecto es `mock`; `apple` se usa solo para la demo y sus ensayos.

## 10. Harness

Contenedor aparte (perfil de Compose) que:
- Simula partidas con 3 o 4 bots concurrentes: carreras al responder, empates, desconexiones y latencia.
- Usa `AUDIO_PROVIDER=mock` y un servidor falso de Apple; nunca llama a la API real.
- Audita el mazo con Pydantic v2 y prueba escenarios de fallo: 403 de Apple, canción sin preview, token de ronda expirado, y que el cliente no reciba el título antes de tiempo.
- Mide latencia con Polars (promedio, p95, tasa de éxito).
- Sale con código 0 si todo pasa y 1 si algo falla. Corre en GitHub Actions en cada PR.

## 11. Entregables del repo

- `LICENSE` (MIT) y README con: cómo correrlo (`docker compose up`), arquitectura, y una sección "Música y derechos" que explique que la licencia cubre solo el código y que el audio son previews de Apple usados en streaming con atribución.
- `BITACORA.md`: entradas fechadas sobre Audiomack (ya está), la elección de Apple y los términos que no se cumplen, el despliegue en AWS y el mazo congelado.
- El repo no lleva archivos de audio ni usa "Apple" o "iTunes" en su nombre.
- **Plan B de la demo:** un video grabado de una partida completa.

## 12. Reparto de trabajo (propuesta, pendiente de confirmar por el equipo)

Los lineamientos evalúan la evidencia de cada integrante, así que cada quien es dueño de piezas completas, con sus propios commits y PRs:

- **Natalia: datos.** Pipeline (RSS → lookup → crudo en S3 → limpieza con Pydantic → Postgres), limpieza de títulos y aliases, mazo congelado y seed, auditoría del mazo en el harness.
- **Roberto: juego e infraestructura.** Game-server (salas, rondas, puntos, WebSockets), proxy de audio y antitrampas, frontend mínimo, bots del harness y benchmark, despliegue en la nube.
- **Juntos:** acordar la tabla `songs` el primer día (es el contrato entre ambas partes), README, `BITACORA.md`, presentación y ensayo de la demo.

## 13. Decisiones tomadas (y de quién)

- Del equipo: canciones conocidas, previews de Apple, hosting en una sola máquina con Docker Compose, priorizar el antitrampas, interruptor de audio, mazo congelado, mecánica tipo Kahoot con 5 canciones de 15 segundos, presupuesto cero.
- De Claude, aceptadas en la conversación: chart "most-played" de México, S3 para la capa cruda, frontend mínimo, Azure for Students como respaldo de AWS.
- De Claude, tras la revisión del diseño: una descarga de audio por ronda en memoria, salto automático si Apple falla, seed del mazo en el repo, 30 segundos para reconectarse.

## 14. Lo que queda al criterio de quien construya

- Framework web y librería de WebSockets.
- Tipo de instancia EC2 y cómo se obtiene HTTPS (p. ej. Caddy con un dominio gratuito).
- Umbral exacto de la comparación difusa y reglas finas de limpieza de títulos.
- Fórmula exacta de puntos.
- Diseño visual del frontend.
- Si se filtran las canciones explícitas para la clase.

## 15. Plan B para la fuente de música

**Estado:** documentado, sin construir. El proyecto sigue con Apple, porque el pipeline, el mazo y el contrato de datos se hicieron alrededor de su API. El plan B se activa si el profesor no está de acuerdo con ese uso o si Apple pide retirar el contenido.

**Alternativas revisadas el 13 de diciembre de 2026.** Ninguna API revisada con éxitos actuales permite claramente este juego:

| Fuente | Qué dicen sus términos |
|---|---|
| [Spotify](https://developer.spotify.com/policy) | "Do not create a game, including trivia quizzes" |
| [Deezer](https://developers.deezer.com/termsofuse) | Acceso solo con aprobación; audio solo mediante su widget |
| [SoundCloud](https://developers.soundcloud.com/docs/api/terms-of-use) | Un juego requiere todas las licencias; recortar requiere permiso de quien subió el audio |
| [YouTube](https://developers.google.com/youtube/terms/developer-policies) | No se puede separar el audio del video ni [tapar el reproductor](https://developers.google.com/youtube/terms/required-minimum-functionality), que mostraría la respuesta |
| [Apple MusicKit](https://developer.apple.com/support/terms/apple-developer-program-license-agreement/) | Solo para dar acceso a suscripciones de Apple Music; no se puede descargar ni modificar |
| [Jamendo](https://devportal.jamendo.com/api_terms_of_use) | Gratis para uso no comercial, pero es música poco conocida |

**Elección: música clásica muy conocida de [Wikimedia Commons](https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia).** Conserva la idea de reconocer canciones famosas y tiene una API pública sin llave. Se buscaron 10 piezas, entre ellas *Für Elise*, la Quinta de Beethoven y *Las cuatro estaciones*, y las 10 tenían audio marcado como dominio público o Creative Commons. Falta revisar cada archivo a mano.

**Qué se conserva:** salas, rondas, puntos, WebSockets, frontend, harness, base de datos y despliegue.

**Qué habría que cambiar:**
- El mazo: de 10 a 15 piezas con archivo, autor, licencia y segundo de inicio, porque la parte famosa no siempre está al principio.
- El contrato `Song`: hoy `preview_url` solo acepta servidores de Apple. Habría que permitir el de Wikimedia sin abrir la puerta a cualquier otro, y agregar licencia, autor y segundo de inicio.
- Un proveedor de audio nuevo en `audio/provider.py`, con su aviso y su atribución en la página.

**Cuidados:**
- Que la obra sea de dominio público no significa que la grabación lo sea; se revisa la licencia de cada grabación.
- Se prefiere dominio público o CC0. CC BY y CC BY-SA exigen dar crédito, y BY-SA pide además compartir las adaptaciones con la misma licencia.
- La API limita las consultas muy seguidas, así que el mazo se arma antes y no durante la partida.
