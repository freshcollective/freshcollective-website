"""Stage 5A.0 — preparing paid Collective membership.

Three separate things, all of them preparation rather than billing.

**The gap.** ``Space.pricing_type`` advertises a membership price and
``Space.join_policy`` decides whether the free Join button works. They
are independent columns and ``POST /api/spaces/{slug}/join`` has only
ever read the second — so a Collective set to ``paid_monthly`` with the
default ``join_policy='open'`` advertises A$29/month and then admits
people for nothing. The pricing columns say as much about themselves:
"display/config only; payment processing is separate."

**Why the gate is flag-gated.** Refusing a free join is only honest once
there is somewhere to pay. One flag governs both this refusal and the
checkout Stage 5A.1 adds, so they cannot diverge: the gate is never live
without a way to pay, and the checkout is never live while the free door
stands open beside it. With the flag off — production, today — every
Collective joins exactly as it did.

**Why pricing and joining stay distinct.** They answer different
questions, and a Collective may legitimately want both a fee and an
invitation. Nothing here writes ``join_policy``, and the payment check
sits *after* the policy check rather than replacing it.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_stage5a0_membership_pricing.py
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from fastapi import HTTPException

from app.core.config import settings
from app.creator.schemas import (
    ALLOWED_PRICING_TYPES, RETIRED_PRICING_TYPES, SELECTABLE_PRICING_TYPES,
    SpaceUpdateRequest,
)
from app.models.platform import SpaceMembership, SpaceMembershipStatus
from app.spaces import join_policy
from app.spaces import membership_pricing as mp


def _press_join(db, space, user):
    from app.spaces.routes import join_space
    return join_space(space.slug, db=db, current_user=user,
                      background_tasks=None)


# ---------------------------------------------------------------------------
# Which pricing types mean "membership costs money"
# ---------------------------------------------------------------------------


class TestThePaidMembershipPredicate:
    @pytest.mark.parametrize("value", ["paid_monthly", "paid_annual", "paid_one_time"])
    def test_a_paid_type_is_paid(self, value):
        assert mp.is_paid_membership(value) is True

    def test_free_is_not(self):
        assert mp.is_paid_membership("free") is False

    def test_invite_only_restricts_who_not_what_it_costs(self):
        """It is enforced by the invitation flow, not by a fee."""
        assert mp.is_paid_membership("invite_only") is False

    def test_the_retired_type_never_meant_a_collectable_price(self):
        assert mp.is_paid_membership("coming_soon") is False

    @pytest.mark.parametrize("value", [None, "", "  ", 7, "nonsense"])
    def test_an_unexpected_value_answers_no_rather_than_raising(self, value):
        """Read on a public page, so a surprise value must not break it."""
        assert mp.is_paid_membership(value) is False

    def test_whitespace_does_not_defeat_it(self):
        assert mp.is_paid_membership("  paid_monthly  ") is True


# ---------------------------------------------------------------------------
# The join gate — prepared, inert
# ---------------------------------------------------------------------------


class TestTheJoinGateIsInertUntilBillingExists:
    def test_the_flag_is_off_by_default(self):
        assert settings.paid_collective_membership_enabled is False

    def test_with_billing_off_a_paid_collective_still_blocks(self):
        """Reversed deliberately, and this test is the record of why.

        It used to assert ``is False`` — paid pricing alone did not
        refuse a free join until billing was switched on. That made the
        billing flag the thing that decided whether a fee was real, so
        turning it off after launch removed the fee rather than the
        door, through all four admission routes at once.

        A fee is owed because the creator priced it. Whether anyone can
        currently pay is a separate question with its own predicate.
        """
        assert mp.free_join_blocked_by_payment("paid_monthly") is True

    def test_a_free_collective_never_blocks_either_way(self, monkeypatch):
        assert mp.free_join_blocked_by_payment("free") is False
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )
        assert mp.free_join_blocked_by_payment("free") is False

    def test_payment_unavailable_is_the_flag_question(self, monkeypatch):
        """The flag's whole remaining job at the admission doors."""
        assert mp.membership_payment_unavailable("paid_monthly") is True
        assert mp.membership_payment_unavailable("free") is False
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )
        assert mp.membership_payment_unavailable("paid_monthly") is False
        assert mp.membership_payment_unavailable("free") is False

    def test_the_two_codes_are_distinct(self):
        """A client may route to checkout on one and must not on the
        other, so they cannot be the same string."""
        assert (
            mp.REASON_MEMBERSHIP_PAYMENT_REQUIRED
            != mp.REASON_MEMBERSHIP_PAYMENT_UNAVAILABLE
        )
        detail = mp.payment_unavailable_detail()
        assert detail["code"] == mp.REASON_MEMBERSHIP_PAYMENT_UNAVAILABLE
        # The three things the person needs to be told.
        assert "Nothing has been charged" in detail["message"]
        assert "still valid" in detail["message"]
        assert "temporarily" in detail["message"]

    def test_with_billing_on_a_paid_collective_blocks(self, monkeypatch):
        monkeypatch.setattr(settings, "paid_collective_membership_enabled", True)
        assert mp.free_join_blocked_by_payment("paid_monthly") is True

    def test_with_billing_on_a_free_collective_still_does_not_block(
        self, monkeypatch,
    ):
        monkeypatch.setattr(settings, "paid_collective_membership_enabled", True)
        assert mp.free_join_blocked_by_payment("free") is False

    def test_it_is_a_different_flag_from_discount_codes(self):
        """Stage 4's switch must not drag membership billing on with it."""
        import inspect
        src = inspect.getsource(mp)
        assert "universal_discount_codes_enabled" not in src


