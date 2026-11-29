"""A pause or an error is told only once it has lasted. On the K2 Plus error, paused and idle come and go while a print
recovers (Norway, 26 Oct 2026: a dozen times in one print), and it prints on afterwards. The time between the printer's
states is the test's own (freezer)."""
from __future__ import annotations

from typing import Any

import pytest

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

DOMAIN = "printer_panel"
FILE = "/mnt/UDISK/printer_data/gcodes/GTA 6 stand - Warden of Bacon_PLA_9h1m52s.gcode"
NAME = "GTA 6 stand - Warden of Bacon"
ERROR = f"{NAME} stopped with an error at 56 %."
PAUSED = f"{NAME} is paused at 56 %."
RUNOUT = f"{NAME}: the filament ran out at 56 %."


async def _add(hass: HomeAssistant, k2plus: dict[str, str]) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="K2Plus-235D", unique_id=k2plus["device_id"], data={"device_id": k2plus["device_id"]},
                            options={"title": "Printer", "notify": ["mobile_app_test"],
                                     "events": ["finished", "paused", "runout", "error"]})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
def printer(hass: HomeAssistant, k2plus, freezer):
    """The printer's status: set it, and let time pass."""

    class Printer:
        async def say(self, state: str, **attributes: Any) -> None:
            hass.states.async_set(k2plus["print_status"], state, {} if state == "unavailable" else {"file": FILE, **attributes})
            await hass.async_block_till_done()

        async def wait(self, seconds: float) -> None:
            freezer.tick(seconds)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

    return Printer()


def _texts(phone: list[dict[str, Any]]) -> list[str]:
    return [p["message"] for p in phone]


async def test_a_print_that_recovers_tells_nobody(hass: HomeAssistant, k2plus, phone, printer) -> None:
    """The states of Norway's print of 26 Oct 2026, as in test_filament, 20 seconds apart: it printed on after each."""
    await _add(hass, k2plus)
    for state in ("printing", "printing", "printing", "unavailable", "printing", "idle", "error", "unavailable", "idle",
                  "printing", "printing", "error", "paused", "idle", "printing", "error", "printing", "processing", "stopped"):
        await printer.say(state)
        await printer.wait(20)
    await printer.wait(600)
    assert _texts(phone) == []


@pytest.mark.parametrize("afterwards", [None, "stopped", "idle", "paused", "unavailable"])
async def test_an_error_the_print_does_not_get_over_is_told_90_seconds_on(
        hass: HomeAssistant, k2plus, phone, printer, afterwards) -> None:
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("error")
    assert _texts(phone) == []
    if afterwards:      # gone idle or away, the printer says nothing of the print: the words are those of the error's time
        hass.states.async_set(k2plus["print_progress"], "0")
        await printer.say(afterwards, file="")
    await printer.wait(88)
    assert _texts(phone) == []
    await printer.wait(3)
    assert _texts(phone) == [ERROR]
    assert phone[0]["data"]["clickAction"] == "/printer" and phone[0]["data"]["url"] == "/printer"
    assert phone[0]["data"]["tag"].startswith("printer_panel_") and phone[0]["data"]["image"]
    await printer.wait(600)
    assert len(phone) == 1


async def test_an_error_going_to_idle_and_back_is_not_put_off_nor_told_twice(hass: HomeAssistant, k2plus, phone, printer) -> None:
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("error")
    await printer.wait(60)
    await printer.say("idle")
    await printer.say("error")
    await printer.wait(31)
    assert _texts(phone) == [ERROR], "91 s after the first"
    for _ in range(4):
        await printer.say("idle")
        await printer.say("error")
        await printer.wait(300)
    assert _texts(phone) == [ERROR], "it has not printed since: the same trouble"
    await printer.say("printing")
    await printer.say("error")
    await printer.wait(91)
    assert _texts(phone) == [ERROR, ERROR], "it printed on and stopped again: told"


@pytest.mark.parametrize("over", ["stopped", "completed"])
async def test_the_next_prints_error_is_told(hass: HomeAssistant, k2plus, phone, printer, over) -> None:
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("error")
    await printer.wait(91)
    await printer.say(over)
    await printer.say("idle")
    await printer.say("error")
    await printer.wait(91)
    assert _texts(phone) == [ERROR, ERROR]


async def test_a_pause_resumed_is_not_told_and_one_that_stays_is(hass: HomeAssistant, k2plus, phone, printer) -> None:
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("paused")
    await printer.wait(60)
    await printer.say("printing")
    await printer.wait(600)
    assert _texts(phone) == []
    await printer.say("paused")
    await printer.wait(88)
    assert _texts(phone) == []
    await printer.wait(3)
    assert _texts(phone) == [PAUSED]
    assert phone[0]["data"]["clickAction"] == "/printer" and phone[0]["data"]["url"] == "/printer"


