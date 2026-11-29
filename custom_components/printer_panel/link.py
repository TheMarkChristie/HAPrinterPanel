"""One printer in Home Assistant: its entities (found again whenever the entity registry changes, so a rename is
followed), what the Printer page is told about it, the phone notifications when a print finishes, pauses, runs out of
filament or stops with an error (and when a print takes a spool low), the way to its Moonraker (for counting lines and
the pause at one), and its filament register. A pause or an error is told only once it has lasted: on the K2 Plus
error, paused and idle come and go while a print recovers, and it prints on afterwards."""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HassJob, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_point_in_time, async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (CONF_DEVICE, CONF_EVENTS, CONF_NOTIFY, CONF_QUIET, CONF_TITLE, COUNT_SUFFIX, DEFAULT_EVENTS, DEFAULT_TITLE,
                    DOMAIN, PAUSE_AT_LINE_SUFFIX, SOURCE_DOMAIN)
from .linepause import LinePause
from .moonraker import Moonraker, MoonrakerError
from .quiet import CANNOT_WAIT, held_with, is_quiet, morning, silent
from .printer import filament_event, filament_message, filament_used, message, print_event, print_name, resolve
from .register import OVER, FilamentRegister

_LOGGER = logging.getLogger(__name__)

HOLD = 90.0   # seconds before the phones are told of a pause or an error, so that one the print gets over is not told
PRINTING_AGAIN = ("printing", "processing", "self-testing")
AGAIN = 12 * 3600.0   # seconds after an error was told before one is told again with no print seen since: over a night


