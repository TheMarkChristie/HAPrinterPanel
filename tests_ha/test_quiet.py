"""Quiet hours and "no events" (28 Nov 2026 review, Q7-2 and Q7-3) in a real Home Assistant."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.core import HomeAssistant

from custom_components.printer_panel import link as link_module
from custom_components.printer_panel.const import CONF_EVENTS, CONF_NOTIFY, CONF_QUIET
from custom_components.printer_panel.quiet import held_with, is_quiet, morning, silent

from test_panel import _add


def test_quiet_hours_are_22_to_7():
    at = lambda h, m=0: datetime(2026, 11, 30, h, m, tzinfo=timezone.utc)  # noqa: E731
    assert [is_quiet(at(h)) for h in (21, 22, 23, 0, 6, 7, 12)] == [False, True, True, True, True, False, False]
    assert morning(at(23, 30)) == at(7) + timedelta(days=1) and morning(at(3)) == at(7)
    held = held_with([], "finished", {"title": "a", "data": {"tag": "t"}})
    held = held_with(held, "finished", {"title": "b", "data": {"tag": "t"}})
    assert [h["payload"]["title"] for h in held] == ["b"]
    assert silent({"data": {"tag": "t"}})["data"]["importance"] == "low"


async def _set(hass: HomeAssistant, entry, **options: Any):
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    await hass.async_block_till_done()
    return entry.runtime_data


async def test_quiet_night_holds_what_can_wait_and_sends_the_rest_without_a_sound(hass: HomeAssistant, k2plus, phone, monkeypatch) -> None:
    clock = [datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc)]
    monkeypatch.setattr(link_module.PrinterLink, "_now", lambda self: clock[0])
    entry = await _add(hass, k2plus)
    link = await _set(hass, entry, **{CONF_NOTIFY: ["mobile_app_test"], CONF_QUIET: True})
    del phone[:]
    await link._send("finished", {"title": "3D printer", "message": "done", "data": {"tag": "p"}})
    await link._send("runout", {"title": "3D printer", "message": "ran out", "data": {"tag": "p"}})
    await hass.async_block_till_done()
    assert [c["message"] for c in phone] == ["ran out"] and phone[0]["data"]["importance"] == "low"
    clock[0] = datetime(2026, 12, 1, 7, 0, 1, tzinfo=timezone.utc)
    await link._tell_the_night()
    await hass.async_block_till_done()
    assert [c["message"] for c in phone] == ["ran out", "done"]
    link = await _set(hass, entry, **{CONF_QUIET: False})
    clock[0] = datetime(2026, 12, 1, 23, 30, tzinfo=timezone.utc)
    await link._send("finished", {"title": "3D printer", "message": "loud", "data": {"tag": "p"}})
    await hass.async_block_till_done()
    assert phone[-1]["message"] == "loud" and "importance" not in phone[-1]["data"]


async def test_quiet_and_no_events_means_none(hass: HomeAssistant, k2plus, phone) -> None:
    entry = await _add(hass, k2plus)
    link = await _set(hass, entry, **{CONF_NOTIFY: ["mobile_app_test"], CONF_EVENTS: []})
    assert link._events() == []
    del phone[:]
    link.filament_alerts([{"stock": "1", "kind": "low"}])
    await hass.async_block_till_done()
    assert phone == []
