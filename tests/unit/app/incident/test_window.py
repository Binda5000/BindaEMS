"""Tests für das Zeitfenster des Vorfall-Pakets."""

from datetime import UTC, datetime, timedelta

import pytest

from bindaems.app.history.series import RAW_RETENTION
from bindaems.app.incident.window import MAX_SPAN, IncidentWindow, WindowError

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 20, tzinfo=UTC)


def test_naive_times_are_local_and_converted_to_utc() -> None:
    w = IncidentWindow.build(datetime(2026, 12, 5, 18, 0), datetime(2026, 12, 5, 19, 0), now=NOW)
    assert w.von == datetime(2026, 12, 5, 17, 0, tzinfo=UTC)
    assert w.bis == datetime(2026, 12, 5, 18, 0, tzinfo=UTC)


def test_aware_times_are_converted_to_utc() -> None:
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Tokyo")
    w = IncidentWindow.build(
        datetime(2026, 12, 5, 9, 0, tzinfo=tz), datetime(2026, 12, 5, 10, 0, tzinfo=tz), now=NOW
    )
    assert w.von == datetime(2026, 12, 5, 0, 0, tzinfo=UTC)


def test_span_over_seven_days_is_rejected() -> None:
    von = NOW - MAX_SPAN - timedelta(minutes=1)
    with pytest.raises(WindowError, match="höchstens 7 Tage"):
        IncidentWindow.build(von, NOW, now=NOW)


def test_exactly_seven_days_is_allowed() -> None:
    assert IncidentWindow.build(NOW - MAX_SPAN, NOW, now=NOW).bis - NOW + MAX_SPAN == MAX_SPAN


def test_von_not_before_bis_is_rejected() -> None:
    with pytest.raises(WindowError, match="vor dem Ende"):
        IncidentWindow.build(NOW, NOW, now=NOW)


def test_bis_in_future_is_cut_to_now() -> None:
    w = IncidentWindow.build(NOW - timedelta(hours=1), NOW + timedelta(hours=5), now=NOW)
    assert w.bis == NOW


def test_von_in_future_is_rejected() -> None:
    with pytest.raises(WindowError):
        IncidentWindow.build(NOW + timedelta(hours=1), NOW + timedelta(hours=2), now=NOW)


@pytest.mark.parametrize(
    ("hours", "res"), [(3, "roh"), (3.01, "10s"), (24, "10s"), (25, "1min"), (168, "1min")]
)
def test_resolution(hours: float, res: str) -> None:
    w = IncidentWindow.build(NOW - timedelta(hours=hours), NOW, now=NOW)
    assert w.resolution() == res


def test_use_long_rp_when_von_older_than_raw_retention() -> None:
    old = IncidentWindow(NOW - RAW_RETENTION - timedelta(hours=1), NOW - RAW_RETENTION)
    young = IncidentWindow(NOW - RAW_RETENTION + timedelta(hours=1), NOW)
    assert old.use_long_rp(NOW) is True
    assert young.use_long_rp(NOW) is False


def test_is_recent() -> None:
    assert IncidentWindow(NOW - timedelta(hours=2), NOW - timedelta(minutes=10)).is_recent(NOW)
    assert not IncidentWindow(NOW - timedelta(hours=2), NOW - timedelta(minutes=11)).is_recent(NOW)


def test_window_over_dst_fall_back() -> None:
    w = IncidentWindow.build(
        datetime(2026, 10, 25, 1, 30), datetime(2026, 10, 25, 3, 30), now=LATER
    )
    assert w.bis - w.von == timedelta(hours=3)
    assert w.file_name() == "bindaems-vorfall-2026-10-25-0130-bis-0330.zip"


def test_file_name_over_midnight() -> None:
    w = IncidentWindow.build(datetime(2026, 12, 5, 23, 30), datetime(2026, 12, 6, 0, 30), now=LATER)
    assert w.file_name() == "bindaems-vorfall-2026-12-05-2330-bis-2026-12-06-0030.zip"


def test_effective_resolution_is_one_minute_from_long_rp() -> None:
    old = IncidentWindow(
        NOW - RAW_RETENTION - timedelta(hours=2), NOW - RAW_RETENTION - timedelta(hours=1)
    )
    assert old.resolution() == "roh"
    assert old.effective_resolution(NOW) == "1min"
    young = IncidentWindow(NOW - timedelta(hours=2), NOW - timedelta(hours=1))
    assert young.effective_resolution(NOW) == "roh"
