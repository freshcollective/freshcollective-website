"""Templates for member money/access lifecycle events (R3).

Copy rules — strictly member-facing:
  * Never expose Stripe internals (invoice ids, PaymentIntent,
    SubscriptionSchedule, retry terminology, internal PurchasePlan
    state names).
  * Use "payment plan" / "single payment" / "payment" / "access".
  * Completion wording does NOT promise perpetual access — access
    continues according to whatever the purchased experience grants.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.comms.categories import CHANNEL_EMAIL_TRANSACTIONAL, CHANNEL_IN_APP
from app.comms.models import CommunicationEvent
from app.comms.providers.base import RenderedPayload
from app.comms.routing.resolver import ResolvedRecipient
from app.comms.templates.base import render_email_shell
from app.comms.templates.editable import resolver_for
from app.comms.templates.registry import template_for


# Every event in this module resolves to CATEGORY_PURCHASES, which is
# locked for email_transactional — a member cannot switch off messages
# about their own money and access, so the footer does not offer a
# preferences link they cannot act on.
_SHOW_PREFS = False

_EVENT_PURCHASE_COMPLETED       = "purchase.completed"
_EVENT_INSTALMENT_FAILED        = "payment.instalment_failed"
_EVENT_ACCESS_SUSPENDED         = "access.suspended"
_EVENT_PAYMENT_RECOVERED        = "payment.recovered"
_EVENT_PLAN_COMPLETED           = "purchase.plan_completed"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _greeting(first_name: str | None) -> str:
    name = (first_name or "").strip()
    return f"Hi {name}," if name else "Hi,"


def _fmt_amount(cents: int | None, currency: str | None) -> str:
    """Member-facing money string. Falls back to a bare integer when
    we lack currency data — never invents a symbol."""
    if cents is None:
        return ""
    dollars = cents / 100
    cur = (currency or "").upper() or ""
    # Two-decimal formatting matches Stripe conventions for the
    # currencies FC supports today (AUD/USD/NZD/GBP/EUR/CAD, all
    # two-decimal). Zero-decimal currencies (JPY) would need a
    # dedicated branch — none are in production catalogue.
    return f"{cur} {dollars:,.2f}".strip()


def _fmt_date(iso: str | None) -> str:
    """A soft date for member copy — '5 September 2026', or empty when
    the input is malformed. Never raises."""
    if not iso:
        return ""
    try:
        from datetime import datetime
        # Accept either full ISO with offset or a naive isoformat.
        s = iso.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
    except Exception:
        return ""
    return dt.strftime("%-d %B %Y")


def _progress_line(paid: int | None, expected: int | None) -> str:
    """'Payment 1 of 6' — omitted when we don't have both numbers."""
    if not isinstance(paid, int) or not isinstance(expected, int):
        return ""
    if expected <= 0:
        return ""
    return f"Payment {paid} of {expected}"


# ---------------------------------------------------------------------------
# purchase.completed — single payment OR FIP first-instalment
# ---------------------------------------------------------------------------



def _fmt_gathering_when(iso: str | None) -> str:
    """"Sunday 22 November 2026, 8:45 am" — a Gathering is identified
    by when it is as much as by its name. Returns "" rather than a
    guess when the value cannot be read."""
    if not iso:
        return ""
    from datetime import datetime

    try:
        dt = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return ""
    hour = dt.strftime("%I").lstrip("0") or "12"
    return (
        f"{dt.strftime('%A %d %B %Y')}, "
        f"{hour}:{dt.strftime('%M %p').lower()}"
    )



def _plan_arrangement_line(ctx: dict) -> str | None:
    """"2 monthly payments of A$45. A$90 total. 1 payment remaining."

    §7: a first instalment must not read as though the programme has
    been paid for. Every figure comes from the PurchasePlan the emitter
    carried through — nothing is computed here, because an email that
    does its own arithmetic is an email that can disagree with the
    ledger.
    """
    paid = ctx.get("installments_paid")
    expected = ctx.get("installments_expected")
    each = ctx.get("installment_amount_cents")
    total = ctx.get("total_expected_cents")
    interval = (ctx.get("interval") or "").strip()
    currency = ctx.get("currency")
    if not expected or each is None:
        return None

    cadence = {
        "week": "weekly", "month": "monthly", "year": "yearly",
    }.get(interval, interval or "scheduled")
    bits = [f"Your arrangement: {expected} {cadence} payments of "
            f"{_fmt_amount(each, currency)}."]
    if total is not None:
        bits.append(f"{_fmt_amount(total, currency)} total.")
    if paid is not None:
        remaining = max(0, int(expected) - int(paid))
        if remaining:
            bits.append(
                f"{remaining} payment{'s' if remaining != 1 else ''} remaining."
            )
    return " ".join(bits)


