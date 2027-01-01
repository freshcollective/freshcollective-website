"""EMBODY: Term 4 2026 has ended, but its Series card still shows on
the member-facing Gatherings landing.

What was wrong
---------------
``list_member_gathering_series`` filtered only on
``EventSeries.status == "published"`` — never on dates. A Series stays
``published`` forever unless a creator archives it, so a finished term
sat on the "upcoming" page next to a genuinely upcoming one,
indefinitely, and Past Gatherings had no Series concept at all to move
it to.

The fix reuses ``services/series_lifecycle`` — already correct, and
already wired up on the creator side — on the member-facing endpoint
too, behind an optional ``?scope=upcoming|archive`` parameter that
defaults to the old, unfiltered behaviour for any caller that does not
ask for a scope.

One member-visibility rule this file pins deliberately: an explicitly
``archived`` Series never appears in *either* scope here, even though
the creator-side archive includes it. The base query only ever
considers ``status == "published"`` rows, so that rule falls out for
free rather than needing its own branch — which is exactly the
intentional, unchanged behaviour to test for.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_member_series_archive_visibility.py
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import get_optional_user
from app.core.database import get_db
from app.main import app
from app.models.platform import EventSeries, SpaceMembership, SpaceMembershipStatus


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def space(make_space):
    return make_space(timezone="Australia/Melbourne")


@pytest.fixture
def member(db, space, make_user):
    user = make_user(role="user")
    db.add(SpaceMembership(
        id=_uid("sm"), space_id=space.id, user_id=user.id,
        role="learner", status=SpaceMembershipStatus.active,
    ))
    db.flush()
    return user


@pytest.fixture
def client(db, member):
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_optional_user] = lambda: member
    yield TestClient(app)
    app.dependency_overrides.clear()


def make_series(db, space, title, *, status="published",
                starts_days=-90, ends_days=-10, **kw) -> EventSeries:
    now = datetime.utcnow()
    ends_at = kw.pop(
        "ends_at",
        None if ends_days is None else now + timedelta(days=ends_days),
    )
    row = EventSeries(
        id=_uid("es"), space_id=space.id, title=title,
        slug=f"s-{uuid.uuid4().hex[:8]}",
        starts_at=now + timedelta(days=starts_days),
        ends_at=ends_at,
        status=status,
        **kw,
    )
    db.add(row)
    db.flush()
    return row


def _local_end_of_today(space) -> datetime:
    """Today's 23:59:59 on the Collective's own clock, as the bare
    calendar-marker value a Series' ``ends_at`` actually stores."""
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(space.timezone)
    local_now = datetime.utcnow().replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    return local_now.replace(
        hour=23, minute=59, second=59, microsecond=0, tzinfo=None,
    )


def series_url(space, scope: str | None = None) -> str:
    base = f"/api/spaces/{space.slug}/gathering-series"
    return f"{base}?scope={scope}" if scope else base


def listed(client, space, scope: str | None = None) -> list[dict]:
    r = client.get(series_url(space, scope))
    assert r.status_code == 200, r.text
    return r.json()


def titles(rows: list[dict]) -> list[str]:
    return [row["title"] for row in rows]


# ---------------------------------------------------------------------------
# The EMBODY example, and every lifecycle around it
# ---------------------------------------------------------------------------


class TestTheEmbodyExample:
    @pytest.fixture
    def embody_terms(self, db, space):
        return {
            "term1_2027": make_series(
                db, space, "Term 1 2027", starts_days=33, ends_days=84,
            ),
            "term4_2026": make_series(
                db, space, "Term 4 2026", starts_days=-86, ends_days=-19,
            ),
        }

    def test_the_ended_term_no_longer_appears_on_upcoming(
        self, client, space, embody_terms,
    ):
        upcoming = titles(listed(client, space, "upcoming"))
        assert "Term 1 2027" in upcoming
        assert "Term 4 2026" not in upcoming

    def test_the_ended_term_is_reachable_through_past_gatherings(
        self, client, space, embody_terms,
    ):
        archive = titles(listed(client, space, "archive"))
        assert archive == ["Term 4 2026"]

    def test_unscoped_call_keeps_the_old_everything_behaviour(
        self, client, space, embody_terms,
    ):
        """Backward compatibility for any caller that has not adopted
        ``scope`` — the exact pre-fix response shape."""
        everything = titles(listed(client, space))
        assert set(everything) == {"Term 1 2027", "Term 4 2026"}


