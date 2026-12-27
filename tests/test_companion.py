import asyncio
import io
import json
import os
import subprocess
import sys
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from zipfile import ZipFile

import pytest
from opennest.companion import panel_reporter
from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

from pi_bench.bench import SIZES, WEB, PanelServer, make_handler
from pi_bench.companion import ROWS, import_zip
from pi_bench.companion_generation import KEY, Generation

SAMPLE = WEB / "assets" / "sample-pet"
PANEL_WIDTH, PANEL_HEIGHT = SIZES["original"]
PANEL_VIEWPORT = {"width": PANEL_WIDTH, "height": PANEL_HEIGHT}


def package(version=1, prefix="", pet_id="test-pet"):
    manifest = json.loads((SAMPLE / "pet.json").read_text())
    manifest["id"] = pet_id
    manifest["displayName"] = f"Pip v{version}"
    with Image.open(SAMPLE / "spritesheet.webp") as source:
        atlas = Image.new("RGBA", (1536, 1872 if version == 1 else 2288))
        atlas.paste(source, (0, 0))
        if version == 2:
            manifest["spriteVersionNumber"] = 2
            frame = source.crop((0, 0, 192, 208))
            for row in (9, 10):
                for col in range(8):
                    atlas.paste(frame, (col * 192, row * 208))
    sheet = io.BytesIO()
    atlas.save(sheet, "WEBP", lossless=True)
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr(prefix + "pet.json", json.dumps(manifest))
        archive.writestr(prefix + "spritesheet.webp", sheet.getvalue())
    return data.getvalue()


@pytest.mark.parametrize("prefix", ("../", "/root/", "pet/../", "pet\\", "C:/"))
def test_zip_rejects_unsafe_paths(prefix):
    with pytest.raises(ValueError, match="Unsafe path"):
        import_zip(package(prefix=prefix))


class FixtureModels:
    def __init__(self):
        self.reviews = []
        self.references = []

    def image(self, prompt, refs, size):
        self.references.append(len(refs))
        picture = Image.new("RGB", size, KEY)
        count = 1 if size == (512, 512) else size[0] // 160
        slot = size[0] // count
        draw = ImageDraw.Draw(picture)
        for frame in range(count):
            draw.ellipse((frame * slot + 32, 48, (frame + 1) * slot - 33, 208), fill="#83ca9a")
        return picture

    def review(self, base, strip, state, count):
        self.reviews.append(state)
        if self.reviews == ["idle"]:
            return "Fix clipping in the idle row."
        return ""


@contextmanager
def panel(generation=None):
    with PanelServer(("127.0.0.1", 0), make_handler("original", False, generation)) as server:
        runner = Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/", server.server_port
        finally:
            server.shutdown()
            runner.join()


