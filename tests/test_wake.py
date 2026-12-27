import json
import wave

import pytest
from opennest.listen import (
    CHUNK_FRAMES,
    COMMAND_WINDOW_SECONDS,
    SAMPLE_RATE,
    listen_events,
    wav_chunks,
)


class Recognizer:
    def __init__(self, final=""):
        self.final = final

    def AcceptWaveform(self, audio):
        self.text = audio.decode().strip("\0")
        return True

    def Result(self):
        return json.dumps({"text": self.text})

    def FinalResult(self):
        return json.dumps({"text": self.final})


@pytest.mark.parametrize(
    ("segments", "final", "expected"),
    [
        ([b"", b"i saw Open Nest", b"Open Nesto"], "", []),
        ([b"Open Nest hello", b"other conversation"], "", [None, "hello"]),
        ([b"Open Nest", b"", b"bench status", b"background"], "", [None, "bench status"]),
        ([b"Open Nest"], "bench status", [None, "bench status"]),
        ([], "Open Nest bench status", [None, "bench status"]),
        ([b"Open Nest", b"Open Nest bench status"], "", [None, None, "bench status"]),
    ],
)
def test_listen_events(segments, final, expected):
    assert list(listen_events(Recognizer(final), iter(segments))) == expected


def test_a_wake_word_expires_after_the_command_window():
    quiet_chunks = COMMAND_WINDOW_SECONDS * SAMPLE_RATE // CHUNK_FRAMES
    chunks = [b"Open Nest", *([bytes(CHUNK_FRAMES * 2)] * quiet_chunks), b"too late", b"Open Nest try again"]
    assert list(listen_events(Recognizer(), iter(chunks))) == [None, None, "try again"]


@pytest.mark.parametrize("rate", [SAMPLE_RATE, 44100])
def test_wav_input_matches_the_microphone_format(tmp_path, rate):
    path = tmp_path / "wake.wav"
    audio = b"\x01\x02" * 1637
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes(audio)
    if rate != SAMPLE_RATE:
        with pytest.raises(ValueError, match="16 kHz"):
            list(wav_chunks(path))
    else:
        assert b"".join(wav_chunks(path)) == audio


class PartialRecognizer(Recognizer):
    def AcceptWaveform(self, audio):
        self.text = audio.decode().strip("\0")
        return not self.text.startswith("~")

    def PartialResult(self):
        return json.dumps({"partial": self.text.removeprefix("~")})

    def Reset(self):
        self.text = ""


def test_wake_is_reported_before_the_same_phrase_command_finishes():
    def audio():
        yield b"~open nest"
        yield b"~open nest"
        assert wake_reported
        yield b"Open Nest pause the video"

    wake_reported = False
    events = listen_events(PartialRecognizer(), audio())
    assert next(events) is None
    wake_reported = True
    assert list(events) == ["pause the video"]


def test_partial_wake_does_not_forward_unconfirmed_speech():
    segments = [b"~open nest", b"~open nest", b"open nesting boxes", b"background conversation"]
    assert list(listen_events(PartialRecognizer(), iter(segments))) == [None]


def test_wake_grammar_recovers_an_open_next_transcription():
    class Spotter(PartialRecognizer):
        def PartialResult(self):
            return json.dumps({"partial": "open nest" if self.text.startswith("~open") else "[unk]"})

    segments = [b"~open", b"~open next", b"open next", b"pause the video"]
    assert list(listen_events(PartialRecognizer(), iter(segments))) == []
    assert list(listen_events(PartialRecognizer(), iter(segments), wake_recognizer=Spotter())) == [
        None, "pause the video",
    ]


def test_spoken_stop_interrupts_active_turn():
    import asyncio
    import threading

    from opennest.listen import listen

    entered = threading.Event()
    release = threading.Event()
    stopped = []

    class SlowAssistant:
        def stop(self):
            stopped.append(True)
            release.set()
            return True

        async def run_transcript(self, command):
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.005)

    def chunks():
        yield b"Open Nest tell me a story"
        assert entered.wait(timeout=2)
        yield b"Open Nest stop"

    listen(Recognizer(), chunks(), SlowAssistant())
    assert stopped == [True]
