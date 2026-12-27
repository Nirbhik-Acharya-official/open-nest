"""One touchscreen, with a web tab and two independently addressable media tabs."""

import asyncio
import logging
from base64 import b64encode
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field
from threading import Thread
from urllib.parse import urlsplit

from opennest.browser import COMMAND_TIMEOUT_SECONDS, browser_timeout
from playwright.async_api import Error, Page, async_playwright
from playwright.async_api import TimeoutError as BrowserTimeout

from pi_bench import obscura
from pi_bench.browser_frames import FrameStream
from pi_bench.browser_routes import (
    HOMES,
    allowed,
    app_for,
    requires_chromium,
    search_url,
)
from pi_bench.media import control_media, pause_if_playing, play_spotify, play_youtube

logger = logging.getLogger(__name__)

# Obscura 0.2.9 sometimes paints inline link text with a zero-sized hit box.
# Only repair those short, plain-text links. Batch reads before layout writes.
_PREPARE_WEB = """() => {
    const repair = [];
    const links = document.querySelectorAll('a[href]');
    for (let i = 0; i < Math.min(links.length, 200); i++) {
        const link = links[i];
        if (link.children.length || !link.textContent.trim() || link.textContent.length > 80) continue;
        if (!link.getClientRects().length && getComputedStyle(link).display === "inline" &&
                link.parentElement.getClientRects().length) repair.push(link);
    }
    for (const link of repair) link.style.display = "inline-block";
    // Many articles include an audio sample or video far below the fold.
    // Keep reading in Web unless a native player is the page or is in view.
    const players = document.querySelectorAll('video[controls], audio[controls]');
    if (!players.length) return false;
    if (!document.body?.innerText.trim()) return true;
    return [...players].some(el => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight &&
            r.right > 0 && r.left < innerWidth && getComputedStyle(el).visibility === 'visible';
    });
}"""

_INSPECT = """() => {
    const targets = [];
    for (const el of document.querySelectorAll('a[href], button, input, select, [role="button"]')) {
        const r = el.getBoundingClientRect();
        const left = Math.max(r.left, 0), right = Math.min(r.right, innerWidth);
        const top = Math.max(r.top, 0), bottom = Math.min(r.bottom, innerHeight);
        if (left >= right || top >= bottom) continue;
        const x = Math.floor((left + right) / 2), y = Math.floor((top + bottom) / 2);
        if (!el.contains(document.elementFromPoint(x, y))) continue;
        const label = el.getAttribute('aria-label') || el.innerText || el.placeholder || el.title || el.tagName;
        targets.push({label: label.trim().slice(0, 100), x, y});
        if (targets.length === 24) break;
    }
    return {title: document.title, text: (document.body?.innerText ?? "").trim().slice(0, 2400), targets};
}"""


@dataclass
class Tab:
    app: str
    engine: str
    page: Page
    pointer: list[int] | None = None
    preview: bytes | None = None
    web_history: list[str] = field(default_factory=list)


