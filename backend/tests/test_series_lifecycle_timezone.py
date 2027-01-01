"""The Collective's own clock decides when a Series has finished.

``EventSeries.starts_at``/``ends_at`` are calendar markers — set from a
bare ``<input type="date">`` and stored as ``YYYY-MM-DDT00:00:00`` /
``YYYY-MM-DDT23:59:59`` with no zone of their own. They mean "the last
moment of this calendar day, in the Collective's own timezone" — not a
UTC instant. ``classify_series`` used to compare that marker straight
against ``datetime.utcnow()``, which answers a different question.

For EMBODY (Australia/Melbourne, ahead of UTC) that bug ran *late*: a
term ending 23:59:59 local is already 12:59:59 UTC the same day, so the
naive comparison kept calling it "running" for several more hours after
it had genuinely finished — the reported bug, Term 4 2026 still showing
as upcoming. A Collective behind UTC gets the opposite error, running
*early*: its 23:59:59 falls on the next UTC day, so the naive
comparison calls the term finished hours before it actually has.

This file pins the fix: ``classify_series(..., timezone=...)`` reads
``now`` on the Collective's own clock before comparing it against the
calendar markers, for a zone ahead of UTC (Melbourne, across both its
daylight-saving states) and one behind it, at the exact boundary where
a term passes from running to completed.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_series_lifecycle_timezone.py
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.services.series_lifecycle import classify_series


# ---------------------------------------------------------------------------
# Australia/Melbourne — ahead of UTC, and the zone that changes offset
# across the year (AEDT +11 in summer, AEST +10 in standard time).
# ---------------------------------------------------------------------------


class TestMelbourneDaylightSaving:
    """EMBODY's own zone, both times of year."""

    # A term ending 31 Dec 2026, 23:59:59 *local*. In December,
    # Melbourne runs AEDT (UTC+11), so that local instant is
    # 2026-12-31T12:59:59Z.
    ENDS_AT_DST = datetime(2026, 12, 31, 23, 59, 59)
    TRUE_FINISH_UTC_DST = datetime(2026, 12, 31, 12, 59, 59)

    def test_still_running_one_second_before_the_local_end_instant(self):
        now = self.TRUE_FINISH_UTC_DST - timedelta(seconds=1)
        assert classify_series(
            status="published", starts_at=None, ends_at=self.ENDS_AT_DST,
            now=now, timezone="Australia/Melbourne",
        ) == "running"

    def test_completed_one_second_after_the_local_end_instant(self):
        now = self.TRUE_FINISH_UTC_DST + timedelta(seconds=1)
        assert classify_series(
            status="published", starts_at=None, ends_at=self.ENDS_AT_DST,
            now=now, timezone="Australia/Melbourne",
        ) == "completed"

    def test_the_naive_utc_comparison_would_have_been_wrong_here(self):
        """Pin the actual reported bug: at the true local finish
        instant plus a couple of hours — well past the real end —
        the old UTC-numeric comparison still read "running" because
        the UTC clock had not yet reached 23:59:59 that day."""
        now = self.TRUE_FINISH_UTC_DST + timedelta(hours=2)
        naively_still_running = not (self.ENDS_AT_DST < now)
        assert naively_still_running, "expected the old comparison to be wrong"
        assert classify_series(
            status="published", starts_at=None, ends_at=self.ENDS_AT_DST,
            now=now, timezone="Australia/Melbourne",
        ) == "completed"

    # A term ending 30 Jun 2026, 23:59:59 local. In June, Melbourne
    # runs AEST (UTC+10) — standard time, no daylight saving.
    ENDS_AT_STD = datetime(2026, 6, 30, 23, 59, 59)
    TRUE_FINISH_UTC_STD = datetime(2026, 6, 30, 13, 59, 59)

    def test_still_running_one_second_before_standard_time_end(self):
        now = self.TRUE_FINISH_UTC_STD - timedelta(seconds=1)
        assert classify_series(
            status="published", starts_at=None, ends_at=self.ENDS_AT_STD,
            now=now, timezone="Australia/Melbourne",
        ) == "running"

    def test_completed_one_second_after_standard_time_end(self):
        now = self.TRUE_FINISH_UTC_STD + timedelta(seconds=1)
        assert classify_series(
            status="published", starts_at=None, ends_at=self.ENDS_AT_STD,
            now=now, timezone="Australia/Melbourne",
        ) == "completed"


