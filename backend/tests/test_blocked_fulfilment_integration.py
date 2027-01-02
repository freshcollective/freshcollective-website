"""F2 end to end, against a database that really commits.

Why this file exists separately
-------------------------------
The suite's ``db`` fixture wraps each test in a transaction with a
savepoint-restart listener, so production code can call ``.commit()``
without escaping isolation. That works for almost everything and has
one documented blind spot, spelled out in ``conftest.py``: once
anything has committed, ``comms.emit``'s ``with db.begin_nested()``
finds the savepoint it expected replaced, raises, and is swallowed as
an ordinary dedupe miss. The caller sees ``None``, no intents appear,
and the test agrees that nothing should be delivered.

That is precisely the shape of the F2 path — the blocked fulfilment is
committed *first*, deliberately, so the record that the money bought
nothing survives a provider failure a line later. So the notification
could be asserted at the wiring level and at the template level, but
not once through the real handler.

This file closes that gap the way ``test_booking_concurrency.py``
already does for row locks: real rows, real commits, on the suite's
own migrated engine, with a teardown that is verified rather than
hoped for. Nothing about the production path is weakened to suit a
harness — that was the thing worth avoiding.

Leftover committed rows in ``fc_test`` surface as dozens of unrelated
failures in other files, so the teardown deletes by id, runs each
statement in its own transaction, and is checked afterwards.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_blocked_fulfilment_integration.py
"""

from __future__ import annotations

import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.models.access_pass import AccessPass
from app.models.payment import PaymentFulfilmentStatus, PaymentTransaction
from app.models.payment_option import (
    PaymentOption, PaymentOptionStatus, PaymentOptionType,
)
from app.models.payment_option_grant import (
    GRANT_KIND_PATHWAY, PaymentOptionGrant,
)
from app.models.payment_option_schedule import PaymentOptionSchedule
from app.models.platform import (
    Pathway, PathwayType, Space, SpaceMembership, SpaceMembershipStatus,
    SpaceRole,
)
from app.models.purchase_plan import PurchasePlan, PurchasePlanStatus
from app.models.user import User
from app.services.purchase_fulfilment import (
    AccessPassIntent, FulfilmentIntent, serialise_intent,
)
from app.models.access_pass import AccessPassType
from app.webhooks.finite_plan_handlers import handle_invoice_payment_succeeded

CANCEL = "app.services.stripe_finite_plan.cancel_finite_subscription_schedule"


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


