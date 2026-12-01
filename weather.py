"""Live weather from Open-Meteo (free, no API key).

get_weather() returns the fields agreed with the recommendation team:
feels_like_temp, rain_chance and wind_speed, plus the same values per hour
for the next 12 hours. conditions() turns that into the weather labels the
outfit picker understands (Sunny, Hot, Cloudy, Windy, Rainy, Snowy, Cold).
Temperatures are in °F and wind in mph.
"""

import json
import ssl
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import certifi

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
CACHE_SECONDS = 600
FAILURE_SECONDS = 60   # after a failed lookup, don't retry (and wait again) for a minute

# WMO weather codes used by Open-Meteo.
CLEAR_CODES = {0, 1}
CLOUD_CODES = {2, 3, 45, 48}
RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
SNOW_CODES = {71, 73, 75, 77, 85, 86}

COLD_FEELS_LIKE = 45   # °F
HOT_FEELS_LIKE = 82    # °F
WINDY_SPEED = 20       # mph
RAIN_LIKELY = 50       # % chance
NEXT_HOURS = 6         # how far ahead rain and wind count for "today"

# Use certifi's certificates: the python.org installer on macOS ships without
# any, which makes every HTTPS request fail with CERTIFICATE_VERIFY_FAILED.
_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())

_cache = {}
_failures = {}


class WeatherError(Exception):
    """The weather service couldn't be reached or gave an unusable answer."""


def _get_json(url, params):
    request = Request(f"{url}?{urlencode(params)}", headers={"User-Agent": "closet-shuffle"})
    try:
        with urlopen(request, timeout=6, context=_SSL_CONTEXT) as response:
            return json.load(response)
    except (URLError, TimeoutError, OSError, ValueError) as error:
        raise WeatherError("Couldn't reach the weather service. Pick the weather manually for now.") from error


def find_city(name):
    """Look up a city. Returns {"name", "latitude", "longitude"} or None."""
    data = _get_json(GEOCODE_URL, {"name": name, "count": 1, "language": "en", "format": "json"})
    results = data.get("results") or []
    if not results:
        return None
    place = results[0]
    label = ", ".join(part for part in (place.get("name"), place.get("admin1"), place.get("country_code")) if part)
    return {"name": label, "latitude": place["latitude"], "longitude": place["longitude"]}


def get_weather(latitude, longitude):
    """Current weather plus the next 12 hours for a location (cached 10 minutes)."""
    key = (round(latitude, 2), round(longitude, 2))
    now = time.monotonic()
    cached = _cache.get(key)
    if cached and now - cached[0] < CACHE_SECONDS:
        return cached[1]
    failed = _failures.get(key)
    if failed and now - failed[0] < FAILURE_SECONDS:
        raise WeatherError(failed[1])

    try:
        result = _fetch_weather(latitude, longitude)
    except WeatherError as error:
        _failures[key] = (now, str(error))
        raise
    _failures.pop(key, None)
    _cache[key] = (now, result)
    return result


def _fetch_weather(latitude, longitude):
    data = _get_json(FORECAST_URL, {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "hourly": "apparent_temperature,precipitation_probability,weather_code,wind_speed_10m",
        "forecast_hours": 12,
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "timezone": "auto",
    })

    try:
        current = data["current"]
        hourly = data["hourly"]
        hours = [
            {
                "time": hourly["time"][i],
                "feels_like_temp": hourly["apparent_temperature"][i],
                "rain_chance": hourly["precipitation_probability"][i] or 0,
                "wind_speed": hourly["wind_speed_10m"][i],
                "weather_code": hourly["weather_code"][i],
            }
            for i in range(len(hourly["time"]))
        ]
        soon = hours[:NEXT_HOURS]
        result = {
            "temp": current["temperature_2m"],
            "feels_like_temp": current["apparent_temperature"],
            "rain_chance": max((hour["rain_chance"] for hour in soon), default=0),
            "wind_speed": max([current["wind_speed_10m"], *(hour["wind_speed"] for hour in soon)]),
            "weather_code": current["weather_code"],
            "hourly": hours,
        }
    except (KeyError, IndexError, TypeError) as error:
        raise WeatherError("The weather service sent an unexpected answer. Pick the weather manually.") from error
    return result


def conditions(weather):
    """Weather labels for the outfit picker, most important first (at most 3)."""
    soon = weather["hourly"][:NEXT_HOURS]
    codes = {weather["weather_code"], *(hour["weather_code"] for hour in soon)}
    labels = []

    if codes & SNOW_CODES:
        labels.append("Snowy")
    elif codes & RAIN_CODES or weather["rain_chance"] >= RAIN_LIKELY:
        labels.append("Rainy")

    if weather["feels_like_temp"] <= COLD_FEELS_LIKE:
        labels.append("Cold")
    elif weather["feels_like_temp"] >= HOT_FEELS_LIKE:
        labels.append("Hot")

    if weather["wind_speed"] >= WINDY_SPEED:
        labels.append("Windy")

    if not labels:
        labels.append("Sunny" if weather["weather_code"] in CLEAR_CODES else "Cloudy")
    return tuple(labels[:3])


def summary(weather):
    """One line such as '52°F (feels like 48°F) · 70% chance of rain · wind 12 mph'."""
    return (
        f"{round(weather['temp'])}°F (feels like {round(weather['feels_like_temp'])}°F)"
        f" · {round(weather['rain_chance'])}% chance of rain"
        f" · wind {round(weather['wind_speed'])} mph"
    )


def advice(weather):
    """Heads-ups from the hourly forecast that one label can't capture."""
    notes = []
    feels = [hour["feels_like_temp"] for hour in weather["hourly"]]
    if feels and max(feels) - min(feels) >= 15:
        notes.append(
            f"It goes from {round(min(feels))}°F to {round(max(feels))}°F over the next 12 hours,"
            " so wear a layer you can take off."
        )

    now_dry = weather["weather_code"] not in RAIN_CODES | SNOW_CODES
    later_wet = any(
        hour["rain_chance"] >= RAIN_LIKELY or hour["weather_code"] in RAIN_CODES | SNOW_CODES
        for hour in weather["hourly"][1:]
    )
    if now_dry and later_wet:
        notes.append("Rain or snow is likely later, so pick shoes that can handle it.")
    return notes
