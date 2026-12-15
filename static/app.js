// Browser side of the game. The protocol is documented in README.md.

import { qrcode } from "./qrcode.js";

const ROUNDS = 5;
const RECONNECT_MS = 30_000; // the server keeps the seat this long
const RETRY_MS = 1_000;
const GUESS_PAUSE_MS = 600; // the server ignores guesses less than 500 ms apart
const MAX_SUGGESTIONS = 5;

const $ = (id) => document.getElementById(id);
const screens = ["home", "lobby", "round", "reveal", "end"];

let socket = null;
let me = "";
let room = "";
let joined = false; // the server accepted us on the current socket
let playing = false;
let lostAt = 0; // when the connection dropped; 0 while connected
let players = [];
let titles = [];
let scores = {};
let gains = {}; // points won in the current round
let round = null; // { startsAt, duration } in performance.now() milliseconds
let reveal = null; // { skipAt, endsAt, last } in performance.now() milliseconds

// --- Screens --------------------------------------------------------------------

function show(id) {
  for (const screen of screens) $(screen).hidden = screen !== id;
  updateSound();
  fitBillings();
}

function notice(text) {
  $("notice").textContent = text;
  $("notice").hidden = !text;
}

/** Stretch each line to the full width: first the letter width, then the size. */
function fitBillings() {
  for (const line of document.querySelectorAll("section:not([hidden]) [data-fit]")) {
    const available = line.closest(".billing").clientWidth;
    const height = Math.min(150, available * 0.3);
    const widthAt = (stretch, size) => {
      line.style.fontStretch = `${stretch}%`;
      line.style.fontSize = `${size}px`;
      return line.getBoundingClientRect().width;
    };
    const narrow = widthAt(62, height);
    const wide = widthAt(125, height);
    const ratio = (available - narrow) / (wide - narrow);
    const stretch = 62 + 63 * Math.min(1, Math.max(0, ratio));
    const size = (height * available) / widthAt(stretch, height);
    widthAt(stretch, Math.min(size, height * 1.6) * 0.995);
  }
}

function billingLine(tag, text) {
  const item = document.createElement(tag);
  const line = document.createElement("span");
  line.dataset.fit = "";
  line.textContent = text;
  item.append(line);
  return item;
}

function renderScores(list) {
  const names = [...new Set([...players, ...Object.keys(scores)])];
  const total = (name) => scores[name] ?? 0;
  names.sort((a, b) => total(b) - total(a));
  $(list).replaceChildren(
    ...names.map((name) => {
      const item = document.createElement("li");
      const cells = {
        player: name === me ? `${name} (tú)` : name,
        gain: gains[name] ? `+${gains[name]}` : "",
        total: String(total(name)),
      };
      for (const [className, text] of Object.entries(cells)) {
        const cell = document.createElement("span");
        cell.className = className;
        cell.textContent = text;
        item.append(cell);
      }
      return item;
    }),
  );
}

// --- Sound ------------------------------------------------------------------------

/** What the players read about the sound, by the server's AUDIO_PROVIDER. */
const SOURCES = {
  apple: {
    credit: "Preview provided courtesy of iTunes.",
    notice:
      "Este juego usa fragmentos de canciones, provided courtesy of iTunes. Es un proyecto escolar sin fines de lucro y sin afiliación con Apple. El audio no se guarda.",
  },
  wikimedia: {
    credit: "Grabación de Wikimedia Commons.",
    notice:
      "Este juego usa fragmentos de grabaciones de dominio público o CC0 de Wikimedia Commons. Es un proyecto escolar sin fines de lucro.",
  },
  mock: {
    credit: "Audio de prueba.",
    notice: "Audio de prueba: en lugar de canciones suena un tono.",
  },
  off: {
    credit: "",
    notice: "El audio está retirado en este servidor, así que no se puede jugar.",
  },
};

const LICENSES = { "Public domain": "dominio público" };

let audioSource = "mock";
let audio = null;
let source = null;
let meter = null; // measures the volume, for the speakers
let clipRequest = null;

/**
 * Browsers only allow sound after a tap. Every button that leads to a game calls this,
 * and so does any tap or key on the page, in case the browser still blocked it.
 */
