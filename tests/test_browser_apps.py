"""Offline browser fixtures use the real engines and a silent media stream."""

import asyncio
import os
import wave
from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from time import monotonic
from urllib.parse import urlsplit

import pytest
from opennest.browser import BrowserCommands
from opennest.runtime import ToolCall, ToolResult
from opennest.spotify import spotify_tool

from pi_bench import obscura
from pi_bench.browser_routes import allowed, app_for, requires_chromium, search_url
from pi_bench.shared_browser import SharedBrowser

WEB = "https://example.test/"
YOUTUBE = "https://www.youtube.com/"
SPOTIFY = "https://open.spotify.com/"
TRACK = "0123456789012345678901"


@pytest.mark.parametrize(("url", "app"), [
    ("https://music.youtube.com/watch?v=1", "youtube"),
    ("https://YouTube.COM./", "youtube"),
    ("https://youtube-nocookie.com/embed/video", "youtube"),
    ("https://youtu.be/video", "youtube"),
    ("https://open.spotify.com/track/123", "spotify"),
    ("https://spotify.link/id", "spotify"),
    ("https://spotify.com.example.com/", "web"),
    ("https://notyoutube.com/?next=https://youtube.com", "web"),
    ("https://example.com/#spotify.com", "web"),
])
def test_app_selection_depends_on_hostname(url, app):
    assert app_for(url) == app
    assert requires_chromium(url) == (app != "web")


@pytest.mark.parametrize("url", [
    "http://localhost:8000", "http://127.0.0.1:8000/", "http://[::1]/",
    "https://test.local/", "https://example.com/movie.MP4?x=1", "http://192.168.1.50/",
])
def test_local_pages_and_direct_media_stay_in_chromium(url):
    assert requires_chromium(url)


@pytest.mark.parametrize("url", [
    "http://example.com:8875", "https://127.0.0.1:9323/", "http://localhost:11434/",
    "http://guest:pass@youtube.com", "http://@example.com", "file:///tmp/file",
    "javascript:alert(1)", "http://bad:bad/", "http://[", "http://a\\@b", None, {},
])
def test_url_guards_cover_all_engines(url):
    assert not allowed(url, {8875, 9323, 11434})
    assert not allowed("ws://localhost:9323/", {9323}, websocket=True)


def test_search_urls_are_encoded_once():
    assert search_url("spotify", " rock / roll? ") == SPOTIFY + "search/rock%20%2F%20roll%3F"
    assert search_url("youtube", "a & b") == YOUTUBE + "results?search_query=a+%26+b"
    assert search_url("web", "one + two") == "https://www.google.com/search?q=one+%2B+two"
    assert search_url("wikipedia", "Pi 5").endswith("search=Pi+5")


@pytest.mark.parametrize(("phrase", "tool", "arguments"), [
    ("open YouTube", "browser", {"action": "switch", "app": "youtube"}),
    ("open YouTube and search for Claude Code", "browser", {"action": "search", "engine": "youtube", "query": "Claude Code"}),
    ("go to YouTube and watch a video on telescopes", "browser", {"action": "youtube_play", "query": "telescopes"}),
    ("open spot if i and find science podcasts", "spotify", {"action": "search", "query": "science podcasts"}),
    ("open spotify and play a demo", "spotify", {"action": "play", "query": "a demo"}),
    ("scroll up", "browser", {"action": "scroll", "delta": -420}),
    ("scroll down", "browser", {"action": "scroll", "delta": 420}),
    ("please close the browser", "browser", {"action": "close"}),
    ("switch back to You Tube", "browser", {"action": "switch", "app": "youtube"}),
    ("back to the browser", "browser", {"action": "switch", "app": "web"}),
    ("go back", "browser", {"action": "back"}),
    ("previous page", "browser", {"action": "back"}),
    ("switch to Spotify", "spotify", {"action": "open"}),
    ("pause YouTube", "browser", {"action": "pause", "app": "youtube"}),
    ("resume the YouTube video", "browser", {"action": "play", "app": "youtube"}),
    ("play the first video", "browser", {"action": "youtube_play"}),
    ("play Raspberry Pi setup on You Tube", "browser", {"action": "youtube_play", "query": "Raspberry Pi setup"}),
    ("search Wikipedia for trees", "browser", {"action": "search", "engine": "wikipedia", "query": "trees"}),
    ("pause the music", "spotify", {"action": "pause"}),
])
def test_app_commands_skip_the_model(phrase, tool, arguments):
    commands = BrowserCommands(None)
    call = asyncio.run(commands.decide(phrase, {"browser": "", "spotify": ""}, ()))
    assert call == ToolCall(tool, arguments)


