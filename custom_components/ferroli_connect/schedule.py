"""Human-friendly text format for the thermostat's weekly programme.

The thermostat stores, per day, 48 half-hour slots, each one of three levels
(T1 frost, T2 eco, T3 comfort). Here a day is written as the times where the
level changes, e.g.::

    00:00 eco, 06:30 comfort, 08:30 frost, 17:00 comfort, 22:30 eco

The first entry must be 00:00 and times must fall on the hour or half hour.
A raw string of 48 digits (0 frost, 1 eco, 2 comfort) is accepted too.
"""

from __future__ import annotations

import re

from .protocol import LEVEL_COMFORT, LEVEL_ECO, LEVEL_FROST, SLOTS_PER_DAY

LEVEL_NAMES = {LEVEL_FROST: "frost", LEVEL_ECO: "eco", LEVEL_COMFORT: "comfort"}
_LEVEL_ALIASES = {
    "frost": LEVEL_FROST,
    "t1": LEVEL_FROST,
    "0": LEVEL_FROST,
    "eco": LEVEL_ECO,
    "economy": LEVEL_ECO,
    "t2": LEVEL_ECO,
    "1": LEVEL_ECO,
    "comfort": LEVEL_COMFORT,
    "t3": LEVEL_COMFORT,
    "2": LEVEL_COMFORT,
}

# Day order used by the thermostat (flag 0x101D + day)
DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]

MAX_TEXT = 255  # Home Assistant state length limit
_ENTRY = re.compile(r"^(\d{1,2}):(\d{2})\s+(\S+)$")


class ScheduleError(ValueError):
    """The text could not be turned into a day programme."""


def _time(slot: int) -> str:
    return f"{slot // 2:02d}:{30 * (slot % 2):02d}"


def slots_to_text(slots: list[int]) -> str:
    """48 levels -> '00:00 eco, 06:30 comfort, …' (raw digits if too long)."""
    parts: list[str] = []
    previous = None
    for slot, level in enumerate(slots):
        if level != previous:
            parts.append(f"{_time(slot)} {LEVEL_NAMES.get(level, str(level))}")
            previous = level
    text = ", ".join(parts)
    return text if len(text) <= MAX_TEXT else "".join(map(str, slots))


def text_to_slots(text: str) -> list[int]:
    """Inverse of slots_to_text."""
    text = text.strip()
    if re.fullmatch(r"[0-2]{48}", text):
        return [int(c) for c in text]
    points: list[tuple[int, int]] = []
    for raw in filter(None, (p.strip() for p in re.split(r"[,;\n]", text))):
        match = _ENTRY.match(raw)
        if not match:
            raise ScheduleError(f"'{raw}' is not 'HH:MM level'")
        hour, minute, name = int(match[1]), int(match[2]), match[3].lower()
        if minute not in (0, 30) or not 0 <= hour <= 23:
            raise ScheduleError(f"'{raw}': use whole or half hours (00:00 to 23:30)")
        if name not in _LEVEL_ALIASES:
            raise ScheduleError(f"'{raw}': level must be comfort, eco or frost")
        points.append((hour * 2 + minute // 30, _LEVEL_ALIASES[name]))
    if not points:
        raise ScheduleError("empty schedule")
    points.sort()
    if points[0][0] != 0:
        raise ScheduleError("the first entry must be at 00:00")
    slots: list[int] = []
    for i, (start, level) in enumerate(points):
        end = points[i + 1][0] if i + 1 < len(points) else SLOTS_PER_DAY
        slots += [level] * (end - start)
    return slots