class TestJoiningThroughTheRealEndpoint:
    def test_a_free_collective_still_joins_today(self, db, make_user, make_space):
        space = make_space()
        space.pricing_type = "free"
        db.flush()
        _press_join(db, space, make_user())

    def test_a_paid_collective_refuses_free_joining_while_billing_is_off(
        self, db, make_user, make_space,
    ):
        """The correction, at the door rather than at the predicate.

        This test asserted the opposite until 30 December 2026: a paid
        Collective admitted people for nothing whenever billing was
        off, on the reasoning that refusing with no checkout in
        existence would make it unjoinable by any route. Unjoinable is
        the recoverable failure. Free is not — and a rollback is
        exactly when it would have happened.
        """
        space = make_space()
        space.pricing_type = "paid_monthly"
        space.pricing_amount_cents = 2_900
        db.flush()
        user = make_user()

        with pytest.raises(HTTPException) as exc:
            _press_join(db, space, user)

        assert exc.value.status_code == 503
        assert exc.value.detail["code"] == (
            mp.REASON_MEMBERSHIP_PAYMENT_UNAVAILABLE
        )
        # Nothing was created, so nothing has to be undone.
        assert db.query(SpaceMembership).filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.user_id == user.id,
        ).count() == 0

    def test_a_paid_collective_refuses_free_joining_once_billing_is_on(
        self, db, make_user, make_space, monkeypatch,
    ):
        monkeypatch.setattr(settings, "paid_collective_membership_enabled", True)
        space = make_space()
        space.pricing_type = "paid_monthly"
        space.pricing_amount_cents = 2_900
        db.flush()
        user = make_user()

        with pytest.raises(HTTPException) as exc:
            _press_join(db, space, user)

        assert exc.value.status_code == 402
        assert exc.value.detail["code"] == (
            mp.REASON_MEMBERSHIP_PAYMENT_REQUIRED
        )
        # And nothing was written — a refused join grants nothing.
        assert db.query(SpaceMembership).filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.user_id == user.id,
        ).count() == 0

    def test_a_free_collective_is_unaffected_with_billing_on(
        self, db, make_user, make_space, monkeypatch,
    ):
        monkeypatch.setattr(settings, "paid_collective_membership_enabled", True)
        space = make_space()
        space.pricing_type = "free"
        db.flush()
        _press_join(db, space, make_user())

    def test_the_payment_check_runs_after_the_policy_check(self):
        """Order matters: the policy's 403 is about who may ask and the
        payment 402 is about what it costs. A Collective can require
        both, and neither may shadow the other.

        Asserted against the **refusals**, not against the first
        mention of each helper. That proxy held while the pricing
        question was asked once, and broke in 5A.4e when it began being
        asked twice for two different reasons: once early, to let an
        invited or approved person through the private-visibility gate
        *because* no fee applies, and once here to refuse a join that
        owes one. The first of those raises nothing and admits
        somebody; reading it as "the payment check" inverted the test's
        own meaning.

        So the check is the distance between the two ``raise`` sites the
        invariant is actually about.
        """
        import inspect
        from app.spaces.routes import join_space
        src = inspect.getsource(join_space)
        assert src.index("REASON_PURCHASE_REQUIRED") < src.index(
            "REASON_MEMBERSHIP_PAYMENT_REQUIRED"
        )
        # And the policy helper is still what decides the earlier one.
        assert src.index("allows_free_join") < src.index(
            "REASON_PURCHASE_REQUIRED"
        )

    def test_nothing_here_rewrites_the_join_policy(self):
        """The ban is on *writing* the column, not on naming or reading
        it.

        A blunt substring check would fail on the module's own
        docstring, which explains at length why the two stay distinct.
        An import ban was the next proxy tried, and it was wrong in the
        same way one level up: ``membership_fee_is_unsellable`` reads
        ``allows_free_join`` to answer whether a paid price has any door
        to be paid through, and reading the other half is exactly how it
        avoids reimplementing policy resolution. Reading is not
        rewriting.

        So every assignment form is checked instead, which is the actual
        rule: ``x.join_policy = ...`` in any of its shapes, and
        ``setattr(x, "join_policy", ...)``.
        """
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(mp))

        written: set[str] = set()
        for node in ast.walk(tree):
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                targets = [node.target]
            for t in targets:
                if isinstance(t, ast.Attribute):
                    written.add(t.attr)
                # ``space.join_policy, x = ...`` — unlikely, but the
                # check costs nothing and a miss would be silent.
                elif isinstance(t, (ast.Tuple, ast.List)):
                    written.update(
                        e.attr for e in t.elts if isinstance(e, ast.Attribute)
                    )
        assert "join_policy" not in written

        setattrs = {
            node.args[1].value
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name) and node.func.id == "setattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        }
        assert "join_policy" not in setattrs


