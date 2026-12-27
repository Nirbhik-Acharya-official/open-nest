import json
import wave
from io import BytesIO
from pathlib import Path

import opennest.openrouter
import opennest.speech
import pytest
from opennest.console import console_assistant
from opennest.listen import listen


class Recognizer:
    def AcceptWaveform(self, audio):
        self.text = audio.decode()
        return True

    def Result(self):
        return json.dumps({"text": self.text})

    def FinalResult(self):
        return json.dumps({"text": ""})


@pytest.mark.parametrize("speak", [False, True])
def test_only_wake_gated_transcript_reaches_openrouter(monkeypatch, capsys, speak):
    requests = []
    playback = []
    wav = BytesIO()
    with wave.open(wav, "wb") as source:
        source.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        source.writeframes(bytes(2 * 16000 * 32))
    audio = wav.getvalue()

    class Connection:
        def __init__(self, host, timeout):
            assert host == "openrouter.ai"

        def request(self, method, path, body, headers):
            assert method == "POST"
            assert path == "/api/v1/chat/completions"
            assert headers["Authorization"] == "Bearer test-key"
            requests.append(json.loads(body))

        def getresponse(self):
            response = BytesIO(b'{"choices":[{"message":{"content":"Four."}}]}')
            response.status = 200
            return response

        def close(self):
            pass

    monkeypatch.setattr(opennest.openrouter, "HTTPSConnection", Connection)

    async def audio_command(*args, data, timeout=30):
        if args[0] == "espeak-ng":
            assert data == b"Four."
            Path(args[-1]).write_bytes(audio)
        else:
            playback.append((args, data, timeout))

    monkeypatch.setattr(opennest.speech, "run_audio_command", audio_command)
    speech = opennest.speech.SpeechOutput("test-speaker") if speak else None
    assistant = console_assistant(opennest.openrouter.OpenRouterModel("test-key"), {}, speech=speech)
    listen(Recognizer(), iter([b"background conversation", b"Open Nest what is two plus two"]), assistant)
    assert len(requests) == 1
    assert requests[0]["model"] == "openrouter/free"
    assert requests[0]["messages"][-1] == {"role": "user", "content": "what is two plus two"}
    assert capsys.readouterr().out.splitlines() == [
        "Wake word detected: Open Nest",
        "Command heard: what is two plus two",
        "Four.",
    ]
    expected_playback = [(("aplay", "-q", "-D", "test-speaker", "-t", "wav"), audio, 42)]
    assert playback == (expected_playback if speak else [])


def test_openrouter_executes_tool_call_and_returns_final_reply(monkeypatch, capsys):
    requests = []
    tool_calls = []
    responses = [
        {
            "choices": [{
                "message": {
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"location":"Cupertino"}'},
                    }]
                }
            }]
        },
        {
            "choices": [{
                "message": {"content": "It is 64 degrees and clear in Cupertino."}
            }]
        },
    ]

    class Connection:
        def __init__(self, host, timeout):
            assert host == "openrouter.ai"

        def request(self, method, path, body, headers):
            requests.append(json.loads(body))

        def getresponse(self):
            response = BytesIO(json.dumps(responses.pop(0)).encode())
            response.status = 200
            return response

        def close(self):
            pass

    monkeypatch.setattr(opennest.openrouter, "HTTPSConnection", Connection)

    async def fake_weather(arguments):
        tool_calls.append(dict(arguments))
        return {"location": "Cupertino, California", "temperature_f": 64, "condition": "clear sky"}

    from opennest.runtime import Tool

    assistant = console_assistant(
        opennest.openrouter.OpenRouterModel("test-key"),
        {"get_weather": Tool("Get current weather.", fake_weather)},
    )
    listen(Recognizer(), iter([b"Open Nest what is the weather in cupertino"]), assistant)

    assert tool_calls == [{"location": "Cupertino"}]
    assert len(requests) == 2
    assert requests[0]["tools"][0]["function"]["name"] == "get_weather"
    assert requests[1]["messages"][-1]["role"] == "tool"
    assert "Cupertino, California" in requests[1]["messages"][-1]["content"]
    assert capsys.readouterr().out.splitlines() == [
        "Wake word detected: Open Nest",
        "Command heard: what is the weather in cupertino",
        "It is 64 degrees and clear in Cupertino.",
    ]


