"""P4-1 — a one-time membership payment is verified, never assumed.

The defect, found in Phase 4 and remediated here. The one-time
Collective-membership handler read:

    amount_cents=int(obj.get("amount_total") or row.amount_cents)
    currency=(obj.get("currency") or row.currency or "AUD").upper()

When Stripe reported no ``amount_total``, the **agreed** figure was
substituted and handed to ``record_membership_payment``, which verifies
by comparing it to ``subscription.amount_cents`` — the same number. The
comparison passed vacuously and the ledger recorded an unconfirmed
amount as though the provider had confirmed it.

The guard was never weak. A genuinely different figure always raised
``AmountMismatch``; the substitution simply meant the guard was never
shown a different figure. That distinction is why the fix is two
expressions rather than a new verification mechanism.

Three verdicts, three existing behaviours
-----------------------------------------
Classification reuses ``payment_amount_verification
.verify_collected_amount`` — the function F8 already uses for both
checkout paths — so "zero is a figure, missing is not" is decided once:

* **match** — activate, on the provider's own figures.
* **mismatch** — pass the provider's figures through and let the
  lifecycle's existing ``AmountMismatch`` refuse them, exactly as the
  recurring route already does.
* **unavailable** — ``UnverifiedPaymentAmount``, which the ``_commits``
  wrapper turns into a rollback and a non-2xx so Stripe redelivers.
  Deliberate and named, not an ``int(None)`` TypeError.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_p4_1_one_time_membership_verification.py
"""

from __future__ import annotations

import uuid
from datetime import datetime
from unittest.mock import patch

import pytest

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.payment import (
    PaymentFulfilmentStatus,
    PaymentTransaction,
    PaymentTransactionStatus,
    PayoutStatus,
)
from app.models.platform import SpaceMembership, SpaceMembershipStatus
from app.services.collective_membership_billing import METADATA_ONE_TIME_TYPE
from app.services.collective_membership_lifecycle import (
    AmountMismatch, UnverifiedPaymentAmount,
)
from app.webhooks.collective_membership_handlers import (
    handle_one_time_completed, owns_one_time_event,
)

AGREED_CENTS = 2599        # A$25.99 — does not divide evenly at 8%
AGREED_CURRENCY = "AUD"


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------
# Real committed rows, on the suite's own migrated engine.
#
# Required, not preferred. ``_commits`` calls ``db.rollback()`` on every
# refusal — that IS the safeguard being tested — and under the suite's
# savepoint-wrapped ``db`` fixture a rollback unwinds the whole test
# transaction, fixture rows included. "Nothing was granted" would then
# be true because nothing existed, which is a test passing for the
# wrong reason. Same pattern and the same verified teardown as
# ``test_blocked_fulfilment_integration.py``.
# ---------------------------------------------------------------------------


class _Fixture:
    def __init__(self, engine, **ids):
        self.engine = engine
        self.__dict__.update(ids)

    def session(self):
        from sqlalchemy.orm import sessionmaker
        return sessionmaker(
            bind=self.engine, future=True, expire_on_commit=False,
        )()


def _build(engine):
    from sqlalchemy.orm import sessionmaker

    from app.models.platform import Space
    from app.models.user import User

    Session = sessionmaker(bind=engine, future=True, expire_on_commit=False)
    s = Session()
    try:
        creator = User(
            id=_uid("u"), email=f"c-{uuid.uuid4().hex[:8]}@example.test",
            name="Creator", role="creator",
            password_hash="$2b$12$0" + "0" * 52,
            email_verified_at=datetime.utcnow(),
        )
        buyer = User(
            id=_uid("u"), email=f"b-{uuid.uuid4().hex[:8]}@example.test",
            name="Buyer", role="user",
            password_hash="$2b$12$0" + "0" * 52,
            email_verified_at=datetime.utcnow(),
        )
        s.add_all([creator, buyer])
        s.flush()
        space = Space(
            id=_uid("s"), slug=f"sp-{uuid.uuid4().hex[:8]}",
            name="Collective", creator_id=creator.id,
            status="active", is_public=True,
            pricing_type="paid_one_time",
            pricing_amount_cents=AGREED_CENTS,
            pricing_currency=AGREED_CURRENCY,
        )
        s.add(space)
        s.flush()
        row = CollectiveMembership(
            id=_uid("cm"), user_id=buyer.id, space_id=space.id,
            status=CollectiveMembershipStatus.pending,
            amount_cents=AGREED_CENTS, currency=AGREED_CURRENCY,
            interval="one_time", creator_user_id=creator.id,
            platform_fee_basis_points=800, stripe_mode="test",
        )
        s.add(row)
        s.commit()
        return _Fixture(
            engine, agreement_id=row.id, space_id=space.id,
            buyer_id=buyer.id, creator_id=creator.id,
            user_ids=[creator.id, buyer.id],
        )
    finally:
        s.close()


