"""Gathering Series attendance — the consolidated report.

The arithmetic is the whole feature, so most of this file is about
numbers being right in the awkward cases rather than about routes
answering 200.

The rules it pins, each of which could plausibly have gone the other
way and would have been wrong:

  * a member entitled to one session a week is not absent from the
    other four — rates come from bookings that existed, never from
    sessions that were offered;
  * a series rate aggregates numerators and denominators, so a
    two-person session does not weigh the same as a forty-person one;
  * "not recorded" is neither attendance nor absence, and leaves the
    denominator alone;
  * no booking is not absence;
  * zero eligible bookings yields ``None``, not ``0`` — a report that
    renders both as 0% is lying about one of them;
  * unfinished and cancelled sessions are visible and weightless;
  * day-of-week buckets use the Collective's clock, not UTC.
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import app.models.community_care  # noqa: F401
from app.auth.dependencies import get_creator_user, get_verified_creator_user
from app.core.database import get_db
from app.main import app
from app.models.platform import BookingStatus, EventBooking, EventSeries


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


BASE = datetime(2026, 10, 5, 7, 0, 0)       # a Monday, 07:00 UTC


@pytest.fixture
def creator_and_space(db: Session, make_user, make_space):
    creator = make_user(role="creator")
    space = make_space(creator=creator)
    space.timezone = "Australia/Melbourne"
    db.flush()
    return creator, space


@pytest.fixture
def client_as(db: Session):
    def _install(user):
        app.dependency_overrides[get_verified_creator_user] = lambda: user
        app.dependency_overrides[get_creator_user] = lambda: user
        app.dependency_overrides[get_db] = lambda: db
        return TestClient(app, follow_redirects=False)

    yield _install
    app.dependency_overrides.pop(get_verified_creator_user, None)
    app.dependency_overrides.pop(get_creator_user, None)
    app.dependency_overrides.pop(get_db, None)


def _series(db, space, **kw) -> EventSeries:
    row = EventSeries(
        id=_uid("ser"),
        space_id=space.id,
        slug=kw.pop("slug", _uid("s")),
        title=kw.pop("title", "EMBODY Term 4"),
        starts_at=kw.pop("starts_at", BASE),
        ends_at=kw.pop("ends_at", BASE + timedelta(days=60)),
        status=kw.pop("status", "published"),
        **kw,
    )
    db.add(row)
    db.flush()
    return row


def _session(db, make_event, space, series, *, offset_days=0, hour=7,
             completed=True, status="active", title=None):
    """One Gathering in the Series. Completed by default, because an
    unfinished one contributes nothing and most tests are about the
    contributing case."""
    starts = BASE + timedelta(days=offset_days)
    starts = starts.replace(hour=hour)
    e = make_event(
        space=space,
        title=title or f"Session {offset_days}",
        starts_at=starts,
        ends_at=starts + timedelta(hours=1),
        status=status,
        booking_access_type="included_with_series",
    )
    e.series_id = series.id
    if completed:
        e.attendance_completed_at = starts + timedelta(hours=2)
        e.attendance_completed_by = space.creator_id
    db.flush()
    return e


def _book(db, event, user, *, attendance="attended", status=BookingStatus.confirmed,
          booked_at=None, cancelled_at=None, access_pass_id=None, source="member"):
    """One booking. ``attendance`` takes the DB vocabulary — 'attended',
    'no_show' or None — because that is what the cohort helper reads."""
    b = EventBooking(
        id=_uid("b"),
        event_id=event.id,
        user_id=user.id,
        status=status,
        booked_at=booked_at or (event.starts_at - timedelta(days=2)),
        cancelled_at=cancelled_at,
        source=source,
        attendance_status=attendance,
        access_pass_id=access_pass_id,
    )
    db.add(b)
    db.flush()
    return b


def _report(client, space, series):
    r = client.get(
        f"/api/creator/spaces/{space.slug}"
        f"/gathering-series/{series.slug}/attendance"
    )
    assert r.status_code == 200, r.text
    return r.json()


# ===========================================================================
# The headline figures
# ===========================================================================


class TestSummary:
    def test_a_completed_series_reports_every_headline_figure(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy, ben = make_user(name="Amy"), make_user(name="Ben")

        s1 = _session(db, make_event, space, series, offset_days=0)
        s2 = _session(db, make_event, space, series, offset_days=7)
        _book(db, s1, amy, attendance="attended")
        _book(db, s1, ben, attendance="attended")
        _book(db, s2, amy, attendance="attended")
        _book(db, s2, ben, attendance="no_show")

        body = _report(client_as(creator), space, series)
        s = body["summary"]
        assert s["completed_sessions"] == 2
        assert s["total_sessions"] == 2
        assert s["unique_attendees"] == 2          # people
        assert s["total_attendances"] == 3         # events
        assert s["total_absences"] == 1
        assert s["eligible_bookings"] == 4
        assert s["attendance_rate"] == 75.0
        assert s["average_attendance_per_session"] == 1.5

    def test_unique_attendees_counts_people_not_bookings(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """The distinction the report exists to draw. One person at
        five sessions is one attendee and five attendances."""
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        for i in range(5):
            s = _session(db, make_event, space, series, offset_days=i * 7)
            _book(db, s, amy, attendance="attended")

        s = _report(client_as(creator), space, series)["summary"]
        assert s["unique_attendees"] == 1
        assert s["total_attendances"] == 5

    def test_someone_who_only_ever_missed_is_not_a_unique_attendee(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy, ben = make_user(name="Amy"), make_user(name="Ben")
        s1 = _session(db, make_event, space, series)
        _book(db, s1, amy, attendance="attended")
        _book(db, s1, ben, attendance="no_show")

        body = _report(client_as(creator), space, series)
        assert body["summary"]["unique_attendees"] == 1
        # …but they are still listed, with a 0% rate that is real.
        ben_row = next(a for a in body["attendees"] if a["name"] == "Ben")
        assert ben_row["attendance_rate"] == 0.0

    def test_an_empty_series_divides_by_nothing(
        self, db, client_as, creator_and_space,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        body = _report(client_as(creator), space, series)
        s = body["summary"]
        assert s["total_sessions"] == 0
        assert s["attendance_rate"] is None
        assert s["average_attendance_per_session"] is None
        assert body["sessions"] == [] and body["attendees"] == []

    def test_a_session_with_no_bookings_is_not_zero_percent(
        self, db, client_as, creator_and_space, make_event,
    ):
        """Unavailable and 0% are different answers."""
        creator, space = creator_and_space
        series = _series(db, space)
        _session(db, make_event, space, series)
        body = _report(client_as(creator), space, series)
        assert body["sessions"][0]["attendance_rate"] is None
        assert body["summary"]["attendance_rate"] is None


# ===========================================================================
# What counts, and what merely appears
# ===========================================================================


class TestWhatCounts:
    def test_an_unfinished_session_is_shown_and_weightless(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        done = _session(db, make_event, space, series, offset_days=0)
        pending = _session(db, make_event, space, series, offset_days=7,
                           completed=False)
        _book(db, done, amy, attendance="attended")
        _book(db, pending, amy, attendance=None)

        body = _report(client_as(creator), space, series)
        assert body["summary"]["completed_sessions"] == 1
        assert body["summary"]["total_sessions"] == 2
        assert body["summary"]["attendance_rate"] == 100.0
        rows = {r["event_id"]: r for r in body["sessions"]}
        assert rows[pending.id]["counts_towards_totals"] is False
        assert rows[pending.id]["attendance_rate"] is None
        # And it is not a matrix column.
        assert len(body["matrix"][0]["cells"]) == 1

    def test_a_cancelled_session_never_counts_even_if_it_was_finished(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        good = _session(db, make_event, space, series, offset_days=0)
        killed = _session(db, make_event, space, series, offset_days=7,
                          status="cancelled")
        _book(db, good, amy, attendance="attended")
        _book(db, killed, amy, attendance="no_show")

        body = _report(client_as(creator), space, series)
        assert body["summary"]["completed_sessions"] == 1
        assert body["summary"]["total_absences"] == 0
        assert body["summary"]["attendance_rate"] == 100.0
        rows = {r["event_id"]: r for r in body["sessions"]}
        assert rows[killed.id]["report_status"] == "cancelled"

    def test_a_cancelled_booking_leaves_the_denominator(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy, ben = make_user(name="Amy"), make_user(name="Ben")
        s1 = _session(db, make_event, space, series)
        _book(db, s1, amy, attendance="attended")
        # Cancelled BEFORE the finish moment — out entirely.
        _book(db, s1, ben, attendance="no_show",
              status=BookingStatus.cancelled,
              cancelled_at=s1.attendance_completed_at - timedelta(hours=1))

        body = _report(client_as(creator), space, series)
        assert body["summary"]["eligible_bookings"] == 1
        assert body["summary"]["attendance_rate"] == 100.0
        assert [a["name"] for a in body["attendees"]] == ["Amy"]

    def test_a_booking_arriving_after_finish_is_neither_present_nor_absent(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """"Arrived after finish" is about the booking, not the person.

        It must not be read as somebody turning up late, and it must
        not move the rate in either direction.
        """
        creator, space = creator_and_space
        series = _series(db, space)
        amy, late = make_user(name="Amy"), make_user(name="Late Booker")
        s1 = _session(db, make_event, space, series)
        _book(db, s1, amy, attendance="attended")
        _book(db, s1, late, attendance=None,
              booked_at=s1.attendance_completed_at + timedelta(hours=1))

        body = _report(client_as(creator), space, series)
        assert body["summary"]["attendance_rate"] == 100.0   # unmoved
        assert body["summary"]["eligible_bookings"] == 1
        assert body["summary"]["not_recorded"] == 1
        row = next(a for a in body["attendees"] if a["name"] == "Late Booker")
        assert row["sessions_not_recorded"] == 1
        assert row["attendance_rate"] is None    # nothing to rate

    def test_a_reopened_session_stops_counting_until_finished_again(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """Reopen clears ``attendance_completed_at``, so the session
        leaves the totals until the creator finishes it again. The
        report follows the record rather than remembering."""
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        s1 = _session(db, make_event, space, series)
        _book(db, s1, amy, attendance="attended")
        before = _report(client_as(creator), space, series)
        assert before["summary"]["completed_sessions"] == 1

        s1.attendance_completed_at = None
        s1.attendance_completed_by = None
        db.flush()

        after = _report(client_as(creator), space, series)
        assert after["summary"]["completed_sessions"] == 0
        assert after["summary"]["attendance_rate"] is None
        assert after["sessions"][0]["report_status"] in ("not_finished", "future")

    def test_a_correction_after_reopening_is_reflected(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        s1 = _session(db, make_event, space, series)
        b = _book(db, s1, amy, attendance="no_show")
        assert _report(client_as(creator), space, series)["summary"]["attendance_rate"] == 0.0

        b.attendance_status = "attended"       # the creator corrects it
        db.flush()
        assert _report(client_as(creator), space, series)["summary"]["attendance_rate"] == 100.0


# ===========================================================================
# Allowances — the case the brief singles out
# ===========================================================================


class TestAllowances:
    def test_one_session_a_week_is_not_absent_from_the_others(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """A member entitled to one of three weekly sessions, who came
        to the one they booked, is at 100% — not 33%.

        The denominator is bookings that existed, never sessions that
        were offered. This is the single most important rule here.
        """
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        mon = _session(db, make_event, space, series, offset_days=0)
        _session(db, make_event, space, series, offset_days=2)   # never booked
        _session(db, make_event, space, series, offset_days=4)   # never booked
        _book(db, mon, amy, attendance="attended")

        body = _report(client_as(creator), space, series)
        row = next(a for a in body["attendees"] if a["name"] == "Amy")
        assert row["sessions_booked"] == 1
        assert row["attendance_rate"] == 100.0

    def test_no_booking_is_not_absence_in_the_matrix(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        s1 = _session(db, make_event, space, series, offset_days=0)
        s2 = _session(db, make_event, space, series, offset_days=2)
        _book(db, s1, amy, attendance="attended")

        body = _report(client_as(creator), space, series)
        cells = {c["event_id"]: c["state"] for c in body["matrix"][0]["cells"]}
        assert cells[s1.id] == "attended"
        assert cells[s2.id] == "none"          # not 'absent'

    def test_the_series_rate_aggregates_rather_than_averaging(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """One person attending a one-person session is 100%; nine of
        ten missing the next is 10%. Averaging the percentages gives
        55%; aggregating gives 2/11 = 18.2%. The second is the truth.
        """
        creator, space = creator_and_space
        series = _series(db, space)
        s1 = _session(db, make_event, space, series, offset_days=0)
        s2 = _session(db, make_event, space, series, offset_days=7)
        _book(db, s1, make_user(name="Solo"), attendance="attended")
        for i in range(10):
            _book(db, s2, make_user(name=f"P{i}"),
                  attendance="attended" if i == 0 else "no_show")

        s = _report(client_as(creator), space, series)["summary"]
        assert s["eligible_bookings"] == 11
        assert s["total_attendances"] == 2
        assert s["attendance_rate"] == 18.2


# ===========================================================================
# Identity, duplicates and breakdowns
# ===========================================================================


class TestIdentityAndBreakdowns:
    def test_two_people_sharing_a_name_stay_two_people(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        a1, a2 = make_user(name="Sam Taylor"), make_user(name="Sam Taylor")
        s1 = _session(db, make_event, space, series)
        _book(db, s1, a1, attendance="attended")
        _book(db, s1, a2, attendance="no_show")

        body = _report(client_as(creator), space, series)
        assert len(body["attendees"]) == 2
        assert {a["user_id"] for a in body["attendees"]} == {a1.id, a2.id}
        assert body["summary"]["unique_attendees"] == 1

    def test_the_database_prevents_a_duplicate_booking_outright(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """Duplicate-attendee prevention is structural, not arithmetic.

        ``uq_event_bookings_event_user`` (migration 033) makes a second
        booking for one person on one Gathering impossible, so the
        report cannot double-count one — there is nothing to
        de-duplicate. Pinned here because the report's grouping would
        silently become load-bearing if that constraint were ever
        dropped.
        """
        import pytest as _pytest
        from sqlalchemy.exc import IntegrityError

        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        s1 = _session(db, make_event, space, series)
        _book(db, s1, amy, attendance="attended")
        with _pytest.raises(IntegrityError):
            _book(db, s1, amy, attendance="no_show")
        db.rollback()

    def test_one_person_across_sessions_is_one_matrix_row(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        s1 = _session(db, make_event, space, series, offset_days=0)
        s2 = _session(db, make_event, space, series, offset_days=7)
        _book(db, s1, amy, attendance="attended")
        _book(db, s2, amy, attendance="no_show")

        body = _report(client_as(creator), space, series)
        assert len(body["matrix"]) == 1
        states = [c["state"] for c in body["matrix"][0]["cells"]]
        assert states == ["attended", "absent"]
        assert body["summary"]["unique_attendees"] == 1

    def test_booking_types_reuse_the_single_gathering_vocabulary(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """The labels come from ``_ticket_label``, unchanged, so the
        Series breakdown and a single Gathering cannot name the same
        booking two different things."""
        creator, space = creator_and_space
        series = _series(db, space)
        included = _session(db, make_event, space, series, offset_days=0)
        ticketed = make_event(
            space=space, title="Ticketed",
            starts_at=BASE + timedelta(days=7),
            ends_at=BASE + timedelta(days=7, hours=1),
            booking_access_type="paid_separately",
        )
        ticketed.series_id = series.id
        ticketed.attendance_completed_at = BASE + timedelta(days=7, hours=2)
        db.flush()

        _book(db, included, make_user(name="Inc"), attendance="attended")
        _book(db, ticketed, make_user(name="Tick"), attendance="no_show")

        body = _report(client_as(creator), space, series)
        labels = {r["label"]: r for r in body["booking_types"]}
        assert labels["Included booking"]["attendance_rate"] == 100.0
        assert labels["Standalone ticket"]["attendance_rate"] == 0.0
        assert sum(r["bookings"] for r in body["booking_types"]) == 2

    def test_day_of_week_uses_the_collectives_clock(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """22:00 UTC Sunday is Monday morning in Melbourne. Reporting
        it as a Sunday class would be wrong on every row."""
        creator, space = creator_and_space
        series = _series(db, space)
        # 2026-10-04 is a Sunday; 22:00 UTC = Monday 09:00 AEDT.
        e = make_event(space=space, title="Monday 9am",
                       starts_at=datetime(2026, 10, 4, 22, 0),
                       ends_at=datetime(2026, 10, 4, 23, 0))
        e.series_id = series.id
        e.attendance_completed_at = datetime(2026, 10, 5, 1, 0)
        db.flush()
        _book(db, e, make_user(name="Amy"), attendance="attended")

        body = _report(client_as(creator), space, series)
        assert [d["label"] for d in body["day_of_week"]] == ["Monday"]
        assert body["day_of_week"][0]["completed_sessions"] == 1

    def test_two_sessions_on_one_day_are_two_sessions(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        # Both land on Monday in Melbourne: 00:00 UTC is 11:00 AEDT
        # and 07:00 UTC is 18:00 AEDT. 18:00 UTC would be Tuesday.
        a = _session(db, make_event, space, series, offset_days=0, hour=0)
        b = _session(db, make_event, space, series, offset_days=0, hour=7)
        _book(db, a, make_user(name="Amy"), attendance="attended")
        _book(db, b, make_user(name="Ben"), attendance="attended")

        body = _report(client_as(creator), space, series)
        assert body["summary"]["completed_sessions"] == 2
        dow = body["day_of_week"]
        assert len(dow) == 1 and dow[0]["completed_sessions"] == 2
        assert dow[0]["average_attendance"] == 1.0

    def test_most_and_least_attended_are_sets(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        a = _session(db, make_event, space, series, offset_days=0)
        b = _session(db, make_event, space, series, offset_days=7)
        c = _session(db, make_event, space, series, offset_days=14)
        _book(db, a, make_user(), attendance="attended")
        _book(db, b, make_user(), attendance="attended")
        _book(db, c, make_user(), attendance="no_show")

        body = _report(client_as(creator), space, series)
        assert set(body["most_attended"]) == {a.id, b.id}
        assert body["least_attended"] == [c.id]

    def test_an_all_equal_series_names_no_least_attended(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        a = _session(db, make_event, space, series, offset_days=0)
        b = _session(db, make_event, space, series, offset_days=7)
        _book(db, a, make_user(), attendance="attended")
        _book(db, b, make_user(), attendance="attended")

        body = _report(client_as(creator), space, series)
        assert set(body["most_attended"]) == {a.id, b.id}
        assert body["least_attended"] == []


# ===========================================================================
# Attendee history and the detail panel
# ===========================================================================


class TestAttendeeHistory:
    def test_history_is_chronological_and_carries_the_booking_type(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        later = _session(db, make_event, space, series, offset_days=14)
        earlier = _session(db, make_event, space, series, offset_days=0)
        _book(db, later, amy, attendance="no_show")
        _book(db, earlier, amy, attendance="attended")

        body = _report(client_as(creator), space, series)
        hist = body["histories"][amy.id]
        assert [h["event_id"] for h in hist] == [earlier.id, later.id]
        assert [h["attendance_status"] for h in hist] == ["attended", "absent"]
        assert all(h["ticket_label"] for h in hist)

    def test_history_is_sent_with_the_report_not_fetched_per_attendee(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """A forty-person term must not be forty requests."""
        creator, space = creator_and_space
        series = _series(db, space)
        s1 = _session(db, make_event, space, series)
        users = [make_user(name=f"P{i:02d}") for i in range(8)]
        for u in users:
            _book(db, s1, u, attendance="attended")

        body = _report(client_as(creator), space, series)
        assert len(body["histories"]) == 8


# ===========================================================================
# Permissions and isolation
# ===========================================================================


class TestPermissions:
    def test_another_creator_is_refused_at_the_collective(
        self, db, client_as, creator_and_space, make_event, make_user, make_space,
    ):
        """403 from ``_get_managed_space`` — the same answer every
        other creator surface gives, reached before the Series is
        looked up at all."""
        _creator, space = creator_and_space
        series = _series(db, space)
        _session(db, make_event, space, series)

        intruder = make_user(role="creator")
        make_space(creator=intruder)
        r = client_as(intruder).get(
            f"/api/creator/spaces/{space.slug}"
            f"/gathering-series/{series.slug}/attendance"
        )
        assert r.status_code == 403

    def test_a_series_from_another_collective_is_not_reachable(
        self, db, client_as, creator_and_space, make_user, make_space,
    ):
        creator, space = creator_and_space
        other_creator = make_user(role="creator")
        other_space = make_space(creator=other_creator)
        other_series = _series(db, other_space, slug="their-term")

        r = client_as(creator).get(
            f"/api/creator/spaces/{space.slug}"
            f"/gathering-series/{other_series.slug}/attendance"
        )
        assert r.status_code == 404

    def test_a_gathering_outside_the_series_is_not_counted(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        inside = _session(db, make_event, space, series)
        outside = make_event(space=space, title="Unrelated")
        outside.attendance_completed_at = datetime.utcnow()
        db.flush()
        _book(db, inside, make_user(name="In"), attendance="attended")
        _book(db, outside, make_user(name="Out"), attendance="attended")

        body = _report(client_as(creator), space, series)
        assert body["summary"]["total_sessions"] == 1
        assert [a["name"] for a in body["attendees"]] == ["In"]

    def test_the_report_writes_nothing(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        s1 = _session(db, make_event, space, series)
        b = _book(db, s1, make_user(name="Amy"), attendance=None)

        _report(client_as(creator), space, series)
        db.refresh(b); db.refresh(s1)
        assert b.attendance_status is None
        assert b.attendance_marked_at is None and b.attendance_source is None
        assert s1.attendance_completed_at is not None   # unchanged, not cleared


# ===========================================================================
# CSV
# ===========================================================================


def _rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text.lstrip("﻿"))))


class TestExports:
    def test_session_csv_matches_the_report(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        s1 = _session(db, make_event, space, series, offset_days=0)
        _book(db, s1, make_user(name="Amy"), attendance="attended")
        _book(db, s1, make_user(name="Ben"), attendance="no_show")
        client = client_as(creator)

        body = _report(client, space, series)
        r = client.get(
            f"/api/creator/spaces/{space.slug}"
            f"/gathering-series/{series.slug}/attendance/sessions.csv"
        )
        assert r.status_code == 200
        assert "text/csv" in r.headers["content-type"]
        text = r.text
        assert text.startswith("﻿")
        assert "50.0%" in text                       # the report's own rate
        assert body["summary"]["attendance_rate"] == 50.0

    def test_detail_csv_has_one_row_per_record_and_a_stable_id(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        amy = make_user(name="Amy")
        s1 = _session(db, make_event, space, series, offset_days=0)
        s2 = _session(db, make_event, space, series, offset_days=7)
        _book(db, s1, amy, attendance="attended")
        _book(db, s2, amy, attendance="no_show")

        r = client_as(creator).get(
            f"/api/creator/spaces/{space.slug}"
            f"/gathering-series/{series.slug}/attendance/detail.csv"
        )
        assert r.status_code == 200
        rows = _rows(r.text)
        header = next(i for i, row in enumerate(rows) if row and row[0] == "Attendee")
        data = [row for row in rows[header + 1:] if row]
        assert len(data) == 2
        assert all(row[2] == amy.id for row in data)      # stable identity
        assert {row[8] for row in data} == {"attended", "absent"}

    def test_csv_protects_against_formula_injection(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space, title="=cmd|calc")
        s1 = _session(db, make_event, space, series)
        _book(db, s1, make_user(name="=HYPERLINK(1)"), attendance="attended")

        r = client_as(creator).get(
            f"/api/creator/spaces/{space.slug}"
            f"/gathering-series/{series.slug}/attendance/detail.csv"
        )
        assert "'=HYPERLINK(1)" in r.text
        assert "\"=cmd|calc\"" not in r.text

    def test_exports_respect_collective_isolation(
        self, db, client_as, creator_and_space, make_user, make_space,
    ):
        creator, space = creator_and_space
        other = make_user(role="creator")
        other_space = make_space(creator=other)
        their_series = _series(db, other_space, slug="theirs")
        for path in ("sessions.csv", "detail.csv"):
            r = client_as(creator).get(
                f"/api/creator/spaces/{space.slug}"
                f"/gathering-series/{their_series.slug}/attendance/{path}"
            )
            assert r.status_code == 404, path


# ===========================================================================
# The rate definition, asked of both reports at once — 30 December 2026
# ===========================================================================


class TestTheRateMatchesTheSingleGatheringReport:
    """Lindsey's question: are ``attended ÷ cohort_size`` and
    ``attended ÷ (attended + absent)`` the same in every case?

    They are the same *expression*. ``attendance.py`` line 680 defines
    ``cohort_size = (attended + absent) if completed else None`` — so
    there is one denominator wearing two names, not two definitions
    that happen to agree.

    The scenario that prompted the question is built here exactly as
    posed: 7 attended, 1 absent, 2 still booked. The key is that the
    two unmarked rows are **not eligible**. ``_in_finish_cohort``
    requires a non-NULL attendance value, and Finish writes one onto
    every confirmed booking present at that instant — so a confirmed
    row still holding NULL afterwards is a booking that arrived after
    Finish, which the single-gathering summary has always excluded.

    The denominator is therefore 8, not 10, and both reports say
    87.5%. 70% would require counting post-Finish arrivals as
    eligible, which neither report does and which would change the
    existing Gathering behaviour.
    """

    def _scenario(self, db, make_event, make_user, space, series):
        """7 attended · 1 absent · 2 arrived after Finish."""
        event = _session(db, make_event, space, series, offset_days=0)
        for i in range(7):
            _book(db, event, make_user(name=f"Present {i}"), attendance="attended")
        _book(db, event, make_user(name="Missing"), attendance="no_show")
        for i in range(2):
            _book(
                db, event, make_user(name=f"Late booking {i}"),
                attendance=None,
                booked_at=event.attendance_completed_at + timedelta(hours=1),
            )
        return event

    def test_the_single_gathering_report_says_eight_and_seven(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        event = self._scenario(db, make_event, make_user, space, series)

        r = client_as(creator).get(
            f"/api/creator/spaces/{space.slug}/events/{event.id}/attendance"
        )
        assert r.status_code == 200, r.text
        counts = r.json()["counts"]
        assert counts["attended"] == 7
        assert counts["absent"] == 1
        assert counts["cohort_size"] == 8                 # not 10
        assert counts["pending_post_completion"] == 2
        assert counts["total_confirmed"] == 10            # live, and not the denominator
        assert round(100 * counts["attended"] / counts["cohort_size"], 1) == 87.5

    def test_the_series_report_says_the_same(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        creator, space = creator_and_space
        series = _series(db, space)
        self._scenario(db, make_event, make_user, space, series)

        s = _report(client_as(creator), space, series)["summary"]
        assert s["total_attendances"] == 7
        assert s["total_absences"] == 1
        assert s["eligible_bookings"] == 8                # not 10
        assert s["not_recorded"] == 2
        assert s["attendance_rate"] == 87.5               # not 70.0

    def test_the_two_reports_agree_digit_for_digit(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """The guard that would catch either definition drifting."""
        creator, space = creator_and_space
        series = _series(db, space)
        event = self._scenario(db, make_event, make_user, space, series)
        client = client_as(creator)

        counts = client.get(
            f"/api/creator/spaces/{space.slug}/events/{event.id}/attendance"
        ).json()["counts"]
        body = _report(client, space, series)

        assert counts["attended"] == body["summary"]["total_attendances"]
        assert counts["absent"] == body["summary"]["total_absences"]
        assert counts["cohort_size"] == body["summary"]["eligible_bookings"]
        assert counts["pending_post_completion"] == body["summary"]["not_recorded"]

        gathering_rate = round(
            100 * counts["attended"] / counts["cohort_size"], 1,
        )
        assert gathering_rate == body["summary"]["attendance_rate"]
        # And the session row is the same number a third time.
        assert body["sessions"][0]["attendance_rate"] == gathering_rate

    def test_every_surface_uses_that_one_denominator(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """Summary, session row, attendee row, booking type, day of
        week and both CSVs — one scenario, one answer everywhere.

        Asserted together rather than per surface, because the failure
        this guards against is one of them quietly disagreeing.
        """
        creator, space = creator_and_space
        series = _series(db, space)
        self._scenario(db, make_event, make_user, space, series)
        client = client_as(creator)
        body = _report(client, space, series)

        expected = 87.5
        assert body["summary"]["attendance_rate"] == expected
        assert body["sessions"][0]["attendance_rate"] == expected
        assert body["trend"][0]["attendance_rate"] == expected
        assert body["day_of_week"][0]["attendance_rate"] == expected
        # One booking type here, so its rate is the whole cohort's.
        assert len(body["booking_types"]) == 1
        assert body["booking_types"][0]["attendance_rate"] == expected
        assert body["booking_types"][0]["bookings"] == 8     # eligible only

        # Per attendee: present people are 100%, the absent one is 0%,
        # and the two post-Finish bookings have no rate at all.
        rates = {a["name"]: a["attendance_rate"] for a in body["attendees"]}
        assert rates["Present 0"] == 100.0
        assert rates["Missing"] == 0.0
        assert rates["Late booking 0"] is None              # not 0%

        sess = client.get(
            f"/api/creator/spaces/{space.slug}"
            f"/gathering-series/{series.slug}/attendance/sessions.csv"
        ).text
        assert "87.5%" in sess
        # The eligible-bookings column, not the live confirmed count.
        assert '"8"' in sess and '"10"' not in sess

        detail = client.get(
            f"/api/creator/spaces/{space.slug}"
            f"/gathering-series/{series.slug}/attendance/detail.csv"
        ).text
        assert "87.5%" in detail
        # The two post-Finish rows are present and marked as excluded.
        assert detail.count('"no"') == 2

    def test_an_unmarked_booking_before_finish_cannot_exist_in_a_cohort(
        self, db, client_as, creator_and_space, make_event, make_user,
    ):
        """Why the two definitions cannot diverge.

        For them to differ there would have to be an *eligible*
        booking with no attendance value. Eligibility requires a
        non-NULL value, so the set is empty by construction — and
        reopening is what produces unmarked rows, which also removes
        the completion that made them eligible.
        """
        creator, space = creator_and_space
        series = _series(db, space)
        event = _session(db, make_event, space, series)
        _book(db, event, make_user(name="Amy"), attendance="attended")
        unmarked = _book(db, event, make_user(name="Ben"), attendance=None)

        body = _report(client_as(creator), space, series)
        assert body["summary"]["eligible_bookings"] == 1
        assert body["summary"]["not_recorded"] == 1
        assert body["summary"]["attendance_rate"] == 100.0
        assert unmarked.attendance_status is None
