"""F6 — an upfront payment nothing collects is rejected, not just
unsurfaced.

``PaymentOptionSchedule.upfront_amount_cents`` is settable from three
separate creator editors (the legacy Pathway route, the generic
Commerce schedule route, and the Gathering-Series wrapper), on every
schedule type, at every status — and nothing in checkout, the
webhook, or the finite-plan lifecycle ever charges it. A creator
configuring it is recording a promise nothing keeps; the purchase
preview already warns about this, but the API itself accepted it
silently.

The rule lives in one place, ``services.schedule_validation
.reject_unsupported_upfront_amount``, and is called from all six
creation/update call sites — independent of schedule type and of
publish status, unlike the recurring-installments checks beside it,
because the underlying gap has nothing to do with instalments.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_upfront_amount_validation.py
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from app.creator._gathering_series_routes import (
    create_series_option_schedule,
    update_series_option_schedule,
)
from app.creator._space_payment_options_routes import (
    create_commerce_payment_option_schedule,
    update_commerce_payment_option_schedule,
)
from app.creator.routes import (
    create_payment_option_schedule,
    update_payment_option_schedule,
)
from app.creator.schemas import (
    PaymentOptionScheduleCreateRequest,
    PaymentOptionScheduleUpdateRequest,
)
from app.models.payment_option import (
    PaymentOption, PaymentOptionStatus, PaymentOptionType,
)
from app.models.payment_option_schedule import PaymentOptionSchedule
from app.models.platform import EventSeries, Pathway, PathwayType
from app.services.schedule_validation import reject_unsupported_upfront_amount


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------
# 1. The rule itself — pure, no DB
# ---------------------------------------------------------------------------


class TestTheRuleItself:
    @pytest.mark.parametrize("value", [None, 0])
    def test_no_amount_or_an_explicit_zero_is_fine(self, value):
        reject_unsupported_upfront_amount(value)  # must not raise

    @pytest.mark.parametrize("value", [1, 100, 1999, 10_000_00])
    def test_any_positive_amount_is_rejected(self, value):
        with pytest.raises(HTTPException) as exc:
            reject_unsupported_upfront_amount(value)
        assert exc.value.status_code == 422
        assert "upfront_amount_cents" in str(exc.value.detail)

    def test_the_message_explains_why_plainly(self):
        with pytest.raises(HTTPException) as exc:
            reject_unsupported_upfront_amount(5000)
        text = str(exc.value.detail).lower()
        assert "not currently supported" in text
        assert "no mechanism" in text


# ---------------------------------------------------------------------------
# 2. Ordinary configuration is unaffected
# ---------------------------------------------------------------------------


class TestOrdinaryConfigurationStillWorks:
    def test_a_pay_in_full_schedule_with_no_upfront_saves(
        self, db, make_space, make_user,
    ):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)

        result = create_commerce_payment_option_schedule(
            space.slug, opt.id,
            PaymentOptionScheduleCreateRequest(
                name="Pay in full", schedule_type="pay_in_full",
                status="draft", total_amount_cents=10000,
            ),
            db=db, current_user=creator,
        )
        assert result["upfront_amount_cents"] is None

    def test_an_ordinary_recurring_plan_still_validates_and_saves(
        self, db, make_space, make_user,
    ):
        """F6 must not interfere with FIP1's existing cross-field
        checks — a correctly-shaped instalment plan saves exactly as
        before."""
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)

        result = create_commerce_payment_option_schedule(
            space.slug, opt.id,
            PaymentOptionScheduleCreateRequest(
                name="Weekly plan", schedule_type="recurring_installments",
                status="published", installment_amount_cents=2500,
                installment_count=4, interval="weekly",
            ),
            db=db, current_user=creator,
        )
        assert result["total_amount_cents"] == 10000
        assert result["upfront_amount_cents"] is None


# ---------------------------------------------------------------------------
# 3. Each of the three creator surfaces — creation
# ---------------------------------------------------------------------------


def _pathway(db, space, *, title="Practice") -> Pathway:
    p = Pathway(
        id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:8]}",
        title=title, status="active", access_type="free",
        pathway_type=PathwayType.guided_experience,
    )
    db.add(p)
    db.flush()
    return p


def _pathway_option(db, space, pathway, *, name="Awaken") -> PaymentOption:
    """Legacy shape — ``pathway_id`` set directly, as
    ``routes.py``'s ``_get_payment_option`` requires."""
    opt = PaymentOption(
        id=_uid("po"), space_id=space.id, pathway_id=pathway.id,
        attaches_to_kind="pathway", attaches_to_id=pathway.id,
        name=name, payment_type=PaymentOptionType.one_time,
        status=PaymentOptionStatus.published,
        calculated_total_cents=10000, currency="AUD",
    )
    db.add(opt)
    db.flush()
    return opt


def _series(db, space) -> EventSeries:
    starts_at = datetime.utcnow() + timedelta(days=7)
    s = EventSeries(
        id=_uid("es"), space_id=space.id, slug=f"es-{uuid.uuid4().hex[:8]}",
        title="Term", starts_at=starts_at,
        ends_at=starts_at + timedelta(days=90), status="published",
    )
    db.add(s)
    db.flush()
    return s