def test_voice_replies_do_not_claim_unverified_playback_or_results():
    commands = BrowserCommands(None)
    tools = {"browser": "", "spotify": ""}

    def reply(phrase, output):
        call = asyncio.run(commands.decide(phrase, tools, ()))
        return asyncio.run(commands.decide(phrase, tools, (ToolResult(call, output),))).text

    assert "verification" in reply("google cats", {"verification_required": True})
    assert "couldn't find" in reply("play the first video", {"found": False})
    assert "hasn't started" in reply("play the first video", {"found": True, "playing": False})
    assert "preview" in reply("play jazz on spotify", {"title": "Test", "playing": True, "preview": True})


def test_spotify_commands_always_address_spotify(monkeypatch):
    async def send(port, args, *, source):
        assert port == 8875 and source == "voice"
        return args

    monkeypatch.setattr("opennest.spotify.browser_action", send)
    tool = spotify_tool(8875)
    for command, expected in [("pause", "pause"), ("resume", "play"), ("open", "switch")]:
        assert asyncio.run(tool.run({"action": command})) == {"action": expected, "app": "spotify"}


def silent_video():
    data = BytesIO()
    with wave.open(data, "wb") as output:
        output.setparams((1, 1, 8000, 0, "NONE", "uncompressed"))
        output.writeframes(bytes([128]) * 8000 * 5)
    return f'<video muted loop controls src="data:audio/wav;base64,{b64encode(data.getvalue()).decode()}"></video>'


class FixtureBrowser(SharedBrowser):
    def __init__(self, executable=None):
        super().__init__(os.environ.get("PI_BENCH_CHROMIUM"), 1024, 600, {8875, 9323}, obscura_path=executable)
        self.visits = []

    async def _route(self, route):
        if route.request.resource_type != "document":
            await route.abort()
            return
        url = route.request.url
        self.visits.append(url)
        path = urlsplit(url).path
        if url.startswith(YOUTUBE):
            if path == "/watch":
                html = "<title>Playing</title>" + silent_video()
            else:
                html = """<title>Video search</title><a href="/shorts/1">Short</a>
                    <ytd-video-renderer><a id="video-title" href="/watch?v=123">First video</a></ytd-video-renderer>"""
        elif url.startswith(SPOTIFY):
            if path.startswith("/embed/"):
                html = """<title>Spotify preview</title><button data-testid="play-pause-button" aria-label="Play"
                    onclick="this.ariaLabel=this.ariaLabel==='Play'?'Pause':'Play'">Player</button>"""
            else:
                html = f"""<title>Spotify search</title><main><div data-testid="tracklist-row">
                    <a href="/track/{TRACK}">Demo</a><a href="/artist/1">Artist</a></div></main>"""
        else:
            html = f"""<title>My web page</title>
                <button onclick="this.textContent='Saved'">Remember me</button>
                <a href="{YOUTUBE}results?search_query=test" target="_blank">Watch</a>
                <a href="{SPOTIFY}">Listen</a><div style="height:1400px">Content</div>"""
        await route.fulfill(status=200, content_type="text/html", body=html)

    def do(self, action, **data):
        return self.call({"action": action, **data})

    def evaluate(self, app, expression):
        page = self.tabs[app].page
        return asyncio.run_coroutine_threadsafe(page.evaluate(expression), self.loop).result(5)


