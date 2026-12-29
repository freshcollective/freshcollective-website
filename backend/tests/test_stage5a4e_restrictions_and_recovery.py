"""§3 and §4 — a restriction at the till, and payments nobody recorded.

Two safeguards that only ever matter when something has already gone
wrong, which is exactly why they need tests rather than reasoning.

**Community Care at fulfilment (§3).** The door already refuses a new
checkout on a frozen or closed Collective. What was missing is the till:
a page opened before the restriction could still be paid, and nothing
re-asked the question at fulfilment, so the money became access. The
guard asks it against the **payment's own instant** rather than the
clock — which is the only way to tell a delayed webhook for an earlier
payment from a payment made after the freeze.

**Paid-but-pending recovery (§4).** The 19 November incident in general
form: Stripe took the money and FC never recorded it. The recovery
reads Stripe, verifies six identifiers against the agreement, and
records through the same fulfilment function a webhook uses. It writes
nothing at Stripe.

No live Stripe anywhere here: every Stripe call is patched, and the
suite's own guard refuses real calls by default.
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.platform import (
    SpaceMembership, SpaceMembershipStatus,
)
from app.services import collective_membership_recovery as recovery
from app.services import collective_membership_restrictions as restrictions

NOW = datetime(2026, 12, 19, 12, 0, 0)
BEFORE = NOW - timedelta(days=2)
AFTER = NOW + timedelta(minutes=5)


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def paid_space(db, make_space, make_user):
    creator = make_user(role="creator")
    s = make_space(creator=creator)
    s.pricing_type = "paid_monthly"
    s.pricing_amount_cents = 2_900
    s.pricing_currency = "AUD"
    db.flush()
    return s


@pytest.fixture
def buyer(make_user):
    return make_user()


def _agreement(db, space, user, *, status="pending", **kw):
    row = CollectiveMembership(
        id=_uid("cm"), user_id=user.id, space_id=space.id, status=status,
        interval=kw.pop("interval", "month"), interval_count=1,
        amount_cents=kw.pop("amount_cents", 2_900),
        currency=kw.pop("currency", "AUD"),
        platform_fee_basis_points=800, stripe_mode="test",
        created_at=kw.pop("created_at", NOW - timedelta(hours=1)),
        updated_at=NOW - timedelta(hours=1),
        **kw,
    )
    db.add(row); db.flush()
    return row


def _member(db, space, user, status=SpaceMembershipStatus.active):
    row = SpaceMembership(
        id=_uid("sm"), space_id=space.id, user_id=user.id, role="learner",
        status=status, source="joined",
    )
    db.add(row); db.flush()
    return row


# ---------------------------------------------------------------------------
# §3 — the restriction, asked at the till
# ---------------------------------------------------------------------------


class TestWhoAFreezeActuallyStops:
    def test_an_unrestricted_collective_blocks_nobody(
        self, db, paid_space, buyer,
    ):
        assert restrictions.admission_blocked(
            db, space=paid_space, user_id=buyer.id, paid_at=NOW,
        ) is None

    def test_a_payment_after_a_freeze_is_blocked(
        self, db, paid_space, buyer,
    ):
        paid_space.frozen_at = NOW
        db.flush()
        assert restrictions.admission_blocked(
            db, space=paid_space, user_id=buyer.id, paid_at=AFTER,
        ) == restrictions.BLOCKED_FROZEN

    def test_a_payment_before_a_freeze_is_admitted(
        self, db, paid_space, buyer,
    ):
        """The delayed-webhook case, and the reason the guard reads the
        payment's instant rather than the clock. Somebody whose money
        arrived before the freeze is not somebody the freeze was about —
        the same protection an established member gets."""
        paid_space.frozen_at = NOW
        db.flush()
        assert restrictions.admission_blocked(
            db, space=paid_space, user_id=buyer.id, paid_at=BEFORE,
        ) is None

    def test_an_established_member_is_never_blocked(
        self, db, paid_space, buyer,
    ):
        """A renewal reaches the same activation path. Blocking it would
        take access from somebody for paying correctly — the opposite of
        what Community Care protects."""
        paid_space.frozen_at = NOW
        db.flush()
        _member(db, paid_space, buyer)
        assert restrictions.admission_blocked(
            db, space=paid_space, user_id=buyer.id, paid_at=AFTER,
        ) is None

    def test_a_paused_member_is_also_established(
        self, db, paid_space, buyer,
    ):
        paid_space.frozen_at = NOW
        db.flush()
        _member(db, paid_space, buyer, status=SpaceMembershipStatus.paused)
        assert restrictions.admission_blocked(
            db, space=paid_space, user_id=buyer.id, paid_at=AFTER,
        ) is None

    def test_an_unknown_payment_instant_blocks_and_says_so(
        self, db, paid_space, buyer,
    ):
        """Reversible beats irreversible: an operator's afternoon
        against admitting somebody into a frozen Collective."""
        paid_space.frozen_at = NOW
        db.flush()
        assert restrictions.admission_blocked(
            db, space=paid_space, user_id=buyer.id, paid_at=None,
        ) == restrictions.BLOCKED_UNCERTAIN

    def test_a_lapsed_freeze_is_not_a_restriction(
        self, db, paid_space, buyer,
    ):
        """Reading ``frozen_at`` alone would say it still was.

        Anchored to the **real** clock rather than this module's
        ``NOW``: ``is_space_frozen`` compares ``frozen_until`` against
        ``datetime.utcnow()``, so a fixed future-dated constant would
        describe a freeze that is still running and prove nothing.
        """
        real_now = datetime.utcnow()
        paid_space.frozen_at = real_now - timedelta(days=3)
        paid_space.frozen_until = real_now - timedelta(days=1)
        db.flush()
        assert restrictions.restriction_started_at(paid_space) is None

    def test_a_freeze_that_has_not_lapsed_still_counts(
        self, db, paid_space, buyer,
    ):
        real_now = datetime.utcnow()
        paid_space.frozen_at = real_now - timedelta(days=1)
        paid_space.frozen_until = real_now + timedelta(days=1)
        db.flush()
        assert restrictions.restriction_started_at(paid_space) is not None

    def test_a_closure_blocks_and_names_itself(
        self, db, paid_space, buyer,
    ):
        paid_space.closed_at = NOW
        db.flush()
        assert restrictions.admission_blocked(
            db, space=paid_space, user_id=buyer.id, paid_at=AFTER,
        ) == restrictions.BLOCKED_CLOSED


class TestMoneyIsRecordedEvenWhenAccessIsWithheld:
    def test_a_blocked_payment_is_recorded_and_withheld(
        self, db, paid_space, buyer,
    ):
        """The requirement in one test: record the payment accurately,
        prevent the activation."""
        from app.services import collective_membership_lifecycle as lifecycle
        paid_space.frozen_at = NOW
        db.flush()
        sub = _agreement(db, paid_space, buyer)

        outcome = lifecycle.activate_from_first_invoice(
            db, subscription=sub, invoice_id="in_blocked_1",
            invoice_amount_cents=2_900, invoice_currency="AUD",
            stripe_subscription_id="sub_x", charge_id=None,
            payment_intent_id=None, period_start=None, period_end=None,
            now=NOW, paid_at=AFTER,
        )

        # Money: recorded.
        assert outcome.transaction is not None
        # Access: withheld, and the agreement left pending so nothing
        # reads it as a live membership.
        assert outcome.needs_attention == restrictions.BLOCKED_FROZEN
        assert sub.status == CollectiveMembershipStatus.pending.value
        assert (
            db.query(SpaceMembership)
            .filter(
                SpaceMembership.space_id == paid_space.id,
                SpaceMembership.user_id == buyer.id,
            )
            .count()
        ) == 0

    def test_no_welcome_is_sent_for_a_withheld_membership(
        self, db, paid_space, buyer,
    ):
        from app.comms.models import CommunicationEvent
        from app.services import collective_membership_lifecycle as lifecycle
        paid_space.frozen_at = NOW
        db.flush()
        sub = _agreement(db, paid_space, buyer)
        lifecycle.activate_from_first_invoice(
            db, subscription=sub, invoice_id="in_blocked_2",
            invoice_amount_cents=2_900, invoice_currency="AUD",
            stripe_subscription_id=None, charge_id=None,
            payment_intent_id=None, period_start=None, period_end=None,
            now=NOW, paid_at=AFTER,
        )
        assert (
            db.query(CommunicationEvent)
            .filter(CommunicationEvent.actor_user_id == buyer.id)
            .count()
        ) == 0

    def test_an_earlier_payment_still_activates_during_a_freeze(
        self, db, paid_space, buyer,
    ):
        from app.services import collective_membership_lifecycle as lifecycle
        paid_space.frozen_at = NOW
        db.flush()
        sub = _agreement(db, paid_space, buyer)
        outcome = lifecycle.activate_from_first_invoice(
            db, subscription=sub, invoice_id="in_before_1",
            invoice_amount_cents=2_900, invoice_currency="AUD",
            stripe_subscription_id="sub_y", charge_id=None,
            payment_intent_id=None, period_start=None, period_end=None,
            now=NOW, paid_at=BEFORE,
        )
        assert outcome.needs_attention is None
        assert sub.status == CollectiveMembershipStatus.active.value


class TestExpiringOutstandingPages:
    def test_an_unpaid_page_is_expired(self, db, paid_space, buyer):
        sub = _agreement(
            db, paid_space, buyer, stripe_checkout_session_id="cs_open_1",
        )
        with patch(
            "app.services.discount_stripe_sessions.session_status",
            return_value="open",
        ), patch(
            "app.services.discount_stripe_sessions.expire_session",
        ) as expire:
            report = restrictions.expire_outstanding_checkouts(
                db, space=paid_space, reason="a freeze",
            )
        assert report.expired == 1
        expire.assert_called_once_with("cs_open_1")
        assert sub.status == CollectiveMembershipStatus.pending.value

    def test_a_paid_page_is_left_alone(self, db, paid_space, buyer):
        """Expiring it would be FC discarding a page after the money
        moved. Whether that payment becomes access is the till's
        question, asked against the payment's instant."""
        _agreement(
            db, paid_space, buyer, stripe_checkout_session_id="cs_paid_1",
        )
        with patch(
            "app.services.discount_stripe_sessions.session_status",
            return_value="complete",
        ), patch(
            "app.services.discount_stripe_sessions.expire_session",
        ) as expire:
            report = restrictions.expire_outstanding_checkouts(
                db, space=paid_space, reason="a freeze",
            )
        assert report.paid_already == 1
        assert report.expired == 0
        expire.assert_not_called()

    def test_an_unreadable_page_is_left_alone_and_named(
        self, db, paid_space, buyer,
    ):
        _agreement(
            db, paid_space, buyer, stripe_checkout_session_id="cs_bad_1",
        )
        with patch(
            "app.services.discount_stripe_sessions.session_status",
            side_effect=RuntimeError("stripe down"),
        ), patch(
            "app.services.discount_stripe_sessions.expire_session",
        ) as expire:
            report = restrictions.expire_outstanding_checkouts(
                db, space=paid_space, reason="a freeze",
            )
        assert report.uncertain == 1
        expire.assert_not_called()

    def test_an_active_agreement_is_never_touched(
        self, db, paid_space, buyer,
    ):
        """Established members keep their memberships through a freeze.
        Only ``pending`` rows are even considered."""
        _agreement(
            db, paid_space, buyer, status="active",
            stripe_checkout_session_id="cs_active_1",
        )
        with patch(
            "app.services.discount_stripe_sessions.session_status",
        ) as status_read:
            report = restrictions.expire_outstanding_checkouts(
                db, space=paid_space, reason="a freeze",
            )
        status_read.assert_not_called()
        assert report.as_dict()["expired"] == 0