def test_clean_for_speech_strips_markdown():
    text = "## Summary\nThe **Pacific Ocean** is the largest.\n- Cupertino: *50°F*\n- New York: `59°F`"
    assert opennest.speech.clean_for_speech(text) == (
        "Summary. The Pacific Ocean is the largest. Cupertino: 50°F. New York: 59°F"
    )
    assert opennest.speech.clean_for_speech("See [Open Nest](https://example.com) and snake_case.") == (
        "See Open Nest and snake_case."
    )


def test_speech_output_uses_piper_when_configured(monkeypatch, tmp_path):
    import sys
    import types

    loaded = []
    synthesized = []

    class FakeVoice:
        def synthesize_wav(self, text, wav_file):
            synthesized.append(text)
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(22050)
            wav_file.writeframes(b"\x00\x00" * 100)

    fake_module = types.ModuleType("piper_tts")

    class FakePiperVoice:
        @staticmethod
        def load(path):
            loaded.append(path)
            return FakeVoice()

    fake_module.PiperVoice = FakePiperVoice
    monkeypatch.setitem(sys.modules, "piper_tts", fake_module)

    model = tmp_path / "en_GB-alan-medium.onnx"
    speech = opennest.speech.SpeechOutput("test-speaker", piper_model=model)
    import asyncio
    audio1 = asyncio.run(speech.synthesize("**Hello** there."))
    audio2 = asyncio.run(speech.synthesize("Second reply."))
    assert loaded == [model]
    assert synthesized == ["Hello there.", "Second reply."]
    assert audio1.startswith(b"RIFF") and audio2.startswith(b"RIFF")


def test_speech_output_uses_edge_tts_and_falls_back_to_espeak(monkeypatch):
    import asyncio
    import sys
    import types

    calls = []
    playback = []
    fake_mp3 = b"ID3" + b"\x00" * 512

    class FakeCommunicate:
        def __init__(self, text, voice):
            calls.append(("edge", text, voice))

        async def stream(self):
            yield {"type": "audio", "data": fake_mp3}

    fake_edge = types.ModuleType("edge_tts")
    fake_edge.Communicate = FakeCommunicate
    monkeypatch.setitem(sys.modules, "edge_tts", fake_edge)

    async def audio_command(*args, data, timeout=30):
        playback.append((args, timeout))

    monkeypatch.setattr(opennest.speech, "run_audio_command", audio_command)
    speech = opennest.speech.SpeechOutput("default", edge_voice="en-US-AriaNeural", player="afplay")
    audio = asyncio.run(speech.synthesize("**Hello** there."))
    assert audio == fake_mp3
    assert calls == [("edge", "Hello there.", "en-US-AriaNeural")]
    asyncio.run(speech.play(audio))
    assert playback and playback[0][0][0] == "afplay" and playback[0][0][1].endswith(".mp3")

    class FailingCommunicate:
        def __init__(self, text, voice):
            calls.append(("edge-fail", text, voice))

        async def stream(self):
            raise RuntimeError("network offline")
            yield  # pragma: no cover

    fake_edge.Communicate = FailingCommunicate

    async def espeak_command(*args, data, timeout=30):
        calls.append(("espeak", data))
        Path(args[-1]).write_bytes(b"RIFF\x00\x00\x00\x00WAVE")

    monkeypatch.setattr(opennest.speech, "run_audio_command", espeak_command)
    fallback = asyncio.run(speech.synthesize("Offline check."))
    assert fallback.startswith(b"RIFF")
    assert ("espeak", b"Offline check.") in calls


def test_ollama_disables_thinking_for_low_latency(monkeypatch):
    import asyncio

    captured = {}

    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 11434)

        def request(self, method, path, body, headers):
            captured.update(json.loads(body))

        def getresponse(self):
            response = BytesIO(b'{"choices":[{"message":{"content":"Hi."}}]}')
            response.status = 200
            return response

        def close(self):
            pass

    monkeypatch.setattr(opennest.openrouter, "HTTPConnection", Connection)
    model = opennest.openrouter.OllamaModel("qwen3.5:2b")
    reply = asyncio.run(model.decide("hello", {}, ()))
    assert reply.text == "Hi."
    assert captured["reasoning_effort"] == "none"