def _included_lines(included: list | None, base_url: str) -> list[str]:
    """"What's included" as plain lines, one experience each.

    Kept to a readable length: a large programme lists the first
    several and then says how many more there are, rather than
    producing an email nobody scrolls to the end of. The member can
    still see everything in Your World, which every version of this
    email links to.
    """
    if not included:
        return []
    shown = included[:8]
    lines: list[str] = []
    for item in shown:
        if not isinstance(item, dict):
            continue
        title = (item.get("title") or "").strip()
        if not title:
            continue
        status = (item.get("status") or "").strip()
        when = _fmt_gathering_when(item.get("starts_at"))
        url = (item.get("url") or "").strip()
        parts = [title]
        if when:
            parts.append(when)
        if status:
            parts.append(status)
        line = " — ".join(parts)
        if url:
            line += f"\n{base_url}{url}"
        lines.append(line)
    remaining = len(included) - len(shown)
    if remaining > 0:
        lines.append(f"…and {remaining} more, all in Your World.")
    return lines


@template_for(_EVENT_PURCHASE_COMPLETED, CHANNEL_EMAIL_TRANSACTIONAL)
class PurchaseCompletedEmailTemplate:
    key = "purchase.completed.email_transactional"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx          = recipient.template_context
        greeting     = _greeting(ctx.get("first_name"))
        experience   = (ctx.get("experience_name") or "").strip() or "your purchase"
        member_url   = ctx.get("member_url") or ""
        payment_mode = (ctx.get("payment_mode") or "single").strip()
        amount_line  = _fmt_amount(ctx.get("amount_cents"), ctx.get("currency"))

        is_plan = payment_mode == "plan"
        progress = _progress_line(
            ctx.get("installments_paid"), ctx.get("installments_expected"),
        )

        if is_plan:
            subject = f"Your payment plan for {experience} has begun"
            first_line = (
                f"Your payment plan for {experience} has started. "
                f"We’ve received your first payment"
                + (f" ({amount_line})." if amount_line else ".")
            )
            middle_line = (
                f"{progress}. Your access is now active."
                if progress else "Your access is now active."
            )
        else:
            subject = f"Your purchase of {experience} is confirmed"
            first_line = (
                f"Thanks for your purchase of {experience}"
                + (f" ({amount_line})." if amount_line else ".")
            )
            middle_line = "Your access is now active."

        # Stage 3E — what they actually bought, named.
        #
        # The button used to read "Open <Option>" and go to the
        # dashboard, because a Payment Option has no page of its own.
        # Now the experiences carry their own links and the single CTA
        # is the honest one: Your World, where all of them live.
        from app.core.config import settings as _settings

        included = ctx.get("included") or []
        included_lines = _included_lines(included, _settings.public_app_url)

        if is_plan:
            middle_line = _plan_arrangement_line(ctx) or middle_line

        cta_label = "Go to Your World" if included_lines else (
            f"Open {experience}" if experience != "your purchase"
            else "Open your purchase"
        )

        paragraphs = [first_line, middle_line]
        if included_lines:
            paragraphs.append("Here's what's included in your purchase:")
            paragraphs.extend(included_lines)

        body_text = (
            f"{greeting}\n\n"
            + "\n\n".join(paragraphs)
            + f"\n\n{cta_label}:\n{member_url}\n\n"
            f"{resolver_for(db, self.key, ctx).text('signoff')}"
        )
        # Only the sign-off is editable here. The amount, the instalment
        # progress and the access statement are generated facts.
        signoff = resolver_for(db, self.key, ctx).text("signoff")
        body_html = render_email_shell(
            db=db,
            preheader=first_line,
            heading=subject,
            greeting=greeting,
            body_paragraphs=paragraphs,
            action=(cta_label, member_url),
            signoff=signoff,
            show_preferences_link=_SHOW_PREFS,
        )
        return RenderedPayload(
            to="",
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            metadata={"notification_type": "purchase_completed"},
        )


