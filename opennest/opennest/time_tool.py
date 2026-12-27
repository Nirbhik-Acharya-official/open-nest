"""Local time lookup tool using Open-Meteo geocoding and system timezone data."""

import asyncio
import json
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import quote
from urllib.request import urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from opennest.runtime import Tool


def _lookup_time(location: str) -> dict[str, str]:
    query = quote(location.strip())
    geo_url = f"https://geocoding-api.open-meteo.com/v1/search?name={query}&count=1&language=en&format=json"
    with urlopen(geo_url, timeout=15) as response:
        geo = json.load(response)
    results = geo.get("results") or []
    if not results:
        return {"error": f"Could not find location: {location}"}
    place = results[0]
    tz_name = place.get("timezone")
    if not tz_name:
        return {"error": f"No timezone found for location: {location}"}
    resolved = place.get("name", location)
    admin = place.get("admin1")
    if admin:
        resolved = f"{resolved}, {admin}"
    now = datetime.now(ZoneInfo(tz_name))
    return {
        "location": resolved,
        "timezone": tz_name,
        "local_time": now.strftime("%I:%M %p").lstrip("0"),
        "date": now.strftime("%A, %B %d, %Y"),
    }


async def get_time(arguments: Mapping[str, object]) -> dict[str, str]:
    location = arguments.get("location")
    if not isinstance(location, str) or not location.strip():
        return {"error": "get_time requires a non-empty 'location' string."}
    try:
        return await asyncio.to_thread(_lookup_time, location)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, ZoneInfoNotFoundError) as error:
        return {"error": f"Could not fetch time for {location}: {error}"}


TIME_TOOL = Tool(
    description='Get the current local time for a city or place. Arguments: {"location": "<city name>"}.',
    run=get_time,
)
