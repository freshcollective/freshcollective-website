"""What each email exposes to the World Management copy editor.

Every ``email_transactional`` template appears here exactly once, so the
admin list is the whole inventory and nothing is silently absent.
System-controlled templates are declared with **no slots at all** —
that is the guarantee, not a flag: an undeclared slot has no field, no
endpoint and no storage through which it could be reached.

Two conventions worth knowing before adding to this file.

**Defaults are templated strings, not f-strings.** A default may
contain ``{{merge_fields}}`` and is substituted by exactly the same
code path an override takes. A preview therefore cannot diverge from a
real send, and "reset to default" restores something that renders
identically to what shipped.

**Computed sentences are not slots.** Anything that pluralises, formats
money, formats a date, or assembles a list stays in the template as
code. Those are the sentences whose correctness depends on the data
rather than on taste, and a slot is the wrong shape for them — there is
no way for an admin to write one string that stays true across "1
session" and "8 sessions". Where that leaves a template with only a few
editable slots, it is classified ``PARTIAL`` and the locked notes say
why.
"""

from __future__ import annotations

from app.comms.templates.editable import (
    CATEGORY_ACCOUNT_LABEL,
    CATEGORY_COLLECTIVE_MANAGEMENT_LABEL,
    CATEGORY_COMMUNITY_LABEL,
    CATEGORY_GATHERINGS_LABEL,
    CATEGORY_MONEY_LABEL,
    EDITABLE,
    PARTIAL,
    SYSTEM,
    EditableSlot,
    MergeField,
    PreviewVariant,
    PreviewVariantOption,
    TemplateDeclaration,
    declare,
)


# ---------------------------------------------------------------------------
# Shared merge fields
# ---------------------------------------------------------------------------

F_COLLECTIVE = MergeField(
    "collective_name", "collective_name", "Still Water",
    "The Collective this relates to.",
)
F_GATHERING = MergeField(
    "gathering_name", "gathering_title", "Morning Sit",
    "The gathering's title.",
)
F_GATHERING_WHEN = MergeField(
    "gathering_when", "gathering_starts_at", "Friday 19 September at 9:00am",
    "Start time, already written in the Collective's timezone.",
)
F_INVITER = MergeField(
    "inviter_name", "inviter_name", "Sarah",
    "The creator who sent the invitation.",
)
F_PLAN = MergeField(
    "plan_label", "plan_name", "Creator Portfolio",
    "The creator-facing plan name.",
)
F_COMMENTER = MergeField(
    "commenter_name", "commenter_name", "Sarah", "Who replied.",
)
F_POST_TITLE = MergeField(
    "post_title", "post_title", "On stillness", "The post replied to.",
)
F_EXCERPT = MergeField(
    "excerpt", "excerpt", "A quiet thought.",
    "A short extract of what was written.",
)
F_PATHWAY = MergeField(
    "pathway_name", "pathway_title", "Beginning", "The pathway's title.",
)
F_SENDER = MergeField(
    "sender_name", "sender_name", "Sarah", "Who sent the message.",
)
F_EXPERIENCE = MergeField(
    "purchase_name", "experience_name", "Life in Alignment",
    "What was bought.",
)

F_BUYER = MergeField(
    "buyer_name", "buyer_name", "Rosalind Franklin",
    "The member who bought. Never an email address — resolved through "
    "the canonical naming ladder, so an unnamed member reads as "
    "\u201cMember\u201d.",
)

F_MEMBER_FIRST_NAME = MergeField(
    "member_first_name", "member_first_name", "Tom",
    "The new member's first name. Reads \u201cthere\u201d when they have "
    "not set one, so a greeting never addresses an empty space.",
)

F_JOINING_MEMBER = MergeField(
    "member_name", "member_name", "Rosalind Franklin",
    "The person who joined. Resolved at the moment they joined, so a "
    "later rename does not rewrite the notification — and never an "
    "email address.",
)
F_REQUESTER = MergeField(
    "requester_name", "requester_name", "Rosalind Franklin",
    "The person asking to join. Resolved when they asked, and never "
    "an email address — a private Collective's leader has not yet "
    "agreed to admit them, so nothing about them is disclosed beyond "
    "the name they chose to show.",
)

F_SERIES = MergeField(
    "series_name", "series_title", "Autumn Term",
    "The Gathering Series' title.",
)
F_SCHEDULE = MergeField(
    "schedule_name", "schedule_name", "Women's Circle",
    "The recurring schedule's name — what the creator called it, or "
    "the Gathering's own title when they named nothing.",
)
F_POST_AUTHOR = MergeField(
    "author_name", "author_name", "Kelly",
    "Who published the post.",
)
F_CHANNEL = MergeField(
    "channel_name", "channel_name", "Women's Circle",
    "The Conversations channel the post is in.",
)
F_CREATOR_NAME = MergeField(
    "creator_name", "creator_name", "Sarah",
    "Who runs this Collective. Empty when the Collective is "
    "platform-owned.",
)

F_PURCHASE_VERB = MergeField(
    "purchase_verb", "purchase_verb", "purchased",
    "How this kind of purchase reads \u2014 \u201cpurchased\u201d for an "
    "Offering, \u201cjoined\u201d for a Pathway or Series, "
    "\u201cbooked\u201d for a Gathering, \u201cadded\u201d for a free "
    "Offering. Resolved by Fresh Collective from what was bought.",
)

F_PURCHASE_SUFFIX = MergeField(
    "purchase_suffix", "purchase_suffix", "",
    "Finishes the sentence when the verb alone cannot \u2014 "
    "\u201c\u2026 to their collection\u201d for a free Offering. Empty "
    "for every paid purchase.",
)

