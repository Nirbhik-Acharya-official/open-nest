"""Text and tool-calling replies from OpenRouter's free model route."""

import asyncio
import json
from collections.abc import Mapping
from http.client import HTTPConnection, HTTPSConnection

from opennest.runtime import Reply, ToolCall, ToolResult

SYSTEM_PROMPT = (
    "You are Open Nest, a voice assistant. Keep your answer brief and in plain text "
    "with no markdown formatting. Use available tools when asked for live information "
    "such as the weather."
)


def _tool_schema(name: str, description: str) -> dict[str, object]:
    if name in {"get_weather", "get_time"}:
        parameters = {
            "type": "object",
            "properties": {
                "location": {"type": "string", "description": "City or place name, e.g. Cupertino."},
            },
            "required": ["location"],
        }
    elif name == "browser":
        parameters = {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["search", "open", "switch", "back", "inspect", "click", "scroll", "play", "pause", "youtube_play", "close"]},
                "app": {"type": "string", "enum": ["web", "youtube", "spotify"], "description": "Tab for switch, play or pause."},
                "url": {"type": "string", "description": "HTTP(S) address for open."},
                "query": {"type": "string", "description": "Search words for search or youtube_play."},
                "engine": {"type": "string", "enum": ["youtube", "web", "wikipedia"], "description": "Where to search."},
                "x": {"type": "integer", "description": "Horizontal viewport coordinate for click."},
                "y": {"type": "integer", "description": "Vertical viewport coordinate for click."},
                "delta": {"type": "integer", "description": "Vertical scroll in pixels. Positive is down."},
            },
            "required": ["action"],
        }
    elif name == "spotify":
        parameters = {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["play", "search", "open", "pause", "resume"]},
                "query": {"type": "string", "description": "Song title, artist, or playlist name."},
            },
            "required": ["action"],
        }
    else:
        parameters = {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    }


class OpenRouterModel:
    def __init__(self, api_key: str):
        self._api_key = api_key
        self.model = "openrouter/free"
        self.path = "/api/v1/chat/completions"

    def _connection(self):
        return HTTPSConnection("openrouter.ai", timeout=30)

    def _headers(self):
        return {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}

    def _extra_body(self) -> dict[str, object]:
        return {}

    async def decide(
        self,
        transcript: str,
        tools: Mapping[str, str],
        results: tuple[ToolResult, ...],
    ) -> ToolCall | Reply:
        return await asyncio.to_thread(self._complete, transcript, tools, results)

    def _complete(
        self,
        transcript: str,
        tools: Mapping[str, str],
        results: tuple[ToolResult, ...],
    ) -> ToolCall | Reply:
        prompt = SYSTEM_PROMPT
        if "browser" in tools:
            prompt += (
                " You have a shared browser tool named browser. When the user asks to search, "
                "call browser with action search, query set to the subject, and engine set to youtube "
                "for YouTube or web otherwise. Inspect again if the search page has not loaded. "
                "Leave the results page open unless the user asks to open a result. Summarize the "
                "search in one short sentence. If asked to play a specific video on YouTube, use youtube_play "
                "with the query. For requests to switch apps use switch and the app name. "
                "For a request to play, resume, or pause the current "
                "video, call browser with action play or pause and confirm the returned paused state. "
                "When asked to look at the browser "
                "or identify the current page, call browser with action inspect and answer in one short "
                "sentence using the returned title. When asked to go "
                "to a website, use action open. Use actual browser results before describing the page."
            )
        if "spotify" in tools:
            prompt += (
                " You have a spotify tool for music playback and search. When asked to play a song "
                "or music on Spotify, call spotify with action play and query set to the song and artist. "
                "Use action search for Spotify searches, open to open Spotify, and pause or resume for playback."
            )
        messages: list[dict[str, object]] = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": transcript},
        ]
        for index, result in enumerate(results, 1):
            call_id = f"call_{index}"
            messages.append({
                "role": "assistant",
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": result.call.name,
                        "arguments": json.dumps(dict(result.call.arguments)),
                    },
                }],
            })
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(result.output),
            })

        body: dict[str, object] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": 512,
            **self._extra_body(),
        }
        if tools:
            body["tools"] = [_tool_schema(name, desc) for name, desc in tools.items()]

        payload = json.dumps(body)
        connection = self._connection()
        try:
            connection.request("POST", self.path, payload, self._headers())
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError(f"Model server returned HTTP {response.status}")
            try:
                result = json.load(response)
            except json.JSONDecodeError as error:
                raise RuntimeError(f"{type(self).__name__} returned invalid JSON") from error
        finally:
            connection.close()

        label = type(self).__name__
        try:
            message = result["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(f"{label} returned no model reply") from None

        tool_calls = message.get("tool_calls")
        if tool_calls:
            try:
                function = tool_calls[0]["function"]
                name = function["name"]
                raw_args = function.get("arguments") or "{}"
                arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
                raise RuntimeError(f"{label} returned an invalid tool call") from error
            if not isinstance(arguments, dict):
                raise RuntimeError(f"{label} returned non-object tool arguments")
            return ToolCall(name, arguments)

        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError(f"{label} returned an empty model reply")
        return Reply(content.strip())


class OllamaModel(OpenRouterModel):
    """Use the same tool protocol with a loopback Ollama model."""

    def __init__(self, model: str):
        self.model = model
        self.path = "/v1/chat/completions"

    def _connection(self):
        return HTTPConnection("127.0.0.1", 11434, timeout=90)

    def _headers(self):
        return {"Content-Type": "application/json"}

    def _extra_body(self) -> dict[str, object]:
        return {"reasoning_effort": "none"}
