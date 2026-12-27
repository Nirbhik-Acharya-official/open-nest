"""Stream just the foreground tab. Slow clients pick up the newest JPEG."""

import asyncio
from base64 import b64decode
from contextlib import suppress

from playwright.async_api import Error


class FrameStream:
    def __init__(self, width, height):
        self.size = {"maxWidth": width, "maxHeight": height}
        self.number = 0
        self.pixels = None
        self.session = None
        self.casting = False
        self.changed = asyncio.Event()
        self._capture_lock = asyncio.Lock()

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()

    def _store(self, pixels):
        if pixels != self.pixels:
            self.pixels = pixels
            self.number += 1
            self.notify()

    async def stop(self):
        session, self.session = self.session, None
        self.pixels = None
        self.notify()
        if session is None:
            return
        casting = self.casting
        self.casting = False
        # Bound the wait when switching away from an unresponsive browser.
        with suppress(Error, TimeoutError):
            async with asyncio.timeout(0.7):
                if casting:
                    with suppress(Error):
                        await session.send("Page.stopScreencast")
                await session.detach()

    async def start(self, page, preview=None):
        if preview is not None:
            self._store(preview)
        session = await page.context.new_cdp_session(page)
        self.session = session

        async def on_frame(event):
            if self.session is not session:
                return
            try:
                self._store(b64decode(event["data"]))
            finally:
                with suppress(Error):
                    await session.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})

        session.on("Page.screencastFrame", on_frame)
        # The panel can be long-polling while the first CDP command is in flight.
        # Starting a still capture during that navigation can stall Chromium.
        self.casting = True
        try:
            await session.send("Page.startScreencast", {
                "format": "jpeg", "quality": 68, "everyNthFrame": 1, **self.size,
            })
        except Error:
            # Some CDP builds support still captures only.
            self.casting = False
        self.notify()

    async def refresh(self, after, wait):
        """Long poll without tying up navigation, audio requests or mouse input."""
        unchanged = self.pixels is None or str(self.number) == after
        if wait and unchanged and (self.session is None or self.casting):
            with suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), 0.7)
        if self.session is None or (self.casting and self.pixels is not None):
            return
        if self.casting:
            try:
                await asyncio.wait_for(self.changed.wait(), 0.15)
                return
            except TimeoutError:
                pass
        async with self._capture_lock:
            session = self.session
            if session is None or (self.casting and self.pixels is not None):
                return
            try:
                async with asyncio.timeout(0.6):
                    capture = await session.send("Page.captureScreenshot", {
                        "format": "jpeg", "quality": 64, "optimizeForSpeed": True,
                    })
            except TimeoutError:
                return
            except Error:
                if session is self.session:
                    raise
                return
            if session is self.session and (not self.casting or self.pixels is None):
                self._store(b64decode(capture["data"]))