# ---------------------------------------------------------------------------
# §4 — payments Stripe took and FC never recorded
# ---------------------------------------------------------------------------


def _invoice(**kw):
    base = dict(
        id="in_rec_1", status="paid", amount_paid=2_900, currency="aud",
        customer="cus_1", livemode=False, created=int(BEFORE.timestamp()),
        charge="ch_1", payment_intent="pi_1",
        status_transitions={"paid_at": int(BEFORE.timestamp())},
        lines=SimpleNamespace(data=[]),
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _subscription(invoice_id="in_rec_1", metadata=None):
    return SimpleNamespace(
        id="sub_rec_1", latest_invoice=invoice_id,
        metadata=metadata if metadata is not None else {},
    )


class TestPaymentProofMustBeAuthoritative:
    def test_an_unpaid_invoice_is_not_a_payment(self, db, paid_space, buyer):
        sub = _agreement(db, paid_space, buyer,
                         stripe_subscription_id="sub_rec_1")
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve",
                   return_value=_invoice(status="open")):
            recovery.recover_one(db, row=sub, now=NOW, report=report)
        assert report.recovered == 0
        assert sub.status == CollectiveMembershipStatus.pending.value

    def test_a_completed_session_alone_is_not_a_payment(
        self, db, paid_space, buyer,
    ):
        """The brief's point: ``status='complete'`` means the customer
        finished the flow. ``payment_status`` is the fact."""
        sub = _agreement(db, paid_space, buyer,
                         stripe_checkout_session_id="cs_rec_1")
        report = recovery.RecoveryReport()
        with patch(
            "stripe.checkout.Session.retrieve",
            return_value=SimpleNamespace(
                id="cs_rec_1", status="complete", payment_status="unpaid",
                subscription=None, payment_intent=None, metadata={},
            ),
        ):
            recovery.recover_one(db, row=sub, now=NOW, report=report)
        assert report.recovered == 0

    def test_an_unreadable_stripe_never_means_unpaid(
        self, db, paid_space, buyer,
    ):
        sub = _agreement(db, paid_space, buyer,
                         stripe_subscription_id="sub_rec_1")
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   side_effect=RuntimeError("stripe down")):
            recovery.recover_one(db, row=sub, now=NOW, report=report)
        assert report.unreadable == 1
        assert report.recovered == 0
        assert sub.status == CollectiveMembershipStatus.pending.value

    def test_a_paid_invoice_is_recovered(self, db, paid_space, buyer):
        sub = _agreement(db, paid_space, buyer,
                         stripe_subscription_id="sub_rec_1",
                         stripe_customer_id="cus_1")
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve", return_value=_invoice()):
            recovery.recover_one(db, row=sub, now=NOW, report=report)
        assert report.recovered == 1, report.details
        assert sub.status == CollectiveMembershipStatus.active.value
        assert (
            db.query(SpaceMembership)
            .filter(
                SpaceMembership.space_id == paid_space.id,
                SpaceMembership.user_id == buyer.id,
            )
            .count()
        ) == 1