F_AMOUNT = MergeField(
    "amount", "amount_display", "A$250",
    "What they paid, already formatted with its currency symbol. Empty "
    "when the amount is not known.",
)


# ---------------------------------------------------------------------------
# Preview variants
# ---------------------------------------------------------------------------
#
# One entry per real branch in a template's ``render``. These were read
# off the templates rather than guessed: ``added_by_creator`` in
# ``gatherings.py``, ``is_fresh_creator`` in ``account.py``,
# ``was_ticketed``, ``payment_mode``, ``was_suspended`` and
# ``is_full_refund``. A branch that only reflects whether a value
# happens to be present — a missing start time, an empty collective
# name, a one-item schedule — is data shape rather than a product state
# and gets no control.
#
# Each default matches the standing sample context, so a preview with
# no selection renders exactly what it rendered before variants existed.

V_BOOKING_SOURCE = PreviewVariant(
    variant_id="booking_source",
    label="Booking source",
    help_text="Who put the member in the gathering.",
    options=(
        PreviewVariantOption(
            "self_booked", "Member booked",
            {"added_by_creator": False}, is_default=True,
        ),
        PreviewVariantOption(
            "added_by_creator", "Added by creator",
            {"added_by_creator": True},
        ),
    ),
)

V_CREATOR_STATE = PreviewVariant(
    variant_id="creator_state",
    label="Creator state",
    help_text="Whether they have built a Collective yet.",
    options=(
        PreviewVariantOption(
            "returning", "Existing creator",
            {"is_fresh_creator": False}, is_default=True,
        ),
        PreviewVariantOption(
            "fresh", "New creator",
            {"is_fresh_creator": True},
        ),
    ),
)

V_TICKETING = PreviewVariant(
    variant_id="ticketing",
    label="Ticketing",
    help_text="A paid booking gets one extra paragraph about refunds.",
    options=(
        PreviewVariantOption(
            "paid", "Paid ticket",
            {"was_ticketed": True}, is_default=True,
        ),
        PreviewVariantOption(
            "free", "Free gathering",
            {"was_ticketed": False},
        ),
    ),
)

V_PAYMENT_MODE = PreviewVariant(
    variant_id="payment_mode",
    label="Payment mode",
    help_text="A plan's first payment reads differently from a single one.",
    options=(
        PreviewVariantOption(
            "plan", "Payment plan",
            {"payment_mode": "plan"}, is_default=True,
        ),
        PreviewVariantOption(
            "single", "Paid in full",
            {"payment_mode": "single"},
        ),
    ),
)

V_ACCESS_AT_RECOVERY = PreviewVariant(
    variant_id="access_state",
    label="Access when the payment landed",
    help_text="Whether the member had already lost access.",
    options=(
        PreviewVariantOption(
            "still_active", "Access stayed active",
            {"was_suspended": False}, is_default=True,
        ),
        PreviewVariantOption(
            "was_paused", "Access had paused",
            {"was_suspended": True},
        ),
    ),
)

V_REFUND_SCOPE = PreviewVariant(
    variant_id="refund_scope",
    label="Refund scope",
    options=(
        PreviewVariantOption(
            "partial", "Partial refund",
            {"is_full_refund": False}, is_default=True,
        ),
        PreviewVariantOption(
            "full", "Full refund",
            {"is_full_refund": True},
        ),
    ),
)


# ---------------------------------------------------------------------------
# Account
# ---------------------------------------------------------------------------
#
# Note on greetings. ``Hey friend,`` is a deliberate product decision:
# these two emails greet a brand-new account identically rather than
# echoing ``users.name``, which is unvalidated free text. The merge
# field for a member's name is therefore **not** offered here — making
# it available would let an override re-introduce the "Hi Creator"
# defect the greeting was changed to prevent.

declare(TemplateDeclaration(
    template_key="account.welcome_after_signup.email_transactional",
    event_type="account.welcome_after_signup",
    display_name="Welcome to Fresh Collective",
    category=CATEGORY_ACCOUNT_LABEL,
    audience="A new member, after they verify their email",
    classification=EDITABLE,
    merge_fields=(),
    slots=(
        EditableSlot("subject", "Subject", "Welcome to Fresh Collective",
                     multiline=False, max_length=120),
        EditableSlot("heading", "Heading", "Welcome to Fresh Collective",
                     multiline=False),
        EditableSlot("greeting", "Greeting", "Hey friend,", multiline=False,
                     help_text="Deliberately not personalised — see the note "
                               "on greetings in the code."),
        EditableSlot("preheader", "Inbox preview line",
                     "Your account is ready.", multiline=False, max_length=160,
                     help_text="The one-line summary shown next to the "
                               "subject in an inbox list."),
        EditableSlot("body.opening", "Opening",
                     "Welcome to Fresh Collective. Your account is ready."),
        EditableSlot("body.reassurance", "Reassurance",
                     "Fresh Collective is a calm, structured place to gather, "
                     "learn, and stay connected. Take your time — there's no "
                     "rush."),
        EditableSlot("cta_label", "Button label", "Sign in", multiline=False),
        EditableSlot("signoff", "Sign-off", "We're glad you're here.",
                     multiline=False),
    ),
    locked_notes=("The sign-in link is generated by Fresh Collective.",),
))