@pytest.mark.parametrize("engine", ["chromium", "obscura"])
def test_links_switch_apps_and_preserve_page_state(engine):
    executable = obscura.find_executable() if engine == "obscura" else None
    if engine == "obscura" and not executable:
        pytest.skip("Install Obscura to exercise the optional second browser")
    with FixtureBrowser(executable) as bench:
        opened = bench.do("open", url=WEB)
        assert (opened["app"], opened["engine"]) == ("web", engine)
        assert b64decode(bench.do("view")["image"]).startswith(b"\xff\xd8")
        remember = opened["targets"][0]
        bench.do("click", x=remember["x"], y=remember["y"])
        watch = next(t for t in bench.do("inspect")["targets"] if t["label"] == "Watch")
        video = bench.do("click", x=watch["x"], y=watch["y"])
        assert (video["app"], video["engine"]) == ("youtube", "chromium")
        with pytest.raises(ValueError, match="page changed"):
            bench.do("click", x=20, y=20, generation=opened["generation"])
        assert bench.do("switch", app="web")["engine"] == engine
        saved = bench.do("inspect")
        assert "Saved" in saved["text"]
        listen = next(t for t in saved["targets"] if t["label"] == "Listen")
        song = bench.do("click", x=listen["x"], y=listen["y"])
        assert (song["app"], song["engine"]) == ("spotify", "chromium")
        for app in ("web", "youtube", "spotify", "web"):
            assert bench.do("switch", app=app)["app"] == app
        assert len(bench.visits) == 3
        assert set(bench.do("inspect")["apps"]) == {"web", "youtube", "spotify"}
        bench.do("scroll", delta=300)
        # Chromium applies the wheel input asynchronously in its compositor.
        assert bench.evaluate("web", """() => new Promise(resolve => {
            let attempts = 30;
            function check() {
                if (scrollY || !attempts--) resolve(scrollY);
                else requestAnimationFrame(check);
            }
            check();
        })""") > 0
        bench.do("switch", app="spotify")
        bench.do("switch", app="web")
        assert bench.evaluate("web", "() => scrollY") > 0
        assert bench.do("close") == {"active": False}
        assert bench.do("inspect") == {"active": False}
        assert bench.control_ports == {8875, 9323, 11434}
        assert not bench.browsers
        assert "Remember me" in bench.do("open", url=WEB)["text"]


def test_named_controls_background_pause_and_no_overlapping_players():
    with FixtureBrowser() as bench:
        result = bench.do("youtube_play", query="demo")
        assert result["playing"] and result["title"] == "First video"
        bench.do("open", url=WEB)
        assert not bench.evaluate("youtube", "() => document.querySelector('video').paused")
        assert bench.do("pause", app="youtube")["paused"]
        assert bench.do("inspect")["app"] == "web"
        with pytest.raises(ValueError, match="Spotify"):
            bench.do("pause", app="spotify")
        assert not bench.do("play", app="youtube")["paused"]
        result = bench.do("spotify_play", query="preview")
        assert result["playing"] and result["preview"] and result["title"] == "Demo"
        assert result["artist"] == "Artist"
        assert bench.evaluate("youtube", "() => document.querySelector('video').paused")
        for _ in range(2):
            assert bench.do("pause", app="spotify")["paused"]
        assert not bench.do("play", app="spotify")["paused"]
        bench.do("switch", app="youtube")
        assert bench.evaluate("spotify", "() => document.querySelector('button').ariaLabel") == "Play"
        assert not bench.do("play")["paused"]
        assert bench.do("pause")["paused"]


def test_unavailable_obscura_and_validation_before_navigation(tmp_path):
    with FixtureBrowser(tmp_path / "missing") as bench:
        assert bench.do("open", url=WEB)["engine"] == "chromium"
        assert bench.obscura_failed
        for args in ({"action": "open", "url": "http://127.0.0.1:8875/"},
                     {"action": "spotify_play", "query": ""},
                     {"action": "youtube_play", "query": "x" * 501},
                     {"action": "switch", "app": "unknown"},
                     {"action": "click", "x": -1, "y": 0}):
            with pytest.raises(ValueError):
                bench.call(args)
        assert bench.visits == [WEB]


def test_frame_long_poll_does_not_hold_up_commands():
    with FixtureBrowser() as bench, ThreadPoolExecutor(max_workers=1) as pool:
        bench.do("open", url=WEB)
        initial = bench.do("frame")
        assert initial["image"].startswith(b"\xff\xd8")
        future = pool.submit(bench.do, "frame", after=str(initial["frame"]), wait=True)
        start = monotonic()
        assert bench.do("inspect")["app"] == "web"
        assert monotonic() - start < 0.6
        assert future.result(timeout=2)["app"] == "web"


def test_recognizer_variants_only_in_app_commands():
    commands = BrowserCommands(None)
    tools = {"browser": "", "spotify": ""}

    def match(text):
        return commands._match_direct(text, tools)

    assert match("open spot if i") == match("open Spotify")
    assert match("past spotted i") == match("pause Spotify")
    assert match("cause you tube") == match("pause YouTube")
    assert match("resume spotted fi") == match("resume Spotify")
    assert match("search spot if i for science podcasts") == match("search Spotify for science podcasts")
    assert match("google spot if i").arguments["query"] == "spot if i"
    assert match("search youtube for spot if i for beginners").arguments["query"] == "spot if i for beginners"
    assert match("because you tube is playing") is None