class TestSixIdentifiersBeforeACentIsRecorded:
    def _row(self, db, paid_space, buyer, **kw):
        return _agreement(db, paid_space, buyer,
                          stripe_customer_id="cus_1", **kw)

    def test_a_mismatched_amount_is_refused(self, db, paid_space, buyer):
        row = self._row(db, paid_space, buyer)
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve",
                   return_value=_invoice(amount_paid=999)):
            row.stripe_subscription_id = "sub_rec_1"
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.mismatched == 1
        assert row.status == CollectiveMembershipStatus.pending.value

    def test_a_mismatched_currency_is_refused(self, db, paid_space, buyer):
        row = self._row(db, paid_space, buyer,
                        stripe_subscription_id="sub_rec_1")
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve",
                   return_value=_invoice(currency="usd")):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.mismatched == 1

    def test_a_mismatched_customer_is_refused(self, db, paid_space, buyer):
        row = self._row(db, paid_space, buyer,
                        stripe_subscription_id="sub_rec_1")
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve",
                   return_value=_invoice(customer="cus_somebody_else")):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.mismatched == 1

    def test_a_live_payment_against_a_test_agreement_is_refused(
        self, db, paid_space, buyer,
    ):
        row = self._row(db, paid_space, buyer,
                        stripe_subscription_id="sub_rec_1")
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve",
                   return_value=_invoice(livemode=True)):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.mismatched == 1

    def test_metadata_naming_another_agreement_is_refused(
        self, db, paid_space, buyer,
    ):
        row = self._row(db, paid_space, buyer,
                        stripe_subscription_id="sub_rec_1")
        report = recovery.RecoveryReport()
        with patch(
            "stripe.Subscription.retrieve",
            return_value=_subscription(
                metadata={"collective_membership_id": "cm_somebody_else"},
            ),
        ), patch("stripe.Invoice.retrieve", return_value=_invoice()):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.mismatched == 1

    def test_metadata_naming_another_collective_is_refused(
        self, db, paid_space, buyer,
    ):
        row = self._row(db, paid_space, buyer,
                        stripe_subscription_id="sub_rec_1")
        report = recovery.RecoveryReport()
        with patch(
            "stripe.Subscription.retrieve",
            return_value=_subscription(metadata={"space_id": "s_other"}),
        ), patch("stripe.Invoice.retrieve", return_value=_invoice()):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.mismatched == 1

    def test_a_one_time_agreement_is_not_recovered_from_a_subscription(
        self, db, paid_space, buyer,
    ):
        """Recording a recurring invoice against a one-off agreement
        would promise a renewal that does not exist, and classify the
        money as the wrong transaction type."""
        row = self._row(db, paid_space, buyer, interval="one_time",
                        stripe_subscription_id="sub_rec_1")
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve", return_value=_invoice()):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.mismatched == 1


