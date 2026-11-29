"""Quiet hours (28 Nov 2026 review, Q7-2): at night a finished print and a low spool wait for the morning, and what
cannot wait (the filament ran out, an error, a pause) is sent without a sound. Pure Python."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .const import QUIET_HOURS

CANNOT_WAIT = ("runout", "error", "paused")


def is_quiet(now: datetime, hours: tuple[int, int] = QUIET_HOURS) -> bool:
    """Whether [now], in the house's own time, is in the quiet hours."""
    start, end = hours
    return now.hour >= start or now.hour < end


def morning(now: datetime, hours: tuple[int, int] = QUIET_HOURS) -> datetime:
    """When the quiet hours that [now] is in end."""
    end = now.replace(hour=hours[1], minute=0, second=0, microsecond=0)
    return end if end > now else end + timedelta(days=1)


def silent(payload: dict[str, Any]) -> dict[str, Any]:
    """The notification without a sound: its own low channel on Android, passive on an iPhone."""
    data = {**(payload.get("data") or {}), "channel": "Printer, quiet hours", "importance": "low",
            "push": {"interruption-level": "passive"}}
    return {**payload, "data": data}


def held_with(held: list[dict[str, Any]], what: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The held notifications with one more: a later one under the same tag replaces the earlier, as on the phone."""
    tag = (payload.get("data") or {}).get("tag")
    return [h for h in held if (h["payload"].get("data") or {}).get("tag") != tag] + [{"what": what, "payload": payload}]
