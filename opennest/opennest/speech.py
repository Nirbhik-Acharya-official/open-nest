"""Synthesize and play replies with Edge, Piper, macOS say or eSpeak NG."""

import asyncio
import logging
import re
import wave
from io import BytesIO
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory

logger = logging.getLogger(__name__)

DEFAULT_EDGE_VOICE = "en-US-AriaNeural"
_MEDIA_REPLIES = frozenset({
    "YouTube is open.", "Spotify is open.", "The browser is open.",
    "Video paused.", "Video playing.", "Spotify paused.", "Spotify playing.",
    "Playing the video on YouTube.", "Back on the previous page.",
    "Scrolled down.", "Scrolled up.", "Browser closed.",
})
_MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MARKDOWN_INLINE = re.compile(r"\*\*|\*|__|(?<!\w)_|_(?!\w)|`")
_MARKDOWN_PREFIX = re.compile(r"(?m)^\s*(?:#+\s+|[-*•]\s+)")


def clean_for_speech(text: str) -> str:
    """Strip common Markdown syntax so TTS voices read replies naturally."""
    cleaned = _MARKDOWN_LINK.sub(r"\1", text)
    cleaned = _MARKDOWN_PREFIX.sub("", cleaned)
    cleaned = _MARKDOWN_INLINE.sub("", cleaned)
    cleaned = re.sub(r"\s*\n+\s*", ". ", cleaned)
    cleaned = re.sub(r"(?<!\.)\.\s*\.(?!\.)", ".", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def edge_tts_available() -> bool:
    """Return True when the free edge-tts package is installed."""
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        return False
    return True


def _is_wav(audio: bytes) -> bool:
    return audio.startswith(b"RIFF") and len(audio) >= 12 and audio[8:12] == b"WAVE"


async def run_audio_command(*args: str, data: bytes, timeout: float = 30) -> None:
    process = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.PIPE)
    try:
        await asyncio.wait_for(process.communicate(data), timeout=timeout)
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    if process.returncode:
        raise RuntimeError(f"{args[0]} exited with status {process.returncode}")


class SpeechOutput:
    def __init__(
        self,
        device: str,
        *,
        piper_model: str | Path | None = None,
        edge_voice: str | None = None,
        use_say: bool = False,
        player: str = "aplay",
    ):
        self.device = device
        self.player = player
        self.piper_model = Path(piper_model) if piper_model is not None else None
        self.edge_voice = edge_voice
        self.use_say = use_say
        self._piper_voice = None
        self._media_audio = {}

    def _synthesize_piper(self, text: str) -> bytes:
        if self._piper_voice is None:
            from piper_tts import PiperVoice

            self._piper_voice = PiperVoice.load(self.piper_model)
        buffer = BytesIO()
        with wave.open(buffer, "wb") as wav_file:
            self._piper_voice.synthesize_wav(text, wav_file)
        return buffer.getvalue()

    async def _synthesize_edge(self, text: str) -> bytes:
        import edge_tts

        communicate = edge_tts.Communicate(text, voice=self.edge_voice or DEFAULT_EDGE_VOICE)
        chunks = bytearray()

        async def collect() -> bytes:
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio":
                    chunks.extend(chunk["data"])
            return bytes(chunks)

        audio = await asyncio.wait_for(collect(), timeout=5)
        if not audio:
            raise RuntimeError("Edge TTS returned empty audio.")
        return audio

    async def _synthesize_local(self, text: str) -> bytes:
        with TemporaryDirectory(prefix="opennest-speech-") as directory:
            audio = Path(directory) / "reply.wav"
            if self.use_say:
                command = ("say", "-f", "-", "--data-format=LEI16@22050", "-o", str(audio))
            else:
                command = ("espeak-ng", "--stdin", "-b", "1", "-v", "en-us", "-w", str(audio))
            await run_audio_command(*command, data=text.encode("utf-8"))
            return audio.read_bytes()

    async def synthesize(self, text: str) -> bytes:
        print(text, flush=True)
        spoken = clean_for_speech(text)
        # Cache only fixed confirmations, never search terms or other replies.
        if spoken in self._media_audio:
            return self._media_audio[spoken]
        if self.piper_model is not None:
            audio = await asyncio.to_thread(self._synthesize_piper, spoken)
        elif self.edge_voice is not None:
            try:
                audio = await self._synthesize_edge(spoken)
            except Exception as error:
                logger.debug("Edge TTS synthesis failed", exc_info=True)
                logger.warning("Edge TTS failed (%s). Using the local voice.", type(error).__name__)
                return await self._synthesize_local(spoken)
        else:
            audio = await self._synthesize_local(spoken)
        if spoken in _MEDIA_REPLIES:
            self._media_audio[spoken] = audio
        return audio

    async def play(self, audio: bytes) -> None:
        if _is_wav(audio):
            with wave.open(BytesIO(audio), "rb") as source:
                rate = source.getframerate()
                timeout = max(30, source.getnframes() / rate + 10) if rate > 0 else 30
            suffix = ".wav"
        else:
            # edge-tts outputs ~48 kbps (6000 B/s) MP3 audio.
            timeout = max(30, len(audio) / 4000 + 15)
            suffix = ".mp3"
        if self.player == "afplay":
            with TemporaryDirectory(prefix="opennest-playback-") as directory:
                path = Path(directory) / f"reply{suffix}"
                path.write_bytes(audio)
                await run_audio_command("afplay", str(path), data=b"", timeout=timeout)
            return
        if suffix == ".mp3":
            with TemporaryDirectory(prefix="opennest-playback-") as directory:
                path = Path(directory) / "reply.mp3"
                path.write_bytes(audio)
                if which("mpg123") is not None:
                    args = ["mpg123", "-q"]
                    if self.device != "default":
                        args.extend(["-a", self.device])
                    args.append(str(path))
                    await run_audio_command(*args, data=b"", timeout=timeout)
                    return
                if which("ffplay") is not None:
                    await run_audio_command(
                        "ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(path),
                        data=b"", timeout=timeout,
                    )
                    return
            raise RuntimeError("Playing MP3 audio requires afplay, mpg123, or ffplay.")
        await run_audio_command("aplay", "-q", "-D", self.device, "-t", "wav", data=audio, timeout=timeout)

    async def announce_failure(self, text: str) -> None:
        if self.piper_model is None and self.edge_voice is not None and (self.use_say or which("espeak-ng")):
            print(text, flush=True)
            await self.play(await self._synthesize_local(clean_for_speech(text)))
            return
        await self.play(await self.synthesize(text))