async def test_a_pause_that_turns_into_an_error_is_told_once_as_the_error(hass: HomeAssistant, k2plus, phone, printer) -> None:
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("paused")
    await printer.wait(30)
    await printer.say("error")
    await printer.wait(61)
    assert _texts(phone) == [ERROR]


async def test_finishing_inside_the_wait_tells_only_finished(hass: HomeAssistant, k2plus, phone, printer) -> None:
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("paused")
    await printer.say("completed")
    await printer.wait(600)
    assert len(phone) == 1 and phone[0]["message"].startswith(f"{NAME} is finished")


@pytest.mark.parametrize("pause_first", [True, False])
async def test_running_out_is_told_at_once_and_its_pause_does_not_replace_it(
        hass: HomeAssistant, k2plus, phone, printer, pause_first) -> None:
    await _add(hass, k2plus)
    filament = k2plus["filament_status"]
    hass.states.async_set(filament, "normal")
    await printer.say("printing")
    if pause_first:
        await printer.say("paused")
    hass.states.async_set(filament, "runout")
    await hass.async_block_till_done()
    if not pause_first:
        await printer.say("paused")
    assert _texts(phone) == [RUNOUT]
    await printer.wait(600)
    assert _texts(phone) == [RUNOUT]
    hass.states.async_set(filament, "normal")
    await printer.say("printing")
    await printer.say("paused")
    await printer.wait(91)
    assert _texts(phone) == [RUNOUT, PAUSED], "a later pause is told again"


async def test_unloading_drops_what_was_waiting(hass: HomeAssistant, k2plus, phone, printer) -> None:
    entry = await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("error")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await printer.wait(600)
    assert _texts(phone) == []


async def test_error_and_idle_keep_the_prints_lines_and_its_end_lets_them_go(hass: HomeAssistant, k2plus, phone, printer) -> None:
    """The lines are the whole G-code file read from the printer (about 13 MB): not again after each passing error."""
    entry = await _add(hass, k2plus)
    pause = entry.runtime_data.line_pause
    for state in ("error", "idle"):
        await printer.say("printing")
        pause._index = kept = ("a.gcode", 1, object())
        await printer.say(state)
        assert pause._index is kept, state
    for state in ("stopped", "completed"):
        await printer.say("printing")
        pause._index = ("a.gcode", 1, object())
        await printer.say(state)
        assert pause._index is None, state


async def test_a_pause_then_cancelled_is_not_told(hass: HomeAssistant, k2plus, phone, printer) -> None:
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("paused")
    await printer.wait(20)
    await printer.say("stopped")
    await printer.wait(20)
    await printer.say("idle")
    await printer.wait(600)
    assert _texts(phone) == []


async def test_an_error_after_a_pause_then_cancelled_is_still_told(hass: HomeAssistant, k2plus, phone, printer) -> None:
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("paused")
    await printer.say("error")
    await printer.say("stopped")
    await printer.say("idle")
    await printer.wait(91)
    assert _texts(phone) == [ERROR]


@pytest.mark.parametrize(("hours", "told"), [(11, 1), (13, 2), (72, 2)])
async def test_a_later_error_with_no_print_seen_between_is_told_after_12_hours(
        hass: HomeAssistant, k2plus, phone, printer, hours, told) -> None:
    """Switched off after an error and on again later: a new fault, with no printing, finished or stopped between."""
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("error")
    await printer.wait(91)
    await printer.say("unavailable")
    await printer.wait(hours * 3600)
    await printer.say("idle")
    await printer.say("error")
    await printer.wait(600)
    assert _texts(phone) == [ERROR] * told


async def test_a_night_of_error_and_idle_is_told_once(hass: HomeAssistant, k2plus, phone, printer) -> None:
    """The 12 hours run from the alert, and the quiet ones in between do not start them again or add to them."""
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("error")
    await printer.wait(91)
    for _ in range(22):               # every half hour for 11 hours, the file said and unsaid
        await printer.wait(1800)
        await printer.say("idle", file="")
        await printer.say("error", file="")
        await printer.say("idle")
        await printer.say("error", file=FILE.rsplit("/", 1)[-1])     # the same file, without its folders
    await printer.wait(600)
    assert _texts(phone) == [ERROR]
    await printer.wait(3600)
    await printer.say("idle")
    await printer.say("error")
    await printer.wait(91)
    assert _texts(phone) == [ERROR, ERROR], "more than 12 hours after the one told"


async def test_an_error_of_another_file_is_told_without_waiting(hass: HomeAssistant, k2plus, phone, printer) -> None:
    await _add(hass, k2plus)
    await printer.say("printing")
    await printer.say("error")
    await printer.wait(91)
    await printer.say("idle")
    await printer.say("error", file="/mnt/UDISK/printer_data/gcodes/Lid_PLA_45m.gcode")
    await printer.wait(91)
    assert _texts(phone) == [ERROR, "Lid stopped with an error at 56 %."]