function unlockAudio() {
  if (!audio) {
    // Without this, an iPhone in silent mode plays nothing.
    if (navigator.audioSession) navigator.audioSession.type = "playback";
    audio = new AudioContext();
    meter = new AnalyserNode(audio, { fftSize: 512 });
    meter.connect(audio.destination);
    audio.onstatechange = () => {
      // Unblocked mid-round: join the others mid-clip, with the timing recomputed.
      if (audio.state === "running" && round) playClip(round.audioUrl, round.startsAt);
    };
  }
  if (audio.state !== "running") audio.resume().catch(() => {}); // retried on the next tap
}

/** The lobby says whose clips they are; the round shows the credit. */
function updateSound() {
  $("sound").hidden = $("lobby").hidden;
  $("sound-notice").textContent = SOURCES[audioSource].notice;
  for (const credit of document.querySelectorAll(".credit")) {
    credit.textContent = SOURCES[audioSource].credit;
  }
}

async function playClip(url, startsAt) {
  stopClip();
  if (!audio) return; // no tap yet: unlockAudio starts it
  const request = (clipRequest = new AbortController());
  try {
    const response = await fetch(url, { signal: request.signal });
    if (!response.ok) throw new Error(`audio: ${response.status}`);
    const clip = await audio.decodeAudioData(await response.arrayBuffer());
    if (request.signal.aborted) return;
    const wait = (startsAt - performance.now()) / 1000;
    source = audio.createBufferSource();
    source.buffer = clip;
    source.connect(meter);
    // Late (a reconnection, a slow network): join the others mid-clip.
    source.start(audio.currentTime + Math.max(0, wait), Math.max(0, -wait));
  } catch (error) {
    if (request.signal.aborted) return;
    console.error(error);
    $("feedback").textContent = "No se pudo cargar el audio de esta canción.";
  }
}

function stopClip() {
  clipRequest?.abort();
  source?.stop();
  source = null;
  $("speakers").style.setProperty("--level", 0);
}

/** Draw enough cabinets for the widest screens; the extra ones are cut off. */
function buildSpeakers() {
  const cabinet = '<svg viewBox="0 0 120 200"><use href="#cabinet"/></svg>';
  $("speakers").innerHTML = cabinet.repeat(25);
}

function moveSpeakers() {
  if (source) {
    const samples = new Float32Array(meter.fftSize);
    meter.getFloatTimeDomainData(samples);
    const loudness = Math.sqrt(samples.reduce((sum, x) => sum + x * x, 0) / samples.length);
    $("speakers").style.setProperty("--level", Math.min(1, loudness * 3).toFixed(2));
  }
  requestAnimationFrame(moveSpeakers);
}

// --- Connection -------------------------------------------------------------------

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${scheme}://${location.host}/ws/${room}`);
  socket = ws;
  joined = false;
  let rejection = "";

  ws.onopen = () => send({ type: "join", name: me });
  ws.onmessage = ({ data }) => {
    if (ws !== socket) return;
    const message = JSON.parse(data);
    if (message.type === "error" && !joined) {
      rejection = message.message;
      ws.close();
      return;
    }
    handlers[message.type]?.(message);
  };
  ws.onclose = () => {
    if (ws !== socket) return;
    if (joined) lostAt = performance.now();
    // After a drop, the server may still hold our name for a moment: keep trying.
    if (lostAt && performance.now() - lostAt < RECONNECT_MS) {
      notice("Se perdió la conexión. Reconectando…");
      joined = false;
      setTimeout(() => ws === socket && connect(), RETRY_MS);
    } else {
      goHome(rejection || "No hay conexión con el servidor. Inténtalo de nuevo.");
    }
  };
}

function send(message) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
}

function disconnect() {
  const ws = socket;
  socket = null; // its onclose is ignored from here on
  ws?.close();
}

function goHome(message = "") {
  disconnect();
  endRound();
  reveal = null;
  playing = false;
  lostAt = 0;
  players = [];
  scores = {};
  gains = {};
  delete document.body.dataset.round;
  notice(message);
  show("home");
}

// --- Messages from the server -----------------------------------------------------