@template_for(_EVENT_PURCHASE_COMPLETED, CHANNEL_IN_APP)
class PurchaseCompletedInAppTemplate:
    key = "purchase.completed.in_app"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        experience = (ctx.get("experience_name") or "").strip() or "your purchase"
        member_url = ctx.get("member_url") or ""
        is_plan    = (ctx.get("payment_mode") or "single") == "plan"
        subject    = (
            f"Payment plan for {experience} started"
            if is_plan else f"{experience} — purchase confirmed"
        )
        body_text  = (
            "Your first payment has been received and your access is active."
            if is_plan else "Your access is now active."
        )
        return RenderedPayload(
            to="",
            subject=subject,
            body_text=body_text,
            metadata={
                "notification_type": "purchase_completed",
                "url": member_url,
            },
        )


# ---------------------------------------------------------------------------
# payment.instalment_failed — grace opens atomically with the failure
# ---------------------------------------------------------------------------


@template_for(_EVENT_INSTALMENT_FAILED, CHANNEL_EMAIL_TRANSACTIONAL)
class PaymentInstalmentFailedEmailTemplate:
    key = "payment.instalment_failed.email_transactional"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        greeting   = _greeting(ctx.get("first_name"))
        experience = (ctx.get("experience_name") or "").strip() or "your payment plan"
        repair_url = ctx.get("repair_url") or ""
        grace_line = _fmt_date(ctx.get("grace_expires_at"))
        amount     = _fmt_amount(ctx.get("amount_cents"), ctx.get("currency"))

        subject = "There’s a problem with your payment"

        opening = (
            f"A payment on your payment plan for {experience} could not be "
            "processed."
        )
        if amount:
            opening += f" (The scheduled amount was {amount}.)"

        reassurance = (
            "Your access is still active for now. We’ll try the payment "
            "again automatically."
        )
        deadline = (
            f"If the payment can’t be recovered by {grace_line}, your access "
            "will be paused until it succeeds."
            if grace_line
            else "If the payment can’t be recovered soon, your access will be "
                 "paused until it succeeds."
        )

        body_text = (
            f"{greeting}\n\n"
            f"{opening}\n\n"
            f"{reassurance}\n\n"
            f"{deadline}\n\n"
            f"Fix payment:\n{repair_url}\n\n"
            "If nothing needs to change on your card, no action is required "
            "— we’ll keep trying."
        )
        body_html = render_email_shell(
            db=db,
            preheader=opening,
            heading=subject,
            greeting=greeting,
            body_paragraphs=[opening, reassurance, deadline],
            action=("Fix payment", repair_url),
            signoff=(
                "If nothing needs to change on your card, no action is "
                "required — we’ll keep trying."
            ),
            show_preferences_link=_SHOW_PREFS,
        )
        return RenderedPayload(
            to="",
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            metadata={"notification_type": "payment_instalment_failed"},
        )


@template_for(_EVENT_INSTALMENT_FAILED, CHANNEL_IN_APP)
class PaymentInstalmentFailedInAppTemplate:
    key = "payment.instalment_failed.in_app"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        experience = (ctx.get("experience_name") or "").strip() or "your payment plan"
        repair_url = ctx.get("repair_url") or ""
        grace_line = _fmt_date(ctx.get("grace_expires_at"))
        body = (
            "A payment couldn’t be processed. Your access remains active"
            + (f" until {grace_line}." if grace_line else ".")
        )
        return RenderedPayload(
            to="",
            subject=f"Payment problem — {experience}",
            body_text=body,
            metadata={
                "notification_type": "payment_instalment_failed",
                "url": repair_url,
            },
        )


# ---------------------------------------------------------------------------
# access.suspended — grace elapsed without recovery
# ---------------------------------------------------------------------------