declare(TemplateDeclaration(
    template_key="account.email_verification_requested.email_transactional",
    event_type="account.email_verification_requested",
    display_name="Confirm your email",
    category=CATEGORY_ACCOUNT_LABEL,
    audience="Every new account, at signup",
    classification=PARTIAL,
    merge_fields=(),
    slots=(
        EditableSlot("subject", "Subject",
                     "Welcome to Fresh Collective — confirm your email",
                     multiline=False, max_length=120),
        EditableSlot("heading", "Heading", "Confirm your email",
                     multiline=False),
        EditableSlot("greeting", "Greeting", "Hey friend,", multiline=False),
        EditableSlot("preheader", "Inbox preview line",
                     "Confirm your email address so we know we can reach you "
                     "when it matters.",
                     multiline=False, max_length=160,
                     help_text="Deliberately tighter than the body — this is "
                               "the line shown next to the subject in an "
                               "inbox list."),
        EditableSlot("body.welcome", "Welcome line",
                     "Welcome to Fresh Collective 🌿"),
        EditableSlot("body.why", "Why we're asking",
                     "One quick thing before you start joining in: confirm "
                     "your email address so we know we can reach you when it "
                     "matters."),
        EditableSlot("cta_label", "Button label", "Verify my email",
                     multiline=False),
        EditableSlot("signoff", "Sign-off", "See you inside.",
                     multiline=False),
    ),
    locked_notes=(
        "The 24-hour expiry sentence is fixed — it states how the link "
        "actually behaves.",
        "The verification link is generated by Fresh Collective.",
    ),
))

declare(TemplateDeclaration(
    template_key="creator.plan_activated.email_transactional",
    event_type="creator.plan_activated",
    display_name="Creator plan is active",
    category=CATEGORY_ACCOUNT_LABEL,
    audience="A creator whose plan has just activated",
    classification=EDITABLE,
    merge_fields=(F_PLAN,),
    slots=(
        EditableSlot("subject", "Subject",
                     "Your Fresh Collective Creator plan is active",
                     multiline=False, max_length=120),
        EditableSlot("heading", "Heading",
                     "Your Fresh Collective Creator plan is active",
                     multiline=False),
        EditableSlot("body.activation", "Activation line",
                     "Your Fresh Collective {{plan_label}} plan is now active.",
                     required_fields=("plan_label",)),
        EditableSlot("body.fresh_creator", "Body — first-time creator",
                     "Let’s set up your first Collective — the shape it takes, "
                     "where it lives in the world, and who you want to gather. "
                     "Fresh Collective walks you through it, one gentle step "
                     "at a time.",
                     help_text="Shown to a creator who has not yet built a "
                               "Collective."),
        EditableSlot("body.returning_creator", "Body — returning creator",
                     "Your Creator Studio is ready. From here you can publish "
                     "pathways, plan Gatherings, and invite the people you "
                     "want to gather.",
                     help_text="Shown to a creator who is already set up."),
        EditableSlot("cta_label.fresh_creator", "Button — first-time creator",
                     "Set up your Collective", multiline=False),
        EditableSlot("cta_label.returning_creator",
                     "Button — returning creator", "Open Creator Studio",
                     multiline=False),
        EditableSlot("signoff", "Sign-off",
                     "Take your time — Fresh Collective is built for depth, "
                     "not speed."),
    ),
    locked_notes=(
        "The greeting uses the creator's own name and is generated.",
        "The Creator Studio link is generated by Fresh Collective.",
    ),
    preview_variants=(V_CREATOR_STATE,),
))

declare(TemplateDeclaration(
    template_key="collective.purchase.received.email_transactional",
    event_type="collective.purchase.received",
    display_name="Someone bought access to your Collective",
    category=CATEGORY_MONEY_LABEL,
    audience=(
        "The Collective's owner. Narrowed in Stage 1 (Notifications): "
        "this email carries an amount, and financial visibility is "
        "owner-only — moderators and additional creators are excluded "
        "for the same reason they cannot open Payments received."
    ),
    classification=EDITABLE,
    merge_fields=(
        F_COLLECTIVE, F_EXPERIENCE, F_BUYER, F_AMOUNT, F_PURCHASE_VERB,
        F_PURCHASE_SUFFIX,
    ),
    slots=(
        # The subject carries the Collective because the real send
        # always did (``f"{headline} — {collective}"``) while this
        # default did not — so the admin preview and the delivered email
        # disagreed. Stating it here is what makes them match.
        EditableSlot("subject", "Subject",
                     "{{buyer_name}} {{purchase_verb}} {{purchase_name}}"
                     "{{purchase_suffix}} \u2014 {{collective_name}}",
                     multiline=False, max_length=120,
                     required_fields=("buyer_name",)),
        EditableSlot("heading", "Heading",
                     "{{buyer_name}} {{purchase_verb}} {{purchase_name}}"
                     "{{purchase_suffix}}",
                     multiline=False, required_fields=("buyer_name",)),
        EditableSlot("body.opening", "Opening",
                     "{{buyer_name}} {{purchase_verb}} {{purchase_name}}"
                     "{{purchase_suffix}} in {{collective_name}}.",
                     required_fields=("buyer_name", "collective_name")),
        EditableSlot("cta_label", "Button label", "Open Creator Studio",
                     multiline=False),
    ),
    preview_variants=(V_PAYMENT_MODE,),
))

declare(TemplateDeclaration(
    template_key="collective.invitation.sent.email_transactional",
    event_type="collective.invitation.sent",
    display_name="Collective invitation",
    category=CATEGORY_ACCOUNT_LABEL,
    audience="Someone invited to a Collective — usually with no account yet",
    classification=EDITABLE,
    merge_fields=(F_INVITER, F_COLLECTIVE),
    slots=(
        EditableSlot("subject", "Subject",
                     "{{inviter_name}} invited you to {{collective_name}}",
                     multiline=False, max_length=120,
                     required_fields=("collective_name",)),
        EditableSlot("heading", "Heading",
                     "{{inviter_name}} invited you to {{collective_name}}",
                     multiline=False, required_fields=("collective_name",)),
        EditableSlot("body.opening", "Opening",
                     "{{inviter_name}} has invited you to join "
                     "{{collective_name}} on Fresh Collective — a place to "
                     "gather, learn together, and stay connected.",
                     required_fields=("collective_name",)),
        EditableSlot("body.instruction", "Instruction",
                     "Follow the link below to accept the invitation and set "
                     "up your account."),
        EditableSlot("cta_label", "Button label", "Accept invitation",
                     multiline=False),
    ),
    locked_notes=("The invitation link is generated and unique to this person.",),
))