const handlers = {
  lobby(message) {
    joined = true;
    lostAt = 0;
    notice("");
    ({ players, titles, audio: audioSource } = message);
    if (playing) return; // reconnected mid-game: the next message sets the screen
    history.replaceState(null, "", `?sala=${room}`);
    renderLobby();
  },

  round_start(message) {
    playing = true;
    reveal = null;
    gains = {};
    const startsAt = performance.now() + (message.starts_at - message.server_now) * 1000;
    round = { startsAt, duration: message.duration * 1000, audioUrl: message.audio_url };
    document.body.dataset.round = message.round;
    notice("");
    $("round-title").textContent = `Canción ${message.round} de ${ROUNDS}`;
    $("feedback").textContent = "";
    $("guess").value = "";
    $("guess-form").hidden = false;
    closeSuggestions();
    renderScores("round-players");
    updateClock();
    show("round");
    $("guess").focus();
    playClip(round.audioUrl, startsAt);
  },

  guess_result({ correct, points, too_soon: tooSoon }) {
    if (tooSoon) {
      $("feedback").textContent = `«${lastGuess}» llegó muy pronto. Envíalo otra vez.`;
    } else if (!correct) {
      $("feedback").textContent = `No es «${lastGuess}». Sigue intentando.`;
    } else {
      $("feedback").textContent = points ? `¡Acertaste! +${points} puntos` : "Ya habías acertado.";
      $("guess-form").hidden = true;
    }
  },

  player_scored({ player, points }) {
    gains[player] = points;
    scores[player] = (scores[player] ?? 0) + points;
    renderScores("round-players");
  },

  round_end(message) {
    endRound();
    gains = message.results;
    scores = message.scores;
    $("song-title").textContent = message.title;
    $("song-artist").textContent = message.artist;
    $("artwork").hidden = false;
    $("artwork").src = message.artwork_url;
    // Only Wikimedia's songs have a license; they carry neither Apple's badge nor its marks.
    const fromCommons = Boolean(message.license);
    $("apple-link").hidden = fromCommons;
    $("apple-marks").hidden = fromCommons;
    $("recording").hidden = !fromCommons;
    $(fromCommons ? "commons-link" : "apple-link").href = message.track_view_url;
    $("performer").textContent = message.credit;
    $("license").textContent = LICENSES[message.license] ?? message.license;
    $("my-gain").textContent = gains[me] ? `+${gains[me]}` : "";
    const now = performance.now();
    reveal = {
      skipAt: now + message.skip_after * 1000,
      endsAt: now + message.duration * 1000,
      last: document.body.dataset.round === String(ROUNDS),
      sent: false,
    };
    $("skip-status").textContent = "";
    updateSkip();
    renderScores("reveal-players");
    show("reveal");
  },

  skipped(message) {
    const waiting = players.filter((name) => name !== me && !message.players.includes(name));
    if (message.players.includes(me)) {
      $("skip-status").textContent = waiting.length ? `Esperando a ${listNames(waiting)}.` : "";
    } else {
      const verb = message.players.length > 1 ? "quieren" : "quiere";
      $("skip-status").textContent = `${listNames(message.players)} ya ${verb} seguir.`;
    }
  },

  game_end(message) {
    disconnect();
    endRound();
    reveal = null;
    playing = false;
    scores = message.scores;
    players = Object.keys(scores);
    gains = {};
    const best = Math.max(0, ...Object.values(scores));
    const winners = players.filter((name) => best > 0 && scores[name] === best);
    const lines = winners.length
      ? [winners.length > 1 ? "Empate" : "Ganó", ...winners]
      : ["Nadie", "acertó"];
    $("winner").ariaLabel = lines.join(" ");
    $("winner").replaceChildren(...lines.map((text) => billingLine("span", text)));
    renderScores("end-players");
    history.replaceState(null, "", location.pathname);
    setInvite("");
    show("end");
  },

  error({ message }) {
    notice(message);
  },
};

// --- Lobby --------------------------------------------------------------------------

/** With a room code, the home screen only asks for a name. */
function setInvite(code) {
  $("code").value = code;
  $("invite-code").textContent = code;
  $("invite").hidden = !code;
  $("other-room").hidden = !code;
  $("home").classList.toggle("invited", Boolean(code));
}

