"""The panel and recorded voice path share the same model-free controls."""

import asyncio
import json
import sys
import wave
from contextlib import contextmanager
from io import BytesIO
from threading import Thread
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from opennest.speech import SpeechOutput

from opennest import browser, listen
from pi_bench import bench


@pytest.mark.parametrize("guest, expected", [("0", 26), ("1", 104)])
def test_voice_waits_for_the_bench_command_deadline(monkeypatch, guest, expected):
    monkeypatch.setenv("PI_BENCH_VM_GUEST", guest)
    assert browser.browser_timeout(browser.COMMAND_TIMEOUT_SECONDS) == expected
    deadlines = []

    def stalled(request, timeout):
        deadlines.append(timeout)
        raise TimeoutError("Timed out reading a panel response")

    monkeypatch.setattr(browser, "build_opener", lambda _: SimpleNamespace(open=stalled))
    for action in ("search", "youtube_play", "spotify_play"):
        result = asyncio.run(browser.browser_action(8765, {"action": action}))
        assert result == {"error": "The browser took too long to respond."}
    assert deadlines == [expected + 2] * 3


class PanelBrowser:
    def __init__(self):
        self.calls = []

    def call(self, args):
        self.calls.append(args)
        return {"active": True, "app": args.get("app", "web")}


@contextmanager
def serving():
    browser = PanelBrowser()
    handler = bench.make_handler("original", False, shared_browser=browser)
    with bench.PanelServer(("127.0.0.1", 0), handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port, browser.calls
        finally:
            server.shutdown()
            worker.join()


def panel_data(port, path, body=None, headers=None):
    url = bench.panel_url(port) + path
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=data, headers={"Content-Type": "application/json", **(headers or {})})
    with urlopen(request, timeout=3) as response:
        return json.load(response)


def test_keyboard_and_wake_prefixed_commands_use_the_same_direct_actions():
    with serving() as (port, calls):
        for command in ["Open Nest, open YouTube", "open YouTube"]:
            result = panel_data(port, "companion/command", {"text": command})
            assert result == {"reply": "YouTube is open."}
        assert calls == [{"action": "switch", "app": "youtube", "source": "voice"}] * 2
        states = panel_data(port, "companion/event?after=0")
        assert [e["state"] for e in states["events"]][:6] == [
            "waiting", "review", "running", "review", "waving", "jumping",
        ]
        assert "YouTube" not in json.dumps(states)
        assert "Try saying" in panel_data(port, "companion/command", {"text": "Something else"})["reply"]
        for text in ("", "Open Nest.", "x" * 501, None, []):
            with pytest.raises(HTTPError) as error:
                panel_data(port, "companion/command", {"text": text})
            assert error.value.code == 400
        assert len(calls) == 2


def test_mic_status_expires_and_no_audio_reaches_the_panel(monkeypatch):
    with serving() as (port, calls):
        now = [2.0]
        monkeypatch.setattr(bench, "monotonic", lambda: now[0])
        assert not panel_data(port, "companion/event")["microphoneActive"]
        panel_data(port, "companion/heartbeat", {})
        now[0] += 3
        state = panel_data(port, "companion/event")
        assert state == {"state": "idle", "sequence": 0, "microphoneActive": True}
        now[0] += 3
        assert not panel_data(port, "companion/event")["microphoneActive"]
        assert calls == []
        pulses = []

        class Decoder:
            def AcceptWaveform(self, data):
                return False

            def FinalResult(self):
                return '{"text":""}'

        listen.listen(Decoder(), iter([b"private audio"] * 20), heartbeat=pulses.append)
        assert pulses == [{}]


def test_panel_allows_only_its_local_hosts_and_matching_origin():
    with serving() as (port, calls):
        local = f"localhost:{port}"
        assert "state" in panel_data(port, "companion/event", headers={"Host": local})
        for headers in ({"Host": "example.org"}, {"Origin": "https://example.org"},
                        {"Host": local, "Origin": f"http://127.0.0.1:{port}"}):
            with pytest.raises(HTTPError) as error:
                panel_data(port, "companion/command", {"text": "Open Spotify"}, headers)
            assert error.value.code == 403
        assert not calls


def test_wav_listener_operates_the_panel_without_a_model_or_microphone(tmp_path, monkeypatch, capsys):
    class Decoder:
        def __init__(self, *args, **kwargs):
            pass

        def AcceptWaveform(self, data):
            return False

        def FinalResult(self):
            return '{"text":"open nest switch to spotify"}'

    vosk = SimpleNamespace(KaldiRecognizer=Decoder, Model=lambda **kwargs: object(), SetLogLevel=lambda _: None)
    monkeypatch.setitem(sys.modules, "vosk", vosk)
    wav = tmp_path / "test.wav"
    with wave.open(str(wav), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "uncompressed"))
        out.writeframes(bytes(1600))
    with serving() as (port, calls):
        monkeypatch.setattr(sys, "argv", [
            "opennest-listen", "--model", str(tmp_path), "--browser-port", str(port), "--wav", str(wav),
        ])
        assert listen.main() == 0
        assert "Spotify is open." in capsys.readouterr().out
        assert calls == [{"action": "switch", "app": "spotify", "source": "voice"}]
        assert not panel_data(port, "companion/event")["microphoneActive"]


def test_say_fallback_reads_the_reply_from_stdin_and_produces_a_wav(monkeypatch):
    recorded = []

    async def run(*args, data, **kwargs):
        recorded.append((args, data))
        with wave.open(args[-1], "wb") as out:
            out.setparams((1, 2, 22050, 0, "NONE", "uncompressed"))
            out.writeframes(bytes(4410))

    monkeypatch.setattr("opennest.speech.run_audio_command", run)
    output = SpeechOutput("default", player="afplay", use_say=True)
    for _ in range(2):
        audio = asyncio.run(output.synthesize("Video paused."))
        with wave.open(BytesIO(audio), "rb") as response:
            assert response.getnframes() == 2205
    assert len(recorded) == 1
    args, text = recorded[0]
    assert args[:3] == ("say", "-f", "-") and text == b"Video paused."