class TestItNeverForcesAnAdmission:
    def test_a_restricted_collective_records_and_reports(
        self, db, paid_space, buyer,
    ):
        """Paid, frozen, after the freeze: money recorded, membership
        withheld, surfaced for a person. Not forced."""
        paid_space.frozen_at = BEFORE - timedelta(days=1)
        db.flush()
        row = _agreement(db, paid_space, buyer,
                         stripe_subscription_id="sub_rec_1",
                         stripe_customer_id="cus_1")
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve", return_value=_invoice()), \
             patch("stripe.Subscription.delete"), \
             patch("app.services.stripe_refund_orchestration.create_refund",
                   return_value=SimpleNamespace(id="re_1")):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.blocked == 1
        assert report.recovered == 0
        # Blocked, and the money resolved: billing stopped and a refund
        # started, so nothing is left unresolved.
        assert report.refunds_started == 1
        assert report.unresolved_money == 0
        assert report.needs_attention == 1

    def test_a_removed_member_is_not_readmitted_by_recovery(
        self, db, paid_space, buyer,
    ):
        row = _agreement(db, paid_space, buyer,
                         stripe_subscription_id="sub_rec_1",
                         stripe_customer_id="cus_1")
        _member(db, paid_space, buyer, status=SpaceMembershipStatus.removed)
        db.flush()
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve", return_value=_invoice()):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.recovered == 0
        assert report.needs_attention == 1


class TestTheQueueDrainsWithoutDiscardingAnything:
    def test_a_fresh_agreement_is_left_to_its_webhook(
        self, db, paid_space, buyer,
    ):
        _agreement(db, paid_space, buyer, created_at=NOW)
        assert recovery.candidates(db, now=NOW) == []

    def test_an_older_agreement_is_picked_up(self, db, paid_space, buyer):
        row = _agreement(db, paid_space, buyer,
                         created_at=NOW - timedelta(hours=2))
        assert [r.id for r in recovery.candidates(db, now=NOW)] == [row.id]

    def test_active_and_failed_agreements_are_never_candidates(
        self, db, paid_space, buyer, make_user,
    ):
        """Historical and superseded agreements are preserved, not
        resurrected."""
        _agreement(db, paid_space, make_user(), status="active",
                   created_at=BEFORE)
        _agreement(db, paid_space, make_user(), status="failed",
                   created_at=BEFORE)
        _agreement(db, paid_space, make_user(), status="cancelled",
                   created_at=BEFORE)
        assert recovery.candidates(db, now=NOW) == []

    def test_the_oldest_are_taken_first(
        self, db, paid_space, make_user,
    ):
        """Oldest-first is what stops a backlog starving the rows that
        have waited longest."""
        old = _agreement(db, paid_space, make_user(),
                         created_at=NOW - timedelta(days=3))
        mid = _agreement(db, paid_space, make_user(),
                         created_at=NOW - timedelta(days=2))
        new = _agreement(db, paid_space, make_user(),
                         created_at=NOW - timedelta(days=1))
        assert [r.id for r in recovery.candidates(db, now=NOW)] == [
            old.id, mid.id, new.id,
        ]

    def test_work_per_run_is_bounded(self, db, paid_space, make_user):
        for _ in range(4):
            _agreement(db, paid_space, make_user(), created_at=BEFORE)
        assert len(recovery.candidates(db, now=NOW, limit=2)) == 2

    def test_an_expired_session_closes_its_dead_row(
        self, db, paid_space, buyer,
    ):
        """Positive knowledge, not a timeout: Stripe says the page
        expired, so no money moved. This is what keeps an oldest-first
        queue moving without discarding anything paid."""
        row = _agreement(db, paid_space, buyer,
                         stripe_checkout_session_id="cs_dead_1")
        report = recovery.RecoveryReport()
        with patch(
            "stripe.checkout.Session.retrieve",
            return_value=SimpleNamespace(
                id="cs_dead_1", status="expired", payment_status="unpaid",
                subscription=None, payment_intent=None, metadata={},
            ),
        ):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.closed_dead == 1
        assert row.status == CollectiveMembershipStatus.failed.value

    def test_an_open_session_is_left_for_the_member_to_pay(
        self, db, paid_space, buyer,
    ):
        row = _agreement(db, paid_space, buyer,
                         stripe_checkout_session_id="cs_still_open")
        report = recovery.RecoveryReport()
        with patch(
            "stripe.checkout.Session.retrieve",
            return_value=SimpleNamespace(
                id="cs_still_open", status="open", payment_status="unpaid",
                subscription=None, payment_intent=None, metadata={},
            ),
        ):
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert report.still_open == 1
        assert row.status == CollectiveMembershipStatus.pending.value