@template_for(_EVENT_ACCESS_SUSPENDED, CHANNEL_EMAIL_TRANSACTIONAL)
class AccessSuspendedEmailTemplate:
    key = "access.suspended.email_transactional"
    version = "v2"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        greeting   = _greeting(ctx.get("first_name"))
        experience = (ctx.get("experience_name") or "").strip() or "your payment plan"
        repair_url = ctx.get("repair_url") or ""

        subject = f"Your access to {experience} is paused"

        opening = (
            f"We couldn’t recover the overdue payment on your payment plan "
            f"for {experience}, so your access has been paused."
        )
        # Booking-release disclosure — the plan bookings the member had
        # made against this plan's pass have been cancelled and their
        # seats released. Deliberately does NOT promise the seat is
        # still available: the seat is released back to capacity and
        # can be taken by another member.
        bookings_note = (
            "Any future sessions you had booked using this plan have been "
            "cancelled and their places released. If you have another valid "
            "pass, or if your payment plan resumes, you’re welcome to "
            "rebook subject to availability."
        )
        promise = (
            "Nothing else is required from Fresh Collective — as soon as the "
            "payment succeeds, your access will be restored."
        )
        how = (
            "You can update the payment on file and we’ll try again straight "
            "away."
        )

        body_text = (
            f"{greeting}\n\n"
            f"{opening}\n\n"
            f"{bookings_note}\n\n"
            f"{how}\n\n"
            f"Fix payment:\n{repair_url}\n\n"
            f"{promise}"
        )
        body_html = render_email_shell(
            db=db,
            preheader=opening,
            heading=subject,
            # Paragraph order mirrors body_text exactly, so the
            # booking-release disclosure sits between the opening and
            # the repair instruction in both parts.
            body_paragraphs=[opening, bookings_note, how],
            greeting=greeting,
            action=("Fix payment", repair_url),
            signoff=promise,
            show_preferences_link=_SHOW_PREFS,
        )
        return RenderedPayload(
            to="",
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            metadata={"notification_type": "access_suspended"},
        )


@template_for(_EVENT_ACCESS_SUSPENDED, CHANNEL_IN_APP)
class AccessSuspendedInAppTemplate:
    key = "access.suspended.in_app"
    version = "v2"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        experience = (ctx.get("experience_name") or "").strip() or "your payment plan"
        repair_url = ctx.get("repair_url") or ""
        return RenderedPayload(
            to="",
            subject=f"Access paused — {experience}",
            body_text=(
                "Your access is paused and any future sessions booked on this "
                "plan have been released. Update the payment on file to restore "
                "access; you can then rebook subject to availability."
            ),
            metadata={
                "notification_type": "access_suspended",
                "url": repair_url,
            },
        )


# ---------------------------------------------------------------------------
# payment.recovered — either during grace or after suspension
# ---------------------------------------------------------------------------


@template_for(_EVENT_PAYMENT_RECOVERED, CHANNEL_EMAIL_TRANSACTIONAL)
class PaymentRecoveredEmailTemplate:
    key = "payment.recovered.email_transactional"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx           = recipient.template_context
        greeting      = _greeting(ctx.get("first_name"))
        experience    = (ctx.get("experience_name") or "").strip() or "your payment plan"
        member_url    = ctx.get("member_url") or ""
        was_suspended = bool(ctx.get("was_suspended"))
        progress      = _progress_line(
            ctx.get("installments_paid"), ctx.get("installments_expected"),
        )

        if was_suspended:
            subject = "Payment fixed — access restored"
            opening = (
                f"The overdue payment on your payment plan for {experience} "
                "has been recovered, and your access is active again."
            )
        else:
            subject = "Payment fixed — nothing more to do"
            opening = (
                f"The overdue payment on your payment plan for {experience} "
                "has been recovered. Your access remains active."
            )
        progress_line = (
            f"{progress}. The plan continues as scheduled." if progress
            else "The plan continues as scheduled."
        )

        body_text = (
            f"{greeting}\n\n"
            f"{opening}\n\n"
            f"{progress_line}\n\n"
            f"Open {experience}:\n{member_url}"
        )
        body_html = render_email_shell(
            db=db,
            preheader=opening,
            heading=subject,
            greeting=greeting,
            body_paragraphs=[opening, progress_line],
            action=(f"Open {experience}", member_url),
            show_preferences_link=_SHOW_PREFS,
        )
        return RenderedPayload(
            to="",
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            metadata={"notification_type": "payment_recovered"},
        )