# ---------------------------------------------------------------------------
# Gatherings
# ---------------------------------------------------------------------------

declare(TemplateDeclaration(
    template_key="gathering.booking.confirmed.email_transactional",
    event_type="gathering.booking.confirmed",
    display_name="Booking confirmed",
    category=CATEGORY_GATHERINGS_LABEL,
    audience="A member who booked, or was added to, one gathering",
    classification=EDITABLE,
    merge_fields=(F_GATHERING, F_COLLECTIVE, F_GATHERING_WHEN),
    slots=(
        EditableSlot("subject", "Subject", "Booked: {{gathering_name}}",
                     multiline=False, max_length=120,
                     required_fields=("gathering_name",)),
        EditableSlot("heading", "Heading", "Booked: {{gathering_name}}",
                     multiline=False, required_fields=("gathering_name",)),
        EditableSlot("body.self_booked", "Body — member booked themselves",
                     "You're booked for {{gathering_name}} in "
                     "{{collective_name}}, starting {{gathering_when}}.",
                     required_fields=("gathering_name", "gathering_when")),
        EditableSlot("body.added_by_creator", "Body — added by a caretaker",
                     "You've been added to {{gathering_name}} in "
                     "{{collective_name}}, starting {{gathering_when}}.",
                     required_fields=("gathering_name", "gathering_when"),
                     help_text="Must not imply the member booked it "
                               "themselves."),
        EditableSlot("body.reminder_promise", "Reminder promise",
                     "We'll send a reminder closer to the time."),
        EditableSlot("cta_label", "Button label", "View the gathering",
                     multiline=False),
    ),
    locked_notes=(
        "The gathering link is generated.",
        "Delivery is transactional — a member cannot switch this off. That "
        "is separate from the copy and is not editable here.",
    ),
    preview_variants=(V_BOOKING_SOURCE,),
))

declare(TemplateDeclaration(
    template_key="gathering.multi_booking.confirmed.email_transactional",
    event_type="gathering.multi_booking.confirmed",
    display_name="Series / multi-booking confirmed",
    category=CATEGORY_GATHERINGS_LABEL,
    audience="A member who booked several gatherings in one action",
    classification=PARTIAL,
    merge_fields=(F_COLLECTIVE,),
    slots=(
        EditableSlot("body.closing", "Closing line",
                     "We'll send a reminder before each one."),
        EditableSlot("cta_label", "Button label", "View the schedule",
                     multiline=False),
    ),
    locked_notes=(
        "The subject, heading and opening sentence change shape with the "
        "number of sessions ('1 session' vs '8 sessions') and are generated.",
        "The date range and the schedule extract are generated.",
    ),
    preview_variants=(V_BOOKING_SOURCE,),
))

declare(TemplateDeclaration(
    template_key="gathering.reminder.24h.email_transactional",
    event_type="gathering.reminder.24h",
    display_name="Gathering reminder",
    category=CATEGORY_GATHERINGS_LABEL,
    audience="A member with a confirmed booking, a day ahead",
    classification=EDITABLE,
    merge_fields=(F_GATHERING, F_COLLECTIVE, F_GATHERING_WHEN),
    slots=(
        EditableSlot("subject", "Subject", "Tomorrow: {{gathering_name}}",
                     multiline=False, max_length=120,
                     required_fields=("gathering_name",)),
        EditableSlot("heading", "Heading", "Tomorrow: {{gathering_name}}",
                     multiline=False, required_fields=("gathering_name",)),
        EditableSlot("body.opening", "Opening",
                     "{{gathering_name}} is coming up {{gathering_when}}.",
                     required_fields=("gathering_name",)),
        EditableSlot("body.reassurance", "Reassurance",
                     "Your place is booked — we look forward to seeing you."),
        EditableSlot("cta_label", "Button label", "View the gathering",
                     multiline=False),
    ),
    locked_notes=(
        "The 'It's part of {Collective}' sentence is added automatically when "
        "a Collective name is available.",
        "The gathering link is generated.",
    ),
))

declare(TemplateDeclaration(
    template_key="gathering.cancelled.email_transactional",
    event_type="gathering.cancelled",
    display_name="Gathering cancelled",
    category=CATEGORY_GATHERINGS_LABEL,
    audience="Attendees whose booking was released",
    classification=EDITABLE,
    merge_fields=(F_GATHERING, F_COLLECTIVE),
    slots=(
        EditableSlot("subject", "Subject", "Cancelled: {{gathering_name}}",
                     multiline=False, max_length=120,
                     required_fields=("gathering_name",)),
        EditableSlot("heading", "Heading", "Cancelled: {{gathering_name}}",
                     multiline=False, required_fields=("gathering_name",)),
        EditableSlot("body.released", "Place released",
                     "Your place has been released and there\u2019s nothing "
                     "you need to do."),
        EditableSlot("body.ticketed", "If a ticket was paid for",
                     "If you paid for a ticket, any refund will be confirmed "
                     "separately by email.",
                     help_text="Only shown when the booking used a paid "
                               "ticket."),
    ),
    locked_notes=(
        "The opening sentence names the gathering and who cancelled it, and "
        "the 'It was due to take place…' sentence carries the original time. "
        "Both are generated.",
    ),
    preview_variants=(V_TICKETING,),
))