class PrinterLink:
    """The printer behind one Printer Panel entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, path: str) -> None:
        self.hass = hass
        self.entry = entry
        self.path = path
        self.map = self._resolve()
        self._unwatch: CALLBACK_TYPE | None = None
        self._missing_targets: set[str] = set()
        self._held: tuple[str, dict[str, Any], str] | None = None    # a pause or error not told yet: which, words, file
        self._hold_timer: CALLBACK_TYPE | None = None
        self._error_told: tuple[float, str] | None = None        # when, and of which file; None once it carries on or ends
        self._runout_told = False                                # told, and the filament has not changed since
        self._night: list[dict[str, Any]] = []                      # waiting for the quiet hours to end
        self._night_timer: CALLBACK_TYPE | None = None
        self._night_store: Store[list[dict[str, Any]]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.quiet")
        self.line_pause = LinePause(self)
        self.filament = FilamentRegister(self)

    @property
    def device_id(self) -> str:
        return str(self.entry.data[CONF_DEVICE])

    @property
    def title(self) -> str:
        return str(self.entry.options.get(CONF_TITLE) or DEFAULT_TITLE)

    def _resolve(self) -> dict[str, Any]:
        registry = er.async_get(self.hass)
        return resolve({"entity_id": e.entity_id, "unique_id": e.unique_id, "translation_key": e.translation_key,
                        "disabled_by": e.disabled_by}
                       for e in er.async_entries_for_device(registry, self.device_id, include_disabled_entities=True))

    def host(self) -> str | None:
        """The printer's address, from the Creality integration's entry for its device (which follows the printer)."""
        device = dr.async_get(self.hass).async_get(self.device_id)
        if device is None:
            return None
        # a device belongs to one config entry from Home Assistant 2026.10 (config_entry_id); before, to a set of them
        entry_ids = [device.config_entry_id] if hasattr(device, "config_entry_id") else list(device.config_entries)
        for entry_id in entry_ids:
            entry = self.hass.config_entries.async_get_entry(entry_id)
            if entry and entry.domain == SOURCE_DOMAIN and entry.data.get("host"):
                return str(entry.data["host"]).strip()
        return None

    def moonraker(self) -> Moonraker:
        if not (host := self.host()):
            raise MoonrakerError("no_host")
        return Moonraker(async_get_clientsession(self.hass), host)

    def _own(self) -> dict[str, str]:
        """This integration's own entities on the printer: Pause at G-code line, Count G-code lines (unless disabled)."""
        registry, found = er.async_get(self.hass), {}
        for what, platform, suffix in (("pause_at_line", "number", PAUSE_AT_LINE_SUFFIX), ("count_lines", "switch", COUNT_SUFFIX)):
            entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{self.device_id}_{suffix}")
            entry = registry.async_get(entity_id) if entity_id else None
            if entry and not entry.disabled_by:
                found[what] = entry.entity_id
        return found

    def describe(self) -> dict[str, Any]:
        """What the page needs to draw this printer: its entities, the CFS boxes and slots, and its names."""
        device = dr.async_get(self.hass).async_get(self.device_id)
        return {"entry_id": self.entry.entry_id, "title": self.title, "path": self.path, "device_id": self.device_id,
                "name": (device.name_by_user or device.name) if device else None, "model": device.model if device else None,
                **self.map, "entities": {**self.map["entities"], **self._own()}}

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Follow the printer's status and filament for notifications, and its entities for renames. Returns the stop."""
        self._watch()
        self.hass.async_create_task(self._restore_night(), "printer_panel held for the morning")
        stop_filament = self.filament.start()
        stop_registry = self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed)

        @callback
        def stop() -> None:
            stop_registry()
            stop_filament()
            self.line_pause.stop()
            self._drop_held()
            if self._night_timer:
                self._night_timer()
                self._night_timer = None
            if self._unwatch:
                self._unwatch()
                self._unwatch = None

        return stop

    @callback
    def _registry_changed(self, _event: Event) -> None:
        fresh = self._resolve()
        if fresh != self.map:
            self.map = fresh
            self._watch()
            self.filament.restart()

    @callback
    def _watch(self) -> None:
        if self._unwatch:
            self._unwatch()
            self._unwatch = None
        ids = [i for i in (self.map["entities"].get("status"), self.map["entities"].get("filament_status")) if i]
        if ids:
            self._unwatch = async_track_state_change_event(self.hass, ids, self._changed)

    @callback
    def _changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        before, after = (old.state if old else None), (new.state if new else None)
        if event.data["entity_id"] == self.map["entities"].get("status"):
            what = print_event(before, after)
            if after in PRINTING_AGAIN or after == "completed":
                self._drop_held()            # it carried on, or got to its end: nothing to tell
            if after == "stopped" and self._held and self._held[0] == "paused":
                self._drop_held()            # paused, then cancelled: nothing is paused. An error waiting is still told
            if after in PRINTING_AGAIN or after in OVER:
                self._error_told = None
            if after in OVER:                # not error or idle, which a print can get over
                self.line_pause.forget_lines()
                self.filament.settle(new)    # booked before the phones are told, so 'finished' can say what it used
        else:
            what = filament_event(before, after)
            if after != "runout":
                self._runout_told = False
        line = self.line_pause.take_fired() if what == "paused" else None
        if what and what in self._events() and self.entry.options.get(CONF_NOTIFY):
            if what == "error" or (what == "paused" and not line):    # a pause made at a line was asked for: told at once
                self._hold(what)
                return
            if what == "runout":
                self._runout_told = True
                if self._held and self._held[0] == "paused":
                    self._drop_held()        # this says why it paused; the pause would replace it on the phone
            self.hass.async_create_task(self._notify(what, line), f"printer_panel {what}")

    @callback
    def _hold(self, what: str) -> None:
        """A pause or an error: told in HOLD seconds, unless the print has carried on or finished by then (or, a pause,
        been cancelled). The wait runs from the first of them, so a printer going between error and idle cannot put it
        off."""
        file = self._print_file()
        if (what == "error" and self._same_trouble(file)) or (what == "paused" and self._runout_told):
            return
        if self._held is None or self._held[0] != what:     # worded now: gone idle, the printer says 0 % and no name
            self._held = (what, self.notification(what), file)
        if self._hold_timer is None:
            self._hold_timer = async_call_later(
                self.hass, HOLD, HassJob(self._tell_held, f"{DOMAIN} held notification", cancel_on_shutdown=True))

    @callback
    def _tell_held(self, _now: Any) -> None:
        self._hold_timer = None
        if self._held is None:
            return
        (what, payload, file), self._held = self._held, None
        if what == "error":
            self._error_told = (time.monotonic(), file)
        self.hass.async_create_task(self._send(what, payload), f"printer_panel {what}")

    def _print_file(self) -> str:
        """The name of the file the status is about, without its folders; empty when it says none."""
        status = self._state("status")
        return re.split(r"[\\/]", str((status.attributes.get("file") if status else None) or ""))[-1]

    def _same_trouble(self, file: str) -> bool:
        """An error has been told and the print has not carried on or ended since: another is not told, unless it is
        long after (AGAIN) or of another file."""
        if self._error_told is None:
            return False
        when, told = self._error_told
        return time.monotonic() - when < AGAIN and not (file and told and file != told)

    @callback
    def _drop_held(self) -> None:
        if self._hold_timer:
            self._hold_timer()
        self._hold_timer = self._held = None

    def _state(self, what: str):
        entity_id = self.map["entities"].get(what)
        return self.hass.states.get(entity_id) if entity_id else None

    def _picture(self) -> str | None:
        """The notification's picture: the print's own (the slicer's picture of the model), which loads whenever there is
        a print; else the camera's still, unless the Creality integration says the camera cannot take one. Not the camera
        first: a WebRTC camera's still comes through go2rtc and can take longer than the ten seconds Home Assistant gives
        it, and a phone that cannot fetch the picture shows none. An image entity's state is when its picture last
        changed, so after a restart it is unknown while the picture is there."""
        preview = self._state("preview")
        if preview and preview.state != STATE_UNAVAILABLE:
            return f"/api/image_proxy/{preview.entity_id}"
        camera = self._state("camera")
        if camera and camera.state != STATE_UNAVAILABLE and camera.attributes.get("snapshot_supported") is not False:
            return f"/api/camera_proxy/{camera.entity_id}"
        return None

    def notification(self, what: str, line: int | None = None) -> dict[str, Any]:
        """The notification for an event: its title, text and the phone app's extras (a picture of the print, and a tap
        that opens the Printer page). A pause this integration made at a line says the line."""
        status, material = self._state("status"), self._state("material")
        name = print_name(status.attributes.get("file") if status else None) \
            or print_name(material.attributes.get("gcode_file") if material else None)
        progress_state = self._state("progress")
        progress = progress_state.state if progress_state else (status.attributes.get("progress") if status else None)
        job_state = self._state("job_time")
        job = job_state.state if job_state else (status.attributes.get("job_time_s") if status else None)
        title, text = message("paused_line" if what == "paused" and line else what, self.hass.config.language, name,
                              progress, job, line)
        if what == "finished":
            last = self.filament.last_print_of(status.attributes.get("file") if status else None)
            text += filament_used(last, self.hass.config.currency, self.hass.config.language)
        data: dict[str, Any] = {"tag": f"printer_panel_{self.entry.entry_id}", "group": "printer",
                                "clickAction": f"/{self.path}", "url": f"/{self.path}"}
        if picture := self._picture():
            data["image"] = picture
        return {"title": title, "message": text, "data": data}

    @callback
    def filament_alerts(self, alerts: list[dict[str, Any]]) -> None:
        """Spools a print took low (10 % or less) or used up: each its own notification, under its own tag so it does not
        replace the print's."""
        if "filament_low" not in self._events() or not self.entry.options.get(CONF_NOTIFY):
            return
        for alert in alerts:
            title, text = filament_message(alert, self.hass.config.language)
            payload = {"title": title, "message": text,
                       "data": {"tag": f"printer_panel_{self.entry.entry_id}_{alert['stock']}", "group": "printer",
                                "clickAction": f"/{self.path}", "url": f"/{self.path}"}}
            self.hass.async_create_task(self._send("filament_low", payload), "printer_panel filament_low")

    async def _notify(self, what: str, line: int | None = None) -> None:
        await self._send(what, self.notification(what, line))

    def _events(self) -> list[str]:
        """The events to tell of. All of them only when none were ever chosen: unticking every one means none (an empty
        list read as "use the default" and sent all five; 28 Nov 2026 review, Q7-3)."""
        events = self.entry.options.get(CONF_EVENTS)
        return list(DEFAULT_EVENTS) if events is None else list(events)

    def _now(self):
        return dt_util.now()                                        # the house's own time

    async def _send(self, what: str, payload: dict[str, Any]) -> None:
        if self.entry.options.get(CONF_QUIET, True) and is_quiet(self._now()):
            if what not in CANNOT_WAIT:
                self._night = held_with(self._night, what, payload)
                await self._night_store.async_save(self._night)      # a restart in the night loses nothing
                self._wake_in_the_morning()
                return
            payload = silent(payload)
        await self._deliver(what, payload)

    async def _restore_night(self) -> None:
        saved = await self._night_store.async_load()
        for item in saved or []:
            if isinstance(item, dict) and isinstance(item.get("payload"), dict) and item.get("what"):
                self._night = held_with(self._night, str(item["what"]), item["payload"])
        if not self._night:
            return
        if self.entry.options.get(CONF_QUIET, True) and is_quiet(self._now()):
            self._wake_in_the_morning()
        else:
            await self._tell_the_night()

    @callback
    def _wake_in_the_morning(self) -> None:
        if self._night_timer is None:
            self._night_timer = async_track_point_in_time(
                self.hass, HassJob(self._morning, f"{DOMAIN} morning", cancel_on_shutdown=True), morning(self._now()))

    @callback
    def _morning(self, _now: Any) -> None:
        self._night_timer = None
        self.hass.async_create_task(self._tell_the_night(), "printer_panel morning")

    async def _tell_the_night(self) -> None:
        """What waited, sent now; each only if its event is still chosen."""
        held, self._night = self._night, []
        await self._night_store.async_remove()
        for item in held:
            if item["what"] in self._events():
                await self._deliver(item["what"], item["payload"])

    async def _deliver(self, what: str, payload: dict[str, Any]) -> None:
        for target in self.entry.options.get(CONF_NOTIFY) or []:
            if not self.hass.services.has_service("notify", target):
                if target not in self._missing_targets:
                    self._missing_targets.add(target)
                    _LOGGER.warning("Printer Panel: notify.%s does not exist; the %s notification was not sent there", target, what)
                continue
            self._missing_targets.discard(target)
            try:
                await self.hass.services.async_call("notify", target, payload, blocking=True)
            except Exception as err:  # noqa: BLE001  (one phone failing must not stop the others)
                _LOGGER.warning("Printer Panel: notify.%s refused the %s notification: %s", target, what, err)