class TestExistingRestrictionsStillRun:
    def test_a_purchase_required_collective_still_refuses_with_its_own_code(
        self, db, make_user, make_space, monkeypatch,
    ):
        """The policy refusal is unchanged and still comes first, with
        its own stable reason code."""
        monkeypatch.setattr(settings, "paid_collective_membership_enabled", True)
        space = make_space()
        space.pricing_type = "paid_monthly"
        space.join_policy = join_policy.JOIN_PURCHASE_REQUIRED
        db.flush()

        with pytest.raises(HTTPException) as exc:
            _press_join(db, space, make_user())

        assert exc.value.status_code == 403
        assert exc.value.detail["code"] == join_policy.REASON_PURCHASE_REQUIRED

    def test_the_rejoin_guard_is_still_consulted_by_the_handler(self):
        """Who may come back is ``membership_grant.may_rejoin``, which
        reads ``removal_kind`` and ``rejoin_blocked``. The handler calls
        it rather than restating the rule, so that call is what there is
        to assert."""
        import inspect
        from app.services import membership_grant
        from app.spaces.routes import join_space
        assert "may_rejoin(" in inspect.getsource(join_space)
        rule = inspect.getsource(membership_grant.may_rejoin)
        assert "rejoin_blocked" in rule
        assert "removal_kind" in rule


# ---------------------------------------------------------------------------
# Retiring "Paid — coming soon"
# ---------------------------------------------------------------------------