const roomUrl = () => `${location.origin}${location.pathname}?sala=${room}`;

function drawQr(text) {
  const qr = qrcode(0, "M"); // 0: the smallest size that fits the text
  qr.addData(text);
  qr.make();
  const size = qr.getModuleCount();
  let path = "";
  for (let row = 0; row < size; row++) {
    for (let column = 0; column < size; column++) {
      if (qr.isDark(row, column)) path += `M${column} ${row}h1v1h-1z`;
    }
  }
  $("qr-modules").setAttribute("d", path);
  $("qr").setAttribute("viewBox", `-4 -4 ${size + 8} ${size + 8}`); // scanners need the margin
}

function renderLobby() {
  const host = players[0];
  const enough = players.length >= 2;
  $("room-code").textContent = room;
  $("address").textContent = location.host;
  drawQr(roomUrl());
  $("scan").hidden = host !== me; // guests are already in: show them who is playing
  const seats = players.map((name) => billingLine("li", name));
  if (!enough) {
    seats.push(billingLine("li", "¿Contra quién?"));
    seats.at(-1).className = "vacant";
  }
  $("lobby-players").replaceChildren(...seats);
  $("start").hidden = host !== me;
  $("start").disabled = !enough;
  if (!enough) $("lobby-status").textContent = "Falta al menos un jugador. Comparte el código de la sala.";
  else if (host === me) $("lobby-status").textContent = `${players.length} de 4 jugadores. Empieza cuando estén todos.`;
  else $("lobby-status").textContent = `${host} empieza la partida.`;
  show("lobby");
}

async function shareRoom() {
  const url = roomUrl();
  try {
    if (navigator.share) {
      await navigator.share({ title: "Heardle", url });
    } else {
      await navigator.clipboard.writeText(url);
      $("share").textContent = "Enlace copiado";
      setTimeout(() => ($("share").textContent = "Compartir enlace"), 2000);
    }
  } catch (error) {
    if (error.name !== "AbortError") notice(`No se pudo copiar. El enlace es ${url}`);
  }
}

// --- Round --------------------------------------------------------------------------

function updateClock() {
  if (!round) return;
  const elapsed = performance.now() - round.startsAt;
  const left = Math.max(0, round.duration - Math.max(0, elapsed));
  $("seconds").textContent = Math.ceil(left / 1000);
  document.body.style.setProperty("--spent", 1 - left / round.duration);
  const speakersTop = $("speakers").getBoundingClientRect().top;
  document.body.style.setProperty("--drain-height", `${Math.min(innerHeight, speakersTop)}px`);
}

function endRound() {
  round = null;
  clearTimeout(pendingGuess);
  stopClip();
  updateSound();
  document.body.style.setProperty("--spent", 0);
}

const listNames = (names) => new Intl.ListFormat("es").format(names);

function updateSkip() {
  if (!reveal) return;
  const now = performance.now();
  const seconds = (until) => Math.max(0, Math.ceil((until - now) / 1000));
  const action = reveal.last ? "Ver resultado" : "Saltar";
  const early = now < reveal.skipAt;
  $("skip").disabled = early || reveal.sent;
  if (early) $("skip").textContent = `${action} en ${seconds(reveal.skipAt)}`;
  else $("skip").textContent = `${reveal.sent ? "Listo" : action} (${seconds(reveal.endsAt)})`;
}

let lastGuess = "";
let nextGuessAt = 0;
let pendingGuess = 0; // timer

function guess(text) {
  text = text.trim();
  closeSuggestions();
  if (!text || !round) return;
  if (performance.now() < round.startsAt) {
    $("feedback").textContent = "Espera a que empiece la canción.";
    return;
  }
  // Too soon after the last one: hold it until the server will take it.
  clearTimeout(pendingGuess);
  pendingGuess = setTimeout(() => {
    nextGuessAt = performance.now() + GUESS_PAUSE_MS;
    lastGuess = text;
    send({ type: "guess", text });
  }, Math.max(0, nextGuessAt - performance.now()));
  $("guess").value = "";
  $("guess").focus();
}