def _build(engine):
    """Commit a plan primed for its first invoice, with the member
    already barred so fulfilment will block."""
    Session = sessionmaker(bind=engine, future=True, expire_on_commit=False)
    s = Session()
    try:
        creator = User(
            id=_uid("u"), email=f"c-{uuid.uuid4().hex[:8]}@example.test",
            name="Creator", role="creator",
            password_hash="$2b$12$0" + "0" * 52,
            email_verified_at=datetime.utcnow(),
        )
        member = User(
            id=_uid("u"), email=f"m-{uuid.uuid4().hex[:8]}@example.test",
            name="Member", role="user",
            password_hash="$2b$12$0" + "0" * 52,
            email_verified_at=datetime.utcnow(),
        )
        s.add_all([creator, member])
        s.flush()

        space = Space(
            id=_uid("s"), slug=f"sp-{uuid.uuid4().hex[:8]}",
            name="Collective", creator_id=creator.id,
            status="active", is_public=True,
        )
        s.add(space)
        s.flush()

        # A Pathway whose gate reads membership, so the purchase
        # genuinely depends on membership to deliver. Without this the
        # eligibility check returns None and the branch is never
        # entered — the mistake an earlier draft of the unit tests made.
        pathway = Pathway(
            id=_uid("pw"), space_id=space.id,
            slug=f"pw-{uuid.uuid4().hex[:8]}", title="Members-only",
            status="active", access_type="included_with_offer",
            pathway_type=PathwayType.guided_experience,
            pricing_mode="payment_options", currency="AUD",
        )
        s.add(pathway)
        s.flush()

        opt = PaymentOption(
            id=_uid("po"), space_id=space.id,
            attaches_to_kind="space", attaches_to_id=space.id,
            name="Ten weekly payments",
            payment_type=PaymentOptionType.one_time,
            status=PaymentOptionStatus.published,
            calculated_total_cents=20000, currency="AUD",
        )
        s.add(opt)
        s.flush()
        s.add(PaymentOptionGrant(
            id=_uid("pog"), payment_option_id=opt.id,
            grant_kind=GRANT_KIND_PATHWAY, pathway_id=pathway.id,
        ))
        sched = PaymentOptionSchedule(
            id=_uid("sched"), payment_option_id=opt.id,
            name="Weekly x 10", schedule_type="recurring_installments",
            status="published",
            installment_amount_cents=2000, installment_count=10,
            stripe_interval="week", stripe_interval_count=1,
            total_amount_cents=20000, currency="AUD",
        )
        s.add(sched)
        s.flush()

        # Barred: a creator removal with rejoining blocked. This is
        # what makes the purchase undeliverable.
        s.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member.id,
            role=SpaceRole.learner,
            status=SpaceMembershipStatus.removed,
            source="joined", removal_kind="creator",
            rejoin_blocked=True, removal_note="Pinned by the test.",
        ))

        subscription_id = f"sub_test_{uuid.uuid4().hex[:12]}"
        intent = FulfilmentIntent(
            access_passes=(
                AccessPassIntent(
                    pass_type=AccessPassType.term_pass,
                    valid_from=datetime.utcnow(), valid_until=None,
                    total_credits=10, credits_per_week=1,
                    eligible_pathway_id=None, eligible_series_id=None,
                    grants_pathway_id=pathway.id,
                ),
            ),
        )
        plan = PurchasePlan(
            id=_uid("pplan"), member_user_id=member.id,
            payment_option_id=opt.id, payment_option_schedule_id=sched.id,
            space_id=space.id, creator_user_id=creator.id,
            status=PurchasePlanStatus.pending_setup, currency="AUD",
            installment_amount_cents=2000, installments_expected=10,
            installments_paid=0, total_expected_cents=20000,
            stripe_interval="week", stripe_interval_count=1,
            platform_fee_basis_points=800,
            provider_customer_id=f"cus_{uuid.uuid4().hex[:8]}",
            provider_subscription_schedule_id=f"sub_sched_{uuid.uuid4().hex[:8]}",
            provider_subscription_id=subscription_id,
            stripe_mode="test",
            snapshot_grants_json=serialise_intent(intent),
        )
        s.add(plan)
        s.commit()

        return SimpleNamespace(
            engine=engine, creator_id=creator.id, member_id=member.id,
            space_id=space.id, plan_id=plan.id, option_id=opt.id,
            pathway_id=pathway.id, subscription_id=subscription_id,
            user_ids=[creator.id, member.id],
        )
    finally:
        s.close()


def _teardown(engine, f):
    """Remove everything the fixture committed.

    Each statement in its own transaction: one failed DELETE must not
    abort the one that still has a Space to remove. Order follows the
    references — deliveries, intents, events, then the rows they hang
    off.
    """
    def run(sql: str, params: dict) -> None:
        try:
            with engine.begin() as conn:
                conn.execute(text(sql), params)
        except Exception:
            pass

    run("DELETE FROM communication_deliveries WHERE intent_id IN "
        "(SELECT i.id FROM communication_intents i "
        " JOIN communication_events e ON i.event_id = e.id "
        " WHERE e.actor_user_id = ANY(:ids) OR e.subject_id = :pid)",
        {"ids": f.user_ids, "pid": f.plan_id})
    run("DELETE FROM communication_intents WHERE event_id IN "
        "(SELECT id FROM communication_events "
        " WHERE actor_user_id = ANY(:ids) OR subject_id = :pid)",
        {"ids": f.user_ids, "pid": f.plan_id})
    run("DELETE FROM communication_events "
        "WHERE actor_user_id = ANY(:ids) OR subject_id = :pid",
        {"ids": f.user_ids, "pid": f.plan_id})
    run("DELETE FROM business_events WHERE space_id = :sid",
        {"sid": f.space_id})
    run("DELETE FROM payment_transactions WHERE purchase_plan_id = :pid",
        {"pid": f.plan_id})
    run("DELETE FROM payment_transactions WHERE space_id = :sid",
        {"sid": f.space_id})
    run("DELETE FROM access_passes WHERE user_id = ANY(:ids)",
        {"ids": f.user_ids})
    run("DELETE FROM pathway_entitlements WHERE user_id = ANY(:ids)",
        {"ids": f.user_ids})
    run("DELETE FROM purchase_plans WHERE id = :pid", {"pid": f.plan_id})
    run("DELETE FROM payment_option_grants WHERE payment_option_id = :oid",
        {"oid": f.option_id})
    run("DELETE FROM payment_option_schedules WHERE payment_option_id = :oid",
        {"oid": f.option_id})
    run("DELETE FROM payment_options WHERE space_id = :sid",
        {"sid": f.space_id})
    run("DELETE FROM space_memberships WHERE space_id = :sid",
        {"sid": f.space_id})
    run("DELETE FROM pathways WHERE space_id = :sid", {"sid": f.space_id})
    run("DELETE FROM spaces WHERE id = :sid", {"sid": f.space_id})
    run("DELETE FROM users WHERE id = ANY(:ids)", {"ids": f.user_ids})