def test_companion_panel():
    fixture = FixtureModels()
    capture = os.environ.get("OPENNEST_COMPANION_CAPTURE")
    with panel(Generation(fixture)) as (url, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PI_BENCH_CHROMIUM"))
        page = browser.new_page(viewport=PANEL_VIEWPORT)
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        page.goto(url)
        touch = page.get_by_role("region", name="Touchscreen")
        pet = touch.locator(".targets #companion-pet")
        settings = touch.get_by_role("button", name="Companion settings")
        demo = touch.get_by_role("button", name="Play demo")
        expect(pet).to_have_attribute("data-state", "idle")
        assert page.evaluate("[piBench.read().width, piBench.read().height]") == [PANEL_WIDTH, PANEL_HEIGHT]
        canvas = pet.locator("canvas")
        first = canvas.evaluate("(canvas) => canvas.toDataURL()")
        page.wait_for_function("first => document.querySelector('#companion-pet canvas').toDataURL() !== first", arg=first)
        if capture:
            page.locator("#bench").screenshot(path=str(Path(capture) / "companion-bench.png"), animations="disabled")

        settings.click()
        page.locator("#companion-zip").set_input_files(
            {"name": "malformed.zip", "mimeType": "application/zip", "buffer": package(prefix="../")}
        )
        expect(page.get_by_role("status")).to_have_text("Unsafe path in ZIP.")
        page.locator("#companion-folder").set_input_files(SAMPLE)
        expect(page.locator("#companion-name")).to_have_text("Pumpy")
        page.get_by_role("button", name="Use this pet").click()
        settings.click()
        page.locator("#companion-zip").set_input_files(
            {"name": "pip-v2.zip", "mimeType": "application/zip", "buffer": package(2, "pip/")}
        )
        expect(page.locator("#companion-name")).to_have_text("Pip v2")
        page.get_by_label("Preview animation").select_option("review")
        with page.expect_download() as download:
            page.get_by_role("button", name="Download ZIP").click()
        exported = import_zip(download.value.path().read_bytes())
        assert exported["manifest"]["spriteVersionNumber"] == 2
        assert len(exported["frames"]) == 11
        page.get_by_label("Screen corner").select_option("left")
        page.get_by_role("button", name="Use this pet").click()
        expect(page.get_by_role("dialog")).to_be_hidden()
        page.reload()
        expect(pet).to_have_attribute("data-state", "idle")
        expect(pet).to_have_accessible_name("Greet Pip v2")
        expect(touch.locator(".companion-track")).to_have_attribute("data-corner", "left")
        settings.click()
        expect(page.get_by_label("Screen corner")).to_have_value("left")
        page.get_by_role("button", name="Close").click()

        reporter = panel_reporter(port)
        with ThreadPoolExecutor(max_workers=1) as executor:
            for state in ("waiting", "review", "running", "waving", "jumping", "failed"):
                executor.submit(asyncio.run, reporter(state)).result()
                expect(pet).to_have_attribute("data-state", state)
        expect(pet).to_have_attribute("data-state", "idle", timeout=3000)
        subprocess.run(
            [sys.executable, "-m", "opennest", "--companion-port", str(port), "Open Nest, bench status"],
            check=True, capture_output=True, timeout=5,
        )
        expect(pet).to_have_attribute("data-state", "jumping")
        expect(pet).to_have_attribute("data-state", "idle")
        pet.click()
        expect(pet).to_have_attribute("data-state", "waving")
        expect(pet).to_have_attribute("data-state", "idle")

        page.evaluate("""
            window.seenStates = [];
            new MutationObserver(() => seenStates.push(document.querySelector('#companion-pet').dataset.state))
              .observe(document.querySelector('#companion-pet'), {attributes: true, attributeFilter: ['data-state']});
        """)
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        demo.click()
        expect(page.get_by_role("button", name="Stop demo")).to_be_visible()
        expect(demo).to_be_visible(timeout=17_000)
        assert set(page.evaluate("seenStates")) == {state for state, _ in ROWS}
        assert not [request for request in requests if "/companion/generate" in request]

        settings.click()
        page.get_by_text("Generate a pet", exact=True).click()
        reference = b64decode(exported["sheet"])
        page.locator("#generator-picture").set_input_files(
            {"name": "reference.webp", "mimeType": "image/webp", "buffer": reference}
        )
        page.get_by_role("button", name="Generate four looks").click()
        choice = page.get_by_role("button", name="Use look 2")
        expect(choice).to_be_visible()
        choice.click()
        expect(page.locator("#companion-name")).to_have_text("Custom companion", timeout=10_000)
        assert fixture.references[:4] == [1] * 4
        assert fixture.references[4:] == [2] * 10
        assert fixture.reviews == ["idle", *[state for state, _ in ROWS]]
        if capture:
            page.locator("#companion-dialog").screenshot(path=str(Path(capture) / "companion-settings.png"))
        page.get_by_role("button", name="Use this pet").click()
        assert not errors


def test_uploaded_codex_pet():
    path = os.environ.get("OPENNEST_TEST_CODEX_PET")
    if not path:
        pytest.skip("Set OPENNEST_TEST_CODEX_PET to a real Codex package.")
    manifest = import_zip(Path(path).read_bytes())["manifest"]
    with panel() as (url, _), sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PI_BENCH_CHROMIUM"))
        page = browser.new_page(viewport=PANEL_VIEWPORT, has_touch=True)
        page.goto(url)
        assert page.evaluate("[piBench.read().width, piBench.read().height]") == [PANEL_WIDTH, PANEL_HEIGHT]
        touch = page.get_by_role("region", name="Touchscreen")
        touch.get_by_role("button", name="Companion settings").click()
        page.locator("#companion-zip").set_input_files(path)
        expect(page.locator("#companion-name")).to_have_text(manifest["displayName"])
        page.get_by_role("button", name="Use this pet").click()
        expect(page.get_by_role("dialog")).to_be_hidden()
        page.reload()
        pet = touch.locator(".targets").get_by_role("button", name="Greet " + manifest["displayName"])
        expect(pet).to_have_attribute("data-state", "idle")
        track = touch.locator(".companion-track")
        bounded = manifest["id"] == "pumpy"
        expect(track).to_have_attribute("data-motion", "bounded" if bounded else "corners")
        home = pet.bounding_box()
        if bounded:
            bounds = touch.locator(".companion-zone").bounding_box()
            area = touch.locator(".targets").bounding_box()
            assert area["x"] + area["width"] - (bounds["x"] + bounds["width"]) < 12
            assert area["y"] + area["height"] - (bounds["y"] + bounds["height"]) < 12
            assert home["x"] + home["width"] == bounds["x"] + bounds["width"]
            assert home["y"] + home["height"] == bounds["y"] + bounds["height"]
            touch.get_by_role("button", name="Companion settings").click()
            expect(page.get_by_label("Screen corner")).to_be_hidden()
            page.get_by_role("button", name="Close").click()
        pet.tap()
        expect(pet).to_have_attribute("data-state", "waving")
        expect(pet).to_have_attribute("data-state", "idle")
        capture = os.environ.get("OPENNEST_COMPANION_CAPTURE")
        if capture:
            touch.screenshot(path=str(Path(capture) / "codex-pet-touchscreen.png"))
        demo = touch.get_by_role("button", name="Play demo")
        page.evaluate("""
            window.demoStates = new Set();
            window.demoRequests = [];
            window.demoMotion = {left: 0, up: 0, escaped: false};
            const pet = document.querySelector('#companion-pet');
            const zone = document.querySelector('.companion-zone');
            const demo = document.querySelector('#companion-demo');
            const home = pet.getBoundingClientRect();
            const originalFetch = window.fetch;
            window.fetch = (...args) => {
              if (demo.getAttribute('aria-pressed') === 'true') demoRequests.push(args[0]);
              return originalFetch(...args);
            };
            new MutationObserver(() => demoStates.add(pet.dataset.state))
              .observe(pet, {attributes: true, attributeFilter: ['data-state']});
            const measure = () => {
              if (demo.getAttribute('aria-pressed') === 'true' && zone.parentElement.dataset.motion === 'bounded') {
                const rect = pet.getBoundingClientRect();
                const bounds = zone.getBoundingClientRect();
                const radius = Number.parseFloat(getComputedStyle(zone).clipPath.slice(7));
                const farthest = Math.hypot(bounds.right - rect.left, bounds.bottom - rect.top);
                demoMotion.left = Math.max(demoMotion.left, home.left - rect.left);
                demoMotion.up = Math.max(demoMotion.up, home.top - rect.top);
                demoMotion.escaped ||= !Number.isFinite(radius) || farthest > radius + 0.5 ||
                  rect.right > bounds.right + 0.5 || rect.bottom > bounds.bottom + 0.5;
              }
              requestAnimationFrame(measure);
            };
            requestAnimationFrame(measure);
        """)
        demo.click()
        expect(demo).to_be_visible(timeout=17_000)
        assert set(page.evaluate("[...demoStates]")) == {state for state, _ in ROWS}
        assert page.evaluate("demoRequests") == []
        if bounded:
            motion = page.evaluate("demoMotion")
            assert motion["left"] > 20 and motion["up"] > 10
            assert not motion["escaped"]
        assert pet.bounding_box() == home
        assert page.evaluate("Object.keys(window.piBench.read().hits)") == []
        for name in ("Top left", "Top right", "Center", "Bottom left", "Bottom right"):
            touch.get_by_role("button", name=name, exact=True).tap()
        expect(touch.locator("#touch-count")).to_have_text("5 / 5")
