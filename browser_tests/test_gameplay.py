"""Drive the shipped page in Firefox with deterministic WebSocket and audio timing."""

import json
import wave
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Browser, Page, Route, WebSocketRoute, expect, sync_playwright

HERE = Path(__file__).parent
STATIC = HERE.parent / "static"
ORIGIN = "http://localhost:8000"


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.firefox.launch(firefox_user_prefs={
            "media.autoplay.default": 1,
            "media.autoplay.block-webaudio": True,
        })
        yield browser
        browser.close()


class GamePage:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.sockets: list[WebSocketRoute] = []
        self.messages: list[dict[str, object]] = []
        self.errors: list[str] = []
        self.provider = "mock"
        self.server_offset: float | None = None  # seconds; None: pings get no answer
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.route("**/*", self.serve_file)
        page.route_web_socket("**/ws/ABCD", self.connect)

    @staticmethod
    def serve_file(route: Route) -> None:
        url = urlsplit(route.request.url)
        path = STATIC / (url.path.lstrip("/") or "index.html")
        if f"{url.scheme}://{url.netloc}" == ORIGIN and path.resolve().is_relative_to(STATIC) and path.is_file():
            route.fulfill(path=path)
        else:
            route.fulfill(status=404, body="")

    def connect(self, socket: WebSocketRoute) -> None:
        self.sockets.append(socket)

        def receive(message: str | bytes) -> None:
            payload = json.loads(message)
            self.messages.append(payload)
            if payload["type"] == "join":
                self.lobby(["Ana", "Beto"])
            elif payload["type"] == "ping" and self.server_offset is not None:
                # An instant answer: the server clock is the page clock plus server_offset.
                socket.send(json.dumps({"type": "pong", "t": payload["t"],
                                        "server_now": payload["t"] / 1000 + self.server_offset}))

        socket.on_message(receive)

    def lobby(self, players: list[str]) -> None:
        self.send("lobby", players=players, titles=["Amanecer"], audio=self.provider,
                  min_players=2, max_players=15)

    def send(self, kind: str, **fields: object) -> None:
        self.sockets[-1].send(json.dumps({"type": kind, **fields}))

    def join(self) -> None:
        self.page.goto(f"{ORIGIN}/?sala=ABCD")
        self.page.locator("#name").fill("Ana")
        self.page.get_by_role("button", name="Unirme").click()
        expect(self.page.locator("#lobby")).to_be_visible()

    def start(self, number: int = 1, seconds: float = 15.0, elapsed: float = 0) -> None:
        self.send("round_start", round=number, duration=seconds, starts_at=0, server_now=elapsed,
                  audio_url=f"/audio/{number}")
        expect(self.page.locator("#round-title")).to_have_text(f"Canción {number} de 5")

    def reveal(self, number: int = 1, skipped: tuple[str, ...] = ()) -> None:
        commons = self.provider == "wikimedia"
        self.send("round_end", round=number, title="Amanecer", artist="Artista",
                  artwork_url="/cover", track_view_url="https://example.invalid/music",
                  credit="Orquesta" if commons else "", license="CC0" if commons else "",
                  results={"Ana": 42}, scores={"Ana": 42, "Beto": 0},
                  skip_after=0, duration=7, skipped=skipped)
        expect(self.page.locator("#reveal")).to_be_visible()

    def finish_audio_step(self, step: str, result: object = None, *, index: int = 0) -> None:
        self.page.wait_for_function("([step, index]) => !!audioTest[step][index]", arg=[step, index])
        self.page.evaluate("([step, index, result]) => audioTest[step][index](result)", [step, index, result])


@pytest.fixture
def game(browser: Browser) -> Iterator[GamePage]:
    page = browser.new_page()
    page.set_default_timeout(4_000)
    page.clock.install()
    game = GamePage(page)
    yield game
    page.close()
    assert game.errors == []


@pytest.fixture
def audio_game(game: GamePage) -> GamePage:
    game.page.add_init_script(path=HERE / "controlled_audio.js")
    game.join()
    return game


