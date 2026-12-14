"""Tell the user (in Settings → Repairs) what is missing for heating up before arriving.

- A person followed with no location at all (no phone with the Home Assistant
  app, or location off): coming home can't work for them.
- A phone that only shares an approximate location (precise location off):
  getting closer can't be told apart from GPS noise.
- An Android phone without the detected activity (the app ships it off): it
  works, but much better with it.
"""

from __future__ import annotations

from datetime import timedelta

from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval

from .const import DOMAIN

CHECK_EVERY = timedelta(hours=1)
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


def phones_without_activity(hass: HomeAssistant, people: list[str]) -> dict[str, str]:
    """Android phones (device id -> name) of these people with no detected activity."""
    entities, devices = er.async_get(hass), dr.async_get(hass)
    missing: dict[str, str] = {}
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
            state = hass.states.get(activity.entity_id) if activity else None
            if (
                activity is None
                or activity.disabled_by is not None
                or state is None
                or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            ):
                missing[device.id] = device.name_by_user or device.name or tracker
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


def wanted_issues(hass: HomeAssistant, people: list[str]) -> dict[str, tuple[str, dict]]:
    """issue id -> (translation key, placeholders)."""
    issues: dict[str, tuple[str, dict]] = {}
    for person in people:
        if hass.states.get(person) is None or person.startswith("binary_sensor."):
            continue  # not there yet, or a presence sensor without location by design
        located, imprecise = _location(hass, person)
        if not located:
            issues[f"no_location_{person}"] = ("no_location", {"person": _name(hass, person)})
        for tracker in imprecise:
            issues[f"imprecise_{tracker}"] = ("imprecise_location", {"phone": _name(hass, tracker)})
    for device_id, name in phones_without_activity(hass, people).items():
        issues[f"activity_{device_id}"] = ("activity_off", {"phone": name})
    return issues


class ActivityCheck:
    """Keep the repair issues up to date (at start, hourly, and when sensors change)."""

    def __init__(self, hass: HomeAssistant, people: list[str]) -> None:
        self.hass = hass
        self.people = people
        self._raised: set[str] = set()
        self._unsubs: list[CALLBACK_TYPE] = []

    @callback
    def async_start(self) -> None:
        if not self.people:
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
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for issue in self._raised:
            ir.async_delete_issue(self.hass, DOMAIN, issue)
        self._raised.clear()

    @callback
    def _check(self, _event: Event | None = None) -> None:
        wanted = wanted_issues(self.hass, self.people)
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
