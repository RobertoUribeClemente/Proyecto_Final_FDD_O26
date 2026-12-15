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
        browser = playwright.firefox.launch()
        yield browser
        browser.close()


class GamePage:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.sockets: list[WebSocketRoute] = []
        self.messages: list[dict[str, object]] = []
        self.errors: list[str] = []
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
                self.send("lobby", players=["Ana", "Beto"], titles=["Amanecer"], audio="mock")

        socket.on_message(receive)

    def send(self, kind: str, **fields: object) -> None:
        self.sockets[-1].send(json.dumps({"type": kind, **fields}))

    def join(self) -> None:
        self.page.goto(f"{ORIGIN}/?sala=ABCD")
        self.page.locator("#name").fill("Ana")
        self.page.get_by_role("button", name="Unirme").click()
        expect(self.page.locator("#lobby")).to_be_visible()

    def start(self, number: int = 1, seconds: float = 15.0) -> None:
        self.send("round_start", round=number, duration=seconds, starts_at=0, server_now=0,
                  audio_url=f"/audio/{number}")
        expect(self.page.locator("#round-title")).to_have_text(f"Canción {number} de 5")

    def reveal(self, number: int = 1, skipped: tuple[str, ...] = ()) -> None:
        self.send("round_end", round=number, title="Amanecer", artist="Artista",
                  artwork_url="/cover", track_view_url="https://example.invalid/music",
                  credit="", license="", results={"Ana": 42}, scores={"Ana": 42, "Beto": 0},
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


def test_audio_waits_for_resume_and_stops_if_the_context_suspends(audio_game: GamePage) -> None:
    game = audio_game
    page = game.page
    game.start()
    page.locator("#unmute").click()
    assert page.evaluate("audioTest.fetches.length") == 0
    game.finish_audio_step("resumes", "suspended")
    assert page.evaluate("audioTest.fetches.length") == 0

    page.locator("#unmute").click()
    game.finish_audio_step("resumes", "running", index=1)
    game.finish_audio_step("fetches")
    game.finish_audio_step("bodies")
    game.finish_audio_step("decodes", {"duration": 15})
    page.wait_for_function("audioTest.starts.length === 1")
    assert page.evaluate("audioTest.starts[0].offset > 0 && audioTest.starts[0].duration < 15")

    page.evaluate("() => { audioTest.stopThrows = true; audioTest.context.setState('suspended'); }")
    game.reveal()
    assert page.evaluate("[audioTest.stops, audioTest.disconnects]") == [1, 1]


def test_navigating_away_stops_a_real_firefox_audio_source(game: GamePage) -> None:
    page = game.page
    wav = BytesIO()
    with wave.open(wav, "wb") as clip:
        clip.setparams((1, 2, 8_000, 0, "NONE", "not compressed"))
        clip.writeframes(bytes(15 * 8_000 * 2))
    page.route("**/audio/1", lambda route: route.fulfill(body=wav.getvalue(), content_type="audio/wav"))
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
    page.locator("#unmute").click()
    page.wait_for_function("window.playbackState === 'running'")
    page.goto(f"{ORIGIN}/away")
    assert page.evaluate("sessionStorage.getItem('stopped')") == "yes"


@pytest.mark.parametrize("pending_step", ["resumes", "fetches", "bodies", "decodes"])
def test_an_audio_operation_cannot_outlive_the_round(audio_game: GamePage, pending_step: str) -> None:
    game = audio_game
    page = game.page
    game.start(seconds=2)
    page.locator("#unmute").click()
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


def test_a_replacement_round_ignores_the_previous_decode(audio_game: GamePage) -> None:
    game = audio_game
    game.start()
    game.page.locator("#unmute").click()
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
    page.locator("#unmute").click()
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