class TestDuplicatesAndReplays:
    def test_recovering_twice_records_one_payment(
        self, db, paid_space, buyer,
    ):
        """The ledger is keyed on the invoice, so the second pass is a
        no-op rather than a second transaction. This is also what makes
        a recovery racing a webhook harmless."""
        from app.models.payment import PaymentTransaction
        row = _agreement(db, paid_space, buyer,
                         stripe_subscription_id="sub_rec_1",
                         stripe_customer_id="cus_1")
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve", return_value=_invoice()):
            recovery.recover_one(db, row=row, now=NOW, report=report)
            recovery.recover_one(db, row=row, now=NOW, report=report)
        assert (
            db.query(PaymentTransaction)
            .filter(PaymentTransaction.provider_invoice_id == "in_rec_1")
            .count()
        ) == 1


class TestItRunsInsideTheExistingReconciler:
    """No new cron. The sweep is a step in
    ``reconcile_collective_memberships``, which already runs every
    fifteen minutes and already owns "catch what the webhooks missed".

    Exercised through the reconciler rather than by calling
    ``recover_one`` directly, because the parts that only exist at that
    level — candidate selection, the per-row commit, routing after it —
    are exactly the parts a unit test of the inner function cannot
    prove.
    """

    def test_the_reconciler_recovers_a_stranded_payment(
        self, db, paid_space, buyer,
    ):
        from app.services import collective_membership_reconcile as reconcile
        row = _agreement(
            db, paid_space, buyer,
            stripe_subscription_id="sub_rec_1",
            stripe_customer_id="cus_1",
            created_at=NOW - timedelta(days=1),
        )
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve", return_value=_invoice()):
            report = reconcile.reconcile_collective_memberships(db, now=NOW)

        assert report.as_dict()["recovery_recovered"] == 1
        db.refresh(row)
        assert row.status == CollectiveMembershipStatus.active.value

    def test_a_blocked_payment_is_counted_as_needing_attention(
        self, db, paid_space, buyer,
    ):
        """What an alert keys on. The row is recorded, not forced, and
        the count is the signal that somebody has to look."""
        from app.services import collective_membership_reconcile as reconcile
        paid_space.frozen_at = BEFORE - timedelta(days=1)
        db.flush()
        _agreement(
            db, paid_space, buyer,
            stripe_subscription_id="sub_rec_1",
            stripe_customer_id="cus_1",
            created_at=NOW - timedelta(days=1),
        )
        with patch("stripe.Subscription.retrieve",
                   return_value=_subscription()), \
             patch("stripe.Invoice.retrieve", return_value=_invoice()), \
             patch("stripe.Subscription.delete"), \
             patch("app.services.stripe_refund_orchestration.create_refund",
                   return_value=SimpleNamespace(id="re_1")):
            report = reconcile.reconcile_collective_memberships(db, now=NOW)

        assert report.as_dict()["recovery_needs_attention"] == 1
        assert report.as_dict()["recovery_recovered"] == 0

    def test_a_stripe_outage_does_not_break_the_other_sweeps(
        self, db, paid_space, buyer,
    ):
        """The sweep is last and its failures are contained. A
        reconciler that died on an unreachable Stripe would stop
        pausing lapsed memberships too."""
        from app.services import collective_membership_reconcile as reconcile
        _agreement(
            db, paid_space, buyer,
            stripe_subscription_id="sub_rec_1",
            created_at=NOW - timedelta(days=1),
        )
        with patch("stripe.Subscription.retrieve",
                   side_effect=RuntimeError("stripe down")):
            report = reconcile.reconcile_collective_memberships(db, now=NOW)

        assert report.as_dict()["recovery_unreadable"] == 1
        assert report.errors == []


# ---------------------------------------------------------------------------
# §4 — the safeguards, verified rather than assumed
# ---------------------------------------------------------------------------


