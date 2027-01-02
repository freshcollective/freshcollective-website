"""Event type registry — resolves ``event_type`` to (topic, default priority).

The category is derived from the topic via
``TOPIC_TO_CATEGORY`` in ``categories.py``. Adding a new event type
requires adding it here; a new topic requires an accompanying migration.

Milestone 1 seeds a small, representative slice of the ~60 event types
inventoried in the architecture doc — enough to exercise ``emit()`` and
the admin surface. Later milestones will grow this table as each domain
subsystem cuts over.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.comms.categories import (
    PRIORITY_IMMEDIATE,
    PRIORITY_SCHEDULED,
    PRIORITY_SILENT,
    PriorityType,
    TOPIC_ACCOUNT,
    TOPIC_COLLECTIVE_UPDATES,
    TOPIC_COLLECTIVE_WELCOME,
    TOPIC_CONVERSATIONS,
    TOPIC_CREATOR_BROADCASTS,
    TOPIC_DIRECT_MESSAGES,
    TOPIC_GATHERINGS,
    TOPIC_MODERATION,
    TOPIC_PATHWAYS,
    TOPIC_PURCHASES,
    TOPIC_SECURITY,
    TOPIC_TO_CATEGORY,
)


@dataclass(frozen=True)
class EventDefinition:
    """Declarative registration for a communication-worthy event.

    * ``event_type``       — the dotted namespace key domain code emits.
    * ``topic``            — the internal topic; must exist in
                             ``communication_topics``.
    * ``default_priority`` — pacing hint applied at emit time. Individual
                             recipients may override in later milestones.
    """

    event_type: str
    topic: str
    default_priority: PriorityType


# Seed slice — sized for Milestone 1. Grows as domain code migrates.
_EVENT_DEFINITIONS: tuple[EventDefinition, ...] = (
    # Account & security
    EventDefinition("account.created",                    TOPIC_ACCOUNT,   PRIORITY_SILENT),
    # Fires once per new signup, after the User row is committed. Only
    # emit site: ``auth/routes.py::signup`` (and the same helper reused
    # by ``purchases/routes.py::claim_with_signup``). Deliberately NOT
    # in TRANSACTIONAL_EVENT_TYPES: a greeting is not a security
    # message, a receipt or an access-state change, so a member who
    # would rather not have one may say so. Default-enabled, so one
    # still arrives unless they do.
    EventDefinition("account.welcome_after_signup",       TOPIC_ACCOUNT,   PRIORITY_IMMEDIATE),
    # SEC-009 — the sole email a new unverified account receives at
    # signup. Warm + welcoming, primary CTA "verify your email".
    # The existing ``account.welcome_after_signup`` above fires
    # AFTER successful verification so a new account gets exactly
    # two account emails across its lifetime: verify → welcome.
    # Event-locked (TRANSACTIONAL_EVENT_TYPES) — an account that
    # cannot confirm itself is an account nobody can use, so no
    # preference reaches this one.
    EventDefinition("account.email_verification_requested", TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    EventDefinition("account.password_reset_requested",   TOPIC_SECURITY,  PRIORITY_IMMEDIATE),
    EventDefinition("account.password_reset_completed",   TOPIC_SECURITY,  PRIORITY_IMMEDIATE),

    # Collective membership
    # Stage 1 (Notifications): was ``PRIORITY_SILENT`` with no resolver
    # and no template, on a topic absent from ``comms_live_topics`` —
    # four independent blocks, which is why a genuine EMBODY join on
    # 1 January 2027 told the creator nothing. The registry's own note
    # explained the reasoning: it existed "for the activity record
    # rather than for mail", because a creator was assumed to learn of
    # new members through sales. A free-to-join Collective never makes
    # one.
    EventDefinition("collective.membership.joined",       TOPIC_COLLECTIVE_UPDATES, PRIORITY_IMMEDIATE),
    # Stage 1 §2 — somebody asked to join a private Collective and is
    # waiting on an answer. Same topic as the join it hopes to become,
    # because it is the same awareness; immediate, because the person
    # who asked is waiting and cannot do anything else until a leader
    # acts. Unlike a join this is not exactly-once per person forever:
    # a declined request may legitimately be made again.
    EventDefinition("collective.access_request.received",  TOPIC_COLLECTIVE_UPDATES, PRIORITY_IMMEDIATE),
    # The Collective's own welcome, sent once to each person the first
    # time they become an active member — however they arrived. Distinct
    # from ``membership.joined`` above: that one goes to the Collective's
    # leaders, this one to the member.
    #
    # Deliberately NOT in TRANSACTIONAL_EVENT_TYPES. It is a greeting,
    # not a receipt, a deadline or a security instruction, so a member
    # who has quietened welcome mail should not be forced to receive it.
    #
    # Its own topic and its own category, seeded by migration 165.
    #
    # Every existing category refuses this email, each for a different
    # reason — measured end to end, routing a welcome for a member on
    # default settings:
    #
    #   collective_updates -> community        state=recorded
    #   creator_broadcasts -> creator_updates  state=suppressed/no_consent
    #   account            -> account          state=sent
    #
    # ``community`` seeds (email_transactional, default_enabled=False),
    # and raising it is not available: post and comment notifications
    # share that category and their topic is already live, so it would
    # email every member about every post. ``creator_updates`` is gated
    # on ``creator_broadcast`` consent, which a new member has never
    # given — the gate reads a missing row as refusal, so it would have
    # swapped one silent failure for an identical one. ``account``
    # delivers, but only by accident of its defaults, and it would tell
    # members that a Collective's welcome is an account matter.
    #
    # A dedicated topic also keeps the rollout flag honest: adding
    # ``collective_welcome`` to COMMS_LIVE_TOPICS turns on this event
    # and nothing else, where ``collective_updates`` would have carried
    # three silent membership events along with it.
    EventDefinition("collective.membership.welcome",      TOPIC_COLLECTIVE_WELCOME, PRIORITY_IMMEDIATE),
    EventDefinition("collective.membership.left",         TOPIC_COLLECTIVE_UPDATES, PRIORITY_SILENT),
    EventDefinition("collective.membership.role_changed", TOPIC_COLLECTIVE_UPDATES, PRIORITY_SILENT),
    # A creator has sent an invitation email to a prospective member.
    # Fires when the operator clicks "Send" on a draft invitation in
    # Creator Studio (POST /api/creator/spaces/{slug}/invitations/{id}/send).
    # Registered under TOPIC_ACCOUNT (not COLLECTIVE_UPDATES) because
    # this is an entry/account transactional email whose delivery must
    # not be preference-gated by the *inviter's* CATEGORY_COMMUNITY
    # preferences (the invitee is external and typically has no user
    # record yet). Event-locked as well — see the note beside
    # ``collective.invitation.sent`` in TRANSACTIONAL_EVENT_TYPES for
    # why the inviter's preference must not reach it.
    EventDefinition("collective.invitation.sent",         TOPIC_ACCOUNT,            PRIORITY_IMMEDIATE),

    # Community
    EventDefinition("community.post.published",           TOPIC_CONVERSATIONS,      PRIORITY_IMMEDIATE),
    EventDefinition("community.comment.created",          TOPIC_CONVERSATIONS,      PRIORITY_IMMEDIATE),
    EventDefinition("community.mention.created",          TOPIC_CONVERSATIONS,      PRIORITY_IMMEDIATE),

    # Direct messages
    EventDefinition("dm.message.sent",                    TOPIC_DIRECT_MESSAGES,    PRIORITY_IMMEDIATE),

    # Gatherings
    EventDefinition("gathering.booking.confirmed",        TOPIC_GATHERINGS,         PRIORITY_IMMEDIATE),
    EventDefinition("gathering.reminder.24h",             TOPIC_GATHERINGS,         PRIORITY_SCHEDULED),
    EventDefinition("gathering.reminder.1h",              TOPIC_GATHERINGS,         PRIORITY_SCHEDULED),
    EventDefinition("gathering.cancelled",                TOPIC_GATHERINGS,         PRIORITY_IMMEDIATE),
    # One member action (or one creator action) that books SEVERAL
    # gatherings at once — booking a whole Series, or a creator adding a
    # member to a run of recurring sessions. One summary email, never
    # one per occurrence. See ``services/gathering_booking_emit.py``.
    EventDefinition("gathering.multi_booking.confirmed",  TOPIC_GATHERINGS,         PRIORITY_IMMEDIATE),

    # Pathways
    # Publication announcements for Gatherings and Series. On the
    # gatherings topic, beside the booking and reminder events, because
    # that is the category a member reasons about — and it means a
    # member who has quietened Gatherings is quiet for these too.
    #
    # Deliberately NOT event-locked: an announcement is exactly the
    # kind of message somebody should be able to switch off, unlike a
    # cancellation notice.
    EventDefinition("gathering.published",                TOPIC_GATHERINGS,         PRIORITY_IMMEDIATE),
    EventDefinition("series.published",                   TOPIC_GATHERINGS,         PRIORITY_IMMEDIATE),
    # A run of Gatherings generated together and published without a
    # formal Series — Kelly's Women's Circle on the first Friday of
    # each month. One announcement for the whole schedule, keyed to
    # the ``recurrence_series_id``, never one per occurrence.
    #
    # The third member of the publication family, and the reason it
    # exists: the occurrence-level refusal in
    # ``publication_announcement._belongs_to_series`` correctly stops
    # twelve emails, and nothing used to pick the batch up afterwards,
    # so publishing a recurring schedule told nobody.
    #
    # Distinct from ``series.published``, which announces a formal
    # ``EventSeries`` — a connected experience with its own page and
    # payment options. A recurrence is a set of independent
    # Gatherings, each booked and paid for on its own, and the copy
    # says so. A batch that *does* carry a ``series_id`` is refused
    # here and announced by the Series instead, so the two can never
    # both fire for the same Gatherings.
    #
    # Not event-locked, for the same reason as the two above.
    EventDefinition("gathering.recurrence.published",     TOPIC_GATHERINGS,         PRIORITY_IMMEDIATE),
    EventDefinition("pathway.published",                  TOPIC_PATHWAYS,           PRIORITY_IMMEDIATE),
    EventDefinition("pathway.step_added",                 TOPIC_PATHWAYS,           PRIORITY_IMMEDIATE),
    EventDefinition("pathway.enrolment.completed",        TOPIC_PATHWAYS,           PRIORITY_IMMEDIATE),

    # Purchases & subscriptions — member-facing money/access lifecycle.
    # ``purchase.completed`` covers both a successful single payment and
    # the successful FIRST payment of a finite Payment Plan; the template
    # branches on ``payment_mode`` in the payload. Later successful
    # instalments do NOT re-fire this event.
    EventDefinition("purchase.completed",                 TOPIC_PURCHASES,          PRIORITY_IMMEDIATE),
    # Fires on the ``active → payment_problem`` transition inside
    # ``finite_plan_lifecycle.handle_invoice_failed_for_plan``. The grace
    # window opens atomically with the failure, so there is intentionally
    # NO separate "grace_started" event — payload carries
    # ``grace_expires_at`` for the copy. Replays and cascading same-grace
    # failures do not re-fire (guarded by the domain transition itself).
    EventDefinition("payment.instalment_failed",          TOPIC_PURCHASES,          PRIORITY_IMMEDIATE),
    # Fires on the ``payment_problem → suspended`` transition inside
    # ``finite_plan_lifecycle._suspend_plan_and_access`` (invoked by the
    # reconciler when grace elapses). One event per genuine suspension.
    EventDefinition("access.suspended",                   TOPIC_PURCHASES,          PRIORITY_IMMEDIATE),
    # Fires on ``{payment_problem, suspended} → active`` inside
    # ``finite_plan_lifecycle.record_later_successful_instalment`` when
    # a non-final instalment lands. Payload carries ``was_suspended`` so
    # the template distinguishes "access remains active" (grace recovery)
    # from "access is active again" (post-suspension recovery). Suppressed
    # when the recovery happens on the final instalment — the completion
    # email covers that member moment instead.
    EventDefinition("payment.recovered",                  TOPIC_PURCHASES,          PRIORITY_IMMEDIATE),
    # Fires when ``installments_paid >= installments_expected`` and the
    # plan transitions to ``completed`` inside
    # ``finite_plan_lifecycle.record_later_successful_instalment``. One
    # event per plan for its whole lifetime.
    EventDefinition("purchase.plan_completed",            TOPIC_PURCHASES,          PRIORITY_IMMEDIATE),
    # The other side of a purchase: the Collective's leaders hear that
    # someone bought access to what they run. Emitted once per meaningful
    # purchase, never once per entitlement or per Gathering booking — a
    # Term pass fans out into dozens of bookings and is still one sale.
    # See ``services/purchase_lifecycle_emit.emit_purchase_received_creator``.
    #
    # Event-locked, like every purchase event beside it: a sale in your
    # own Collective is a money notification, which is what the lock is
    # for. Worth stating the trade-off rather than leaving it implicit —
    # a Creator cannot quieten these, so if high-volume Creators ever
    # want that, it is a deliberate preference decision, not an
    # oversight.
    EventDefinition("collective.purchase.received",        TOPIC_PURCHASES,          PRIORITY_IMMEDIATE),
    # A refund Stripe has actually settled. Emitted from
    # ``webhooks/refund_handlers.py`` on ``charge.refunded``, which
    # Stripe fires only AFTER a refund succeeds — never on a refund
    # merely being requested. Fires once per genuine increase in the
    # charge's cumulative refunded amount, so a partial refund followed
    # by a second partial produces two events, and a duplicate webhook
    # delivery produces none.
    EventDefinition("purchase.refunded",                  TOPIC_PURCHASES,          PRIORITY_IMMEDIATE),
    # FIP4A — the very first instalment of a payment plan was declined,
    # so the plan never started. Distinct from
    # ``payment.instalment_failed``, which tells a member with LIVE
    # access that a later payment failed and their access continues
    # during grace. Here the opposite is true: nothing started, no
    # access was granted, nothing was charged, and the provider
    # schedule has been cancelled. Emitted from the shared termination
    # helper so both the synchronous card-decline and the asynchronous
    # ``invoice.payment_failed`` path are covered.
    EventDefinition("purchase.first_payment_failed",      TOPIC_PURCHASES,          PRIORITY_IMMEDIATE),
    # F2 — Stripe collected, and Fresh Collective could not deliver.
    #
    # The member became ineligible between starting a payment plan and
    # its first invoice clearing, so the money was taken and no grants
    # were written at all. Deliberately its own event, because both
    # neighbours would be false here:
    #
    # * ``purchase.first_payment_failed`` says nothing was charged —
    #   the opposite of what happened;
    # * ``collective.membership.purchase_undeliverable`` says a refund
    #   is on its way, and no refund is issued automatically. A webhook
    #   does not get to move money back; an operator decides.
    #
    # So this one says only what is true: we took the payment, we could
    # not complete the purchase, nobody has been given access, and a
    # human will be in touch. It never names *why* the member became
    # ineligible — that is a creator's moderation decision and not
    # something a billing email discloses.
    EventDefinition("purchase.collected_not_delivered",   TOPIC_PURCHASES,          PRIORITY_IMMEDIATE),
    # Creator platform-plan activation (Fresh Collective Creator /
    # Creator Portfolio tiers). Registered under TOPIC_ACCOUNT rather
    # than TOPIC_SUBSCRIPTIONS because this is a transactional
    # lifecycle email that must not be preference-gated — it is
    # event-locked in TRANSACTIONAL_EVENT_TYPES, matching the creator
    # subscription emails below. Emitted from ``creator/plan_activation.py``
    # for genuine inactive→active transitions only (the idempotent
    # no-op path returns ``was_noop=True`` and the emit site skips).
    EventDefinition("creator.plan_activated",             TOPIC_ACCOUNT,            PRIORITY_IMMEDIATE),

    # Creator monthly Stripe subscription lifecycle. Same TOPIC_ACCOUNT
    # + immediate priority as plan_activated, and event-locked for the
    # same reason — every one of these is a "your billing state has
    # changed" message that must not be preference-gated, and the
    # Account category no longer locks anything on its behalf.
    # Emitted from the creator-billing
    # webhook handlers (see ``app/webhooks/creator_billing_handlers.py``).
    EventDefinition("creator.subscription.payment_failed",         TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    EventDefinition("creator.subscription.recovered",              TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    EventDefinition("creator.subscription.cancellation_scheduled", TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    EventDefinition("creator.subscription.cancelled",              TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),

    # ── Paid Collective membership ───────────────────────────────────
    # The member's own money and access, addressed to the person whose
    # money and access it is. The creator is never a recipient: what
    # they see is their Payments received ledger, and the rest of a
    # member's billing is not theirs to be told.
    #
    # Split across two topics on purpose, mirroring the creator
    # subscription family exactly. A receipt for something bought is a
    # purchase; a change in billing *state* is an account notice. Both
    # topics are already live, so this family needs no new topic and no
    # change to ``comms_live_topics``.
    EventDefinition("collective.membership.purchased",   TOPIC_PURCHASES, PRIORITY_IMMEDIATE),
    EventDefinition("collective.membership.renewed",     TOPIC_PURCHASES, PRIORITY_IMMEDIATE),
    EventDefinition("collective.membership.payment_failed",         TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    EventDefinition("collective.membership.cancellation_scheduled", TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    EventDefinition("collective.membership.ended",                  TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    EventDefinition("collective.membership.reactivated",            TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    # Distinct from ``reactivated`` on purpose. Reactivated means
    # access came *back* after a lapse; this member never lost it —
    # they simply turned renewal on again before their period ran
    # out. Telling them their access had been restored would invent
    # an interruption that never happened.
    EventDefinition("collective.membership.renewal_resumed",        TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    # Stage 5A.4d — approved to join, and the fee is still owed.
    #
    # An account notice rather than a purchase: no money has moved yet,
    # which is the whole subject of the message. It is the answer to a
    # request this person made, so it belongs to the family that
    # answers them rather than to the billing receipts.
    EventDefinition("collective.membership.join_approved_awaiting_payment",
                    TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    # Stage 5A.4f — bought, and we could not deliver it. Says the
    # refund is **on its way**, never that it has landed; the
    # confirmation is ``purchase.refunded``, emitted when Stripe
    # settles it.
    EventDefinition("collective.membership.purchase_undeliverable",
                    TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    # A card change is a security-sensitive account event, not a
    # purchase: no money moves, but somebody who did not make the
    # change needs to find out that it happened.
    EventDefinition("collective.membership.payment_method_updated", TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    # Leaving is not the same as a membership running out, so it does
    # not reuse ``ended``: one is the member's own decision taken a
    # moment ago, the other is something that happened to them. The
    # follow-up exists because billing cancellation can outlive the
    # departure, and a member told "we are still finalising it" is
    # owed the sentence that closes it.
    EventDefinition("collective.membership.voluntary_departure",    TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),
    EventDefinition("collective.membership.departure_billing_stopped", TOPIC_ACCOUNT, PRIORITY_IMMEDIATE),

    # Creator updates (broadcasts internally, "Updates" to members)
    EventDefinition("creator.update.sent",                TOPIC_CREATOR_BROADCASTS, PRIORITY_IMMEDIATE),

    # Moderation / safety
    EventDefinition("moderation.action.applied",          TOPIC_MODERATION,         PRIORITY_IMMEDIATE),

    # ── Diagnostics ─────────────────────────────────────────────────
    # Provider-path proof event. Emitted only by the dev-only
    # test-send endpoint (see /api/internal/comms/dev-test-send).
    # Reuses TOPIC_ACCOUNT so no new topic migration is needed —
    # the event is scoped by its dotted key, not by topic. Priority
    # is immediate so the diagnostic intent runs through the same
    # code path a real transactional email would.
    EventDefinition("diagnostics.provider_probe",         TOPIC_ACCOUNT,            PRIORITY_IMMEDIATE),
)


_BY_TYPE: dict[str, EventDefinition] = {d.event_type: d for d in _EVENT_DEFINITIONS}


# ---------------------------------------------------------------------------
# Transactional events — the delivery lock
# ---------------------------------------------------------------------------
#
# Membership is decided by one question, asked of the *recipient*:
#
#     Can they opt out of this email without losing a security
#     message, a receipt, a money- or access-state notification, or a
#     material change to something they booked or bought?
#
# When the answer is no, the event is listed here and its delivery
# stops depending on a preference. This is a statement about reach,
# and it is deliberately separate from whether an admin may edit the
# copy: ``gathering.cancelled`` is fully editable and fully locked,
# ``account.welcome_after_signup`` is editable and not locked.
#
# Why the lock lives at the event level rather than the category
# level. ``communication_channel_defaults.is_locked`` locks a whole
# (category, channel) pair. Locking Gatherings that way to protect a
# cancellation notice would drag reminders along with it, and a
# reminder is exactly the kind of message a member should be able to
# quieten. The same reasoning emptied the Account category lock:
# migration 133 removed it precisely because every Account email that
# needed protecting is named below, and the one that did not — the
# welcome note — should not have been swept up. Purchases remains a
# locked category, so its events are belt-and-braces there; that lock
# is a seed row a future migration could reasonably revisit, and the
# guarantee these emails need should not rest on it. Listing them
# makes the promise explicit, survives a category-policy change, and
# is what the World Management inventory reads to tell an admin
# whether a member can switch an email off.
#
# What the lock does NOT do — see ``routing/decision.py``:
#   * it does not bypass hard-bounce or complaint suppression;
#   * it does not bypass the consent gates;
#   * it does not make the category itself locked, so
#     ``set_preference`` still accepts overrides for Gatherings and
#     those overrides still govern every other gathering event.
TRANSACTIONAL_EVENT_TYPES: frozenset[str] = frozenset({
    # ── Security and account entry ───────────────────────────────────
    # The member is mid-flow and waiting. A preference cannot be
    # allowed to strand someone outside their own account.
    "account.email_verification_requested",
    "account.password_reset_requested",
    # The recipient is a prospective member who usually has no account
    # and therefore no preferences at all. The preference the pipeline
    # would consult belongs to the *inviter* (see
    # ``routing/resolvers/collective.py``, which threads the inviter's
    # user_id through because the pipeline needs a real one) — so
    # without this lock a creator quietening their own Account email
    # would silence invitations addressed to other people, and a
    # digest cadence on the inviter would divert an invitation into
    # the inviter's own digest, where the invitee would never see it.
    "collective.invitation.sent",

    # ── Gatherings ───────────────────────────────────────────────────
    # Receipts for something the member just booked, and the one
    # message that tells them a thing they booked is not happening.
    # Reminders stay preference-controlled.
    "gathering.booking.confirmed",
    "gathering.multi_booking.confirmed",
    "gathering.cancelled",

    # ── Member money and access ──────────────────────────────────────
    # Purchase receipts, refund confirmations, and every transition of
    # the payment-plan lifecycle. Each states what was charged or what
    # access the member now has; several state a deadline the member
    # must act on.
    "purchase.completed",
    "purchase.refunded",
    "purchase.first_payment_failed",
    "purchase.plan_completed",
    "payment.instalment_failed",
    "payment.recovered",
    "access.suspended",

    # ── The creator side of a sale ───────────────────────────────────
    # A Creator being told that someone bought access to what they run
    # is the same class of fact as the member's receipt, and the reason
    # this work exists: the first real EMBODY signup succeeded and
    # nobody was told.
    "collective.purchase.received",

    # ── Creator plan billing ─────────────────────────────────────────
    # The creator's own subscription state: activated, failing,
    # recovered, ending, ended. Money and access, addressed to the
    # person whose money and access it is.
    "creator.plan_activated",
    "creator.subscription.payment_failed",
    "creator.subscription.recovered",
    "creator.subscription.cancellation_scheduled",
    "creator.subscription.cancelled",

    # ── Paid Collective membership ───────────────────────────────────
    # Transactional for the same reason the creator family is: every
    # one of these is "your money or your access has changed", and a
    # preference that could silence a failed-payment notice would leave
    # somebody losing access without warning.
    "collective.membership.purchased",
    "collective.membership.renewed",
    "collective.membership.payment_failed",
    "collective.membership.cancellation_scheduled",
    "collective.membership.ended",
    "collective.membership.reactivated",
    "collective.membership.renewal_resumed",
    "collective.membership.payment_method_updated",
    # The reply to somebody's own request to join. Silenceable by a
    # preference, it would strand the person it approves: they asked,
    # the creator said yes, and the only notice of it never arrives —
    # so they wait for access that is waiting on them.
    "collective.membership.join_approved_awaiting_payment",
    # Somebody's money was taken for something they did not get. A
    # preference must never be able to silence that.
    "collective.membership.purchase_undeliverable",
    # The same principle on the payment-plan side (F2): collected, not
    # delivered, and a human still has to resolve the money. If a
    # preference could silence this, the only person who does not know
    # their payment is stuck would be the person who made it.
    "purchase.collected_not_delivered",
    "collective.membership.voluntary_departure",
    "collective.membership.departure_billing_stopped",
})


# A typo here would fail silently — the event would simply never match
# and an essential email would stay preference-controlled. Catch it at
# import instead.
_UNREGISTERED_TRANSACTIONAL = TRANSACTIONAL_EVENT_TYPES - set(_BY_TYPE)
if _UNREGISTERED_TRANSACTIONAL:  # pragma: no cover — import-time guard
    raise RuntimeError(
        "TRANSACTIONAL_EVENT_TYPES names unregistered event types: "
        + ", ".join(sorted(_UNREGISTERED_TRANSACTIONAL))
    )


def is_transactional_event(event_type: str) -> bool:
    """True when this event is one the member cannot opt out of through
    ordinary category preferences — a security message, a receipt, a
    money- or access-state notification, or a material change to
    something they booked or bought."""
    return event_type in TRANSACTIONAL_EVENT_TYPES


def get_event_definition(event_type: str) -> EventDefinition | None:
    """Return the registered definition for an event type, or None if
    the type isn't registered. Callers of ``emit()`` receive a clear
    error rather than a None so this function stays quiet and testable.
    """
    return _BY_TYPE.get(event_type)


def registered_event_types() -> tuple[str, ...]:
    """Sorted tuple of every currently-registered event type. Useful
    for admin diagnostics and tests.
    """
    return tuple(sorted(_BY_TYPE.keys()))


def category_for_topic(topic: str) -> str:
    """Look up the member-facing category for an internal topic.

    Raises ``KeyError`` for unknown topics — a mismapping is a
    programming error, not a runtime edge case.
    """
    return TOPIC_TO_CATEGORY[topic]