def test_named_pause_interrupts_a_reply_instead_of_being_dropped():
    from threading import Event

    from opennest.console import console_assistant
    from opennest.listen import listen
    from opennest.runtime import Reply, Tool

    entered = Event()
    played = []
    calls = []

    class Recognizer:
        def AcceptWaveform(self, chunk):
            self.chunk = chunk
            return True

        def Result(self):
            import json
            return json.dumps({"text": self.chunk.decode()})

        def FinalResult(self):
            return '{"text":""}'

    class Model:
        async def decide(self, *args):
            return Reply("A long explanation.")

    class Speech:
        async def synthesize(self, text):
            return text

        async def play(self, text):
            if text == "A long explanation.":
                entered.set()
                await asyncio.sleep(1)
            played.append(text)

        async def announce_failure(self, text):
            pytest.fail(text)

    async def run(args):
        calls.append(args)
        return {"paused": True, "app": "youtube"}

    def chunks():
        yield b"Open Nest explain something"
        assert entered.wait(2)
        yield b"Open Nest pause YouTube"

    assistant = console_assistant(BrowserCommands(Model()), {"browser": Tool("Browser", run)}, speech=Speech())
    listen(Recognizer(), chunks(), assistant)
    assert calls == [{"action": "pause", "app": "youtube"}]
    assert played == ["Video paused."]


def test_only_fixed_voice_confirmations_are_cached(monkeypatch):
    from opennest.speech import SpeechOutput

    calls = []

    async def generate(phrase):
        calls.append(phrase)
        return b"speech"

    speech = SpeechOutput("default", edge_voice="demo")
    monkeypatch.setattr(speech, "_synthesize_edge", generate)
    for _ in range(2):
        assert asyncio.run(speech.synthesize("Video paused.")) == b"speech"
        assert asyncio.run(speech.synthesize("Showing results for a private query.")) == b"speech"
    assert calls.count("Video paused.") == 1
    assert calls.count("Showing results for a private query.") == 2


def test_manual_chromium_retry_keeps_media_and_next_web_navigation_uses_obscura():
    executable = obscura.find_executable()
    if executable is None:
        pytest.skip("Install Obscura to test web-engine switching")
    with FixtureBrowser(executable) as bench:
        bench.do("open", url=YOUTUBE)
        assert bench.do("open", url=WEB)["engine"] == "obscura"
        reopened = bench.do("reopen")
        assert (reopened["engine"], reopened["url"]) == ("chromium", WEB)
        assert bench.do("open", url=WEB + "new")["engine"] == "obscura"
        assert bench.do("switch", app="youtube")["url"] == YOUTUBE
        assert bench.visits.count(YOUTUBE) == 1


def test_repeated_search_and_first_result_reuse_a_loaded_tab():
    with FixtureBrowser() as bench:
        for _ in range(2):
            result = bench.do("search", app="youtube", query="example")
            assert result["app"] == "youtube"
            assert not result.get("loading")
        assert bench.do("youtube_play")["playing"]
        assert bench.visits == [YOUTUBE + "results?search_query=example", YOUTUBE + "watch?v=123"]
        bench.do("open", url=WEB)
        assert bench.do("pause")["paused"]
        assert bench.do("inspect")["app"] == "web"
        assert not bench.do("play")["paused"]
        assert bench.do("inspect")["app"] == "youtube"


def test_obscura_navigation_error_retries_in_chromium_once():
    executable = obscura.find_executable()
    if not executable:
        pytest.skip("Install Obscura to test web navigation fallback")

    class UnavailableSite(FixtureBrowser):
        async def _route(self, route):
            if self.active and self.active.engine == "obscura" and route.request.url == WEB:
                self.visits.append(WEB)
                await route.abort()
                return
            await super()._route(route)

    with UnavailableSite(executable) as bench:
        assert bench.do("open", url=WEB)["engine"] == "chromium"
        assert bench.visits == [WEB, WEB]
        assert bench.do("open", url=WEB + "other")["engine"] == "obscura"


def test_website_with_native_media_uses_chromium():
    executable = obscura.find_executable()
    if not executable:
        pytest.skip("Install Obscura to test media detection")

    class NativeMedia(FixtureBrowser):
        async def _route(self, route):
            article = '<article style="height:2000px">Read this</article>' if route.request.url.endswith("article") else ""
            await route.fulfill(status=200, content_type="text/html", body=article + "<video controls></video>")

    with NativeMedia(executable) as bench:
        result = bench.do("open", url=WEB)
        assert result["engine"] == "chromium" and result["app"] == "web"
        article = bench.do("open", url=WEB + "article")
        assert article["engine"] == "obscura" and "Read this" in article["text"]


