"""Gathering Series attendance — one consolidated read of a whole term.

A creator running a ten-week Series had to open ten attendance pages
to answer "who actually came?". This module answers it once.

It is a **reporting layer and nothing else**. No new table, no new
column, no second attendance model: every number here is derived from
the same ``event_bookings`` rows and the same ``events.attendance_*``
columns the single-gathering dashboard reads, through the same
helpers. If the two ever disagreed, this one would be wrong.

What it reuses, deliberately rather than reimplementing
--------------------------------------------------------
``_in_finish_cohort``   which bookings count, and why
``_bstatus``            the enum-or-string booking status
``db_status_to_api``    attended / absent / booked wording
``_ticket_label``       Term pass · Standalone ticket · Included
``_payment_label``      Included in pass · Paid · Complimentary · …
``_csv_safe``           formula-injection protection

Definitions, stated once
------------------------
These mirror the single-gathering report exactly. Where the spec for
this report could have been read two ways, the single-gathering
answer wins.

**Completed session.** ``attendance_completed_at IS NOT NULL`` and the
Gathering is not cancelled. Only completed sessions contribute to any
final figure. Future, unfinished and cancelled Gatherings appear in
the Sessions tab for context and are excluded everywhere else.

**Eligible booking.** A booking in that session's finish cohort —
confirmed at Finish (or cancelled after it), carrying an attendance
value. This is the denominator unit, and it is why a member entitled
to one session a week is not absent from the other four: they never
had a booking for those, so they are not eligible, so they are not
counted. Attendance rates are built from bookings that existed, never
from sessions that were offered.

**Attendance rate.** ``attended / (attended + absent)``, over eligible
bookings. Never over confirmed bookings, never over sessions. ``None``
— not ``0`` — when the denominator is zero, so "nobody was booked" is
distinguishable from "nobody came". Series-level rates aggregate the
numerators and denominators; they never average the per-session
percentages, which would weight a two-person session equally with a
forty-person one.

*This is the single-gathering denominator, not a second one that
resembles it.* ``attendance.py`` defines
``cohort_size = (attended + absent) if completed else None`` — one
denominator with two names, so the two reports cannot disagree.

The case worth spelling out, because it looks like a divergence and
is not: seven attended, one absent, two still booked. The two
unmarked rows are **not eligible** — ``_in_finish_cohort`` requires a
non-NULL attendance value, and Finish writes one onto every confirmed
booking present at that instant, so a confirmed row still holding
NULL afterwards arrived *after* Finish. The denominator is 8 and the
rate is 87.5% in both reports. Reading it as 10 and 70% would mean
counting post-completion arrivals as eligible, which the single
Gathering has never done. Pinned by
``TestTheRateMatchesTheSingleGatheringReport``, which asks both
endpoints the same question and compares them digit for digit.

**Not recorded.** A confirmed booking on a completed session with no
attendance value. By construction this is a booking that arrived
*after* Finish, because Finish writes a value onto every confirmed
booking present at that moment. It is shown, and it is excluded from
the rate — it is neither an attendance nor an absence, and guessing
either way would fabricate a record. It emphatically does **not** mean
somebody arrived late: it means the booking did.

**Unique attendees vs total attendances.** Attendances are events —
one per attended booking. Unique attendees are people — distinct
``user_id`` with at least one attendance. Ten people at ten sessions
is ten unique attendees and up to a hundred attendances.

**Identity.** ``EventBooking.user_id``, never the display name. Two
members may share a name; one member may change theirs mid-term. A
person cannot be double-counted on one session either, because
``uq_event_bookings_event_user`` (migration 033) makes a second
booking impossible — so the grouping here reflects that guarantee
rather than compensating for its absence.

**There are no guest attendees.** ``EventBooking.user_id`` is a
non-null foreign key to ``users``, and ``ManualMember`` — the record
for somebody without an account — has no link to bookings at all. So
everyone in this report has an account, and a manually tracked member
simply does not appear. Worth knowing before reading a figure as a
head count of the room.

**Dates and days of the week.** ``events.starts_at`` is naive UTC.
Every date, and every day-of-week bucket, is computed in the
Collective's own timezone — a 9am Monday class in Melbourne is stored
as Sunday 22:00 UTC and must not be reported as a Sunday.

Known limitation, and it is a real one
--------------------------------------
A Gathering that was never finished has no attendance record at all,
and this report will not invent one. For a historical Series where
some sessions were run but never finished in Creator Studio, those
sessions appear as "Not finished" with no figures, and they are left
out of the totals. That is the honest answer: the alternative is to
treat "we did not record it" as "nobody came", which would understate
every rate in the report. Finishing a past Gathering through the
existing flow is what brings it in; nothing here backfills.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.dependencies import get_creator_user
from app.core.database import get_db
from app.creator.attendance import (
    _bstatus,
    _csv_safe,
    _in_finish_cohort,
    _payment_label,
    _ticket_label,
    db_status_to_api,
)
from app.models.platform import Event, EventBooking, EventSeries, Space
from app.models.user import User

router = APIRouter(prefix="/api/creator", tags=["creator-series-attendance"])


# ---------------------------------------------------------------------------
# Loading — the same auth chain every other creator surface uses
# ---------------------------------------------------------------------------


def _load_series_for_manage(
    slug: str, series_slug: str, user: User, db: Session,
) -> tuple[Space, EventSeries]:
    """Caller manages the Collective AND the Series belongs to it.

    ``_get_managed_space`` answers first and raises **403** for a
    Collective the caller does not manage — the platform's existing
    answer on every creator surface, and not changed here. The 404
    below is the narrower case: a Series slug that does not belong to
    a Collective they *do* manage, where saying "not found" is both
    true and the right amount of information.
    """
    from app.creator.routes import _get_managed_space

    space = _get_managed_space(slug, user, db)
    series = (
        db.query(EventSeries)
        .filter(
            EventSeries.slug == series_slug,
            EventSeries.space_id == space.id,
        )
        .first()
    )
    if series is None:
        raise HTTPException(status_code=404, detail="Gathering Series not found.")
    return space, series


def _space_tz(space: Space) -> ZoneInfo:
    """The Collective's own zone, falling back to the platform's.

    A bad or absent value must not take the report down — a report
    that cannot render is worse than one whose day-of-week buckets
    use the platform default, and the fallback is logged by nothing
    because it is visible in the data itself.
    """
    from app.core.config import settings

    for name in (getattr(space, "timezone", None), settings.platform_timezone):
        if name:
            try:
                return ZoneInfo(name)
            except Exception:       # pragma: no cover — bad stored zone
                continue
    return ZoneInfo("UTC")


def _local(dt: datetime | None, tz: ZoneInfo) -> datetime | None:
    """Naive-UTC stored instant → the Collective's wall clock."""
    if dt is None:
        return None
    aware = dt.replace(tzinfo=ZoneInfo("UTC")) if dt.tzinfo is None else dt
    return aware.astimezone(tz)