@template_for(_EVENT_PAYMENT_RECOVERED, CHANNEL_IN_APP)
class PaymentRecoveredInAppTemplate:
    key = "payment.recovered.in_app"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx           = recipient.template_context
        experience    = (ctx.get("experience_name") or "").strip() or "your payment plan"
        member_url    = ctx.get("member_url") or ""
        was_suspended = bool(ctx.get("was_suspended"))
        body = (
            "Payment recovered — access is active again."
            if was_suspended
            else "Payment recovered — nothing more to do."
        )
        return RenderedPayload(
            to="",
            subject=f"Payment fixed — {experience}",
            body_text=body,
            metadata={
                "notification_type": "payment_recovered",
                "url": member_url,
            },
        )


# ---------------------------------------------------------------------------
# purchase.plan_completed — final scheduled instalment succeeded
# ---------------------------------------------------------------------------


@template_for(_EVENT_PLAN_COMPLETED, CHANNEL_EMAIL_TRANSACTIONAL)
class PurchasePlanCompletedEmailTemplate:
    key = "purchase.plan_completed.email_transactional"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        greeting   = _greeting(ctx.get("first_name"))
        experience = (ctx.get("experience_name") or "").strip() or "your payment plan"
        member_url = ctx.get("member_url") or ""
        total      = _fmt_amount(ctx.get("total_paid_cents"), ctx.get("currency"))
        expected   = ctx.get("installments_expected")

        subject = f"Your payment plan for {experience} is complete"

        opening = (
            f"You’ve made your final payment on the payment plan for "
            f"{experience}."
        )
        summary_line = ""
        if isinstance(expected, int) and expected > 0:
            summary_line = (
                f"All {expected} payments received"
                + (f" — {total} in total." if total else ".")
            )
        elif total:
            summary_line = f"{total} received in total."

        closing = (
            "No further scheduled payments will be taken. Your access "
            "continues according to what the purchase includes."
        )

        body_text = (
            f"{greeting}\n\n"
            f"{opening}\n\n"
            + (f"{summary_line}\n\n" if summary_line else "")
            + f"{closing}\n\n"
            f"Open {experience}:\n{member_url}\n\n"
            "Thank you for being part of Fresh Collective."
        )
        body_html = render_email_shell(
            db=db,
            preheader=opening,
            heading=subject,
            greeting=greeting,
            # Empty paragraphs are dropped by the shell, so the optional
            # summary line needs no conditional here.
            body_paragraphs=[opening, summary_line, closing],
            action=(f"Open {experience}", member_url),
            signoff="Thank you for being part of Fresh Collective.",
            show_preferences_link=_SHOW_PREFS,
        )
        return RenderedPayload(
            to="",
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            metadata={"notification_type": "purchase_plan_completed"},
        )


@template_for(_EVENT_PLAN_COMPLETED, CHANNEL_IN_APP)
class PurchasePlanCompletedInAppTemplate:
    key = "purchase.plan_completed.in_app"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        experience = (ctx.get("experience_name") or "").strip() or "your payment plan"
        member_url = ctx.get("member_url") or ""
        return RenderedPayload(
            to="",
            subject=f"Payment plan complete — {experience}",
            body_text=(
                "You’ve made your final payment. No further payments will "
                "be taken."
            ),
            metadata={
                "notification_type": "purchase_plan_completed",
                "url": member_url,
            },
        )


# ---------------------------------------------------------------------------
# purchase.refunded — a refund Stripe has actually settled
# ---------------------------------------------------------------------------


_EVENT_REFUNDED = "purchase.refunded"


def _refund_subject_item(ctx: dict) -> str:
    """What was refunded, in the member's words. Falls back through
    item → collective → a neutral noun, never an internal id."""
    item = (ctx.get("item_name") or "").strip()
    if item:
        return item
    collective = (ctx.get("collective_name") or "").strip()
    if collective:
        return collective
    return "your purchase"


