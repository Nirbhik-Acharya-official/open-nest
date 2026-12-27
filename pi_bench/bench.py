"""Start the test panel and its dedicated Chromium session."""
import argparse
import asyncio
import io
import json
import math
import os
import signal
import subprocess
import sys
import wave
from array import array
from base64 import b64decode
from collections import deque
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from opennest.browser import BrowserCommands, browser_tool
from opennest.companion import panel_reporter
from opennest.console import WAKE_WORD, console_assistant
from opennest.spotify import spotify_tool

from pi_bench import obscura
from pi_bench.companion import (
    MAX_BODY,
    MAX_IMAGE,
    MAX_MANIFEST,
    ROWS,
    decode_upload,
    encoded,
    import_pet,
    import_zip,
    validate_pet,
)
from pi_bench.shared_browser import SharedBrowser

WEB = Path(__file__).with_name("web")
PANEL_PORT = 8765
DEBUG_PORT = 9223
SIZES = {"original": (1024, 600), "display-2": (1280, 720), "portrait": (720, 1280)}


class PanelServer(ThreadingHTTPServer):
    # The initial scripts, styles and polls can exceed the default five
    # queued connections when the browser opens them all at once.
    request_queue_size = 64


def panel_url(port=PANEL_PORT):
    return f"http://127.0.0.1:{port}/"


async def try_command(port, text):
    """Exercise the listener's direct tools without starting a mic or using an LLM."""
    if not isinstance(text, str) or not text.strip() or len(text) > 500:
        raise ValueError("Enter a command of up to 500 characters.")
    transcript = WAKE_WORD.sub(b"", text.strip().encode(), count=1).decode().strip()
    if not transcript or transcript.casefold().rstrip(".!?") in ("stop", "cancel", "quiet", "shut up"):
        raise ValueError("Enter a browser command, such as Open YouTube.")
    report = panel_reporter(port)
    assistant = console_assistant(
        BrowserCommands(), {"browser": browser_tool(port), "spotify": spotify_tool(port)}, on_state=report,
    )
    await report("waiting")
    result = await assistant.run_transcript(transcript)
    return {"reply": result.text if result else "No command to run."}


@lru_cache
def speaker_tone():
    rate = 16000
    samples = array("h")
    for frequency in (440, 554, 659):
        for index in range(3200):
            time = index / rate
            envelope = min(1, time / 0.02, (0.2 - time) / 0.04)
            samples.append(round(3600 * envelope * math.sin(2 * math.pi * frequency * time)))
        samples.extend([0] * 640)
    if sys.byteorder != "little":
        samples.byteswap()
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        writer.writeframes(samples.tobytes())
    return output.getvalue()


