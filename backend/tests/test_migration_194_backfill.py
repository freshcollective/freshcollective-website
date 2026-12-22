"""Migration 194 must not retire eligibility that was never used.

All six outstanding approvals were enumerated in production and
agreed to be historical, so the clause stamps every approved row that
still carries no ``admitted_at``. These tests pin it to the shapes
those six actually have — in particular the two Beach Life rows, whose
timestamps killed an earlier, cleverer version:

    joined_at  2026-10-02 11:47:13.18036
    updated_at 2026-10-02 11:47:13.192191

The deployed code created the membership and *then* stamped the
request, so ``joined_at >= updated_at`` is false by twelve
milliseconds and both rows would have been missed. Sub-second ordering
between two writes in one transaction is not a fact to reason from,
and nothing here reasons from it.

They run the migration's **real** statements rather than restating the
SQL, so the test cannot drift from what ships.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from app.models.platform import (
    SpaceAccessRequest,
    SpaceMembership,
    SpaceMembershipStatus,
)

_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "alembic" / "versions" / "194_eligibility_backfill.py"
)


@pytest.fixture
def run_backfill(db):
    """Execute migration 194's upgrade() inside the test transaction.

    ``op.execute`` is swapped for one that runs against this session,
    so the statements under test are the ones that will ship — not a
    copy that can drift from them.
    """
    if not _MIGRATION.exists():                      # pragma: no cover
        pytest.skip("194 is held back and not in the tree")

    spec = importlib.util.spec_from_file_location("_mig194", _MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class _Op:
        @staticmethod
        def execute(stmt):
            db.execute(text(str(stmt)))

    mod.op = _Op

    def _run():
        mod.upgrade()
        db.flush()

    return _run


def _approved(db, space, user, *, when):
    row = SpaceAccessRequest(
        id=f"ar_{user.id[-8:]}",
        space_id=space.id,
        user_id=user.id,
        status="approved",
        admitted_at=None,
    )
    db.add(row)
    db.flush()
    # created_at/updated_at carry server defaults; set the approval
    # moment explicitly so the comparison against removal is real.
    row.updated_at = when
    db.flush()
    return row


def _membership(db, space, user, *, status, removed_at=None):
    row = SpaceMembership(
        id=f"sm_{user.id[-8:]}",
        space_id=space.id,
        user_id=user.id,
        role="learner",
        status=status,
        removed_at=removed_at,
    )
    db.add(row)
    db.flush()
    return row


class TestTheSixProductionShapes:
    """One test per shape the six real rows have."""

    def test_a_historical_removal_with_no_timestamps_is_spent(
        self, db, make_space, make_user, run_backfill,
    ):
        """Beach Life, both rows: membership ``removed``, no
        ``removed_at``, no ``removal_kind``, and ``updated_at`` a few
        milliseconds *after* ``joined_at``.

        A former member needs fresh eligibility, so their old approval
        must not keep standing.
        """
        space, person = make_space(), make_user()
        joined = datetime(2026, 10, 2, 11, 47, 13, 180360)
        m = _membership(
            db, space, person,
            status=SpaceMembershipStatus.removed, removed_at=None,
        )
        m.removal_kind = None
        m.joined_at = joined
        db.flush()
        req = _approved(
            db, space, person,
            when=datetime(2026, 10, 2, 11, 47, 13, 192191),
        )
        assert m.joined_at < req.updated_at, (
            "precondition: the real rows are ordered this way round"
        )

        run_backfill()

        db.refresh(req)
        assert req.admitted_at is not None, (
            "a historical approval still grants readmission authority"
        )

    def test_a_historical_active_membership_is_spent(
        self, db, make_space, make_user, run_backfill,
    ):
        """Moonlit Circle, three rows: still members, approval long
        since used."""
        space, person = make_space(), make_user()
        _membership(db, space, person, status=SpaceMembershipStatus.active)
        req = _approved(
            db, space, person, when=datetime(2026, 10, 24, 5, 9, 3, 432780),
        )

        run_backfill()

        db.refresh(req)
        assert req.admitted_at is not None

    def test_a_reactivated_membership_is_spent(
        self, db, make_space, make_user, run_backfill,
    ):
        """Moonlit Circle, Jenson: readmitted, and his approval is
        spent by the same rule rather than left outstanding."""
        space, person = make_space(), make_user()
        m = _membership(db, space, person, status=SpaceMembershipStatus.active)
        m.removal_kind = None
        db.flush()
        req = _approved(db, space, person, when=datetime.utcnow())

        run_backfill()

        db.refresh(req)
        assert req.admitted_at is not None

    def test_it_stamps_the_approval_moment_not_now(
        self, db, make_space, make_user, run_backfill,
    ):
        """``admitted_at = updated_at``, so the history says when the
        approval was acted on rather than when the migration ran."""
        space, person = make_space(), make_user()
        _membership(db, space, person, status=SpaceMembershipStatus.active)
        when = datetime(2026, 10, 24, 5, 9, 3, 432780)
        req = _approved(db, space, person, when=when)

        run_backfill()

        db.refresh(req)
        assert req.admitted_at == when

    def test_an_already_stamped_approval_is_not_restamped(
        self, db, make_space, make_user, run_backfill,
    ):
        space, person = make_space(), make_user()
        _membership(db, space, person, status=SpaceMembershipStatus.active)
        req = _approved(db, space, person, when=datetime.utcnow())
        stamped = datetime(2026, 11, 1, 12, 0, 0)
        req.admitted_at = stamped
        db.flush()

        run_backfill()

        db.refresh(req)
        assert req.admitted_at == stamped

    def test_a_pending_request_is_untouched(
        self, db, make_space, make_user, run_backfill,
    ):
        """Only approvals are spent. Somebody still waiting keeps
        their place in the queue."""
        from app.models.platform import SpaceAccessRequest
        space, person = make_space(), make_user()
        req = SpaceAccessRequest(
            id=f"ar_{person.id[-8:]}", space_id=space.id,
            user_id=person.id, status="pending", admitted_at=None,
        )
        db.add(req)
        db.flush()

        run_backfill()

        db.refresh(req)
        assert req.status == "pending"
        assert req.admitted_at is None