class TestAStuckRowCannotMonopoliseTheBatch:
    """Oldest-first starves, and this is the test that says so.

    A row that can never resolve — Stripe unreadable, an amount that
    will not match, an admission legitimately refused — stays
    ``pending`` for ever. Ordered by ``created_at`` it keeps its place
    at the head of the queue, so with a batch of 25 and 25 stuck rows
    nothing newer is ever examined again. Silently: the report would
    show "inspected: 25" every run and look healthy.

    Ordering by ``updated_at`` and stamping it on every inspection
    makes the queue least-recently-examined-first, which revisits
    every row within a bounded number of runs however many are stuck.
    """

    def test_examining_a_row_moves_it_to_the_back(
        self, db, paid_space, make_user,
    ):
        stuck = _agreement(db, paid_space, make_user(),
                           created_at=NOW - timedelta(days=30))
        newer = _agreement(db, paid_space, make_user(),
                           created_at=NOW - timedelta(days=1))

        first = [r.id for r in recovery.candidates(db, now=NOW, limit=1)]
        assert first == [stuck.id], "the longest-waiting row goes first"

        # It is inspected and cannot resolve.
        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   side_effect=RuntimeError("stripe down")):
            stuck.stripe_subscription_id = "sub_stuck"
            recovery.recover_one(db, row=stuck, now=NOW, report=report)
        assert report.unreadable == 1

        second = [
            r.id for r in recovery.candidates(
                db, now=NOW + timedelta(minutes=1), limit=1,
            )
        ]
        assert second == [newer.id], (
            "a permanently stuck row monopolised the batch"
        )

    def test_a_whole_batch_of_stuck_rows_still_yields_to_newer_ones(
        self, db, paid_space, make_user,
    ):
        stuck = [
            _agreement(db, paid_space, make_user(),
                       created_at=NOW - timedelta(days=30 + i))
            for i in range(3)
        ]
        newest = _agreement(db, paid_space, make_user(),
                            created_at=NOW - timedelta(hours=1))

        report = recovery.RecoveryReport()
        with patch("stripe.Subscription.retrieve",
                   side_effect=RuntimeError("stripe down")):
            for i, row in enumerate(
                recovery.candidates(db, now=NOW, limit=3)
            ):
                # Distinct ids: one Stripe subscription is one
                # agreement, enforced by a unique index.
                row.stripe_subscription_id = f"sub_stuck_{i}"
                recovery.recover_one(db, row=row, now=NOW, report=report)

        later = NOW + timedelta(minutes=1)
        assert newest.id in [
            r.id for r in recovery.candidates(db, now=later, limit=3)
        ]
        assert len(stuck) == 3

    def test_nothing_is_closed_merely_for_being_old(
        self, db, paid_space, buyer,
    ):
        """No age ceiling. An unresolved paid agreement is never
        dropped for having waited."""
        ancient = _agreement(db, paid_space, buyer,
                             created_at=NOW - timedelta(days=400))
        assert ancient.id in [
            r.id for r in recovery.candidates(db, now=NOW)
        ]
        assert ancient.status == CollectiveMembershipStatus.pending.value


class TestAPaymentAgainstAnEndedAgreement:
    """Not silently lost, and not a resurrection either."""

    def _invoice_event(self, agreement):
        return {
            "id": "in_orphan_1", "amount_paid": 2_900, "currency": "aud",
            "metadata": {"collective_membership_id": agreement.id},
            "subscription": "sub_orphan", "charge": "ch_orphan",
            "payment_intent": "pi_orphan",
            "lines": {"data": [{"period": {
                "start": int(BEFORE.timestamp()),
                "end": int(NOW.timestamp()),
            }}]},
        }

    def test_it_is_recorded_as_unfulfilled_rather_than_dropped(
        self, db, paid_space, buyer,
    ):
        from app.models.payment import (
            PaymentFulfilmentStatus, PaymentTransaction,
        )
        from app.webhooks import collective_membership_handlers as handlers

        row = _agreement(db, paid_space, buyer, status="cancelled",
                         stripe_subscription_id="sub_orphan")
        handlers.handle_invoice_payment_succeeded(
            self._invoice_event(row), db, event_id="evt_orphan_1",
        )

        txn = (
            db.query(PaymentTransaction)
            .filter(PaymentTransaction.provider_invoice_id == "in_orphan_1")
            .one()
        )
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked
        db.refresh(row)
        assert row.status == CollectiveMembershipStatus.cancelled.value

    def test_the_watch_can_find_an_unfulfilled_payment(
        self, db, paid_space, buyer,
    ):
        """The durable half of §3: findable by query, not by log."""
        from app.services import collective_membership_watch as watch
        row = _agreement(db, paid_space, buyer,
                         stripe_subscription_id="sub_unf")
        _txn(db, paid_space, buyer, invoice="in_unf_1",
             subscription_id="sub_unf")
        items = watch.outstanding_membership_money(db)
        assert any(i.agreement_id == row.id for i in items)


def _txn(
    db, space, user, *, invoice, subscription_id=None,
    gross=2_900, status=None, ttype=None, fulfilment=None,
):
    """One payment row.

    ``invoice`` doubles as the Checkout Session id on the one-off
    path, which is not this helper being loose: it is what
    ``activate_from_one_time_payment`` actually writes, because a
    one-off membership has no invoice and the Session is what makes a
    duplicate webhook harmless.
    """
    from app.models.payment import (
        PaymentProvider, PaymentTransaction, PaymentTransactionStatus,
        PaymentTransactionType,
    )
    fee = round(gross * 0.08)
    row = PaymentTransaction(
        id=f"txn_{uuid.uuid4().hex[:10]}",
        transaction_type=(
            ttype or PaymentTransactionType.member_collective_subscription
        ),
        status=status or PaymentTransactionStatus.succeeded,
        payment_provider=PaymentProvider.stripe,
        payer_user_id=user.id, space_id=space.id, currency="AUD",
        gross_amount_cents=gross, platform_fee_basis_points=800,
        platform_fee_cents=fee, net_platform_amount_cents=fee,
        net_creator_amount_cents=gross - fee,
        provider_invoice_id=invoice,
        provider_subscription_id=subscription_id,
        refunded_amount_cents=0,
        **({"fulfilment_status": fulfilment} if fulfilment else {}),
    )
    db.add(row); db.flush()
    return row