def _teardown(engine, f):
    from sqlalchemy import text as _text

    def run(sql, params):
        try:
            with engine.begin() as conn:
                conn.execute(_text(sql), params)
        except Exception:
            pass

    run("DELETE FROM communication_deliveries WHERE intent_id IN "
        "(SELECT i.id FROM communication_intents i "
        " JOIN communication_events e ON i.event_id = e.id "
        " WHERE e.actor_user_id = ANY(:ids))", {"ids": f.user_ids})
    run("DELETE FROM communication_intents WHERE event_id IN "
        "(SELECT id FROM communication_events "
        " WHERE actor_user_id = ANY(:ids))", {"ids": f.user_ids})
    run("DELETE FROM communication_events WHERE actor_user_id = ANY(:ids)",
        {"ids": f.user_ids})
    run("DELETE FROM business_events WHERE space_id = :s", {"s": f.space_id})
    run("DELETE FROM payment_transactions WHERE space_id = :s",
        {"s": f.space_id})
    run("DELETE FROM collective_memberships WHERE space_id = :s",
        {"s": f.space_id})
    run("DELETE FROM space_memberships WHERE space_id = :s",
        {"s": f.space_id})
    run("DELETE FROM spaces WHERE id = :s", {"s": f.space_id})
    run("DELETE FROM users WHERE id = ANY(:ids)", {"ids": f.user_ids})


@pytest.fixture(autouse=True)
def stub_resend_sdk():
    """Record outbound email instead of sending it — activation emits a
    welcome message, and the suite's tripwire refuses a real send."""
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
def agreement(engine):
    """A committed, pending one-time paid-membership agreement."""
    from sqlalchemy import text as _text

    built = []

    f = _build(engine)
    built.append(f)
    try:
        yield f
    finally:
        for b in built:
            _teardown(engine, b)
        # Verified, not hoped for: these rows are committed, and a
        # teardown that quietly fails leaves them in a database the
        # whole suite shares.
        with engine.begin() as conn:
            for b in built:
                left = conn.execute(
                    _text("SELECT count(*) FROM spaces WHERE id = :s"),
                    {"s": b.space_id},
                ).scalar()
                assert left == 0, "teardown left rows behind"


def _payload(agreement, *, amount="agreed", currency="agreed",
             omit_amount=False, omit_currency=False, session_id=None):
    """The Session payload Stripe would deliver."""
    p = {
        "id": session_id or _uid("cs"),
        "payment_status": "paid",
        "payment_intent": _uid("pi"),
        "metadata": {
            "purchase_type": METADATA_ONE_TIME_TYPE,
            "collective_membership_id": agreement.agreement_id,
        },
    }
    if not omit_amount:
        p["amount_total"] = AGREED_CENTS if amount == "agreed" else amount
    if not omit_currency:
        p["currency"] = (
            AGREED_CURRENCY.lower() if currency == "agreed" else currency
        )
    return p


def _deliver(agreement, payload):
    """Drive the real handler on its own session, as a webhook would."""
    s = agreement.session()
    try:
        return handle_one_time_completed(
            payload, s, event_id=_uid("evt"),
            event_created=int(datetime.utcnow().timestamp()),
        )
    finally:
        s.close()