def test_browser_commands_fast_path_for_spotify_and_search():
    import asyncio

    from opennest.browser import BrowserCommands
    from opennest.runtime import ToolCall, ToolResult

    class NeverCalledModel:
        async def decide(self, *args):
            raise AssertionError("Fast-path command should not invoke the model")

    commands = BrowserCommands(NeverCalledModel())
    tools = {"browser": "b", "spotify": "s"}

    call = asyncio.run(commands.decide("play Blinding Lights by The Weeknd on Spotify", tools, ()))
    assert call == ToolCall("spotify", {"action": "play", "query": "Blinding Lights by The Weeknd"})
    reply = asyncio.run(commands.decide(
        "play Blinding Lights by The Weeknd on Spotify",
        tools,
        (ToolResult(call, {"title": "Blinding Lights", "artist": "The Weeknd", "playing": True}),),
    ))
    assert reply.text == "Playing Blinding Lights by The Weeknd on Spotify."

    call = asyncio.run(commands.decide("search Spotify for lo-fi beats", tools, ()))
    assert call == ToolCall("spotify", {"action": "search", "query": "lo-fi beats"})

    call = asyncio.run(commands.decide("open Spotify", tools, ()))
    assert call == ToolCall("spotify", {"action": "open"})

    call = asyncio.run(commands.decide("pause Spotify", tools, ()))
    assert call == ToolCall("spotify", {"action": "pause"})
    reply = asyncio.run(commands.decide("pause Spotify", tools, (ToolResult(call, {"paused": True}),)))
    assert reply.text == "Spotify paused."

    call = asyncio.run(commands.decide("search YouTube for raspberry pi 5 please!", tools, ()))
    assert call == ToolCall("browser", {"action": "search", "engine": "youtube", "query": "raspberry pi 5"})
    reply = asyncio.run(commands.decide(
        "search YouTube for raspberry pi 5 please!",
        tools,
        (ToolResult(call, {"active": True, "url": "https://www.youtube.com/results?search_query=raspberry+pi+5"}),),
    ))
    assert reply.text == "Showing YouTube results for raspberry pi 5."

    call = asyncio.run(commands.decide("search for cats on YouTube", tools, ()))
    assert call == ToolCall("browser", {"action": "search", "engine": "youtube", "query": "cats"})

    call = asyncio.run(commands.decide("search for lo-fi beats on Spotify", tools, ()))
    assert call == ToolCall("spotify", {"action": "search", "query": "lo-fi beats"})

    # Trailing words after "on Spotify" must fall through to the model instead of being silently dropped.
    seen_spotify = []

    class SpotifyFallbackModel:
        async def decide(self, transcript, tools, results):
            seen_spotify.append(transcript)
            from opennest.runtime import Reply
            return Reply("fallback")

    assert asyncio.run(
        BrowserCommands(SpotifyFallbackModel()).decide("find Blinding Lights on Spotify live", tools, ())
    ).text == "fallback"
    assert seen_spotify == ["find Blinding Lights on Spotify live"]

    # LLM-initiated tool calls must return to the model rather than being hijacked by BrowserCommands.
    seen = []

    class RecordingModel:
        async def decide(self, transcript, tools, results):
            seen.append((transcript, results))
            from opennest.runtime import Reply
            return Reply("model handled it")

    model_commands = BrowserCommands(RecordingModel())
    llm_call = ToolCall("browser", {"action": "search", "engine": "youtube", "query": "dogs"})
    result = asyncio.run(model_commands.decide(
        "search youtube for dogs and summarize",
        tools,
        (ToolResult(llm_call, {"active": True, "title": "Dogs"}),),
    ))
    assert result.text == "model handled it"
    assert len(seen) == 1

    # spotify_tool must reject explicit empty string query on action="play".
    from opennest.spotify import spotify_tool
    empty_result = asyncio.run(spotify_tool(8875).run({"action": "play", "query": ""}))
    assert "error" in empty_result

    call = asyncio.run(commands.decide("google open nest raspberry pi", tools, ()))
    assert call == ToolCall("browser", {"action": "search", "engine": "web", "query": "open nest raspberry pi"})