# ---------------------------------------------------------------------------
# Community
# ---------------------------------------------------------------------------

declare(TemplateDeclaration(
    template_key="gathering.published.email_transactional",
    event_type="gathering.published",
    display_name="New gathering published",
    category=CATEGORY_GATHERINGS_LABEL,
    audience="Every active member of the Collective, except the creator",
    classification=EDITABLE,
    merge_fields=(F_COLLECTIVE, F_GATHERING, F_GATHERING_WHEN),
    slots=(
        EditableSlot("subject", "Subject",
                     "New in {{collective_name}}: {{gathering_name}}",
                     multiline=False, max_length=120,
                     required_fields=("collective_name", "gathering_name")),
        EditableSlot("heading", "Heading", "{{gathering_name}}",
                     multiline=False, required_fields=("gathering_name",)),
        EditableSlot("body.opening", "Opening",
                     "A new gathering has been added to "
                     "{{collective_name}}.",
                     required_fields=("collective_name",)),
        EditableSlot("body.closing", "Closing",
                     "Open the gathering to see the details and save your "
                     "place."),
        EditableSlot("cta_label", "Button label (free)",
                     "Book Your Place", multiline=False, max_length=40),
        EditableSlot("cta_label_paid", "Button label (ticketed)",
                     "View Gathering", multiline=False, max_length=40),
    ),
    locked_notes=(
        "The date, attendance details and description are generated.",
        "Only the public locality is included, never the street "
        "address or joining link — an announcement goes to people who "
        "have not booked.",
        "A ticketed gathering says View Gathering rather than Book "
        "Your Place, so the email does not imply the price has been "
        "dealt with.",
    ),
))

declare(TemplateDeclaration(
    template_key="series.published.email_transactional",
    event_type="series.published",
    display_name="New series published",
    category=CATEGORY_GATHERINGS_LABEL,
    audience="Every active member of the Collective, except the creator",
    classification=EDITABLE,
    merge_fields=(F_COLLECTIVE, F_SERIES),
    slots=(
        EditableSlot("subject", "Subject",
                     "New in {{collective_name}}: {{series_name}}",
                     multiline=False, max_length=120,
                     required_fields=("collective_name", "series_name")),
        EditableSlot("heading", "Heading", "{{series_name}}",
                     multiline=False, required_fields=("series_name",)),
        EditableSlot("body.opening", "Opening",
                     "A new series has been added to {{collective_name}}.",
                     required_fields=("collective_name",)),
        EditableSlot("body.closing", "Closing",
                     "Open the series to see every session."),
        EditableSlot("cta_label", "Button label", "View Series",
                     multiline=False, max_length=40),
    ),
    locked_notes=(
        "The schedule line is generated — a session count and a start "
        "date rather than every date, which would be a wall of text.",
        "One email per Series, never one per session.",
    ),
))

declare(TemplateDeclaration(
    template_key="gathering.recurrence.published.email_transactional",
    event_type="gathering.recurrence.published",
    display_name="New recurring gatherings published",
    category=CATEGORY_GATHERINGS_LABEL,
    audience="Every active member of the Collective, except the creator",
    classification=EDITABLE,
    merge_fields=(F_COLLECTIVE, F_SCHEDULE),
    slots=(
        EditableSlot("subject", "Subject",
                     "New dates in {{collective_name}}: {{schedule_name}}",
                     multiline=False, max_length=120,
                     required_fields=("collective_name", "schedule_name")),
        EditableSlot("heading", "Heading", "{{schedule_name}}",
                     multiline=False, required_fields=("schedule_name",)),
        # No count and no "several" here: the number of dates is
        # generated below, because one string cannot stay true across
        # "1 gathering" and "12 gatherings" — the same reason every
        # other computed sentence in this file is not a slot.
        EditableSlot("body.opening", "Opening",
                     "{{schedule_name}} is now open in {{collective_name}}.",
                     required_fields=("collective_name", "schedule_name")),
        EditableSlot("body.closing", "Closing",
                     "Open the gatherings to see every date."),
        EditableSlot("cta_label", "Button label", "See The Dates",
                     multiline=False, max_length=40),
    ),
    locked_notes=(
        "One email for the whole schedule, never one per date. Keyed to "
        "the recurrence, so editing or moving an occurrence does not "
        "send it again.",
        "The count and the first date are generated — not every date, "
        "which would be a wall of text. The Gatherings page has them "
        "all.",
        "\u201cEach date is booked separately\u201d is generated and "
        "cannot be edited away. A recurring schedule is a set of "
        "independent Gatherings, not a package, and the email must "
        "never imply a member has to buy the whole run.",
        "Only the public locality is included, never the street "
        "address or joining link \u2014 an announcement goes to people "
        "who have not booked.",
        "The button goes to the Collective's Gatherings page rather "
        "than one occurrence, so it still works after a date moves or "
        "one is cancelled.",
    ),
))

declare(TemplateDeclaration(
    template_key="community.post.published.email_transactional",
    event_type="community.post.published",
    display_name="New conversation",
    category=CATEGORY_COMMUNITY_LABEL,
    # Corrected: recipients are the channel's audience, not the
    # Collective's. A post in a private or linked channel used to
    # notify everybody, which was a privacy defect.
    audience="Everyone who can open the channel the post is in",
    classification=EDITABLE,
    merge_fields=(F_COLLECTIVE, F_EXCERPT, F_POST_AUTHOR, F_CHANNEL),
    slots=(
        EditableSlot("subject", "Subject",
                     "{{author_name}} shared something new in "
                     "{{channel_name}}",
                     multiline=False, max_length=120,
                     required_fields=("author_name", "channel_name")),
        EditableSlot("heading", "Heading",
                     "New in {{channel_name}}",
                     multiline=False, required_fields=("channel_name",)),
        EditableSlot("body.opening", "Opening",
                     "{{author_name}} has shared something new in "
                     "{{channel_name}}, in {{collective_name}}.",
                     required_fields=("author_name", "channel_name",
                                      "collective_name")),
        EditableSlot("body.closing", "Closing",
                     "Open the conversation to read and reply."),
        EditableSlot("cta_label", "Button label", "View Conversation",
                     multiline=False, max_length=40),
    ),
    locked_notes=(
        "The extract of the post is generated.",
        "The button links to that conversation, and still checks "
        "channel permissions when opened.",
    ),
))

