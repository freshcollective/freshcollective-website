"""§6 — the agreement-isolation and pause safeguards, under real races.

Stage 5A.4c added two protections whose whole purpose is to behave
correctly when two Stripe deliveries arrive at once:

* ``pause_membership_for_lapse`` takes a **row lock** on the membership
  before deciding, because the decision is a read ("does anything else
  still pay for this?") followed by a write ("pause it"), and under
  READ COMMITTED the read can miss an activation that commits a moment
  later.
* ``_another_agreement_still_pays`` is the question it asks under that
  lock, so a *newer* agreement protects the belonging an older one has
  stopped paying for.

Both were verified with sequential tests, which prove the predicate and
not the protection: a sequential test passes whether or not the lock is
there. These drive the real functions from **two threads on two
independent connections**, which is the only way the lock can be
observed at all.

Why the shared fixture cannot be used
-------------------------------------
``conftest``'s ``db`` runs inside one SAVEPOINT. Its commits are nested
and invisible to other connections, so two sessions drawn from it can
never contend for a row lock. Each worker here owns a ``Session`` bound
to its own connection, and the fixtures are seeded through a real
committed transaction — the same recipe as
``test_concurrent_offering_quota.py``, which documents it at length.

What these prove, and what they do not
--------------------------------------
The three race tests prove the **outcome invariant**: however the two
transactions interleave, a member who holds a live agreement is never
left paused. They do not prove which interleaving occurred on any given
run, and they cannot — that is the nature of a race. The loop runs the
race repeatedly to give both orderings a chance to appear.

They are **not a reliable test of the row lock**, and that was measured
rather than assumed — see
``test_the_lock_itself_is_held_against_a_concurrent_writer``, which
observes the lock directly and does fail without it.

What this file found
--------------------
Running the race for real exposed a hole the sequential tests could not:
the lock closed one case and missed its sibling. Where the membership
row was **already active**, the activating side returned
``already_active`` without writing the row, so a concurrent lapse had
nothing to block on, could read the member's agreements before the new
one committed, and paused somebody who had just paid — with nothing to
unpause them afterwards, because the activation had already run.

Measured before the fix: the invariant test failed about one run in
four, which is roughly one race in ten. ``{'activate': 'activated',
'lapse': 'paused'}`` with a live agreement behind it. The fix was to
take the same row lock on the activating side's read —
``reactivate_paused_membership`` — so the two serialise whether or not
that side writes. Measured after: 15 consecutive runs, 150 races, no
failures.

That is why ``ITERATIONS`` is 10 rather than a token 2. A one-in-ten
fault needs enough races per run to be seen at all, and this one was
invisible to every sequential test written before it.

Not covered here, and deliberately: concurrent member-cap
over-allocation. Two simultaneous purchases into the last place of a
plan's member allowance can both succeed, because
``joining_eligibility_refusal`` reads the count without locking the
Collective. That is a separate backlog item — the cap is a plan
entitlement rather than a strict capacity like a Gathering's seats, and
raising it here would mean designing a new locking rule under a brief
that asked for verification.
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.models.collective_membership import CollectiveMembership
from app.services import collective_membership_access as access

NOW = datetime(2026, 12, 19, 3, 0, 0)
ITERATIONS = 10


def _ids() -> dict:
    h = uuid.uuid4().hex[:10]
    return {
        "user": f"u_cc_{h}",
        "owner": f"u_own_{h}",
        "space": f"s_cc_{h}",
        "slug": f"cc-{h}",
        "membership": f"sm_cc_{h}",
        "old": f"cm_old_{h}",
        "new": f"cm_new_{h}",
        "email": f"cc-{h}@example.test",
        "owner_email": f"cc-own-{h}@example.test",
    }


def _seed(engine, ids: dict, *, new_status: str) -> None:
    """An active member with an old agreement and a newer one.

    Committed for real, so the worker threads can see it.
    """
    with engine.begin() as c:
        for uid, email, role in (
            (ids["owner"], ids["owner_email"], "creator"),
            (ids["user"], ids["email"], "user"),
        ):
            c.execute(text("""
                INSERT INTO users (id, email, name, password_hash, role,
                                   email_verified_at, created_at, updated_at)
                VALUES (:id, :email, 'CC Tester',
                        '$2b$12$0'||repeat('0',52), :role,
                        timezone('UTC', NOW()),
                        timezone('UTC', NOW()), timezone('UTC', NOW()))
            """), {"id": uid, "email": email, "role": role})

        c.execute(text("""
            INSERT INTO spaces (id, slug, name, status, creator_id,
                                pricing_type, pricing_amount_cents,
                                pricing_currency, created_at, updated_at)
            VALUES (:id, :slug, 'CC Space', 'active', :cid,
                    'paid_monthly', 2900, 'AUD',
                    timezone('UTC', NOW()), timezone('UTC', NOW()))
        """), {"id": ids["space"], "slug": ids["slug"], "cid": ids["owner"]})

        c.execute(text("""
            INSERT INTO space_memberships
                (id, user_id, space_id, role, status, source, joined_at)
            VALUES (:id, :uid, :sid, 'learner', 'active', 'joined',
                    timezone('UTC', NOW()))
        """), {"id": ids["membership"], "uid": ids["user"],
               "sid": ids["space"]})

        for key, status, created in (
            # ``cancelled``, not ``active``. A partial unique index —
            # ``uq_collective_memberships_live`` over
            # ``(user_id, space_id) WHERE status IN ('pending','active',
            # 'past_due')`` — forbids two live agreements for one member
            # of one Collective, so the rejoin shape this race models
            # can only exist with the old one already out of that set.
            # That index is itself the first line of defence here, and
            # seeding around it would have tested a state the database
            # does not permit.
            ("old", "cancelled", NOW - timedelta(days=60)),
            ("new", new_status, NOW - timedelta(minutes=5)),
        ):
            c.execute(text("""
                INSERT INTO collective_memberships
                    (id, user_id, space_id, status, interval, interval_count,
                     amount_cents, currency, platform_fee_basis_points,
                     stripe_mode, created_at, updated_at)
                VALUES (:id, :uid, :sid, :st, 'month', 1, 2900, 'AUD', 800,
                        'test', :created, :created)
            """), {"id": ids[key], "uid": ids["user"], "sid": ids["space"],
                   "st": status, "created": created})


def _cleanup(engine, ids: dict) -> None:
    with engine.begin() as c:
        c.execute(text("DELETE FROM collective_memberships WHERE space_id = :s"),
                  {"s": ids["space"]})
        c.execute(text("DELETE FROM space_memberships WHERE space_id = :s"),
                  {"s": ids["space"]})
        c.execute(text("DELETE FROM spaces WHERE id = :s"), {"s": ids["space"]})
        c.execute(text("DELETE FROM users WHERE id IN (:a, :b)"),
                  {"a": ids["user"], "b": ids["owner"]})


def _membership_status(engine, ids: dict) -> str:
    with engine.begin() as c:
        return c.execute(
            text("SELECT status FROM space_memberships WHERE id = :i"),
            {"i": ids["membership"]},
        ).scalar_one()


def _session(engine) -> Session:
    return sessionmaker(bind=engine, future=True, expire_on_commit=False)()


def _lapse_old(engine, ids: dict, barrier: threading.Barrier) -> str:
    """The late ``customer.subscription.deleted`` for the agreement the
    member left. Calls the production function, not an emulation."""
    s = _session(engine)
    try:
        old = s.get(CollectiveMembership, ids["old"])
        barrier.wait(timeout=20)
        outcome = access.pause_membership_for_lapse(
            s, subscription=old, now=NOW, release_bookings=False,
        )
        s.commit()
        return outcome.skipped_reason or "paused"
    except Exception as exc:                      # pragma: no cover
        s.rollback()
        return f"error: {type(exc).__name__}: {exc}"
    finally:
        s.close()


def _activate_new(engine, ids: dict, barrier: threading.Barrier) -> str:
    """The activating webhook for the agreement the member just bought.

    Sets the new agreement ``active`` and unpauses the membership, which
    is what ``activate_from_first_invoice`` does through
    ``reactivate_paused_membership``.
    """
    s = _session(engine)
    try:
        new = s.get(CollectiveMembership, ids["new"])
        barrier.wait(timeout=20)
        new.status = "active"
        s.flush()
        access.reactivate_paused_membership(s, subscription=new, now=NOW)
        s.commit()
        return "activated"
    except Exception as exc:                      # pragma: no cover
        s.rollback()
        return f"error: {type(exc).__name__}: {exc}"
    finally:
        s.close()


def _race(engine, ids: dict) -> dict[str, str]:
    barrier = threading.Barrier(2)
    out: dict[str, str] = {}

    def lapse() -> None:
        out["lapse"] = _lapse_old(engine, ids, barrier)

    def activate() -> None:
        out["activate"] = _activate_new(engine, ids, barrier)

    threads = [threading.Thread(target=lapse), threading.Thread(target=activate)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return out


@pytest.mark.concurrency
class TestTheLapseRaceCannotPauseAPaidMember:
    def test_a_lapse_racing_an_activation_never_leaves_it_paused(
        self, engine,
    ):
        """The invariant, run repeatedly so both orderings get a turn.

        Thread A ends the agreement the member left. Thread B activates
        the one they just bought. Whichever lands first, the member must
        end up ``active``: either A sees B's agreement and skips, or A
        pauses and B unpauses. What must never survive is a pause with a
        live agreement behind it.
        """
        for i in range(ITERATIONS):
            ids = _ids()
            try:
                _seed(engine, ids, new_status="pending")
                results = self._assert_no_errors(_race(engine, ids), i)
                assert _membership_status(engine, ids) == "active", (
                    f"iteration {i}: membership left paused with a live "
                    f"agreement — {results}"
                )
            finally:
                _cleanup(engine, ids)

    def test_the_newer_agreement_is_never_cancelled_by_the_race(
        self, engine,
    ):
        """The lapse must touch the old agreement only. A sweep that
        reached the new one would cancel a subscription the member had
        just paid for — the visible half of which production testing saw
        on 15 December as a "payments have stopped" notice minutes after
        a purchase."""
        for i in range(ITERATIONS):
            ids = _ids()
            try:
                _seed(engine, ids, new_status="pending")
                self._assert_no_errors(_race(engine, ids), i)
                with engine.begin() as c:
                    new_status = c.execute(
                        text("SELECT status FROM collective_memberships "
                             "WHERE id = :i"),
                        {"i": ids["new"]},
                    ).scalar_one()
                assert new_status == "active", (
                    f"iteration {i}: the newer agreement was not left active"
                )
            finally:
                _cleanup(engine, ids)

    def test_an_already_active_newer_agreement_blocks_the_pause_outright(
        self, engine,
    ):
        """With the newer agreement already ``active`` before the race,
        there is only one correct answer and it does not depend on
        ordering: the lapse must decline, naming the newer agreement.

        This is the one assertion here that pins the *reason* rather
        than only the outcome, because with no ordering ambiguity there
        is a single reason it can have.
        """
        for i in range(ITERATIONS):
            ids = _ids()
            try:
                _seed(engine, ids, new_status="active")
                results = self._assert_no_errors(_race(engine, ids), i)
                assert results["lapse"] == "newer_agreement_pays", (
                    f"iteration {i}: {results}"
                )
                assert _membership_status(engine, ids) == "active"
            finally:
                _cleanup(engine, ids)

    def test_the_lock_itself_is_held_against_a_concurrent_writer(
        self, engine, monkeypatch,
    ):
        """The one test here that the lock can fail.

        The three above assert the **outcome**, and the outcome mostly
        survives without the lock. Measured, not assumed: with
        ``.with_for_update()`` removed from
        ``pause_membership_for_lapse``, two runs of those three gave
        two different answers — once all three passed, once the first
        one caught it. That is the definition of an unreliable guard:
        whichever order the two transactions take, the activation
        usually unpauses afterwards and hides the fault. A test that
        passes most of the time certifies nothing, which is the mistake
        this codebase has already made three times.

        So this one observes the lock directly. The real function is
        driven, and ``_another_agreement_still_pays`` — which runs
        *after* the lock is taken — is held open on an event. While it
        is held, a second connection tries to update that same
        membership row with a short ``lock_timeout``. If the lock is
        there, the writer times out; if it is not, the write goes
        straight through.

        Deliberately asserting the blocking, not a wall-clock duration:
        timing assertions on a loaded machine are how flaky tests get
        written.
        """
        ids = _ids()
        try:
            _seed(engine, ids, new_status="pending")
            self._observe_the_lock(engine, monkeypatch, ids)
        finally:
            # In a finally, because this test commits for real and an
            # assertion failure above would otherwise leave the rows
            # behind. Leftover committed rows in ``fc_test`` fail dozens
            # of unrelated tests that read global counts — which is
            # exactly what happened the first time this was written with
            # the cleanup after the asserts.
            _cleanup(engine, ids)

    def _observe_the_lock(self, engine, monkeypatch, ids) -> None:
        holding = threading.Event()
        release = threading.Event()
        outcome: dict[str, str] = {}

        def _blocking_check(db, *, subscription):
            holding.set()
            release.wait(timeout=20)
            return False

        monkeypatch.setattr(
            access, "_another_agreement_still_pays", _blocking_check,
        )

        def _holder() -> None:
            s = _session(engine)
            try:
                old = s.get(CollectiveMembership, ids["old"])
                access.pause_membership_for_lapse(
                    s, subscription=old, now=NOW, release_bookings=False,
                )
                s.commit()
                outcome["holder"] = "committed"
            except Exception as exc:              # pragma: no cover
                s.rollback()
                outcome["holder"] = f"error: {type(exc).__name__}: {exc}"
            finally:
                s.close()

        t = threading.Thread(target=_holder)
        t.start()
        try:
            assert holding.wait(timeout=20), "the lapse never reached its check"
            # The lock is held at this point. A concurrent writer to the
            # same row must not get through.
            with engine.connect() as c:
                c.execute(text("SET lock_timeout = '400ms'"))
                try:
                    c.execute(
                        text("UPDATE space_memberships SET source = 'probe' "
                             "WHERE id = :i"),
                        {"i": ids["membership"]},
                    )
                    c.commit()
                    blocked = False
                except Exception as exc:
                    blocked = "lock timeout" in str(exc).lower() or \
                              "canceling statement" in str(exc).lower()
                    c.rollback()
            assert blocked, (
                "a concurrent writer updated the membership row while the "
                "lapse held its lock — the row lock is not being taken"
            )
        finally:
            release.set()
            t.join(timeout=30)
        assert outcome.get("holder") == "committed", outcome

    @staticmethod
    def _assert_no_errors(results: dict[str, str], i: int) -> dict[str, str]:
        assert "lapse" in results and "activate" in results, (
            f"iteration {i}: a worker did not finish — {results}"
        )
        for k, v in results.items():
            assert not v.startswith("error:"), f"iteration {i}: {k} {v}"
        return results


# ---------------------------------------------------------------------------
# Stage 5A.4e — the recovery sweep against a concurrent webhook
# ---------------------------------------------------------------------------


def _pending_agreement(engine, ids: dict) -> str:
    """One pending agreement, committed, old enough to be a candidate."""
    agreement_id = f"cm_pend_{uuid.uuid4().hex[:10]}"
    with engine.begin() as c:
        c.execute(text("""
            INSERT INTO collective_memberships
                (id, user_id, space_id, status, interval, interval_count,
                 amount_cents, currency, platform_fee_basis_points,
                 stripe_mode, created_at, updated_at)
            VALUES (:id, :uid, :sid, 'pending', 'month', 1, 2900, 'AUD', 800,
                    'test', :created, :created)
        """), {"id": agreement_id, "uid": ids["user"], "sid": ids["space"],
               "created": NOW - timedelta(days=1)})
    return agreement_id


@pytest.mark.concurrency
class TestTheRecoverySweepStaysOutOfAWebhooksWay:
    """``candidates()`` takes ``FOR UPDATE SKIP LOCKED``.

    The reason is not throughput. A webhook holding a pending agreement
    is in the middle of activating it, and the two outcomes of waiting
    are both bad: the reconciler blocks a worker on a lock it does not
    need, and when it finally gets in it re-reads Stripe for a row that
    has just been resolved. Skipping leaves the row to its webhook and
    picks it up next run if the webhook did not finish.

    Observed directly rather than inferred: a second connection holds
    the row, and the sweep's own selector is asked what it can see.
    """

    def test_a_row_a_webhook_holds_is_skipped_not_waited_on(self, engine):
        from app.services import collective_membership_recovery as recovery

        ids = _ids()
        holding = threading.Event()
        release = threading.Event()
        held = {}
        t = None

        def _webhook_holds_it() -> None:
            s = _session(engine)
            try:
                row = s.execute(
                    text("SELECT id FROM collective_memberships "
                         "WHERE id = :i FOR UPDATE"),
                    {"i": agreement_id},
                ).first()
                held["locked"] = row is not None
                holding.set()
                release.wait(timeout=20)
                s.rollback()
            finally:
                s.close()

        # Seeding inside the try, because it commits: a failure here —
        # a unique index the seed violates, say — would otherwise leave
        # real rows in ``fc_test`` and fail a dozen unrelated tests that
        # read global counts. That is not hypothetical; it happened.
        try:
            # ``cancelled`` so the pending row is the only live
            # agreement — ``uq_collective_memberships_live`` forbids two.
            _seed(engine, ids, new_status="cancelled")
            agreement_id = _pending_agreement(engine, ids)
            t = threading.Thread(target=_webhook_holds_it)
            t.start()
            assert holding.wait(timeout=20), "the holder never took the lock"
            assert held.get("locked") is True
            s = _session(engine)
            try:
                found = recovery.candidates(s, now=NOW)
                # Skipped, and — the part that matters — it returned at
                # all rather than blocking until the holder let go.
                assert agreement_id not in [r.id for r in found]
                s.rollback()
            finally:
                s.close()
        finally:
            release.set()
            if t is not None:
                t.join(timeout=30)
            _cleanup(engine, ids)

    def test_the_same_row_is_picked_up_once_the_webhook_lets_go(
        self, engine,
    ):
        """Skipping must not mean forgetting. A webhook that died
        mid-transaction leaves the row exactly where the next run finds
        it."""
        from app.services import collective_membership_recovery as recovery

        ids = _ids()
        try:
            _seed(engine, ids, new_status="cancelled")
            agreement_id = _pending_agreement(engine, ids)
            s = _session(engine)
            try:
                found = [r.id for r in recovery.candidates(s, now=NOW)]
                assert agreement_id in found
                s.rollback()
            finally:
                s.close()
        finally:
            _cleanup(engine, ids)

    def test_one_stripe_invoice_can_only_ever_record_one_payment(
        self, engine,
    ):
        """Not a code guarantee — a database one.

        ``ux_payment_transactions_provider_invoice_id`` is a partial
        unique index over ``provider_invoice_id``, so two transactions
        racing to record the same invoice cannot both land however the
        application behaves. Asserted here because the recovery sweep's
        whole safety case rests on it: a recovery that runs beside a
        replayed webhook must not be able to double-charge the ledger.
        """
        ids = _ids()
        try:
            _seed(engine, ids, new_status="active")
            with engine.begin() as c:
                row = c.execute(text("""
                    SELECT indexdef FROM pg_indexes
                    WHERE indexname =
                        'ux_payment_transactions_provider_invoice_id'
                """)).first()
            assert row is not None, "the invoice uniqueness index is gone"
            indexdef = row[0]
            assert "UNIQUE" in indexdef.upper()
            assert "provider_invoice_id" in indexdef
        finally:
            _cleanup(engine, ids)