class TestPaidButUnfulfilledNamesTheRightPayment:
    """The 26 December false alert, and the alerts that must survive it.

    Mother World reported *"$7.99 paid, and not a member"* against an
    abandoned checkout. Nothing had gone wrong: the agreement was an
    abandoned checkout with no payment of its own, and the $7.99 was a
    fulfilled purchase from eleven days earlier. The join matched on
    person and Collective, so any pending agreement paired with any
    payment that person had ever made there.

    Reconciliation confirmed all five membership payments fulfilled.
    The ledger was right and the alert was wrong, which is the
    distinction every test here keeps.
    """

    def _items(self, db):
        from app.services import collective_membership_watch as watch
        return watch.outstanding_membership_money(db)

    def _unfulfilled_for(self, db, agreement_id):
        return [
            i for i in self._items(db)
            if i.kind == "unfulfilled" and i.agreement_id == agreement_id
        ]

    # ── the false positive ────────────────────────────────────────

    def test_an_abandoned_checkout_beside_an_old_payment_is_silent(
        self, db, paid_space, buyer,
    ):
        """Sophie's case exactly, in the order it happened."""
        # 15 December: a one-off purchase, paid and fulfilled. She
        # later left, so the agreement is over — which is what frees
        # the one-live-agreement index to let 26 December exist.
        settled = _agreement(db, paid_space, buyer, status="ended",
                             stripe_checkout_session_id="cs_december_15")
        _txn(db, paid_space, buyer, invoice="cs_december_15", gross=799)

        # 26 December: a checkout opened and walked away from. Its own
        # Session, and no payment against it.
        abandoned = _agreement(db, paid_space, buyer,
                               stripe_checkout_session_id="cs_december_26")

        assert self._unfulfilled_for(db, abandoned.id) == [], (
            "an abandoned checkout was paired with an earlier, "
            "fulfilled payment"
        )
        assert settled.id  # the settled agreement is untouched

    def test_no_amount_from_another_agreement_can_be_reported(
        self, db, paid_space, buyer,
    ):
        """The figure, not just the row.

        The old join returned whichever payment it happened to find, so
        the alert quoted an amount belonging to something else. Here
        the earlier payment is a conspicuous A$79.99 and the pending
        agreement's own is A$5.99.
        """
        _agreement(db, paid_space, buyer, status="ended",
                   stripe_checkout_session_id="cs_old")
        _txn(db, paid_space, buyer, invoice="cs_old", gross=7_999)

        pending = _agreement(db, paid_space, buyer,
                             stripe_subscription_id="sub_live")
        _txn(db, paid_space, buyer, invoice="in_live",
             subscription_id="sub_live", gross=599)

        items = self._unfulfilled_for(db, pending.id)
        assert len(items) == 1
        assert items[0].amount_cents == 599, (
            "the alert quoted another agreement's amount"
        )

    def test_a_payment_in_the_same_collective_by_the_same_person_is_not_a_link(
        self, db, paid_space, buyer,
    ):
        """A Pathway purchase is not membership money.

        Belt and braces over the identity join — no Pathway purchase
        carries a membership's Session or subscription id — and worth
        pinning, because "same person, same Collective" is precisely
        the reasoning that produced the defect.
        """
        from app.models.payment import PaymentTransactionType
        pending = _agreement(db, paid_space, buyer,
                             stripe_checkout_session_id="cs_pending")
        _txn(db, paid_space, buyer, invoice="cs_pending", gross=4_900,
             ttype=PaymentTransactionType.member_pathway_purchase)

        assert self._unfulfilled_for(db, pending.id) == []

    def test_two_agreements_without_stripe_objects_do_not_pair_up(
        self, db, paid_space, buyer, make_user,
    ):
        """NULL is not a join key.

        Both sides are required non-NULL explicitly rather than relying
        on ``NULL = NULL`` never matching — it is too load-bearing to
        leave to SQL trivia.
        """
        a = _agreement(db, paid_space, buyer)
        b = _agreement(db, paid_space, make_user())
        _txn(db, paid_space, buyer, invoice=None, subscription_id=None)

        assert self._unfulfilled_for(db, a.id) == []
        assert self._unfulfilled_for(db, b.id) == []

    # ── the alerts that must still fire ───────────────────────────

    def test_a_recurring_payment_with_no_membership_still_alerts(
        self, db, paid_space, buyer,
    ):
        pending = _agreement(db, paid_space, buyer,
                             stripe_subscription_id="sub_genuine")
        _txn(db, paid_space, buyer, invoice="in_genuine_1",
             subscription_id="sub_genuine", gross=599)

        items = self._unfulfilled_for(db, pending.id)
        assert len(items) == 1
        assert items[0].detail == "paid, and not a member"
        assert items[0].amount_cents == 599

    def test_a_one_off_payment_with_no_membership_still_alerts(
        self, db, paid_space, buyer,
    ):
        """The arrangement with no subscription to join on.

        ``activate_from_one_time_payment`` records the Checkout Session
        as the invoice id, and the agreement has carried that same
        Session since checkout opened. Without this branch the whole
        one-off arrangement would be invisible to the watch — a worse
        failure than the one being fixed.
        """
        from app.models.payment import PaymentTransactionType
        pending = _agreement(db, paid_space, buyer,
                             stripe_checkout_session_id="cs_one_off")
        _txn(db, paid_space, buyer, invoice="cs_one_off", gross=799,
             ttype=PaymentTransactionType.member_collective_purchase)

        items = self._unfulfilled_for(db, pending.id)
        assert len(items) == 1
        assert items[0].amount_cents == 799

    def test_a_blocked_fulfilment_is_reported_once_not_twice(
        self, db, paid_space, buyer,
    ):
        """Community Care's withheld admission, as one problem.

        It matches ``unfulfilled_payments`` (the payment says blocked)
        and ``paid_but_unfulfilled`` (the agreement is pending), and
        saying it twice would read as two.
        """
        from app.models.payment import PaymentFulfilmentStatus
        pending = _agreement(db, paid_space, buyer,
                             stripe_subscription_id="sub_blocked")
        _txn(db, paid_space, buyer, invoice="in_blocked",
             subscription_id="sub_blocked", gross=599,
             fulfilment=PaymentFulfilmentStatus.blocked)

        unfulfilled = [
            i for i in self._items(db) if i.kind == "unfulfilled"
        ]
        assert len(unfulfilled) == 1, unfulfilled
        assert unfulfilled[0].agreement_id == pending.id, (
            "the row naming the agreement is the more useful one"
        )

    # ── nothing was taken, so nothing is owed ─────────────────────

    def test_an_unpaid_transaction_against_this_agreement_is_silent(
        self, db, paid_space, make_user,
    ):
        """A payment that never succeeded is not a payment.

        An abandoned checkout can leave a non-succeeded row behind
        carrying the right identifiers, and reporting that as "paid"
        is the same lie by a different route.
        """
        from app.models.payment import PaymentTransactionStatus
        for state in (
            PaymentTransactionStatus.pending,
            PaymentTransactionStatus.failed,
        ):
            # A fresh member each time: one live agreement per person
            # per Collective is a database constraint.
            member = make_user()
            pending = _agreement(db, paid_space, member,
                                 stripe_subscription_id=f"sub_{state.value}")
            _txn(db, paid_space, member, invoice=f"in_{state.value}",
                 subscription_id=f"sub_{state.value}", status=state)
            assert self._unfulfilled_for(db, pending.id) == [], state

    def test_an_agreement_that_became_a_membership_is_not_reported(
        self, db, paid_space, buyer,
    ):
        """The item clears itself. Derived on read, never stored."""
        row = _agreement(db, paid_space, buyer,
                         stripe_subscription_id="sub_resolves")
        _txn(db, paid_space, buyer, invoice="in_resolves",
             subscription_id="sub_resolves")
        assert len(self._unfulfilled_for(db, row.id)) == 1

        row.status = CollectiveMembershipStatus.active.value
        db.flush()
        assert self._unfulfilled_for(db, row.id) == []