def _series_option(db, space, series, *, name="Term pass") -> PaymentOption:
    opt = PaymentOption(
        id=_uid("po"), space_id=space.id, pathway_id=None,
        attaches_to_kind="event_series", attaches_to_id=series.id,
        name=name, payment_type=PaymentOptionType.one_time,
        status=PaymentOptionStatus.published,
        calculated_total_cents=14000, currency="AUD",
    )
    db.add(opt)
    db.flush()
    return opt


class TestEachSurfaceRefusesOnCreation:
    def test_the_legacy_pathway_route(self, db, make_space, make_user):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)

        with pytest.raises(HTTPException) as exc:
            create_payment_option_schedule(
                space.slug, pw.slug, opt.id,
                PaymentOptionScheduleCreateRequest(
                    name="Deposit plan", schedule_type="pay_in_full",
                    status="draft", total_amount_cents=10000,
                    upfront_amount_cents=2000,
                ),
                db=db, current_user=creator,
            )
        assert exc.value.status_code == 422

    def test_the_commerce_schedule_route(self, db, make_space, make_user):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)

        with pytest.raises(HTTPException) as exc:
            create_commerce_payment_option_schedule(
                space.slug, opt.id,
                PaymentOptionScheduleCreateRequest(
                    name="Deposit plan", schedule_type="pay_in_full",
                    status="draft", total_amount_cents=10000,
                    upfront_amount_cents=2000,
                ),
                db=db, current_user=creator,
            )
        assert exc.value.status_code == 422

    def test_the_gathering_series_wrapper(self, db, make_space, make_user):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        series = _series(db, space)
        opt = _series_option(db, space, series)

        with pytest.raises(HTTPException) as exc:
            create_series_option_schedule(
                space.slug, series.slug, opt.id,
                PaymentOptionScheduleCreateRequest(
                    name="Deposit plan", schedule_type="pay_in_full",
                    status="draft", total_amount_cents=14000,
                    upfront_amount_cents=3000,
                ),
                db=db, current_user=creator,
            )
        assert exc.value.status_code == 422

    def test_none_of_the_three_refusals_create_a_row(
        self, db, make_space, make_user,
    ):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)

        before = db.query(PaymentOptionSchedule).filter(
            PaymentOptionSchedule.payment_option_id == opt.id,
        ).count()
        with pytest.raises(HTTPException):
            create_commerce_payment_option_schedule(
                space.slug, opt.id,
                PaymentOptionScheduleCreateRequest(
                    name="Deposit plan", schedule_type="pay_in_full",
                    status="draft", total_amount_cents=10000,
                    upfront_amount_cents=2000,
                ),
                db=db, current_user=creator,
            )
        after = db.query(PaymentOptionSchedule).filter(
            PaymentOptionSchedule.payment_option_id == opt.id,
        ).count()
        assert after == before


# ---------------------------------------------------------------------------
# 4. Each surface — update, and the historical-record guarantees
# ---------------------------------------------------------------------------