def _agreement_status(agreement) -> str:
    s = agreement.session()
    try:
        row = s.query(CollectiveMembership).filter(
            CollectiveMembership.id == agreement.agreement_id,
        ).one()
        return (
            row.status.value if hasattr(row.status, "value")
            else str(row.status)
        )
    finally:
        s.close()


def _txns(agreement):
    s = agreement.session()
    try:
        return (
            s.query(PaymentTransaction)
            .filter(PaymentTransaction.payer_user_id == agreement.buyer_id)
            .all()
        )
    finally:
        s.close()


def _space_membership(agreement):
    s = agreement.session()
    try:
        return (
            s.query(SpaceMembership)
            .filter(
                SpaceMembership.user_id == agreement.buyer_id,
                SpaceMembership.space_id == agreement.space_id,
            )
            .first()
        )
    finally:
        s.close()


# ---------------------------------------------------------------------------
# The fixture itself must be able to reach the handler
# ---------------------------------------------------------------------------


def test_the_payload_is_recognised_as_a_one_time_event(agreement):
    """Guards against the whole file passing for the wrong reason: if
    the discriminator did not match, every test below would exercise
    nothing."""
    assert owns_one_time_event(_payload(agreement)) is True


# ---------------------------------------------------------------------------
# 1. A matching amount proceeds normally
# ---------------------------------------------------------------------------


class TestAMatchingAmountActivates:
    def test_the_membership_is_granted(self, db, agreement):
        _deliver(agreement, _payload(agreement))
        assert _agreement_status(agreement) == "active"

    def test_the_ledger_records_the_provider_figure(self, db, agreement):
        _deliver(agreement, _payload(agreement))
        [txn] = _txns(agreement)
        assert txn.gross_amount_cents == AGREED_CENTS
        assert txn.currency == AGREED_CURRENCY
        assert txn.status == PaymentTransactionStatus.succeeded
        assert txn.fulfilment_status == PaymentFulfilmentStatus.applied

    def test_the_member_is_admitted(self, db, agreement):
        _deliver(agreement, _payload(agreement))
        membership = _space_membership(agreement)
        assert membership is not None
        assert membership.status == SpaceMembershipStatus.active

    def test_a_lowercase_provider_currency_still_matches(
        self, db, agreement,
    ):
        """Stripe sends ``"aud"``; the agreement holds ``"AUD"``. The
        shared verifier compares case-insensitively, so this is a
        match and not a mismatch."""
        _deliver(agreement, _payload(agreement, currency="aud"))
        assert _agreement_status(agreement) == "active"


# ---------------------------------------------------------------------------
# 2. A mismatched amount is still refused
# ---------------------------------------------------------------------------


class TestAMismatchIsStillRefused:
    @pytest.mark.parametrize("actual", [1999, 9999])
    def test_a_different_amount_raises(self, db, agreement, actual):
        with pytest.raises(AmountMismatch):
            _deliver(agreement, _payload(agreement, amount=actual))

    def test_a_different_currency_raises(self, db, agreement):
        with pytest.raises(AmountMismatch):
            _deliver(agreement, _payload(agreement, currency="usd"))

    def test_a_missing_currency_beside_a_real_amount_raises(
        self, db, agreement,
    ):
        """Money demonstrably arrived and we cannot confirm which
        money — the shared verifier calls that a mismatch, and the
        handler must not fill the blank in from the agreement, which
        is precisely what the old fallback did."""
        with pytest.raises(AmountMismatch):
            _deliver(agreement, _payload(agreement, omit_currency=True))

    def test_nothing_is_granted_or_recorded(self, db, agreement):
        """``_commits`` rolls back on any raise, so a refusal leaves
        neither a membership nor a ledger row behind."""
        with pytest.raises(AmountMismatch):
            _deliver(agreement, _payload(agreement, amount=1999))
        assert _agreement_status(agreement) == "pending"
        assert _txns(agreement) == []
        assert _space_membership(agreement) is None


# ---------------------------------------------------------------------------
# 3. A missing amount is unverified — the defect
# ---------------------------------------------------------------------------


