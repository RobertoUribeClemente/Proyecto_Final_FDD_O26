# Guía de trabajo del equipo

## Estado y organización del repositorio

El proyecto es un Heardle multijugador con previews de Apple y despliegue planeado en AWS. El diseño acordado está en [2026-12-08-heardle-apple-aws-design.md](2026-12-08-heardle-apple-aws-design.md).
El plan de implementación por tareas y responsables está en [2026-12-09-heardle-implementacion.md](2026-12-09-heardle-implementacion.md).

La estructura prevista separa estas piezas:

- `pipeline`: descarga del chart y lookups de Apple, almacenamiento de respuestas crudas, validación y creación de mazos.
- `game-server`: API HTTP, WebSockets, salas, rondas, puntuación y proxy de audio en memoria.
- `frontend`: archivos estáticos servidos por el game server.
- `harness`: bots y pruebas de integración con audio simulado.
- `data/seed`: mazo congelado para iniciar el sistema sin ejecutar el pipeline.

Responsabilidades principales:

- **Natalia:** pipeline, seed/mazo congelado y auditoría de datos.
- **Roberto:** game server, audio, frontend e infraestructura/despliegue.
- **Ambos:** contrato de datos de `songs`, README, bitácora, presentación y ensayo de la demo.

## Desarrollo y verificación

El proyecto usa Python 3.13 y `uv` (ver `pyproject.toml`). Cuando existan paquetes y código ejecutable, usar `uv` para instalar dependencias y correr herramientas del proyecto.

Comandos disponibles:

- `uv sync` para instalar dependencias.
- `uv run pytest -v` para las pruebas unitarias.
- `docker compose config` para validar el Compose (servicios `game-server`, `postgres`, `redis`; perfiles `cloud`, `pipeline` y `harness`).
- `docker compose up` para levantar el entorno local (si la base está vacía, el servidor carga el seed al arrancar; ver README).
- `docker compose --profile cloud up -d --build` para levantar también Caddy con HTTPS (ver README).
- `docker compose --profile harness run --rm --build harness` para jugar partidas con bots contra el servidor levantado (requiere `AUDIO_PROVIDER=mock`; ver README).
- `uv run python -m heardle.pipeline --help` o `docker compose --profile pipeline run pipeline --help` para consultar los comandos del pipeline.

Los siguientes comandos son objetivos de la implementación, pero **aún no están disponibles** porque sus archivos o herramientas no existen en el repositorio:

- La orden de lint y formato que se defina para Python.
- Las órdenes de despliegue a AWS.

No documentar ni usar sustitutos inventados: cuando se agregue una herramienta, incorporar su comando real en el README y actualizar esta guía si cambia el flujo de trabajo.

## Estilo y colaboración

- Escribir Python con tipos explícitos en las interfaces y la lógica nueva.
- Agregar pruebas junto con toda funcionalidad nueva; las pruebas de integración no deben llamar a Apple.
- Trabajar en ramas de funcionalidad y abrir PRs separados para que la contribución de cada integrante sea verificable.
- Usar commits convencionales e informativos, por ejemplo `feat: agregar validación del seed` o `fix: expirar token de ronda`.
- Mantener los límites de módulos anteriores: las interfaces compartidas, especialmente `songs`, se acuerdan antes de conectar pipeline y juego.
- El contrato de datos es `Song` y `ChartItem` en `src/heardle/models.py`, junto con `normalize()` en `src/heardle/text.py` y `src/heardle/db/schema.sql`. Cambiarlo requiere avisar en el PR y la revisión de la otra persona. `Song` valida:
  - `preview_url`: URL `https` absoluta cuyo host es `apple.com` o un subdominio; sin usuario, contraseña ni puerto distinto de 443. El servidor la descarga, así que no se relaja esta regla.
  - `artwork_url` y `track_view_url`: solo `https`.
  - Textos obligatorios sin vacíos; `answer_title` y cada alias deben seguir teniendo texto después de `normalize()`.
  - `explicit`: `trackExplicitness` debe ser `explicit`, `cleaned` o `notExplicit` (o un bool si viene de Postgres).
  - `aliases` es una tupla; `Song` es inmutable y se puede usar como llave.
  - Si un lookup no pasa la validación, el pipeline omite la canción y lo registra en el log.

## Seguridad, datos y contenido de Apple

- Nunca versionar `.env`, credenciales de AWS ni otros secretos.
- No persistir audio en disco, Redis, Postgres ni S3. El audio solo puede manejarse en memoria durante la ronda y debe responderse sin caché.
- Los JSON crudos de Apple se guardan únicamente en S3 o, sin credenciales de AWS, en el volumen local de desarrollo. No contienen audio.
- El seed congelado en `data/seed` contiene solo metadatos; nunca audio.
- El navegador no debe recibir título, `trackId` ni `previewUrl` antes de que termine una ronda. Usar tokens de ronda opacos para el endpoint de audio.
- Respetar `AUDIO_PROVIDER=apple|mock|off`; `mock` es para pruebas y `off` debe retirar el audio de inmediato.

## Documentación y evidencia

- Actualizar el README cuando cambien las instrucciones para ejecutar, probar o desplegar el proyecto.
- `BITACORA.md` solo registra trabajo relevante que no quede demostrado por commits, PRs, issues o revisiones. Cada entrada debe incluir fecha, persona responsable, trabajo concreto y evidencia enlazable o comprometida en el repositorio.
- No usar esta guía como sustituto de los entregables del curso ni del README público.
