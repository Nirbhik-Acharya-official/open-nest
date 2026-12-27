"""Capture commands addressed to Open Nest from a microphone or a WAV file."""

import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import wave
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import chain
from pathlib import Path
from shutil import which
from threading import Lock
from time import monotonic, sleep

from opennest.browser import BrowserCommands, browser_tool
from opennest.companion import panel_reporter, panel_sender
from opennest.console import console_assistant
from opennest.openrouter import OllamaModel, OpenRouterModel
from opennest.speech import DEFAULT_EDGE_VOICE, SpeechOutput, edge_tts_available
from opennest.spotify import spotify_tool
from opennest.time_tool import TIME_TOOL
from opennest.weather import WEATHER_TOOL

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
CHUNK_FRAMES = 800
COMMAND_WINDOW_SECONDS = 5
_STOP_PHRASES = frozenset({"stop", "cancel", "quiet", "shut up"})
WAKE_WORD = re.compile(r"^(?:hey\s+)?open\s*nest\b[\s,:.!?]*", re.IGNORECASE)
WAKE_CONFUSION = re.compile(r"(?:hey\s+)?open\s+(?:next|net)[.!?]*", re.IGNORECASE)
WAKE_PREFIX = re.compile(r"(?:hey\s+)?open", re.IGNORECASE)


def listen_events(recognizer, chunks: Iterator[bytes], *, wake_recognizer=None) -> Iterator[str | None]:
    """Yield an early wake signal and hand off only confirmed commands."""
    frames = 0
    command_deadline = -1
    announced = False
    stable_partial = 0
    confirmed_hint = False
    sticky_wake_hint = False
    partial_result = getattr(recognizer, "PartialResult", None)
    for chunk in chain(chunks, (None,)):
        if chunk is None:
            text = json.loads(recognizer.FinalResult())["text"]
        else:
            frames += len(chunk) // 2
            wake_hint = ""
            if wake_recognizer is not None:
                if wake_recognizer.AcceptWaveform(chunk):
                    wake_hint = json.loads(wake_recognizer.Result())["text"]
                    if WAKE_WORD.fullmatch(wake_hint):
                        sticky_wake_hint = True
                else:
                    wake_hint = json.loads(wake_recognizer.PartialResult())["partial"]
            if recognizer.AcceptWaveform(chunk):
                text = json.loads(recognizer.Result())["text"]
                if wake_recognizer is not None:
                    wake_recognizer.Reset()
            else:
                if partial_result is not None and not announced:
                    partial = json.loads(partial_result())["partial"].strip()
                    hint_matched = sticky_wake_hint or bool(WAKE_WORD.fullmatch(wake_hint))
                    assisted = hint_matched and bool(
                        WAKE_PREFIX.fullmatch(partial) or WAKE_CONFUSION.fullmatch(partial)
                    )
                    stable_partial = stable_partial + 1 if assisted or WAKE_WORD.match(partial) else 0
                    if stable_partial >= 2:
                        announced = True
                        confirmed_hint = assisted
                        yield None
                continue

        text = text.strip()
        wake = WAKE_WORD.match(text)
        assisted_match = WAKE_CONFUSION.match(text) if confirmed_hint else None
        if wake or assisted_match:
            if not announced:
                yield None
            command = text[wake.end():].strip() if wake else text[assisted_match.end():].strip()
            if command:
                yield command
                command_deadline = -1
            else:
                command_deadline = frames + COMMAND_WINDOW_SECONDS * SAMPLE_RATE
        elif text:
            if frames <= command_deadline:
                yield text
            command_deadline = -1
        announced = False
        stable_partial = 0
        confirmed_hint = False
        sticky_wake_hint = False


def wav_chunks(path: Path, *, realtime: bool = False) -> Iterator[bytes]:
    with wave.open(str(path), "rb") as source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, SAMPLE_RATE):
            raise ValueError("Use a mono 16 kHz WAV file with 16-bit PCM samples.")
        for chunk in iter(lambda: source.readframes(CHUNK_FRAMES), b""):
            if realtime:
                sleep(len(chunk) / (2 * SAMPLE_RATE))
            yield chunk


def microphone_chunks(device: str) -> Iterator[bytes]:
    if sys.platform == "darwin":
        try:
            import sounddevice
        except ImportError:
            raise RuntimeError("Install sounddevice for Mac microphone capture.") from None
        selected = int(device) if device.isdecimal() else None if device == "default" else device
        with sounddevice.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", device=selected) as stream:
            while True:
                chunk, _ = stream.read(CHUNK_FRAMES)
                yield bytes(chunk)
        return
    with subprocess.Popen(
        ["arecord", "-q", "-D", device, "-t", "raw", "-f", "S16_LE",
         "-c", "1", "-r", str(SAMPLE_RATE)],
        stdout=subprocess.PIPE,
    ) as capture:
        try:
            assert capture.stdout is not None
            yield from iter(lambda: capture.stdout.read(CHUNK_FRAMES * 2), b"")
            if capture.wait():
                raise OSError(f"Microphone capture failed on ALSA device {device!r}.")
        finally:
            if capture.poll() is None:
                capture.terminate()
                try:
                    capture.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    capture.kill()
                    capture.wait()


