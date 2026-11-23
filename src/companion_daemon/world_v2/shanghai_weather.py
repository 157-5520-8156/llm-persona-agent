from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from threading import RLock
import time
from typing import Callable

import httpx

_LOG = logging.getLogger(__name__)

SHANGHAI_LATITUDE = 31.2304
SHANGHAI_LONGITUDE = 121.4737
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_CACHE_TTL_SECONDS = 30 * 60
WEATHER_FETCH_TIMEOUT_SECONDS = 3.0
WEATHER_ENV_FLAG = "WORLD_V2_WEATHER_FETCH_ENABLED"

_WMO_WEATHER_LABELS: dict[int, str] = {
    0: "晴",
    1: "大部晴朗",
    2: "多云",
    3: "阴",
    45: "有雾",
    48: "雾凇",
    51: "毛毛雨",
    53: "小阵雨",
    55: "细密小雨",
    56: "轻冻毛毛雨",
    57: "冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "小冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "阵雨",
    81: "中阵雨",
    82: "强阵雨",
    85: "阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴小冰雹",
    99: "强雷阵雨伴冰雹",
}


@dataclass(frozen=True, slots=True)
class _WeatherCacheEntry:
    summary: str | None
    fetched_monotonic: float


_CACHE_LOCK = RLock()
_CACHE_ENTRY: _WeatherCacheEntry | None = None


def weather_fetch_enabled() -> bool:
    """Return whether live Shanghai weather fetching is enabled.

    Defaults to enabled in production. Automatically disabled during pytest runs
    unless ``WORLD_V2_WEATHER_FETCH_ENABLED`` is explicitly set, preventing
    unexpected live HTTP calls or flakiness in offline unit tests.
    """
    raw = os.environ.get(WEATHER_ENV_FLAG)
    if raw is not None and raw.strip() != "":
        normalized = raw.strip().lower()
        return normalized not in {"0", "false", "no", "off"}
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return True


def clear_shanghai_weather_cache() -> None:
    """Clear the in-process Shanghai weather TTL cache (for tests/diagnostics)."""
    global _CACHE_ENTRY
    with _CACHE_LOCK:
        _CACHE_ENTRY = None


def _wind_descriptor(wind_speed_kmh: float | None) -> str:
    if wind_speed_kmh is None:
        return ""
    if wind_speed_kmh < 6.0:
        return "无明显风"
    if wind_speed_kmh < 16.0:
        return "微风"
    if wind_speed_kmh < 29.0:
        return "和风"
    if wind_speed_kmh < 45.0:
        return "风较大"
    return "大风"


def _format_shanghai_weather(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    current = payload.get("current")
    if not isinstance(current, dict):
        return None
    temp_raw = current.get("temperature_2m")
    if not isinstance(temp_raw, (int, float)) or isinstance(temp_raw, bool):
        return None
    temp_c = round(float(temp_raw))

    weather_code = current.get("weather_code")
    sky = (
        _WMO_WEATHER_LABELS.get(int(weather_code), "阴晴不定")
        if isinstance(weather_code, (int, float)) and not isinstance(weather_code, bool)
        else ""
    )

    wind_raw = current.get("wind_speed_10m")
    wind_kmh = (
        float(wind_raw)
        if isinstance(wind_raw, (int, float)) and not isinstance(wind_raw, bool)
        else None
    )
    wind = _wind_descriptor(wind_kmh)

    parts = [f"上海当前约{temp_c}°C"]
    if sky:
        parts.append(sky)
    if wind:
        parts.append(wind)
    summary = "，".join(parts)

    daily = payload.get("daily")
    if isinstance(daily, dict):
        mins = daily.get("temperature_2m_min")
        maxs = daily.get("temperature_2m_max")
        if (
            isinstance(mins, list)
            and isinstance(maxs, list)
            and mins
            and maxs
            and isinstance(mins[0], (int, float))
            and not isinstance(mins[0], bool)
            and isinstance(maxs[0], (int, float))
            and not isinstance(maxs[0], bool)
        ):
            low_c = round(float(mins[0]))
            high_c = round(float(maxs[0]))
            summary += f"（今日{low_c}~{high_c}°C）"
    return summary


def _fetch_open_meteo_payload(*, timeout: float = WEATHER_FETCH_TIMEOUT_SECONDS) -> object:
    response = httpx.get(
        OPEN_METEO_FORECAST_URL,
        params={
            "latitude": SHANGHAI_LATITUDE,
            "longitude": SHANGHAI_LONGITUDE,
            "current": "temperature_2m,weather_code,wind_speed_10m",
            "daily": "temperature_2m_min,temperature_2m_max",
            "timezone": "Asia/Shanghai",
            "forecast_days": 1,
        },
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def get_shanghai_weather_summary(
    *,
    ttl_seconds: float = WEATHER_CACHE_TTL_SECONDS,
    timeout_seconds: float = WEATHER_FETCH_TIMEOUT_SECONDS,
    fetcher: Callable[[], object] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> str | None:
    """Return a concise objective Chinese physical weather string for Shanghai, or None.

    Read-only advisory physical coordinate with 30-minute in-process TTL cache.
    Fail-open: network/HTTP/parse errors NEVER raise or block callers.
    NEVER inject this live reading into the static inbound KV prompt prefix.
    """
    global _CACHE_ENTRY
    if not weather_fetch_enabled():
        return None
    now = clock()
    with _CACHE_LOCK:
        cached = _CACHE_ENTRY
        if cached is not None and (now - cached.fetched_monotonic) < ttl_seconds:
            return cached.summary

    summary: str | None = None
    try:
        payload = (
            fetcher()
            if fetcher is not None
            else _fetch_open_meteo_payload(timeout=timeout_seconds)
        )
        summary = _format_shanghai_weather(payload)
    except Exception as exc:
        _LOG.debug("shanghai weather advisory fetch skipped (fail-open): %s", exc)
        summary = None

    with _CACHE_LOCK:
        _CACHE_ENTRY = _WeatherCacheEntry(summary=summary, fetched_monotonic=clock())
    return summary


__all__ = [
    "OPEN_METEO_FORECAST_URL",
    "SHANGHAI_LATITUDE",
    "SHANGHAI_LONGITUDE",
    "WEATHER_CACHE_TTL_SECONDS",
    "WEATHER_ENV_FLAG",
    "clear_shanghai_weather_cache",
    "get_shanghai_weather_summary",
    "weather_fetch_enabled",
]
