"""Central-time display (Sprint 6): internal UTC, user-facing Central."""

from datetime import datetime, timezone

from core.timefmt import (fmt_central, fmt_clock_central, fmt_footer,
                          fmt_relative, from_epoch, now_utc, to_central)


def test_fmt_clock_central_summer():
    # 19:05 UTC on Jul 1 → 2:05 PM CDT (no leading zero on the hour).
    s = fmt_clock_central(datetime(2026, 7, 1, 19, 5, 0, tzinfo=timezone.utc))
    assert s == "2:05 PM CDT"


def test_fmt_clock_central_winter():
    s = fmt_clock_central(datetime(2026, 1, 1, 1, 5, 0, tzinfo=timezone.utc))
    assert s == "7:05 PM CST"  # 01:05 UTC − 6h = prior day 19:05


def test_summer_is_cdt():
    local = to_central(datetime(2026, 7, 1, 17, 0, 0, tzinfo=timezone.utc))
    assert local.tzname() == "CDT"
    assert local.utcoffset().total_seconds() == -5 * 3600
    assert local.hour == 12               # 17:00 UTC − 5h


def test_winter_is_cst():
    local = to_central(datetime(2026, 1, 1, 18, 0, 0, tzinfo=timezone.utc))
    assert local.tzname() == "CST"
    assert local.utcoffset().total_seconds() == -6 * 3600
    assert local.hour == 12               # 18:00 UTC − 6h


def test_dst_boundary_handled_automatically():
    # Spring-forward 2026 is 2026-03-08 02:00 local (08:00 UTC). Either side of
    # the transition reports the correct abbreviation.
    before = to_central(datetime(2026, 3, 8, 7, 59, tzinfo=timezone.utc))
    after = to_central(datetime(2026, 3, 8, 8, 1, tzinfo=timezone.utc))
    assert before.tzname() == "CST"
    assert after.tzname() == "CDT"


def test_naive_datetime_assumed_utc():
    naive = datetime(2026, 7, 1, 17, 0, 0)
    assert to_central(naive).hour == 12


def test_utc_storage_round_trips():
    dt = now_utc()
    back = to_central(dt).astimezone(timezone.utc)
    assert abs((back - dt).total_seconds()) < 1e-6


def test_from_epoch_round_trips():
    epoch = 1_780_000_000.0
    assert abs(from_epoch(epoch).timestamp() - epoch) < 1e-6


def test_fmt_central_string_shape():
    s = fmt_central(datetime(2026, 6, 13, 7, 14, 32, tzinfo=timezone.utc))
    assert s.startswith("2026-06-13")
    assert s.endswith("CDT")
    assert fmt_central(datetime(2026, 6, 13, 7, 14, 32, tzinfo=timezone.utc),
                       with_tz=False).endswith("AM")


def test_fmt_footer_compact():
    s = fmt_footer(datetime(2026, 6, 13, 11, 14, 31, tzinfo=timezone.utc))
    assert s == "Jun 13 6:14:31 AM CDT"


def test_fmt_relative_direction():
    future = now_utc().timestamp() + 2 * 86400 + 3600
    past = now_utc().timestamp() - 3 * 3600
    assert "in " in fmt_relative(from_epoch(future))
    assert "ago" in fmt_relative(from_epoch(past))