class TestTheRetiredPricingType:
    def test_it_is_no_longer_selectable(self):
        assert "coming_soon" not in SELECTABLE_PRICING_TYPES

    def test_it_is_still_accepted_on_the_wire(self):
        """The settings form resends ``pricing_type`` on every save from
        the Collective's own stored value, so refusing it at the schema
        would lock a creator holding it out of saving anything at all —
        including the pricing change that would move them off it."""
        assert "coming_soon" in ALLOWED_PRICING_TYPES
        assert SpaceUpdateRequest(pricing_type="coming_soon").pricing_type == (
            "coming_soon"
        )

    @pytest.mark.parametrize("value", [
        "free", "paid_one_time", "paid_monthly", "paid_annual", "invite_only",
    ])
    def test_every_live_pricing_type_is_untouched(self, value):
        assert value in SELECTABLE_PRICING_TYPES
        assert SpaceUpdateRequest(pricing_type=value).pricing_type == value

    def test_the_two_sets_do_not_overlap(self):
        assert not (SELECTABLE_PRICING_TYPES & RETIRED_PRICING_TYPES)
        assert ALLOWED_PRICING_TYPES == (
            SELECTABLE_PRICING_TYPES | RETIRED_PRICING_TYPES
        )


class TestAdoptingTheRetiredTypeIsRefused:
    def _check(self, *, incoming, stored):
        from app.creator.routes import _refuse_retired_pricing_change
        _refuse_retired_pricing_change(incoming=incoming, stored=stored)

    def test_choosing_it_afresh_is_refused(self):
        with pytest.raises(HTTPException) as exc:
            self._check(incoming="coming_soon", stored="free")
        assert exc.value.status_code == 422
        assert "no longer available" in exc.value.detail

    def test_keeping_it_is_allowed(self):
        """So a creator holding it can still save their tagline."""
        self._check(incoming="coming_soon", stored="coming_soon")

    def test_moving_off_it_is_allowed(self):
        self._check(incoming="paid_monthly", stored="coming_soon")
        self._check(incoming="free", stored="coming_soon")

    @pytest.mark.parametrize("stored", [None, ""])
    def test_a_collective_with_no_stored_value_cannot_adopt_it(self, stored):
        with pytest.raises(HTTPException):
            self._check(incoming="coming_soon", stored=stored)

    def test_a_live_type_is_never_refused(self):
        for value in SELECTABLE_PRICING_TYPES:
            self._check(incoming=value, stored="coming_soon")
            self._check(incoming=value, stored="free")


# ---------------------------------------------------------------------------
# Nothing happens to anybody
# ---------------------------------------------------------------------------


class TestNoMemberIsTouched:
    def test_no_membership_status_is_changed_anywhere_in_this_stage(self):
        """§7 — the transition is designed, not activated. Nothing in
        5A.0 may pause, convert or enrol anybody.

        Scans the module's **code**, with comments and docstrings
        removed. It used to scan the raw source and broke the moment a
        docstring explained *why* a date on an unbuyable Collective
        would have paused people — which is prose about the rule, not
        an act against a member. Banning the word rather than the use
        makes a module harder to explain than to misuse, which is
        backwards.
        """
        import inspect
        import io as _io
        import tokenize

        src = inspect.getsource(mp)
        code = "".join(
            token.string if token.type not in (
                tokenize.COMMENT, tokenize.STRING,
            ) else " "
            for token in tokenize.generate_tokens(
                _io.StringIO(src).readline,
            )
        )
        for forbidden in (
            "SpaceMembershipStatus", "paused", "ensure_membership_for_purchase",
            "db.add", "db.commit", "Stripe", "stripe",
        ):
            assert forbidden not in code, forbidden

    def test_an_existing_member_of_a_newly_paid_collective_keeps_access(
        self, db, make_user, make_space, monkeypatch,
    ):
        """The creator switches to paid; the member who was already
        inside is not paused, charged or removed."""
        space = make_space()
        space.pricing_type = "free"
        db.flush()
        member = make_user()
        _press_join(db, space, member)

        space.pricing_type = "paid_monthly"
        space.pricing_amount_cents = 2_900
        db.flush()
        monkeypatch.setattr(settings, "paid_collective_membership_enabled", True)

        row = (
            db.query(SpaceMembership)
            .filter(SpaceMembership.space_id == space.id,
                    SpaceMembership.user_id == member.id)
            .one()
        )
        assert row.status is SpaceMembershipStatus.active


