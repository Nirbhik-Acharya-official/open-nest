"""Run one wake-gated assistant turn using the configured adapters."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

logger = logging.getLogger(__name__)

FAILURE_NOTICE = "I couldn't finish that request."


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Mapping[str, object]


@dataclass(frozen=True)
class ToolResult:
    call: ToolCall
    output: object


@dataclass(frozen=True)
class Tool:
    description: str
    run: Callable[[Mapping[str, object]], Awaitable[object]]


@dataclass(frozen=True)
class Reply:
    text: str


class Model(Protocol):
    async def decide(
        self,
        transcript: str,
        tools: Mapping[str, str],
        results: tuple[ToolResult, ...],
    ) -> ToolCall | Reply: ...


@dataclass(frozen=True)
class Adapters:
    # The local detector returns the command audio following the wake word.
    wake: Callable[[bytes], Awaitable[bytes | None]]
    transcribe: Callable[[bytes], Awaitable[str]]
    model: Model
    synthesize: Callable[[str], Awaitable[bytes]]
    play: Callable[[bytes], Awaitable[None]]
    # Use an independent path such as a prerecorded local prompt.
    announce_failure: Callable[[str], Awaitable[None]]


class Assistant:
    """Accept utterances and stop events from an independent local audio listener."""

    def __init__(
        self,
        adapters: Adapters,
        tools: Mapping[str, Tool],
        *,
        max_tool_calls: int = 8,
        on_state: Callable[[str], Awaitable[None]] | None = None,
    ):
        if max_tool_calls < 0:
            raise ValueError("max_tool_calls must be nonnegative")
        self.adapters = adapters
        self.tools = dict(tools)
        self.max_tool_calls = max_tool_calls
        self.on_state = on_state
        self._active: asyncio.Task[Reply | None] | None = None
        self._stopping = False

    def stop(self) -> bool:
        """Cancel the current turn from the event loop, including playback."""
        if self._active is None or self._active.done() or self._stopping:
            return False
        self._stopping = True
        return self._active.cancel()

    async def run_turn(self, utterance: bytes) -> Reply | None:
        """Process one utterance, then release the runtime for the next one."""
        return await self._start(utterance)

    async def run_transcript(self, transcript: str) -> Reply | None:
        """Process a command already wake-gated and transcribed by the listener."""
        return await self._start(transcript)

    async def _start(self, utterance: bytes | str) -> Reply | None:
        if self._active is not None:
            raise RuntimeError("Open Nest is already processing an utterance")
        self._active = asyncio.create_task(self._run(utterance))
        try:
            return await self._active
        except asyncio.CancelledError:
            await self._report("idle")
            caller = asyncio.current_task()
            if not self._stopping or (caller is not None and caller.cancelling()):
                raise
            return None
        finally:
            self._active = None
            self._stopping = False

    async def _report(self, state: str):
        if self.on_state is None:
            return
        try:
            await self.on_state(state)
        except Exception:
            logger.debug("Could not publish companion state", exc_info=True)

    async def _run(self, utterance: bytes | str) -> Reply | None:
        try:
            if isinstance(utterance, bytes):
                command = await self.adapters.wake(utterance)
                if command is None:
                    return None
                await self._report("waiting")
                utterance = await self.adapters.transcribe(command)
            transcript = utterance.strip()
            if not transcript:
                await self._report("idle")
                return None
            if transcript.casefold().rstrip(".!?").strip() in {"stop", "cancel", "quiet", "shut up"}:
                await self._report("idle")
                return None
            reply = await self._decide(transcript)
            audio = await self.adapters.synthesize(reply.text)
            await self._report("waving")
            await self.adapters.play(audio)
        except Exception:
            logger.exception("Open Nest's turn failed")
            await self._report("failed")
            try:
                await self.adapters.announce_failure(FAILURE_NOTICE)
            except Exception:
                logger.exception("Open Nest could not play the failure notice")
                return None
            return Reply(FAILURE_NOTICE)
        await self._report("jumping")
        return reply

    async def _decide(self, transcript: str) -> Reply:
        descriptions = {name: tool.description for name, tool in self.tools.items()}
        results: list[ToolResult] = []
        while True:
            await self._report("review")
            decision = await self.adapters.model.decide(transcript, descriptions, tuple(results))
            if isinstance(decision, Reply):
                return decision
            if len(results) >= self.max_tool_calls:
                raise RuntimeError("The model exceeded the tool call limit")
            if decision.name not in self.tools:
                raise ValueError(f"Tool unavailable: {decision.name}")
            await self._report("running")
            results.append(await self._run_tool(decision))

    async def _run_tool(self, call: ToolCall) -> ToolResult:
        logger.info("Starting tool %s", call.name)
        try:
            output = await self.tools[call.name].run(call.arguments)
        except asyncio.CancelledError:
            logger.info("Cancelled tool %s", call.name)
            raise
        except Exception:
            logger.error("Failed tool %s", call.name)
            raise
        logger.info("Finished tool %s", call.name)
        return ToolResult(call, output)