@pytest.fixture(autouse=True)
def stub_resend_sdk():
    """Record outbound email instead of sending it.

    Autouse, because this file drives routing all the way to dispatch
    — which is how the suite's Resend tripwire found it on the first
    run, and is itself worth stating: the F2 notification does not
    merely get emitted, it gets as far as a provider call.
    """
    import resend

    sent: list[object] = []

    def _record(request=None, options=None):
        sent.append(request)
        return {"id": f"stub-{len(sent)}"}

    original = resend.Emails.send
    resend.Emails.send = staticmethod(_record)
    try:
        yield sent
    finally:
        resend.Emails.send = original


@pytest.fixture
def committed(engine):
    """Real committed rows on the suite's migrated engine, removed
    afterwards — and the removal is *verified*, because a teardown
    that quietly fails leaves rows in a database the whole suite
    shares."""
    built: list = []

    def _factory():
        f = _build(engine)
        built.append(f)
        return f

    try:
        yield _factory
    finally:
        for f in built:
            _teardown(engine, f)
        with engine.begin() as conn:
            for f in built:
                for table, col, val in (
                    ("spaces", "id", f.space_id),
                    ("purchase_plans", "id", f.plan_id),
                    ("payment_transactions", "purchase_plan_id", f.plan_id),
                    ("communication_events", "subject_id", f.plan_id),
                ):
                    left = conn.execute(
                        text(f"SELECT count(*) FROM {table} WHERE {col} = :v"),
                        {"v": val},
                    ).scalar()
                    assert left == 0, (
                        f"teardown left {left} row(s) in {table}; the "
                        "whole suite shares this database"
                    )


def _session(f):
    return sessionmaker(
        bind=f.engine, future=True, expire_on_commit=False,
    )()


def _invoice(f, *, invoice_id, amount=2000):
    return {
        "id": invoice_id,
        "subscription": f.subscription_id,
        "amount_paid": amount,
        "total": amount,
        "currency": "aud",
        "status": "paid",
        "charge": f"ch_{uuid.uuid4().hex[:10]}",
        "payment_intent": f"pi_{uuid.uuid4().hex[:10]}",
        "billing_reason": "subscription_cycle",
    }


def _fire(f, *, invoice_id, amount=2000):
    s = _session(f)
    try:
        handle_invoice_payment_succeeded(
            _invoice(f, invoice_id=invoice_id, amount=amount), s,
            provider_event_id=f"evt_{uuid.uuid4().hex}",
            event_livemode=False,
        )
    finally:
        s.close()


def _rows(f, sql, params=None):
    with f.engine.begin() as conn:
        return conn.execute(text(sql), params or {}).fetchall()


# ---------------------------------------------------------------------------
# The whole sequence, once, for real
# ---------------------------------------------------------------------------


