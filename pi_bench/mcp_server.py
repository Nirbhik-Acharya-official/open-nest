"""MCP tools for the dedicated Home Assistant panel."""
import asyncio
import base64
import os
import platform
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import AudioContent, TextContent
from opennest.browser import browser_action
from playwright.async_api import Error, async_playwright
from playwright.async_api import TimeoutError as BrowserTimeout

from pi_bench.bench import DEBUG_PORT, PANEL_PORT, SIZES, panel_url, speaker_tone
from pi_bench.vm import GUEST, GUEST_STATUS, PI5_SSH_PORT, ssh_args
from pi_bench.vm import STATE as VM_STATE

mcp = FastMCP(
    "pi-test-bench",
    instructions="Operate the dedicated seven-inch panel. Start with bench_status. "
    "Use run_review for software checks. A browser check alone does not certify physical hardware.",
)
PANEL_LOCK = asyncio.Lock()
VM_GUEST = os.environ.get("PI_BENCH_VM_GUEST") == "1"
PANEL_TIMEOUT = 15000 if VM_GUEST else 4000
TARGETS = ("top-left", "top-right", "center", "bottom-left", "bottom-right")


def read_file(path):
    try:
        return Path(path).read_text().strip("\0\n")
    except OSError:
        return None


def hardware_target(cpuinfo: str) -> dict[str, Any]:
    match = re.search(r"^Revision[ \t]*:[ \t]*([0-9a-fA-F]{1,8})[ \t]*$", cpuinfo, re.MULTILINE)
    revision = match[1] if match else None
    status = "unverified"
    if revision:
        code = int(revision, 16)
        # The new-style Pi revision encodes board type in bits 4–11 and RAM in 20–22.
        if code & (1 << 23):
            model = (code >> 4) & 0xFF
            memory = (code >> 20) & 0x07
            status = "pass" if (model, memory) == (0x17, 3) else "mismatch"
    return {"expected": "Raspberry Pi 5 (2 GB)", "revision": revision, "status": status}


def host_info():
    release = platform.freedesktop_os_release() if Path("/etc/os-release").exists() else {}
    return {
        "os": release.get("PRETTY_NAME", platform.platform()),
        "os_id": release.get("ID"),
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "board": read_file("/proc/device-tree/model"),
        "firmware_version": read_file("/etc/rpi-issue"),
        "hardware_target": hardware_target(read_file("/proc/cpuinfo") or ""),
        "emulated": VM_GUEST,
    }


@asynccontextmanager
async def panel():
    port = int(os.environ.get("PI_BENCH_PORT", PANEL_PORT))
    debug_port = int(os.environ.get("PI_BENCH_DEBUG_PORT", DEBUG_PORT))
    async with PANEL_LOCK, async_playwright() as playwright:
        try:
            browser = await playwright.chromium.connect_over_cdp(
                f"http://127.0.0.1:{debug_port}", timeout=max(10000, PANEL_TIMEOUT)
            )
        except BrowserTimeout as error:
            raise RuntimeError("Chromium did not finish connecting before the timeout.") from error
        except Error as error:
            raise RuntimeError("Test browser unavailable. Start python -m pi_bench.bench on the test machine.") from error
        try:
            page = next(
                (page for context in browser.contexts for page in context.pages if page.url == panel_url(port)),
                None,
            )
            if page is None:
                raise RuntimeError("The test panel is missing from the dedicated Chromium window.")
            await page.wait_for_function("typeof window.piBench?.read === 'function'", timeout=PANEL_TIMEOUT)
            yield page
        finally:
            await browser.close()


async def read_panel(page):
    return await page.evaluate("window.piBench.read()")


async def send_touch(page, x, y):
    session = await page.context.new_cdp_session(page)
    try:
        await session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        await session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    finally:
        await session.detach()


async def tap_target(page, target):
    bounds = await page.locator(f"#{target}").bounding_box(timeout=PANEL_TIMEOUT)
    if bounds is None:
        raise RuntimeError(f"Touch target {target} is outside the usable panel.")
    await send_touch(page, bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2)


async def play(page):
    before = (await read_panel(page))["audioCompleted"]
    await page.locator("#play").click(timeout=PANEL_TIMEOUT)
    await page.wait_for_function(
        """previous => {
            const state = window.piBench.read();
            return state.playback === "error" || state.audioCompleted > previous;
        }""",
        arg=before,
        timeout=PANEL_TIMEOUT,
    )


@mcp.tool()
async def bench_status() -> dict[str, Any]:
    """Check for a Raspberry Pi 5 with 2 GB and read OS, display, touch and speaker state."""
    async with panel() as page:
        return {"host": host_info(), "panel": await read_panel(page)}


async def pi5_vm_status() -> dict[str, Any]:
    """Read OS, kernel, board and memory over SSH from the emulated Raspberry Pi 5."""
    process = await asyncio.create_subprocess_exec(
        "ssh", *ssh_args(), "-p", str(PI5_SSH_PORT), GUEST, GUEST_STATUS,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=25)
    except TimeoutError:
        process.kill()
        await process.wait()
        return {"reachable": False, "error": "The virtual Pi did not respond to SSH in 25 seconds."}
    if process.returncode:
        return {"reachable": False, "error": stderr.decode(errors="replace").strip()}
    return {"reachable": True, "guest": stdout.decode(errors="replace").strip()}


