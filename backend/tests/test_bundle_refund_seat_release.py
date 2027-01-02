"""F3 — coverage for refunded and failed bundle Gathering seats.

What the Commerce Integrity Review recorded, and what is actually true
-----------------------------------------------------------------------
The review recorded F3 as a live defect: *"A fully refunded Payment
Option bundle that includes a standalone Gathering leaves the booking
confirmed and the seat occupied,"* because
``gathering_refund_reconciliation.py`` filters on
``transaction_type == 'gathering_ticket_purchase'``.

**That finding is wrong.** The filter it describes belongs to
``reconcile_fully_refunded_ticket``; the sibling function immediately
below it, ``reconcile_fully_refunded_option``, handles exactly the
bundle case, is wired into the ``charge.refunded`` handler beside its
sibling, and has been since `6a62d8d` (8 Nov 2026) — nearly two months
before the review. ``TestFullyRefundedPaymentOption`` in
``test_standalone_gathering_payment_options.py`` already covers future
seats, past Gatherings, partial refunds, redelivery, member
cancellation and unrelated purchases.

So this file does not fix a defect. It closes the coverage the review
*did* identify correctly, and proves the rest behaviourally rather
than by reading the code a second time:

1. **The webhook path.** Every existing test calls
   ``reconcile_fully_refunded_option`` directly. None drives
   ``charge.refunded``, so the wiring itself was unasserted — and
   wiring is precisely what the review believed was missing.
2. **The ``purchase_plan_id`` anchor.** A failed later instalment
   releases a bundle's Gathering bookings through
   ``_release_future_plan_bookings``, which the review confirmed is
   implemented and "untested in either direction": the existing suite
   exercises only the ``access_pass_id`` path. A standalone-Gathering
   booking has no pass at all.
3. **Capacity actually returning.** Releasing a booking is only
   meaningful if the seat becomes buyable again. Nothing asserted
   that end of it.
4. **Cumulative partial refunds** reaching the full amount.
5. **Several future Gatherings** in one bundle.

F7 — partial refunds preserving access — is intentional and is
asserted here as a rule, not worked around.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_bundle_refund_seat_release.py
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.models.payment import (
    PaymentTransaction,
    PaymentTransactionStatus,
)
from app.models.platform import BookingStatus, Event, EventBooking
from app.models.purchase_plan import PurchasePlan, PurchasePlanStatus

from tests.test_standalone_gathering_payment_options import (  # noqa: E402,F401
    _event,
    _grant,
    _option,
    _pathway,
    _txn,
    space,
    stage3_on,
)


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


def _schedule(db, option):
    """A plan needs one; ``purchase_plans.payment_option_schedule_id``
    is NOT NULL."""
    from app.models.payment_option_schedule import PaymentOptionSchedule

    s = PaymentOptionSchedule(
        id=_uid("sched"), payment_option_id=option.id,
        name="Weekly x 4", schedule_type="recurring_installments",
        status="published", installment_amount_cents=2500,
        installment_count=4, stripe_interval="week",
        stripe_interval_count=1, total_amount_cents=10000,
        currency="AUD",
    )
    db.add(s)
    db.flush()
    return s


def _bundle_purchase(db, space, buyer, *, events, with_pathway=True):
    """A completed bundle purchase holding one seat per event."""
    from app.services import gathering_tickets as tickets
    from app.services.purchase_fulfilment import (
        apply_intent, resolve_intent_from_grants,
    )

    opt = _option(db, space)
    for ev in events:
        _grant(db, opt, event=ev)
    pw = _pathway(db, space, title="Guided Reflection") if with_pathway else None
    if pw is not None:
        _grant(db, opt, pathway=pw)
    db.refresh(opt)

    tickets.hold_option_seats_or_raise(
        db, payment_option=opt, buyer=buyer, hold_ttl_minutes=30,
    )
    txn = _txn(db, space, buyer, opt)
    # The refund handler finds the transaction by charge id, falling
    # back to payment intent. A real purchase has both by the time a
    # refund can happen, so the fixture sets them — without which
    # every webhook-path assertion here would pass vacuously against a
    # transaction the handler never found.
    txn.provider_charge_id = _uid("ch")
    txn.provider_payment_intent_id = _uid("pi")
    db.flush()
    res = resolve_intent_from_grants(db, payment_option=opt)
    apply_intent(
        db, intent=res.intent, txn=txn, payer_user_id=buyer.id,
        space_id=space.id, payment_option_id=opt.id,
        payment_option_schedule_id=None, session_id=None,
        payment_intent_id=None, now=datetime.utcnow(),
    )
    bookings = (
        db.query(EventBooking)
        .filter(EventBooking.payment_transaction_id == txn.id)
        .all()
    )
    return opt, pw, txn, bookings


def _confirmed(db, event_id) -> int:
    return (
        db.query(EventBooking)
        .filter(
            EventBooking.event_id == event_id,
            EventBooking.status == BookingStatus.confirmed,
        )
        .count()
    )


# ---------------------------------------------------------------------------
# 1. Through the real webhook
# ---------------------------------------------------------------------------


def _charge_refunded(db, txn, *, amount, full: bool):
    """Drive the real ``charge.refunded`` handler."""
    from app.webhooks.refund_handlers import handle_charge_refunded

    charge = {
        "id": txn.provider_charge_id or _uid("ch"),
        "payment_intent": txn.provider_payment_intent_id or _uid("pi"),
        "amount": txn.gross_amount_cents,
        "amount_refunded": amount,
        "currency": txn.currency.lower(),
        "refunded": full,
    }
    return handle_charge_refunded(
        charge, db,
        provider_event_id=_uid("evt"),
        event_created=None,
        event_livemode=False,
    )


class TestTheWebhookReleasesBundleSeats:
    """The assertion the review thought would fail.

    Existing tests call the reconciler directly, so the wiring into
    ``charge.refunded`` — the thing actually claimed to be missing —
    was never exercised end to end.
    """

    def test_a_full_refund_releases_the_seat(
        self, db, space, make_user, stage3_on,
    ):
        buyer = make_user()
        ev = _event(db, space, capacity=10, days=21)
        _opt, _pw, txn, bookings = _bundle_purchase(
            db, space, buyer, events=[ev],
        )
        assert len(bookings) == 1
        assert _confirmed(db, ev.id) == 1

        _charge_refunded(
            db, txn, amount=txn.gross_amount_cents, full=True,
        )
        db.expire_all()

        assert _confirmed(db, ev.id) == 0
        assert db.get(EventBooking, bookings[0].id).status == (
            BookingStatus.cancelled
        )

    def test_the_transaction_records_the_refund(
        self, db, space, make_user, stage3_on,
    ):
        buyer = make_user()
        ev = _event(db, space, capacity=10, days=21)
        _o, _p, txn, _b = _bundle_purchase(db, space, buyer, events=[ev])

        _charge_refunded(db, txn, amount=txn.gross_amount_cents, full=True)
        db.expire_all()

        row = db.get(PaymentTransaction, txn.id)
        assert row.status == PaymentTransactionStatus.refunded
        assert row.refunded_amount_cents == txn.gross_amount_cents

    def test_the_pathway_access_survives_the_refund(
        self, db, space, make_user, stage3_on,
    ):
        """F7's principle, through the webhook: a seat is released
        because it is a scarce place somebody else could use, not
        because refunding revokes what was acquired."""
        from app.models.platform import PathwayEntitlement

        buyer = make_user()
        ev = _event(db, space, capacity=10, days=21)
        _o, pw, txn, _b = _bundle_purchase(db, space, buyer, events=[ev])

        _charge_refunded(db, txn, amount=txn.gross_amount_cents, full=True)
        db.expire_all()

        ents = (
            db.query(PathwayEntitlement)
            .filter(
                PathwayEntitlement.user_id == buyer.id,
                PathwayEntitlement.pathway_id == pw.id,
            )
            .all()
        )
        assert len(ents) == 1


# ---------------------------------------------------------------------------
# 2. Capacity genuinely returns
# ---------------------------------------------------------------------------


class TestTheSeatBecomesBuyableAgain:
    def test_a_released_seat_frees_capacity_for_somebody_else(
        self, db, space, make_user, stage3_on,
    ):
        """Releasing a booking is only worth doing if the place can be
        taken. With capacity 1, the second buyer is refused before the
        refund and admitted after it."""
        from app.services import gathering_tickets as tickets

        first = make_user()
        second = make_user()
        ev = _event(db, space, capacity=1, days=21)
        opt, _pw, txn, _b = _bundle_purchase(
            db, space, first, events=[ev], with_pathway=False,
        )

        with pytest.raises(Exception):
            tickets.hold_option_seats_or_raise(
                db, payment_option=opt, buyer=second, hold_ttl_minutes=30,
            )

        _charge_refunded(db, txn, amount=txn.gross_amount_cents, full=True)
        db.expire_all()

        # Now it fits.
        tickets.hold_option_seats_or_raise(
            db, payment_option=opt, buyer=second, hold_ttl_minutes=30,
        )


# ---------------------------------------------------------------------------
# 3. Several Gatherings in one bundle
# ---------------------------------------------------------------------------


class TestABundleOfSeveralGatherings:
    def test_every_future_seat_is_released(
        self, db, space, make_user, stage3_on,
    ):
        buyer = make_user()
        evs = [_event(db, space, capacity=5, days=7 + i) for i in range(3)]
        _o, _p, txn, bookings = _bundle_purchase(
            db, space, buyer, events=evs, with_pathway=False,
        )
        assert len(bookings) == 3

        _charge_refunded(db, txn, amount=txn.gross_amount_cents, full=True)
        db.expire_all()

        for ev in evs:
            assert _confirmed(db, ev.id) == 0

    def test_a_past_gathering_in_the_same_bundle_keeps_its_booking(
        self, db, space, make_user, stage3_on,
    ):
        """Attendance is history. Rewriting the record of who was in
        the room to match a later refund would be a lie about the
        past, and there is no seat to give back."""
        buyer = make_user()
        past = _event(db, space, capacity=5, days=-3)
        future = _event(db, space, capacity=5, days=21)
        _o, _p, txn, _b = _bundle_purchase(
            db, space, buyer, events=[past, future], with_pathway=False,
        )

        _charge_refunded(db, txn, amount=txn.gross_amount_cents, full=True)
        db.expire_all()

        assert _confirmed(db, past.id) == 1
        assert _confirmed(db, future.id) == 0


# ---------------------------------------------------------------------------
# 4. Partial refunds, including cumulative ones
# ---------------------------------------------------------------------------


class TestPartialRefundsDoNotReleaseSeats:
    """F7, deliberately unchanged. The member is still coming."""

    def test_a_partial_refund_keeps_the_seat(
        self, db, space, make_user, stage3_on,
    ):
        buyer = make_user()
        ev = _event(db, space, capacity=10, days=21)
        _o, _p, txn, _b = _bundle_purchase(
            db, space, buyer, events=[ev], with_pathway=False,
        )

        _charge_refunded(
            db, txn, amount=txn.gross_amount_cents // 2, full=False,
        )
        db.expire_all()

        assert _confirmed(db, ev.id) == 1
        assert db.get(PaymentTransaction, txn.id).status == (
            PaymentTransactionStatus.partially_refunded
        )

    def test_cumulative_partials_reaching_the_full_amount_release_it(
        self, db, space, make_user, stage3_on,
    ):
        """The case worth spelling out. Stripe reports each refund with
        a cumulative ``amount_refunded`` and sets ``refunded: true``
        once the charge is wholly returned — so a purchase refunded in
        two halves ends in the same place as one refunded at once, and
        the seat is released on the delivery that completes it, not
        before.
        """
        buyer = make_user()
        ev = _event(db, space, capacity=10, days=21)
        _o, _p, txn, _b = _bundle_purchase(
            db, space, buyer, events=[ev], with_pathway=False,
        )
        half = txn.gross_amount_cents // 2

        _charge_refunded(db, txn, amount=half, full=False)
        db.expire_all()
        assert _confirmed(db, ev.id) == 1, "a half refund must not release"

        _charge_refunded(
            db, txn, amount=txn.gross_amount_cents, full=True,
        )
        db.expire_all()
        assert _confirmed(db, ev.id) == 0

    def test_a_redelivered_full_refund_releases_nothing_twice(
        self, db, space, make_user, stage3_on,
    ):
        """Capacity must not be handed out twice for one refund."""
        buyer = make_user()
        ev = _event(db, space, capacity=10, days=21)
        _o, _p, txn, bookings = _bundle_purchase(
            db, space, buyer, events=[ev], with_pathway=False,
        )

        for _ in range(3):
            _charge_refunded(
                db, txn, amount=txn.gross_amount_cents, full=True,
            )
        db.expire_all()

        cancelled = (
            db.query(EventBooking)
            .filter(
                EventBooking.event_id == ev.id,
                EventBooking.status == BookingStatus.cancelled,
            )
            .all()
        )
        assert len(cancelled) == 1
        assert cancelled[0].id == bookings[0].id


# ---------------------------------------------------------------------------
# 5. The purchase_plan_id anchor — the review's genuinely-absent test
# ---------------------------------------------------------------------------


class TestAPlanBookingIsReleasedByItsOwnAnchor:
    """``_release_future_plan_bookings`` finds bookings two ways, and
    only one of them was ever tested.

    A Series pass anchors its bookings through ``access_pass_id``: the
    pass holds the credits and the bookings spend them. A Stage 3
    standalone-Gathering booking has **no pass at all** — it is
    confirmed straight from a ``BookingIntent`` and carries
    ``purchase_plan_id`` itself, the column migration 184 added for
    exactly this.

    The existing booking-release suite exercises only the pass path,
    so a bundle's Gathering booking surviving a plan cancellation
    would not have been noticed.
    """

    def _plan_booking(self, db, space, buyer, *, days=21, capacity=5):
        ev = _event(db, space, capacity=capacity, days=days)
        opt = _option(db, space)
        _grant(db, opt, event=ev)
        db.refresh(opt)
        sched = _schedule(db, opt)
        plan = PurchasePlan(
            id=_uid("pplan"), member_user_id=buyer.id,
            payment_option_id=opt.id,
            payment_option_schedule_id=sched.id, space_id=space.id,
            status=PurchasePlanStatus.active, currency="AUD",
            installment_amount_cents=2500, installments_expected=4,
            installments_paid=1, total_expected_cents=10000,
            stripe_interval="week", stripe_interval_count=1,
            stripe_mode="test",
            provider_subscription_schedule_id=_uid("sub_sched"),
            snapshot_grants_json={
                "version": 1, "entitlements": [], "access_passes": [],
                "bookings": [{"event_id": ev.id}], "offerings": [],
            },
        )
        db.add(plan)
        db.flush()
        booking = EventBooking(
            id=_uid("bk"), event_id=ev.id, user_id=buyer.id,
            status=BookingStatus.confirmed,
            # No access_pass_id: this is the shape the pass-anchored
            # tests never produce.
            access_pass_id=None,
            purchase_plan_id=plan.id,
            credits_used=0,
        )
        db.add(booking)
        db.flush()
        return ev, opt, plan, booking

    def test_a_pass_less_booking_is_found_and_released(
        self, db, space, make_user, stage3_on,
    ):
        from app.services import finite_plan_lifecycle as fpl

        buyer = make_user()
        ev, _opt, plan, booking = self._plan_booking(db, space, buyer)
        assert booking.access_pass_id is None

        released = fpl._release_future_plan_bookings(
            db, plan=plan, now=datetime.utcnow(),
        )
        db.expire_all()

        assert released == [booking.id]
        assert db.get(EventBooking, booking.id).status == (
            BookingStatus.cancelled
        )
        assert _confirmed(db, ev.id) == 0

    def test_a_past_plan_booking_is_left_alone(
        self, db, space, make_user, stage3_on,
    ):
        from app.services import finite_plan_lifecycle as fpl

        buyer = make_user()
        ev, _opt, plan, booking = self._plan_booking(
            db, space, buyer, days=-3,
        )
        released = fpl._release_future_plan_bookings(
            db, plan=plan, now=datetime.utcnow(),
        )
        db.expire_all()

        assert released == []
        assert _confirmed(db, ev.id) == 1

    def test_it_is_idempotent(self, db, space, make_user, stage3_on):
        from app.services import finite_plan_lifecycle as fpl

        buyer = make_user()
        _ev, _opt, plan, _bk = self._plan_booking(db, space, buyer)
        now = datetime.utcnow()

        first = fpl._release_future_plan_bookings(db, plan=plan, now=now)
        second = fpl._release_future_plan_bookings(db, plan=plan, now=now)
        assert len(first) == 1
        assert second == []

    def test_another_members_booking_on_the_same_event_is_untouched(
        self, db, space, make_user, stage3_on,
    ):
        """Scope, asserted rather than assumed: the anchor is the plan,
        not the event."""
        from app.services import finite_plan_lifecycle as fpl

        buyer = make_user()
        other = make_user()
        ev, _opt, plan, _bk = self._plan_booking(db, space, buyer)
        theirs = EventBooking(
            id=_uid("bk"), event_id=ev.id, user_id=other.id,
            status=BookingStatus.confirmed, credits_used=0,
        )
        db.add(theirs)
        db.flush()

        fpl._release_future_plan_bookings(
            db, plan=plan, now=datetime.utcnow(),
        )
        db.expire_all()

        assert db.get(EventBooking, theirs.id).status == (
            BookingStatus.confirmed
        )

    def test_a_failed_later_instalment_releases_the_seat(
        self, db, space, make_user, stage3_on,
    ):
        """End to end for the branch the review called implemented but
        untested: grace expiry suspends the plan, and suspension
        releases its future bookings — including the pass-less one.
        """
        from app.services import finite_plan_lifecycle as fpl

        buyer = make_user()
        ev, _opt, plan, booking = self._plan_booking(db, space, buyer)
        now = datetime.utcnow()
        plan.status = PurchasePlanStatus.payment_problem
        plan.grace_expires_at = now - timedelta(days=1)
        db.flush()

        fpl._suspend_plan_and_access(db, plan=plan, now=now)
        db.expire_all()

        assert db.get(PurchasePlan, plan.id).status == (
            PurchasePlanStatus.suspended
        )
        assert db.get(EventBooking, booking.id).status == (
            BookingStatus.cancelled
        )
        assert _confirmed(db, ev.id) == 0


# ---------------------------------------------------------------------------
# 6. Instalment boundaries
# ---------------------------------------------------------------------------


class TestRefundingOneInstalmentIsNotRefundingThePurchase:
    def test_a_refunded_instalment_does_not_release_the_plans_seats(
        self, db, space, make_user, stage3_on,
    ):
        """The boundary the brief asks to establish precisely.

        A finite plan collects several invoices, each its own
        transaction. Fully refunding *one* of them says nothing about
        the other three, and the member may well still be coming — so
        the seat stays until the *plan* ends. Releasing on an
        instalment refund would hand away a place somebody is still
        paying for.
        """
        from app.services.gathering_refund_reconciliation import (
            reconcile_fully_refunded_option,
        )

        buyer = make_user()
        ev = _event(db, space, capacity=5, days=21)
        opt = _option(db, space)
        _grant(db, opt, event=ev)
        db.refresh(opt)
        sched = _schedule(db, opt)
        plan = PurchasePlan(
            id=_uid("pplan"), member_user_id=buyer.id,
            payment_option_id=opt.id,
            payment_option_schedule_id=sched.id, space_id=space.id,
            status=PurchasePlanStatus.active, currency="AUD",
            installment_amount_cents=2500, installments_expected=4,
            installments_paid=2, total_expected_cents=10000,
            stripe_interval="week", stripe_interval_count=1,
            stripe_mode="test",
            snapshot_grants_json={
                "version": 1, "entitlements": [], "access_passes": [],
                "bookings": [{"event_id": ev.id}], "offerings": [],
            },
        )
        db.add(plan)
        db.flush()
        booking = EventBooking(
            id=_uid("bk"), event_id=ev.id, user_id=buyer.id,
            status=BookingStatus.confirmed, purchase_plan_id=plan.id,
            credits_used=0,
        )
        db.add(booking)
        # One instalment's transaction, fully refunded. It is NOT
        # linked to the booking — the booking belongs to the plan.
        instalment = _txn(db, space, buyer, opt, cents=2500)
        instalment.purchase_plan_id = plan.id
        instalment.status = PaymentTransactionStatus.refunded
        db.flush()

        out = reconcile_fully_refunded_option(db, txn=instalment)
        db.expire_all()

        assert out.applied is False
        assert out.skipped_reason == "no_bookings"
        assert db.get(EventBooking, booking.id).status == (
            BookingStatus.confirmed
        )
        assert db.get(PurchasePlan, plan.id).status == (
            PurchasePlanStatus.active
        )


# ---------------------------------------------------------------------------
# 7. A refund landing while somebody is buying the last seat
# ---------------------------------------------------------------------------
#
# Real connections, because a lock that is not contended is not a lock
# being tested. The savepoint-wrapped ``db`` fixture gives every test
# one connection, so two "concurrent" operations on it would serialise
# trivially and prove nothing.
#
# The invariant under test is not "who wins" — either order is a
# legitimate outcome — but that capacity is never over-allocated. Both
# the reconciler and the seat hold take
# ``SELECT id FROM events ... FOR UPDATE``, so they must queue behind
# one another rather than both reading "one seat free".


class TestARefundRacingALastSeatPurchase:
    def test_capacity_is_never_over_allocated(self, engine, make_space):
        import threading
        from sqlalchemy import text as _text
        from sqlalchemy.orm import sessionmaker

        from app.models.platform import Space
        from app.models.user import User
        from app.services import gathering_tickets as tickets
        from app.services.gathering_refund_reconciliation import (
            reconcile_fully_refunded_option,
        )
        from app.services.purchase_fulfilment import (
            apply_intent, resolve_intent_from_grants,
        )

        Session = sessionmaker(
            bind=engine, future=True, expire_on_commit=False,
        )
        ids: dict[str, str] = {}
        setup = Session()
        try:
            creator = User(
                id=_uid("u"), email=f"c-{uuid.uuid4().hex[:8]}@example.test",
                name="Creator", role="creator",
                password_hash="$2b$12$0" + "0" * 52,
                email_verified_at=datetime.utcnow(),
            )
            first = User(
                id=_uid("u"), email=f"a-{uuid.uuid4().hex[:8]}@example.test",
                name="First", role="user",
                password_hash="$2b$12$0" + "0" * 52,
                email_verified_at=datetime.utcnow(),
            )
            second = User(
                id=_uid("u"), email=f"b-{uuid.uuid4().hex[:8]}@example.test",
                name="Second", role="user",
                password_hash="$2b$12$0" + "0" * 52,
                email_verified_at=datetime.utcnow(),
            )
            setup.add_all([creator, first, second])
            setup.flush()
            sp = Space(
                id=_uid("s"), slug=f"sp-{uuid.uuid4().hex[:8]}",
                name="Collective", creator_id=creator.id,
                status="active", is_public=True,
            )
            setup.add(sp)
            setup.flush()

            ev = _event(setup, sp, capacity=1, days=21)
            opt = _option(setup, sp)
            _grant(setup, opt, event=ev)
            setup.refresh(opt)

            tickets.hold_option_seats_or_raise(
                setup, payment_option=opt, buyer=first, hold_ttl_minutes=30,
            )
            txn = _txn(setup, sp, first, opt)
            txn.provider_charge_id = _uid("ch")
            res = resolve_intent_from_grants(setup, payment_option=opt)
            apply_intent(
                setup, intent=res.intent, txn=txn, payer_user_id=first.id,
                space_id=sp.id, payment_option_id=opt.id,
                payment_option_schedule_id=None, session_id=None,
                payment_intent_id=None, now=datetime.utcnow(),
            )
            txn.status = PaymentTransactionStatus.refunded
            setup.commit()
            ids = {
                "space": sp.id, "event": ev.id, "option": opt.id,
                "txn": txn.id, "creator": creator.id,
                "first": first.id, "second": second.id,
            }
        finally:
            setup.close()

        start = threading.Barrier(2, timeout=30)
        errors: list[BaseException] = []

        def _release():
            s = Session()
            try:
                start.wait()
                row = s.get(PaymentTransaction, ids["txn"])
                reconcile_fully_refunded_option(s, txn=row)
                s.commit()
            except BaseException as exc:      # noqa: BLE001
                errors.append(exc)
                s.rollback()
            finally:
                s.close()

        def _buy():
            s = Session()
            try:
                start.wait()
                from app.models.payment_option import PaymentOption
                opt_row = s.get(PaymentOption, ids["option"])
                buyer = s.get(User, ids["second"])
                tickets.hold_option_seats_or_raise(
                    s, payment_option=opt_row, buyer=buyer,
                    hold_ttl_minutes=30,
                )
                s.commit()
            except Exception:
                # Losing the race is a legitimate outcome — the seat
                # may simply not be free yet. Not recorded as an error.
                s.rollback()
            finally:
                s.close()

        threads = [
            threading.Thread(target=_release),
            threading.Thread(target=_buy),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)

        try:
            assert not errors, f"the release failed: {errors!r}"
            with engine.begin() as conn:
                occupied = conn.execute(
                    _text(
                        "SELECT count(*) FROM event_bookings "
                        "WHERE event_id = :e AND status IN "
                        # A held seat is ``pending_payment``; there is
                        # no ``hold`` status. Both occupy capacity.
                        "('confirmed', 'pending_payment')"
                    ),
                    {"e": ids["event"]},
                ).scalar()
            # The whole point: one seat, so never two occupants,
            # whichever order the two operations landed in.
            assert occupied <= 1, (
                f"{occupied} occupants on a capacity-1 Gathering — the "
                "refund and the purchase did not serialise"
            )
        finally:
            def _run(sql, params):
                try:
                    with engine.begin() as conn:
                        conn.execute(_text(sql), params)
                except Exception:
                    pass

            _run("DELETE FROM event_bookings WHERE event_id = :e",
                 {"e": ids["event"]})
            _run("DELETE FROM payment_transactions WHERE space_id = :s",
                 {"s": ids["space"]})
            _run("DELETE FROM business_events WHERE space_id = :s",
                 {"s": ids["space"]})
            _run("DELETE FROM payment_option_grants WHERE payment_option_id = :o",
                 {"o": ids["option"]})
            _run("DELETE FROM payment_options WHERE space_id = :s",
                 {"s": ids["space"]})
            _run("DELETE FROM events WHERE space_id = :s", {"s": ids["space"]})
            _run("DELETE FROM space_memberships WHERE space_id = :s",
                 {"s": ids["space"]})
            _run("DELETE FROM spaces WHERE id = :s", {"s": ids["space"]})
            _run("DELETE FROM users WHERE id = ANY(:u)",
                 {"u": [ids["creator"], ids["first"], ids["second"]]})
            with engine.begin() as conn:
                left = conn.execute(
                    _text("SELECT count(*) FROM spaces WHERE id = :s"),
                    {"s": ids["space"]},
                ).scalar()
            assert left == 0, "teardown left rows in a shared database"