class TestAMissingAmountIsUnverified:
    def test_it_raises_the_named_unverified_error(self, db, agreement):
        """The fix. Previously this substituted the agreed figure and
        activated the membership silently."""
        with pytest.raises(UnverifiedPaymentAmount):
            _deliver(agreement, _payload(agreement, omit_amount=True))

    def test_it_is_not_reported_as_a_mismatch(self, db, agreement):
        """Deliberately distinct. A mismatch says two known figures
        disagree and needs a person; this is the absence of a figure
        and needs a redelivery. Collapsing them would send an operator
        to investigate a discrepancy that has not been shown to
        exist."""
        with pytest.raises(UnverifiedPaymentAmount) as exc:
            _deliver(agreement, _payload(agreement, omit_amount=True))
        assert not isinstance(exc.value, AmountMismatch)

    def test_an_explicit_null_is_treated_the_same_as_absent(
        self, db, agreement,
    ):
        payload = _payload(agreement)
        payload["amount_total"] = None
        with pytest.raises(UnverifiedPaymentAmount):
            _deliver(agreement, payload)

    def test_no_membership_is_granted(self, db, agreement):
        with pytest.raises(UnverifiedPaymentAmount):
            _deliver(agreement, _payload(agreement, omit_amount=True))
        assert _agreement_status(agreement) == "pending"
        assert _space_membership(agreement) is None

    def test_no_misleading_financial_record_is_written(
        self, db, agreement,
    ):
        """The heart of the finding: previously a row appeared
        carrying the agreed figure, indistinguishable from a verified
        payment."""
        with pytest.raises(UnverifiedPaymentAmount):
            _deliver(agreement, _payload(agreement, omit_amount=True))
        assert _txns(agreement) == []

    def test_nothing_becomes_payable(self, db, agreement):
        from app.services.payout_batch_orchestration import (
            compute_payable_summary,
        )

        with pytest.raises(UnverifiedPaymentAmount):
            _deliver(agreement, _payload(agreement, omit_amount=True))
        s = agreement.session()
        try:
            assert compute_payable_summary(
                s, creator_user_id=agreement.creator_id, currency="AUD",
            )["payable_cents"] == 0
        finally:
            s.close()

    def test_no_refund_or_further_charge_is_attempted(
        self, db, agreement,
    ):
        with patch("stripe.Refund.create") as refund, \
                patch("stripe.PaymentIntent.create") as pi, \
                patch("stripe.Charge.create") as charge:
            with pytest.raises(UnverifiedPaymentAmount):
                _deliver(agreement, _payload(agreement, omit_amount=True))
        refund.assert_not_called()
        pi.assert_not_called()
        charge.assert_not_called()


# ---------------------------------------------------------------------------
# 4. Zero is a figure, not an absence
# ---------------------------------------------------------------------------


class TestZeroIsDistinguishedFromMissing:
    def test_an_explicit_zero_is_a_mismatch_not_unverified(
        self, db, agreement,
    ):
        """The distinction the old ``or`` destroyed: ``0 or x`` is
        ``x``, so an explicit zero became the agreed figure and
        activated a paid membership for nothing.

        Zero against a A$25.99 agreement is a real, knowable
        disagreement — so it is an ``AmountMismatch``, which needs a
        person, and emphatically not an ``UnverifiedPaymentAmount``,
        which would simply be retried forever.
        """
        with pytest.raises(AmountMismatch):
            _deliver(agreement, _payload(agreement, amount=0))

    def test_a_zero_amount_grants_nothing(self, db, agreement):
        with pytest.raises(AmountMismatch):
            _deliver(agreement, _payload(agreement, amount=0))
        assert _agreement_status(agreement) == "pending"
        assert _txns(agreement) == []


# ---------------------------------------------------------------------------
# 5. Recovery and idempotency
# ---------------------------------------------------------------------------


