"""The sending window: timezones, wraparound, weekends, and when to look again."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from core.mail import window
from worker.handlers import sending


def _ws(**overrides: object) -> dict:
    return {
        "timezone": "Europe/London",
        "send_window_start": 9,
        "send_window_end": 17,
        "send_on_weekends": False,
        **overrides,
    }


# ─── Timezones ───────────────────────────────────────────────────────────────


def test_known_non_utc_zone_resolves() -> None:
    now = sending._workspace_now({"timezone": "Asia/Calcutta"})

    assert getattr(now.tzinfo, "key", "") == "Asia/Calcutta"
    assert now.utcoffset() == timedelta(hours=5, minutes=30)


def test_invalid_timezone_warns_before_falling_back(monkeypatch) -> None:
    warnings: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(
        window.log,
        "warning",
        lambda event, **fields: warnings.append((event, fields)),
    )

    now = sending._workspace_now({"timezone": "Not/A-Timezone"})

    assert now.utcoffset() == timedelta(0)
    assert warnings == [
        ("sending.timezone_fallback", {"timezone": "Not/A-Timezone", "fallback": "UTC"})
    ]


def test_any_iana_zone_is_accepted_not_just_a_shortlist() -> None:
    for zone in ("Pacific/Auckland", "Atlantic/Reykjavik", "America/Argentina/Ushuaia"):
        assert window.zone_for({"timezone": zone}).key == zone


# ─── The window itself ───────────────────────────────────────────────────────


def _at(hour: int, *, day: int = 8) -> datetime:
    # 8 September 2026 is a Tuesday; 12 is a Saturday.
    return datetime(2026, 9, day, hour, 0, tzinfo=window.zone_for(_ws()))


def test_a_plain_working_day_is_half_open() -> None:
    workspace = _ws(send_window_start=9, send_window_end=17)

    assert not window.is_open_at(workspace, _at(8))
    assert window.is_open_at(workspace, _at(9))
    assert window.is_open_at(workspace, _at(16))
    assert not window.is_open_at(workspace, _at(17))


def test_an_end_before_the_start_wraps_midnight_instead_of_being_rejected() -> None:
    workspace = _ws(send_window_start=20, send_window_end=4, send_on_weekends=True)

    assert window.is_open_at(workspace, _at(21))
    assert window.is_open_at(workspace, _at(23))
    assert window.is_open_at(workspace, _at(2))
    assert not window.is_open_at(workspace, _at(12))
    assert window.window_span(workspace) == 8


def test_the_same_hour_twice_means_around_the_clock() -> None:
    workspace = _ws(send_window_start=0, send_window_end=0, send_on_weekends=True)

    assert all(window.is_open_at(workspace, _at(hour)) for hour in range(24))
    assert window.window_span(workspace) == 24


def test_weekends_are_read_from_the_day_the_hour_belongs_to() -> None:
    overnight = _ws(send_window_start=20, send_window_end=4)

    assert window.is_open_at(overnight, _at(23, day=11))  # Friday 23:00, open
    assert not window.is_open_at(overnight, _at(1, day=12))  # Saturday 01:00, closed
    assert window.is_open_at(overnight, _at(1, day=11))  # Friday 01:00, open


def test_weekends_on_opens_saturday() -> None:
    assert not window.is_open_at(_ws(), _at(10, day=12))
    assert window.is_open_at(_ws(send_on_weekends=True), _at(10, day=12))


def test_describe_says_what_was_configured() -> None:
    assert window.describe(_ws()) == "09:00 to 17:00, weekdays"
    assert window.describe(_ws(send_window_start=20, send_window_end=4, send_on_weekends=True)) == (
        "20:00 to 04:00, every day"
    )
    assert window.describe(_ws(send_window_start=6, send_window_end=6)) == (
        "around the clock, weekdays"
    )


# ─── When to look again ──────────────────────────────────────────────────────


def test_a_closed_window_defers_to_the_hour_it_opens() -> None:
    workspace = _ws(send_window_start=9, send_window_end=17)
    # 06:30 UTC on a Tuesday is 07:30 in London, so the window opens in 90 minutes.
    now = datetime(2026, 9, 8, 6, 30, tzinfo=UTC)

    assert window.minutes_until_open(workspace, now=now) == 90


def test_friday_evening_waits_for_monday_when_weekends_are_off() -> None:
    workspace = _ws(send_window_start=9, send_window_end=17)
    # 18:00 UTC on Friday 11 September is 19:00 in London.
    now = datetime(2026, 9, 11, 18, 0, tzinfo=UTC)

    minutes = window.minutes_until_open(workspace, now=now)

    assert minutes == 62 * 60  # 19:00 Friday to 09:00 Monday
    opens_at = (now + timedelta(minutes=minutes)).astimezone(window.zone_for(workspace))
    assert opens_at.weekday() == 0 and opens_at.hour == 9


def test_an_around_the_clock_window_is_never_more_than_an_hour_away() -> None:
    workspace = _ws(send_window_start=0, send_window_end=0, send_on_weekends=True)
    now = datetime(2026, 9, 8, 3, 17, tzinfo=UTC)

    assert window.minutes_until_open(workspace, now=now) == 43


def test_not_before_holds_the_answer_past_a_moment_the_window_knows_nothing_about() -> None:
    workspace = _ws(send_window_start=9, send_window_end=17, send_on_weekends=True)
    now = datetime(2026, 9, 8, 10, 0, tzinfo=UTC)
    # The window is open now, but the cap does not reset until midnight UTC.
    reset = datetime(2026, 9, 9, 0, 0, tzinfo=UTC)

    minutes = window.minutes_until_open(workspace, not_before=reset, now=now)
    opens_at = now + timedelta(minutes=minutes)

    assert opens_at >= reset
    assert window.is_open_at(workspace, opens_at.astimezone(window.zone_for(workspace)))