class TestTheBlockedFirstInvoiceEndToEnd:
    def test_the_five_stages_all_happen(self, committed):
        """1 payment received · 2 fulfilment blocked · 3 durable
        transaction committed · 4 real communications event emitted ·
        5 duplicate webhook safely handled.

        Asserted through a second connection where it matters, so
        "committed" means committed and not merely pending in the
        session that wrote it.
        """
        f = committed()
        with patch(CANCEL):
            _fire(f, invoice_id=f"in_{uuid.uuid4().hex[:12]}")

        # 1 + 3 — the payment is recorded, and visible from outside
        # the writing session.
        txns = _rows(
            f,
            "SELECT id, status, fulfilment_status, "
            "fulfilment_blocked_reason, gross_amount_cents "
            "FROM payment_transactions WHERE purchase_plan_id = :p",
            {"p": f.plan_id},
        )
        assert len(txns) == 1
        assert txns[0].status == "succeeded"
        assert txns[0].gross_amount_cents == 2000

        # 2 — and it delivered nothing.
        assert txns[0].fulfilment_status == "blocked"
        assert txns[0].fulfilment_blocked_reason.startswith(
            "membership_ineligible",
        )

        # 4 — the communications event really exists. This is the
        # assertion the savepoint-wrapped fixture cannot make.
        events = _rows(
            f,
            "SELECT id, event_type, payload FROM communication_events "
            "WHERE subject_id = :p",
            {"p": f.plan_id},
        )
        assert len(events) == 1, (
            "no communication event was committed — the F2 "
            "notification is the thing this file exists to prove"
        )
        assert events[0].event_type == "purchase.collected_not_delivered"
        assert events[0].payload["amount_cents"] == 2000
        assert events[0].payload["further_payments_stopped"] is True

    def test_nothing_was_granted(self, committed):
        """The other half of "blocked": no access of any kind."""
        f = committed()
        with patch(CANCEL):
            _fire(f, invoice_id=f"in_{uuid.uuid4().hex[:12]}")

        s = _session(f)
        try:
            assert s.query(AccessPass).filter(
                AccessPass.user_id == f.member_id,
            ).count() == 0
        finally:
            s.close()

    def test_the_plan_is_terminal(self, committed):
        f = committed()
        with patch(CANCEL):
            _fire(f, invoice_id=f"in_{uuid.uuid4().hex[:12]}")
        rows = _rows(
            f, "SELECT status FROM purchase_plans WHERE id = :p",
            {"p": f.plan_id},
        )
        assert rows[0].status == "cancelled"

    def test_a_duplicate_webhook_changes_nothing(self, committed):
        """5 — the same invoice delivered twice. One transaction, one
        email, and no revival of the cancelled plan."""
        f = committed()
        invoice_id = f"in_{uuid.uuid4().hex[:12]}"
        with patch(CANCEL):
            _fire(f, invoice_id=invoice_id)
            _fire(f, invoice_id=invoice_id)

        txns = _rows(
            f,
            "SELECT id FROM payment_transactions WHERE purchase_plan_id = :p",
            {"p": f.plan_id},
        )
        events = _rows(
            f,
            "SELECT id FROM communication_events WHERE subject_id = :p",
            {"p": f.plan_id},
        )
        plan = _rows(
            f, "SELECT status FROM purchase_plans WHERE id = :p",
            {"p": f.plan_id},
        )
        assert len(txns) == 1
        assert len(events) == 1
        assert plan[0].status == "cancelled"

    def test_a_provider_failure_still_records_and_still_tells_them(
        self, committed,
    ):
        """The recovery case, for real. The plan stays live because it
        *is* live at Stripe, the block is durable anyway, and the
        member is told — without being promised their payments have
        stopped, because they have not.
        """
        f = committed()
        with patch(CANCEL, side_effect=RuntimeError("stripe down")):
            _fire(f, invoice_id=f"in_{uuid.uuid4().hex[:12]}")

        plan = _rows(
            f, "SELECT status FROM purchase_plans WHERE id = :p",
            {"p": f.plan_id},
        )
        assert plan[0].status == "pending_setup", (
            "a failed cancellation must leave the plan in a live "
            "status — the row has to say what Stripe will do next"
        )
        txns = _rows(
            f,
            "SELECT fulfilment_status FROM payment_transactions "
            "WHERE purchase_plan_id = :p",
            {"p": f.plan_id},
        )
        assert txns[0].fulfilment_status == "blocked"

        events = _rows(
            f,
            "SELECT payload FROM communication_events WHERE subject_id = :p",
            {"p": f.plan_id},
        )
        assert len(events) == 1
        assert events[0].payload["further_payments_stopped"] is False


