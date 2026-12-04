"""The sending window: when a workspace is allowed to put mail on the wire.

One rule, in one place, because two things read it. The send scheduler asks "may I send
right now, and if not, when may I?"; the reply negotiator asks the same question of a
future hour when it proposes meeting times, so a customer who does not email at 7am is
never made to offer a 7am call.

The window is a half open interval on a 24 hour clock, in the workspace's own timezone,
and it may wrap midnight:

    start < end   09 to 17   a working day
    start > end   20 to 04   overnight, crossing into the next day
    start == end  any hour   around the clock, no window at all

The weekday rule is read from the day each hour belongs to, not from the day the window
opened. With weekends off, Friday 23:00 sends and Saturday 01:00 does not.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog

log = structlog.get_logger(__name__)

DEFAULT_START = 9
DEFAULT_END = 17

# How far ahead `minutes_until_open` will look for the next open hour. Eight days covers
# the worst case, a workspace with weekends off asking on a Friday night, with room over.
SCAN_HOURS = 24 * 8


def zone_for(workspace: dict[str, Any] | None) -> ZoneInfo:
    """The workspace's timezone, falling back to UTC loudly rather than silently."""
    tz_name = (workspace or {}).get("timezone") or "UTC"
    try:
        return ZoneInfo(str(tz_name))
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("sending.timezone_fallback", timezone=tz_name, fallback="UTC")
        return ZoneInfo("UTC")


def now_in(workspace: dict[str, Any] | None) -> datetime:
    return datetime.now(UTC).astimezone(zone_for(workspace))


def window_hours(workspace: dict[str, Any] | None) -> tuple[int, int]:
    """The configured window, normalised onto a 24 hour clock."""
    row = workspace or {}
    start = row.get("send_window_start")
    end = row.get("send_window_end")
    start = DEFAULT_START if start is None else int(start)
    end = DEFAULT_END if end is None else int(end)
    return start % 24, end % 24


def window_span(workspace: dict[str, Any] | None) -> int:
    """How many hours long the window is. 24 when start and end are the same hour."""
    start, end = window_hours(workspace)
    return (end - start) % 24 or 24


def open_hours(workspace: dict[str, Any] | None) -> list[int]:
    """Every hour the window covers, in order from the hour it opens."""
    start, _ = window_hours(workspace)
    return [(start + offset) % 24 for offset in range(window_span(workspace))]


def is_open_at(workspace: dict[str, Any] | None, moment: datetime) -> bool:
    """Whether this local moment falls inside the window."""
    if workspace is None:
        return True
    if not workspace.get("send_on_weekends", False) and moment.weekday() >= 5:
        return False

    start, end = window_hours(workspace)
    if start == end:
        return True
    if start < end:
        return start <= moment.hour < end
    return moment.hour >= start or moment.hour < end


def is_open_now(workspace: dict[str, Any] | None) -> bool:
    return is_open_at(workspace, now_in(workspace))


def minutes_until_open(
    workspace: dict[str, Any] | None,
    *,
    not_before: datetime | None = None,
    now: datetime | None = None,
) -> int:
    """Minutes until the window is next open, walking forward one wall clock hour at a time.

    Coarse on purpose: the tick re-checks, so being early costs one wasted claim and being
    a few minutes late costs nothing. `not_before` holds the answer back past a moment that
    has nothing to do with the window, which is what the daily cap needs.
    """
    moment = (now or datetime.now(UTC)).astimezone(zone_for(workspace))
    probe = moment.replace(minute=0, second=0, microsecond=0)

    for _ in range(SCAN_HOURS):
        # Wall clock arithmetic, so a DST jump moves the hour rather than skipping it.
        probe += timedelta(hours=1)
        if not_before is not None and probe < not_before:
            continue
        if is_open_at(workspace, probe):
            elapsed = probe.astimezone(UTC) - moment.astimezone(UTC)
            return max(1, round(elapsed.total_seconds() / 60))

    # Unreachable with any window this module can express; a sane hold beats a crash.
    return 60


def describe(workspace: dict[str, Any] | None) -> str:
    """The window in words, for a log line or an operator screen."""
    start, end = window_hours(workspace)
    days = "every day" if (workspace or {}).get("send_on_weekends", False) else "weekdays"
    if start == end:
        return f"around the clock, {days}"
    return f"{start:02d}:00 to {end:02d}:00, {days}"