def test_home_form_stays_beside_title_on_wide_screens(game: GamePage) -> None:
    page = game.page
    page.set_viewport_size({"width": 1280, "height": 800})
    page.route("**/room-limits", lambda route: route.fulfill(json={"min_players": 2, "max_players": 15}))
    page.goto(ORIGIN)
    expect(page.locator(".lead #home-capacity")).to_have_text("Para 2 a 15 jugadores.")

    title = page.locator("#home h1").bounding_box()
    form = page.locator("#join-form").bounding_box()
    assert title is not None and form is not None
    assert form["x"] >= title["x"] + title["width"]  # right column, not under the title
    expect(page.get_by_role("button", name="Crear sala")).to_be_in_viewport()


@pytest.mark.parametrize("width,height", [(1280, 800), (360, 640)])
def test_full_room_layout_and_ranking(game: GamePage, width: int, height: int) -> None:
    page = game.page
    page.set_viewport_size({"width": width, "height": height})
    page.route("**/room-limits", lambda route: route.fulfill(json={"min_players": 2, "max_players": 15}))
    game.join()
    expect(page.locator("#home-capacity")).to_have_text("Para 2 a 15 jugadores.")

    players = ["Ana"] + [f"Jugador{i:02}NombreLargo" for i in range(1, 15)]
    game.lobby(players)
    expect(page.locator("#lobby-status")).to_contain_text("15 de 15 jugadores.")
    start = page.get_by_role("button", name="Empezar")
    expect(start).to_be_in_viewport()
    expect(start).to_be_enabled()
    names = page.locator("#lobby-players li")
    expect(names).to_have_text(players)
    names.last.scroll_into_view_if_needed()
    expect(names.last).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")

    game.start()
    expect(page.locator("#round-players li")).to_have_count(15)
    scores = {name: i * 75 for i, name in enumerate(players)}
    game.send("round_end", round=1, title="Amanecer", artist="Artista", artwork_url="/cover",
              track_view_url="https://example.invalid/music", results=scores, scores=scores,
              skip_after=0, duration=7, skipped=players[1:5])
    expect(page.locator("#skip-status")).to_have_text("4 votos para seguir.")
    expect(page.locator("#reveal-players li")).to_have_count(15)
    page.locator("#skip").click()
    game.send("skipped", players=players[:5])
    expect(page.locator("#skip-status")).to_have_text("5 votos para seguir.")
    expect(page.locator("#skip")).to_be_disabled()
    assert {"type": "skip"} in game.messages
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")

    game.send("game_end", scores=scores)
    expect(page.locator("#winner")).to_contain_text(players[-1])
    expect(page.locator("#end-players .player")).to_have_text([*reversed(players[1:]), "Ana (tú)"])
    expect(page.locator("#end-players .total")).to_have_text([str(v) for v in reversed(scores.values())])
    last = page.locator("#end-players li").last
    last.scroll_into_view_if_needed()
    expect(last).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")


@pytest.mark.parametrize("voter", ["Ana", "Beto"])
def test_reconnect_opens_the_final_reveal_with_the_recorded_vote(game: GamePage, voter: str) -> None:
    game.join()
    game.start(4)
    game.sockets[0].close(code=1011)
    expect(game.page.locator("#notice")).to_contain_text("Reconectando")
    expect(game.page.locator("#notice")).to_be_hidden(timeout=4_000)
    assert len(game.sockets) == 2

    game.reveal(5, skipped=(voter,))
    expect(game.page.locator("#my-gain")).to_have_text("+42")
    assert game.page.locator("body").get_attribute("data-round") == "5"
    button = game.page.locator("#skip")
    if voter == "Ana":
        expect(button).to_have_text("Listo (7)")
        expect(button).to_be_disabled()
        expect(game.page.locator("#skip-status")).to_have_text("Esperando a Beto.")
    else:
        expect(button).to_have_text("Ver resultado (7)")
        expect(button).to_be_enabled()
        expect(game.page.locator("#skip-status")).to_have_text("Beto ya quiere seguir.")


def test_expiry_disables_controls_and_cancels_a_queued_guess(game: GamePage) -> None:
    page = game.page
    game.join()
    # The one-second round should advance only when the test moves the clock.
    page.clock.pause_at(page.evaluate("Date.now()") + 1000)
    game.start(seconds=1.0)
    page.clock.run_for(650)
    guess = page.locator("#guess")
    guess.fill("primera")
    guess.press("Enter")
    page.clock.run_for(50)
    assert {"type": "guess", "text": "primera"} in game.messages

    guess.fill("segunda")
    guess.press("Enter")
    guess.fill("Ama")
    expect(page.get_by_role("option", name="Amanecer")).to_be_visible()
    page.clock.run_for(700)
    expect(page.locator("#seconds")).to_have_text("0")
    expect(guess).to_be_disabled()
    expect(page.get_by_role("button", name="Enviar")).to_be_disabled()
    expect(page.locator("#suggestions")).to_be_hidden()
    page.locator("#guess-form").dispatch_event("submit")
    page.clock.run_for(100)
    assert [m["text"] for m in game.messages if m["type"] == "guess"] == ["primera"]

    game.start(2)
    expect(guess).to_be_enabled()
    expect(page.get_by_role("button", name="Enviar")).to_be_enabled()