# ===========================================================================
# §5A.4b — the membership amount is bounded, and agrees with the form
# ===========================================================================


class TestMembershipAmountBounds:
    """What the wire will accept as a Collective membership price.

    Stage 5A.4b found the Creator Studio input carrying ``step="1"``,
    so a creator could not type 5.99 at all. Fixing the form raised the
    question this class answers: the backend had *no* bound either, so
    a negative price was accepted and a large enough one reached a
    PostgreSQL ``INTEGER`` column as an overflow — a 500 where a 422
    belongs.

    Precision is deliberately not tested here, and cannot be: the wire
    format is integer cents, so "5.99" has already become 599 before
    this schema sees it. That conversion is the form's job and is
    tested in ``frontend/src/lib/pricing.test.ts``.
    """

    def _request(self, cents):
        from app.creator.schemas import SpaceUpdateRequest
        return SpaceUpdateRequest(pricing_amount_cents=cents)

    def test_the_reported_amount_is_accepted(self):
        assert self._request(599).pricing_amount_cents == 599

    @pytest.mark.parametrize("cents", [1, 100, 599, 2_950, 14_995, 99_999_999])
    def test_every_sensible_amount_is_accepted(self, cents):
        assert self._request(cents).pricing_amount_cents == cents

    @pytest.mark.parametrize("cents", [-1, -599, -99_999_999])
    def test_a_negative_amount_is_refused(self, cents):
        with pytest.raises(ValidationError):
            self._request(cents)

    def test_an_amount_past_the_ceiling_is_refused(self):
        from app.creator.schemas import MEMBERSHIP_AMOUNT_MAX_CENTS
        with pytest.raises(ValidationError):
            self._request(MEMBERSHIP_AMOUNT_MAX_CENTS + 1)

    def test_the_ceiling_sits_below_the_integer_column(self):
        """The bound exists to keep the database out of it."""
        from app.creator.schemas import MEMBERSHIP_AMOUNT_MAX_CENTS
        assert MEMBERSHIP_AMOUNT_MAX_CENTS < 2_147_483_647

    def test_the_two_sides_agree_on_the_ceiling(self):
        """The form and the schema must not hold different opinions.

        Read out of the frontend source rather than duplicated here, so
        changing one without the other fails this test.
        """
        import pathlib
        import re
        from app.creator.schemas import MEMBERSHIP_AMOUNT_MAX_CENTS

        source = (
            pathlib.Path(__file__).resolve().parents[2]
            / "frontend" / "src" / "lib" / "pricing.ts"
        )
        if not source.exists():   # backend-only checkout
            pytest.skip("frontend source not present")
        match = re.search(
            r"MEMBERSHIP_AMOUNT_MAX_CENTS\s*=\s*([0-9_]+)", source.read_text(),
        )
        assert match, "frontend ceiling constant not found"
        assert int(match.group(1).replace("_", "")) == MEMBERSHIP_AMOUNT_MAX_CENTS

    def test_no_amount_is_still_allowed(self):
        """Clearing a price is how a Collective goes back to free."""
        assert self._request(None).pricing_amount_cents is None

    @pytest.mark.parametrize(
        "pricing_type", ["paid_monthly", "paid_annual", "paid_one_time"],
    )
    def test_the_same_bound_applies_to_every_paid_arrangement(self, pricing_type):
        """One control, three arrangements — the field is shared, and
        this is what says so."""
        from app.creator.schemas import SpaceUpdateRequest
        ok = SpaceUpdateRequest(pricing_type=pricing_type, pricing_amount_cents=599)
        assert ok.pricing_amount_cents == 599
        with pytest.raises(ValidationError):
            SpaceUpdateRequest(pricing_type=pricing_type, pricing_amount_cents=-1)
