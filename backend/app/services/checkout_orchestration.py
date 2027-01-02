"""Shared checkout orchestration.

Consolidates the plumbing every checkout endpoint needs:

  * PaymentOption + Schedule resolution and validation.
  * Fee-context resolution (platform fee bps / plan id /
    subscription id / platform-owned flag).
  * Stripe Checkout Session + PaymentTransaction creation as a
    single atomic write (no DB writes before Stripe, so a Stripe
    failure has nothing to undo).
  * Free-purchase short-circuit: bypass Stripe entirely, apply
    the option's grants through the hardened fulfilment service,
    and commit a ``succeeded`` / ``applied`` transaction atomically.
  * Pre-checkout safety: refuse to take payment when the
    fulfilment layer already knows it cannot apply the bundle
    (e.g. Gathering-grant options; options carrying Series-style
    fields the current grant model can't represent).

Used by:

  * ``POST /api/checkout`` — the unified, kind-agnostic entry
    point (B4B).
  * ``POST /api/checkout/pathway`` — legacy compat wrapper.
  * ``POST /api/checkout/gathering-series`` — legacy compat wrapper.

Legacy wrappers layer their kind-specific extra validation on
top (e.g. Pathway existence + status; Series existence + status;
single-experience duplicate-purchase guards). Everything below
those extras is shared.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

import stripe
from fastapi import HTTPException
from sqlalchemy import or_, text
from sqlalchemy.orm import Session

from app.services import platform_fee as _platform_fee
from app.core.config import settings
from app.models.access_pass import AccessPass, AccessPassStatus
from app.models.creator_billing import (
    CreatorPlan,
    CreatorSubscription,
    CreatorSubscriptionStatus,
)
from app.models.payment import (
    PaymentFulfilmentStatus,
    PaymentProvider,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentTransactionType,
    PayoutStatus,
)
from app.models.payment_option import PaymentOption
from app.models.payment_option_grant import (
    GRANT_KIND_EVENT_SERIES,
    GRANT_KIND_GATHERING,
)
from app.models.payment_option_schedule import PaymentOptionSchedule
from app.models.platform import EntitlementStatus, PathwayEntitlement, Space
from app.models.user import User
from app.services.discount_stripe_sessions import build_session_params
from app.services.connect_payout_model import (
    resolve_for_free_purchase,
    resolve_payout_model,
)
from app.services.purchase_fulfilment import (
    FulfilmentResult,
    apply_intent,
    option_grant_readiness,
    resolve_intent_for_option,
    serialise_intent,
    validate_intent,
)
from app.services import business_events


logger = logging.getLogger(__name__)

if TYPE_CHECKING:  # pragma: no cover
    from app.services.discount_pricing import AppliedDiscount


# ---------------------------------------------------------------------------
# Fee resolution — creator plan → transaction fee rate
# ---------------------------------------------------------------------------


class NoActiveCreatorPlanError(Exception):
    """A creator-owned Space has no active/trialing CreatorSubscription.

    Every paid checkout entry point catches this and returns HTTP 409
    with the copy 'Fresh Collective commercial terms have not been
    configured for this Collective. Paid checkout is unavailable until
    an admin assigns a Creator Plan.' See
    ``docs/permissions-matrix.md`` / audit log for the rationale
    behind failing loud rather than silently falling back to a
    default fee.

    Raised by :func:`_resolve_fee_bps_for_creator` when
    ``settings.creator_plan_guard_enabled`` is True. While the flag
    remains False, the same missing-plan condition falls back to
    ``fee_bps=0`` and emits a WARNING log line — grace mode retained
    through the deploy window that adds this feature so Fresh
    Collective founders can be assigned an explicit Founding Creator
    subscription before the guard is enforced.
    """

    def __init__(self, creator_id: str) -> None:
        super().__init__(
            f"No active/trialing CreatorSubscription for creator {creator_id}."
        )
        self.creator_id = creator_id


@dataclass(frozen=True)
class FeeContext:
    fee_bps: int
    creator_plan_id: str | None
    creator_subscription_id: str | None
    is_platform_owned: bool
    creator_id: str | None
    # Whether the resolved plan's ``PlanCapability.paid_offers_enabled``
    # is True. Platform-owned Spaces are always True (Fresh Collective
    # sells directly). Under grace mode (guard flag off, creator has no
    # plan), True — preserves legacy behaviour until the guard flips.
    # Consumed by :class:`PlanForbidsPaidOffersError` at every paid
    # checkout entry point.
    permits_paid_offers: bool = True


class PlanForbidsPaidOffersError(Exception):
    """The Space's creator has an active plan but its
    :attr:`PlanCapability.paid_offers_enabled` is False (Community).

    Distinct from :class:`NoActiveCreatorPlanError` — a Community
    creator has clearly stated commercial terms (0% fee, no paid
    offers). Every paid checkout entry point translates this to
    HTTP 403 with a plan-specific message.
    """

    def __init__(self, creator_id: str, plan_slug: str) -> None:
        super().__init__(
            f"Creator {creator_id}'s plan '{plan_slug}' does not permit paid offers."
        )
        self.creator_id = creator_id
        self.plan_slug = plan_slug


def resolve_fee_context(space: Space, db: Session) -> FeeContext:
    """Return the fee context for a purchase against ``space``.

    Platform-owned spaces (creator_id IS NULL = Fresh Collective
    owns the space) pay zero platform fee and require no payout —
    the money stays directly with FC.

    Raises :class:`NoActiveCreatorPlanError` when the flag
    ``creator_plan_guard_enabled`` is on AND the Space's creator has
    no active/trialing CreatorSubscription. Grace mode (flag off)
    returns ``fee_bps=0`` with a WARNING log.
    """
    from app.creator.plan_config import get_plan_capability
    if space.creator_id is None:
        return FeeContext(
            fee_bps=0,
            creator_plan_id=None,
            creator_subscription_id=None,
            is_platform_owned=True,
            creator_id=None,
            permits_paid_offers=True,
        )
    fee_bps, plan_id, sub_id = _resolve_fee_bps_for_creator(space.creator_id, db)
    permits = True
    if plan_id is not None:
        plan_row = db.query(CreatorPlan).filter(CreatorPlan.id == plan_id).first()
        capability = get_plan_capability(plan_row.slug) if plan_row else None
        # If capability lookup fails (unrecognised slug), fail closed:
        # the plan row exists but no PlanCapability record means every
        # guard would silently permit. RECOGNISED_PLAN_SLUGS on the
        # admin-CRUD side prevents this at creation time; this is a
        # defence-in-depth read-side check.
        permits = capability.paid_offers_enabled if capability else False
    return FeeContext(
        fee_bps=fee_bps,
        creator_plan_id=plan_id,
        creator_subscription_id=sub_id,
        is_platform_owned=False,
        creator_id=space.creator_id,
        permits_paid_offers=permits,
    )


#: The two refusals every paid door gives when the Collective's own
#: commercial terms are not in place. Named once because the exact
#: wording was duplicated at three call sites byte-for-byte, and a
#: fourth was about to be added for standalone Gathering tickets.
NO_ACTIVE_CREATOR_PLAN_DETAIL = (
    "Fresh Collective commercial terms have not been configured for "
    "this Collective. Paid checkout is unavailable until an admin "
    "assigns a Creator Plan."
)
PLAN_FORBIDS_PAID_OFFERS_DETAIL = (
    "This Collective's Fresh Collective plan does not include paid "
    "offers. The creator's plan must be upgraded to Creator or higher "
    "to enable commercial checkout."
)


def resolve_fee_context_or_raise_http(space: Space, db: Session) -> FeeContext:
    """The creator-plan gate, as the HTTP refusals every paid door uses.

    ``resolve_fee_context`` is the rule; this is the one mapping of that
    rule onto status codes. Added because the standalone Gathering
    ticket endpoint had *neither* half of it: it called the legacy
    ``_resolve_fee_bps`` shim, so ``NoActiveCreatorPlanError`` escaped
    unhandled as a 500 and ``permits_paid_offers`` was never consulted
    at all. A creator with no plan got an opaque "please try again" the
    buyer could retry forever, and a Community creator — whose plan
    forbids commercial use — sold tickets.

    Fee and payout behaviour is unchanged by using this: for a
    creator-owned Space ``resolve_fee_context`` returns the triple from
    the very same ``_resolve_fee_bps_for_creator`` the shim called, and
    for a platform-owned Space both answer ``(0, None, None)``. The
    only additions are ``permits_paid_offers`` and
    ``is_platform_owned``, both read-only.
    """
    try:
        fee_context = resolve_fee_context(space, db)
    except NoActiveCreatorPlanError as exc:
        raise HTTPException(
            status_code=409, detail=NO_ACTIVE_CREATOR_PLAN_DETAIL,
        ) from exc
    if not fee_context.permits_paid_offers:
        raise HTTPException(
            status_code=403, detail=PLAN_FORBIDS_PAID_OFFERS_DETAIL,
        )
    return fee_context


def try_resolve_fee_context(space: Space, db: Session) -> FeeContext | None:
    """Display-safe variant of :func:`resolve_fee_context`.

    Returns ``None`` when the Space's creator has no active plan and
    the guard is enabled — for UI billing surfaces that must render a
    truthful 'not configured' state without 500-ing. Every checkout
    entry point uses :func:`resolve_fee_context` directly instead so
    the missing-plan signal fails loud.
    """
    try:
        return resolve_fee_context(space, db)
    except NoActiveCreatorPlanError:
        return None


def _resolve_fee_bps_for_creator(
    creator_id: str, db: Session,
) -> tuple[int, str | None, str | None]:
    """Return ``(fee_bps, creator_plan_id, creator_subscription_id)``
    for the creator's active/trialing plan.

    * Active/trialing CreatorSubscription exists → its plan's fee.
    * No active/trialing subscription AND guard flag ON →
      :class:`NoActiveCreatorPlanError`.
    * No active/trialing subscription AND guard flag OFF → return
      ``(0, None, None)`` with a WARNING log (grace mode; see the
      exception docstring for the rollout rationale).

    The historical "cheapest active plan" and hardcoded 800-bps
    fallbacks were deliberately removed on 2026-09-15 — either was
    a silent misconfiguration hazard for external creators.
    """
    sub = (
        db.query(CreatorSubscription)
        .filter(
            CreatorSubscription.user_id == creator_id,
            # ``past_due`` is included so member checkout keeps
            # succeeding at the creator's snapshotted fee during the
            # 7-day Fresh Collective grace window. When the grace-
            # expiry cron flips ``past_due → unpaid``, the row falls
            # out of this filter naturally and paid checkout 409s
            # again — grace duration is enforced at the DB status
            # transition, not here. See the 2026-09-17 grace-
            # lifecycle audit for the full rationale.
            CreatorSubscription.status.in_([
                CreatorSubscriptionStatus.active,
                CreatorSubscriptionStatus.trialing,
                CreatorSubscriptionStatus.past_due,
            ]),
        )
        .order_by(CreatorSubscription.created_at.desc())
        .first()
    )
    if sub is None:
        if settings.creator_plan_guard_enabled:
            raise NoActiveCreatorPlanError(creator_id)
        logger.warning(
            "creator_plan_guard_disabled: creator %s has no active "
            "subscription; falling back to fee_bps=0. Flip "
            "CREATOR_PLAN_GUARD_ENABLED=true once every commercially "
            "active creator has an explicit CreatorSubscription.",
            creator_id,
        )
        return 0, None, None
    plan = (
        db.query(CreatorPlan)
        .filter(CreatorPlan.id == sub.creator_plan_id)
        .first()
    )
    if plan is None:
        # Data integrity — sub.creator_plan_id points at a row that
        # doesn't exist (should be impossible under the FK, but a
        # historical hard-delete could produce this). Fail loud when
        # the guard is on; log-and-fall-back when it's off, matching
        # the missing-subscription branch above.
        if settings.creator_plan_guard_enabled:
            raise NoActiveCreatorPlanError(creator_id)
        logger.error(
            "creator_plan_guard_disabled: creator %s active subscription "
            "%s points at deleted CreatorPlan %s; falling back to "
            "fee_bps=0.",
            creator_id, sub.id, sub.creator_plan_id,
        )
        return 0, None, sub.id
    return plan.transaction_fee_basis_points, plan.id, sub.id


# ---------------------------------------------------------------------------
# Option + Schedule resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedOption:
    """Result of validating a checkout request's option +
    schedule + price."""

    payment_option: PaymentOption
    payment_schedule: PaymentOptionSchedule
    price_cents: int
    currency: str
    space: Space


def resolve_option_and_schedule(
    db: Session, *,
    payment_option_id: str,
    payment_option_schedule_id: str,
) -> ResolvedOption:
    """Look up + validate the Option and Schedule referenced by a
    checkout request. Raises HTTPException with the right code
    for every failure mode.

    * Option must exist and be ``status='published'``.
    * Schedule must exist and belong to the Option.
    * Schedule must be ``status='published'``.
    * Schedule type must be ``pay_in_full`` — this endpoint
      does not yet handle recurring/manual (503 for recurring;
      400 otherwise).
    * Price must be present. Zero prices are allowed (free
      option; caller detects and short-circuits Stripe).
    """
    payment_option: PaymentOption | None = (
        db.query(PaymentOption)
        .filter(PaymentOption.id == payment_option_id)
        .first()
    )
    if payment_option is None:
        raise HTTPException(
            status_code=404, detail="Payment option not found.",
        )
    option_status = (
        payment_option.status.value
        if hasattr(payment_option.status, "value")
        else str(payment_option.status)
    )
    if option_status != "published":
        raise HTTPException(
            status_code=400,
            detail=(
                f"Payment option is not available for purchase "
                f"(status: {option_status})."
            ),
        )

    payment_schedule: PaymentOptionSchedule | None = (
        db.query(PaymentOptionSchedule)
        .filter(
            PaymentOptionSchedule.id == payment_option_schedule_id,
            PaymentOptionSchedule.payment_option_id == payment_option.id,
        )
        .first()
    )
    if payment_schedule is None:
        raise HTTPException(
            status_code=404,
            detail="Payment schedule not found or not available for this option.",
        )
    if payment_schedule.status != "published":
        raise HTTPException(
            status_code=400,
            detail=(
                f"Payment schedule is not available for purchase "
                f"(status: {payment_schedule.status})."
            ),
        )
    if payment_schedule.schedule_type == "recurring_installments":
        raise HTTPException(
            status_code=503,
            detail=(
                "Recurring instalment payment plans are not yet available "
                "for checkout. Please choose 'Pay in full' or contact support."
            ),
        )
    if payment_schedule.schedule_type != "pay_in_full":
        raise HTTPException(
            status_code=400,
            detail=(
                f"Payment schedule type {payment_schedule.schedule_type!r} "
                f"is not supported by this endpoint. Only 'pay_in_full' "
                f"schedules can be checked out here."
            ),
        )

    # Pay-in-full schedules take the price from
    # ``schedule.total_amount_cents``. A price of zero is legitimate
    # (free option) — the caller distinguishes and skips Stripe.
    price_cents = (
        payment_schedule.total_amount_cents
        if payment_schedule.total_amount_cents is not None else 0
    )
    if price_cents < 0:
        raise HTTPException(
            status_code=400, detail="Payment schedule has an invalid price.",
        )

    space = db.query(Space).filter(Space.id == payment_option.space_id).first()
    if not space:
        raise HTTPException(status_code=404, detail="Collective not found.")

    currency = (
        payment_schedule.currency
        or payment_option.currency
        or "AUD"
    ).upper()

    return ResolvedOption(
        payment_option=payment_option,
        payment_schedule=payment_schedule,
        price_cents=price_cents,
        currency=currency,
        space=space,
    )


# ---------------------------------------------------------------------------
# Pre-checkout fulfilment safety
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SameOptionHold:
    """An existing purchase of this Option that bars buying it again.

    ``rule`` names which of Rules A-D matched — ``pass``,
    ``entitlement`` or ``plan`` — and ``detail`` is the member-facing
    409 message, verbatim. ``plan_id`` is set only for Rule D.
    """

    rule: str
    detail: str
    plan_id: str | None = None


def find_same_option_hold(
    db: Session, *,
    user: User,
    payment_option: PaymentOption,
    now: datetime,
) -> "SameOptionHold | None":
    """Why a repurchase of this Option would be refused, or ``None``.

    Extracted from :func:`check_same_option_not_active` so the member
    surface can ask the same question the till asks, rather than
    keeping a second opinion about it. The rules, their order and
    their wording are unchanged; the only difference is that this
    returns the verdict instead of raising it.

    Stage 4B.1 reads it to decide whether to keep offering checkout:
    a button the till would refuse with a 409 is a button that should
    not be there. Deciding it here rather than in the browser is what
    keeps legitimate repurchase working — a completed, cancelled,
    failed or suspended plan is absent from Rule D on purpose, so it
    does not block, and nothing in the UI invents a restriction the
    backend does not have.
    """

    # Rule A — AccessPass table: covers every Series-including
    # option (Series-only, Series+bundled Pathway, multi-Series,
    # legacy Series-attached term_pass). Also covers legacy
    # pathway-attached term_pass options whose AccessPass carries
    # ``payment_option_id``.
    active_pass = (
        db.query(AccessPass.id)
        .filter(
            AccessPass.user_id == user.id,
            AccessPass.payment_option_id == payment_option.id,
            AccessPass.status == AccessPassStatus.active,
            or_(
                AccessPass.valid_until.is_(None),
                AccessPass.valid_until > now,
            ),
        )
        .first()
    )
    if active_pass is not None:
        return SameOptionHold(
            rule="pass",
            detail=(
                "You already hold an active pass from this Payment "
                "Option. If you need to change your plan, contact "
                "support."
            ),
        )

    # Rule B — Paid path: join via provider_checkout_session_id.
    # Covers Pathway-only and multi-Pathway options paid through
    # Stripe (unified or legacy pathway wrapper). Skipped for
    # options whose only historic purchase by this user was free
    # (no session id).
    ent_via_session = (
        db.query(PathwayEntitlement.id)
        .join(
            PaymentTransaction,
            PaymentTransaction.provider_checkout_session_id
            == PathwayEntitlement.stripe_checkout_session_id,
        )
        .filter(
            PathwayEntitlement.user_id == user.id,
            PathwayEntitlement.status == EntitlementStatus.active,
            or_(
                PathwayEntitlement.ends_at.is_(None),
                PathwayEntitlement.ends_at > now,
            ),
            PaymentTransaction.payer_user_id == user.id,
            PaymentTransaction.payment_option_id == payment_option.id,
            PaymentTransaction.status == PaymentTransactionStatus.succeeded,
            PaymentTransaction.provider_checkout_session_id.isnot(None),
        )
        .first()
    )
    if ent_via_session is not None:
        return SameOptionHold(
            rule="entitlement",
            detail=(
                "You already have active access from this Payment "
                "Option. If you need to change your plan, contact "
                "support."
            ),
        )

    # Rule C — Free single-Pathway path: join via the ledger's
    # singular entitlement pointer, which the applier populates
    # only when exactly one entitlement was produced.
    ent_via_singular_ptr = (
        db.query(PathwayEntitlement.id)
        .join(
            PaymentTransaction,
            PaymentTransaction.entitlement_id == PathwayEntitlement.id,
        )
        .filter(
            PathwayEntitlement.user_id == user.id,
            PathwayEntitlement.status == EntitlementStatus.active,
            or_(
                PathwayEntitlement.ends_at.is_(None),
                PathwayEntitlement.ends_at > now,
            ),
            PaymentTransaction.payer_user_id == user.id,
            PaymentTransaction.payment_option_id == payment_option.id,
            PaymentTransaction.status == PaymentTransactionStatus.succeeded,
        )
        .first()
    )
    if ent_via_singular_ptr is not None:
        return SameOptionHold(
            rule="entitlement",
            detail=(
                "You already have active access from this Payment "
                "Option. If you need to change your plan, contact "
                "support."
            ),
        )

    # Rule D — active finite-plan agreement. Blocks a second start
    # of the same Payment Option while the previous plan is still
    # "active-ish" (pending_setup / active / payment_problem). Does
    # NOT block completed / cancelled / failed plans, so a legitimate
    # future-term repurchase or retry after abandonment is allowed.
    # Applies to BOTH pay-in-full and finite-plan checkout callers so
    # a member on an active $20/week × 10 plan cannot separately buy
    # the $200 once schedule of the same option.
    active_plan = db.execute(
        text(
            "SELECT id FROM purchase_plans "
            "WHERE member_user_id = :uid "
            "AND payment_option_id = :oid "
            "AND status IN ('pending_setup', 'active', 'payment_problem') "
            "LIMIT 1"
        ),
        {"uid": user.id, "oid": payment_option.id},
    ).first()
    if active_plan is not None:
        return SameOptionHold(
            rule="plan",
            plan_id=active_plan[0],
            detail=(
                "You already have a payment plan in progress for this "
                "Payment Option. Contact support if you need to change it."
            ),
        )
    return None


def check_same_option_not_active(
    db: Session, *,
    user: User,
    payment_option: PaymentOption,
    now: datetime,
) -> None:
    """Refuse to charge the same buyer for a PaymentOption they
    already actively hold.

    Scope of the guard (deliberately narrow — same option only)
    -----------------------------------------------------------
    Blocks: repurchase of the **exact same** PaymentOption while
    at least one grant it produced is still actively providing
    access.

    Does NOT block:

    * Different-option purchases from the same buyer (e.g. an
      Awaken holder upgrading to Empower). Bundle-aware upgrade
      policy is not in scope for B4B.
    * Repurchase after every access grant produced by the previous
      purchase has expired (``valid_until`` / ``ends_at`` in the
      past) or been revoked / cancelled — the buyer no longer
      "actively holds" the option, so a fresh purchase is
      legitimate.
    * Repurchase after a prior transaction ended in ``failed`` /
      ``cancelled`` / stayed ``pending`` and was cleaned up — no
      access rows were ever written, so nothing here matches.
    * Repurchase against a ``blocked`` fulfilment (payment
      succeeded but the shared fulfilment service refused to
      write). No AccessPass / PathwayEntitlement rows exist for a
      blocked fulfilment, so the guard is silent — recovery flows
      (webhook replay after data fix) don't need to defeat it.

    Reliability by option shape
    ---------------------------
    * Any option with a Series grant → **reliable**.
      ``AccessPass.payment_option_id`` is populated by the shared
      fulfilment service on every Series-grant materialisation,
      so Rule A catches it.
    * Any option purchased via paid checkout (unified or legacy
      wrapper) → **reliable**. The resulting
      ``PathwayEntitlement.stripe_checkout_session_id`` matches
      the ledger row's ``provider_checkout_session_id``, giving
      Rule B a reliable join back to the option id.
    * Single-Pathway option purchased free via unified endpoint
      → **reliable**. ``PaymentTransaction.entitlement_id`` is
      populated by ``_link_singular_entitlement`` when exactly
      one entitlement was produced, so Rule C catches it.
    * Multi-Pathway option purchased **free** via unified endpoint
      → **not caught**. No Stripe session id (free path) and
      ``txn.entitlement_id`` stays null when >1 entitlements are
      produced. Duplicate free multi-Pathway purchases will
      succeed — no charge, but they will produce duplicate
      no-op entitlement writes (the entitlement applier is
      idempotent, so the second call re-activates the existing
      row rather than creating a second). Low priority: no
      double-charge risk on the free path.

    Raises HTTPException(409) with a member-facing message when
    the guard fires.
    """
    hold = find_same_option_hold(
        db, user=user, payment_option=payment_option, now=now,
    )
    if hold is not None:
        raise HTTPException(status_code=409, detail=hold.detail)


def check_not_banned_or_raise(
    db: Session, *, user: User, space: Space,
) -> None:
    """Rule F — a banned person buys nothing from this Collective.

    The sibling of Rule E, and deliberately a separate guard rather than
    a widening of it, because the two refuse different sets and for
    different reasons:

    * **Rule E** refuses a purchase whose *delivery* needs membership.
      An ordinarily-removed person is still welcome to buy a
      ``one_time`` Pathway, an Offering or a Gathering ticket, because
      none of that access reads membership — so Rule E leaves those
      alone on purpose.
    * **Rule F** refuses *everything*, including exactly those. A ban is
      not "you cannot be a member"; it is "you may not transact with
      this Collective". Folding it into Rule E would either let bans
      through the Offerings door or punish an ordinary removal with a
      blanket block.

    Called from every acquisition entrance — the three PaymentOption
    orchestrators, the Offerings acquirability check (free and paid),
    the standalone Gathering ticket hold, and the legacy single-Pathway
    checkout. Free acquisitions included: a ban that stopped payments
    but not free downloads would not be a ban.

    **402**, like Rule E, and for the same reason: this is a purchase
    that must not happen, and the member-facing answer points at the
    creator without disclosing a moderation decision.
    """
    from app.services import membership_removal

    if not membership_removal.is_banned(
        db, user_id=user.id, space_id=space.id,
    ):
        return
    logger.info(
        "checkout rule F: refused — user=%s is blocked from space=%s",
        user.id, space.id,
    )
    raise HTTPException(
        status_code=402,
        detail=(
            "You are not able to make purchases from this collective. "
            "Please contact the collective's creator."
        ),
    )


def membership_undeliverable_reason(
    db: Session, *,
    user_id: str,
    space_id: str,
    payment_option: PaymentOption | None,
) -> str | None:
    """Why this purchase could not be delivered to this buyer, or
    ``None`` when it can.

    Reports rather than raises, because it is asked at two different
    moments that need different responses:

    * **before payment** — :func:`check_membership_deliverable_or_raise`
      turns a reason into a 402 and no money moves;
    * **before fulfilment** — the ``checkout.session.completed`` and
      finite-plan invoice handlers turn a reason into
      ``fulfilment_status='blocked'``, because by then the money HAS
      moved and refusing to write grants is all that is left to do
      safely.

    One function for both so the two moments cannot disagree. A buyer
    who passed the first check and fails the second has had their
    eligibility changed mid-checkout — a creator banning them while
    they were inside Stripe — which is the only way to reach the second
    refusal.
    """
    space = db.query(Space).filter(Space.id == space_id).first()
    if space is None:
        return None
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        return None

    blocked = _membership_readmission_block(db, user=user, space=space)
    if blocked is None:
        return None
    if payment_option is None:
        return None
    if not _purchase_needs_membership(
        db, payment_option=payment_option, space=space,
    ):
        return None
    return blocked


def check_membership_deliverable_or_raise(
    db: Session, *,
    user: User,
    payment_option: PaymentOption,
    space: Space,
) -> None:
    """Rule E — refuse to charge for access membership would have to
    carry, when this buyer cannot be given membership.

    The gap this closes
    -------------------

    Nothing else in checkout consults membership status. Rules A–D are
    about duplicate purchases and in-flight plans, so a member a creator
    had removed could complete Stripe Checkout and only then be refused
    the thing they bought: ``membership_grant.ensure_membership_for_purchase``
    declines to restore a membership that was ended by somebody else,
    which is the moderation protection removal provenance exists for.
    Most purchases survive that refusal untouched — an Offering, a
    ``one_time`` Pathway entitlement, a standalone Gathering ticket all
    deliver without membership. Two do not, and this refuses those two
    **before** any money moves.

    What it refuses, and only this
    ------------------------------

    1. **Membership itself.** A joining Option on a Collective whose
       ``join_policy`` is ``purchase_required``: membership *is* the
       product, so a buyer who cannot be readmitted is buying nothing.

    2. **A Pathway that is included with the offer.**
       ``access_type='included_with_offer'`` is the one access type
       whose gate reads an active membership alongside the unlock (see
       ``spaces.routes._check_pathway_access``), so without membership
       the Pathway stays shut however much was paid.

    Everything else is left alone deliberately. A creator-removed person
    buying a ``one_time`` Pathway, an Offering or a Gathering ticket
    gets exactly what they paid for — their access does not read
    membership — and refusing those would be inventing a punishment the
    product never had.

    Who is refused
    --------------

    Only somebody whose membership row blocks readmission:
    ``removed`` with a ``removal_kind`` that is not ``voluntary``
    (a creator's removal, an admin's revocation, or a historical removal
    whose provenance was never recorded), or ``paused``. A person with
    no row at all, an active membership, or a voluntary departure is not
    refused — the first two need no readmission and the third is
    restored by the purchase itself.

    **402, not 403.** This is a payment that must not be taken, and the
    member-facing answer is "this cannot be bought right now", with the
    creator as the route onward. It deliberately does not say they were
    removed: a checkout error is not the place to disclose a moderation
    decision.

    Creator-authorised readmission clears it with no special case — once
    ``add_or_invite_member`` has reactivated the row the buyer is an
    active member again, and this returns without refusing.
    """
    blocked = membership_undeliverable_reason(
        db, user_id=user.id, space_id=space.id, payment_option=payment_option,
    )
    if blocked is None:
        return

    logger.info(
        "checkout rule E: refused option=%s user=%s space=%s — %s",
        payment_option.id, user.id, space.id, blocked,
    )
    raise HTTPException(
        status_code=402,
        detail=(
            "This purchase needs an active membership of this collective, "
            "and your membership is not active. Please contact the "
            "collective's creator before buying."
        ),
    )


def _membership_readmission_block(
    db: Session, *, user: User, space: Space,
) -> str | None:
    """Why membership could not be granted to this buyer, or ``None``.

    Mirrors ``membership_grant.ensure_membership_for_purchase`` rather
    than reimplementing its judgement: the same ``may_rejoin``
    predicate, so the guard and the fulfilment path cannot disagree
    about who may be let in. A Collective that manages its own
    membership (``auto_grant_role``) is not this guard's business, for
    the same reason the grant service skips it.
    """
    from app.models.platform import SpaceMembership, SpaceMembershipStatus
    from app.services import membership_grant

    if space.auto_grant_role is not None:
        return None

    row = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.user_id == user.id,
            SpaceMembership.space_id == space.id,
        )
        .first()
    )
    if row is None:
        return None

    status = getattr(row.status, "value", row.status)
    if status == SpaceMembershipStatus.active.value:
        return None
    if status == SpaceMembershipStatus.removed.value:
        # ``readmission_allowed`` rather than ``may_rejoin`` directly,
        # so this guard keeps mirroring fulfilment: a live creator
        # invitation readmits a historically removed buyer at both,
        # and a block refuses at both.
        if membership_grant.readmission_allowed(
            db, row, user=user, space=space,
        ):
            return None
        # Reported the same way ``membership_grant`` reports it, so an
        # operator reading a blocked-fulfilment log and one reading a
        # skipped-membership log see the same vocabulary. A block is
        # named as a block: it is the one of these a creator can lift.
        if row.rejoin_blocked:
            return "rejoin_blocked"
        return f"removal_{row.removal_kind or 'unknown'}"
    # ``paused`` today, anything new tomorrow. The grant service leaves
    # these alone, so a purchase cannot restore them either.
    return f"status_{status}"


def _purchase_needs_membership(
    db: Session, *, payment_option: PaymentOption, space: Space,
) -> bool:
    """Whether delivering this Option depends on active membership."""
    from app.models.platform import Pathway
    from app.models.payment_option_grant import (
        GRANT_KIND_PATHWAY,
        PaymentOptionGrant,
    )
    from app.spaces import join_policy

    # 1. Membership is the product.
    if (
        getattr(payment_option, "is_joining_option", False)
        and not join_policy.allows_free_join(space.join_policy)
    ):
        return True

    # 2. The Option unlocks a Pathway whose gate reads membership.
    #    Both shapes are checked: the grant rows (current) and the
    #    legacy ``grants_pathway_id`` column, because an Option written
    #    before grants existed still fulfils through the legacy
    #    resolver.
    pathway_ids = [
        row[0]
        for row in db.query(PaymentOptionGrant.pathway_id).filter(
            PaymentOptionGrant.payment_option_id == payment_option.id,
            PaymentOptionGrant.grant_kind == GRANT_KIND_PATHWAY,
            PaymentOptionGrant.pathway_id.isnot(None),
        )
    ]
    legacy = getattr(payment_option, "grants_pathway_id", None)
    if legacy:
        pathway_ids.append(legacy)
    if getattr(payment_option, "pathway_id", None):
        pathway_ids.append(payment_option.pathway_id)
    if not pathway_ids:
        return False

    return bool(
        db.query(Pathway.id)
        .filter(
            Pathway.id.in_(pathway_ids),
            Pathway.access_type == "included_with_offer",
        )
        .first()
    )


#: What a member is told when an Option cannot be fulfilled. Named
#: once so the 400 and any surface that explains the refusal say the
#: same thing.
UNFULFILLABLE_GATHERING_GRANT_DETAIL = (
    "This Payment Option grants a Gathering. Standalone "
    "Gathering purchases still flow through the existing "
    "ticket-hold system; PaymentOption-based fulfilment "
    "for Gatherings is not yet available."
)


def unfulfillable_grant_reason(payment_option: PaymentOption) -> str | None:
    """Why the fulfilment layer cannot honour this option, or ``None``.

    **One rule, stated once.** This is the single source of truth for
    "could a purchase of this Option be applied?", and it has two
    readers that must never disagree:

      * :func:`check_option_fulfillable_or_raise` — the authoritative
        checkout guard, which raises;
      * ``spaces.routes._schedule_is_member_checkoutable`` — the
        member-facing flag, which hides.

    They used to be two separate implementations of the same rule, and
    they drifted exactly as you would expect: the finite-plan branch
    consulted its own copy and the pay-in-full branch consulted
    nothing, so an Option granting a Gathering was advertised as
    purchasable and then refused at the till. Both now call this.

    The rule itself: an option carrying any
    ``grant_kind='gathering'`` grant cannot be fulfilled. Standalone
    Gathering PaymentOption fulfilment is not activated, and the
    paid-Gathering ticket-hold flow remains authoritative — see
    ``services/purchase_fulfilment.resolve_intent_from_grants``, which
    refuses the same shape. Charging the member would create a bundle
    we already know we cannot apply.

    We deliberately do NOT block on "grant-ready = False" here.
    Non-grant-ready options (e.g. the pathway-attached term_pass
    EMBODY duplicates) still fulfil correctly through the legacy
    resolver — the dispatcher routes them there automatically.
    Blocking them here would break existing legacy purchases.

    An option with no grants at all is fulfillable, for the same
    reason: the legacy resolver handles Pathway / Series attachments
    without needing grant rows.
    """
    grants = list(getattr(payment_option, "grants", None) or [])
    if any(g.grant_kind == GRANT_KIND_GATHERING for g in grants):
        # Stage 3 — the one rule stays one rule, and the flag moves it
        # rather than adding a second opinion beside it. Both readers
        # above still call this, so the member surface and the till
        # cannot end up on different sides of the gate.
        #
        # Off: unchanged since Stage 0 — hidden, refused, and said so
        # in the creator editor.
        #
        # On: fulfilment can honour it. ``purchase_fulfilment``
        # resolves a ``BookingIntent`` per granted Gathering and the
        # applier confirms the seat held at checkout; the capacity
        # lock, hold expiry and duplicate-booking rules are the
        # ticket flow's own.
        from app.core.config import settings

        if not settings.standalone_gathering_payment_options_enabled:
            return UNFULFILLABLE_GATHERING_GRANT_DETAIL
    return None


def option_is_fulfillable(payment_option: PaymentOption | None) -> bool:
    """Boolean twin of :func:`check_option_fulfillable_or_raise`.

    For surfaces that need to hide a payment method rather than refuse
    a request. ``None`` is **not** fulfillable: a caller that cannot
    produce the option cannot have checked its grants either, and on a
    money surface the safe direction is to show less rather than to
    advertise what the till may refuse.
    """
    if payment_option is None:
        return False
    return unfulfillable_grant_reason(payment_option) is None


def check_option_fulfillable_or_raise(payment_option: PaymentOption) -> None:
    """Refuse to take payment for options the fulfilment layer cannot
    honour. The rule, and the reasoning, live in
    :func:`unfulfillable_grant_reason`."""
    reason = unfulfillable_grant_reason(payment_option)
    if reason is not None:
        raise HTTPException(status_code=400, detail=reason)


# ---------------------------------------------------------------------------
# Stripe session + PaymentTransaction — kind-agnostic
# ---------------------------------------------------------------------------


def _pick_transaction_type(
    payment_option: PaymentOption,
) -> PaymentTransactionType:
    """Choose a ``PaymentTransactionType`` for the ledger row.

    Categorisation only — the source of truth for what was
    granted lives on ``payment_option_grants`` / the AccessPass
    / the PathwayEntitlement rows the webhook writes.

    Prefer grants (grant kinds are the target architecture). Fall
    back to the legacy ``attaches_to_kind`` for options that have
    not yet been backfilled — this preserves pre-B4B behaviour
    for the legacy Gathering-Series wrapper, whose fixtures do
    not create grant rows.
    """
    for g in payment_option.grants:
        if g.grant_kind == GRANT_KIND_EVENT_SERIES:
            return PaymentTransactionType.member_series_pass_purchase
    # Legacy fallback.
    if payment_option.attaches_to_kind == "event_series":
        return PaymentTransactionType.member_series_pass_purchase
    return PaymentTransactionType.member_pathway_purchase


def _build_stripe_line_items(
    *,
    product_name: str, product_description: str,
    currency: str, unit_amount: int,
) -> list[dict]:
    return [{
        "price_data": {
            "currency": currency.lower(),
            "product_data": {
                "name": product_name,
                "description": product_description,
            },
            "unit_amount": unit_amount,
        },
        "quantity": 1,
    }]


def _create_stripe_session_and_txn(
    db: Session, *,
    resolved: ResolvedOption,
    payer: User,
    fee_context: FeeContext,
    metadata: dict[str, str],
    payment_intent_metadata: dict[str, str],
    product_name: str,
    product_description: str,
    success_url: str,
    cancel_url: str,
    txn_transaction_type: PaymentTransactionType,
    txn_pathway_id: str | None,
    now: datetime,
    applied_discount: "AppliedDiscount | None" = None,
    # Supplied when a discount reservation already exists: the txn id it
    # recorded as intended, the Session lifetime it persisted, and the
    # idempotency key it will replay with. All three come from the
    # reservation rather than being minted here, so a recovery replay can
    # reproduce this request exactly.
    txn_id_override: str | None = None,
    session_expires_at: datetime | None = None,
    session_idempotency_key: str | None = None,
    # Called with the exact Session kwargs immediately BEFORE the network
    # call. A reservation persists them here so that a crash between
    # creating the Session and recording its id is still recoverable —
    # without them, a live payment page would look like a reservation
    # that never reached Stripe.
    on_session_params: "Callable[[dict], None] | None" = None,
) -> tuple[PaymentTransaction, "stripe.checkout.Session"]:
    """Create the Stripe Checkout Session and the matching pending
    ``PaymentTransaction`` row in a single atomic write.

    Mirrors the pre-B4B pattern: Session first (no DB writes to
    undo on Stripe failure), then insert the txn with
    ``provider_checkout_session_id`` already populated. The
    partial unique index on that column prevents duplicates.
    """
    txn_id = txn_id_override or str(uuid4())

    # Populate transaction_id in metadata now that we have it,
    # if caller didn't already.
    metadata = {**metadata, "transaction_id": txn_id}
    payment_intent_metadata = {**payment_intent_metadata, "transaction_id": txn_id}

    # Grants snapshot (Phase 1) — MANDATORY for every new pay-in-full
    # checkout. Resolves BEFORE Stripe so a resolver error stops the
    # buyer with a retryable 503 rather than opening a Stripe Session
    # that would later fulfil against live grants (which would recreate
    # the race the snapshot exists to prevent). The NULL → live-resolve
    # branch in the webhook remains only for historical rows created
    # before migration 123.
    try:
        snapshot_resolution = resolve_intent_for_option(
            db,
            payment_option=resolved.payment_option,
            metadata_pathway_id=txn_pathway_id,
            now=now,
        )
    except Exception:
        logger.exception(
            "checkout_orchestration: snapshot resolve raised for option=%s "
            "user=%s — refusing to create Stripe Session.",
            resolved.payment_option.id, payer.id,
        )
        raise HTTPException(
            status_code=503,
            detail=(
                "We couldn't lock in this offer right now. Please try again "
                "in a moment."
            ),
        )
    if snapshot_resolution.fatal_error:
        logger.error(
            "checkout_orchestration: snapshot resolver reported fatal_error "
            "for option=%s user=%s: %s — refusing to create Stripe Session.",
            resolved.payment_option.id, payer.id,
            snapshot_resolution.fatal_error,
        )
        raise HTTPException(
            status_code=503,
            detail=(
                "This offer can't be purchased right now. Please try again "
                "in a moment."
            ),
        )
    snapshot = serialise_intent(snapshot_resolution.intent)

    # ── Stage 3 — seats, before Stripe ────────────────────────────
    #
    # A Payment Option granting standalone Gatherings holds a seat on
    # each of them now, under the Event row lock, using the ticket
    # flow's own capacity rule. Deliberately here rather than at
    # fulfilment: capacity has to be able to *refuse*, and refusing
    # after the member has paid is not a refusal, it is a problem.
    #
    # Inside the caller's transaction, so if Stripe then fails, or the
    # transaction insert below does, the rollback releases every seat
    # taken here. A sold-out Gathering raises before any Stripe object
    # exists at all.
    #
    # No-op unless the Stage 3 flag is on, and unreachable while it is
    # off — ``unfulfillable_grant_reason`` refuses these Options long
    # before checkout gets here.
    from app.services import gathering_tickets as _gathering_tickets

    # Decision 2 — before refusing for capacity, let the existing
    # recovery resolve anything stale. Runs before any write in this
    # function (there are none above it) and with no lock held, which
    # is what keeps the Stripe calls inside it out of a lock.
    _gathering_tickets.sweep_option_seats(
        db, payment_option=resolved.payment_option,
    )

    option_seat_holds = _gathering_tickets.hold_option_seats_or_raise(
        db,
        payment_option=resolved.payment_option,
        buyer=payer,
        hold_ttl_minutes=settings.gathering_checkout_expiry_minutes,
        now=now,
    )

    # What is actually charged. When a discount applies, every downstream
    # figure — the Stripe line item, the ledger's gross, and the platform
    # fee derived from it — comes from this one number, so there is no
    # path by which Stripe and the ledger could disagree about the price.
    charge_cents = (
        applied_discount.amounts.final_cents if applied_discount is not None
        else resolved.price_cents
    )
    if applied_discount is not None and charge_cents <= 0:  # pragma: no cover
        # ``discount_application`` refuses a discount that clears the
        # price, so reaching here means a caller built an AppliedDiscount
        # by another route. Refuse rather than open a zero Stripe Session.
        raise HTTPException(
            status_code=500,
            detail="Discount cleared the price — refusing to charge nothing.",
        )

    # One builder for both the live call and any later replay — two
    # constructions of "the same request" would eventually differ, and a
    # replay that differs is a new charge rather than a recovery.
    session_params = build_session_params(
        currency=resolved.currency,
        unit_amount=charge_cents,
        product_name=product_name,
        product_description=product_description,
        customer_email=payer.email,
        success_url=success_url,
        cancel_url=cancel_url,
        metadata=metadata,
        payment_intent_metadata=payment_intent_metadata,
        expires_at=(
            int(session_expires_at.replace(tzinfo=UTC).timestamp())
            if session_expires_at is not None else None
        ),
    )
    if on_session_params is not None:
        on_session_params(session_params)

    create_kwargs: dict = dict(session_params)
    if session_idempotency_key:
        create_kwargs["idempotency_key"] = session_idempotency_key

    try:
        session = stripe.checkout.Session.create(**create_kwargs)
    except stripe.StripeError as exc:
        logger.error(
            "Stripe session creation failed for option=%s user=%s: %s",
            resolved.payment_option.id, payer.id, exc,
        )
        raise HTTPException(
            status_code=502,
            detail="Failed to create checkout session. Please try again.",
        )

    # Gross is what was charged, not the list price. The platform fee
    # follows from it, so Fresh Collective takes its share of the money
    # that actually moved rather than of a price the member never paid.
    gross = charge_cents
    platform_fee = _platform_fee.platform_fee_cents(
        gross, fee_context.fee_bps,
    )
    net_creator = gross - platform_fee

    # How this purchase's creator share will reach the creator, decided
    # once and frozen onto the row. Nothing downstream re-reads the
    # creator's Connect state: a creator who finishes onboarding while this
    # buyer is at Stripe must not change how this purchase pays out.
    # ``net_creator`` above is deliberately unaffected — it stays
    # ``gross - platform_fee``, and the Connect figure lives in
    # ``transfer_amount_cents``, which a later commit computes.
    payout = resolve_payout_model(
        db,
        creator_user_id=fee_context.creator_id,
        is_platform_owned=fee_context.is_platform_owned,
    )

    txn = PaymentTransaction(
        id=txn_id,
        transaction_type=txn_transaction_type,
        status=PaymentTransactionStatus.pending,
        payment_provider=PaymentProvider.stripe,
        payer_user_id=payer.id,
        creator_user_id=fee_context.creator_id,
        space_id=resolved.space.id,
        pathway_id=txn_pathway_id,
        creator_plan_id=fee_context.creator_plan_id,
        creator_subscription_id=fee_context.creator_subscription_id,
        currency=resolved.currency,
        gross_amount_cents=gross,
        platform_fee_basis_points=fee_context.fee_bps,
        platform_fee_cents=platform_fee,
        net_creator_amount_cents=net_creator,
        net_platform_amount_cents=platform_fee,
        provider_checkout_session_id=session.id,
        payment_option_id=resolved.payment_option.id,
        payment_option_schedule_id=resolved.payment_schedule.id,
        payout_status=(
            # Connect rows are not_applicable: FC's manual payout process does
            # not cover them, and ``connect_transfer_status`` is the authority
            # on whether the creator has been sent their share.
            PayoutStatus.pending if payout.manual_payout_applies
            else PayoutStatus.not_applicable
        ),
        payout_model=payout.payout_model,
        connect_destination_account_id=payout.destination_account_id,
        connect_transfer_status=payout.initial_transfer_status,
        stripe_mode=settings.stripe_mode,
        snapshot_grants_json=snapshot,
        # Written now, at the moment the price was decided, so the charge
        # can still be explained later even if the code is edited or
        # deleted. Recording that the code was *redeemed* is a separate
        # act and belongs to fulfilment — this purchase may never
        # complete.
        discount_snapshot_json=(
            applied_discount.snapshot if applied_discount is not None else None
        ),
        created_at=now,
        updated_at=now,
    )
    db.add(txn)
    db.flush()
    # Link the seats to the purchase that is paying for them. Done
    # after the insert because the transaction id does not exist until
    # now; the webhook finds the holds by it, and so does
    # ``release_hold_for_transaction`` when the member walks away.
    for _hold in option_seat_holds:
        _hold.payment_transaction_id = txn.id
    db.commit()
    return txn, session


# ---------------------------------------------------------------------------
# Unified paid-checkout entry
# ---------------------------------------------------------------------------


def orchestrate_paid_checkout(
    db: Session, *,
    resolved: ResolvedOption,
    payer: User,
    success_url: str,
    cancel_url: str,
    now: datetime,
    # Legacy wrappers may inject extra metadata (pathway_id /
    # series_id) alongside the shared metadata below. The unified
    # endpoint passes ``{}`` — grants alone tell the webhook what
    # to fulfil.
    extra_metadata: dict[str, str] | None = None,
    extra_payment_intent_metadata: dict[str, str] | None = None,
    # Legacy pathway wrapper writes the singular pathway_id on
    # ``PaymentTransaction`` for continuity with older reporting.
    # Unified checkout leaves it null unless the option has
    # exactly one Pathway grant (deferred — not part of B4B).
    txn_pathway_id: str | None = None,
    # Legacy wrappers can pass their own product name (e.g. the
    # Pathway title or "{series} — {tier}"). The unified endpoint
    # defaults to the option's name.
    product_name: str | None = None,
    # Unified endpoint pins the ledger row to the generic
    # ``member_payment_option_purchase`` type; legacy wrappers
    # leave this None so the picker falls back to their kind-
    # specific classifications (member_pathway_purchase /
    # member_series_pass_purchase) for reporting continuity.
    txn_transaction_type_override: PaymentTransactionType | None = None,
    # A discount already validated and priced by ``discount_application``.
    # Passed in rather than resolved here so that this function stays the
    # thing that charges and does not also become the thing that decides
    # what a code is worth.
    applied_discount: "AppliedDiscount | None" = None,
    txn_id_override: str | None = None,
    session_expires_at: datetime | None = None,
    session_idempotency_key: str | None = None,
    on_session_params: "Callable[[dict], None] | None" = None,
) -> tuple[PaymentTransaction, "stripe.checkout.Session"]:
    """Create the Stripe Checkout Session + PaymentTransaction for
    a paid PaymentOption purchase. Assumes ``resolved`` has
    passed ``resolve_option_and_schedule`` (schedule is pay_in_full,
    price > 0).

    Free options must NOT reach this function — the caller
    detects zero-price and calls :func:`orchestrate_free_checkout`
    instead.

    Ordering / failure modes
    ------------------------
    The orchestration deliberately calls Stripe **before** any DB
    write. Two failure modes to consider:

    * Stripe rejects the request → HTTPException(502) is raised
      and nothing hits the DB. No orphan rows.
    * Stripe succeeds, DB insert then fails → the Stripe Session
      is orphaned (a live Checkout URL exists but no ledger row
      backs it). Because ``PaymentTransaction`` is inserted in
      one shot with ``provider_checkout_session_id`` already
      populated (and covered by a partial unique index), the only
      way to hit this branch today is a hard driver failure or a
      duplicate-session collision. Orphan Sessions auto-expire in
      24h on Stripe's side; the webhook is defensive: it looks up
      the txn by ``metadata.transaction_id`` and no-ops when the
      row is missing (see ``app/webhooks/routes.py``). No refund
      cleanup is needed because no ``PaymentIntent`` is created
      until the buyer completes the hosted checkout, which cannot
      happen for an orphan session that the buyer was never
      redirected to.
    """

    # Rule E — before Stripe is touched. See
    # ``check_membership_deliverable_or_raise``: this is the one guard
    # that asks whether membership could be delivered, and it must run
    # before a Session exists, not after a charge.
    check_not_banned_or_raise(db, user=payer, space=resolved.space)
    check_membership_deliverable_or_raise(
        db,
        user=payer,
        payment_option=resolved.payment_option,
        space=resolved.space,
    )
    if not settings.stripe_enabled:
        raise HTTPException(
            status_code=503,
            detail="Stripe payments are not configured on this server.",
        )
    if resolved.price_cents <= 0:  # pragma: no cover — caller must route to free path
        raise HTTPException(
            status_code=500,
            detail="Free option reached paid-checkout path — dispatcher bug.",
        )

    stripe.api_key = settings.stripe_secret_key
    try:
        fee_context = resolve_fee_context(resolved.space, db)
    except NoActiveCreatorPlanError as exc:
        raise HTTPException(
            status_code=409,
            detail=NO_ACTIVE_CREATOR_PLAN_DETAIL,
        ) from exc
    if not fee_context.permits_paid_offers:
        raise HTTPException(
            status_code=403,
            detail=PLAN_FORBIDS_PAID_OFFERS_DETAIL,
        )

    base_metadata: dict[str, str] = {
        "payment_option_id": resolved.payment_option.id,
        "payment_option_schedule_id": resolved.payment_schedule.id,
        "space_id": resolved.space.id,
        "payer_user_id": payer.id,
        "creator_user_id": fee_context.creator_id or "",
        "platform_fee_bps": str(fee_context.fee_bps),
        "creator_plan_id": fee_context.creator_plan_id or "",
    }
    if extra_metadata:
        base_metadata.update(extra_metadata)

    base_pi_metadata: dict[str, str] = {
        "payer_user_id": payer.id,
    }
    if extra_payment_intent_metadata:
        base_pi_metadata.update(extra_payment_intent_metadata)

    product_name = product_name or resolved.payment_option.name
    product_description = f"{resolved.space.name} — Fresh Collective"

    txn_transaction_type = (
        txn_transaction_type_override
        if txn_transaction_type_override is not None
        else _pick_transaction_type(resolved.payment_option)
    )

    return _create_stripe_session_and_txn(
        db,
        resolved=resolved,
        payer=payer,
        fee_context=fee_context,
        metadata=base_metadata,
        payment_intent_metadata=base_pi_metadata,
        product_name=product_name,
        product_description=product_description,
        success_url=success_url,
        cancel_url=cancel_url,
        txn_transaction_type=txn_transaction_type,
        txn_pathway_id=txn_pathway_id,
        applied_discount=applied_discount,
        txn_id_override=txn_id_override,
        session_expires_at=session_expires_at,
        session_idempotency_key=session_idempotency_key,
        on_session_params=on_session_params,
        now=now,
    )


# ---------------------------------------------------------------------------
# Free-option entry — bypass Stripe entirely
# ---------------------------------------------------------------------------


@dataclass
class FreeCheckoutOutcome:
    transaction: PaymentTransaction
    result: FulfilmentResult


def orchestrate_free_checkout(
    db: Session, *,
    resolved: ResolvedOption,
    payer: User,
    now: datetime,
    txn_transaction_type_override: PaymentTransactionType | None = None,
) -> FreeCheckoutOutcome:
    """Fulfil a zero-price PaymentOption purchase without Stripe.

    Preflight
        Resolve the option's intent through the shared dispatcher
        (grant-first when grant-ready, legacy fallback otherwise)
        and validate it. If either step reports a fatal error,
        raise HTTPException(400) before creating any rows — no
        row survives a rejected free purchase.

    Write
        Insert a ``PaymentTransaction`` with
        ``payment_provider='manual'`` (Stripe was never called),
        ``status='succeeded'``, gross/net/fees all zero, then
        apply the intent through the hardened fulfilment service.
        On successful apply, set ``fulfilment_status='applied'``
        and commit — one atomic transaction. On apply-time
        exception, roll back and re-raise (nothing survives).

    Returned outcome carries the txn + apply result so callers
    can log or return the transaction id.
    """
    # Rule E — a zero-price joining Option is still a purchase that
    # grants membership, so it is refused on the same terms. No money
    # moves here, but delivering nothing is still delivering nothing.
    check_not_banned_or_raise(db, user=payer, space=resolved.space)
    check_membership_deliverable_or_raise(
        db,
        user=payer,
        payment_option=resolved.payment_option,
        space=resolved.space,
    )

    # Preflight (before any writes).
    resolution = resolve_intent_for_option(
        db,
        payment_option=resolved.payment_option,
        metadata_pathway_id=None,
        now=now,
    )
    if resolution.fatal_error:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Cannot fulfil this Payment Option as a free "
                f"purchase: {resolution.fatal_error}"
            ),
        )
    validation = validate_intent(db, resolution.intent)
    if not validation.ok:
        raise HTTPException(
            status_code=400,
            detail=(
                "Cannot fulfil this Payment Option as a free "
                "purchase: " + "; ".join(validation.errors)
            ),
        )

    # Free checkout is financially safe (gross=0 → fee=0) regardless
    # of the creator's plan state, so this path uses the display-safe
    # ``try_resolve_fee_context`` variant. A creator with no active
    # plan can still fulfil a free offer; only paid checkout is
    # gated. This matches the product decision that "free offers
    # remain usable" even before commercial terms are configured.
    fee_context_or_none = try_resolve_fee_context(resolved.space, db)
    fee_context = fee_context_or_none or FeeContext(
        fee_bps=0,
        creator_plan_id=None,
        creator_subscription_id=None,
        is_platform_owned=False,
        creator_id=resolved.space.creator_id,
        permits_paid_offers=True,   # free path, not gated
    )
    txn_transaction_type = (
        txn_transaction_type_override
        if txn_transaction_type_override is not None
        else _pick_transaction_type(resolved.payment_option)
    )
    txn_id = str(uuid4())
    # A free purchase has no creator share and nothing to transfer, so it
    # is never Connect-routed — marking it so would park a permanent
    # zero-amount obligation in the transfer queue.
    payout = resolve_for_free_purchase(
        creator_user_id=fee_context.creator_id,
        is_platform_owned=fee_context.is_platform_owned,
    )
    txn = PaymentTransaction(
        id=txn_id,
        transaction_type=txn_transaction_type,
        status=PaymentTransactionStatus.succeeded,
        payment_provider=PaymentProvider.manual,
        payer_user_id=payer.id,
        creator_user_id=fee_context.creator_id,
        space_id=resolved.space.id,
        pathway_id=None,
        creator_plan_id=fee_context.creator_plan_id,
        creator_subscription_id=fee_context.creator_subscription_id,
        currency=resolved.currency,
        gross_amount_cents=0,
        platform_fee_basis_points=fee_context.fee_bps,
        platform_fee_cents=0,
        net_creator_amount_cents=0,
        net_platform_amount_cents=0,
        provider_checkout_session_id=None,
        payment_option_id=resolved.payment_option.id,
        payment_option_schedule_id=resolved.payment_schedule.id,
        payout_status=PayoutStatus.not_applicable,
        payout_model=payout.payout_model,
        connect_destination_account_id=payout.destination_account_id,
        connect_transfer_status=payout.initial_transfer_status,
        stripe_mode=settings.stripe_mode,
        fulfilment_status=PaymentFulfilmentStatus.pending,
        created_at=now,
        updated_at=now,
    )
    db.add(txn)
    # BI-1 — a free purchase settles the moment it is created. Zero
    # amount, but still a settlement: it is how a member acquired
    # something, and leaving it out would understate acquisitions.
    business_events.mark_settled(
        db, txn, occurred_at=now, settlement_path="free_purchase",
    )
    db.flush()

    try:
        result = apply_intent(
            db,
            intent=resolution.intent,
            txn=txn,
            payer_user_id=payer.id,
            space_id=resolved.space.id,
            payment_option_id=resolved.payment_option.id,
            payment_option_schedule_id=resolved.payment_schedule.id,
            session_id=None,
            payment_intent_id=None,
            now=now,
        )
        txn.fulfilment_status = PaymentFulfilmentStatus.applied
        db.commit()
    except Exception:
        db.rollback()
        logger.exception(
            "orchestrate_free_checkout: apply raised for option=%s user=%s — "
            "rolling back", resolved.payment_option.id, payer.id,
        )
        raise

    logger.info(
        "Free purchase applied: txn=%s option=%s user=%s ents=%d passes=%d",
        txn.id, resolved.payment_option.id, payer.id,
        len(result.entitlements), len(result.access_passes),
    )
    return FreeCheckoutOutcome(transaction=txn, result=result)


# ---------------------------------------------------------------------------
# Convenience — grant readiness signal (re-export for wrappers)
# ---------------------------------------------------------------------------


__all__ = [
    "FeeContext",
    "FreeCheckoutOutcome",
    "ResolvedOption",
    "UNFULFILLABLE_GATHERING_GRANT_DETAIL",
    "check_option_fulfillable_or_raise",
    "check_same_option_not_active",
    "option_is_fulfillable",
    "unfulfillable_grant_reason",
    "option_grant_readiness",   # re-exported for wrappers/tests
    "orchestrate_free_checkout",
    "orchestrate_paid_checkout",
    "resolve_fee_context",
    "resolve_option_and_schedule",
]