declare(TemplateDeclaration(
    template_key="community.comment.created.email_transactional",
    event_type="community.comment.created",
    display_name="New reply on your post",
    category=CATEGORY_COMMUNITY_LABEL,
    audience="The author of the post",
    classification=EDITABLE,
    merge_fields=(F_COMMENTER, F_POST_TITLE),
    slots=(
        EditableSlot("subject", "Subject", "New reply on your post",
                     multiline=False, max_length=120),
        EditableSlot("heading", "Heading", "New reply on your post",
                     multiline=False),
        EditableSlot("body.opening", "Opening",
                     '{{commenter_name}} replied to "{{post_title}}" on '
                     "Fresh Collective.",
                     required_fields=("commenter_name", "post_title")),
        EditableSlot("cta_label", "Button label", "Open the conversation",
                     multiline=False),
    ),
    locked_notes=("The link to the conversation is generated.",),
))

# ``pathways`` went live in COMMS_LIVE_TOPICS and the Pathway
# announcement now sends; ``direct_messages`` is still absent, so
# nothing is sent for a DM. Both stay declared so the inventory is
# complete and so each appears in the editor automatically when its
# topic goes live; the admin surface filters on live status rather
# than on a hand-maintained list.

declare(TemplateDeclaration(
    template_key="pathway.published.email_transactional",
    event_type="pathway.published",
    display_name="New pathway published",
    category=CATEGORY_COMMUNITY_LABEL,
    audience="Every active member of the Collective, except the creator",
    classification=EDITABLE,
    merge_fields=(F_COLLECTIVE, F_PATHWAY),
    slots=(
        EditableSlot("subject", "Subject",
                     "New pathway in {{collective_name}}: {{pathway_name}}",
                     multiline=False, max_length=120,
                     required_fields=("pathway_name",)),
        EditableSlot("heading", "Heading",
                     "New pathway in {{collective_name}}: {{pathway_name}}",
                     multiline=False, required_fields=("pathway_name",)),
        EditableSlot("body.opening", "Opening",
                     "A new pathway is available in {{collective_name}}: "
                     "{{pathway_name}}.",
                     required_fields=("pathway_name",)),
        EditableSlot("body.closing", "Closing",
                     "Open Fresh Collective to explore."),
        EditableSlot("cta_label", "Button label", "Explore Pathway",
                     multiline=False, max_length=40),
    ),
    locked_notes=("The link to the pathway is generated.",),
))

declare(TemplateDeclaration(
    template_key="dm.message.sent.email_transactional",
    event_type="dm.message.sent",
    display_name="Direct message received",
    category=CATEGORY_COMMUNITY_LABEL,
    audience="The recipient of a direct message",
    classification=EDITABLE,
    merge_fields=(F_SENDER, F_EXCERPT),
    slots=(
        EditableSlot("subject", "Subject",
                     "{{sender_name}} sent you a message",
                     multiline=False, max_length=120,
                     required_fields=("sender_name",)),
        EditableSlot("heading", "Heading",
                     "{{sender_name}} sent you a message",
                     multiline=False, required_fields=("sender_name",)),
        EditableSlot("body.opening", "Opening",
                     "{{sender_name}} sent you a message on Fresh Collective.",
                     required_fields=("sender_name",)),
        EditableSlot("body.closing", "Closing",
                     "Open Fresh Collective to reply."),
    ),
))


# ---------------------------------------------------------------------------
# Purchases & billing
# ---------------------------------------------------------------------------

declare(TemplateDeclaration(
    template_key="purchase.completed.email_transactional",
    event_type="purchase.completed",
    display_name="Purchase confirmed",
    category=CATEGORY_MONEY_LABEL,
    audience="A member who completed a purchase or started a payment plan",
    classification=PARTIAL,
    merge_fields=(F_EXPERIENCE,),
    slots=(
        EditableSlot("signoff", "Sign-off",
                     "Take your time — Fresh Collective is built for depth, "
                     "not speed."),
    ),
    locked_notes=(
        "The amount, the instalment progress ('Payment 1 of 6') and the "
        "access statement are generated and state what the member actually "
        "paid for.",
        "The subject and heading change shape between a single payment and a "
        "payment plan.",
        "The link to the purchase is generated.",
    ),
    preview_variants=(V_PAYMENT_MODE,),
))


# System-controlled. No slots, by design — an undeclared slot has no
# field, no endpoint and no storage. Listed so the admin inventory is
# complete and the restraint reads as deliberate rather than as an
# omission.

def _system(
    key: str, event: str, name: str, audience: str, why: str,
    variants: tuple[PreviewVariant, ...] = (),
    internal: bool = False,
) -> None:
    declare(TemplateDeclaration(
        template_key=key, event_type=event, display_name=name,
        category=CATEGORY_MONEY_LABEL if key.startswith(
            ("purchase.", "payment.", "access.", "creator.subscription",
             "collective.membership."),
        ) else CATEGORY_ACCOUNT_LABEL,
        audience=audience, classification=SYSTEM, locked_notes=(why,),
        preview_variants=variants, internal=internal,
    ))