class TestALateInstalmentIsNotLost:
    def test_a_second_collection_is_recorded_and_communicated(
        self, committed,
    ):
        """The question the dedupe key raises: the member has already
        been told about the first charge, so does a *second* one,
        collected after the plan was cancelled, reach them?

        It does. Dedupe on the first blocked invoice is by plan; this
        path keys on the invoice, because each distinct invoice is a
        distinct sum of the member's money.
        """
        f = committed()
        with patch(CANCEL):
            _fire(f, invoice_id=f"in_{uuid.uuid4().hex[:12]}")
        late_id = f"in_late_{uuid.uuid4().hex[:10]}"
        _fire(f, invoice_id=late_id, amount=2000)

        txns = _rows(
            f,
            "SELECT provider_invoice_id, fulfilment_status, "
            "fulfilment_blocked_reason FROM payment_transactions "
            "WHERE purchase_plan_id = :p ORDER BY created_at",
            {"p": f.plan_id},
        )
        assert len(txns) == 2, "the late instalment was not recorded"
        late = txns[-1]
        assert late.provider_invoice_id == late_id
        assert late.fulfilment_status == "blocked"
        assert late.fulfilment_blocked_reason == "plan_cancelled_late_invoice"

        events = _rows(
            f,
            "SELECT id FROM communication_events WHERE subject_id = :p",
            {"p": f.plan_id},
        )
        assert len(events) == 2, (
            "the member was charged a second time and heard nothing"
        )

    def test_replaying_the_late_invoice_says_nothing_new(self, committed):
        """The other side of the same key: a redelivery of the same
        invoice is not more money, and must not be a second email."""
        f = committed()
        with patch(CANCEL):
            _fire(f, invoice_id=f"in_{uuid.uuid4().hex[:12]}")
        late_id = f"in_late_{uuid.uuid4().hex[:10]}"
        _fire(f, invoice_id=late_id)
        _fire(f, invoice_id=late_id)
        _fire(f, invoice_id=late_id)

        txns = _rows(
            f,
            "SELECT id FROM payment_transactions WHERE purchase_plan_id = :p",
            {"p": f.plan_id},
        )
        events = _rows(
            f,
            "SELECT id FROM communication_events WHERE subject_id = :p",
            {"p": f.plan_id},
        )
        assert len(txns) == 2
        assert len(events) == 2


class TestTheEmailActuallyGoesOut:
    def test_it_reaches_the_provider_with_the_right_words(
        self, committed, stub_resend_sdk,
    ):
        """The end of the chain.

        Everything earlier proves a row exists; this proves a member
        would receive something, and that what they receive states the
        three facts that cannot be got wrong — money taken, nothing
        delivered, no refund.
        """
        f = committed()
        with patch(CANCEL):
            _fire(f, invoice_id=f"in_{uuid.uuid4().hex[:12]}")

        assert stub_resend_sdk, "nothing was handed to the email provider"
        bodies = " ".join(
            str(getattr(r, "get", lambda _k, _d=None: "")("text", ""))
            + str(r) for r in stub_resend_sdk
        ).lower()
        assert "went through" in bodies
        assert "no access has been granted" in bodies
        assert "hasn't been refunded" in bodies
        # And never the sentence the neighbouring event would have sent.
        assert "returning your payment" not in bodies

    def test_it_is_addressed_to_the_buyer_and_nobody_else(
        self, committed, stub_resend_sdk,
    ):
        """Not the creator. Their own action is usually what made the
        member ineligible, and "your removal left somebody paying" is
        an operations problem, not a notification."""
        f = committed()
        with patch(CANCEL):
            _fire(f, invoice_id=f"in_{uuid.uuid4().hex[:12]}")

        member_email = _rows(
            f, "SELECT email FROM users WHERE id = :u", {"u": f.member_id},
        )[0].email
        creator_email = _rows(
            f, "SELECT email FROM users WHERE id = :u", {"u": f.creator_id},
        )[0].email
        blob = " ".join(str(r) for r in stub_resend_sdk)
        assert member_email in blob
        assert creator_email not in blob
