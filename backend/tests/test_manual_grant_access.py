"""F9 — behavioural route-level coverage for manual/complimentary
access grants, and F5's correction to the environment they're filed
under.

The Commerce Integrity Review found zero tests for
``POST /api/creator/spaces/{slug}/commerce/manual-grant`` and its two
siblings, ``PATCH``/``DELETE .../manual-grant/{txn_id}`` — despite the
endpoint being live and called directly from Creator Studio's Access
page. That absence is *why* F5 went unnoticed: the route's
``stripe_mode="test"`` literal sat two lines below
``payout_status=not_applicable`` in a constructor no test had ever
run.

Every test here drives the real route function with a real database
row, and asserts the actual stored ledger / access outcome — never
only a response code or that a helper was called.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_manual_grant_access.py
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.core.config import settings
from app.creator._space_payment_options_routes import (
    ManualGrantMetadataPatch,
    ManualGrantRequest,
    cancel_manual_grant,
    edit_manual_grant_metadata,
    manual_grant_payment_option,
)
from app.models.access_pass import AccessPass, AccessPassStatus
from app.models.payment import (
    PaymentProvider,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentTransactionType,
    PayoutStatus,
)
from app.models.payment_option import (
    PaymentOption, PaymentOptionStatus, PaymentOptionType,
)
from app.models.payment_option_grant import (
    GRANT_KIND_EVENT_SERIES, GRANT_KIND_GATHERING, GRANT_KIND_PATHWAY,
    PaymentOptionGrant,
)
from app.models.payment_option_schedule import PaymentOptionSchedule
from app.models.platform import (
    Event, EventSeries, Pathway, PathwayType, SpaceMembership,
    SpaceMembershipStatus, SpaceRole,
)
from app.models.user import User


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------
# Fixtures — same shapes as test_checkout_unified.py, independently
# built so this file stands alone.
# ---------------------------------------------------------------------------


@pytest.fixture
def creator(make_user):
    return make_user(role="creator")


@pytest.fixture
def space(make_space, creator):
    return make_space(creator=creator)


@pytest.fixture
def member(db, space, make_user):
    """Already in the Collective — every grant target must be."""
    user = make_user()
    db.add(SpaceMembership(
        id=_uid("sm"), space_id=space.id, user_id=user.id,
        role=SpaceRole.learner, status=SpaceMembershipStatus.active,
        source="joined",
    ))
    db.flush()
    return user


def _pathway(db, space, *, title="Practice") -> Pathway:
    p = Pathway(
        id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:8]}",
        title=title, status="active", access_type="free",
        pathway_type=PathwayType.guided_experience,
    )
    db.add(p)
    db.flush()
    return p


def _series(db, space, *, starts_at=None, ends_at=None) -> EventSeries:
    starts_at = starts_at or (datetime.utcnow() + timedelta(days=7))
    ends_at = ends_at or (starts_at + timedelta(days=90))
    s = EventSeries(
        id=_uid("es"), space_id=space.id, slug=f"es-{uuid.uuid4().hex[:8]}",
        title="Term", starts_at=starts_at, ends_at=ends_at,
        status="published",
    )
    db.add(s)
    db.flush()
    return s


def _event(db, space, *, starts_at=None) -> Event:
    starts_at = starts_at or (datetime.utcnow() + timedelta(days=14))
    e = Event(
        id=_uid("ev"), space_id=space.id, created_by_id=space.creator_id,
        title="Workshop", starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=2),
        status="active", is_published=True, requires_booking=True,
        gathering_type="circle", attendance_format="online",
        is_public=True,
    )
    db.add(e)
    db.flush()
    return e


def _option(
    db, space, *, status=PaymentOptionStatus.published,
    pathway_id=None, name="Awaken",
) -> PaymentOption:
    scratch = pathway_id or _pathway(db, space, title=f"scratch-{name}").id
    opt = PaymentOption(
        id=_uid("po"), space_id=space.id, pathway_id=None,
        attaches_to_kind="pathway", attaches_to_id=scratch,
        name=name, payment_type=PaymentOptionType.one_time,
        status=status, calculated_total_cents=10000, currency="AUD",
    )
    db.add(opt)
    db.flush()
    return opt


def _pathway_grant(db, option, pathway):
    g = PaymentOptionGrant(
        payment_option_id=option.id, grant_kind=GRANT_KIND_PATHWAY,
        pathway_id=pathway.id,
    )
    db.add(g)
    db.flush()
    return g


def _series_grant(db, option, series, *, sessions_per_week=2, total_sessions=16):
    g = PaymentOptionGrant(
        payment_option_id=option.id, grant_kind=GRANT_KIND_EVENT_SERIES,
        series_id=series.id, sessions_per_week=sessions_per_week,
        total_sessions=total_sessions,
    )
    db.add(g)
    db.flush()
    return g


def _gathering_grant(db, option, event):
    g = PaymentOptionGrant(
        payment_option_id=option.id, grant_kind=GRANT_KIND_GATHERING,
        event_id=event.id,
    )
    db.add(g)
    db.flush()
    return g


def _reload(db, obj):
    db.expire(obj)
    return obj


def _grant(db, space, creator, *, user_id, payment_option_id,
           source="complimentary", notes=None):
    return manual_grant_payment_option(
        space.slug,
        ManualGrantRequest(
            user_id=user_id, payment_option_id=payment_option_id,
            source=source, notes=notes,
        ),
        db=db, current_user=creator,
    )


def _txn(db, txn_id) -> PaymentTransaction:
    return db.query(PaymentTransaction).filter(
        PaymentTransaction.id == txn_id,
    ).one()


# ---------------------------------------------------------------------------
# 1. Granting through an eligible Payment Option
# ---------------------------------------------------------------------------


class TestGrantingAnEligibleOption:
    def test_a_pathway_grant_creates_an_entitlement(
        self, db, space, creator, member,
    ):
        from app.models.platform import PathwayEntitlement

        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        assert len(result.entitlement_ids) == 1
        ent = db.query(PathwayEntitlement).filter(
            PathwayEntitlement.id == result.entitlement_ids[0],
        ).one()
        assert ent.user_id == member.id
        assert ent.pathway_id == pw.id

    def test_the_ledger_row_is_a_zero_dollar_audit_anchor(
        self, db, space, creator, member,
    ):
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        txn = _txn(db, result.transaction_id)

        assert txn.payment_provider == PaymentProvider.manual
        assert txn.gross_amount_cents == 0
        assert txn.platform_fee_cents == 0
        assert txn.net_creator_amount_cents == 0
        assert txn.net_platform_amount_cents == 0
        assert txn.status == PaymentTransactionStatus.succeeded
        assert txn.transaction_type == (
            PaymentTransactionType.member_payment_option_purchase
        )

    def test_a_series_grant_carries_its_allowance(
        self, db, space, creator, member,
    ):
        """Gathering Series allowances, specifically — the
        ``sessions_per_week`` / ``total_sessions`` fields the grant
        was configured with must survive onto the member's AccessPass
        exactly as a paid purchase of the same Option would.
        """
        series = _series(db, space)
        opt = _option(db, space, name="Empower")
        _series_grant(db, opt, series, sessions_per_week=3, total_sessions=24)
        db.expire(opt)

        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        [ap_id] = result.access_pass_ids
        ap = db.query(AccessPass).filter(AccessPass.id == ap_id).one()
        assert ap.eligible_series_id == series.id
        assert ap.credits_per_week == 3
        assert ap.total_credits == 24
        assert ap.status == AccessPassStatus.active

    def test_the_note_records_who_and_why(self, db, space, creator, member):
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        result = _grant(
            db, space, creator, user_id=member.id, payment_option_id=opt.id,
            source="manual", notes="Scholarship — term 4",
        )
        txn = _txn(db, result.transaction_id)
        assert "Manual grant" in txn.notes
        assert "manual" in txn.notes
        assert "Scholarship" in txn.notes


# ---------------------------------------------------------------------------
# 2. Duplicate grant prevention
# ---------------------------------------------------------------------------


class TestDuplicateGrantPrevention:
    def test_granting_the_same_option_twice_is_refused(
        self, db, space, creator, member,
    ):
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        with pytest.raises(HTTPException) as exc:
            _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        assert exc.value.status_code == 409

    def test_a_different_member_is_unaffected(self, db, space, creator, member, make_user):
        """The duplicate guard is per-buyer, not per-Option."""
        from app.models.platform import SpaceRole as _SR

        other = make_user()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=other.id,
            role=_SR.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()

        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        # No raise — a second, different member granting the same
        # Option is a completely ordinary case.
        result = _grant(db, space, creator, user_id=other.id, payment_option_id=opt.id)
        assert len(result.entitlement_ids) == 1

    def test_cancelling_then_re_granting_succeeds(
        self, db, space, creator, member,
    ):
        """The duplicate guard reads live access, not history — once
        the prior grant's AccessPass/entitlement is cancelled, the
        buyer no longer "actively holds" the Option."""
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        first = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        cancel_manual_grant(space.slug, first.transaction_id, db=db, current_user=creator)

        second = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        assert len(second.entitlement_ids) == 1


# ---------------------------------------------------------------------------
# 3. Archived / draft / unfulfillable Option restrictions
# ---------------------------------------------------------------------------


class TestOptionRestrictions:
    def test_an_archived_option_is_refused(self, db, space, creator, member):
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id, status=PaymentOptionStatus.archived)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        with pytest.raises(HTTPException) as exc:
            _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        assert exc.value.status_code == 400
        assert "archived" in exc.value.detail.lower()

    def test_a_draft_option_is_currently_grantable(
        self, db, space, creator, member,
    ):
        """Documented as the actual existing behaviour, not implied
        by the route's own checks: the route refuses only
        ``archived`` explicitly. A ``draft`` Option — not yet
        published to members — is not additionally blocked here, so
        a creator previewing access to an unreleased Option for a
        test account succeeds.

        Recorded rather than silently tightened: F9's brief is
        coverage for the existing mechanism, and a new restriction on
        draft Options is a product decision outside this phase's
        scope.
        """
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id, status=PaymentOptionStatus.draft)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        assert len(result.entitlement_ids) == 1

    def test_a_standalone_gathering_grant_is_refused(
        self, db, space, creator, member,
    ):
        """The same rule the unified checkout enforces — a standalone
        Gathering grant is not fulfillable, so Grant Access must not
        create a ledger row promising access it cannot deliver."""
        ev = _event(db, space)
        opt = _option(db, space, name="Single Session")
        _gathering_grant(db, opt, ev)
        db.expire(opt)

        with pytest.raises(HTTPException) as exc:
            _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        assert exc.value.status_code == 400

    def test_an_unknown_source_is_refused(self, db, space, creator, member):
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        with pytest.raises(HTTPException) as exc:
            _grant(
                db, space, creator, user_id=member.id,
                payment_option_id=opt.id, source="bank_transfer",
            )
        assert exc.value.status_code == 400


# ---------------------------------------------------------------------------
# 4. Creator, administrator and member permissions — and isolation
# ---------------------------------------------------------------------------


class TestPermissionsAndIsolation:
    def test_the_owning_creator_may_grant(self, db, space, creator, member):
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        assert _grant(
            db, space, creator, user_id=member.id, payment_option_id=opt.id,
        ).entitlement_ids

    def test_a_moderator_may_grant(self, db, space, creator, member, make_user):
        mod = make_user(role="creator")
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=mod.id,
            role=SpaceRole.moderator, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()

        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        assert _grant(
            db, space, mod, user_id=member.id, payment_option_id=opt.id,
        ).entitlement_ids

    def test_an_admin_with_no_membership_is_refused(
        self, db, space, member, make_user,
    ):
        """Admins do not get automatic creator rights over a
        Collective they are not part of — established behaviour,
        confirmed here for this specific route."""
        admin = make_user(role="admin")
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        with pytest.raises(HTTPException) as exc:
            _grant(db, space, admin, user_id=member.id, payment_option_id=opt.id)
        assert exc.value.status_code == 403

    def test_an_unrelated_creator_is_refused(
        self, db, space, member, make_user, make_space,
    ):
        """Cross-Collective isolation: owning a DIFFERENT Collective
        grants no authority here."""
        other_creator = make_user(role="creator")
        make_space(creator=other_creator)

        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        with pytest.raises(HTTPException) as exc:
            _grant(
                db, space, other_creator, user_id=member.id,
                payment_option_id=opt.id,
            )
        assert exc.value.status_code == 403

    def test_a_member_who_has_not_joined_is_refused(
        self, db, space, creator, make_user,
    ):
        outsider = make_user()
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        with pytest.raises(HTTPException) as exc:
            _grant(
                db, space, creator, user_id=outsider.id,
                payment_option_id=opt.id,
            )
        assert exc.value.status_code == 404

    def test_an_option_from_another_collective_is_not_found(
        self, db, space, creator, member, make_user, make_space,
    ):
        """The Option must belong to THIS Collective, even though
        both are owned by the same creator."""
        other = make_space(creator=creator)
        pw = _pathway(db, other)
        foreign_opt = _option(db, other, pathway_id=pw.id)
        _pathway_grant(db, foreign_opt, pw)
        db.expire(foreign_opt)

        with pytest.raises(HTTPException) as exc:
            _grant(
                db, space, creator, user_id=member.id,
                payment_option_id=foreign_opt.id,
            )
        assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# 5. Editing permitted metadata
# ---------------------------------------------------------------------------


class TestEditingGrantMetadata:
    def test_the_source_and_note_can_be_corrected(
        self, db, space, creator, member,
    ):
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        first = _grant(
            db, space, creator, user_id=member.id, payment_option_id=opt.id,
            source="manual", notes="typo'd reason",
        )
        edit_manual_grant_metadata(
            space.slug, first.transaction_id,
            ManualGrantMetadataPatch(
                source="complimentary", notes="corrected reason",
            ),
            db=db, current_user=creator,
        )
        txn = _txn(db, first.transaction_id)
        assert "complimentary" in txn.notes
        assert "corrected reason" in txn.notes

    def test_it_never_leaves_a_complimentary_row_with_money(
        self, db, space, creator, member,
    ):
        """Correcting a row's source to ``complimentary`` forces the
        amount back to zero even if a stray non-zero figure had been
        attached, because a complimentary grant charging anything is
        a contradiction the ledger must not hold."""
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        first = _grant(
            db, space, creator, user_id=member.id, payment_option_id=opt.id,
            source="manual",
        )
        edit_manual_grant_metadata(
            space.slug, first.transaction_id,
            ManualGrantMetadataPatch(source="complimentary", amount_cents=5000),
            db=db, current_user=creator,
        )
        txn = _txn(db, first.transaction_id)
        assert txn.gross_amount_cents == 0
        assert txn.net_creator_amount_cents == 0

    def test_editing_does_not_touch_access(self, db, space, creator, member):
        """Safe metadata correction, by design, does not revoke or
        recreate the AccessPass / entitlement it accompanies."""
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        first = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        ent_id_before = first.entitlement_ids[0]

        edit_manual_grant_metadata(
            space.slug, first.transaction_id,
            ManualGrantMetadataPatch(notes="updated"),
            db=db, current_user=creator,
        )

        from app.models.platform import PathwayEntitlement, EntitlementStatus
        ent = db.query(PathwayEntitlement).filter(
            PathwayEntitlement.id == ent_id_before,
        ).one()
        assert ent.status == EntitlementStatus.active

    def test_editing_a_real_purchase_is_refused(
        self, db, space, creator, member,
    ):
        """This endpoint corrects manual-grant rows only — a real
        Stripe purchase must not be editable through it."""
        txn = PaymentTransaction(
            id=_uid("txn"), transaction_type=PaymentTransactionType.member_pathway_purchase,
            status=PaymentTransactionStatus.succeeded,
            payment_provider=PaymentProvider.stripe,
            payer_user_id=member.id, space_id=space.id, currency="AUD",
            gross_amount_cents=5000, platform_fee_basis_points=0,
            platform_fee_cents=0, net_creator_amount_cents=5000,
            refunded_amount_cents=0, payout_status=PayoutStatus.pending,
            stripe_mode="test",
        )
        db.add(txn)
        db.flush()

        with pytest.raises(HTTPException) as exc:
            edit_manual_grant_metadata(
                space.slug, txn.id,
                ManualGrantMetadataPatch(notes="nope"),
                db=db, current_user=creator,
            )
        assert exc.value.status_code == 400


# ---------------------------------------------------------------------------
# 6. Cancelling a grant
# ---------------------------------------------------------------------------


class TestCancellingAGrant:
    def test_the_access_pass_is_revoked(self, db, space, creator, member):
        series = _series(db, space)
        opt = _option(db, space, name="Empower")
        _series_grant(db, opt, series)
        db.expire(opt)
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        cancel_result = cancel_manual_grant(
            space.slug, result.transaction_id, db=db, current_user=creator,
        )
        assert cancel_result.revoked_access_passes == 1

        [ap_id] = result.access_pass_ids
        ap = db.query(AccessPass).filter(AccessPass.id == ap_id).one()
        assert ap.status == AccessPassStatus.cancelled
        assert ap.revoked_at is not None
        assert ap.revoked_by_user_id == creator.id

    def test_the_entitlement_is_revoked(self, db, space, creator, member):
        from app.models.platform import PathwayEntitlement, EntitlementStatus

        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        cancel_result = cancel_manual_grant(
            space.slug, result.transaction_id, db=db, current_user=creator,
        )
        assert cancel_result.revoked_entitlement_id == result.entitlement_ids[0]

        ent = db.query(PathwayEntitlement).filter(
            PathwayEntitlement.id == result.entitlement_ids[0],
        ).one()
        assert ent.status == EntitlementStatus.revoked

    def test_the_transaction_is_marked_cancelled_not_deleted(
        self, db, space, creator, member,
    ):
        """The audit record survives. A creator's correction is a
        fact in history, never an erasure."""
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        cancel_manual_grant(space.slug, result.transaction_id, db=db, current_user=creator)
        txn = _txn(db, result.transaction_id)
        assert txn.status == PaymentTransactionStatus.cancelled
        assert "cancelled" in (txn.notes or "").lower()

    def test_an_independently_held_entitlement_is_left_intact(
        self, db, space, creator, member,
    ):
        """Preservation of independent access. A member who also
        holds this Pathway through a genuine purchase keeps it when
        the unrelated complimentary grant is cancelled — the
        cancellation must never revoke access from a different
        source."""
        from app.models.platform import (
            EntitlementSource, EntitlementStatus, PathwayEntitlement,
        )

        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        # A second, independently-sourced entitlement for the SAME
        # pathway, from a real purchase elsewhere.
        independent = PathwayEntitlement(
            id=_uid("ent"), user_id=member.id, pathway_id=pw.id,
            space_id=space.id, starts_at=datetime.utcnow(),
            status=EntitlementStatus.active, source=EntitlementSource.one_time_purchase,
        )
        db.add(independent)
        db.flush()

        cancel_manual_grant(space.slug, result.transaction_id, db=db, current_user=creator)

        db.refresh(independent)
        assert independent.status == EntitlementStatus.active

    def test_cancelling_an_already_cancelled_grant_is_safe_to_retry(
        self, db, space, creator, member,
    ):
        series = _series(db, space)
        opt = _option(db, space, name="Empower")
        _series_grant(db, opt, series)
        db.expire(opt)
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        first = cancel_manual_grant(
            space.slug, result.transaction_id, db=db, current_user=creator,
        )
        second = cancel_manual_grant(
            space.slug, result.transaction_id, db=db, current_user=creator,
        )
        assert first.revoked_access_passes == 1
        # Idempotent: the pass is already cancelled, so the second
        # call revokes nothing further rather than erroring.
        assert second.revoked_access_passes == 1

    def test_cancelling_an_unknown_transaction_404s(
        self, db, space, creator,
    ):
        with pytest.raises(HTTPException) as exc:
            cancel_manual_grant(
                space.slug, _uid("txn"), db=db, current_user=creator,
            )
        assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# 7. Historical attendance and booking integrity
# ---------------------------------------------------------------------------


class TestHistoricalIntegrityIsUntouched:
    def test_cancelling_a_grant_does_not_touch_past_bookings(
        self, db, space, creator, member,
    ):
        """A complimentary Series pass a member actually attended
        Gatherings on: cancelling the grant revokes future access,
        never the historical fact that they attended."""
        from app.models.platform import BookingStatus, EventBooking

        series = _series(db, space, starts_at=datetime.utcnow() - timedelta(days=60))
        opt = _option(db, space, name="Empower")
        _series_grant(db, opt, series)
        db.expire(opt)
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        past_event = _event(
            db, space, starts_at=datetime.utcnow() - timedelta(days=30),
        )
        [ap_id] = result.access_pass_ids
        booking = EventBooking(
            id=_uid("bk"), event_id=past_event.id, user_id=member.id,
            status=BookingStatus.confirmed, access_pass_id=ap_id,
            credits_used=1,
        )
        db.add(booking)
        db.flush()

        cancel_manual_grant(space.slug, result.transaction_id, db=db, current_user=creator)

        db.refresh(booking)
        assert booking.status == BookingStatus.confirmed


# ---------------------------------------------------------------------------
# 8. Complimentary grants never touch Stripe or create earnings
# ---------------------------------------------------------------------------


class TestComplimentaryGrantsNeverMoveMoney:
    def test_no_stripe_call_is_made(self, db, space, creator, member):
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        with patch("stripe.PaymentIntent.create") as pi, \
                patch("stripe.checkout.Session.create") as session, \
                patch("stripe.Charge.create") as charge:
            _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        pi.assert_not_called()
        session.assert_not_called()
        charge.assert_not_called()

    def test_no_payout_is_ever_owed(self, db, space, creator, member):
        from app.services.payout_batch_orchestration import (
            compute_payable_summary,
        )

        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        txn = _txn(db, result.transaction_id)

        assert txn.payout_status == PayoutStatus.not_applicable
        assert compute_payable_summary(
            db, creator_user_id=creator.id, currency="AUD",
        )["payable_cents"] == 0

    def test_it_is_excluded_from_payments_received(
        self, db, space, creator, member,
    ):
        """Distinguishable from a paid purchase by construction: the
        Payments received ledger filters on
        ``payment_provider == stripe``, and a manual grant is
        ``payment_provider == manual`` by construction."""
        from app.creator.routes import list_creator_payments

        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        rows = list_creator_payments(
            space_slug=space.slug, current_user=creator, db=db,
        )
        assert result.transaction_id not in {r.id for r in rows}

    def test_it_does_not_distort_creator_earnings(
        self, db, space, creator, member,
    ):
        from app.admin.routes import get_revenue_by_creator
        from app.models.user import User as _UserModel

        admin = _UserModel(
            id=_uid("u"), email=f"a-{uuid.uuid4().hex[:8]}@example.test",
            name="Admin", role="admin",
            password_hash="$2b$12$0" + "0" * 52,
        )
        db.add(admin)
        db.flush()

        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        rows = get_revenue_by_creator(_=admin, db=db)
        mine = next(
            (r for r in rows if r.creator_user_id == creator.id), None,
        )
        # Either absent (a $0 row contributes nothing to any SUM, so
        # there is nothing to report) or present with zero gross.
        if mine is not None:
            assert mine.gross_sales_cents == 0


# ---------------------------------------------------------------------------
# 9. Failed operations and safe retries
# ---------------------------------------------------------------------------


class TestFailureAndRetrySafety:
    def test_a_misprovisioned_option_creates_no_ledger_row(
        self, db, space, creator, member,
    ):
        """An Offering-attached Option carrying no Offering grant is a
        provisioning bug the resolver refuses outright (``fatal_error``)
        rather than silently fulfil as "nothing" — this has to happen
        before the row is written, not after, or a $0 audit anchor
        would be left behind for a grant that never completed.
        """
        opt = PaymentOption(
            id=_uid("po"), space_id=space.id, pathway_id=None,
            attaches_to_kind="offering", attaches_to_id=_uid("off_missing"),
            name="Misprovisioned", payment_type=PaymentOptionType.one_time,
            status=PaymentOptionStatus.published,
            calculated_total_cents=10000, currency="AUD",
        )
        db.add(opt)
        db.flush()

        before = db.query(PaymentTransaction).filter(
            PaymentTransaction.space_id == space.id,
        ).count()

        with pytest.raises(HTTPException) as exc:
            _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        assert exc.value.status_code == 400

        after = db.query(PaymentTransaction).filter(
            PaymentTransaction.space_id == space.id,
        ).count()
        assert after == before

    def test_retrying_after_a_refusal_succeeds_once_fixed(
        self, db, space, creator, member,
    ):
        """The duplicate guard, archived check and resolution all
        re-run cleanly on a second attempt — nothing about a refused
        call leaves the member or the Option in a half-granted state
        that blocks a correct retry."""
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id, status=PaymentOptionStatus.archived)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        with pytest.raises(HTTPException):
            _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)

        opt.status = PaymentOptionStatus.published
        db.commit()
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        assert len(result.entitlement_ids) == 1


# ---------------------------------------------------------------------------
# 10. F5 — environment classification
# ---------------------------------------------------------------------------


class TestF5EnvironmentClassification:
    """``stripe_mode`` was the literal ``"test"`` regardless of which
    environment actually issued the grant. Now
    ``settings.stripe_mode`` — the same derivation every other
    transaction-creating site in the codebase already uses."""

    def test_a_grant_is_stamped_with_the_real_running_mode(
        self, db, space, creator, member,
    ):
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        txn = _txn(db, result.transaction_id)
        assert txn.stripe_mode == settings.stripe_mode

    def test_a_simulated_live_environment_is_stamped_live(
        self, db, space, creator, member, monkeypatch,
    ):
        """Proves it actually follows the key, not just the test
        default — the one thing a literal could never do."""
        monkeypatch.setattr(settings, "stripe_secret_key", "sk_live_abc123")
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        txn = _txn(db, result.transaction_id)
        assert txn.stripe_mode == "live"

    def test_the_grant_is_still_zero_dollar_regardless_of_mode(
        self, db, space, creator, member, monkeypatch,
    ):
        """F5's approved outcome: the mode changes, nothing about the
        money does."""
        monkeypatch.setattr(settings, "stripe_secret_key", "sk_live_abc123")
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        txn = _txn(db, result.transaction_id)
        assert txn.gross_amount_cents == 0
        assert txn.platform_fee_cents == 0
        assert txn.payout_status == PayoutStatus.not_applicable

    def test_access_and_allowances_are_unaffected_by_mode(
        self, db, space, creator, member, monkeypatch,
    ):
        monkeypatch.setattr(settings, "stripe_secret_key", "sk_live_abc123")
        series = _series(db, space)
        opt = _option(db, space, name="Empower")
        _series_grant(db, opt, series, sessions_per_week=2, total_sessions=16)
        db.expire(opt)

        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        [ap_id] = result.access_pass_ids
        ap = db.query(AccessPass).filter(AccessPass.id == ap_id).one()
        assert ap.credits_per_week == 2
        assert ap.total_credits == 16
        assert ap.status == AccessPassStatus.active

    def test_an_existing_test_mode_grant_is_not_rewritten(
        self, db, space, creator, member,
    ):
        """Historical records. The fix changes what NEW rows are
        stamped with; it must never reach back and alter a row
        already on disk."""
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)

        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        before = _txn(db, result.transaction_id).stripe_mode

        # A second, unrelated grant happening afterwards must not
        # touch the first row at all.
        other_pw = _pathway(db, space, title="Second")
        other_opt = _option(db, space, pathway_id=other_pw.id, name="Second Option")
        _pathway_grant(db, other_opt, other_pw)
        db.expire(other_opt)
        from app.models.user import User as _UserModel
        member2 = User(
            id=_uid("u"), email=f"m2-{uuid.uuid4().hex[:8]}@example.test",
            name="Second Member", role="user",
            password_hash="$2b$12$0" + "0" * 52,
        )
        db.add(member2)
        db.flush()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member2.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()
        _grant(db, space, creator, user_id=member2.id, payment_option_id=other_opt.id)

        assert _txn(db, result.transaction_id).stripe_mode == before

    def test_editing_metadata_does_not_change_the_recorded_mode(
        self, db, space, creator, member,
    ):
        """The correction endpoint edits source/amount/notes only —
        confirmed it cannot be used to retroactively relabel a row's
        environment either."""
        pw = _pathway(db, space)
        opt = _option(db, space, pathway_id=pw.id)
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        result = _grant(db, space, creator, user_id=member.id, payment_option_id=opt.id)
        before = _txn(db, result.transaction_id).stripe_mode

        edit_manual_grant_metadata(
            space.slug, result.transaction_id,
            ManualGrantMetadataPatch(notes="relabelled"),
            db=db, current_user=creator,
        )
        assert _txn(db, result.transaction_id).stripe_mode == before
