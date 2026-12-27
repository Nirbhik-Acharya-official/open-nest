"""Console adapters for local demos and voice bench runs."""

import re

from opennest.runtime import Adapters, Assistant

WAKE_WORD = re.compile(rb"^(?:hey\s+)?open\s*nest\b[\s,:.!?]*", re.IGNORECASE)


async def wake(utterance):
    match = WAKE_WORD.match(utterance)
    return utterance[match.end():] if match else None


async def decode(audio):
    return audio.decode()


async def encode(text):
    return text.encode()


async def play(audio):
    print(await decode(audio), flush=True)


async def announce_failure(text):
    print(text, flush=True)


def console_assistant(model, tools, *, speech=None, on_state=None):
    if speech is None:
        adapters = Adapters(wake, decode, model, encode, play, announce_failure)
    else:
        adapters = Adapters(wake, decode, model, speech.synthesize, speech.play, speech.announce_failure)
    return Assistant(adapters, tools, on_state=on_state)
