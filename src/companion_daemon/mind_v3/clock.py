"""Mind v3 — Injectable Shanghai Clock abstraction (`Clock`, `SystemClock`, `FakeClock`)."""
from __future__ import annotations

from datetime import datetime, timedelta
import threading
from typing import Protocol, runtime_checkable
from zoneinfo import ZoneInfo

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _coerce_shanghai(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI_TZ)
    return dt.astimezone(SHANGHAI_TZ)


@runtime_checkable
class Clock(Protocol):
    """Protocol for clocks returning timezone-aware Asia/Shanghai datetimes."""

    def now(self) -> datetime: ...


class SystemClock:
    """Production wall-clock returning Asia/Shanghai aware datetimes."""

    def now(self) -> datetime:
        return datetime.now(SHANGHAI_TZ)


class FakeClock:
    """Deterministic controllable Asia/Shanghai clock for simulated-time evals and tests."""

    def __init__(self, initial: datetime | None = None) -> None:
        self._lock = threading.RLock()
        self._current: datetime = (
            _coerce_shanghai(initial) if initial is not None else SystemClock().now()
        )

    def now(self) -> datetime:
        with self._lock:
            return self._current

    def set(self, dt: datetime) -> datetime:
        coerced = _coerce_shanghai(dt)
        with self._lock:
            self._current = coerced
            return self._current

    def advance(
        self,
        delta: timedelta | None = None,
        *,
        days: float = 0.0,
        hours: float = 0.0,
        minutes: float = 0.0,
        seconds: float = 0.0,
        milliseconds: float = 0.0,
    ) -> datetime:
        step = delta if delta is not None else timedelta()
        if days or hours or minutes or seconds or milliseconds:
            step = step + timedelta(
                days=days,
                hours=hours,
                minutes=minutes,
                seconds=seconds,
                milliseconds=milliseconds,
            )
        with self._lock:
            self._current = (self._current + step).astimezone(SHANGHAI_TZ)
            return self._current


_DEFAULT_SYSTEM_CLOCK = SystemClock()


def now_shanghai() -> datetime:
    return _DEFAULT_SYSTEM_CLOCK.now()


def resolve_clock(clock: Clock | None = None) -> Clock:
    return clock if clock is not None else _DEFAULT_SYSTEM_CLOCK


__all__ = [
    "SHANGHAI_TZ",
    "Clock",
    "FakeClock",
    "SystemClock",
    "now_shanghai",
    "resolve_clock",
]