def test_installer_rejects_changed_archive_before_install(tmp_path, monkeypatch):
    monkeypatch.setattr(obscura, "INSTALL_DIR", tmp_path / "install")
    monkeypatch.setattr(obscura.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(obscura.platform, "system", lambda: "Darwin")
    archive = tmp_path / "bad.tar.gz"
    archive.write_bytes(b"not the upstream release")
    with pytest.raises(ValueError, match="checksum"):
        obscura.install(archive)
    assert not list(obscura.INSTALL_DIR.iterdir())


@pytest.mark.parametrize("engine", ["chromium", "obscura"])
def test_back_is_local_to_the_app_and_never_opens_a_blank_page(engine):
    executable = obscura.find_executable() if engine == "obscura" else None
    if engine == "obscura" and not executable:
        pytest.skip("Install Obscura to test web history")
    with FixtureBrowser(executable) as bench:
        first = bench.do("open", url=WEB)
        assert first["engine"] == engine
        bench.do("open", url=WEB + "next")
        if executable:
            assert bench.do("reopen")["engine"] == "chromium"
        assert bench.do("youtube_play", query="demo")["playing"]
        with pytest.raises(ValueError, match="page changed"):
            bench.do("back", generation=first["generation"])
        bench.do("switch", app="web")
        previous = bench.do("back")
        assert (previous["url"], previous["engine"]) == (WEB, engine)
        assert not bench.evaluate("youtube", "() => document.querySelector('video').paused")
        with pytest.raises(ValueError, match="No previous"):
            bench.do("back")
        bench.do("switch", app="youtube")
        assert bench.do("back")["url"] == search_url("youtube", "demo")
        with pytest.raises(ValueError, match="No previous"):
            bench.do("back")


def test_touch_swipe_does_not_click_and_the_last_app_tap_wins():
    from threading import Event, Thread

    from playwright.sync_api import expect, sync_playwright

    from pi_bench.bench import PanelServer, make_handler

    started, release = Event(), Event()

    class TouchBrowser(FixtureBrowser):
        async def _route(self, route):
            if route.request.url == WEB + "slow":
                started.set()
                await asyncio.to_thread(release.wait, 5)
            if route.request.url == WEB:
                await route.fulfill(status=200, content_type="text/html", body=f"""
                    <a style="display:block;height:1800px" href="{YOUTUBE}">Video link</a>
                """)
                return
            await super()._route(route)

    with TouchBrowser() as bench, sync_playwright() as playwright:
        handler = make_handler("original", False, shared_browser=bench)
        with PanelServer(("127.0.0.1", 0), handler) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            browser = playwright.chromium.launch(executable_path=bench.chromium)
            try:
                page = browser.new_page(viewport={"width": 1024, "height": 600}, has_touch=True)
                page.set_default_timeout(5000)
                page.goto(f"http://127.0.0.1:{server.server_port}/")
                bench.do("open", url=WEB)
                viewport = page.locator("#browser-image[src]")
                viewport.wait_for()
                session = page.context.new_cdp_session(page)
                with page.expect_request(lambda req: req.method == "POST" and req.post_data_json.get("action") == "scroll"):
                    for kind, y in [("touchStart", 480), ("touchMove", 350), ("touchMove", 210), ("touchEnd", None)]:
                        session.send("Input.dispatchTouchEvent", {
                            "type": kind, "touchPoints": [{"x": 320, "y": y}] if y else [],
                        })
                expect(page.locator("#browser-form")).not_to_have_attribute("aria-busy", "true")
                assert bench.evaluate("web", "() => scrollY") > 0
                assert bench.do("inspect")["app"] == "web"
                assert YOUTUBE not in bench.visits
                viewport.tap(position={"x": 230, "y": 145})
                expect(page.locator('[data-app="youtube"]')).to_have_attribute("aria-pressed", "true")
                page.locator("#browser-url").fill(WEB + "slow")
                page.locator("#browser-form button[type=submit]").click()
                assert started.wait(2)
                page.locator('[data-app="youtube"]').tap()
                page.locator('[data-app="spotify"]').tap()
                release.set()
                expect(page.locator('[data-app="spotify"]')).to_have_attribute("aria-pressed", "true")
                assert bench.visits.count(YOUTUBE) == 1
                page.locator('[data-app="web"]').tap()
                expect(page.locator("#browser-url")).to_have_value(WEB + "slow")
                page.locator("#browser-back").tap()
                expect(page.locator("#browser-url")).to_have_value(WEB)
            finally:
                release.set()
                browser.close()
                server.shutdown()
                worker.join()