# ---------------------------------------------------------------------------
# A zone behind UTC — the opposite-direction error.
# ---------------------------------------------------------------------------


class TestAZoneBehindUtc:
    """America/Los_Angeles, winter (PST, UTC-8) — the naive comparison
    runs early here rather than late."""

    ENDS_AT = datetime(2026, 12, 31, 23, 59, 59)
    TRUE_FINISH_UTC = datetime(2027, 1, 1, 7, 59, 59)

    def test_still_running_one_second_before_the_local_end_instant(self):
        now = self.TRUE_FINISH_UTC - timedelta(seconds=1)
        assert classify_series(
            status="published", starts_at=None, ends_at=self.ENDS_AT,
            now=now, timezone="America/Los_Angeles",
        ) == "running"

    def test_completed_one_second_after_the_local_end_instant(self):
        now = self.TRUE_FINISH_UTC + timedelta(seconds=1)
        assert classify_series(
            status="published", starts_at=None, ends_at=self.ENDS_AT,
            now=now, timezone="America/Los_Angeles",
        ) == "completed"

    def test_the_naive_utc_comparison_would_have_been_wrong_here(self):
        """At a moment still well within the local calendar day, the
        old UTC-numeric comparison already read "completed" because
        the UTC clock had rolled past 23:59:59 the day before."""
        now = self.TRUE_FINISH_UTC - timedelta(hours=2)
        naively_completed = self.ENDS_AT < now
        assert naively_completed, "expected the old comparison to be wrong"
        assert classify_series(
            status="published", starts_at=None, ends_at=self.ENDS_AT,
            now=now, timezone="America/Los_Angeles",
        ) == "running"


# ---------------------------------------------------------------------------
# Unaffected by the fix — the cases that must stay exactly as they were.
# ---------------------------------------------------------------------------


class TestUnaffectedByTheTimezoneCorrection:
    NOW = datetime(2026, 11, 3, 12, 0, 0)

    def test_an_ongoing_series_with_no_end_date_never_completes(self):
        """No ``ends_at`` to convert — the timezone correction has
        nothing to apply to, so the ongoing-circle rule is unchanged,
        in either zone."""
        for tz in ("Australia/Melbourne", "America/Los_Angeles", None):
            assert classify_series(
                status="published",
                starts_at=self.NOW - timedelta(days=400),
                ends_at=None, now=self.NOW, timezone=tz,
            ) == "running"

    def test_archived_status_wins_regardless_of_timezone(self):
        for tz in ("Australia/Melbourne", "America/Los_Angeles"):
            assert classify_series(
                status="archived",
                starts_at=self.NOW - timedelta(days=90),
                ends_at=self.NOW - timedelta(days=10),
                now=self.NOW, timezone=tz,
            ) == "archived"

    def test_draft_status_wins_regardless_of_timezone(self):
        for tz in ("Australia/Melbourne", "America/Los_Angeles"):
            assert classify_series(
                status="draft",
                starts_at=self.NOW - timedelta(days=90),
                ends_at=self.NOW - timedelta(days=10),
                now=self.NOW, timezone=tz,
            ) == "draft"

    def test_a_missing_or_unknown_timezone_falls_back_gracefully(self):
        """A bad or absent zone name must not take classification
        down — it falls back to the platform default, then UTC,
        rather than raising."""
        out = classify_series(
            status="published",
            starts_at=None, ends_at=self.NOW - timedelta(days=1),
            now=self.NOW, timezone="Not/ARealZone",
        )
        assert out == "completed"
        out = classify_series(
            status="published",
            starts_at=None, ends_at=self.NOW - timedelta(days=1),
            now=self.NOW, timezone=None,
        )
        assert out == "completed"
