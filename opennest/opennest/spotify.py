"""Control Spotify in the shared OpenNest browser."""

from opennest.browser import browser_action
from opennest.runtime import Tool

SPOTIFY_DESCRIPTION = (
    "Play or search music on Spotify inside the shared browser. Actions: "
    "play (search for the top track and try its preview in the Spotify player), "
    "search (open Spotify search results), open (open Spotify), pause, or resume."
)


def spotify_tool(port: int) -> Tool:
    async def run(arguments):
        action = arguments.get("action", "play")
        if action not in ("open", "pause", "resume", "play", "search"):
            return {"error": "Use play, search, open, pause, or resume for Spotify."}
        if action == "open":
            return await browser_action(port, {"action": "switch", "app": "spotify"}, source="voice")
        if action == "pause":
            return await browser_action(port, {"action": "pause", "app": "spotify"}, source="voice")
        query = arguments.get("query")
        if action == "resume" or (action == "play" and query is None):
            return await browser_action(port, {"action": "play", "app": "spotify"}, source="voice")
        if not isinstance(query, str) or not query.strip() or len(query) > 200:
            return {"error": "Provide a song, artist, or playlist name to search on Spotify."}
        cleaned = query.strip()
        if action == "search":
            return await browser_action(port, {"action": "search", "app": "spotify", "query": cleaned}, source="voice")
        return await browser_action(port, {"action": "spotify_play", "query": cleaned}, source="voice")

    return Tool(SPOTIFY_DESCRIPTION, run)