class TestRealStripeObjectsNotJustMocks:
    """The sandbox found what ``SimpleNamespace`` could not.

    ``dict(stripe_object)`` looks obvious and is wrong: a stripe 15.x
    ``StripeObject`` is not a mapping, so ``dict()`` falls back to the
    sequence protocol, asks for index ``0`` and raises ``KeyError: 0``
    — not a ``TypeError``, so defensive excepts miss it. The recovery
    module did exactly that on its metadata, and every unit test passed
    because they handed it ``SimpleNamespace``, which converts fine.

    The first real Stripe object killed the reconciler sweep. These
    tests use genuine ``StripeObject`` instances so the trap cannot
    come back.
    """

    def _stripe_obj(self, payload):
        from stripe import StripeObject
        return StripeObject.construct_from(payload, "sk_test_x")

    def test_metadata_on_a_real_stripe_object_is_readable(self):
        sub = self._stripe_obj({
            "id": "sub_real", "latest_invoice": "in_real",
            "metadata": {"collective_membership_id": "cm_1"},
        })
        from app.checkout.stripe_client import to_plain_dict
        assert to_plain_dict(sub.metadata) == {
            "collective_membership_id": "cm_1",
        }

    def test_plain_dict_conversion_is_what_recovery_uses(self):
        """Pins the call, not just the helper: a future edit back to
        ``dict(...)`` reintroduces a fault no mock-based test sees."""
        import inspect, re
        from app.services import collective_membership_recovery as rec
        src = inspect.getsource(rec)
        assert "to_plain_dict(getattr(sub" in src
        assert "to_plain_dict(getattr(sess" in src
        # Negative lookbehind, because "to_plain_dict(getattr(" *ends
        # with* "dict(getattr(" — a plain substring ban would fail on
        # the very call it is meant to require. Ban the use, not the
        # word.
        assert not re.search(r"(?<!to_plain_)dict\(getattr\((?:sub|sess)", src)

    def test_empty_metadata_on_a_real_object_is_an_empty_dict(self):
        from app.checkout.stripe_client import to_plain_dict
        obj = self._stripe_obj({"id": "sub_x"})
        assert to_plain_dict(getattr(obj, "metadata", None)) == {}