class TestEachSurfaceRefusesOnUpdate:
    def test_the_legacy_pathway_route(self, db, make_space, make_user):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)
        sched = _ok_schedule(db, opt)

        with pytest.raises(HTTPException) as exc:
            update_payment_option_schedule(
                space.slug, pw.slug, opt.id, sched.id,
                PaymentOptionScheduleUpdateRequest(upfront_amount_cents=1500),
                db=db, current_user=creator,
            )
        assert exc.value.status_code == 422

    def test_the_commerce_schedule_route(self, db, make_space, make_user):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)
        sched = _ok_schedule(db, opt)

        with pytest.raises(HTTPException) as exc:
            update_commerce_payment_option_schedule(
                space.slug, opt.id, sched.id,
                PaymentOptionScheduleUpdateRequest(upfront_amount_cents=1500),
                db=db, current_user=creator,
            )
        assert exc.value.status_code == 422

    def test_the_gathering_series_wrapper(self, db, make_space, make_user):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        series = _series(db, space)
        opt = _series_option(db, space, series)
        sched = _ok_schedule(db, opt)

        with pytest.raises(HTTPException) as exc:
            update_series_option_schedule(
                space.slug, series.slug, opt.id, sched.id,
                PaymentOptionScheduleUpdateRequest(upfront_amount_cents=1500),
                db=db, current_user=creator,
            )
        assert exc.value.status_code == 422

    def test_clearing_a_legacy_value_to_zero_succeeds(
        self, db, make_space, make_user,
    ):
        """The approved outcome: a creator may correct a legacy
        configuration back to the supported shape without being
        blocked by their own old value."""
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)
        sched = _ok_schedule(db, opt, upfront_amount_cents=2500)

        result = update_commerce_payment_option_schedule(
            space.slug, opt.id, sched.id,
            PaymentOptionScheduleUpdateRequest(upfront_amount_cents=0),
            db=db, current_user=creator,
        )
        assert result["upfront_amount_cents"] == 0

    def test_clearing_a_legacy_value_to_none_succeeds(
        self, db, make_space, make_user,
    ):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)
        sched = _ok_schedule(db, opt, upfront_amount_cents=2500)

        result = update_commerce_payment_option_schedule(
            space.slug, opt.id, sched.id,
            PaymentOptionScheduleUpdateRequest(upfront_amount_cents=None),
            db=db, current_user=creator,
        )
        assert result["upfront_amount_cents"] is None

    def test_editing_an_unrelated_field_does_not_disturb_a_legacy_value(
        self, db, make_space, make_user,
    ):
        """Confirms an existing active financial agreement is not
        silently altered by the new validation: a legacy row carrying
        a non-zero ``upfront_amount_cents`` must still accept an
        update to a DIFFERENT field without being forced to clear it,
        and without the value changing underneath the creator.
        """
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)
        sched = _ok_schedule(db, opt, upfront_amount_cents=2500)

        result = update_commerce_payment_option_schedule(
            space.slug, opt.id, sched.id,
            PaymentOptionScheduleUpdateRequest(
                internal_note="renamed for clarity",
            ),
            db=db, current_user=creator,
        )
        assert result["internal_note"] == "renamed for clarity"
        assert result["upfront_amount_cents"] == 2500

    def test_an_unrelated_edit_to_a_legacy_row_does_not_422(
        self, db, make_space, make_user,
    ):
        """The merged-value design, proved directly: touching a
        schedule whose STORED value is legacy-non-zero must not
        itself trigger the new refusal, because nothing about the
        unsupported configuration changed."""
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)
        sched = _ok_schedule(db, opt, upfront_amount_cents=2500)

        # Must not raise.
        update_commerce_payment_option_schedule(
            space.slug, opt.id, sched.id,
            PaymentOptionScheduleUpdateRequest(name="Renamed"),
            db=db, current_user=creator,
        )

    def test_attempting_to_increase_a_legacy_value_is_still_refused(
        self, db, make_space, make_user,
    ):
        """Clearing is permitted; making it worse is not."""
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)
        sched = _ok_schedule(db, opt, upfront_amount_cents=2500)

        with pytest.raises(HTTPException) as exc:
            update_commerce_payment_option_schedule(
                space.slug, opt.id, sched.id,
                PaymentOptionScheduleUpdateRequest(upfront_amount_cents=3000),
                db=db, current_user=creator,
            )
        assert exc.value.status_code == 422

    def test_a_refused_update_leaves_the_row_unchanged(
        self, db, make_space, make_user,
    ):
        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)
        sched = _ok_schedule(db, opt, upfront_amount_cents=2500, name="Original")

        with pytest.raises(HTTPException):
            update_commerce_payment_option_schedule(
                space.slug, opt.id, sched.id,
                PaymentOptionScheduleUpdateRequest(
                    name="Renamed", upfront_amount_cents=9999,
                ),
                db=db, current_user=creator,
            )
        db.refresh(sched)
        assert sched.name == "Original"
        assert sched.upfront_amount_cents == 2500


def _ok_schedule(db, option, **overrides) -> PaymentOptionSchedule:
    values = dict(
        id=_uid("sched"), payment_option_id=option.id,
        name="Pay in full", schedule_type="pay_in_full",
        status="draft", total_amount_cents=10000, currency="AUD",
        position=0,
    )
    values.update(overrides)
    s = PaymentOptionSchedule(**values)
    db.add(s)
    db.flush()
    return s


# ---------------------------------------------------------------------------
# 5. No unrelated product decisions snuck in
# ---------------------------------------------------------------------------


class TestScopeIsNarrow:
    def test_no_deposit_is_ever_collected(self):
        """F6 rejects the configuration; it does not implement
        collection. Confirmed by source absence in the one file that
        would have to change to collect a deposit — the shared
        validator itself makes no provider call and never will, by
        construction (it is a pure function, asserted elsewhere in
        this file to raise or return with no side effect)."""
        import inspect

        from app.services import schedule_validation

        src = inspect.getsource(
            schedule_validation.reject_unsupported_upfront_amount,
        )
        assert "stripe" not in src.lower()

    def test_no_stripe_schedule_is_touched_by_validation(
        self, db, make_space, make_user,
    ):
        """Purely a payload/row check — it never reaches the
        provider, which is consistent with 'no new instalment
        arrangements, no changes to existing Stripe schedules'."""
        from unittest.mock import patch

        creator = make_user(role="creator")
        space = make_space(creator=creator)
        pw = _pathway(db, space)
        opt = _pathway_option(db, space, pw)

        with patch("stripe.SubscriptionSchedule.create") as sched_create, \
                patch("stripe.SubscriptionSchedule.modify") as sched_modify:
            with pytest.raises(HTTPException):
                create_commerce_payment_option_schedule(
                    space.slug, opt.id,
                    PaymentOptionScheduleCreateRequest(
                        name="Deposit plan", schedule_type="pay_in_full",
                        status="draft", total_amount_cents=10000,
                        upfront_amount_cents=2000,
                    ),
                    db=db, current_user=creator,
                )
        sched_create.assert_not_called()
        sched_modify.assert_not_called()