class TestEveryLifecycleState:
    @pytest.fixture
    def every_state(self, db, space):
        rows = {
            "future_no_gatherings": make_series(
                db, space, "Scheduled, Empty So Far",
                starts_days=10, ends_days=90,
            ),
            "running_with_remaining": make_series(
                db, space, "Running, Sessions Left",
                starts_days=-10, ends_days=40,
            ),
            "completed": make_series(
                db, space, "Finished Last Month",
                starts_days=-120, ends_days=-20,
            ),
            "archived": make_series(
                db, space, "Put Away By Creator", status="archived",
                starts_days=-240, ends_days=-140,
            ),
            "draft": make_series(
                db, space, "Not Yet Published", status="draft",
                starts_days=200, ends_days=260,
            ),
            "ongoing": make_series(
                db, space, "Open Circle, No End Date",
                starts_days=-400, ends_days=None,
            ),
            "ends_today": make_series(
                db, space, "Ends Today",
                starts_days=-30,
                # The boundary case: a calendar end date of "today",
                # still running until the local end-of-day instant
                # passes. Set explicitly to the Collective's local
                # 23:59:59 today, rather than via the relative helper
                # above, so it lands strictly after "now" regardless
                # of the instant the test happens to run at.
                ends_days=None,
                ends_at=_local_end_of_today(space),
            ),
        }
        db.commit()
        return rows

    def test_upcoming_scope(self, client, space, every_state):
        upcoming = titles(listed(client, space, "upcoming"))
        assert "Scheduled, Empty So Far" in upcoming
        assert "Running, Sessions Left" in upcoming
        assert "Open Circle, No End Date" in upcoming
        assert "Ends Today" in upcoming
        assert "Finished Last Month" not in upcoming
        # Neither a draft nor an archived Series was ever visible to a
        # member on any scope — unchanged by this fix.
        assert "Not Yet Published" not in upcoming
        assert "Put Away By Creator" not in upcoming

    def test_archive_scope(self, client, space, every_state):
        archive = titles(listed(client, space, "archive"))
        assert archive == ["Finished Last Month"]
        # Explicitly-archived stays exactly as member-invisible as it
        # was before this fix — it does NOT become reachable through
        # Past Gatherings just because the creator-side archive
        # treats it the same bucket as a naturally-completed term.
        assert "Put Away By Creator" not in archive
        assert "Not Yet Published" not in archive

    def test_draft_and_archived_never_leak_through_any_scope(
        self, client, space, every_state,
    ):
        for scope in (None, "upcoming", "archive"):
            rows = titles(listed(client, space, scope))
            assert "Not Yet Published" not in rows
            assert "Put Away By Creator" not in rows

    def test_archive_is_sorted_most_recently_finished_first(
        self, db, client, space, every_state,
    ):
        extra = make_series(
            db, space, "Finished Longer Ago", starts_days=-300, ends_days=-200,
        )
        db.commit()
        archive = titles(listed(client, space, "archive"))
        assert archive == ["Finished Last Month", "Finished Longer Ago"]


# ---------------------------------------------------------------------------
# Cancelled Gatherings inside a Series — the Series' own lifecycle does
# not depend on its occurrences, only its own dates.
# ---------------------------------------------------------------------------


class TestTheSeriesDetailPageIsUnaffected:
    """The landing list now hides a finished Series; its own detail
    page must not. Direct links, and the card on Past Gatherings that
    points straight at this page, depend on it still answering."""

    def test_a_completed_series_detail_page_still_lists_its_past_gatherings(
        self, db, client, space, make_event,
    ):
        series = make_series(
            db, space, "Finished Term", starts_days=-90, ends_days=-10,
        )
        make_event(
            space=space, series_id=series.id, title="Week 1",
            starts_at=datetime.utcnow() - timedelta(days=80),
            ends_at=datetime.utcnow() - timedelta(days=80) + timedelta(hours=1),
        )
        db.commit()

        r = client.get(f"/api/spaces/{space.slug}/gathering-series/{series.slug}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["total_gathering_count"] == 1
        assert len(body["past_gatherings"]) == 1
        assert body["past_gatherings"][0]["title"] == "Week 1"

    def test_a_gathering_scheduled_beyond_its_series_end_date_still_shows_there_as_upcoming(
        self, db, client, space, make_event,
    ):
        """No validation stops a Gathering from being scheduled past
        its own Series' end date — a pre-existing characteristic, not
        something this fix introduces. The straggler Gathering is no
        longer reachable from the member landing once its Series is
        classified completed (that Series now belongs on Past
        Gatherings instead), but it must still be genuinely upcoming
        and visible once a viewer opens the Series itself, whether via
        a direct link or via the Series card on Past Gatherings."""
        series = make_series(
            db, space, "Finished Term With A Straggler",
            starts_days=-90, ends_days=-10,
        )
        make_event(
            space=space, series_id=series.id, title="Make-Up Session",
            starts_at=datetime.utcnow() + timedelta(days=5),
            ends_at=datetime.utcnow() + timedelta(days=5, hours=1),
        )
        db.commit()

        # Hidden from the member landing's upcoming scope — its Series
        # has finished, so the Series itself is off that page.
        upcoming = titles(listed(client, space, "upcoming"))
        assert "Finished Term With A Straggler" not in upcoming

        # Reachable through Past Gatherings…
        archive = titles(listed(client, space, "archive"))
        assert "Finished Term With A Straggler" in archive

        # …and, once opened, the straggler Gathering is still
        # genuinely upcoming rather than silently lost.
        r = client.get(
            f"/api/spaces/{space.slug}/gathering-series/{series.slug}",
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["upcoming_gatherings"]) == 1
        assert body["upcoming_gatherings"][0]["title"] == "Make-Up Session"


class TestCancelledGatheringsDoNotAffectSeriesLifecycle:
    def test_a_completed_series_with_only_cancelled_sessions_is_still_archived(
        self, db, client, space, make_event,
    ):
        series = make_series(
            db, space, "Term With A Cancelled Session",
            starts_days=-90, ends_days=-10,
        )
        make_event(
            space=space, series_id=series.id, title="Cancelled Session",
            status="cancelled",
            starts_at=datetime.utcnow() - timedelta(days=50),
            ends_at=datetime.utcnow() - timedelta(days=50) + timedelta(hours=1),
        )
        db.commit()
        archive = titles(listed(client, space, "archive"))
        assert "Term With A Cancelled Session" in archive