@pytest.mark.parametrize("gesture", ["click", "keydown"])
def test_a_later_gesture_retries_blocked_audio_in_sync(audio_game: GamePage, gesture: str) -> None:
    game = audio_game
    page = game.page
    game.start()
    page.wait_for_function("audioTest.resumes.length === 1")
    assert page.evaluate("audioTest.fetches.length") == 0

    page.clock.run_for(3_000)
    if gesture == "click":
        page.locator("#guess").click()
    else:
        page.locator("#guess").press("A")
    game.finish_audio_step("resumes", "running", index=1)
    game.finish_audio_step("fetches")
    game.finish_audio_step("bodies")
    game.finish_audio_step("decodes", {"duration": 15})
    page.wait_for_function("audioTest.starts.length === 1")
    playback = page.evaluate("audioTest.starts[0]")
    assert playback["offset"] >= 3 and playback["duration"] <= 12

    game.finish_audio_step("resumes", "running")
    page.locator("#guess").press("B")
    assert page.evaluate("[audioTest.fetches.length, audioTest.starts.length]") == [1, 1]

    page.evaluate("() => { audioTest.stopThrows = true; audioTest.context.setState('suspended'); }")
    game.reveal()
    assert page.evaluate("[audioTest.stops, audioTest.disconnects]") == [1, 1]


TAP_HINT = "Toca la pantalla para escuchar la canción."


def test_blocked_audio_asks_for_a_tap_until_it_plays(audio_game: GamePage) -> None:
    game = audio_game
    page = game.page
    game.start()
    expect(page.locator("#feedback")).to_have_text(TAP_HINT)

    page.locator("#guess").click()
    game.finish_audio_step("resumes", "running", index=1)
    game.finish_audio_step("fetches")
    game.finish_audio_step("bodies")
    game.finish_audio_step("decodes", {"duration": 15})
    page.wait_for_function("audioTest.starts.length === 1")
    expect(page.locator("#feedback")).to_have_text("")


def test_audio_paused_by_the_browser_resumes_without_a_gesture(audio_game: GamePage) -> None:
    """A locked screen or a call pauses the audio; the next round tries to resume it alone."""
    game = audio_game
    page = game.page
    game.start()
    for step, result in [("resumes", "running"), ("fetches", None), ("bodies", None),
                         ("decodes", {"duration": 15})]:
        game.finish_audio_step(step, result)
    page.wait_for_function("audioTest.starts.length === 1")
    game.reveal()
    page.evaluate("audioTest.context.setState('suspended')")

    game.start(2)
    expect(page.locator("#feedback")).to_have_text(TAP_HINT)
    game.finish_audio_step("resumes", "running", index=1)
    game.finish_audio_step("fetches", index=1)
    game.finish_audio_step("bodies", index=1)
    game.finish_audio_step("decodes", {"duration": 15}, index=1)
    page.wait_for_function("audioTest.starts.length === 2")
    expect(page.locator("#feedback")).to_have_text("")


def test_audio_paused_mid_round_comes_back_in_sync(audio_game: GamePage) -> None:
    game = audio_game
    page = game.page
    game.start()
    for step, result in [("resumes", "running"), ("fetches", None), ("bodies", None),
                         ("decodes", {"duration": 15})]:
        game.finish_audio_step(step, result)
    page.wait_for_function("audioTest.starts.length === 1")

    page.clock.run_for(5_000)
    page.evaluate("audioTest.context.setState('suspended')")
    expect(page.locator("#feedback")).to_have_text(TAP_HINT)
    game.finish_audio_step("resumes", "running", index=1)
    game.finish_audio_step("fetches", index=1)
    game.finish_audio_step("bodies", index=1)
    game.finish_audio_step("decodes", {"duration": 15}, index=1)
    page.wait_for_function("audioTest.starts.length === 2")
    assert page.evaluate("audioTest.starts[1].offset") >= 2
    expect(page.locator("#feedback")).to_have_text("")