_system(
    "account.password_reset_requested.email_transactional",
    "account.password_reset_requested", "Reset your password",
    "An account holder who asked to reset their password",
    "An editable password-reset email is a phishing template with a Save "
    "button. Nothing here is editable.",
)
_system(
    "payment.instalment_failed.email_transactional",
    "payment.instalment_failed", "Payment problem",
    "A member whose scheduled payment failed",
    "States a grace deadline and an access promise that must match the "
    "billing engine exactly.",
)
_system(
    "access.suspended.email_transactional", "access.suspended",
    "Access paused", "A member whose grace window elapsed",
    "States an access state and what happens next.",
)
_system(
    "payment.recovered.email_transactional", "payment.recovered",
    "Payment fixed", "A member whose overdue payment was recovered",
    "States an access state and instalment progress.",
    # Read-only, but it still sends two materially different emails. A
    # preview that showed only one would misrepresent the template.
    variants=(V_ACCESS_AT_RECOVERY,),
)
_system(
    "purchase.plan_completed.email_transactional", "purchase.plan_completed",
    "Payment plan complete", "A member who finished a payment plan",
    "States totals and a carefully-worded access promise.",
)
_system(
    "purchase.refunded.email_transactional", "purchase.refunded",
    "Refund processed", "A member whose refund settled",
    "States a refunded amount and who controls settlement timing.",
    variants=(V_REFUND_SCOPE,),
)
_system(
    "purchase.first_payment_failed.email_transactional",
    "purchase.first_payment_failed", "First payment didn't go through",
    "A member whose plan never started",
    "States that nothing was charged and no access was granted.",
)
_system(
    "purchase.collected_not_delivered.email_transactional",
    "purchase.collected_not_delivered",
    "Payment taken but purchase not completed",
    "A member whose payment was collected and who received nothing",
    "States that money was taken, nothing was delivered, and no "
    "refund has been made. A creator rewording any of those three "
    "would be rewording a financial fact they do not control.",
)
# ── Paid Collective membership ───────────────────────────────────────
# System, not editable, and for the same reason as the creator
# subscription family: every one of these states a money or access fact
# the billing system owns. A creator rewording "your membership is
# still active" during a grace window could tell a member something
# untrue about their own access.
#
# They are categorised under Purchases & billing by ``_system``'s own
# prefix rule, which already covers ``access.`` and ``creator.
# subscription``; ``collective.membership.`` is added to it below.
_system(
    "collective.membership.purchased.email_transactional",
    "collective.membership.purchased", "Collective membership started",
    "A member who has just paid to join a collective",
    "States the agreed price and interval from their own subscription.",
)
_system(
    "collective.membership.renewed.email_transactional",
    "collective.membership.renewed", "Collective membership payment received",
    "A member whose recurring membership payment succeeded",
    "States the amount received and the period it covers.",
)
_system(
    "collective.membership.payment_failed.email_transactional",
    "collective.membership.payment_failed",
    "Collective membership payment problem",
    "A member whose membership payment failed",
    "States the grace deadline and that access continues until then.",
)
_system(
    "collective.membership.cancellation_scheduled.email_transactional",
    "collective.membership.cancellation_scheduled",
    "Collective membership will not renew",
    "A member who cancelled their renewal",
    "States the date access runs to — deliberately not an ending.",
)
_system(
    "collective.membership.ended.email_transactional",
    "collective.membership.ended", "Collective membership ended",
    "A member whose paid membership has ended",
    "States that access has ended and that separate purchases survive.",
)
_system(
    "collective.membership.reactivated.email_transactional",
    "collective.membership.reactivated", "Collective membership resumed",
    "A member whose paused membership came back after a payment",
    "States a billing and access state.",
)
_system(
    "collective.membership.purchase_undeliverable.email_transactional",
    "collective.membership.purchase_undeliverable",
    "Collective membership could not be completed",
    "Somebody whose membership purchase could not be delivered",
    "States that the membership failed and a refund is on its way.",
)
_system(
    "collective.membership.join_approved_awaiting_payment.email_transactional",
    "collective.membership.join_approved_awaiting_payment",
    "Collective join approved, payment outstanding",
    "Somebody approved to join a paid collective who has not paid yet",
    "States that the approval stands and that the fee is still due.",
)
_system(
    "collective.membership.voluntary_departure.email_transactional",
    "collective.membership.voluntary_departure",
    "Left a collective",
    "A member who chose to leave a collective they paid to belong to",
    "Confirms the departure and the state of the billing cancellation.",
)
_system(
    "collective.membership.departure_billing_stopped.email_transactional",
    "collective.membership.departure_billing_stopped",
    "Collective billing stopped after departure",
    "A member whose billing took a retry to stop after they left",
    "Closes a departure notice that could only say 'being finalised'.",
)
_system(
    "collective.membership.payment_method_updated.email_transactional",
    "collective.membership.payment_method_updated",
    "Collective membership payment method updated",
    "A member who changed the card on one collective membership",
    "Confirms the change and names the collective. No card details.",
)
_system(
    "collective.membership.renewal_resumed.email_transactional",
    "collective.membership.renewal_resumed",
    "Collective membership renewal resumed",
    "A member who turned renewal back on before their period ended",
    "States the next payment amount and date from their own agreement.",
)