# ---------------------------------------------------------------------------
# Wire shapes
# ---------------------------------------------------------------------------


class SeriesAttendanceHeader(BaseModel):
    space_slug: str
    space_name: str
    space_timezone: str | None
    series_slug: str
    series_title: str
    series_status: str
    starts_at: datetime | None
    ends_at: datetime | None


class SeriesAttendanceSummary(BaseModel):
    """The six headline figures, and the two counts behind them."""

    completed_sessions: int
    total_sessions: int
    #: Scheduled but not yet finished, and not cancelled. Context only.
    unfinished_sessions: int
    cancelled_sessions: int
    unique_attendees: int
    total_attendances: int
    #: ``total_attendances / completed_sessions``. None when nothing
    #: has been completed — an average over zero sessions is not 0.
    average_attendance_per_session: float | None
    total_absences: int
    #: Eligible bookings across completed sessions — the denominator.
    eligible_bookings: int
    #: Confirmed bookings on completed sessions carrying no value.
    not_recorded: int
    #: ``attended / eligible_bookings``, 0–100. None when there is no
    #: denominator, which is NOT the same as 0%.
    attendance_rate: float | None


class SeriesSessionRow(BaseModel):
    event_id: str
    title: str
    starts_at: datetime | None
    ends_at: datetime | None
    #: 'completed' | 'not_finished' | 'future' | 'cancelled'
    report_status: str
    event_status: str
    #: True for a Gathering finished, reopened and not finished again.
    #: Indistinguishable from never-finished in the data, so it is
    #: reported as not finished rather than guessed at.
    confirmed_bookings: int
    attended: int
    absent: int
    not_recorded: int
    attendance_rate: float | None
    #: Only completed, non-cancelled sessions feed the totals.
    counts_towards_totals: bool