const plain = (text) =>
  text.normalize("NFKD").replace(/[\p{M}'‘’]/gu, "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
const compact = (text) => plain(text).replaceAll(" ", "");

let selected = -1;

function suggest() {
  const query = compact($("guess").value);
  const matches = query ? titles.filter((title) => compact(title).includes(query)) : [];
  matches.sort((a, b) => compact(b).startsWith(query) - compact(a).startsWith(query));
  $("suggestions").replaceChildren(
    ...matches.slice(0, MAX_SUGGESTIONS).map((title, index) => {
      const option = document.createElement("li");
      option.id = `suggestion-${index}`;
      option.role = "option";
      option.textContent = title;
      return option;
    }),
  );
  $("suggestions").hidden = !matches.length;
  $("guess").setAttribute("aria-expanded", String(matches.length > 0));
  select(-1);
}

function select(index) {
  const options = [...$("suggestions").children];
  selected = index;
  options.forEach((option, i) => option.setAttribute("aria-selected", String(i === index)));
  if (index < 0) $("guess").removeAttribute("aria-activedescendant");
  else $("guess").setAttribute("aria-activedescendant", options[index].id);
}

function closeSuggestions() {
  $("suggestions").replaceChildren();
  $("suggestions").hidden = true;
  $("guess").setAttribute("aria-expanded", "false");
  select(-1);
}

// --- Events -------------------------------------------------------------------------

function enter(code) {
  me = $("name").value.trim();
  room = code.toUpperCase();
  sessionStorage.setItem("name", me);
  notice("");
  disconnect();
  connect();
}

$("create").addEventListener("click", async () => {
  if (!$("name").value.trim()) $("name").value = "";
  if (!$("name").reportValidity()) return;
  unlockAudio();
  $("create").disabled = true;
  try {
    const response = await fetch("/rooms", { method: "POST" });
    const body = await response.json();
    if (response.ok) enter(body.code);
    else notice(body.detail);
  } catch {
    notice("No hay conexión con el servidor. Inténtalo de nuevo.");
  } finally {
    $("create").disabled = false;
  }
});

$("join-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!$("name").value.trim()) {
    $("name").value = "";
    $("name").reportValidity();
    return;
  }
  unlockAudio();
  enter($("code").value);
});

$("other-room").addEventListener("click", () => {
  setInvite("");
  notice("");
  history.replaceState(null, "", location.pathname);
});
$("share").addEventListener("click", shareRoom);
$("start").addEventListener("click", () => {
  unlockAudio();
  send({ type: "start" });
});
// Capture: before any handler, so that it also counts when one stops the event.
addEventListener("pointerdown", unlockAudio, { capture: true });
addEventListener("keydown", unlockAudio, { capture: true });
$("skip").addEventListener("click", () => {
  if (!reveal) return;
  reveal.sent = true;
  send({ type: "skip" });
  updateSkip();
});
$("again").addEventListener("click", () => goHome());
$("artwork").addEventListener("error", () => ($("artwork").hidden = true));

$("guess").addEventListener("input", suggest);
$("guess").addEventListener("keydown", (event) => {
  const count = $("suggestions").children.length;
  if (event.key === "Escape") closeSuggestions();
  if (!count || !["ArrowDown", "ArrowUp"].includes(event.key)) return;
  event.preventDefault();
  const step = event.key === "ArrowDown" ? 1 : -1;
  select(selected < 0 && step < 0 ? count - 1 : (selected + step + count) % count);
});
$("guess-form").addEventListener("submit", (event) => {
  event.preventDefault();
  guess($("suggestions").children[selected]?.textContent ?? $("guess").value);
});
// pointerdown would close the phone keyboard by moving the focus.
$("suggestions").addEventListener("pointerdown", (event) => event.preventDefault());
$("suggestions").addEventListener("click", (event) => {
  const option = event.target.closest("li");
  if (option) guess(option.textContent);
});

setInterval(() => {
  updateClock();
  updateSkip();
}, 50);
buildSpeakers();
moveSpeakers();
addEventListener("resize", fitBillings);
document.fonts.ready.then(fitBillings);

$("name").value = sessionStorage.getItem("name") ?? "";
const invitedTo = new URLSearchParams(location.search).get("sala") ?? "";
setInvite(/^[a-z]{4}$/i.test(invitedTo) ? invitedTo.toUpperCase() : "");
show("home");