_system(
    "creator.subscription.payment_failed.email_transactional",
    "creator.subscription.payment_failed", "Creator plan payment problem",
    "A creator whose subscription payment failed",
    "States the grace deadline and that the plan is still active.",
)
_system(
    "creator.subscription.recovered.email_transactional",
    "creator.subscription.recovered", "Creator plan payment received",
    "A creator whose payment recovered",
    "States a billing state.",
)
_system(
    "creator.subscription.cancellation_scheduled.email_transactional",
    "creator.subscription.cancellation_scheduled",
    "Creator plan scheduled to end", "A creator who scheduled a cancellation",
    "States an end date and exactly what keeps working until then.",
)
_system(
    "creator.subscription.cancelled.email_transactional",
    "creator.subscription.cancelled", "Creator plan ended",
    "A creator whose plan has ended",
    "States that members' existing purchases are untouched — the single "
    "most costly sentence in the system to get wrong.",
)
# Internal. Declared here so this file stays the complete inventory of
# everything that can render, and withheld from World Management so the
# admin inventory stays the emails an admin actually manages. The
# diagnostic itself is untouched: same event, same resolver, same
# unbranded template, same dev-only endpoint.
_system(
    "diagnostics.provider_probe.email_transactional",
    "diagnostics.provider_probe", "Provider probe (internal)",
    "Internal diagnostics only",
    "A developer tool, deliberately unbranded so it cannot be mistaken for "
    "a member email.",
    internal=True,
)


declare(TemplateDeclaration(
    template_key="collective.membership.welcome.email_transactional",
    event_type="collective.membership.welcome",
    display_name="Welcome to the Collective",
    category=CATEGORY_COMMUNITY_LABEL,
    audience="A member, the first time they join a Collective",
    classification=EDITABLE,
    merge_fields=(F_COLLECTIVE, F_MEMBER_FIRST_NAME, F_CREATOR_NAME),
    slots=(
        EditableSlot(
            "subject", "Subject",
            "Welcome to {{collective_name}} \u2728",
            multiline=False, max_length=120,
            required_fields=("collective_name",),
            help_text="What the member sees in their inbox.",
        ),
        EditableSlot(
            "heading", "Welcome heading",
            "Welcome to {{collective_name}}!",
            multiline=False,
            required_fields=("collective_name",),
        ),
        EditableSlot(
            "body.message", "Main message",
            "Hello {{member_first_name}},\n\n"
            "We\u2019re so glad you\u2019re here.\n\n"
            "You\u2019ve just become part of a space created for "
            "connection, discovery and shared experiences.\n\n"
            "Take a little time to explore your Collective. Discover "
            "Pathways, join Gatherings, connect with other members and "
            "see what\u2019s waiting for you.",
            required_fields=("member_first_name",),
            help_text=(
                "Blank lines separate paragraphs. Write in your "
                "Collective\u2019s own voice."
            ),
        ),
        EditableSlot(
            "cta_label", "Button label",
            "Explore {{collective_name}}",
            multiline=False, max_length=60,
            help_text=(
                "The button\u2019s wording. Its destination is always "
                "your Collective and is generated by Fresh Collective."
            ),
        ),
        EditableSlot(
            "signature", "Signature",
            "With warmth,\nThe {{collective_name}} Team",
            help_text="How the message signs off.",
        ),
    ),
))


declare(TemplateDeclaration(
    template_key="collective.membership.joined.email_transactional",
    event_type="collective.membership.joined",
    display_name="Somebody joined your Collective",
    category=CATEGORY_COLLECTIVE_MANAGEMENT_LABEL,
    audience=(
        "The Collective's owner and any additional creators. Not "
        "moderators — a moderation role is not a reason to receive "
        "an unsolicited notification about every arrival."
    ),
    classification=EDITABLE,
    merge_fields=(F_JOINING_MEMBER, F_COLLECTIVE),
    slots=(
        EditableSlot("subject", "Subject",
                     "{{member_name}} has joined {{collective_name}}!",
                     multiline=False, max_length=120,
                     required_fields=("member_name",)),
        # The heading carries no merge field deliberately — the subject
        # line has already named who and where, and the email opens on
        # the thing the creator actually feels about it.
        EditableSlot("heading", "Heading",
                     "Your Collective is growing \U0001F331",
                     multiline=False,
                     required_fields=()),
        EditableSlot("body.opening", "Opening",
                     "{{member_name}} is now a member of "
                     "{{collective_name}}.",
                     required_fields=("member_name", "collective_name")),
        EditableSlot("body.invitation", "Second line",
                     "Pop into your Collective to welcome your newest "
                     "member.",
                     required_fields=()),
        EditableSlot("cta_label", "Button label", "Meet your new member",
                     multiline=False),
    ),
))


declare(TemplateDeclaration(
    template_key="collective.access_request.received.email_transactional",
    event_type="collective.access_request.received",
    display_name="Somebody asked to join your Collective",
    category=CATEGORY_COLLECTIVE_MANAGEMENT_LABEL,
    audience=(
        "The Collective's owner and any additional creators — the "
        "people who can approve or decline. Not moderators, for the "
        "same reason as the arrival notification above."
    ),
    classification=EDITABLE,
    merge_fields=(F_REQUESTER, F_COLLECTIVE),
    slots=(
        EditableSlot("subject", "Subject",
                     "{{requester_name}} asked to join "
                     "{{collective_name}}",
                     multiline=False, max_length=120,
                     required_fields=("requester_name",)),
        EditableSlot("heading", "Heading",
                     "{{requester_name}} asked to join "
                     "{{collective_name}}",
                     multiline=False,
                     required_fields=("requester_name", "collective_name")),
        EditableSlot("body.opening", "Opening",
                     "{{requester_name}} has asked to join "
                     "{{collective_name}} and is waiting to hear back.",
                     required_fields=("requester_name", "collective_name")),
        EditableSlot("body.invitation", "Second line",
                     "You can approve or decline the request from "
                     "People in Creator Studio.",
                     required_fields=()),
        EditableSlot("cta_label", "Button label", "Review the request",
                     multiline=False),
    ),
))