@template_for(_EVENT_REFUNDED, CHANNEL_EMAIL_TRANSACTIONAL)
class PurchaseRefundedEmailTemplate:
    key = "purchase.refunded.email_transactional"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        greeting   = _greeting(ctx.get("first_name"))
        what       = _refund_subject_item(ctx)
        amount     = _fmt_amount(ctx.get("amount_cents"), ctx.get("currency"))
        collective = (ctx.get("collective_name") or "").strip()
        is_full    = bool(ctx.get("is_full_refund"))

        subject = f"Your refund for {what} has been processed"

        opening = (
            f"We\u2019ve processed a refund of {amount} for {what}."
            if amount else f"We\u2019ve processed a refund for {what}."
        )
        if collective and collective != what:
            opening += f" This was part of {collective}."

        # Partial vs full is a materially different fact for the member.
        scope = (
            "This refunds the full amount you paid."
            if is_full
            else "This is a partial refund — the rest of your payment stands."
        )

        # The one thing members ask about, and the one thing Fresh
        # Collective does not control.
        timing = (
            "How quickly it appears is up to your bank or card provider, "
            "and can take several business days. There\u2019s nothing you need "
            "to do in the meantime."
        )

        body_text = (
            f"{greeting}\n\n{opening}\n\n{scope}\n\n{timing}"
        )
        body_html = render_email_shell(
            db=db,
            preheader=opening,
            heading=subject,
            greeting=greeting,
            body_paragraphs=[opening, scope, timing],
            show_preferences_link=_SHOW_PREFS,
        )
        return RenderedPayload(
            to="",
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            metadata={"notification_type": "purchase_refunded"},
        )


@template_for(_EVENT_REFUNDED, CHANNEL_IN_APP)
class PurchaseRefundedInAppTemplate:
    key = "purchase.refunded.in_app"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx    = recipient.template_context
        what   = _refund_subject_item(ctx)
        amount = _fmt_amount(ctx.get("amount_cents"), ctx.get("currency"))
        return RenderedPayload(
            to="",
            subject=f"Refund processed \u2014 {what}",
            body_text=(
                f"A refund of {amount} is on its way back to your payment method."
                if amount else
                "A refund is on its way back to your payment method."
            ),
            metadata={"notification_type": "purchase_refunded"},
        )


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# purchase.collected_not_delivered — F2: paid, and got nothing
# ---------------------------------------------------------------------------
#
# The hardest message in this file to get right, because three
# plausible sentences are all forbidden:
#
#   "We've refunded you"        — no refund has been issued. A webhook
#                                 does not move money back.
#   "Nothing further will be
#    charged"                   — only true when the provider confirmed
#                                 the cancellation, which can fail.
#   "You were removed from X"   — a creator's moderation decision,
#                                 never disclosed in a billing email.
#
# What is left is narrow and that is the point: we have your money, you
# have nothing, we know, and a person is dealing with it. The one
# instruction is not to buy again — because a second payment would
# land in the same place as the first.

_EVENT_COLLECTED_NOT_DELIVERED = "purchase.collected_not_delivered"


@template_for(_EVENT_COLLECTED_NOT_DELIVERED, CHANNEL_EMAIL_TRANSACTIONAL)
class CollectedNotDeliveredEmailTemplate:
    key = "purchase.collected_not_delivered.email_transactional"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        greeting   = _greeting(ctx.get("first_name"))
        experience = (
            (ctx.get("experience_name") or "").strip() or "your purchase"
        )
        amount     = _fmt_amount(ctx.get("amount_cents"), ctx.get("currency"))

        subject = "We need to sort out your payment"

        opening = (
            f"Your payment for {experience} went through, but we weren't "
            "able to complete the purchase."
        )
        # The amount is included only when we have it. Stating a figure
        # we are unsure of would be worse than stating none.
        state = (
            (
                f"We've received {amount} and no access has been granted. "
                "The payment hasn't been refunded."
                if amount else
                "We've received your payment and no access has been "
                "granted. The payment hasn't been refunded."
            )
        )
        # Conditional, and never softened. If the provider cancellation
        # failed the schedule genuinely is still live, and the member is
        # better served by silence on the point than by a promise that
        # turns out to be false next week.
        # Present only on a confirmed cancellation. Phrased as a
        # completed action on *their* schedule rather than a promise
        # about the future: "no further payments will be taken" is a
        # prediction we cannot make if the cancellation later has to
        # be redone, whereas "your remaining scheduled payments have
        # been cancelled" states what was done. When the provider
        # refused, the sentence is absent entirely — not softened.
        stopped = (
            "Your remaining scheduled payments have been cancelled."
            if ctx.get("further_payments_stopped") else None
        )
        next_step = (
            "We're reviewing this now and will be in touch with what "
            "happens next. Please don't try to buy it again in the "
            "meantime — it would run into the same problem, and we'd "
            "then have two payments to sort out instead of one."
        )

        paragraphs = [p for p in (opening, state, stopped, next_step) if p]
        body_text = greeting + "\n\n" + "\n\n".join(paragraphs)
        body_html = render_email_shell(
            db=db,
            preheader=opening,
            heading=subject,
            greeting=greeting,
            body_paragraphs=paragraphs,
            action=None,
            show_preferences_link=_SHOW_PREFS,
        )
        return RenderedPayload(
            to="",
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            metadata={"notification_type": "collected_not_delivered"},
        )