def pi5_boot_log() -> str:
    """Read the latest serial console output from the emulated Raspberry Pi 5."""
    try:
        with (VM_STATE / "pi5-console.log").open("rb") as log:
            log.seek(max(0, log.seek(0, os.SEEK_END) - 16000))
            output = log.read(16000).decode(errors="replace")
    except FileNotFoundError:
        return "The Pi 5 lab has not produced a serial log yet."
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)


if not VM_GUEST:
    mcp.add_tool(pi5_vm_status)
    mcp.add_tool(pi5_boot_log)


@mcp.tool()
async def view_screen() -> Image:
    """Capture the current seven-inch test panel as a PNG for visual inspection."""
    async with panel() as page:
        return Image(data=await page.locator("#bench").screenshot(timeout=PANEL_TIMEOUT), format="png")


@mcp.tool(structured_output=False)
async def shared_browser(
    action: Literal["open", "search", "switch", "back", "reopen", "inspect", "view", "click", "scroll", "play", "pause", "spotify_play", "youtube_play", "close"],
    url: str | None = None,
    query: str | None = None,
    x: int | None = None,
    y: int | None = None,
    delta: int | None = None,
    app: Literal["web", "youtube", "spotify"] | None = None,
) -> dict[str, Any] | list[TextContent | Image]:
    """Switch apps, search, go back, or target play/pause. Reopen moves Web to Chromium. Use view for a screenshot or inspect for clickable coordinates."""
    port = int(os.environ.get("PI_BENCH_PORT", PANEL_PORT))
    payload = {"action": action, "url": url, "x": x, "y": y, "delta": delta}
    if query is not None:
        payload["query"] = query
    if app is not None:
        payload["app"] = app
    result = await browser_action(port, payload)
    if "error" in result:
        raise ValueError(result["error"])
    if "image" in result:
        frame = Image(data=base64.b64decode(result["image"]), format="jpeg")
        return [TextContent(type="text", text=result["url"]), frame]
    return result


@mcp.tool()
async def tap_screen(x: int, y: int) -> dict[str, Any]:
    """Send a touch at panel-relative CSS pixel coordinates. Speaker mute is locally controlled."""
    async with panel() as page:
        bounds = await page.locator("#bench").bounding_box(timeout=PANEL_TIMEOUT)
        if bounds is None or not (0 <= x < bounds["width"] and 0 <= y < bounds["height"]):
            raise ValueError("Coordinates are outside the test panel.")
        point = [bounds["x"] + x, bounds["y"] + y]
        if await page.evaluate("([x, y]) => Boolean(document.elementFromPoint(x, y)?.closest('#mute'))", point):
            raise ValueError("Use the panel's speaker button to change mute.")
        await send_touch(page, *point)
        return await read_panel(page)


@mcp.tool()
async def play_speaker_test() -> dict[str, Any]:
    """Play the test tone using the panel's existing mute setting and report browser completion."""
    async with panel() as page:
        await play(page)
        return await read_panel(page)


@mcp.tool()
def listen_to_test_tone() -> AudioContent:
    """Return the exact WAV the panel plays for listening in MCP. This is the source, not microphone capture."""
    return AudioContent(type="audio", mimeType="audio/wav", data=base64.b64encode(speaker_tone()).decode("ascii"))


@mcp.tool()
async def run_review() -> dict[str, Any]:
    """Exercise five touch targets and audio playback, and review OS and display evidence."""
    async with panel() as page:
        start = await read_panel(page)
        checks = {}
        for target in TARGETS:
            await tap_target(page, target)
            hit = (await read_panel(page))["hits"].get(target, {})
            previous_count = start["hits"].get(target, {}).get("count", 0)
            checks[target] = hit.get("count", 0) == previous_count + 1 and hit.get("input") == "touch"
        await play(page)
        end = await read_panel(page)
        expected = SIZES[end["panel"]]
        if end["mode"] == "native":
            dimensions = tuple(round(end[key] * end["pixelRatio"]) for key in ("width", "height"))
        else:
            dimensions = (end["width"], end["height"])
        display_ok = dimensions == expected
        host = host_info()
        os_check = (
            "pass" if (host["board"] or "").startswith("Raspberry Pi")
            and (host["firmware_version"] or host["os_id"] == "raspbian") else "unverified"
        )
        speaker_ok = end["playback"] == "ended" and end["audioCompleted"] > start["audioCompleted"]
        return {
            "software_passed": all(checks.values()) and display_ok and speaker_ok,
            "host": host,
            "pi_os": os_check,
            "display": {"expected": expected, "observed": dimensions, "passed": display_ok},
            "touch_targets": checks,
            "browser_audio_completed": speaker_ok,
            "speaker_muted": end["muted"],
            "physical_touch_and_speaker": "manual verification required",
        }


if __name__ == "__main__":
    mcp.run(transport="stdio")