class SeriesAttendeeRow(BaseModel):
    user_id: str
    name: str | None
    email: str | None
    sessions_booked: int
    sessions_attended: int
    sessions_absent: int
    sessions_not_recorded: int
    attendance_rate: float | None


class SeriesAttendeeHistoryItem(BaseModel):
    event_id: str
    title: str
    starts_at: datetime | None
    ticket_label: str
    payment_label: str
    #: 'attended' | 'absent' | 'booked'
    attendance_status: str
    counts_towards_totals: bool


class SeriesMatrixCell(BaseModel):
    event_id: str
    #: 'attended' | 'absent' | 'not_recorded' | 'none'
    state: str


class SeriesMatrixRow(BaseModel):
    user_id: str
    name: str | None
    cells: list[SeriesMatrixCell]


class DayOfWeekRow(BaseModel):
    #: 0 = Monday, matching ``datetime.weekday()``.
    weekday: int
    label: str
    completed_sessions: int
    total_attendances: int
    average_attendance: float | None
    attendance_rate: float | None


class BookingTypeRow(BaseModel):
    label: str
    bookings: int
    attended: int
    attendance_rate: float | None


class TrendPoint(BaseModel):
    event_id: str
    title: str
    starts_at: datetime | None
    attended: int
    eligible: int
    attendance_rate: float | None


class SeriesAttendanceReport(BaseModel):
    header: SeriesAttendanceHeader
    summary: SeriesAttendanceSummary
    sessions: list[SeriesSessionRow]
    attendees: list[SeriesAttendeeRow]
    #: Completed sessions only, chronological — the matrix columns and
    #: the trend chart share this ordering.
    trend: list[TrendPoint]
    matrix: list[SeriesMatrixRow]
    day_of_week: list[DayOfWeekRow]
    booking_types: list[BookingTypeRow]
    #: Per-attendee chronological history, keyed by user id. Sent with
    #: the report so opening a detail panel costs no request — a
    #: forty-person term would otherwise be forty round trips.
    histories: dict[str, list[SeriesAttendeeHistoryItem]]
    most_attended: list[str]
    least_attended: list[str]


# ---------------------------------------------------------------------------
# The aggregation
# ---------------------------------------------------------------------------


def _rate(numerator: int, denominator: int) -> float | None:
    """Percentage, or None when there is nothing to divide by.

    None rather than 0.0 throughout. "No eligible bookings" and "not
    one person came" are different facts and a report that renders
    both as 0% is lying about one of them.
    """
    if denominator <= 0:
        return None
    return round(100.0 * numerator / denominator, 1)


@dataclass
class _Tally:
    attended: int = 0
    absent: int = 0
    not_recorded: int = 0
    confirmed: int = 0
    #: Distinct users seen, so one person's two bookings for the same
    #: session cannot count as two attendees.
    users: set[str] = field(default_factory=set)

    @property
    def eligible(self) -> int:
        return self.attended + self.absent


def _report_status(event: Event) -> str:
    """How a session is classified for reporting.

    ``cancelled`` wins over everything: a cancelled Gathering that was
    finished before being cancelled still must not shape the term's
    figures. Otherwise, finished means completed; an unfinished one in
    the past and an unfinished one in the future are told apart only so
    the creator knows which needs their attention.
    """
    status = getattr(event.status, "value", event.status)
    if status == "cancelled":
        return "cancelled"
    if event.attendance_completed_at is not None:
        return "completed"
    starts = event.starts_at
    if starts is not None and starts > datetime.utcnow():
        return "future"
    return "not_finished"