class TestRecoveryAndIdempotency:
    def test_a_later_complete_delivery_activates_normally(
        self, db, agreement,
    ):
        """The recovery path, and the reason raising is the right
        response rather than recording something provisional: Stripe
        redelivers, and a delivery carrying the amount activates the
        membership as if the first had never happened."""
        session_id = _uid("cs")
        with pytest.raises(UnverifiedPaymentAmount):
            _deliver(agreement, _payload(
                agreement, omit_amount=True, session_id=session_id,
            ))

        _deliver(agreement, _payload(agreement, session_id=session_id))
        assert _agreement_status(agreement) == "active"
        [txn] = _txns(agreement)
        assert txn.gross_amount_cents == AGREED_CENTS

    def test_a_mismatch_also_recovers_once_corrected(self, db, agreement):
        """Same property for the other refusal: nothing about a
        refused delivery blocks a correct one."""
        session_id = _uid("cs")
        with pytest.raises(AmountMismatch):
            _deliver(agreement, _payload(
                agreement, amount=1999, session_id=session_id,
            ))
        _deliver(agreement, _payload(agreement, session_id=session_id))
        assert _agreement_status(agreement) == "active"

    def test_a_duplicate_delivery_records_one_payment(self, db, agreement):
        """Replay safety, unchanged by this fix — the ledger is keyed
        on the Session id."""
        session_id = _uid("cs")
        for _ in range(3):
            _deliver(agreement, _payload(agreement, session_id=session_id))
        assert len(_txns(agreement)) == 1

    def test_a_duplicate_delivery_grants_one_membership(
        self, db, agreement,
    ):
        session_id = _uid("cs")
        for _ in range(3):
            _deliver(agreement, _payload(agreement, session_id=session_id))
        s = agreement.session()
        try:
            memberships = (
                s.query(SpaceMembership)
                .filter(
                    SpaceMembership.user_id == agreement.buyer_id,
                    SpaceMembership.space_id == agreement.space_id,
                )
                .all()
            )
        finally:
            s.close()
        assert len(memberships) == 1


# ---------------------------------------------------------------------------
# 6. Scope — the recurring route is untouched
# ---------------------------------------------------------------------------


class TestTheRecurringRouteIsUnchanged:
    def test_it_still_falls_back_to_zero_not_to_the_agreement(self):
        """Confirmed rather than assumed, because the brief forbids
        expanding this change into the recurring route.

        Its fallback is ``or 0`` — a real figure that fails the
        comparison and raises ``AmountMismatch`` on its own. It never
        substituted the agreement, so it never had this defect and
        needs no change.
        """
        import inspect

        from app.webhooks import collective_membership_handlers

        src = inspect.getsource(collective_membership_handlers)
        assert 'obj.get("amount_paid") or obj.get("total") or 0' in src

    def test_the_substitution_is_gone_from_the_one_time_route(self):
        """The defect expression itself, asserted absent."""
        import inspect

        from app.webhooks import collective_membership_handlers

        # Comments are stripped first: the remediation's own
        # explanatory comment quotes the expression it replaced, so a
        # raw substring check would fail on the documentation rather
        # than on the code. Ban the use, not the word.
        src = "\n".join(
            line for line
            in inspect.getsource(collective_membership_handlers).splitlines()
            if not line.strip().startswith("#")
        )
        assert 'int(obj.get("amount_total") or row.amount_cents)' not in src
        assert '(obj.get("currency") or row.currency or "AUD").upper()' \
            not in src

    def test_the_lifecycle_guard_refuses_a_none_amount_deliberately(
        self, agreement,
    ):
        """Defence in depth. No current caller passes ``None``, but a
        future one must not be able to reintroduce the substitution by
        relying on a default — and must fail with a named error rather
        than an ``int(None)`` TypeError."""
        from app.services.collective_membership_lifecycle import (
            record_membership_payment,
        )

        s = agreement.session()
        try:
            row = s.query(CollectiveMembership).filter(
                CollectiveMembership.id == agreement.agreement_id,
            ).one()
            with pytest.raises(UnverifiedPaymentAmount):
                record_membership_payment(
                    s, subscription=row, invoice_id=_uid("in"),
                    invoice_amount_cents=None, invoice_currency="AUD",
                    stripe_subscription_id=None, charge_id=None,
                    payment_intent_id=None, period_start=None,
                    period_end=None, now=datetime.utcnow(),
                )
        finally:
            s.rollback()
            s.close()
