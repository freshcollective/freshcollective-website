from datetime import date, datetime
from pydantic import BaseModel, computed_field, field_validator
from app.services.member_identity import NEUTRAL_DISPLAY_NAME


class StepResourceResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    resource_type: str
    title: str
    description: str | None
    url: str | None
    file_name: str | None
    file_size: int | None
    mime_type: str | None
    position: int
    is_downloadable: bool
    created_at: datetime


class PathwaySummary(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    slug: str
    title: str
    description: str | None
    cover_image_url: str | None = None
    status: str
    position: int
    access_type: str = 'free'
    #: Who may discover this Pathway — ``public`` or ``members``.
    #:
    #: Populated from the ORM column by ``from_attributes``, and it has
    #: to be: ``routes.get_space`` filters the serialised
    #: ``Space.pathways`` relationship through
    #: ``pathway_visibility.is_listed``, which reads this field off the
    #: *schema* object rather than the row. Without it declared here
    #: every Pathway answered the default and a members-only one stayed
    #: in the payload — a schema default that is never populated looks
    #: exactly like a real value.
    visibility: str = 'public'
    pricing_mode: str = 'legacy'
    price_cents: int | None = None
    currency: str | None = None
    billing_interval: str | None = None
    # 'guided_experience' | 'knowledge_guide'. Default keeps every
    # legacy pathway rendering exactly as it did before.
    pathway_type: str = 'guided_experience'
    user_has_access: bool = False
    step_count: int = 0
    unlock_offer_names: list[str] = []
    # Stage 2B — whether the Pathway's own price is on sale, decided by
    # the same rule the till applies. A card must not advertise a
    # stored-but-dormant price, and from the card's own fields that is
    # not derivable: ``price_cents`` survives a creator taking the
    # offer down, by design.
    direct_purchase_available: bool = False
    # Stage 2B gate, mirrored so the card keeps branching on
    # ``pricing_mode`` while it is off.
    multiple_purchase_options_enabled: bool = False


class SpaceResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    slug: str
    name: str
    tagline: str | None
    description: str | None
    about_content: str | None = None
    is_public: bool
    status: str
    timezone: str = 'Australia/Melbourne'
    cover_image_url: str | None = None
    #: The creator's header choice, and the image it resolves to. One
    #: rule — ``services/collective_header_image`` — so this payload
    #: and Creator Studio cannot disagree about which image a
    #: Collective shows. The Location fields are unchanged: the island
    #: card on the About page reads those whatever the header shows.
    header_image_preference: str = "location"
    header_image_url: str | None = None
    # Optional "hosted by" mark. Rendered subtly beside the collective name
    # in the header. Location artwork is still the primary visual identity.
    logo_url: str | None = None
    pathways: list[PathwaySummary] = []
    pricing_type: str = 'free'
    pricing_amount_cents: int | None = None
    pricing_currency: str = 'AUD'
    pricing_note: str | None = None
    has_paid_internal_content: bool = False
    included_access_summary: str | None = None
    paid_content_summary: str | None = None
    # Cheapest paid Pathway inside this Collective, in cents, injected by
    # the ``get_space`` route from ``spaces.pathway_pricing``. The public
    # About page renders "Pathways from $X" off this and must not derive
    # its own: ``PathwaySummary.price_cents`` is the legacy column and
    # stays stale on a Pathway switched to ``pricing_mode='payment_options'``.
    # None means there is no purchasable Pathway to quote.
    min_paid_pathway_price_cents: int | None = None
    guidance_start_title: str | None = None
    guidance_start_body: str | None = None
    guidance_focus_title: str | None = None
    guidance_focus_body: str | None = None
    guidance_links_title: str | None = None
    guidance_links_body: str | None = None
    show_member_directory: bool = False
    # Authoritative aggregate counts — injected by the get_space
    # route, sourced from a DB aggregate on ``space_memberships``.
    # Frontend sidebar/stats surfaces MUST consume these fields
    # rather than deriving counts from the privacy-filtered
    # ``/api/spaces/{slug}/members`` list; that list hides learner
    # rows from ordinary members when ``show_member_directory=False``
    # and would silently render an incorrect "0 members" in the
    # shared Collective sidebar for every learner-role viewer.
    # Cheap orientation signals for the member Collective Home. Two
    # aggregates, computed alongside the member counts that were
    # already here — a Home that had to fetch its own gathering list to
    # print "12 upcoming" would pull a page of event rows to render one
    # number.
    #
    # Both describe what a member can still attend: published, active,
    # future. ``next_gathering_starts_at`` is None when the count is 0,
    # and the client says "No upcoming gatherings" rather than hiding
    # the destination — the Home is an orientation hub, so a real
    # member area stays visible whether or not it is busy today.
    # The member Home's tile list, already resolved: creator order and
    # overrides laid over the platform defaults, with anything the
    # platform has switched off removed. Resolved server-side so the
    # client cannot render a tile a privacy setting forbids, and so a
    # Collective configured before a tile type existed still gets it.
    # Who leads this Collective. Already published on
    # ``PublicSpaceCard`` for the Explore list; repeated here so the
    # public About page can print "Led by …" without reading the
    # member directory, which is member-only.
    creator_name: str | None = None
    # 'open' | 'purchase_required'. Drives which call to action the
    # public About page offers.
    join_policy: str = "open"
    # The Options a visitor may buy to get in, when the policy is
    # purchase_required. Published + creator-nominated only; empty on
    # an open Collective, and empty on a purchase-required one whose
    # creator has not nominated any — which the About page must render
    # as "not open right now", never as a free door.
    joining_options: list[dict] = []
    # Stage 4 — may a member type a discount code on this Collective's
    # purchase surfaces? Resolved server-side from
    # UNIVERSAL_DISCOUNT_CODES_ENABLED, and populated explicitly at the
    # construction site rather than left to this default: a field whose
    # only value is its schema default reads ``False`` forever and looks
    # like a working flag, which has caught us before.
    discount_codes_enabled: bool = False
    # Which areas this viewer may reach. Viewer-specific — see the
    # cache note on the endpoint. Deliberately only the resolved set,
    # not the policy map: the member client needs to know what it may
    # show, not why. Creator Studio reads the policies from the
    # creator endpoint, where they are being edited.
    area_access: list[str] = []
    home_tiles: list[dict] = []
    upcoming_gathering_count: int = 0
    next_gathering_starts_at: datetime | None = None
    # Published Offerings only, and 0 whenever this viewer cannot reach
    # the Offerings area — a Collective outside the pilot never pays
    # for a count it will not show.
    published_offering_count: int = 0
    learner_count: int = 0
    leader_count: int = 0
    # Atlas v1.2 identity fields — Location provides artwork, Colour Palette
    # drives the collective's visual interface, atmosphere + identity + welcome
    # personalise the experience. All nullable while existing collectives
    # migrate.
    location: dict | None = None
    colour_palette: dict | None = None
    colour_palette_key: str | None = None
    atmosphere_keys: list[str] = []
    # Human-readable atmosphere names, resolved via atmosphere_options.
    # Same order as `atmosphere_keys` but with any unknown keys dropped.
    atmosphere_labels: list[str] = []
    identity_statement: str | None = None
    welcome_message: str | None = None
    # When set, this space auto-grants membership to every user whose
    # ``users.role`` matches this value. Read-only signal for member
    # surfaces so About-page CTAs can render the "For Fresh Collective
    # Creators" soft-restricted state instead of the standard Join
    # button. See Space.auto_grant_role in models/platform.py.
    auto_grant_role: str | None = None

    @field_validator("atmosphere_keys", mode="before")
    @classmethod
    def _coerce_atmosphere_keys(cls, v: object) -> list[str]:
        # Legacy rows may store None where the migration expected a list.
        if v is None:
            return []
        return v  # type: ignore[return-value]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def derived_has_paid_internal_content(self) -> bool:
        """True if this Collective has something a member can actually buy.

        Read off ``min_paid_pathway_price_cents`` — which the
        ``get_space`` route populates from
        ``spaces.pathway_pricing`` — rather than re-inspecting
        ``self.pathways``. No extra query: the price has already been
        derived by the time this is serialised.

        This used to scan the Pathway summaries for
        ``price_cents > 0``, which is the same stale-column mistake the
        public About page made. ``price_cents`` is the legacy price and
        is left behind when a Pathway moves to
        ``pricing_mode='payment_options'``, so the old rule was wrong in
        both directions: it claimed paid content for a Pathway whose
        only price was a 500 the creator had stopped selling at, and it
        denied paid content for one priced entirely through a published
        Payment Option with a NULL legacy column.

        "Has paid content" and "has a price to show" are deliberately
        the same question. A Collective whose only paid Pathway sells
        through a payment method checkout would currently refuse has
        nothing purchasable, so it advertises nothing — the same answer
        ``PublicSpaceCard`` gives for the same Collective, which
        derives the flag from presence in the same price mapping.
        """
        cents = self.min_paid_pathway_price_cents
        return cents is not None and cents > 0


class SpaceSummary(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    slug: str
    name: str
    tagline: str | None
    status: str
    is_public: bool


class StepAvailability(BaseModel):
    """Whether a step is available to the current member right now, and
    why not if it isn't. See app.services.pathway_release for the rules."""
    is_locked: bool = False
    reason: str | None = None
    unlocks_at: datetime | None = None
    message: str | None = None
    # Echoed so the client can render creator-friendly summaries even
    # while a step is locked (e.g. "Releases 7 days after enrolment").
    release_type: str = "immediate"
    release_offset_days: int | None = None
    release_at: datetime | None = None
    release_timezone: str | None = None
    release_previous_state: str = "completed"


class StepSummary(BaseModel):
    """Step within a pathway list — includes current user's completion state."""

    id: str
    slug: str
    title: str
    content_type: str
    estimated_minutes: int | None
    is_required: bool
    position: int
    is_completed: bool
    banner_image_url: str | None = None
    availability: StepAvailability = StepAvailability()
    #: ``'draft'`` or ``'published'``. A member only ever receives
    #: published steps — the drafts are filtered out of the query — so
    #: this is here for the one viewer who does see them: a caretaker
    #: previewing their own Pathway, whose step list marks which of
    #: them members cannot yet see. Defaults to ``'published'`` so an
    #: older client reading this payload is not told everything is a
    #: draft.
    publication_status: str = "published"


class StepDetail(BaseModel):
    """Full step for the step reading page."""

    id: str
    slug: str
    title: str
    content_type: str
    content_body: str | None
    content_url: str | None
    estimated_minutes: int | None
    is_required: bool
    position: int
    is_completed: bool
    reflection_text: str | None
    reflection_enabled: bool = True
    discussion_enabled: bool = True
    banner_image_url: str | None = None
    # Set ONLY when this step is the first step in its section — used by the
    # member step page to render a "welcome to Week N" banner at the top.
    section_banner_image_url: str | None = None
    section_title: str | None = None
    availability: StepAvailability = StepAvailability()
    #: See ``StepSummary.publication_status`` — same field, same reason.
    publication_status: str = "published"


class SectionWithSteps(BaseModel):
    """A pathway section/module with its nested steps."""

    id: str
    # URL-safe chapter identifier derived from title + id. Stable
    # enough for member bookmarks; the id suffix keeps the slug
    # unique even if two sections share a title. Used by the
    # Knowledge Guide chapter switcher; ignored by the Guided
    # Experience surface.
    slug: str = ''
    title: str
    position: int
    steps: list[StepSummary]
    banner_image_url: str | None = None


class MemberPlanState(BaseModel):
    """FIP4B1 — member-facing snapshot of a finite payment plan that
    requires the member's attention.

    Populated onto Pathway / Series responses only when the viewer
    has a PurchasePlan whose Payment Option grants that resource
    AND the plan is in ``payment_problem`` or ``suspended``.

    Deliberately narrow — the frontend needs only what the recovery
    banner + Rule-D-aware CTA suppression + FIP4B2 repair CTA
    require. No provider ids (Stripe internals), no per-invoice
    ledger detail, no per-viewer flags beyond the plan itself.

    ``id`` is the ``PurchasePlan.id`` — the frontend passes it to
    ``POST /api/finite-plan/repair-session`` to start the FIP4B2
    repair Checkout Session. The backend re-loads the plan under
    that endpoint and re-validates member ownership before doing
    anything with it, so exposing the id here is only a hint, not
    an authority.
    """

    id: str
    status: str  # 'payment_problem' | 'suspended'
    payment_option_name: str | None = None
    installments_paid: int
    installments_expected: int
    grace_expires_at: datetime | None = None
    suspended_at: datetime | None = None
    recovery_required: bool = True


class PaymentOptionScheduleSummary(BaseModel):
    """Member-facing payment schedule — internal_note excluded.

    ``is_member_checkoutable`` is the single source of truth for
    the member surface: the backend decides, the frontend never
    re-derives. See ``spaces.routes._schedule_is_member_checkoutable``
    for the rule set.
    """

    id: str
    name: str
    description: str | None = None
    schedule_type: str
    status: str
    total_amount_cents: int | None = None
    installment_amount_cents: int | None = None
    installment_count: int | None = None
    interval: str | None = None
    currency: str
    buyer_note: str | None = None
    position: int
    is_member_checkoutable: bool = False


class PaymentOptionSummary(BaseModel):
    """Member-facing payment option — internal_note excluded."""

    id: str
    name: str
    description: str | None
    payment_type: str
    status: str
    term_start_date: date | None = None
    term_end_date: date | None = None
    sessions_per_week: int | None = None
    total_sessions: int | None = None
    price_per_session_cents: int | None = None
    calculated_total_cents: int | None = None
    override_total_cents: int | None = None
    effective_price_cents: int | None = None
    currency: str
    buyer_note: str | None = None
    position: int
    schedules: list[PaymentOptionScheduleSummary] = []


class WaysToJoinScheduleOut(BaseModel):
    """One way to pay for one Payment Option.

    Deliberately the same field names as
    ``PaymentOptionScheduleSummary`` so the frontend's existing
    ``ScheduleChoice`` component renders it with no adapter.
    """

    id: str
    name: str
    schedule_type: str
    total_amount_cents: int
    installment_amount_cents: int | None = None
    installment_count: int | None = None
    interval: str | None = None
    currency: str
    is_member_checkoutable: bool = False


class WaysToJoinArrangementOut(BaseModel):
    """One purchase card — the Pathway's own price, or one Option.

    Stage 2C. Built from the shared resolver in
    ``spaces.pathway_arrangement_display``, so the cards a member reads
    and the prices the till charges come from one place.

    ``source`` decides which checkout the button calls. The direct card
    carries no Option identifiers at all, which makes substituting one
    arrangement for another inexpressible rather than merely forbidden.
    """

    source: str
    name: str | None = None
    description: str | None = None
    price_cents: int | None = None
    currency: str | None = None
    payment_option_id: str | None = None
    schedules: list[WaysToJoinScheduleOut] = []
    included_titles: list[str] = []
    is_bundle: bool = False


class PathwayWithSteps(BaseModel):
    """Pathway overview with ordered steps and progress summary."""

    id: str
    slug: str
    title: str
    description: str | None
    cover_image_url: str | None = None
    status: str
    step_count: int
    completed_count: int
    steps: list[StepSummary]
    sections: list[SectionWithSteps] = []
    access_type: str = 'free'
    pricing_mode: str = 'legacy'
    price_cents: int | None = None
    currency: str | None = None
    billing_interval: str | None = None
    # 'guided_experience' | 'knowledge_guide'. The member frontend
    # branches on this to render either the per-step Guided flow or
    # the continuous Knowledge Guide document.
    pathway_type: str = 'guided_experience'
    user_has_access: bool = False
    payment_options: list[PaymentOptionSummary] = []
    # Stage 2B — is the Pathway's own price on sale right now?
    #
    # Decided server-side, by the same rule the till applies, so the
    # member UI never has to infer an offer from the presence of a
    # price. ``price_cents`` can be set on a Pathway nobody may buy
    # individually: a creator may have preserved it while selling only
    # through a Payment Option, and Stage 2A made preserving it the
    # default rather than destroying it.
    direct_purchase_available: bool = False
    # Stage 2B gate, mirrored for the member UI the way
    # ``EventSummary.sales_enabled`` mirrors its own flag. With it off
    # the UI keeps branching on ``pricing_mode`` exactly as before, so
    # the two halves of the gate cannot disagree about which era they
    # are in.
    multiple_purchase_options_enabled: bool = False
    # Stage 2C — every arrangement a member could buy this Pathway
    # through, in the resolver's order, unavailable ones already
    # dropped. Empty for a free or members-only Pathway, and for one
    # whose only arrangements cannot be sold: the surface then renders
    # no purchase section rather than an empty one.
    ways_to_join: list[WaysToJoinArrangementOut] = []
    # Stage 4 — may a member type a discount code on this surface?
    #
    # Resolved server-side from ``UNIVERSAL_DISCOUNT_CODES_ENABLED``, so
    # the browser never decides. Populated explicitly at the construction
    # site, never left to this default: a field whose only value is its
    # schema default reads ``False`` forever and looks like a working
    # flag, which has caught us before.
    discount_codes_enabled: bool = False
    # FIP4B1 — non-null when the viewer has a finite payment plan
    # granting this pathway that needs their attention
    # (``payment_problem`` or ``suspended``). Frontend uses this to
    # render the recovery banner AND to suppress the standard
    # purchase CTAs (Rule D reality — no duplicate plan possible).
    member_plan_state: MemberPlanState | None = None
    # Stage 4B.1 — the viewer's existing purchases among the
    # arrangements above, so a card already bought stops offering
    # checkout. Broader than ``member_plan_state``, which covers only
    # plans needing attention: this covers every status and carries the
    # agreed figures, because a purchased card must show the
    # arrangement rather than today's list price.
    my_option_purchases: list[MemberOptionPurchaseOut] = []


# ── Knowledge Guide continuous view ──────────────────────────────────


class GuideStep(BaseModel):
    """One step's ordered blocks, embedded inline into a KG chapter."""

    id: str
    slug: str
    title: str
    blocks: list[dict]
    #: See ``StepSummary.publication_status``. A reader only receives
    #: published sections; a caretaker previewing the guide receives
    #: their drafts too, and this is how the page marks them.
    publication_status: str = "published"


class GuideSection(BaseModel):
    """One chapter of a Knowledge Guide — a section with its steps."""

    id: str
    slug: str
    title: str
    banner_image_url: str | None = None
    steps: list[GuideStep] = []


class KnowledgeGuideResponse(BaseModel):
    """Full continuous document for a Knowledge Guide pathway.

    Returns every section + every step + every block in one round
    trip. Not used for Guided Experience pathways — those use the
    existing per-step endpoints.
    """

    id: str
    slug: str
    title: str
    description: str | None
    cover_image_url: str | None = None
    pathway_type: str = 'knowledge_guide'
    # Ungrouped steps — steps with no section, rendered above the
    # sectioned chapters. Empty for well-organised guides.
    orphan_steps: list[GuideStep] = []
    sections: list[GuideSection] = []


class CompleteStepRequest(BaseModel):
    reflection_text: str | None = None


class CompleteStepResponse(BaseModel):
    is_completed: bool


class SaveNotesRequest(BaseModel):
    reflection_text: str


class SaveNotesResponse(BaseModel):
    saved: bool


class PathwayProgress(BaseModel):
    """Pathway summary enriched with the current user's completion stats."""

    id: str
    slug: str
    title: str
    description: str | None
    cover_image_url: str | None = None
    status: str
    position: int
    step_count: int
    completed_count: int
    access_type: str = 'free'
    price_cents: int | None = None
    currency: str | None = None
    billing_interval: str | None = None


class EventSummary(BaseModel):
    id: str
    title: str
    description: str | None
    starts_at: datetime
    ends_at: datetime | None
    location_type: str
    # Booking state — computed in routes, not read from ORM attributes directly
    requires_booking: bool = False
    capacity: int | None = None
    booked_count: int = 0
    spots_remaining: int | None = None
    #: Whether the creator lets the public see the count. When False,
    #: ``capacity`` and ``spots_remaining`` both arrive as None — which
    #: on its own is indistinguishable from "unlimited", so clients must
    #: read this flag rather than inferring from the nulls.
    show_remaining_publicly: bool = True
    #: Availability status that survives the numbers being withheld.
    #: Hiding "Sold out" would send members to a checkout that cannot
    #: succeed, so this is reported either way.
    is_sold_out: bool = False
    booking_closes_at: datetime | None = None
    booking_note: str | None = None
    my_booking_status: str | None = None   # 'confirmed' | 'cancelled' | None
    can_book: bool = False
    can_cancel_booking: bool = False
    # Recurrence
    recurrence_series_id: str | None = None
    recurrence_label: str | None = None
    recurrence_index: int | None = None
    recurrence_total: int | None = None
    # Semantic Gathering Series membership (migration 105). Distinct
    # from the recurrence bulk-create tag above. Frontend uses these
    # to render "Included with {series_title}" copy on the public
    # Gathering detail when the access type is 'included_with_series'.
    series_id: str | None = None
    series_title: str | None = None
    # Series slug so the client can eventually link to a Series
    # page. Cheap to include today; no UI depends on it yet.
    series_slug: str | None = None
    # Cover art for the parent Series. Used as a hero-image
    # fallback when the Event itself has no ``thumbnail_url``.
    series_cover_image_url: str | None = None
    # ``True`` when the viewer holds a valid, in-window AccessPass
    # scoped to this Series. Lets the booking UI show the correct
    # state (Reserve vs Pass required) without a preemptive POST.
    user_has_series_pass: bool = False
    # Visibility
    is_public: bool = False
    # Thumbnail
    thumbnail_url: str | None = None
    # Lifecycle: active | cancelled | archived
    status: str = "active"
    # Booking access control — Gatherings 2.0 vocabulary. See
    # services/gathering_types.py. Values: free | included_with_collective |
    # included_with_pathway | paid_separately | invitation_only.
    booking_access_type: str = "included_with_collective"
    booking_required_pathway_id: str | None = None
    # Whether the current user has access to the required pathway (True when no restriction)
    user_has_pathway_access: bool = True
    # Remaining credits on the user's active AccessPass for this pathway (None = no pass / unlimited)
    pass_credits_remaining: int | None = None
    # Gatherings 2.0 — visible identity + attendance metadata.
    gathering_type: str = "other"
    attendance_format: str = "online"
    venue_name: str | None = None
    # Member-safe locality — same derivation rule as the detail
    # endpoint (see ``_derive_venue_locality``); always exposed.
    venue_locality: str | None = None
    # Human name of the Gathering's host (the User who created the row).
    # Kept as a plain string so the member-facing "Hosted by" line
    # doesn't need an extra profile round-trip.
    host_name: str | None = None
    # Public recording URL, when the caretaker has added one. Kept on
    # the summary so archive cards can surface a "Watch replay" CTA
    # without an extra detail round-trip. Sensitive meeting links +
    # arrival instructions remain on the detail endpoint (attendee-only).
    recording_url: str | None = None
    # Standalone paid Gatherings (Stage 4). Both are null for non-paid
    # access types. `sales_enabled` mirrors the platform feature flag so
    # the member UI can present a calm "Ticket sales aren't open yet"
    # state instead of a Buy button that would immediately 503.
    ticket_price_cents: int | None = None
    ticket_currency: str | None = None
    sales_enabled: bool = False


class MemberPlanSummaryOut(BaseModel):
    """Stage 4B.1 — the viewer's own agreement for one Payment Option.

    Every figure is the ``PurchasePlan``'s, so a discounted plan reads
    as the member agreed it and not as the Option is priced today. The
    creator may have edited the Option or the discount code since.

    Distinct from :class:`MemberPlanState`, which is deliberately narrow
    and exists for the recovery banner on ``payment_problem`` /
    ``suspended`` plans. This one covers every status and carries the
    money, because the purchased card has to show the arrangement.
    """

    status: str
    currency: str
    installment_amount_cents: int
    final_installment_amount_cents: int | None = None
    installments_expected: int
    installments_paid: int
    total_expected_cents: int
    paid_amount_cents: int
    remaining_amount_cents: int
    interval: str | None = None
    interval_count: int | None = None
    payment_option_schedule_id: str | None = None


class MemberOptionPurchaseOut(BaseModel):
    """Stage 4B.1 — what the viewer has already bought, per Option.

    Present only for Options the viewer has actually purchased, so an
    empty list means "nothing to say" and every card renders as before.
    Strictly viewer-scoped: computed for the authenticated caller alone
    and empty for a signed-out reader.

    ``blocks_repurchase`` is the till's own verdict, from
    ``checkout_orchestration.find_same_option_hold`` — the same
    predicate that would answer a checkout attempt with a 409. The card
    hides its buy buttons on exactly that signal, so the UI cannot
    forbid a purchase the backend would have allowed, and a legitimate
    repurchase (a completed, cancelled or failed plan) keeps working.
    """

    payment_option_id: str
    #: ``plan`` or ``pay_in_full``.
    kind: str
    blocks_repurchase: bool
    plan: MemberPlanSummaryOut | None = None


class MembershipPaymentMethodRequest(BaseModel):
    """Opening a hosted page to change the card on one membership.

    Where to come back to, and nothing else. Which agreement is being
    re-carded comes from the URL and the signed-in member, never from
    the body — a request that could name an agreement is a request
    that could name somebody else's.
    """

    success_url: str
    cancel_url: str


class MembershipPaymentMethodConfirm(BaseModel):
    """The Stripe Session the member has just come back from.

    An id, which is a claim rather than proof. The server re-reads the
    Session from Stripe and checks it against the agreement in both
    directions before anything moves.
    """

    session_id: str


class MembershipCheckoutRequest(BaseModel):
    """Opening recurring membership checkout for a Collective.

    Carries only where to come back to. No amount, interval or currency
    — those are the server's, read from the Collective and frozen onto
    the agreement, so a client cannot influence what is charged even if
    it tried. The same discipline as ``UnifiedCheckoutRequest``, where
    only the discount *code* travels and never a price.
    """

    success_url: str
    cancel_url: str


class BookingOriginOut(BaseModel):
    """What produced the viewer's place — see ``spaces.booking_origin``.

    ``kind`` is one of ``direct_ticket``, ``payment_option``,
    ``series_pass``, ``creator_manual`` or ``other``. The Option fields
    are set only for ``payment_option``.
    """

    kind: str
    payment_option_id: str | None = None
    payment_option_name: str | None = None


class EventDetail(EventSummary):
    location_url: str | None = None
    recording_url: str | None = None
    # Full venue details + access/arrival instructions. Endpoint scrubs
    # these for non-attendees so the schema always includes them.
    venue_address: str | None = None
    access_instructions: str | None = None
    # Member-safe locality (suburb + region) derived server-side from
    # ``venue_address``. Always exposed — filters out street-address
    # fragments so a public reader can see "South Croydon, VIC" while
    # ``venue_address`` (the full street address) stays behind the
    # attendee gate.
    venue_locality: str | None = None
    # Stage 3 — Payment Options that include this Gathering, as Ways to
    # join cards. The individual ticket is deliberately absent: it has
    # its own booking control on this surface already, and §9 says not
    # to redesign an established interface to make room for a sibling.
    payment_option_ways_to_join: list[WaysToJoinArrangementOut] = []
    # Stage 4 — may a member type a discount code on this surface?
    # Same resolution and the same caution as the Pathway field.
    discount_codes_enabled: bool = False
    #: Stage 4B — where the viewer's place came from, when they have
    #: one. ``my_booking_status`` says a place exists; this says which
    #: arrangement produced it, so the Individual ticket card stops
    #: claiming a seat a Payment Option earned. Read-only and purely
    #: descriptive: nothing is granted or withheld on the strength of
    #: it. ``None`` when there is no booking.
    my_booking_origin: BookingOriginOut | None = None
    #: Stage 4B.1 — the viewer's existing purchases of the Options
    #: offered above, so a card already bought stops selling itself.
    my_option_purchases: list[MemberOptionPurchaseOut] = []


class SeriesBookingResponse(BaseModel):
    booked: int
    already_booked: int
    skipped_full: int
    skipped_closed: int
    #: Occurrences the member is not entitled to reserve — no term
    #: pass, allowance spent, outside the pass window, or an access
    #: type that is not theirs. Added when this endpoint stopped
    #: booking them regardless; defaulted so existing clients that do
    #: not read it are unaffected.
    skipped_unavailable: int = 0
    total_in_series: int



class BookingResponse(BaseModel):
    status: str
    booking_id: str | None = None


class JoiningOfferSpace(BaseModel):
    """The least a person needs to recognise what they are buying."""

    slug: str
    name: str
    tagline: str | None = None
    creator_name: str | None = None
    timezone: str | None = None
    #: Whether this Collective has a readable About page for this
    #: viewer. False for ``visibility='private'``, where the joining
    #: surface is the only page they can reach — so the client knows
    #: not to offer a link that would 404.
    about_readable: bool = False


class JoiningOfferTerms(BaseModel):
    """The offer, never an agreement. Nobody holding one is reading this."""

    pricing_type: str | None = None
    amount_cents: int | None = None
    currency: str | None = None
    is_paid: bool = False
    one_time: bool = False
    #: Is payment actually required to join right now? False once the
    #: creator makes membership free, which is the case that would
    #: otherwise strand an approved person between the two lists.
    fee_applies: bool = False


class JoiningOffer(BaseModel):
    """What an invited or approved person may buy, and nothing else.

    An **allowlist**, for the same reason ``PublicCollectiveAbout`` is
    one: the alternative is relaxing ``get_space`` for people holding
    eligibility, which would hand them ``about_content``, the guidance
    bodies, ``home_tiles``, the Pathway list, ``joining_options`` and
    the member counts — every one of them the inside of a Collective
    they have not joined. Here a new private field is invisible until
    somebody writes it in.

    Served **only** to an authenticated caller who holds a pending
    invitation or an approved access request, checked server-side by
    ``collective_membership_eligibility.was_admitted_but_has_not_paid``.
    Everyone else gets 404 — not 403 — matching ``get_space`` and
    ``require_area``: a refusal must not confirm that a private
    Collective exists.

    Deliberately **not** in it: anything about other members, any
    Pathway, Gathering or Conversation, any content body, and any count.
    Somebody deciding whether to pay needs to know what it is, who runs
    it and what it costs.
    """

    space: JoiningOfferSpace
    terms: JoiningOfferTerms
    #: ``invitation`` or ``approval`` — which of the viewer's own
    #: records admits them. Their own record, so naming it discloses
    #: nothing they do not already hold.
    eligibility: str
    #: Asked of the same authority the checkout endpoint asks, so a
    #: button shown here cannot lead to a door that refuses.
    can_subscribe: bool = False
    subscribe_refusal: str | None = None


class PublicCollectiveAbout(BaseModel):
    """The public introduction to a Collective whose inside is private.

    An **allowlist**, written out field by field, and that is the whole
    design. The alternative — relaxing ``get_space`` for one Collective
    — would have handed an anonymous caller a payload carrying
    ``guidance_start_body``, ``guidance_focus_body``,
    ``guidance_links_body``, ``welcome_message``, ``home_tiles``, the
    Pathway list, ``joining_options`` and the member counts, and would
    have left every future field added to ``SpaceResponse`` public by
    default. Here a new private field is invisible unless somebody
    writes it in, which is the direction the mistake should run.

    Served only for the Collectives in
    ``routes.PUBLICLY_DISCOVERABLE_MANAGED_SLUGS`` — today, World
    Builders — because a Collective that is private *and* not
    deliberately on a public surface has no public introduction to
    give.

    What is deliberately in
    -----------------------
    ``about_content`` is the creator's own public story, which is the
    page's substance and the reason it is worth visiting; the Location
    and cover artwork, so it looks like itself; name, tagline,
    description and themes, which the discovery card already shows
    publicly anyway.

    What is deliberately out
    ------------------------
    Every ``guidance_*`` field (the member-only material), the welcome
    message (written for somebody who has arrived), ``home_tiles`` and
    ``area_access`` (a map of the inside), the Pathway list,
    ``joining_options`` (there is no public joining here), the member
    counts and anything per-viewer. A regression test asserts these
    names cannot appear in this model.
    """

    slug: str
    name: str
    tagline: str | None = None
    description: str | None = None
    #: The creator's public story. Reviewed for public suitability
    #: before this shipped — see the release report.
    about_content: str | None = None
    cover_image_url: str | None = None
    logo_url: str | None = None
    #: Atlas Location artwork, so the page carries the Collective's own
    #: identity rather than a generic frame.
    location_hero_artwork_url: str | None = None
    location_thumbnail_artwork_url: str | None = None
    location_name: str | None = None
    #: The creator's header choice and the resolved image. The Location
    #: fields above stay exactly as they are — the small island card on
    #: this page shows Location artwork whatever the header shows.
    header_image_preference: str = "location"
    header_image_url: str | None = None
    themes: list[str] = []
    creator_name: str | None = None
    #: True for a Collective whose membership the platform grants from
    #: eligibility. Drives the "For Creators" framing and the
    #: become-a-creator call to action.
    creator_only: bool = False


class SitemapCollective(BaseModel):
    """One Collective's public About page, for the sitemap.

    Deliberately two fields. A sitemap needs a URL and a date and
    nothing else; a payload carrying the card's name, pricing and
    counts would be a second public surface to keep in step with the
    first. The reporting classification that filters this list is
    **not** among them — it is an internal attribute and the
    filtering happens server-side so a public payload never carries
    it.
    """

    slug: str
    #: ``spaces.updated_at`` — when the Collective row last changed.
    #: A real recorded timestamp rather than "now", which would tell
    #: a crawler every page changed on every fetch.
    updated_at: datetime


class PublicSpaceCard(BaseModel):
    id: str
    slug: str
    name: str
    tagline: str | None
    description: str | None
    cover_image_url: str | None
    is_public: bool
    pathway_count: int
    member_count: int
    creator_name: str | None
    themes: list[str] = []
    pricing_type: str = 'free'
    pricing_amount_cents: int | None = None
    pricing_currency: str = 'AUD'
    pricing_note: str | None = None
    # How someone becomes a member. ``pricing_type`` above describes
    # price display and cannot answer this — a Collective may be
    # marked 'free' and still require a purchase to join. Explore
    # cards say "Free to join", so they need the real rule.
    join_policy: str = 'open'
    # A Collective whose membership the platform manages from creator
    # eligibility rather than from a Join button — World Builders
    # today. The card uses it for its "For Creators" badge and to
    # send a non-member to ``/for-creators`` instead of a Collective
    # page they cannot open.
    #
    # Deliberately a derived boolean rather than ``auto_grant_role``
    # itself. The client needs to know *that* a Collective is
    # creator-only, not which internal role string drives it, and a
    # public payload is the wrong place to publish the mechanism.
    creator_only: bool = False
    has_paid_internal_content: bool = False
    included_access_summary: str | None = None
    paid_content_summary: str | None = None
    # Auto-derived: True if the collective has at least one active paid pathway.
    derived_has_paid_internal_content: bool = False
    # Minimum price of any published paid pathway inside this collective (cents).
    # None means no paid pathways exist or pricing is not yet set.
    min_paid_pathway_price_cents: int | None = None
    # Atlas v1.2 — the collective's assigned Location artwork. Consumers
    # prefer the thumbnail for card displays and the hero for large previews,
    # falling back to `cover_image_url` for legacy spaces with no Location.
    location_hero_artwork_url: str | None = None
    location_thumbnail_artwork_url: str | None = None
    #: The Location's name, so a card can say where a Collective lives
    #: ("Moon Lagoon") alongside the creator's own branding.
    location_name: str | None = None
    #: The creator's header choice, and the image it resolves to. Both
    #: come from ``services/collective_header_image`` so a card shows
    #: the same image as the Collective's own header.
    header_image_preference: str = "location"
    header_image_url: str | None = None


# ---------------------------------------------------------------------------
# Space Resources (member-facing)
# ---------------------------------------------------------------------------

class CollectiveResourceResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    title: str
    description: str | None
    resource_type: str
    url: str | None
    file_name: str | None
    file_size: int | None
    sort_order: int
    created_at: datetime
    scope: str = "general"
    pathway_id: str | None = None
    source: str = "standalone"


class PathwayResourceItem(BaseModel):
    id: str
    title: str
    description: str | None
    resource_type: str
    url: str | None
    file_name: str | None = None
    file_size: int | None = None
    mime_type: str | None = None
    is_downloadable: bool = True
    step_id: str | None = None
    step_title: str | None = None
    # general | pathway_resource | pathway_step | pathway_step_content
    source: str = "pathway_step"


class PathwayResourceGroup(BaseModel):
    pathway_id: str
    pathway_title: str
    pathway_slug: str
    access_label: str
    resources: list[PathwayResourceItem]


class AggregatedResourcesResponse(BaseModel):
    standalone_resources: list[CollectiveResourceResponse]
    pathway_resource_groups: list[PathwayResourceGroup]


# ---------------------------------------------------------------------------
# Step Comments (Questions & discussion)
# ---------------------------------------------------------------------------

class StepCommentAuthor(BaseModel):
    id: str
    name: str | None

    @computed_field
    @property
    def display_name(self) -> str:
        # A post or comment must name its author, so this is one of the
        # surfaces that needs a neutral label rather than the option of
        # saying nothing.
        return (self.name or "").strip() or NEUTRAL_DISPLAY_NAME


class StepCommentItem(BaseModel):
    id: str
    body: str
    author: StepCommentAuthor
    created_at: datetime


class StepCommentCreate(BaseModel):
    body: str

    @field_validator("body")
    @classmethod
    def body_not_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Comment body cannot be empty.")
        if len(v) > 2000:
            raise ValueError("Comment body exceeds 2000 characters.")
        return v


# ---------------------------------------------------------------------------
# Notification Preferences
# ---------------------------------------------------------------------------

class NotificationPrefsResponse(BaseModel):
    space_id: str
    space_slug: str
    space_name: str
    # Email
    weekly_digest_email: bool
    daily_digest_email: bool
    admin_broadcast_email: bool
    gathering_reminder_email: bool
    new_post_email: bool
    comment_reply_email: bool
    pathway_comment_email: bool
    new_pathway_email: bool
    direct_message_email: bool
    # Push (TODO: wire up delivery when push system is implemented)
    push_enabled: bool
    push_gathering_reminders: bool
    push_replies: bool
    push_announcements: bool


class SpaceAccessStatus(BaseModel):
    """Current caller's access state for a specific Space."""
    is_member: bool
    membership_role: str | None       # learner | moderator | creator | None
    has_pending_request: bool          # pending access request exists
    has_pending_invite: bool           # invite exists for caller's email


class RetainedReservationOut(BaseModel):
    """An upcoming Gathering a former member still holds a paid place at.

    Deliberately thin: enough to recognise the Gathering and follow a
    link to it, and nothing about the Collective beyond its name and
    slug. The Gathering page itself applies the attendee gate that
    decides whether the join link and venue address are shown.
    """

    event_id: str
    event_title: str
    starts_at: datetime
    ends_at: datetime | None = None
    space_slug: str
    space_name: str
    booking_id: str


class DeparturePreview(BaseModel):
    """What leaving a Collective would mean for the signed-in member.

    Exists so the confirmation dialog states consequences rather than
    guessing at them. Every field is read-only and scoped to one
    Collective; nothing here changes anything.
    """

    #: False when a live payment plan blocks departure. The frontend
    #: must not offer the action when this is False.
    can_leave: bool
    #: Machine-readable refusal, or None. Today: ``live_payment_plan``,
    #: ``caretaker_role``, ``auto_managed_collective``, ``not_a_member``.
    blocked_reason: str | None = None

    live_payment_plans: int = 0
    active_passes: int = 0
    unused_credits: int = 0
    future_bookings: int = 0
    #: Of ``future_bookings``, the ones the member paid for. These stay
    #: reachable after departure; the remainder came with membership.
    purchased_future_bookings: int = 0
    purchased_pathways: int = 0
    #: Paid Pathway access that does NOT survive leaving, because
    #: ``included_with_offer`` is gated on active membership.
    membership_gated_paid_pathways: int = 0
    #: Offerings kept in Your Collection regardless.
    offerings_retained: int = 0
    #: The paid membership this departure would cancel, if any. Null
    #: throughout for a free Collective, so the dialog says nothing
    #: about billing rather than something vague.
    membership_amount_cents: int | None = None
    membership_currency: str | None = None
    membership_interval: str | None = None
    membership_interval_count: int = 1


class LeaveCollectiveResponse(BaseModel):
    """Result of a member ending their own membership."""

    left: bool
    space_name: str
    #: Offerings still available in Your Collection, so the success
    #: message can be specific instead of reassuring in the abstract.
    offerings_retained: int = 0


class AccessRequestOut(BaseModel):
    id: str
    space_id: str
    user_id: str
    user_display_name: str
    user_email: str
    status: str                        # pending | approved | declined
    message: str | None
    created_at: datetime


class InviteLookupResponse(BaseModel):
    """Public info about an invite, returned by token lookup (no auth required)."""
    id: str
    space_id: str
    space_name: str
    space_slug: str
    email: str
    name: str | None
    role: str


class AccessPassOut(BaseModel):
    """Member-facing AccessPass summary."""

    id: str
    pass_type: str
    status: str
    valid_from: datetime
    valid_until: datetime | None = None
    total_credits: int | None = None
    used_credits: int
    remaining_credits: int | None = None
    credits_per_week: int | None = None
    eligible_pathway_id: str | None = None
    option_name: str | None = None
    pathway_title: str | None = None
    created_at: datetime


class NotificationPrefsUpdate(BaseModel):
    weekly_digest_email: bool | None = None
    daily_digest_email: bool | None = None
    admin_broadcast_email: bool | None = None
    gathering_reminder_email: bool | None = None
    new_post_email: bool | None = None
    comment_reply_email: bool | None = None
    pathway_comment_email: bool | None = None
    new_pathway_email: bool | None = None
    direct_message_email: bool | None = None
    push_enabled: bool | None = None
    push_gathering_reminders: bool | None = None
    push_replies: bool | None = None
    push_announcements: bool | None = None
