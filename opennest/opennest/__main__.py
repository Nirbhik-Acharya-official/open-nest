"""Run Open Nest's flow with a text fixture and a bench status tool."""

import argparse
import asyncio
import logging

from opennest.companion import panel_reporter
from opennest.console import console_assistant
from opennest.runtime import Reply, Tool, ToolCall


async def bench_status(_arguments):
    return "Open Nest is running on the test bench."


class BenchModel:
    async def decide(self, transcript, tools, results):
        if results:
            return Reply(str(results[-1].output))
        if transcript.casefold() == "bench status":
            return ToolCall("bench.status", {})
        return Reply("I'm listening.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("utterance", help='Simulated utterance, such as "Open Nest, bench status"')
    parser.add_argument("--companion-port", type=int, help="Local test bench port, usually 8765")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    assistant = console_assistant(
        BenchModel(),
        {"bench.status": Tool("Report the demo bench status.", bench_status)},
        on_state=panel_reporter(args.companion_port) if args.companion_port else None,
    )
    asyncio.run(assistant.run_turn(args.utterance.encode()))


if __name__ == "__main__":
    main()