def make_handler(panel, native, generation=None, show_companion=True, shared_browser=None, startup_pet=None):
    width, height = SIZES[panel]
    routes = {
        "/": ("text/html; charset=utf-8", (WEB / "index.html").read_text().replace(
            "__PANEL_CONFIG__", f'data-panel="{panel}" data-mode="{"native" if native else "virtual"}" '
            f'data-browser="{str(shared_browser is not None).lower()}" '
            f'data-show-companion="{str(show_companion).lower()}" '
            f'style="--panel-width:{width}px;--panel-height:{height}px"'
        ).encode()),
        "/style.css": ("text/css; charset=utf-8", (WEB / "style.css").read_bytes()),
        "/browser.js": ("text/javascript; charset=utf-8", (WEB / "browser.js").read_bytes()),
        "/panel.js": ("text/javascript; charset=utf-8", (WEB / "panel.js").read_bytes()),
        "/companion.js": ("text/javascript; charset=utf-8", (WEB / "companion.js").read_bytes()),
        "/companion.css": ("text/css; charset=utf-8", (WEB / "companion.css").read_bytes()),
        "/assets/opennest-logo.png": ("image/png", (WEB / "assets" / "opennest-logo.png").read_bytes()),
        "/tone.wav": ("audio/wav", speaker_tone()),
    }
    sample_dir = WEB / "assets" / "sample-pet"
    config = {"sample": import_pet({path.name: path.read_bytes() for path in sample_dir.iterdir() if path.is_file()}),
              "rows": ROWS, "generation": generation is not None, "startupPet": startup_pet}
    event = {"sequence": 0, "state": "idle"}
    last_heartbeat = None
    recent_events = deque(maxlen=40)
    event_lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        # Reuse loopback connections instead of making a socket and thread
        # for every video frame. Send small frames without a delayed write.
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True
        timeout = 15

        def handle(self):
            # A panel reload can close a keep-alive socket during a long poll.
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def allowed_host(self):
            port = self.server.server_port
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self.send_error(403)
                return False
            return True

        def respond(self, mime, data, status=200, *, headers=()):
            self.send_response(status)
            if status >= 400:
                self.send_header("Connection", "close")
            if status != 204:
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            if data and status != 204:
                self.wfile.write(data)

        def send_json(self, value, status=200):
            self.respond("application/json", json.dumps(value).encode(), status)

        def do_GET(self):
            if not self.allowed_host():
                return
            if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Length", "0") != "0":
                self.send_error(400)
                return
            path = urlsplit(self.path).path
            if path == "/companion/config":
                self.send_json(config)
            elif path == "/companion/event":
                after = parse_qs(urlsplit(self.path).query).get("after", [])
                with event_lock:
                    current = event.copy()
                    current["microphoneActive"] = last_heartbeat is not None and monotonic() - last_heartbeat < 6
                    if after and after[0].isascii() and after[0].isdigit() and len(after[0]) < 16:
                        sequence = int(after[0])
                        current["events"] = [
                            item for item in recent_events if sequence < item["sequence"]
                        ]
                self.send_json(current)
            elif path == "/browser/frame" and shared_browser is not None:
                query = parse_qs(urlsplit(self.path).query)
                after = query.get("after", [""])[0]
                try:
                    state = shared_browser.call({"action": "frame", "after": after, "wait": query.get("wait") == ["1"]})
                except ValueError as error:
                    self.send_json({"error": str(error)}, 400)
                    return
                pixels = state.pop("image", b"")
                self.respond("image/jpeg", pixels, 200 if pixels else 204,
                             headers=(("X-Browser-State", json.dumps(state)),))
            elif path.startswith("/companion/generation/") and generation:
                job = generation.get(path.rsplit("/", 1)[-1])
                self.send_json(job or {"error": "Generation session expired."}, 200 if job else 404)
            elif path in routes:
                self.respond(*routes[path])
            else:
                self.send_error(404)

        def do_POST(self):
            nonlocal last_heartbeat
            if not self.allowed_host():
                return
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                self.send_error(400)
                return
            origin = self.headers.get("Origin")
            if origin is not None and origin != f"http://{self.headers['Host']}":
                self.send_json({"error": "Only local panel requests are accepted."}, 403)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json({"error": "Expected application/json."}, 415)
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= MAX_BODY:
                    self.send_json({"error": "Request exceeds the upload size limit or is empty."}, 413)
                    return
                self.connection.settimeout(15)
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise TypeError("Expected a JSON object.")
                if self.path == "/browser/action" and shared_browser is not None:
                    if body.get("action") == "frame":
                        raise ValueError("Use the browser frame endpoint.")
                    result = shared_browser.call(body)
                elif self.path == "/companion/command" and shared_browser is not None:
                    result = asyncio.run(try_command(self.server.server_port, body.get("text")))
                elif self.path == "/companion/heartbeat":
                    with event_lock:
                        last_heartbeat = monotonic()
                    result = {}
                elif self.path == "/companion/import":
                    if "zip" in body:
                        result = import_zip(decode_upload(body["zip"], MAX_IMAGE))
                    else:
                        files = body.get("files")
                        if not isinstance(files, dict) or set(files) not in (
                            {"pet.json", "spritesheet.png"}, {"pet.json", "spritesheet.webp"},
                        ):
                            raise ValueError("Select pet.json and one spritesheet.")
                        result = import_pet({
                            key: decode_upload(data, MAX_MANIFEST if key == "pet.json" else MAX_IMAGE)
                            for key, data in files.items()
                        })
                elif self.path == "/companion/export":
                    pet = validate_pet(body.get("manifest"), decode_upload(body.get("sheet"), MAX_IMAGE))
                    output = io.BytesIO()
                    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
                        archive.writestr("pet.json", json.dumps(pet["manifest"], indent=2))
                        archive.writestr("spritesheet.webp", b64decode(pet["sheet"]))
                    result = {"zip": encoded(output.getvalue())}
                elif self.path == "/companion/event":
                    state = body.get("state")
                    if state not in tuple(name for name, _ in ROWS):
                        raise ValueError("Unknown companion state.")
                    with event_lock:
                        event.update(sequence=event["sequence"] + 1, state=state)
                        recent_events.append(event.copy())
                    result = {}
                elif self.path == "/companion/generate/candidates" and generation:
                    result = {"id": generation.start(body)}
                elif self.path == "/companion/generate/sheet" and generation:
                    generation.finish(body.get("id"), body.get("index"))
                    result = {}
                else:
                    self.send_json({"error": "Panel action is unavailable."}, 404)
                    return
                self.send_json(result)
            except (ValueError, RecursionError, TimeoutError, TypeError) as error:
                self.send_json({"error": "Invalid companion data." if isinstance(error, RecursionError) else str(error)}, 400)

        def log_message(self, *_):
            pass

    return Handler