def build_report(
    db: Session, *, space: Space, series: EventSeries,
) -> SeriesAttendanceReport:
    """Two queries, then arithmetic.

    Deliberately not one query per session or per attendee: a term of
    twenty Gatherings with forty members is one events query and one
    bookings query, not sixty round trips. Everything below is a pass
    over rows already in memory.
    """
    tz = _space_tz(space)

    events: list[Event] = (
        db.query(Event)
        .filter(Event.series_id == series.id)
        .order_by(Event.starts_at.asc(), Event.id.asc())
        .all()
    )
    event_ids = [e.id for e in events]

    rows: list[tuple[EventBooking, User]] = []
    if event_ids:
        rows = (
            db.query(EventBooking, User)
            .join(User, User.id == EventBooking.user_id)
            .filter(EventBooking.event_id.in_(event_ids))
            .all()
        )

    by_event: dict[str, list[tuple[EventBooking, User]]] = defaultdict(list)
    for b, u in rows:
        by_event[b.event_id].append((b, u))

    # ── Per session ────────────────────────────────────────────────
    sessions: list[SeriesSessionRow] = []
    trend: list[TrendPoint] = []
    completed_events: list[Event] = []
    session_tallies: dict[str, _Tally] = {}

    for event in events:
        status = _report_status(event)
        counts_in = status == "completed"
        tally = _Tally()

        for b, u in by_event.get(event.id, []):
            bstat = _bstatus(b)
            in_cohort = _in_finish_cohort(event, b)
            if bstat == "confirmed":
                tally.confirmed += 1
            if not counts_in:
                continue
            if in_cohort:
                tally.users.add(b.user_id)
                if b.attendance_status == "attended":
                    tally.attended += 1
                elif b.attendance_status == "no_show":
                    tally.absent += 1
            elif bstat == "confirmed" and b.attendance_status is None:
                # Arrived after Finish. Shown, never counted.
                tally.not_recorded += 1

        session_tallies[event.id] = tally
        sessions.append(SeriesSessionRow(
            event_id=event.id,
            title=event.title,
            starts_at=event.starts_at,
            ends_at=event.ends_at,
            report_status=status,
            event_status=str(getattr(event.status, "value", event.status)),
            confirmed_bookings=tally.confirmed,
            attended=tally.attended,
            absent=tally.absent,
            not_recorded=tally.not_recorded,
            attendance_rate=_rate(tally.attended, tally.eligible) if counts_in else None,
            counts_towards_totals=counts_in,
        ))
        if counts_in:
            completed_events.append(event)
            trend.append(TrendPoint(
                event_id=event.id,
                title=event.title,
                starts_at=event.starts_at,
                attended=tally.attended,
                eligible=tally.eligible,
                attendance_rate=_rate(tally.attended, tally.eligible),
            ))

    # ── Series totals, aggregated rather than averaged ─────────────
    total_attended = sum(session_tallies[e.id].attended for e in completed_events)
    total_absent = sum(session_tallies[e.id].absent for e in completed_events)
    total_not_recorded = sum(
        session_tallies[e.id].not_recorded for e in completed_events
    )
    eligible = total_attended + total_absent

    # ── Per attendee ───────────────────────────────────────────────
    attendee_tally: dict[str, _Tally] = defaultdict(_Tally)
    attendee_user: dict[str, User] = {}
    histories: dict[str, list[SeriesAttendeeHistoryItem]] = defaultdict(list)
    completed_ids = {e.id for e in completed_events}
    event_by_id = {e.id: e for e in events}

    for b, u in rows:
        event = event_by_id.get(b.event_id)
        if event is None:                       # pragma: no cover — FK holds
            continue
        counts_in = event.id in completed_ids
        in_cohort = _in_finish_cohort(event, b)
        bstat = _bstatus(b)
        if not counts_in:
            continue
        if not in_cohort and not (bstat == "confirmed" and b.attendance_status is None):
            continue

        attendee_user.setdefault(u.id, u)
        t = attendee_tally[u.id]
        if in_cohort:
            if b.attendance_status == "attended":
                t.attended += 1
            elif b.attendance_status == "no_show":
                t.absent += 1
        else:
            t.not_recorded += 1

        histories[u.id].append(SeriesAttendeeHistoryItem(
            event_id=event.id,
            title=event.title,
            starts_at=event.starts_at,
            ticket_label=_ticket_label(event, b),
            payment_label=_payment_label(b),
            attendance_status=db_status_to_api(b.attendance_status),
            counts_towards_totals=in_cohort,
        ))

    for uid, items in histories.items():
        items.sort(key=lambda i: (i.starts_at or datetime.min, i.event_id))

    attendees = [
        SeriesAttendeeRow(
            user_id=uid,
            name=attendee_user[uid].name,
            email=attendee_user[uid].email,
            sessions_booked=t.attended + t.absent + t.not_recorded,
            sessions_attended=t.attended,
            sessions_absent=t.absent,
            sessions_not_recorded=t.not_recorded,
            attendance_rate=_rate(t.attended, t.eligible),
        )
        for uid, t in attendee_tally.items()
    ]
    attendees.sort(key=lambda a: ((a.name or "").lower(), a.user_id))

    # Unique attendees — people who came at least once, not people who
    # were booked. The two are different and the report names both.
    unique_attendees = sum(1 for a in attendees if a.sessions_attended > 0)

    # ── Matrix: attendees × completed sessions ─────────────────────
    cell_state: dict[tuple[str, str], str] = {}
    for b, u in rows:
        if b.event_id not in completed_ids:
            continue
        event = event_by_id[b.event_id]
        key = (u.id, b.event_id)
        if _in_finish_cohort(event, b):
            state = 'attended' if b.attendance_status == "attended" else (
                'absent' if b.attendance_status == "no_show" else 'not_recorded'
            )
        elif _bstatus(b) == "confirmed" and b.attendance_status is None:
            state = 'not_recorded'
        else:
            continue
        # Two bookings for one person on one session: attendance wins,
        # then absence. Never two cells, never a double count.
        prior = cell_state.get(key)
        rank = {'attended': 3, 'absent': 2, 'not_recorded': 1}
        if prior is None or rank[state] > rank[prior]:
            cell_state[key] = state

    matrix = [
        SeriesMatrixRow(
            user_id=a.user_id,
            name=a.name,
            cells=[
                SeriesMatrixCell(
                    event_id=e.id,
                    state=cell_state.get((a.user_id, e.id), 'none'),
                )
                for e in completed_events
            ],
        )
        for a in attendees
    ]

    # ── Day of the week, in the Collective's own zone ──────────────
    _DAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday',
             'Friday', 'Saturday', 'Sunday')
    dow_sessions: dict[int, int] = defaultdict(int)
    dow_attended: dict[int, int] = defaultdict(int)
    dow_eligible: dict[int, int] = defaultdict(int)
    for e in completed_events:
        local = _local(e.starts_at, tz)
        if local is None:
            continue
        wd = local.weekday()
        dow_sessions[wd] += 1
        dow_attended[wd] += session_tallies[e.id].attended
        dow_eligible[wd] += session_tallies[e.id].eligible
    day_of_week = [
        DayOfWeekRow(
            weekday=wd,
            label=_DAYS[wd],
            completed_sessions=dow_sessions[wd],
            total_attendances=dow_attended[wd],
            average_attendance=(
                round(dow_attended[wd] / dow_sessions[wd], 1)
                if dow_sessions[wd] else None
            ),
            attendance_rate=_rate(dow_attended[wd], dow_eligible[wd]),
        )
        for wd in sorted(dow_sessions)
    ]

    # ── Booking type, reusing the single-gathering vocabulary ──────
    bt_bookings: dict[str, int] = defaultdict(int)
    bt_attended: dict[str, int] = defaultdict(int)
    for b, _u in rows:
        if b.event_id not in completed_ids:
            continue
        event = event_by_id[b.event_id]
        if not _in_finish_cohort(event, b):
            continue
        label = _ticket_label(event, b)
        bt_bookings[label] += 1
        if b.attendance_status == "attended":
            bt_attended[label] += 1
    booking_types = [
        BookingTypeRow(
            label=label,
            bookings=bt_bookings[label],
            attended=bt_attended[label],
            attendance_rate=_rate(bt_attended[label], bt_bookings[label]),
        )
        for label in sorted(bt_bookings)
    ]

    # ── Most / least attended, as sets rather than a single winner ─
    most_attended: list[str] = []
    least_attended: list[str] = []
    if trend:
        high = max(p.attended for p in trend)
        low = min(p.attended for p in trend)
        most_attended = [p.event_id for p in trend if p.attended == high]
        # When every session drew the same number there is no "least",
        # and naming them all as both would be noise.
        if low != high:
            least_attended = [p.event_id for p in trend if p.attended == low]

    summary = SeriesAttendanceSummary(
        completed_sessions=len(completed_events),
        total_sessions=len(events),
        unfinished_sessions=sum(
            1 for s in sessions if s.report_status in ('not_finished', 'future')
        ),
        cancelled_sessions=sum(
            1 for s in sessions if s.report_status == 'cancelled'
        ),
        unique_attendees=unique_attendees,
        total_attendances=total_attended,
        average_attendance_per_session=(
            round(total_attended / len(completed_events), 1)
            if completed_events else None
        ),
        total_absences=total_absent,
        eligible_bookings=eligible,
        not_recorded=total_not_recorded,
        attendance_rate=_rate(total_attended, eligible),
    )

    return SeriesAttendanceReport(
        header=SeriesAttendanceHeader(
            space_slug=space.slug,
            space_name=space.name,
            space_timezone=getattr(space, "timezone", None),
            series_slug=series.slug,
            series_title=series.title,
            series_status=series.status,
            starts_at=series.starts_at,
            ends_at=series.ends_at,
        ),
        summary=summary,
        sessions=sessions,
        attendees=attendees,
        trend=trend,
        matrix=matrix,
        day_of_week=day_of_week,
        booking_types=booking_types,
        histories=dict(histories),
        most_attended=most_attended,
        least_attended=least_attended,
    )


