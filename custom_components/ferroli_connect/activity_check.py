"""Tell the user (in Settings → Repairs) what is missing for heating up before arriving.

- A person followed with no location at all (no phone with the Home Assistant
  app, or location off): coming home can't work for them.
- A phone that only shares an approximate location (precise location off):
  getting closer can't be told apart from GPS noise.
- An Android phone without the detected activity (the app ships it off): it
  works, but much better with it.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

CHECK_EVERY = timedelta(hours=1)
# The hourly check can fire a moment before a full hour since the first one.
SLACK = timedelta(minutes=5)
STORAGE_VERSION = 1
# A phone that is off, asleep or out of coverage stops reporting for a while, and
# accuracy gets worse indoors: only warn when it lasts. Something switched off
# in the app (missing or disabled sensor) is warned about straight away.
GRACE = {
    "activity_off": timedelta(hours=12),
    "imprecise_location": timedelta(hours=6),
    "no_location": timedelta(hours=1),
}
ACTIVITY = "detected_activity"
# Approximate location (precise location off) reports an accuracy of a few km.
IMPRECISE_M = 1500


def _trackers(hass: HomeAssistant, person: str) -> list[str]:
    state = hass.states.get(person)
    if state is None:
        return []
    if person.startswith("device_tracker."):
        return [person]
    return list(state.attributes.get("device_trackers") or []) or (
        [state.attributes["source"]] if state.attributes.get("source") else []
    )


def phones_without_activity(hass: HomeAssistant, people: list[str]) -> dict[str, tuple[str, bool]]:
    """Android phones of these people with no detected activity.

    device id -> (name, switched off for sure). Not for sure: the sensor is on but
    hasn't reported (phone off or offline), which only matters if it lasts.
    """
    entities, devices = er.async_get(hass), dr.async_get(hass)
    missing: dict[str, tuple[str, bool]] = {}
    for person in people:
        for tracker in _trackers(hass, person):
            entry = entities.async_get(tracker)
            if entry is None or entry.platform != "mobile_app" or entry.device_id is None:
                continue
            device = devices.async_get(entry.device_id)
            if device is None or (device.manufacturer or "").lower() == "apple":
                continue  # iPhones have no such sensor
            activity = next(
                (
                    e
                    for e in er.async_entries_for_device(entities, device.id, True)
                    if e.domain == "sensor" and e.unique_id.endswith(ACTIVITY)
                ),
                None,
            )
            name = device.name_by_user or device.name or tracker
            if activity is None or activity.disabled_by is not None:
                missing[device.id] = (name, True)
                continue
            state = hass.states.get(activity.entity_id)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                missing[device.id] = (name, False)
    return missing


@callback
def _activity_changed(event_data) -> bool:
    return event_data["entity_id"].endswith(ACTIVITY)


def _location(hass: HomeAssistant, person: str) -> tuple[bool, list[str]]:
    """(has a location at all, trackers with only an approximate one)."""
    located, imprecise = False, []
    for tracker in _trackers(hass, person):
        state = hass.states.get(tracker)
        if state is None or state.attributes.get("latitude") is None:
            continue
        located = True
        accuracy = state.attributes.get("gps_accuracy")
        if isinstance(accuracy, (int, float)) and accuracy > IMPRECISE_M:
            imprecise.append(tracker)
    return located, imprecise


def _name(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    return state.name if state is not None else entity_id


def wanted_issues(hass: HomeAssistant, people: list[str]) -> dict[str, tuple[str, dict, timedelta]]:
    """issue id -> (translation key, placeholders, how long it must last first)."""
    issues: dict[str, tuple[str, dict, timedelta]] = {}
    for person in people:
        if hass.states.get(person) is None or person.startswith("binary_sensor."):
            continue  # not there yet, or a presence sensor without location by design
        located, imprecise = _location(hass, person)
        if not located:
            issues[f"no_location_{person}"] = (
                "no_location",
                {"person": _name(hass, person)},
                GRACE["no_location"],
            )
        for tracker in imprecise:
            issues[f"imprecise_{tracker}"] = (
                "imprecise_location",
                {"phone": _name(hass, tracker)},
                GRACE["imprecise_location"],
            )
    for device_id, (name, sure) in phones_without_activity(hass, people).items():
        grace = timedelta(0) if sure else GRACE["activity_off"]
        issues[f"activity_{device_id}"] = ("activity_off", {"phone": name}, grace)
    return issues


class ActivityCheck:
    """Keep the repair issues up to date (at start, hourly, and when sensors change).

    When each problem was first seen is stored, so a restart or reload doesn't
    start the wait over (it would never end for someone who restarts often).
    """

    def __init__(self, hass: HomeAssistant, entry_id: str, people: list[str]) -> None:
        self.hass = hass
        self.people = people
        self._raised: set[str] = set()
        self._since: dict[str, datetime] = {}  # issue id -> first seen, while it lasts
        self._store: Store[dict] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.activity_check"
        )
        self._unsubs: list[CALLBACK_TYPE] = []
        self._stopped = False

    async def async_start(self) -> None:
        if not self.people:
            await self._store.async_remove()
            return
        stored = (await self._store.async_load() or {}).get("since", {})
        for issue, when in stored.items():
            if (parsed := dt_util.parse_datetime(when)) is not None:
                self._since[issue] = parsed
        # Phones' locations are only there once Home Assistant has started: checking
        # before would forget what was being waited on.
        self._unsubs.append(async_at_started(self.hass, self._started))

    @callback
    def _started(self, _hass: HomeAssistant | None = None) -> None:
        if self._stopped:
            return
        self._unsubs += [
            async_track_time_interval(self.hass, self._check, CHECK_EVERY),
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._check),
            # A sensor just switched on in the app starts reporting a moment later.
            self.hass.bus.async_listen(
                EVENT_STATE_CHANGED, self._check, event_filter=_activity_changed
            ),
        ]
        self._check()

    @callback
    def async_stop(self) -> None:
        self._stopped = True
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for issue in self._raised:
            ir.async_delete_issue(self.hass, DOMAIN, issue)
        self._raised.clear()

    @callback
    def _check(self, _event: Event | None = None) -> None:
        now = dt_util.utcnow()
        found = wanted_issues(self.hass, self.people)
        since = {i: self._since.get(i, now) for i in found}
        if since != self._since:
            self._since = since
            self._store.async_delay_save(
                lambda: {"since": {i: t.isoformat() for i, t in self._since.items()}}, 0
            )
        wanted = {
            issue: (key, placeholders)
            for issue, (key, placeholders, grace) in found.items()
            if now - self._since[issue] >= grace - SLACK
        }
        for issue in self._raised - set(wanted):
            ir.async_delete_issue(self.hass, DOMAIN, issue)
        for issue, (key, placeholders) in wanted.items():
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=key,
                translation_placeholders=placeholders,
            )
        self._raised = set(wanted)