def main():
    # Service restarts should clean up the child browsers, just like Ctrl+C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel", choices=SIZES, default="original")
    parser.add_argument("--native", action="store_true", help="Fill the physical display in kiosk mode")
    parser.add_argument("--show-companion", action="store_true", help="Show the sample companion on the bench")
    parser.add_argument("--companion-package", type=Path, help="Show a companion from a Codex pet ZIP")
    parser.add_argument("--chromium", help="Use a system Chromium executable")
    engines = parser.add_mutually_exclusive_group()
    engines.add_argument("--obscura", type=Path, help="Use this Obscura executable for general web pages")
    engines.add_argument("--no-obscura", action="store_true", help="Use Chromium for all pages")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--port", type=int, default=PANEL_PORT)
    parser.add_argument("--debug-port", type=int, default=DEBUG_PORT)
    parser.add_argument("--companion-model", type=Path, help="Local FLUX.2 klein model directory for pet generation")
    parser.add_argument("--profile", type=Path, default=Path.home() / ".local/state/pi-test-bench/chromium")
    args = parser.parse_args()
    if args.native and args.headless:
        parser.error("--native requires a desktop session")
    startup_pet = None
    if args.companion_package:
        try:
            with args.companion_package.open("rb") as package:
                raw = package.read(MAX_IMAGE + 1)
                if len(raw) > MAX_IMAGE:
                    raise ValueError(f"Companion package exceeds the {MAX_IMAGE} byte limit.")
                startup_pet = import_zip(raw)
        except (OSError, TypeError, ValueError) as error:
            parser.error(f"Cannot load companion package: {error}")
    width, height = SIZES[args.panel]
    profile = args.profile.expanduser().resolve()
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    generation = None
    if args.companion_model:
        from pi_bench.companion_generation import Generation, LocalModels

        if not args.companion_model.is_dir():
            parser.error("--companion-model must point to downloaded local weights.")
        generation = Generation(LocalModels(args.companion_model))
    executable = None if args.no_obscura else args.obscura or obscura.find_executable()
    with SharedBrowser(args.chromium, width, height, {args.port, args.debug_port}, obscura_path=executable) as shared_browser:
        chromium = shared_browser.chromium
        if not (Path(chromium).is_file() and os.access(chromium, os.X_OK)):
            parser.error("Chromium unavailable. Run uv run playwright install chromium or supply --chromium.")
        handler = make_handler(
            args.panel, args.native, generation, args.show_companion or startup_pet is not None,
            shared_browser, startup_pet,
        )
        with PanelServer(("127.0.0.1", args.port), handler) as server:
            share_panel(args, server, chromium, profile, width, height)


def share_panel(args, server, chromium, profile, width, height):
    url = panel_url(args.port)
    flags = [
        f"--user-data-dir={profile}",
        "--remote-debugging-address=127.0.0.1",
        f"--remote-debugging-port={args.debug_port}",
        "--no-first-run", "--no-default-browser-check", "--disable-extensions",
        f"--app={url}",
    ]
    if args.native:
        flags.append("--kiosk")
    else:
        # Chromium measures its outer window. On a cold profile headless
        # builds can reserve an extra toolbar above the viewport. The virtual
        # panel itself is capped at the requested CSS dimensions.
        extra_height = 190 if args.headless else 110
        flags += [f"--window-size={width + 100},{height + extra_height}", "--force-device-scale-factor=1"]
    if args.headless:
        flags.extend(("--headless", "--disable-gpu"))
    http = Thread(target=server.serve_forever, daemon=True)
    http.start()
    try:
        print(f"Pi test bench at {url}", flush=True)
        with subprocess.Popen([chromium, *flags]) as browser:
            try:
                exit_code = browser.wait()
            except KeyboardInterrupt:
                browser.terminate()
                return
            if exit_code:
                raise SystemExit(exit_code)
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
