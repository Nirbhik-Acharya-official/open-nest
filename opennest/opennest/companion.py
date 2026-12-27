"""Publish assistant states to the loopback panel without sending transcripts."""
import asyncio
import json
from urllib.request import ProxyHandler, Request, build_opener


def panel_sender(port, endpoint):
    opener = build_opener(ProxyHandler({}))

    def publish(payload):
        request = Request(
            f"http://127.0.0.1:{port}/companion/{endpoint}",
            json.dumps(payload).encode(),
            {"Content-Type": "application/json"},
        )
        try:
            with opener.open(request, timeout=0.25) as response:
                response.read()
        except OSError:
            pass

    return publish


def panel_reporter(port):
    publish = panel_sender(port, "event")

    async def report(state):
        await asyncio.to_thread(publish, {"state": state})

    return report
