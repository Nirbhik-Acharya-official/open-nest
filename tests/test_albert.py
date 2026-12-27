import asyncio

import pytest
from opennest.runtime import FAILURE_NOTICE, Adapters, Assistant, Reply, Tool, ToolCall


class BenchAdapters:
    def __init__(self):
        self.events = []
        self.decisions = [Reply("Done.")]
        self.failure = None
        self.blocked = None
        self.entered = asyncio.Event()

    async def record(self, stage, value):
        self.events.append((stage, value))
        if stage == self.failure:
            raise OSError("bench failure")
        if stage == self.blocked:
            self.entered.set()
            await asyncio.Future()

    async def wake(self, audio):
        await self.record("wake", audio)
        wake, _, command = audio.partition(b":")
        return command if wake == b"Open Nest" else None

    async def transcribe(self, audio):
        await self.record("transcribe", audio)
        return audio.decode()

    async def decide(self, transcript, tools, results):
        await self.record("model", (transcript, tools, results))
        return self.decisions.pop(0)

    async def tool(self, arguments):
        await self.record("tool", arguments)
        return "tool output"

    async def synthesize(self, text):
        await self.record("synthesize", text)
        return text.encode()

    async def play(self, audio):
        await self.record("play", audio)

    async def announce_failure(self, text):
        await self.record("announce_failure", text)

    def assistant(self, **options):
        adapters = Adapters(self.wake, self.transcribe, self, self.synthesize, self.play, self.announce_failure)
        return Assistant(adapters, {"bench": Tool("Bench test.", self.tool)}, **options)


def test_wake_gate_and_direct_reply():
    async def run():
        bench = BenchAdapters()
        assistant = bench.assistant()
        assert await assistant.run_turn(b"background conversation") is None
        assert bench.events == [("wake", b"background conversation")]
        assert await assistant.run_turn(b"Open Nest:stop!") is None
        assert await assistant.run_turn(b"Open Nest:hello") == Reply("Done.")
        assert bench.events[3:] == [
            ("wake", b"Open Nest:hello"),
            ("transcribe", b"hello"),
            ("model", ("hello", {"bench": "Bench test."}, ())),
            ("synthesize", "Done."),
            ("play", b"Done."),
        ]

    asyncio.run(run())


def test_multiple_tool_results_return_to_the_model(caplog):
    async def run():
        bench = BenchAdapters()
        first = ToolCall("bench", {"step": 1})
        second = ToolCall("bench", {"step": 2})
        bench.decisions = [first, second, Reply("Two steps complete.")]
        assert await bench.assistant().run_turn(b"Open Nest:check") == Reply("Two steps complete.")
        model_inputs = [value for stage, value in bench.events if stage == "model"]
        assert [len(results) for _, _, results in model_inputs] == [0, 1, 2]
        assert [(result.call, result.output) for result in model_inputs[2][2]] == [
            (first, "tool output"), (second, "tool output"),
        ]
        assert bench.events[-1] == ("play", b"Two steps complete.")

    with caplog.at_level("INFO"):
        asyncio.run(run())
    assert caplog.messages.count("Finished tool bench") == 2


@pytest.mark.parametrize("stage", ["wake", "transcribe", "model", "tool", "synthesize", "play", "announce_failure"])
def test_stop_cancels_each_stage_and_allows_the_next_turn(stage):
    async def run():
        bench = BenchAdapters()
        bench.blocked = stage
        if stage == "tool":
            bench.decisions = [ToolCall("bench", {})]
        if stage == "announce_failure":
            bench.failure = "transcribe"
        assistant = bench.assistant()
        turn = asyncio.create_task(assistant.run_turn(b"Open Nest:check"))
        await asyncio.wait_for(bench.entered.wait(), timeout=3)
        assert assistant.stop()
        assert await asyncio.wait_for(turn, timeout=3) is None
        assert bench.events[-1][0] == stage
        assert not assistant.stop()
        bench.blocked = bench.failure = None
        bench.decisions = [Reply("Recovered.")]
        assert await assistant.run_turn(b"Open Nest:hello") == Reply("Recovered.")

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["wake", "transcribe", "model", "tool", "synthesize", "play"])
def test_failure_uses_independent_announcement(stage):
    bench = BenchAdapters()
    bench.failure = stage
    if stage == "tool":
        bench.decisions = [ToolCall("bench", {})]
    assert asyncio.run(bench.assistant().run_turn(b"Open Nest:check")) == Reply(FAILURE_NOTICE)
    assert bench.events[-1] == ("announce_failure", FAILURE_NOTICE)


@pytest.mark.parametrize(("name", "limit"), [("missing", 8), ("bench", 0)])
def test_model_cannot_run_unregistered_tools_or_exceed_limit(name, limit):
    bench = BenchAdapters()
    bench.decisions = [ToolCall(name, {})]
    assert asyncio.run(bench.assistant(max_tool_calls=limit).run_turn(b"Open Nest:check")) == Reply(FAILURE_NOTICE)
    assert [stage for stage, _ in bench.events] == ["wake", "transcribe", "model", "announce_failure"]