class SharedBrowser:
    def __init__(self, chromium, width, height, control_ports, *, obscura_path=None):
        self.chromium = chromium
        self.obscura_path = obscura_path
        self.width, self.height = width, height
        self.control_ports = set(control_ports) | {11434}
        self.frames = FrameStream(width, height)
        self.tabs: dict[str, Tab] = {}
        self.active: Tab | None = None
        self.last_player = None
        self.activity = 0
        self.generation = 0
        self.lock = asyncio.Lock()
        self.browsers = {}
        self.resources = AsyncExitStack()
        self.obscura_failed = False

    def __enter__(self):
        # Keep Playwright processing requests and screencast events between commands.
        self.loop = asyncio.new_event_loop()
        self.thread = Thread(target=self.loop.run_forever, name="shared-browser", daemon=True)
        self.thread.start()
        try:
            self.playwright = asyncio.run_coroutine_threadsafe(async_playwright().start(), self.loop).result()
            self.chromium = self.chromium or self.playwright.chromium.executable_path
            return self
        except BaseException:
            self._stop_loop()
            raise

    def _stop_loop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join()
        self.loop.close()

    def __exit__(self, *_):
        try:
            asyncio.run_coroutine_threadsafe(self._shutdown(), self.loop).result()
        finally:
            self._stop_loop()

    async def _shutdown(self):
        try:
            async with self.lock:
                await self._close()
        finally:
            await self.playwright.stop()

    async def _close(self):
        self.active = None
        self.last_player = None
        self.tabs.clear()
        self.browsers.clear()
        self.obscura_failed = False
        await self.frames.stop()
        await self.resources.aclose()

    async def _browser(self, engine):
        browser = self.browsers.get(engine)
        if browser and browser.is_connected():
            return browser
        async with AsyncExitStack() as setup:
            if engine == "obscura":
                port = await setup.enter_async_context(
                    obscura.serve(self.obscura_path, startup_timeout=browser_timeout(2))
                )
                self.control_ports.add(port)
                setup.callback(self.control_ports.discard, port)
                browser = await self.playwright.chromium.connect_over_cdp(
                    f"ws://127.0.0.1:{port}/devtools/browser", timeout=browser_timeout(2000),
                )
            else:
                browser = await self.playwright.chromium.launch(
                    executable_path=self.chromium, headless=True, ignore_default_args=["--mute-audio"],
                )
            setup.push_async_callback(browser.close)
            self.resources.push_async_callback(setup.pop_all().aclose)
            self.browsers[engine] = browser
            return browser

    async def _route(self, route):
        url = route.request.url
        if urlsplit(url).scheme in ("http", "https", "file", "ws", "wss") and not allowed(url, self.control_ports):
            await route.abort()
        else:
            await route.continue_()

    async def _websocket(self, ws):
        if allowed(ws.url, self.control_ports, websocket=True):
            ws.connect_to_server()
        else:
            await ws.close()

    async def _new_tab(self, app, engine):
        browser = await self._browser(engine)
        context = await browser.new_context(
            viewport={"width": self.width, "height": self.height},
            accept_downloads=False, service_workers="block",
        )
        try:
            await context.route("**/*", self._route)
            await context.route_web_socket("**/*", self._websocket)
            page = await context.new_page()
            page.set_default_timeout(browser_timeout(4000))
            tab = Tab(app, engine, page)
            page.on("popup", lambda popup: asyncio.create_task(self._popup(tab, popup)))
            page.on("framenavigated", lambda frame: self._navigated(tab, frame))
            page.on("crash", lambda *_: asyncio.create_task(self._discard(tab)))
            page.on("close", lambda *_: self._forget(tab))
            return tab
        except BaseException:
            with suppress(Error):
                await context.close()
            raise

    def _forget(self, tab):
        if self.tabs.get(tab.app) is tab:
            self.tabs.pop(tab.app)
        if self.active is tab:
            self.active = None
            self.frames.notify()

    async def _discard(self, tab):
        self._forget(tab)
        with suppress(Error, TimeoutError):
            async with asyncio.timeout(1):
                await tab.page.context.close()

    async def _popup(self, tab, popup):
        url = popup.url
        with suppress(Error):
            await popup.close()
        if allowed(url, self.control_ports):
            async with self.lock:
                if self.active is tab:
                    with suppress(Error, ValueError):
                        await self._open(url)

    def _navigated(self, tab, frame):
        if frame != tab.page.main_frame:
            return
        tab.preview = None
        if (tab.app == "web" and allowed(frame.url, self.control_ports)
                and app_for(frame.url) == "web" and tab.web_history[-1:] != [frame.url]):
            tab.web_history.append(frame.url)
            del tab.web_history[:-32]
        if tab is not self.active:
            return
        self.frames.notify()
        # Also cover JavaScript navigations and redirected search results.
        if allowed(frame.url, self.control_ports) and app_for(frame.url) not in ("web", tab.app):
            asyncio.create_task(self._handoff(tab, frame.url))

    async def _handoff(self, tab, url):
        async with self.lock:
            if self.active is tab and tab.page.url == url:
                with suppress(Error, ValueError):
                    await self._open(url)

    async def _pause_others(self, target):
        for other in tuple(self.tabs.values()):
            if other is not target and other.engine == "chromium":
                with suppress(Error):
                    await pause_if_playing(other.page)

    async def _focus(self, tab, *, restore=False):
        if self.active is tab:
            return
        if tab.app != "web":
            await self._pause_others(tab)
            self.last_player = tab.app
        # Some large documents take hundreds of milliseconds to render again.
        # Show their last frame immediately, until the live stream catches up.
        if self.active and self.active.engine == "obscura":
            self.active.preview = self.frames.pixels
        await self.frames.stop()
        self.active = tab
        self.generation += 1
        await self.frames.start(tab.page, tab.preview if restore else None)
        tab.preview = None

    async def _select(self, app, engine):
        tab = self.tabs.get(app)
        if tab is None or tab.engine != engine or tab.page.is_closed():
            old = tab
            tab = await self._new_tab(app, engine)
            if old and app == "web":
                tab.web_history = old.web_history.copy()
            self.tabs[app] = tab
            try:
                await self._focus(tab)
            finally:
                if old:
                    await self._discard(old)
        else:
            await self._focus(tab)
        return tab

    async def _open(self, url, *, chromium=False):
        if not allowed(url, self.control_ports):
            raise ValueError("Enter an HTTP or HTTPS address outside the bench control ports.")
        app = app_for(url)
        use_obscura = self.obscura_path and not (chromium or self.obscura_failed or requires_chromium(url))
        if use_obscura:
            try:
                async with asyncio.timeout(browser_timeout(6)):
                    tab = await self._select(app, "obscura")
                    tab.pointer = None
                    await tab.page.goto(url, wait_until="domcontentloaded", timeout=browser_timeout(4000))
                    destination = tab.page.url
                    if app_for(destination) == "web" and not await tab.page.evaluate(_PREPARE_WEB):
                        return tab
                    url = destination
            except (Error, OSError, TimeoutError, ValueError) as error:
                # Only retry explicit GET navigation. Never replay a click or form submission.
                browser = self.browsers.get("obscura")
                self.obscura_failed = not browser or not browser.is_connected()
                logger.warning("Obscura unavailable (%s), opening in Chromium.", type(error).__name__)
            else:
                return await self._open(url, chromium=True)
        tab = await self._select(app, "chromium")
        tab.pointer = None
        await tab.page.goto(url, wait_until="domcontentloaded", timeout=browser_timeout(8000))
        return tab

    async def _back(self, tab):
        # Obscura 0.2.9 can hang on Page.navigateToHistoryEntry. Keep only
        # addresses in memory for Web so Back also works across engine changes.
        if tab.app == "web":
            if len(tab.web_history) < 2:
                raise ValueError("No previous page in this app.")
            previous = tab.web_history[-2]
            current = tab.web_history.pop()
            try:
                return await self._open(previous)
            except BaseException:
                tab.web_history.append(current)
                raise
        # Chromium preserves the player site's own SPA navigation state.
        history = await self.frames.session.send("Page.getNavigationHistory")
        index = history["currentIndex"]
        if not index or not allowed(history["entries"][index - 1]["url"], self.control_ports):
            raise ValueError("No previous page in this app.")
        tab.pointer = None
        await tab.page.go_back(wait_until="domcontentloaded", timeout=browser_timeout(6000))
        return tab

    async def _click(self, tab, x, y):
        if type(x) is not int or type(y) is not int or not (0 <= x < self.width and 0 <= y < self.height):
            raise ValueError("Click coordinates are outside the browser viewport.")
        link = await tab.page.evaluate("""([x,y]) => {
            const a = document.elementFromPoint(x,y)?.closest('a[href]');
            return a && !a.hasAttribute('download') ? {url: a.href, blank: a.target === '_blank'} : null;
        }""", [x, y])
        if link and allowed(link["url"], self.control_ports):
            url = link["url"]
            if (app_for(url) != tab.app or link["blank"]
                    or (tab.engine == "obscura" and requires_chromium(url))):
                return await self._open(url)
        await tab.page.mouse.click(x, y)
        tab.pointer = [x, y]
        return tab

    async def _inspect(self, tab, *, search=False):
        page = tab.page
        info = {}
        if search and tab.app in ("youtube", "spotify"):
            # These sites send a mostly empty app shell at DOMContentLoaded.
            selector = ("ytd-video-renderer, ytd-reel-shelf-renderer, ytd-background-promo-renderer"
                        if tab.app == "youtube" else
                        'main a[href*="/track/"], main a[href*="/show/"], main a[href*="/artist/"], main a[href*="/playlist/"]')
            try:
                await page.locator(selector).first.wait_for(state="visible", timeout=browser_timeout(2300))
            except BrowserTimeout:
                info["loading"] = True
        try:
            info.update(await page.evaluate(_INSPECT))
        except Error as error:
            if "Execution context was destroyed" not in str(error):
                raise
            await page.wait_for_load_state("domcontentloaded")
            info.update(await page.evaluate(_INSPECT))
        return info

    async def _playback(self, action, app):
        tab = self.active
        # A local or fallback Chromium page may itself contain a working
        # player. Otherwise generic pause/resume still controls background audio.
        if (app is None and tab and tab.app == "web" and self.last_player
                and (tab.engine == "obscura" or not await tab.page.locator("video, audio").count())):
            app = self.last_player
        if app:
            tab = self.tabs.get(app)
            if not tab:
                name = {"web": "the browser", "youtube": "YouTube", "spotify": "Spotify"}[app]
                raise ValueError(f"Open {name} first.")
        if not tab:
            raise ValueError("Open a page first.")
        if action == "play":
            if tab.engine == "obscura" and await tab.page.locator("video, audio").count():
                tab = await self._open(tab.page.url, chromium=True)
            if tab.app == "web":
                await self._pause_others(tab)
            await self._focus(tab)
        return tab, await control_media(tab.page, action)

    def _state(self, tab):
        if tab is None:
            return {"active": False}
        state = {
            "active": True, "app": tab.app, "engine": tab.engine, "apps": list(self.tabs),
            "url": tab.page.url, "width": self.width, "height": self.height,
            "pointer": tab.pointer, "activity": self.activity, "generation": self.generation,
        }
        address = urlsplit(tab.page.url)
        if (address.hostname or "").endswith(".google.com") and address.path.startswith("/sorry/"):
            state["verification_required"] = True
        return state

    def call(self, arguments):
        try:
            return asyncio.run_coroutine_threadsafe(self._call(arguments), self.loop).result()
        except Error as error:
            detail = str(error).splitlines()
            raise ValueError(detail[0] if detail else "The browser is unavailable.") from error
        except TimeoutError:
            raise ValueError("The browser took too long to respond.") from None

    async def _call(self, arguments):
        if arguments.get("action") == "frame":
            after = arguments.get("after")
            await self.frames.refresh(after, arguments.get("wait", False))
            state = self._state(self.active)
            if self.active:
                state["frame"] = self.frames.number
                if str(self.frames.number) != after:
                    state["image"] = self.frames.pixels or b""
            return state
        async with asyncio.timeout(browser_timeout(COMMAND_TIMEOUT_SECONDS)), self.lock:
            result = await self._command(arguments)
            self.frames.notify()
            return result

    async def _command(self, args):
        action = args.get("action")
        app = args.get("app")
        if app is not None and app not in tuple(HOMES):
            raise ValueError("Choose web, YouTube or Spotify.")
        if action == "close":
            await self._close()
            return {"active": False}
        tab = self.active
        extra = {}
        if action in ("back", "click", "scroll") and args.get("generation", self.generation) != self.generation:
            raise ValueError("The page changed. Try again.")
        if action == "open":
            tab = await self._open(args.get("url"))
        elif action == "back":
            if tab is None:
                raise ValueError("Open a page first.")
            tab = await self._back(tab)
        elif action == "reopen":
            if not tab or tab.engine != "obscura":
                raise ValueError("Open a web page in Obscura first.")
            tab = await self._open(tab.page.url, chromium=True)
        elif action == "search":
            url = search_url(args.get("engine") or app or "web", args.get("query"))
            tab = self.tabs.get(app_for(url))
            if tab and tab.page.url == url:
                await self._focus(tab, restore=True)
            else:
                tab = await self._open(url)
        elif action == "switch":
            if app is None:
                raise ValueError("Choose web, YouTube or Spotify.")
            tab = self.tabs.get(app)
            if tab and app == "web" and app_for(tab.page.url) != "web":
                # A site redirected the Web tab to a player. Return to the
                # last web address, keeping the player in its Chromium tab.
                tab = await self._open(tab.web_history[-1] if tab.web_history else HOMES["web"])
            elif tab:
                await self._focus(tab, restore=True)
            else:
                tab = await self._open(HOMES[app])
        elif action in ("spotify_play", "youtube_play"):
            app = action.removesuffix("_play")
            query = args.get("query")
            if query is not None or app == "spotify":
                search_url(app, query)  # Validate before changing focus or interrupting audio.
            elif app not in self.tabs:
                raise ValueError("Search YouTube for a video first.")
            tab = await self._select(app, "chromium")
            tab.pointer = None
            extra = await (play_spotify(tab.page, query) if app == "spotify" else play_youtube(tab.page, query))
        elif action in ("play", "pause"):
            tab, extra = await self._playback(action, app)
        elif action not in ("inspect", "view", "click", "scroll"):
            raise ValueError("Unknown browser action.")
        elif tab is None:
            if action in ("inspect", "view"):
                return {"active": False}
            raise ValueError("Open a page first.")
        elif action == "view":
            jpeg = await tab.page.screenshot(type="jpeg", quality=70, timeout=browser_timeout(4000))
            extra["image"] = b64encode(jpeg).decode("ascii")
        elif action in ("click", "scroll"):
            if action == "click":
                tab = await self._click(tab, args.get("x"), args.get("y"))
            else:
                delta = args.get("delta")
                if type(delta) is not int or not -3000 <= delta <= 3000:
                    raise ValueError("Scroll by at most 3000 pixels at a time.")
                await tab.page.mouse.move(self.width // 2, self.height // 2)
                await tab.page.mouse.wheel(0, delta)

        if args.get("source") == "agent" and action not in ("inspect", "view"):
            self.activity += 1
        if action == "inspect" or (action in ("open", "back", "search", "click", "scroll") and args.get("source") != "panel"):
            extra.update(await self._inspect(tab, search=action == "search"))
        return {**self._state(tab), **extra}
