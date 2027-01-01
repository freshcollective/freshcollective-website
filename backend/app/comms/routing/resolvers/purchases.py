"""Resolvers for member money/access lifecycle events.

R3 coverage — five events, all single-recipient (the paying member).
The event's ``actor_user_id`` is the member; the payload carries
member-facing context resolved at emit time so the template does
not need to re-query the domain graph.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.comms.models import CommunicationEvent
from app.comms.routing.resolver import ResolvedRecipient, resolver_for


def _base_context(event: CommunicationEvent) -> dict:
    """Common template context every purchase-lifecycle template needs.
    Emit sites populate the payload; resolvers thread it through."""
    p = event.payload or {}
    return {
        "first_name":      p.get("first_name") or "",
        "experience_name": p.get("experience_name") or "",
        "member_url":      p.get("member_url") or "",
        "amount_cents":    p.get("amount_cents"),
        "currency":        (p.get("currency") or "").upper(),
    }


@resolver_for("purchase.completed")
class PurchaseCompletedResolver:
    event_type = "purchase.completed"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        if not event.actor_user_id:
            return []
        p = event.payload or {}
        ctx = _base_context(event)
        ctx.update({
            # 'single' | 'plan'
            "payment_mode":          p.get("payment_mode") or "single",
            "installments_paid":     p.get("installments_paid"),
            "installments_expected": p.get("installments_expected"),
            # Stage 3F — the included experiences, and the figures the
            # plan wording needs.
            #
            # This context is an allowlist, not a pass-through: a key
            # the emitter puts in the payload reaches the template only
            # if it is named here. Stage 3E.1 added ``included`` to the
            # payload and stopped there, so every Payment Option email
            # since has rendered the generic version — the data was
            # computed, carried to this point, and dropped.
            "included":                 p.get("included") or [],
            "installment_amount_cents": p.get("installment_amount_cents"),
            "total_expected_cents":     p.get("total_expected_cents"),
            "interval":                 p.get("interval"),
        })
        return [
            ResolvedRecipient(
                user_id=event.actor_user_id,
                role_in_event="buyer",
                human_reason=(
                    "You completed a purchase on Fresh Collective."
                ),
                template_context=ctx,
            ),
        ]


@resolver_for("payment.instalment_failed")
class PaymentInstalmentFailedResolver:
    event_type = "payment.instalment_failed"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        if not event.actor_user_id:
            return []
        p = event.payload or {}
        ctx = _base_context(event)
        ctx.update({
            "grace_expires_at":      p.get("grace_expires_at") or "",
            "repair_url":            p.get("repair_url") or "",
            "installments_paid":     p.get("installments_paid"),
            "installments_expected": p.get("installments_expected"),
        })
        return [
            ResolvedRecipient(
                user_id=event.actor_user_id,
                role_in_event="buyer",
                human_reason=(
                    "There is a problem with a payment on your payment plan."
                ),
                template_context=ctx,
            ),
        ]


@resolver_for("access.suspended")
class AccessSuspendedResolver:
    event_type = "access.suspended"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        if not event.actor_user_id:
            return []
        p = event.payload or {}
        ctx = _base_context(event)
        ctx.update({
            "repair_url":            p.get("repair_url") or "",
            "installments_paid":     p.get("installments_paid"),
            "installments_expected": p.get("installments_expected"),
        })
        return [
            ResolvedRecipient(
                user_id=event.actor_user_id,
                role_in_event="buyer",
                human_reason=(
                    "Your access has been paused because a payment could "
                    "not be recovered in time."
                ),
                template_context=ctx,
            ),
        ]


@resolver_for("payment.recovered")
class PaymentRecoveredResolver:
    event_type = "payment.recovered"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        if not event.actor_user_id:
            return []
        p = event.payload or {}
        ctx = _base_context(event)
        ctx.update({
            # True when access had actually been suspended before this
            # recovery; False when the recovery landed inside the grace
            # window (access never lapsed). Drives copy branching.
            "was_suspended":         bool(p.get("was_suspended")),
            "installments_paid":     p.get("installments_paid"),
            "installments_expected": p.get("installments_expected"),
        })
        return [
            ResolvedRecipient(
                user_id=event.actor_user_id,
                role_in_event="buyer",
                human_reason=(
                    "A previously failed payment on your payment plan "
                    "has been recovered."
                ),
                template_context=ctx,
            ),
        ]


@resolver_for("purchase.plan_completed")
class PurchasePlanCompletedResolver:
    event_type = "purchase.plan_completed"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        if not event.actor_user_id:
            return []
        p = event.payload or {}
        ctx = _base_context(event)
        ctx.update({
            "installments_paid":     p.get("installments_paid"),
            "installments_expected": p.get("installments_expected"),
            "total_paid_cents":      p.get("total_paid_cents"),
        })
        return [
            ResolvedRecipient(
                user_id=event.actor_user_id,
                role_in_event="buyer",
                human_reason=(
                    "You have finished paying for a Fresh Collective "
                    "payment plan."
                ),
                template_context=ctx,
            ),
        ]


@resolver_for("purchase.refunded")
class PurchaseRefundedResolver:
    """The payer is the single recipient. Creator payout accounting is
    deliberately absent from the payload and therefore from the context."""

    event_type = "purchase.refunded"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        if not event.actor_user_id:
            return []
        p = event.payload or {}
        return [
            ResolvedRecipient(
                user_id=event.actor_user_id,
                role_in_event="buyer",
                human_reason="A refund on your Fresh Collective purchase was processed.",
                template_context={
                    "first_name":      p.get("first_name") or "",
                    "amount_cents":    p.get("amount_cents"),
                    "currency":        (p.get("currency") or "").upper(),
                    "collective_name": p.get("collective_name") or "",
                    "item_name":       p.get("item_name") or "",
                    "is_full_refund":  bool(p.get("is_full_refund")),
                },
            ),
        ]


@resolver_for("purchase.collected_not_delivered")
class CollectedNotDeliveredResolver:
    """F2 — the buyer, and only the buyer.

    Not the creator. The creator's own action is usually what made the
    member ineligible, and telling them "your removal left somebody
    paying" is an operations problem, not a notification. Nor is this
    routed to an operator by email: the durable signal is the blocked
    transaction itself, which the admin surface filters for.

    The template context deliberately carries no reason code. What the
    member needs is that their money is accounted for and a person is
    looking at it; *why* they became ineligible is a creator's
    moderation decision and is never disclosed here.
    """

    event_type = "purchase.collected_not_delivered"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        if not event.actor_user_id:
            return []
        p = event.payload or {}
        return [
            ResolvedRecipient(
                user_id=event.actor_user_id,
                role_in_event="buyer",
                human_reason=(
                    "A payment you made could not be completed, and we "
                    "are reviewing it."
                ),
                template_context={
                    "first_name":      p.get("first_name") or "",
                    "experience_name": p.get("experience_name") or "",
                    "amount_cents":    p.get("amount_cents"),
                    "currency":        (p.get("currency") or "").upper(),
                    # Only ever True when the provider confirmed the
                    # cancellation. On a provider failure the schedule
                    # really is still live, and promising otherwise
                    # would be the one reassurance we cannot give.
                    "further_payments_stopped": bool(
                        p.get("further_payments_stopped")
                    ),
                },
            ),
        ]


@resolver_for("purchase.first_payment_failed")
class FirstPaymentFailedResolver:
    """The would-be buyer is the single recipient. Their plan never
    started, so there is nothing to reference but the offer they tried
    to buy."""

    event_type = "purchase.first_payment_failed"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        if not event.actor_user_id:
            return []
        p = event.payload or {}
        return [
            ResolvedRecipient(
                user_id=event.actor_user_id,
                role_in_event="buyer",
                human_reason=(
                    "The first payment for a plan you started could not be "
                    "processed."
                ),
                template_context={
                    "first_name":            p.get("first_name") or "",
                    "experience_name":       p.get("experience_name") or "",
                    "retry_url":             p.get("retry_url") or "",
                    "amount_cents":          p.get("amount_cents"),
                    "currency":              (p.get("currency") or "").upper(),
                    "installments_expected": p.get("installments_expected"),
                },
            ),
        ]