def test_pending_resume_waits_for_a_fresh_round_after_reconnect(audio_game: GamePage) -> None:
    game = audio_game
    page = game.page
    game.start()
    game.sockets[0].close(code=1011)
    expect(page.locator("#notice")).to_contain_text("Reconectando")
    expect(page.locator("#notice")).to_be_hidden(timeout=4_000)
    assert len(game.sockets) == 2
    game.finish_audio_step("resumes", "running")
    assert page.evaluate("audioTest.fetches.length") == 0

    game.start(elapsed=3)
    game.finish_audio_step("fetches")
    game.finish_audio_step("bodies")
    game.finish_audio_step("decodes", {"duration": 15})
    page.wait_for_function("audioTest.starts.length === 1")
    assert page.evaluate("audioTest.starts[0].offset >= 3")


@pytest.fixture
def wav_clip() -> bytes:
    wav = BytesIO()
    with wave.open(wav, "wb") as clip:
        clip.setparams((1, 2, 8_000, 0, "NONE", "not compressed"))
        clip.writeframes(bytes(15 * 8_000 * 2))
    return wav.getvalue()


@pytest.mark.parametrize(
    ("provider", "notice", "credit"),
    [
        ("apple", "courtesy of iTunes", "Preview provided courtesy of iTunes."),
        ("wikimedia", "dominio público o CC0", "Grabación de Wikimedia Commons."),
    ],
)
def test_game_gestures_enable_real_audio_across_games(
    game: GamePage, wav_clip: bytes, provider: str, notice: str, credit: str,
) -> None:
    page = game.page
    game.provider = provider
    page.route("**/rooms", lambda route: route.fulfill(status=201, json={"code": "ABCD"}))
    page.route("**/audio/*", lambda route: route.fulfill(body=wav_clip, content_type="audio/wav"))
    page.add_init_script("""(() => {
        window.playbacks = 0;
        const start = AudioBufferSourceNode.prototype.start;
        AudioBufferSourceNode.prototype.start = function (...args) {
          start.apply(this, args);
          if (this.context.state === 'running') window.playbacks++;
        };
    })();""")
    page.goto(ORIGIN)
    assert page.evaluate("window.playbacks") == 0
    expect(page.get_by_role("button", name="Activar sonido")).to_have_count(0)

    for count in (1, 2):
        page.locator("#name").fill("Ana")
        if count == 1:
            page.get_by_role("button", name="Crear sala").click()
        else:
            page.locator("#code").fill("ABCD")
            page.get_by_role("button", name="Unirme").click()
        expect(page.locator("#sound-notice")).to_contain_text(notice)
        page.get_by_role("button", name="Empezar").click()
        assert game.messages.count({"type": "start"}) == count
        game.start()
        expect(page.locator("#round .credit")).to_have_text(credit)
        page.wait_for_function("count => window.playbacks === count", arg=count)
        game.reveal()
        expect(page.locator("#song-title")).to_have_text("Amanecer")
        if provider == "wikimedia":
            expect(page.locator("#recording")).to_be_visible()
            expect(page.locator("#license")).to_have_text("CC0")
        else:
            expect(page.locator("#apple-link")).to_be_visible()
        game.send("game_end", scores={"Ana": 42, "Beto": 0})
        page.get_by_role("button", name="Jugar otra vez").click()


def test_navigating_away_stops_a_real_firefox_audio_source(game: GamePage, wav_clip: bytes) -> None:
    page = game.page
    page.route("**/audio/1", lambda route: route.fulfill(body=wav_clip, content_type="audio/wav"))
    page.route("**/away", lambda route: route.fulfill(body="<p>Otra página</p>", content_type="text/html"))
    page.add_init_script("""(() => {
        const originalStart = AudioBufferSourceNode.prototype.start;
        AudioBufferSourceNode.prototype.start = function (...args) {
          originalStart.apply(this, args);
          window.playbackState = this.context.state;
        };
        const originalStop = AudioBufferSourceNode.prototype.stop;
        AudioBufferSourceNode.prototype.stop = function (...args) {
          originalStop.apply(this, args);
          sessionStorage.setItem('stopped', 'yes');
        };
    })();""")
    game.join()
    game.start()
    page.wait_for_function("window.playbackState === 'running'")
    page.goto(f"{ORIGIN}/away")
    assert page.evaluate("sessionStorage.getItem('stopped')") == "yes"


