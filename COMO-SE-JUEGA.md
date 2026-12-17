# Cómo se juega

**Enlace para jugar:** <https://3-23-239-35.sslip.io>

El servidor corre en AWS (EC2 en `us-east-2`). Hasta la presentación usa el plan B: 30 piezas de
música clásica de Wikimedia Commons. El día de la presentación se cambia a los previews de Apple
(ver [Administrar el servidor](#administrar-el-servidor)).

## Una partida, paso a paso

1. **Entrar.** Abre el enlace y escribe tu nombre. Una persona elige **Crear sala**. Los demás
   entran con el código de 4 letras, el enlace de **Compartir enlace** o el código QR que aparece
   en la sala. El enlace lleva la sala en la dirección (`?sala=CODIGO`).
2. **Empezar.** Se necesitan de 2 a 15 jugadores. Solo quien creó la sala puede empezar; si sale
   antes de empezar, el siguiente jugador queda a cargo.
3. **Sonido.** No hay que activarlo: el navegador lo permite desde que tocas **Crear sala**,
   **Unirme** o **Empezar**. Solo sube el volumen de tu dispositivo. Si la ronda dice «Toca la
   pantalla para escuchar la canción.» (pasa al bloquear la pantalla), toca y la canción entra
   en el punto en que va.
4. **Rondas.** Una partida tiene 5 rondas. En cada una suena un fragmento de 15 segundos. Hay
   3 segundos de espera antes de que empiece, para que el audio se cargue en todos los dispositivos.
5. **Adivinar.** Escribe el título en el cuadro. Mientras escribes aparecen hasta 5 títulos del
   mazo que coinciden. Puedes intentar varias veces, con medio segundo entre intentos, y equivocarte
   no resta puntos. La ronda termina a los 15 segundos o antes, cuando todos los jugadores
   conectados ya acertaron.
6. **Revelación.** Al terminar la ronda se muestran el título, el artista o compositor, la portada,
   quién acertó y el marcador. Con las piezas de Wikimedia también se muestran el intérprete y la
   licencia de la grabación. La revelación dura hasta 15 segundos; desde el segundo 5 cada jugador
   puede saltarla, y la partida sigue en cuanto la saltan todos los conectados.
7. **Final.** Después de la quinta ronda se muestra quién ganó. **Jugar otra vez** regresa a la
   pantalla de inicio.

## Puntos

- Una respuesta correcta vale de 1000 puntos (al segundo 0) a 100 (al segundo 15). Baja en línea
  recta: 60 puntos por segundo.
- El primero en acertar en la ronda gana 100 puntos extra.
- Acertar otra vez en la misma ronda, o después de los 15 segundos, no da puntos.

## Qué respuestas se aceptan

- No importan mayúsculas, acentos ni signos de puntuación.
- Se aceptan errores pequeños de escritura en títulos de más de 4 letras. Los títulos cortos se
  tienen que escribir exactos.
- No vale omitir palabras del título, y un número distinto no coincide (la sinfonía 5 no es la 40).
- Cada canción puede tener otros nombres aceptados (alias). Con la música clásica valen el título
  en español, el original y el inglés.

## De dónde sale la música

| Fuente | Mazo | Canciones | Qué suena |
| --- | --- | --- | --- |
| Wikimedia (plan B, ahora) | `clasica-wikimedia` | 30 | Fragmentos de grabaciones de dominio público o CC0, guardados en el repositorio |
| Apple (día de la presentación) | `international-hits` | 100 | Previews de Apple, descargados en memoria durante la ronda; nunca se guardan |

El navegador no recibe el título ni la dirección del audio antes de que termine la ronda: el audio
se pide con un token opaco que solo sirve durante esa ronda.

## Las canciones no se repiten

- Dentro de una partida nunca se repite una canción.
- Entre partidas, el servidor anota las 5 canciones de cada partida en cuanto empieza y las
  siguientes partidas usan primero las que no han sonado. Con 30 piezas son 6 partidas seguidas sin
  repetir; con las 100 canciones de Apple, 20.
- Cuando ya sonaron todas, primero vuelven a salir las de la mitad que sonó hace más tiempo.
- Dos salas que juegan al mismo tiempo tampoco comparten canciones, mientras alcancen las del mazo.
- El registro es de todo el servidor (no de cada sala) y vive en memoria: **se borra al reiniciar
  el servidor del juego** (ver [Reiniciar el servidor](#reiniciar-el-servidor)). Las partidas de
  ensayo cuentan como usadas.

## Administrar el servidor

El servidor no tiene SSH: se administra con Session Manager. El proyecto está en `/opt/heardle` y
corre con Docker Compose en cuatro contenedores: `game-server` (el juego), `postgres` (partidas
guardadas y mazos), `redis` y `caddy` (HTTPS).

### Reiniciar el servidor

**Cuándo:** justo antes de presentar, para que todas las canciones estén sin usar, o si el juego
deja de responder.

**Qué se reinicia:** solo el contenedor del juego (`game-server`), no la instancia de EC2.

| Se borra | No cambia |
| --- | --- |
| Las salas abiertas y las partidas en curso (se cortan) | Las partidas guardadas y los mazos (Postgres) |
| El registro de canciones usadas | El certificado HTTPS (Caddy) |

**Comando**, dentro del servidor:

```bash
cd /opt/heardle && docker compose restart game-server
```

**Cómo llegar al servidor**, de dos formas:

1. **Consola de AWS:** EC2 → *Instances* → `heardle-server` → *Connect* → pestaña
   *Session Manager* → *Connect*. En la terminal que se abre, escribe `sudo -i` y después el
   comando.
2. **Terminal**, con la sesión de AWS iniciada (`aws login --region us-east-2 --profile heardle`):

   ```bash
   aws ssm send-command --profile heardle --region us-east-2 \
     --instance-ids i-0f6ceee4407771cd6 --document-name AWS-RunShellScript \
     --parameters 'commands=["cd /opt/heardle && docker compose restart game-server"]'
   ```

**Comprobar:** a los pocos segundos, <https://3-23-239-35.sslip.io/health> responde
`{"ok":true}` y la página vuelve a crear salas. Si no, revisa
`docker compose logs --tail 50 game-server`.

**No uses** *Reboot* ni *Stop* de la instancia en la consola de EC2: tarda más, y un *Stop*
seguido de *Start* puede obligar a Caddy a pedir otra vez el certificado.

### Cambiar de música

`restart` no vuelve a leer `.env`. Para cambiar la fuente, edita estas dos
líneas de `/opt/heardle/.env` y recrea el contenedor (esto también borra el registro de canciones
usadas):

| Fuente | `AUDIO_PROVIDER` | `DECK_NAME` |
| --- | --- | --- |
| Apple | `apple` | `international-hits` |
| Wikimedia | `wikimedia` | `clasica-wikimedia` |

```bash
cd /opt/heardle && docker compose up -d game-server
```

Si las dos líneas no corresponden, el servidor no crea salas y explica la causa en
`docker compose logs game-server`. Para retirar el audio de inmediato, usa `AUDIO_PROVIDER=off`.
