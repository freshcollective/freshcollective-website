"""Phase 4 — final commerce assurance.

Not a new testing framework and not a re-test of what earlier phases
already cover. This file answers the four specific questions carried
forward into Phase 4, and only those, by driving real code paths
rather than by reading them a second time.

The questions, and why reading was not enough
--------------------------------------------
Each carried-forward item was explicitly flagged as "do not assume the
earlier protection still holds". That is the right instruction: every
one of them is a claim about a *path not yet traced*, and three of the
nine original findings were missed precisely because a plausible
reading of the code was accepted instead of an executed one.

* **4a** — a non-AUD transaction is excluded from AUD aggregates
  *while blocked*. The open question is what happens once an
  administrator resolves it. Resolution is not one path: a refund, a
  redelivery, and a manual delivery are three different things, and
  the exclusion has to survive all of them.
* **4b** — draft Payment Options are grantable by an authorised
  creator (the Phase 3 finding). The question is whether the same
  Option is reachable by anyone *unauthorised*, or purchasable by the
  public.
* **4c** — Phase 3's upfront validation guards six known routes. The
  question is whether any *other* route can still introduce the same
  unsupported obligation.
* **4d** — Phase 1 wired plan cancellation to creator removal. The
  question is whether the other two paths that end a membership
  (admin access revocation, the automated role sweep) leave a plan
  collecting.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_phase4_commerce_assurance.py
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.models.payment import (
    PaymentFulfilmentStatus,
    PaymentProvider,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentTransactionType,
    PayoutStatus,
)
from app.models.platform import (
    SpaceMembership, SpaceMembershipStatus, SpaceRole,
)
from app.models.purchase_plan import PurchasePlan, PurchasePlanStatus


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


# ===========================================================================
# 4a — can a resolved non-AUD transaction distort AUD aggregates?
# ===========================================================================
#
# Reuses F8's real purchase fixture and its real webhook driver, so the
# non-AUD row is produced the only way production can produce one: a
# Payment Option checkout where Stripe reports a different currency
# than the purchase agreed.

from tests.test_collected_amount_verification import (  # noqa: E402,F401
    EMIT,
    _deliver,
    _entitlements,
    _reread,
    purchase,
    stripe_configured,
)


def _admin(make_user):
    return make_user(role="admin")


def _aud_totals(db, admin):
    """Every platform-wide AUD money figure, in one call."""
    from app.admin.routes import (
        _compute_payment_summary, _compute_revenue_summary,
        get_platform_overview,
    )

    payments = _compute_payment_summary(db)
    revenue = _compute_revenue_summary(db)
    overview = get_platform_overview(_=admin, db=db)
    return {
        "payment_gross": payments.total_gross_amount_cents,
        "payment_fee": payments.total_platform_fee_cents,
        "payment_net": payments.total_creator_net_amount_cents,
        "revenue_gross_sales": revenue.total_gross_sales_cents,
        "revenue_creator_net": revenue.total_creator_net_cents,
        "revenue_fc": revenue.total_fc_revenue_cents,
        "overview_gross": overview.total_gross_cents,
    }


class TestANonAudBlockedRowStaysOutOfAudAggregates:
    """4a, traced through every supported resolution path.

    The row is genuinely non-AUD: ``currency='USD'`` and
    ``gross_amount_cents`` holding the USD figure, which is what F8's
    mismatch branch writes. Adding that to an AUD total would be
    adding two different currencies as though they were the same
    number — the distortion this asks about.
    """

    def _usd_mismatch(self, db, purchase):
        """An AUD purchase where Stripe reports USD."""
        _deliver(db, purchase, amount=1999, currency="usd")
        txn = _reread(db, purchase)
        assert txn.currency == "USD", "fixture did not produce a non-AUD row"
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked
        return txn

    def test_it_is_excluded_while_blocked(self, db, purchase, make_user):
        """The Phase 2 baseline, re-established here so the
        resolution tests below have something to compare against."""
        admin = _admin(make_user)
        before = _aud_totals(db, admin)
        self._usd_mismatch(db, purchase)
        after = _aud_totals(db, admin)
        assert after == before, (
            "a blocked non-AUD row changed an AUD aggregate"
        )

    def test_a_redelivery_cannot_resolve_it_into_the_totals(
        self, db, purchase, make_user,
    ):
        """Resolution path 1. The webhook refuses a recorded mismatch
        outright, so redelivery — the one resolution that could flip
        ``fulfilment_status`` to ``applied`` — is closed."""
        admin = _admin(make_user)
        before = _aud_totals(db, admin)
        self._usd_mismatch(db, purchase)

        for _ in range(3):
            _deliver(db, purchase, amount=1999, currency="usd")
        txn = _reread(db, purchase)

        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked
        assert _entitlements(db, purchase) == []
        assert _aud_totals(db, admin) == before

    def test_a_full_refund_does_not_resolve_it_into_the_totals(
        self, db, purchase, make_user,
    ):
        """Resolution path 2, and the one most likely to be used.

        A refund moves ``status`` to ``refunded`` — which IS one of
        ``_compute_revenue_summary``'s ``money_statuses`` — so without
        the fulfilment exclusion a refunded non-AUD row would enter
        Gross Volume. It does not, because nothing in the refund path
        clears ``fulfilment_status``.
        """
        from app.webhooks.refund_handlers import handle_charge_refunded

        admin = _admin(make_user)
        before = _aud_totals(db, admin)
        txn = self._usd_mismatch(db, purchase)
        txn.provider_charge_id = _uid("ch")
        db.commit()

        handle_charge_refunded(
            {
                "id": txn.provider_charge_id,
                "payment_intent": txn.provider_payment_intent_id,
                "amount": txn.gross_amount_cents,
                "amount_refunded": txn.gross_amount_cents,
                "currency": "usd",
                "refunded": True,
            },
            db,
            provider_event_id=_uid("evt"),
            event_created=None,
            event_livemode=False,
        )
        db.expire_all()
        refunded = _reread(db, purchase)

        assert refunded.status == PaymentTransactionStatus.refunded
        assert refunded.fulfilment_status == PaymentFulfilmentStatus.blocked, (
            "the refund cleared the fulfilment block, which would put "
            "a USD figure into AUD Gross Volume"
        )
        assert _aud_totals(db, admin) == before

    def test_a_manual_delivery_leaves_the_original_row_blocked(
        self, db, purchase, make_user,
    ):
        """Resolution path 3 — the administrator delivers the purchase
        by hand.

        Grant Access does not un-block the original row; it writes a
        separate A$0 audit anchor. So the USD figure stays excluded,
        and the A$0 companion contributes nothing to any total
        regardless of which currency it carries.
        """
        from app.creator._space_payment_options_routes import (
            ManualGrantRequest, manual_grant_payment_option,
        )
        from app.models.user import User

        admin = _admin(make_user)
        before = _aud_totals(db, admin)
        original = self._usd_mismatch(db, purchase)

        creator = db.query(User).filter(
            User.id == purchase.space.creator_id,
        ).first()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=purchase.space.id,
            user_id=purchase.buyer.id, role=SpaceRole.learner,
            status=SpaceMembershipStatus.active, source="joined",
        ))
        db.commit()

        manual_grant_payment_option(
            purchase.space.slug,
            ManualGrantRequest(
                user_id=purchase.buyer.id,
                payment_option_id=purchase.option.id,
                source="manual", notes="Phase 4 assurance — USD mismatch",
            ),
            db=db, current_user=creator,
        )
        db.expire_all()

        assert _reread(db, purchase).fulfilment_status == (
            PaymentFulfilmentStatus.blocked
        )
        assert _aud_totals(db, admin) == before

    def test_nothing_in_the_codebase_can_unblock_it(self):
        """The structural backstop behind the three paths above.

        ``fulfilment_status`` is set to ``applied`` from exactly these
        files, and each is safe for a different reason:

        * ``webhooks/routes.py`` — the pay-in-full apply path. The one
          writer that COULD reach an existing blocked row, and the
          reason the ``is_amount_mismatch`` early return was added in
          Phase 2. Covered behaviourally by the redelivery test above.
        * ``webhooks/finite_plan_handlers.py`` and
          ``services/finite_plan_lifecycle.py`` — instalment paths.
          Both raise on a currency mismatch *before* creating any
          transaction, so they can never produce a non-AUD row to
          resolve.
        * ``creator/_space_payment_options_routes.py`` — Grant Access.
          Builds its own new A$0 transaction; never mutates an
          existing one. Covered by the manual-delivery test above.
        * ``services/checkout_orchestration.py`` — the free (A$0)
          purchase path. No provider amount, so no mismatch possible.

        Pinned by file rather than by count: a new writer appearing is
        a test failure that gets read, not a silent widening of the
        one thing keeping a foreign-currency figure out of an AUD
        total.
        """
        import subprocess

        expected = {
            "app/webhooks/routes.py",
            "app/webhooks/finite_plan_handlers.py",
            "app/creator/_space_payment_options_routes.py",
            "app/services/finite_plan_lifecycle.py",
            "app/services/checkout_orchestration.py",
        }
        result = subprocess.run(
            ["grep", "-rn", "-e",
             "fulfilment_status = PaymentFulfilmentStatus.applied",
             "-e", "fulfilment_status=PaymentFulfilmentStatus.applied",
             "app/"],
            cwd=".", capture_output=True, text=True,
        )
        found = {
            line.split(":", 1)[0]
            for line in result.stdout.splitlines() if line.strip()
        }
        assert found == expected, (
            "the set of files that can mark a transaction delivered "
            f"has changed. Added: {found - expected}. "
            f"Removed: {expected - found}."
        )

    def test_the_exclusion_is_what_protects_it_not_the_currency(
        self, db, purchase, make_user,
    ):
        """Names the actual mechanism, so a future reader does not
        assume multi-currency grouping exists.

        It does not. The aggregates are still currency-blind; what
        keeps the USD figure out is the ``fulfilment_status != blocked``
        filter. Demonstrated by confirming an ordinary AUD purchase
        DOES move the same totals — so the exclusion is doing the work,
        not an absence of data.
        """
        admin = _admin(make_user)
        before = _aud_totals(db, admin)
        _deliver(db, purchase)           # ordinary, verified, AUD
        after = _aud_totals(db, admin)
        assert after["payment_gross"] == before["payment_gross"] + 1999


# ===========================================================================
# 4b — draft Payment Option grantability: authorised only, never public
# ===========================================================================

from tests.test_manual_grant_access import (  # noqa: E402,F401
    _grant,
    _option,
    _pathway,
    _pathway_grant,
    creator,
    member,
    space,
)


class TestADraftOptionIsGrantableButNotPurchasable:
    """4b. Phase 3 found that Grant Access accepts a ``draft`` Option
    — the route refuses only ``archived``. Approved as intentional: a
    creator may legitimately want to give someone access before
    publishing.

    The question this answers is the other half — whether the same
    draft Option is reachable by anyone who is *not* an authorised
    creator, or purchasable by the public. Two different doors, and
    only one of them is meant to be open.
    """

    def _draft_option(self, db, space):
        from app.models.payment_option import PaymentOptionStatus

        pw = _pathway(db, space)
        opt = _option(
            db, space, pathway_id=pw.id, status=PaymentOptionStatus.draft,
        )
        _pathway_grant(db, opt, pw)
        db.expire(opt)
        return pw, opt

    def test_an_authorised_creator_may_grant_it(
        self, db, space, creator, member,
    ):
        """The approved behaviour, preserved."""
        _pw, opt = self._draft_option(db, space)
        result = _grant(
            db, space, creator, user_id=member.id, payment_option_id=opt.id,
        )
        assert len(result.entitlement_ids) == 1

    def test_an_unrelated_creator_cannot(
        self, db, space, member, make_user, make_space,
    ):
        """Cross-Collective isolation holds for a draft Option exactly
        as it does for a published one — the authorisation check runs
        before the status check, so 'draft' never becomes a way in."""
        other = make_user(role="creator")
        make_space(creator=other)
        _pw, opt = self._draft_option(db, space)

        with pytest.raises(HTTPException) as exc:
            _grant(
                db, space, other, user_id=member.id,
                payment_option_id=opt.id,
            )
        assert exc.value.status_code == 403

    def test_a_plain_member_cannot(self, db, space, member, make_user):
        """``get_creator_user`` refuses a ``user``-role account before
        the route body runs at all."""
        from app.auth.dependencies import get_creator_user

        with pytest.raises(HTTPException) as exc:
            get_creator_user(current_user=member)
        assert exc.value.status_code == 403

    def test_the_public_cannot_purchase_it(
        self, db, space, member, make_user,
    ):
        """The door that must stay shut. Member checkout resolves the
        Option through ``resolve_option_and_schedule``, which refuses
        anything not ``published`` — so a draft Option a creator is
        still preparing cannot be bought by anybody, at any price.
        """
        from app.services.checkout_orchestration import (
            resolve_option_and_schedule,
        )
        from app.models.payment_option_schedule import PaymentOptionSchedule

        _pw, opt = self._draft_option(db, space)
        sched = PaymentOptionSchedule(
            id=_uid("sched"), payment_option_id=opt.id, name="Pay in full",
            schedule_type="pay_in_full", status="published",
            total_amount_cents=10000, currency="AUD", position=0,
        )
        db.add(sched)
        db.flush()

        with pytest.raises(HTTPException) as exc:
            resolve_option_and_schedule(
                db,
                payment_option_id=opt.id,
                payment_option_schedule_id=sched.id,
            )
        assert exc.value.status_code == 400
        assert "not available for purchase" in str(exc.value.detail)

    def test_a_draft_grant_still_costs_the_member_nothing(
        self, db, space, creator, member,
    ):
        """Whatever the Option's configured price, a grant is an
        access operation — the A$0 invariant does not weaken just
        because the Option is unpublished."""
        _pw, opt = self._draft_option(db, space)
        assert opt.calculated_total_cents == 10000

        result = _grant(
            db, space, creator, user_id=member.id, payment_option_id=opt.id,
        )
        txn = db.query(PaymentTransaction).filter(
            PaymentTransaction.id == result.transaction_id,
        ).one()
        assert txn.gross_amount_cents == 0
        assert txn.payout_status == PayoutStatus.not_applicable


# ===========================================================================
# 4c — no remaining route can introduce an unsupported obligation
# ===========================================================================


class TestNoRouteCanStillSetAnUpfrontAmount:
    """4c. Phase 3 guarded six creation/update call sites. This
    confirms there is no seventh — including the convenience builders
    that create schedules without going through a request body at
    all, which a payload-level guard would never have covered.
    """

    def test_every_schedule_constructor_is_accounted_for(self):
        """Nine construction sites exist. Three take a creator payload
        and are guarded; six are internal builders that never write
        the field, so it defaults to NULL.

        Pinned by file-and-count so a tenth is a failure that gets
        read. A new builder that *did* set the field would otherwise
        reintroduce F6 without touching any guarded route.
        """
        import subprocess

        result = subprocess.run(
            ["grep", "-rn", "PaymentOptionSchedule(", "app/"],
            cwd=".", capture_output=True, text=True,
        )
        sites = [
            line for line in result.stdout.splitlines()
            # The model's own class definition is not a construction.
            if line.strip() and "models/payment_option_schedule.py" not in line
        ]
        assert len(sites) == 9, (
            f"schedule construction sites changed ({len(sites)}): {sites}"
        )

    def test_the_internal_builders_never_set_it(self):
        """The six that are not payload-driven. Asserted over the
        source of each construction block rather than trusting the
        guarded routes to be the only writers."""
        import re
        from pathlib import Path

        builders = [
            ("app/creator/routes.py", 11334),
            ("app/creator/routes.py", 11353),
            ("app/creator/routes.py", 11378),
            ("app/creator/_gathering_series_routes.py", 938),
            ("app/creator/_gathering_series_routes.py", 957),
            ("app/services/offering_commerce.py", 310),
        ]
        for path, line in builders:
            block = "\n".join(
                Path(path).read_text().splitlines()[line - 1:line + 21]
            )
            assert "upfront_amount_cents" not in block, (
                f"{path}:{line} now writes upfront_amount_cents"
            )

    def test_a_legacy_row_still_reports_itself_honestly(self, db):
        """The arrangement resolver's existing behaviour, confirmed
        unchanged by Phase 3: a legacy non-zero value is surfaced as
        ``unsupported_upfront_amount_cents``, never echoed back as a
        real ``upfront_amount_cents``. Phase 3 stopped new ones being
        created; it deliberately did not rewrite or hide old ones.
        """
        from app.services.purchase_arrangements import _unsupported_upfront

        # Only meaningful on an instalment plan: a pay-in-full
        # schedule's single charge IS its total, so an upfront on one
        # says nothing different. Checked deliberately rather than
        # assumed — the first version of this test passed a
        # ``pay_in_full`` row and read the resulting ``None`` as a
        # regression when it was the documented rule.
        plan_row = SimpleNamespace(
            upfront_amount_cents=2500,
            installment_amount_cents=1000,
            schedule_type="recurring_installments",
        )
        assert _unsupported_upfront(plan_row) == 2500

        cleared = SimpleNamespace(
            upfront_amount_cents=0,
            installment_amount_cents=1000,
            schedule_type="recurring_installments",
        )
        assert not _unsupported_upfront(cleared)

        # And a pay-in-full row never warns, whatever it stores.
        pay_in_full = SimpleNamespace(
            upfront_amount_cents=2500,
            installment_amount_cents=None,
            schedule_type="pay_in_full",
        )
        assert _unsupported_upfront(pay_in_full) is None


# ===========================================================================
# 4d — membership-ending paths and continuing collection
# ===========================================================================


class TestEveryMembershipEndingPathIsAccountedFor:
    """4d. Four paths can end a member's standing in a Collective.
    Phase 1 wired plan cancellation into one of them. This establishes
    what the other three do, and distinguishes an intentional policy
    difference from an omission.
    """

    def test_creator_removal_cancels_affected_plans(self):
        """Path 1 — Phase 1's subject. Covered in depth by
        ``test_removal_cancels_affected_plans.py``; referenced here so
        the four paths can be read together."""
        import inspect

        from app.creator.routes import remove_member_with_reason

        src = inspect.getsource(remove_member_with_reason)
        assert "cancel_affected_plans_for_member" in src

    def test_voluntary_departure_refuses_while_a_plan_is_live(self):
        """Path 2 — refuses rather than cancels, which is why it needs
        no sweep: the member cannot leave while Stripe is collecting,
        so no access is withdrawn from under a live plan."""
        import inspect

        from app.spaces.routes import leave_collective

        assert "live_payment_plan" in inspect.getsource(leave_collective)

    def test_admin_revocation_refuses_a_plan_anchored_purchase(
        self, db, space, make_user,
    ):
        """Path 3 — an intentional policy difference, not an omission.

        ``revoke_purchase`` 409s outright when the transaction belongs
        to a finite plan, directing the operator to the plan-cancel
        flow. It therefore cannot withdraw access while a plan
        collects: it declines to act at all. Asserted against the real
        endpoint because the guard is what the whole claim rests on.
        """
        from app.admin.access_revocation import revoke_purchase
        from app.models.payment_option import (
            PaymentOption, PaymentOptionStatus, PaymentOptionType,
        )
        from app.models.payment_option_schedule import PaymentOptionSchedule

        admin = make_user(role="admin")
        buyer = make_user()
        opt = PaymentOption(
            id=_uid("po"), space_id=space.id, attaches_to_kind="space",
            attaches_to_id=space.id, name="Plan",
            payment_type=PaymentOptionType.one_time,
            status=PaymentOptionStatus.published,
            calculated_total_cents=10000, currency="AUD",
        )
        db.add(opt)
        db.flush()
        sched = PaymentOptionSchedule(
            id=_uid("sched"), payment_option_id=opt.id, name="Weekly",
            schedule_type="recurring_installments", status="published",
            installment_amount_cents=2500, installment_count=4,
            stripe_interval="week", stripe_interval_count=1,
            total_amount_cents=10000, currency="AUD",
        )
        db.add(sched)
        db.flush()
        plan = PurchasePlan(
            id=_uid("pplan"), member_user_id=buyer.id,
            payment_option_id=opt.id, payment_option_schedule_id=sched.id,
            space_id=space.id, status=PurchasePlanStatus.active,
            currency="AUD", installment_amount_cents=2500,
            installments_expected=4, installments_paid=1,
            total_expected_cents=10000, stripe_interval="week",
            stripe_interval_count=1, stripe_mode="test",
        )
        db.add(plan)
        db.flush()
        txn = PaymentTransaction(
            id=_uid("txn"),
            transaction_type=PaymentTransactionType.member_payment_option_purchase,
            status=PaymentTransactionStatus.succeeded,
            payment_provider=PaymentProvider.stripe,
            payer_user_id=buyer.id, space_id=space.id, currency="AUD",
            gross_amount_cents=2500, platform_fee_basis_points=0,
            platform_fee_cents=0, net_creator_amount_cents=2500,
            payout_status=PayoutStatus.pending, stripe_mode="test",
            purchase_plan_id=plan.id,
        )
        db.add(txn)
        db.flush()

        from app.admin.access_revocation import RevokeAccessRequest

        with pytest.raises(HTTPException) as exc:
            revoke_purchase(
                txn.id,
                RevokeAccessRequest(reason="Phase 4 assurance"),
                admin=admin, db=db,
            )
        assert exc.value.status_code == 409
        assert "finite payment plan" in str(exc.value.detail)

        # And the membership/plan are untouched by the refusal.
        db.expire_all()
        assert db.query(PurchasePlan).filter(
            PurchasePlan.id == plan.id,
        ).one().status == PurchasePlanStatus.active

    def test_the_auto_role_sweep_is_scoped_away_from_purchases(self):
        """Path 4 — the automated role sweep. Scoped to
        ``source == 'auto_role'`` memberships, which are granted by
        holding a platform role (World Builders and similar), never
        by buying anything. A purchased membership carries a different
        source, so the sweep cannot reach one.

        This is a scoping guarantee rather than a guard, so it is
        asserted against the query predicate itself — if the scope
        ever widens, continuing-collection risk appears here with no
        other signal.
        """
        import inspect

        from app.services import creator_eligibility

        src = inspect.getsource(creator_eligibility)
        # Every membership read in the sweep is source-scoped.
        assert src.count("SpaceMembership.source == AUTO_ROLE_SOURCE") == 3
        assert "cancel_affected_plans_for_member" not in src


# ===========================================================================
# P4-1 — FINDING: one-time membership substitutes the expected amount
# ===========================================================================
#
# Found during the Phase 4 purchase-type sweep, not carried forward
# from an earlier phase. Reported, NOT fixed — the stopping rule
# requires a material finding to be reported with evidence before any
# further production-code change.
#
# What F8 established for the Payment Option path:
#
#     "Do not silently substitute either the current catalog price or
#      an unverified expected amount for the actual amount paid."
#
# The paid-Collective-membership path verifies properly on its
# **subscription** (invoice) route: ``record_membership_payment`` compares the invoice
# amount and currency to the agreement and raises ``AmountMismatch``.
#
# But the **one-time** route's caller substitutes before it gets
# there. ``collective_membership_handlers.py:348-349``:
#
#     amount_cents=int(obj.get("amount_total") or row.amount_cents),
#     currency=(obj.get("currency") or row.currency or "AUD").upper(),
#
# When Stripe reports no ``amount_total``, the agreed figure is
# substituted and then compared against itself — so the verification
# passes vacuously and the row records an unverified figure as though
# it had been confirmed. Exactly the shape F8 gave its own reason code
# (``amount_unverifiable``) rather than tolerate.


class TestP4_1_OneTimeMembershipSubstitutesTheExpectedAmount:
    """Documents the finding. These tests assert the CURRENT
    behaviour, and their names say so — per the checklist's rule that
    a test pinning a known gap must never read as a requirement.

    They should be replaced with outcome-based tests as part of
    whatever remediation is approved.
    """

    def test_a_missing_amount_is_substituted_see_P4_1(self):
        """The substitution itself, at the handler's own expression.

        Asserted over the source because the substitution happens in
        the argument list — there is no intermediate value a
        behavioural test could observe without also driving Stripe,
        the membership agreement and the webhook, none of which would
        make the finding any clearer than the expression does.
        """
        import inspect

        from app.webhooks import collective_membership_handlers

        src = inspect.getsource(collective_membership_handlers)
        assert 'int(obj.get("amount_total") or row.amount_cents)' in src, (
            "the substitution has changed — re-verify P4-1 and update "
            "or remove this finding"
        )
        assert '(obj.get("currency") or row.currency or "AUD").upper()' in src

    def test_the_verification_then_compares_it_against_itself_see_P4_1(
        self, db, make_user, make_space,
    ):
        """The consequence: with the agreed figure substituted, the
        real guard cannot fire.

        Driven against the actual verification function so this is the
        live behaviour, not a reading of it. A genuine mismatch still
        raises — which is what makes the substitution the whole
        problem, rather than the guard being weak.
        """
        from app.models.collective_membership import (
            CollectiveMembership, CollectiveMembershipStatus,
        )
        from app.services.collective_membership_lifecycle import (
            AmountMismatch, record_membership_payment,
        )

        creator = make_user(role="creator")
        space = make_space(creator=creator)
        buyer = make_user()
        sub = CollectiveMembership(
            id=_uid("cm"), user_id=buyer.id, space_id=space.id,
            status=CollectiveMembershipStatus.pending,
            amount_cents=2500, currency="AUD", interval="one_time",
        )
        db.add(sub)
        db.flush()

        # A genuinely different figure IS caught — the guard works.
        with pytest.raises(AmountMismatch):
            record_membership_payment(
                db, subscription=sub, invoice_id=_uid("in"),
                invoice_amount_cents=1500, invoice_currency="AUD",
                stripe_subscription_id=None, charge_id=None,
                payment_intent_id=None, period_start=None,
                period_end=None, now=datetime.utcnow(),
            )

        # ...but the handler never hands it a different figure when
        # Stripe reports none: it hands it ``row.amount_cents``, which
        # is ``sub.amount_cents``, so the comparison is 2500 != 2500.
        substituted = int(None or sub.amount_cents)
        assert substituted == sub.amount_cents
        txn = record_membership_payment(
            db, subscription=sub, invoice_id=_uid("in"),
            invoice_amount_cents=substituted, invoice_currency="AUD",
            stripe_subscription_id=None, charge_id=None,
            payment_intent_id=None, period_start=None,
            period_end=None, now=datetime.utcnow(),
        )
        assert txn is not None, (
            "the substituted figure passed verification, recording an "
            "unconfirmed amount as though Stripe had reported it"
        )
        assert txn.gross_amount_cents == 2500

    def test_the_subscription_route_is_not_affected_see_P4_1(self):
        """Scope of the finding: the recurring/invoice route reads
        ``amount_paid``/``total`` with a **zero** fallback, not the
        agreed figure — so a missing amount there becomes 0, fails the
        comparison, and raises. Only the one-time route substitutes.
        """
        import inspect

        from app.webhooks import collective_membership_handlers

        src = inspect.getsource(collective_membership_handlers)
        assert 'obj.get("amount_paid") or obj.get("total") or 0' in src