@pytest.mark.parametrize("pending_step", ["resumes", "fetches", "bodies", "decodes"])
def test_an_audio_operation_cannot_outlive_the_round(audio_game: GamePage, pending_step: str) -> None:
    game = audio_game
    page = game.page
    game.start(seconds=2)
    steps = {"resumes": "running", "fetches": None, "bodies": None, "decodes": {"duration": 15}}
    for step, result in steps.items():
        if step == pending_step:
            page.wait_for_function("step => audioTest[step].length === 1", arg=step)
            page.clock.run_for(2_100)
            game.finish_audio_step(step, result)
            break
        game.finish_audio_step(step, result)
    expect(page.locator("#seconds")).to_have_text("0")
    assert page.evaluate("audioTest.starts.length") == 0
    for later_step in list(steps)[list(steps).index(pending_step) + 1:]:
        assert page.evaluate("step => audioTest[step].length", later_step) == 0


@pytest.mark.parametrize("delay", [0.0, 0.3])
def test_a_late_round_start_still_plays_on_the_server_clock(game: GamePage, delay: float) -> None:
    """A round_start that spent `delay` seconds on the network starts at the same moment."""
    page = game.page
    page.add_init_script(path=HERE / "controlled_audio.js")
    game.server_offset = 100.0
    game.join()
    page.clock.pause_at(page.evaluate("Date.now()") + 1_000)
    page.clock.run_for(1_000)  # the page measures the clock right after connecting

    now = page.evaluate("performance.now()") / 1000
    sent_at = now + game.server_offset - delay  # server clock when it sent round_start
    game.send("round_start", round=1, duration=15.0, starts_at=sent_at + 3, server_now=sent_at,
              audio_url="/audio/1")
    expect(page.locator("#round-title")).to_have_text("Canción 1 de 5")
    game.finish_audio_step("resumes", "running")
    game.finish_audio_step("fetches")
    game.finish_audio_step("bodies")
    game.finish_audio_step("decodes", {"duration": 15})
    page.wait_for_function("audioTest.starts.length === 1")
    playback = page.evaluate("audioTest.starts[0]")
    assert playback["when"] == pytest.approx(3 - delay, abs=0.01)
    assert playback["duration"] == pytest.approx(15, abs=0.01)


def test_a_replacement_round_ignores_the_previous_decode(audio_game: GamePage) -> None:
    game = audio_game
    game.start()
    game.finish_audio_step("resumes", "running")
    game.finish_audio_step("fetches")
    game.finish_audio_step("bodies")
    game.page.wait_for_function("audioTest.decodes.length === 1")
    game.start(2)
    game.finish_audio_step("fetches", index=1)
    game.finish_audio_step("bodies", index=1)
    game.finish_audio_step("decodes", {"duration": 15}, index=1)
    game.page.wait_for_function("audioTest.starts.length === 1")
    game.finish_audio_step("decodes", {"duration": 15})
    assert game.page.evaluate("[audioTest.starts.length, audioTest.stops]") == [1, 0]


@pytest.mark.parametrize("exit_event", ["disconnect", "game_end", "pagehide"])
def test_pending_decode_cannot_play_after_exit(audio_game: GamePage, exit_event: str) -> None:
    game = audio_game
    page = game.page
    game.start()
    game.finish_audio_step("resumes", "running")
    game.finish_audio_step("fetches")
    game.finish_audio_step("bodies")
    page.wait_for_function("audioTest.decodes.length === 1")

    if exit_event == "disconnect":
        game.sockets[-1].close(code=1011)
        expect(page.locator("#notice")).to_contain_text("Reconectando")
    elif exit_event == "game_end":
        game.send("game_end", scores={"Ana": 42, "Beto": 0})
        expect(page.locator("#end")).to_be_visible()
    else:
        page.evaluate("dispatchEvent(new PageTransitionEvent('pagehide'))")
        expect(page.locator("#home")).to_be_visible()

    game.finish_audio_step("decodes", {"duration": 15})
    assert page.evaluate("[audioTest.signal.aborted, audioTest.starts.length]") == [True, 0]
