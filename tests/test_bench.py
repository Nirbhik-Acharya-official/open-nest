import asyncio
import base64
import io
import json
import os
import signal
import socket
import subprocess
import sys
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from playwright.async_api import async_playwright
from playwright.sync_api import sync_playwright

from pi_bench.mcp_server import hardware_target


@pytest.mark.parametrize(("revision", "status"), [
    ("b04170", "pass"),
    ("b04171", "pass"),
    ("a04171", "mismatch"),
    ("c04171", "mismatch"),
    ("d04171", "mismatch"),
    ("e04171", "mismatch"),
    ("b03115", "mismatch"),
    ("0002", "unverified"),
    ("unknown", "unverified"),
    (None, "unverified"),
])
def test_raspberry_pi_5_2gb_hardware_target(revision, status):
    cpuinfo = f"Revision\t: {revision}\n" if revision else ""
    assert hardware_target(cpuinfo)["status"] == status


def free_ports():
    with socket.socket() as first, socket.socket() as second:
        for connection in (first, second):
            connection.bind(("127.0.0.1", 0))
        return first.getsockname()[1], second.getsockname()[1]


@pytest.mark.parametrize("panel", ["original", "display-2", "portrait"])
def test_mcp_operates_the_panel(tmp_path, panel):
    chromium = os.environ.get("PI_BENCH_CHROMIUM")
    if chromium is None:
        with sync_playwright() as playwright:
            chromium = playwright.chromium.executable_path
    if not Path(chromium).is_file():
        pytest.fail("Install Chromium or set PI_BENCH_CHROMIUM to its executable")
    port, debug_port = free_ports()
    environment = {**os.environ, "PI_BENCH_PORT": str(port), "PI_BENCH_DEBUG_PORT": str(debug_port)}
    companion = []
    if panel == "original":
        package = os.environ.get("OPENNEST_TEST_CODEX_PET")
        companion = ["--companion-package", package] if package else ["--show-companion"]
    with (tmp_path / "bench.log").open("w+") as log:
        browser = subprocess.Popen(
            [sys.executable, "-m", "pi_bench.bench", "--headless", "--profile", str(tmp_path / "profile"),
             "--port", str(port), "--debug-port", str(debug_port), "--panel", panel, "--chromium", chromium,
             *companion],
            stdout=log,
            stderr=log,
        )
        try:
            deadline = monotonic() + 60
            while monotonic() < deadline and browser.poll() is None:
                try:
                    with urlopen(f"http://127.0.0.1:{debug_port}/json/list", timeout=1) as response:
                        if f"http://127.0.0.1:{port}/".encode() in response.read():
                            break
                except (URLError, TimeoutError):
                    pass
                sleep(0.1)
            else:
                log.seek(0)
                pytest.fail(log.read())
            asyncio.run(exercise_mcp(environment, port, debug_port if panel == "original" else None))
        finally:
            browser.send_signal(signal.SIGINT)
            browser.wait(timeout=10)


def fetch_tone(port):
    with urlopen(f"http://127.0.0.1:{port}/tone.wav", timeout=5) as response:
        return response.read()


async def exercise_mcp(environment, port, browser_debug_port):
    config = StdioServerParameters(command=sys.executable, args=["-m", "pi_bench.mcp_server"], env=environment)
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        if browser_debug_port is not None:
            await exercise_shared_browser(session, port, browser_debug_port)
        status = await session.call_tool("bench_status")
        assert not status.isError, status.content
        assert status.structuredContent["panel"]["muted"]
        review = await session.call_tool("run_review")
        assert not review.isError, review.content
        assert review.structuredContent["software_passed"], review.structuredContent
        assert review.structuredContent["host"]["hardware_target"]["expected"] == "Raspberry Pi 5 (2 GB)"
        screenshot = await session.call_tool("view_screen")
        assert not screenshot.isError, screenshot.content
        assert base64.b64decode(screenshot.content[0].data).startswith(b"\x89PNG")
        tone = await session.call_tool("listen_to_test_tone")
        assert not tone.isError, tone.content
        assert tone.content[0].mimeType == "audio/wav"
        samples = base64.b64decode(tone.content[0].data)
        assert samples == await asyncio.to_thread(fetch_tone, port)
        with wave.open(io.BytesIO(samples)) as wav:
            assert wav.getnframes() == 11520
        tap = await session.call_tool("tap_screen", {"x": status.structuredContent["panel"]["width"] // 2, "y": 5})
        assert not tap.isError, tap.content
        assert tap.structuredContent["muted"]
        invalid = await session.call_tool("tap_screen", {"x": -1, "y": 0})
        assert invalid.isError


async def exercise_shared_browser(session, port, debug_port):
    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"""
                <title>Shared browser fixture</title>
                <button onclick="this.textContent = 'Clicked'">Click me</button>
            """)

        def log_message(self, *_):
            pass

    def tool_data(result):
        assert not result.isError, result.content
        return json.loads(result.content[0].text)

    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as site:
        worker = Thread(target=site.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{site.server_port}/"
            opened = tool_data(await session.call_tool("shared_browser", {"action": "open", "url": url}))
            assert opened["title"] == "Shared browser fixture"
            target = opened["targets"][0]
            assert target["label"] == "Click me"
            frame = await session.call_tool("shared_browser", {"action": "view"})
            assert not frame.isError, frame.content
            assert frame.content[1].mimeType == "image/jpeg"
            point = {"x": target["x"], "y": target["y"]}
            clicked = tool_data(await session.call_tool("shared_browser", {"action": "click", **point}))
            assert clicked["text"] == "Clicked"

            async with async_playwright() as playwright:
                browser = await playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{debug_port}")
                try:
                    panel = next(page for page in browser.contexts[0].pages if page.url == f"http://127.0.0.1:{port}/")
                    image = panel.locator("#browser-image[src]")
                    await image.wait_for()
                    await image.evaluate("image => image.decode()")
                    await panel.locator("#shared-browser #companion-pet").wait_for()
                    await panel.locator("#browser-pointer").wait_for()
                    await panel.locator("#browser-url").fill(url)
                    await panel.locator("#browser-form button[type=submit]").click()
                    await panel.locator("#browser-pointer").wait_for(state="hidden")
                    image = panel.locator("#browser-image")
                    bounds = await image.bounding_box()
                    await image.click(position={
                        "x": target["x"] * bounds["width"] / opened["width"],
                        "y": target["y"] * bounds["height"] / opened["height"],
                    })
                    await panel.locator("#browser-pointer").wait_for()
                    inspected = tool_data(await session.call_tool("shared_browser", {"action": "inspect"}))
                    assert inspected["text"] == "Clicked"
                    await panel.locator("#browser-close").click()
                    await panel.locator("#shared-browser").wait_for(state="hidden")
                    assert not tool_data(await session.call_tool("shared_browser", {"action": "inspect"}))["active"]
                finally:
                    await browser.close()
        finally:
            site.shutdown()
            worker.join()
