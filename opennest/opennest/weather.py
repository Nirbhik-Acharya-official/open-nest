"""Local weather lookup tool using Open-Meteo (no API key required)."""

import asyncio
import json
from collections.abc import Mapping
from urllib.parse import quote
from urllib.request import urlopen

from opennest.runtime import Tool

WMO_CONDITIONS = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "foggy",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "slight rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "slight snow",
    73: "moderate snow",
    75: "heavy snow",
    77: "snow grains",
    80: "slight rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with slight hail",
    99: "thunderstorm with heavy hail",
}


def _fetch_json(url: str) -> dict:
    with urlopen(url, timeout=15) as response:
        return json.load(response)


def _lookup_weather(location: str) -> dict[str, object]:
    query = quote(location.strip())
    geo_url = f"https://geocoding-api.open-meteo.com/v1/search?name={query}&count=1&language=en&format=json"
    geo = _fetch_json(geo_url)
    results = geo.get("results") or []
    if not results:
        return {"error": f"Could not find location: {location}"}
    place = results[0]
    lat = place["latitude"]
    lon = place["longitude"]
    resolved = place.get("name", location)
    admin = place.get("admin1")
    if admin:
        resolved = f"{resolved}, {admin}"

    forecast_url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m"
        "&temperature_unit=fahrenheit&wind_speed_unit=mph&timezone=auto"
    )
    forecast = _fetch_json(forecast_url)
    current = forecast["current"]
    code = int(current["weather_code"])
    return {
        "location": resolved,
        "temperature_f": round(current["temperature_2m"]),
        "feels_like_f": round(current["apparent_temperature"]),
        "condition": WMO_CONDITIONS.get(code, f"weather code {code}"),
        "wind_mph": round(current["wind_speed_10m"]),
    }


async def get_weather(arguments: Mapping[str, object]) -> dict[str, object]:
    location = arguments.get("location")
    if not isinstance(location, str) or not location.strip():
        return {"error": "get_weather requires a non-empty 'location' string."}
    try:
        return await asyncio.to_thread(_lookup_weather, location)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        return {"error": f"Could not fetch weather for {location}: {error}"}


WEATHER_TOOL = Tool(
    description='Get the current weather for a city or place. Arguments: {"location": "<city name>"}.',
    run=get_weather,
)