@template_for(_EVENT_COLLECTED_NOT_DELIVERED, CHANNEL_IN_APP)
class CollectedNotDeliveredInAppTemplate:
    key = "purchase.collected_not_delivered.in_app"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        experience = (
            (ctx.get("experience_name") or "").strip() or "your purchase"
        )
        return RenderedPayload(
            to="",
            subject=f"Payment needs sorting out — {experience}",
            body_text=(
                "Your payment went through but the purchase couldn't be "
                "completed. No access has been granted and nothing has "
                "been refunded yet. We're reviewing it and will be in "
                "touch."
            ),
            metadata={
                "notification_type": "collected_not_delivered",
            },
        )


# purchase.first_payment_failed — the plan never started
# ---------------------------------------------------------------------------
#
# Tone note. This must not read like the dunning email
# (``payment.instalment_failed``), which reassures a member that their
# access continues. Here nothing started: no access, no charge, no
# retry pending. The member's only route forward is to try the offer
# again, which Rule D has already unblocked for them.


_EVENT_FIRST_PAYMENT_FAILED = "purchase.first_payment_failed"


@template_for(_EVENT_FIRST_PAYMENT_FAILED, CHANNEL_EMAIL_TRANSACTIONAL)
class FirstPaymentFailedEmailTemplate:
    key = "purchase.first_payment_failed.email_transactional"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        greeting   = _greeting(ctx.get("first_name"))
        experience = (ctx.get("experience_name") or "").strip() or "your payment plan"
        retry_url  = ctx.get("retry_url") or ""

        subject = "Your payment didn't go through"

        opening = (
            f"We couldn't process the first payment for {experience}, so "
            "your payment plan hasn't started."
        )
        # The three reassurances, stated plainly. "You haven't been
        # charged" is the one members most need and most doubt.
        state = (
            "No access has been activated and you haven't been charged."
        )
        # Never promise an automatic retry — FIP4A cancels the schedule,
        # so nothing further will happen on its own.
        next_step = (
            "Whenever you're ready, you can go back to the offer and start "
            "the plan again."
        )

        body_text = (
            f"{greeting}\n\n{opening}\n\n{state}\n\n{next_step}"
            + (f"\n\nTry payment again:\n{retry_url}" if retry_url else "")
        )
        body_html = render_email_shell(
            db=db,
            preheader=opening,
            heading=subject,
            greeting=greeting,
            body_paragraphs=[opening, state, next_step],
            action=("Try payment again", retry_url) if retry_url else None,
            show_preferences_link=_SHOW_PREFS,
        )
        return RenderedPayload(
            to="",
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            metadata={"notification_type": "first_payment_failed"},
        )


@template_for(_EVENT_FIRST_PAYMENT_FAILED, CHANNEL_IN_APP)
class FirstPaymentFailedInAppTemplate:
    key = "purchase.first_payment_failed.in_app"
    version = "v1"

    def render(
        self, db: Session, event: CommunicationEvent, recipient: ResolvedRecipient,
    ) -> RenderedPayload:
        ctx        = recipient.template_context
        experience = (ctx.get("experience_name") or "").strip() or "your payment plan"
        return RenderedPayload(
            to="",
            subject=f"Payment didn't go through — {experience}",
            body_text=(
                "Your payment plan hasn't started and you haven't been "
                "charged. You can try again when you're ready."
            ),
            metadata={
                "notification_type": "first_payment_failed",
                "url": ctx.get("retry_url"),
            },
        )