# ---------------------------------------------------------------------------
# Endpoints — read-only, every one of them
# ---------------------------------------------------------------------------


@router.get(
    "/spaces/{slug}/gathering-series/{series_slug}/attendance",
    response_model=SeriesAttendanceReport,
    summary="Consolidated attendance across a Gathering Series",
)
def get_series_attendance(
    slug: str,
    series_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> SeriesAttendanceReport:
    space, series = _load_series_for_manage(slug, series_slug, current_user, db)
    return build_report(db, space=space, series=series)


def _csv_response(buf: io.StringIO, filename: str) -> StreamingResponse:
    data = buf.getvalue().encode("utf-8")

    def _iter() -> Iterable[bytes]:
        yield data

    return StreamingResponse(
        _iter(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, max-age=0, no-store",
        },
    )


def _slugify(value: str | None, fallback: str) -> str:
    s = (value or fallback).lower().replace(" ", "-")
    s = "".join(c for c in s if c.isalnum() or c in ("-", "_"))[:60]
    return s or fallback


def _pct(value: float | None) -> str:
    """A rate for a spreadsheet. Empty, never "0%", when unavailable —
    the same distinction the report draws on screen."""
    return "" if value is None else f"{value:.1f}%"


@router.get("/spaces/{slug}/gathering-series/{series_slug}/attendance/sessions.csv")
def export_series_sessions_csv(
    slug: str,
    series_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    """One row per completed Gathering.

    Completed only: a row for a session nobody finished would carry
    zeros that read as "nobody came". The header states how many were
    left out so the omission is visible rather than silent.
    """
    space, series = _load_series_for_manage(slug, series_slug, current_user, db)
    report = build_report(db, space=space, series=series)
    tz = _space_tz(space)

    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writerow([_csv_safe(f"Fresh Collective — {series.title} — session summary")])
    w.writerow([_csv_safe("Collective"), _csv_safe(space.name)])
    w.writerow([_csv_safe("Series status"), _csv_safe(series.status)])
    w.writerow([
        _csv_safe("Completed sessions"),
        f"{report.summary.completed_sessions} of {report.summary.total_sessions}",
    ])
    w.writerow([_csv_safe("Not finished or scheduled"), report.summary.unfinished_sessions])
    w.writerow([_csv_safe("Cancelled"), report.summary.cancelled_sessions])
    w.writerow([_csv_safe("Unique attendees"), report.summary.unique_attendees])
    w.writerow([_csv_safe("Total attendances"), report.summary.total_attendances])
    w.writerow([_csv_safe("Total absences"), report.summary.total_absences])
    w.writerow([_csv_safe("Overall attendance rate"), _pct(report.summary.attendance_rate)])
    w.writerow([])
    w.writerow([
        _csv_safe("Session"), _csv_safe("Date (local)"), _csv_safe("Time (local)"),
        _csv_safe("Eligible bookings"), _csv_safe("Attended"), _csv_safe("Absent"),
        _csv_safe("Not recorded"), _csv_safe("Attendance rate"),
    ])
    sessions_by_id = {s.event_id: s for s in report.sessions}
    for point in report.trend:
        s = sessions_by_id[point.event_id]
        local = _local(s.starts_at, tz)
        w.writerow([
            _csv_safe(s.title),
            _csv_safe(local.date().isoformat() if local else ""),
            _csv_safe(local.strftime("%H:%M") if local else ""),
            s.attended + s.absent,
            s.attended,
            s.absent,
            s.not_recorded,
            _csv_safe(_pct(s.attendance_rate)),
        ])

    name = f"series-attendance-sessions-{_slugify(series.slug, 'series')}.csv"
    return _csv_response(buf, name)


@router.get("/spaces/{slug}/gathering-series/{series_slug}/attendance/detail.csv")
def export_series_detail_csv(
    slug: str,
    series_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    """One row per attendance record across the Series.

    The same rows the Attendees tab is built from, so the file and
    the screen cannot disagree.
    """
    space, series = _load_series_for_manage(slug, series_slug, current_user, db)
    report = build_report(db, space=space, series=series)
    tz = _space_tz(space)

    by_user = {a.user_id: a for a in report.attendees}

    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writerow([_csv_safe(f"Fresh Collective — {series.title} — attendance detail")])
    w.writerow([_csv_safe("Collective"), _csv_safe(space.name)])
    w.writerow([_csv_safe("Overall attendance rate"), _pct(report.summary.attendance_rate)])
    w.writerow([])
    w.writerow([
        _csv_safe("Attendee"), _csv_safe("Email"), _csv_safe("Attendee ID"),
        _csv_safe("Session"), _csv_safe("Date (local)"), _csv_safe("Time (local)"),
        _csv_safe("Booking type"), _csv_safe("Payment"),
        _csv_safe("Attendance"), _csv_safe("Counts towards totals"),
    ])
    for user_id, items in sorted(
        report.histories.items(),
        key=lambda kv: ((by_user[kv[0]].name or "").lower(), kv[0]),
    ):
        a = by_user[user_id]
        for item in items:
            local = _local(item.starts_at, tz)
            w.writerow([
                _csv_safe(a.name or ""),
                _csv_safe(a.email or ""),
                _csv_safe(user_id),
                _csv_safe(item.title),
                _csv_safe(local.date().isoformat() if local else ""),
                _csv_safe(local.strftime("%H:%M") if local else ""),
                _csv_safe(item.ticket_label),
                _csv_safe(item.payment_label),
                _csv_safe(item.attendance_status),
                _csv_safe("yes" if item.counts_towards_totals else "no"),
            ])

    name = f"series-attendance-detail-{_slugify(series.slug, 'series')}.csv"
    return _csv_response(buf, name)


__all__ = ["router", "build_report"]
