"""SQLAlchemy model for finite Payment Plans.

A ``PurchasePlan`` represents ONE member agreement to buy a Payment
Option via a specific finite-instalments schedule — e.g. Awaken as
$20/week × 10.

It is the parent record for the N ``PaymentTransaction`` rows that
will accumulate under it (one per successful invoice payment). It
carries the lifecycle state of the *agreement* — separate from the
per-transaction ``status`` on each ``PaymentTransaction``, which
records only whether a single monetary event cleared.

Explicitly finite: the terminal state ``completed`` fires when
``installments_paid == installments_expected``. This is not the model
for indefinite subscriptions.

FIP1 scope
----------
Foundation only. Nothing writes to this table yet — the
``recurring_installments`` guard in
``services/checkout_orchestration.py:241`` still returns 503. The
model and its schema exist so FIP2 (Stripe setup checkout +
SubscriptionSchedule creation) has a stable identity to attach
Customer / SubscriptionSchedule / Subscription / payment method IDs
to, and so ``PaymentTransaction``, ``AccessPass``, and
``PathwayEntitlement`` can already carry the ``purchase_plan_id``
foreign key that later reconciliation will need.

Pay-in-full purchases are unaffected — they do not create a
``PurchasePlan`` row; the existing single-``PaymentTransaction``
model continues to represent them 1:1.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PurchasePlanStatus(str, enum.Enum):
    """The lifecycle of the *agreement* (not of any single payment).

    ``pending_setup``
        Row created; payment method not yet on file. The member
        started Stripe Checkout in ``mode='setup'`` but has not
        completed it, or the ``SubscriptionSchedule`` has not been
        created yet. No access has been granted. Terminal only if
        setup is abandoned — then the row transitions to ``failed``.

    ``active``
        First invoice paid successfully. Stripe is billing the
        remaining instalments on schedule. Access is live.

    ``payment_problem``
        The most recent invoice failed. Stripe's Smart Retries are
        in progress (default: up to 4 weeks). Access remains live
        during the grace window (product decision: 7-day member-
        facing grace; see ``docs/finite-payment-plans-lifecycle.md``).
        A successful retry transitions back to ``active``; exhausted
        retries transition to ``failed``.

    ``completed``
        Every scheduled instalment cleared. Stripe emitted
        ``customer.subscription.deleted`` with a normal end. Access
        continues indefinitely (or until its own ``valid_until``
        expires — not a plan lifecycle concern).

    ``cancelled``
        Admin / creator cancelled the plan mid-flight (no member
        self-cancel in v1). Access decision handled separately.

    ``failed``
        Setup abandoned, OR Smart Retries exhausted with no
        recovery. Terminal. Access decision handled by the
        cancellation/revocation flow that will land in a later
        phase.

    See ``docs/finite-payment-plans-lifecycle.md`` for the state
    transition diagram + webhook triggers.
    """

    pending_setup = "pending_setup"
    active = "active"
    payment_problem = "payment_problem"
    completed = "completed"
    cancelled = "cancelled"
    failed = "failed"
    # FIP3: grace expired without recovery. Access owned exclusively
    # by this plan is suspended; access with other active sources is
    # preserved (see services.access_grant_records). Re-entry to
    # ``active`` is possible if Stripe collects the outstanding
    # invoice while the SubscriptionSchedule is still provider-live.
    suspended = "suspended"



#: The statuses in which Stripe may still charge the member. The
#: complement of the terminal set (``completed`` / ``cancelled`` /
#: ``failed``), and the answer to "is there money still to come?".
#:
#: Defined beside the enum rather than in any one service because
#: three now ask the question for different reasons — membership
#: removal, the F1 cancellation sweep, and departure validation — and
#: a second copy of this tuple that drifted would silently either
#: keep charging a removed member or block a departure for a plan
#: that had already ended.
LIVE_PLAN_STATUSES: tuple[str, ...] = (
    "pending_setup", "active", "payment_problem", "suspended",
)

class PurchasePlan(Base):
    """One member's agreement to a finite Payment Option plan.

    Provider identifiers (all Stripe-namespaced, all nullable until
    FIP2 wires the setup + SubscriptionSchedule creation):

    * ``provider_customer_id`` — ``cus_...``. One per member per
      Stripe account; may be reused across plans if the member
      already had one.
    * ``provider_setup_session_id`` — ``cs_...``. The Checkout
      Session created in ``mode='setup'`` to collect the payment
      method. Populated when the Session is created; the completion
      webhook uses it to look this row up.
    * ``provider_payment_method_id`` — ``pm_...``. The payment
      method attached to the Customer via the setup Session.
    * ``provider_subscription_schedule_id`` — ``sub_sched_...``.
      The SubscriptionSchedule with a single phase of length
      ``installments_expected`` and ``end_behavior='cancel'``.
      The finite end is enforced by Stripe, not by us.
    * ``provider_subscription_id`` — ``sub_...``. The underlying
      Subscription created by the SubscriptionSchedule.

    Fee snapshot
    ------------
    ``platform_fee_basis_points`` is captured at plan creation and
    applied per instalment. This preserves the fee-rate promised
    at purchase time even if the platform fee changes mid-plan.

    Grants linkage
    --------------
    ``AccessPass.purchase_plan_id`` and
    ``PathwayEntitlement.purchase_plan_id`` (both nullable, added by
    migration 116) point back to this row for plan-derived access.
    Legacy pay-in-full access continues to point to
    ``payment_transaction_id`` only — that path is untouched.
    """

    __tablename__ = "purchase_plans"

    id: Mapped[str] = mapped_column(String, primary_key=True)

    # Parties + option identity
    member_user_id: Mapped[str] = mapped_column(
        String, ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    payment_option_id: Mapped[str] = mapped_column(
        String, ForeignKey("payment_options.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    payment_option_schedule_id: Mapped[str] = mapped_column(
        String, ForeignKey("payment_option_schedules.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    space_id: Mapped[str] = mapped_column(
        String, ForeignKey("spaces.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    creator_user_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    # Lifecycle
    status: Mapped[PurchasePlanStatus] = mapped_column(
        SAEnum(
            PurchasePlanStatus,
            name="purchase_plan_status_enum",
            create_type=True,
        ),
        nullable=False,
        default=PurchasePlanStatus.pending_setup,
        server_default="pending_setup",
    )

    # Money — snapshotted at creation from the underlying schedule so
    # a schedule edit doesn't retro-alter an in-flight plan.
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="AUD", server_default="AUD",
    )
    installment_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    installments_expected: Mapped[int] = mapped_column(Integer, nullable=False)
    installments_paid: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    total_expected_cents: Mapped[int] = mapped_column(Integer, nullable=False)

    # Stage 4 (migration 185) — the last instalment, when it differs.
    #
    # A discounted commitment rarely divides into equal cents: A$130
    # over three payments is 43.33 / 43.33 / 43.34. The remainder is
    # carried here rather than spread, so the schedule sums to
    # ``total_expected_cents`` exactly.
    #
    # NULL means every instalment is ``installment_amount_cents`` — true
    # of every plan written before Stage 4 and of every evenly
    # discounted plan since. Read through
    # :meth:`expected_installment_cents`, never directly, so that
    # meaning lives in one place.
    final_installment_amount_cents: Mapped[int | None] = mapped_column(
        Integer, nullable=True,
    )

    # Fee snapshot — applied to each per-invoice PaymentTransaction.
    platform_fee_basis_points: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    # Payout routing, snapshotted at plan creation (migration 144). A
    # ten-month plan must not change how it pays out in month four because
    # the creator's Connect state moved — every instalment inherits what was
    # decided here. Same discipline as ``platform_fee_basis_points`` above.
    payout_model: Mapped[str] = mapped_column(
        String(20), nullable=False, default="manual", server_default="manual",
    )
    #: The ``acct_…`` this plan's instalments pay, as it stood at creation. A
    #: creator who swaps accounts mid-plan does not redirect it.
    connect_destination_account_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True,
    )

    creator_plan_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("creator_plans.id", ondelete="SET NULL"),
        nullable=True,
    )

    # Cadence — snapshot from the underlying schedule for reconciliation.
    stripe_interval: Mapped[str] = mapped_column(String(20), nullable=False)
    stripe_interval_count: Mapped[int] = mapped_column(Integer, nullable=False)

    # Provider identifiers. All nullable — populated as the setup +
    # SubscriptionSchedule flow reaches each stage. See class docstring.
    provider_customer_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider_setup_session_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider_payment_method_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider_subscription_schedule_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider_subscription_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Stripe Product + Price created for this plan (FIP2, migration 118).
    # One per plan — Product is a light-weight parent for the Price,
    # which carries the ``recurring={interval,interval_count}`` and
    # ``unit_amount`` derived from the schedule snapshot. Both are
    # referenced by the SubscriptionSchedule phase.
    stripe_product_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    stripe_price_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Stage 4 (migration 185) — the second recurring Price an uneven
    # plan needs. A single Price can only express identical invoices, so
    # an uneven plan is two schedule phases: N-1 invoices at
    # ``stripe_price_id``, then one at this one. NULL for every even
    # plan, which stays one Price and one phase exactly as before.
    stripe_final_price_id: Mapped[str | None] = mapped_column(
        String(200), nullable=True,
    )

    # Grants snapshot (FIP2, migration 118). JSON-serialised
    # ``FulfilmentIntent`` captured at plan creation. Prevents a
    # later Creator edit to the Payment Option's grants from
    # silently changing what an in-flight plan grants at first-
    # invoice fulfilment. Nullable so pre-FIP2 rows read cleanly.
    snapshot_grants_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # The discount applied to the whole commitment, or NULL. A plan's
    # instalments are derived from the discounted total, so this is the
    # record of how that total was reached.
    discount_snapshot_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Sandbox vs. live — parallels ``PaymentTransaction.stripe_mode``.
    stripe_mode: Mapped[str] = mapped_column(
        String(10), nullable=False, default="test", server_default="test",
    )

    # Timing
    next_billing_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=False), nullable=True,
    )
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=False), nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=False), nullable=True,
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=False), nullable=True,
    )
    # FIP3 — grace / suspension state (migration 119).
    #
    # ``payment_problem_started_at`` opens on the first
    # ``invoice.payment_failed`` for the currently-unresolved
    # failure and is cleared only on recovery. Re-delivery of the
    # SAME failure event MUST NOT reset it.
    #
    # ``grace_expires_at`` is set to
    # ``payment_problem_started_at + 7 days`` at problem open and
    # is NEVER extended by later re-deliveries of the same failure
    # (idempotency: preserve the original deadline).
    #
    # ``last_failed_invoice_id`` identifies the invoice whose
    # failure opened the current window. Cleared on recovery.
    #
    # ``suspended_at`` records the transition into ``suspended``
    # (grace expired). ``reinstated_at`` records the most recent
    # ``suspended → active`` (recovery after suspension).
    payment_problem_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=False), nullable=True,
    )
    grace_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=False), nullable=True,
    )
    last_failed_invoice_id: Mapped[str | None] = mapped_column(
        String(200), nullable=True,
    )
    suspended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=False), nullable=True,
    )
    reinstated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=False), nullable=True,
    )
    cancelled_by_user_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    cancelled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        server_default=func.now(), onupdate=func.now(), nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "payout_model IN ('manual', 'connect', 'not_applicable')",
            name="ck_purchase_plans_payout_model",
        ),
        # A Connect-routed plan must name the account its instalments will
        # pay, and nothing else may carry one. The snapshot is enforced.
        CheckConstraint(
            "payout_model <> 'connect' OR connect_destination_account_id IS NOT NULL",
            name="ck_purchase_plans_connect_has_destination",
        ),
        CheckConstraint(
            "payout_model = 'connect' OR connect_destination_account_id IS NULL",
            name="ck_purchase_plans_non_connect_has_no_destination",
        ),
        # Reconciliation joins: a webhook carrying
        # ``customer.subscription.updated`` finds the plan by
        # ``provider_subscription_id`` in O(1).
        Index(
            "ix_purchase_plans_provider_subscription_id",
            "provider_subscription_id",
        ),
        Index(
            "ix_purchase_plans_provider_subscription_schedule_id",
            "provider_subscription_schedule_id",
        ),
        Index(
            "ix_purchase_plans_provider_setup_session_id",
            "provider_setup_session_id",
        ),
        # Duplicate-plan detection in FIP2 will lean on this.
        Index("ix_purchase_plans_member_option_status",
              "member_user_id", "payment_option_id", "status"),
        # A given Stripe SubscriptionSchedule / Subscription can only
        # anchor one plan. Unique-partial (WHERE NOT NULL) is emitted
        # by the migration so historical NULLs don't collide.
        UniqueConstraint(
            "provider_subscription_schedule_id",
            name="uq_purchase_plans_provider_subscription_schedule_id",
        ),
        UniqueConstraint(
            "provider_subscription_id",
            name="uq_purchase_plans_provider_subscription_id",
        ),
    )

    # -----------------------------------------------------------------
    # Per-instalment amount — the one lookup both invoice gates share
    # -----------------------------------------------------------------

    def expected_installment_cents(self, installment_number: int) -> int:
        """What instalment ``installment_number`` (1-based) should cost.

        ``final_installment_amount_cents`` for the last one when it is
        set, ``installment_amount_cents`` for every other and for every
        plan that never declared a different final amount.

        Both invoice gates — ``finite_plan_handlers`` on the first
        invoice and ``finite_plan_lifecycle`` on the rest — ask this
        rather than reading the scalar, which is what let an uneven
        discounted plan exist at all. Before Stage 4 they compared every
        invoice against one number, so a final instalment of 43.34 would
        have been *rejected* after the member had already paid twice.

        Deliberately NOT behind ``universal_discount_codes_enabled``. A
        plan established while that flag was on must keep billing
        correctly if it is later switched off, so the machinery that
        services a discounted plan is unconditional and only the
        machinery that creates one is flagged.

        An out-of-range number is not clamped or special-cased: callers
        derive it from ``installments_paid + 1`` under a row lock and
        already refuse a number past ``installments_expected``, so
        quietly answering here would hide their bug rather than this
        one's.
        """
        if (
            self.final_installment_amount_cents is not None
            and installment_number == self.installments_expected
        ):
            return self.final_installment_amount_cents
        return self.installment_amount_cents

    @property
    def has_uneven_final_installment(self) -> bool:
        """Whether the last payment differs from the rest.

        The question Stripe cares about: an even plan is one recurring
        Price and one schedule phase, an uneven one needs a second of
        each. ``False`` when the column is NULL *and* when it happens to
        equal the base amount, so a redundant write cannot make an even
        plan look uneven.
        """
        return (
            self.final_installment_amount_cents is not None
            and self.final_installment_amount_cents != self.installment_amount_cents
        )