def listen(recognizer, chunks, assistant=None, on_state=None, *, wake_recognizer=None, heartbeat=None):
    state_lock = Lock()
    active_loop: asyncio.AbstractEventLoop | None = None
    turn_generation = 0
    stop_requested_for = -1

    def report_state(state, expected_generation=None):
        if on_state is None:
            return
        if expected_generation is not None:
            with state_lock:
                if turn_generation != expected_generation:
                    return
        try:
            asyncio.run(on_state(state))
        except Exception:
            logger.debug("Could not publish companion state", exc_info=True)

    def respond(command, generation):
        nonlocal active_loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with state_lock:
            if stop_requested_for == generation:
                loop.close()
                return
            # Queue the turn before exposing the loop. A new command can then
            # interrupt it even if it arrives before the loop's first tick.
            task = loop.create_task(assistant.run_transcript(command))
            active_loop = loop
        try:
            loop.run_until_complete(task)
        finally:
            with state_lock:
                active_loop = None
            loop.close()

    with ThreadPoolExecutor(max_workers=1) as worker, ThreadPoolExecutor(max_workers=1) as state_worker:
        def monitored_chunks():
            # Report a live capture stream, never send audio, transcripts or
            # device names. A stalled or closed microphone expires on its own.
            next_report = 0
            for chunk in chunks:
                if heartbeat and chunk and monotonic() >= next_report:
                    next_report = monotonic() + 2
                    state_worker.submit(heartbeat, {})
                yield chunk

        pending = None
        for command in listen_events(recognizer, monitored_chunks(), wake_recognizer=wake_recognizer):
            if command is None:
                print("Wake word detected: Open Nest", flush=True)
                if on_state and (pending is None or pending.done()):
                    with state_lock:
                        generation = turn_generation
                    state_worker.submit(report_state, "waiting", generation)
                continue
            print(f"Command heard: {command}", flush=True)
            is_stop = command.casefold().rstrip(".!?").strip() in _STOP_PHRASES
            if assistant is None:
                if on_state:
                    state_worker.submit(report_state, "idle")
                continue
            if pending is not None and not pending.done():
                model = getattr(getattr(assistant, "adapters", None), "model", None)
                control = isinstance(model, BrowserCommands) and model.is_direct_command(command, assistant.tools)
                if is_stop or control:
                    with state_lock:
                        stop_requested_for = turn_generation
                        loop = active_loop
                    if loop is not None:
                        try:
                            loop.call_soon_threadsafe(assistant.stop)
                        except RuntimeError:
                            pass
                    print("Stopping current command.", flush=True)
                    if is_stop:
                        continue
                else:
                    print("Open Nest is still answering the previous command.", flush=True)
                    continue
            if pending is not None:
                pending.result()
            if is_stop:
                if on_state:
                    with state_lock:
                        generation = turn_generation
                    state_worker.submit(report_state, "idle", generation)
                continue
            with state_lock:
                turn_generation += 1
                generation = turn_generation
            pending = worker.submit(respond, command, generation)
        if pending is not None:
            pending.result()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True, help="Path to an unpacked Vosk English model")
    models = parser.add_mutually_exclusive_group()
    models.add_argument("--openrouter", action="store_true", help="Send captured text to OpenRouter's free route")
    models.add_argument("--ollama", metavar="MODEL", help="Use a local Ollama model such as qwen3.5:2b")
    parser.add_argument("--speak", action="store_true", help="Speak replies (Edge neural voice if installed, Piper with --voice, or eSpeak NG)")
    parser.add_argument("--tts", choices=("auto", "edge", "piper", "espeak", "say"), default="auto", help="Text-to-speech backend (default: auto)")
    parser.add_argument("--edge-voice", default=DEFAULT_EDGE_VOICE, help=f"Edge neural TTS voice name (default: {DEFAULT_EDGE_VOICE})")
    parser.add_argument("--voice", type=Path, help="Path to a Piper .onnx voice model for neural TTS")
    parser.add_argument("--speaker-device", default="default", help="ALSA playback device (default: default)")
    parser.add_argument("--companion-port", type=int, help="Local test bench port, usually 8765")
    parser.add_argument("--browser-port", type=int, help="Control the local panel, with or without a language model")
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--wav", type=Path, help="Read a 16-bit mono 16 kHz WAV instead of the microphone")
    sources.add_argument("--device", default="default", help="ALSA capture device (default: default)")
    parser.add_argument("--realtime", action="store_true", help="Read WAV audio at microphone speed")
    args = parser.parse_args()
    assistant = None
    speech = None
    model_enabled = args.openrouter or bool(args.ollama)
    commands_enabled = model_enabled or args.browser_port is not None
    if args.realtime and args.wav is None:
        parser.error("--realtime requires --wav.")
    if args.browser_port is not None and not 1 <= args.browser_port <= 65535:
        parser.error("--browser-port must be between 1 and 65535.")
    if args.companion_port is not None and not 1 <= args.companion_port <= 65535:
        parser.error("--companion-port must be between 1 and 65535.")
    companion_port = args.companion_port if args.companion_port is not None else args.browser_port
    on_state = panel_reporter(companion_port) if companion_port else None
    if args.voice is not None and not args.speak:
        parser.error("--voice requires --speak.")
    if args.speak:
        if not commands_enabled:
            parser.error("--speak requires --browser-port, --ollama or --openrouter.")
        player = "afplay" if sys.platform == "darwin" else "aplay"
        if which(player) is None:
            parser.error(f"--speak requires {player}.")
        if args.tts == "piper" and args.voice is None:
            parser.error("--tts piper requires --voice.")
        if args.voice is not None and args.tts not in ("auto", "piper"):
            parser.error("--voice selects a Piper model. Use --tts piper or --tts auto.")
        if args.voice is not None and not args.voice.is_file():
            parser.error(f"Piper voice model not found: {args.voice}")
        use_piper = args.tts == "piper" or (args.tts == "auto" and args.voice is not None)
        if use_piper:
            try:
                from piper_tts import PiperVoice  # noqa: F401
            except ImportError:
                parser.error("Install Piper with uv sync --extra voice --extra piper.")
        has_mp3_player = player == "afplay" or which("mpg123") is not None or which("ffplay") is not None
        use_edge = args.tts == "edge" or (args.tts == "auto" and not use_piper and edge_tts_available())
        if args.tts == "edge":
            if not edge_tts_available():
                parser.error("--tts edge requires edge-tts (install with pip install edge-tts).")
            if not has_mp3_player:
                parser.error("--tts edge requires afplay, mpg123, or ffplay to play MP3 audio.")
        elif use_edge and not has_mp3_player:
            print("Open Nest: mpg123/ffplay not found; falling back from edge-tts to local voice.", file=sys.stderr)
            use_edge = False
        if args.tts == "espeak" and which("espeak-ng") is None:
            parser.error("--tts espeak requires espeak-ng.")
        use_say = sys.platform == "darwin" and args.tts in ("auto", "say", "edge") and which("say") is not None
        if args.tts == "say" and not use_say:
            parser.error("--tts say requires macOS and the say command.")
        if args.tts == "auto" and not (use_edge or use_piper or use_say or which("espeak-ng")):
            parser.error("--speak requires Edge, Piper, macOS say, or espeak-ng.")
        speech = SpeechOutput(
            args.speaker_device,
            piper_model=args.voice if use_piper else None,
            edge_voice=args.edge_voice if use_edge else None,
            use_say=use_say,
            player=player,
        )
    reply_model = None
    if args.openrouter:
        api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not api_key:
            parser.error("Set OPENROUTER_API_KEY to use --openrouter.")
        reply_model = OpenRouterModel(api_key)
    elif args.ollama:
        reply_model = OllamaModel(args.ollama)
    if commands_enabled:
        tools = {"get_weather": WEATHER_TOOL, "get_time": TIME_TOOL} if model_enabled else {}
        if args.browser_port is not None:
            tools["browser"] = browser_tool(args.browser_port)
            tools["spotify"] = spotify_tool(args.browser_port)
            reply_model = BrowserCommands(reply_model)
        assistant = console_assistant(
            reply_model,
            tools,
            speech=speech,
            on_state=on_state,
        )

    try:
        from vosk import KaldiRecognizer, Model, SetLogLevel
    except ImportError:
        parser.error("Install voice support with uv sync --extra voice.")

    try:
        SetLogLevel(-1)
        model = Model(model_path=str(args.model))
        recognizer = KaldiRecognizer(model, SAMPLE_RATE)
        wake_recognizer = None
        graph = args.model / "graph"
        if (graph / "HCLr.fst").is_file() and (graph / "Gr.fst").is_file():
            wake_recognizer = KaldiRecognizer(
                model, SAMPLE_RATE, json.dumps(["open nest", "hey open nest", "[unk]"])
            )
        if args.wav is None:
            print('Listening locally. Say "Open Nest" followed by a command.', file=sys.stderr, flush=True)
            chunks = microphone_chunks(args.device)
        else:
            # A file can begin on the first syllable. Give the decoders the
            # same quiet lead-in they normally hear on an open microphone.
            for decoder in (recognizer, wake_recognizer):
                if decoder is not None:
                    decoder.AcceptWaveform(bytes(2 * SAMPLE_RATE * 3 // 5))
            chunks = wav_chunks(args.wav, realtime=args.realtime)
        heartbeat = panel_sender(companion_port, "heartbeat") if companion_port and args.wav is None else None
        with closing(chunks):
            listen(recognizer, chunks, assistant, on_state, wake_recognizer=wake_recognizer, heartbeat=heartbeat)
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        logger.debug("Listener stopped after an input or adapter error", exc_info=True)
        print(f"Open Nest listener: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
