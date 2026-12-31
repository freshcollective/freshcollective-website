export interface PathwaySummary {
  id: string
  slug: string
  title: string
  description: string | null
  cover_image_url: string | null
  status: 'draft' | 'active' | 'coming_soon' | 'archived'
  position: number
  access_type: 'free' | 'included' | 'one_time' | 'subscription' | 'included_with_offer' | 'included_with_offer'
  visibility?: PathwayVisibility
  pricing_mode: 'legacy' | 'payment_options'
  price_cents: number | null
  currency: string | null
  billing_interval: string | null
  /** How members experience this pathway. Defaults to
   *  'guided_experience' for every existing pathway. */
  pathway_type?: 'guided_experience' | 'knowledge_guide'
  user_has_access: boolean
  step_count: number
  unlock_offer_names: string[]
  /** Stage 2B — whether the Pathway's own price is on sale. Not
   *  derivable from `price_cents`, which survives a creator taking
   *  the offer down. */
  direct_purchase_available?: boolean
  /** Stage 2B gate. */
  multiple_purchase_options_enabled?: boolean
}

export interface SpaceResponse {
  id: string
  slug: string
  name: string
  tagline: string | null
  description: string | null
  about_content: string | null
  is_public: boolean
  /** When non-null, membership is auto-managed by Fresh Collective —
   *  join / request-access are hidden and settings are locked. Currently
   *  only used by the World Builders collective ('creator'). */
  auto_grant_role?: string | null
  status: string
  timezone: string
  cover_image_url: string | null
  /** The creator's header choice — see `lib/collectiveHeaderImage`. */
  header_image_preference?: string | null
  header_image_url?: string | null
  /** Optional "hosted by" mark shown subtly beside the collective name. */
  logo_url?: string | null
  pathways: PathwaySummary[]
  pricing_type: PricingType
  pricing_amount_cents: number | null
  pricing_currency: string
  pricing_note: string | null
  has_paid_internal_content: boolean
  included_access_summary: string | null
  paid_content_summary: string | null
  derived_has_paid_internal_content: boolean
  /**
   * Cheapest paid Pathway in this Collective, in cents, derived by the
   * backend (`spaces/pathway_pricing.py`) from published Payment Options
   * for payment-options Pathways and from `price_cents` only for legacy
   * ones. The single source of truth for "Pathways from $X".
   *
   * Never re-derive this from `pathways[].price_cents`: that column is
   * the legacy price and is stale on any Pathway switched to
   * `pricing_mode='payment_options'`.
   */
  min_paid_pathway_price_cents: number | null
  guidance_start_title: string | null
  guidance_start_body: string | null
  guidance_focus_title: string | null
  guidance_focus_body: string | null
  guidance_links_title: string | null
  guidance_links_body: string | null
  show_member_directory: boolean
  /** Public attribution — who leads this Collective. */
  creator_name?: string | null
  /** 'open' | 'purchase_required'. Free joining is the default. */
  join_policy?: JoinPolicy
  /** Areas this viewer may reach, resolved server-side. The single
   *  source for nav, Home tiles and route guards — never recomputed
   *  in a component. */
  area_access?: CollectiveArea[]
  /** Published, creator-nominated ways in. Empty on an open
   *  Collective, and empty on a purchase-required one whose creator
   *  has nominated none — which means "closed", never "free". */
  joining_options?: JoiningOption[]
  /** Stage 4 — may a member type a discount code on this
   *  Collective's purchase surfaces? Resolved server-side. */
  discount_codes_enabled?: boolean
  /** Authoritative counts injected by the ``get_space`` endpoint. Use
   *  these for sidebar/stats displays — do NOT derive counts from
   *  the ``/api/spaces/{slug}/members`` list, which is privacy-
   *  filtered for learner-role viewers. */
  /** Upcoming gatherings a member can still attend — published,
   *  active, future. Zero is a real answer the Home states plainly. */
  /** Home tiles already resolved server-side: creator order and
   *  overrides over the platform defaults, privacy settings applied. */
  home_tiles?: { key: string; image_url?: string | null; description?: string | null }[]
  upcoming_gathering_count?: number
  /** Published Offerings only; 0 when the viewer cannot reach the area. */
  published_offering_count?: number
  next_gathering_starts_at?: string | null
  learner_count: number
  leader_count: number
  /** Atlas v1.2 — the collective's assigned Location (hydrated by the
   *  space detail endpoint). Consumers prefer the thumbnail for cards
   *  and the hero for large previews. */
  location?: {
    id: string
    key: string
    name: string
    description: string | null
    hero_artwork_url: string | null
    thumbnail_artwork_url: string | null
    /** Long-form Atlas Entry from World Management — read-only in
     *  Creator Studio; helps the Creator understand the feeling and
     *  story of the chosen island. Editing lives in /admin/atlas. */
    atlas_entry?: string | null
  } | null
  /** Atlas v1.2 — the chosen Colour Palette drives collective-scoped CSS
   *  custom properties. Hydrated by the space detail endpoint. */
  colour_palette?: {
    key: string
    name: string
    palette: { primary: string; secondary: string; accent: string; background: string }
  } | null
  colour_palette_key?: string | null
  atmosphere_keys?: string[]
  /** Resolved atmosphere display names in the creator-authored order. */
  atmosphere_labels?: string[]
  identity_statement?: string | null
  welcome_message?: string | null
}

export interface SpaceSummary {
  id: string
  slug: string
  name: string
  tagline: string | null
  status: string
  is_public: boolean
}

export type ReleaseType =
  | 'immediate'
  | 'days_after_enrollment'
  | 'fixed_date'
  | 'after_previous'
  | 'manual'

export interface StepAvailability {
  is_locked: boolean
  reason: ReleaseType | null
  unlocks_at: string | null
  message: string | null
  release_type: ReleaseType
  release_offset_days: number | null
  release_at: string | null
  release_timezone: string | null
  release_previous_state: 'completed' | 'started'
}

/** Whether members are shown a Pathway Step at all. */
export type StepPublicationStatus = 'draft' | 'published'

export interface StepSummary {
  id: string
  slug: string
  title: string
  content_type: string
  estimated_minutes: number | null
  is_required: boolean
  position: number
  is_completed: boolean
  banner_image_url?: string | null
  availability?: StepAvailability
  /**
   * ``'draft'`` or ``'published'``. A member is only ever sent
   * published steps — the server filters the rest out — so a draft
   * reaching the client means a caretaker is previewing their own
   * Pathway, and the step is marked as one members cannot yet see.
   */
  publication_status?: StepPublicationStatus
}

export interface StepDetail extends StepSummary {
  content_body: string | null
  content_url: string | null
  reflection_text: string | null
  reflection_enabled: boolean
  discussion_enabled: boolean
  /** Set only when this step is the FIRST step in its section. */
  section_banner_image_url?: string | null
  /** Set only when this step is the FIRST step in its section. */
  section_title?: string | null
  /** Availability is always present on member-facing StepDetail responses. */
  availability?: StepAvailability
}

export interface PathwaySection {
  id: string
  /** URL-safe chapter identifier — the Knowledge Guide chapter
   *  switcher's `?section=` value. Empty string on older backend
   *  responses; the chapter helper handles that case. */
  slug?: string
  title: string
  position: number
  steps: StepSummary[]
  banner_image_url?: string | null
}

export interface PaymentOptionScheduleSummary {
  id: string
  name: string
  description: string | null
  schedule_type: 'pay_in_full' | 'recurring_installments' | 'manual'
  status: string
  total_amount_cents: number | null
  installment_amount_cents: number | null
  installment_count: number | null
  interval: string | null
  currency: string
  buyer_note: string | null
  position: number
  /** Backend-authoritative flag from
   *  ``_schedule_is_member_checkoutable``. When ``false`` the
   *  member surface must hide the schedule. Never re-derived on
   *  the frontend. */
  is_member_checkoutable: boolean
}

export interface PaymentOptionSummary {
  id: string
  name: string
  description: string | null
  payment_type: 'free' | 'one_time' | 'term_pass' | 'subscription'
  status: string
  term_start_date: string | null
  term_end_date: string | null
  sessions_per_week: number | null
  total_sessions: number | null
  price_per_session_cents: number | null
  calculated_total_cents: number | null
  override_total_cents: number | null
  effective_price_cents: number | null
  currency: string
  buyer_note: string | null
  position: number
  schedules: PaymentOptionScheduleSummary[]
}

/** FIP4B1 — the viewer's own finite-plan agreement over this
 *  Pathway / Series, populated only when the plan needs the
 *  member's attention (payment_problem / suspended). Absent for
 *  active/completed plans, non-holders, and anonymous viewers. */
export interface MemberPlanState {
  /** PurchasePlan id. Passed to POST /api/finite-plan/repair-session
   *  to start the FIP4B2 repair Checkout Session. The backend
   *  re-validates ownership + recoverable status; the id is only a
   *  hint from the client, never an authority. */
  id: string
  status: 'payment_problem' | 'suspended'
  payment_option_name: string | null
  installments_paid: number
  installments_expected: number
  grace_expires_at: string | null
  suspended_at: string | null
  recovery_required: boolean
}

export interface PathwayWithSteps {
  id: string
  slug: string
  title: string
  description: string | null
  cover_image_url: string | null
  status: string
  step_count: number
  completed_count: number
  steps: StepSummary[]
  sections: PathwaySection[]
  access_type: 'free' | 'included' | 'one_time' | 'subscription' | 'included_with_offer'
  pricing_mode: 'legacy' | 'payment_options'
  price_cents: number | null
  currency: string | null
  billing_interval: string | null
  /** Presentation type — the pathway landing branches on this to
   *  render either the Guided step list or the Knowledge Guide
   *  continuous document. Defaults server-side to
   *  'guided_experience'. */
  pathway_type?: 'guided_experience' | 'knowledge_guide'
  user_has_access: boolean
  payment_options: PaymentOptionSummary[]
  /** Stage 2B — whether the Pathway's own price is on sale right now,
   *  decided by the backend using the same rule the till applies.
   *
   *  Not derivable here: `price_cents` may be set on a Pathway nobody
   *  may buy individually, because Stage 2A made preserving a price
   *  the default rather than destroying it. Never infer an offer from
   *  the presence of an amount. */
  direct_purchase_available?: boolean
  /** Stage 2B gate. While false this surface keeps branching on
   *  `pricing_mode` exactly as it did before the flag existed. */
  multiple_purchase_options_enabled?: boolean
  /** Stage 2C — every arrangement a member could buy this Pathway
   *  through, in the resolver's order, with unavailable ones already
   *  dropped by the backend. Empty for a free or members-only Pathway.
   *  A surface renders these and never derives a price of its own. */
  ways_to_join?: WaysToJoinArrangement[]
  /** Stage 4B.1 — the viewer's purchases among the arrangements
   *  above. Same field and meaning as on the Gathering payload. */
  my_option_purchases?: MemberOptionPurchase[]
  /** Stage 4 — may a member type a discount code on this surface?
   *  Resolved server-side from UNIVERSAL_DISCOUNT_CODES_ENABLED. */
  discount_codes_enabled?: boolean
  /** FIP4B1 — surfaces the plan-recovery banner and suppresses
   *  standard purchase CTAs when present. */
  member_plan_state?: MemberPlanState | null
}

/** One row inside a Payment Option card. Field-compatible with
 *  `PaymentOptionScheduleSummary` so `ScheduleChoice` renders it
 *  without an adapter. */
export interface WaysToJoinSchedule {
  id: string
  name: string
  schedule_type: string
  total_amount_cents: number
  installment_amount_cents: number | null
  installment_count: number | null
  interval: string | null
  currency: string
  is_member_checkoutable: boolean
}

/** One purchase card: the Pathway's own price, or one Payment Option.
 *
 *  `source` decides which checkout the button calls. A `'direct'`
 *  arrangement carries no Option identifiers at all, so substituting
 *  one arrangement's price for another's is not expressible. */
/** Where a member's place at a Gathering came from. See the backend's
 *  ``spaces/booking_origin.py`` for how each kind is resolved. */
/** Stage 4B.1 — the viewer's own agreement for one Payment Option.
 *  Every figure is their ``PurchasePlan``'s, so a discounted plan reads
 *  as agreed rather than as the Option is priced today. */
export interface MemberPlanSummary {
  status: string
  currency: string
  installment_amount_cents: number
  final_installment_amount_cents: number | null
  installments_expected: number
  installments_paid: number
  total_expected_cents: number
  paid_amount_cents: number
  remaining_amount_cents: number
  interval: string | null
  interval_count: number | null
  payment_option_schedule_id: string | null
}

/** Stage 4B.1 — what the viewer has already bought, per Option.
 *
 *  ``blocks_repurchase`` is the backend's own repurchase verdict, so
 *  the card hides checkout exactly where the till would refuse it and
 *  nowhere else. Absent for Options never bought. */
export interface MemberOptionPurchase {
  payment_option_id: string
  kind: 'plan' | 'pay_in_full'
  blocks_repurchase: boolean
  plan: MemberPlanSummary | null
}

export interface BookingOrigin {
  kind:
    | 'direct_ticket'
    | 'payment_option'
    | 'series_pass'
    | 'creator_manual'
    | 'other'
  /** Set only for ``payment_option``. */
  payment_option_id: string | null
  payment_option_name: string | null
}

export interface WaysToJoinArrangement {
  source: 'direct' | 'payment_option'
  name: string | null
  description: string | null
  price_cents: number | null
  currency: string | null
  payment_option_id: string | null
  schedules: WaysToJoinSchedule[]
  included_titles: string[]
  is_bundle: boolean
}

/** Knowledge Guide continuous-document payload — returned by
 *  ``GET /api/spaces/{slug}/pathways/{pathway_slug}/guide``. Only
 *  valid for Knowledge Guide pathways; the endpoint returns 409 for
 *  Guided Experience pathways. */
export interface KnowledgeGuide {
  id: string
  slug: string
  title: string
  description: string | null
  cover_image_url: string | null
  pathway_type: 'knowledge_guide'
  orphan_steps: KnowledgeGuideStep[]
  sections: KnowledgeGuideSection[]
}

export interface KnowledgeGuideSection {
  id: string
  slug: string
  title: string
  banner_image_url: string | null
  steps: KnowledgeGuideStep[]
}

export interface KnowledgeGuideStep {
  id: string
  slug: string
  title: string
  /** Same block shape the per-step endpoint returns — rendered by
   *  the shared BlockList so guided and guide surfaces stay
   *  identical at the block level. */
  blocks: unknown[]
}

export interface CreatorSection {
  id: string
  pathway_id: string
  title: string
  position: number
  banner_image_url?: string | null
  created_at: string
}

export interface PathwayProgress {
  id: string
  slug: string
  title: string
  description: string | null
  cover_image_url: string | null
  status: 'draft' | 'active' | 'coming_soon' | 'archived'
  position: number
  step_count: number
  completed_count: number
  access_type: 'free' | 'included' | 'one_time' | 'subscription' | 'included_with_offer'
  price_cents: number | null
  currency: string | null
  billing_interval: string | null
}

export interface EventSummary {
  id: string
  title: string
  description: string | null
  starts_at: string
  ends_at: string | null
  location_type: 'zoom' | 'in_person' | 'async_recorded'
  requires_booking: boolean
  capacity: number | null
  booked_count: number
  spots_remaining: number | null
  /**
   * Whether the creator publishes the count. When false, `capacity`,
   * `booked_count` and `spots_remaining` all arrive empty — which is
   * indistinguishable from "unlimited" on its own, so read this rather
   * than inferring from the nulls. Optional because creator-side
   * payloads of this shape predate it; treat undefined as true.
   */
  show_remaining_publicly?: boolean
  /** Availability status that survives the numbers being withheld. */
  is_sold_out?: boolean
  booking_closes_at: string | null
  booking_note: string | null
  my_booking_status: 'confirmed' | 'cancelled' | 'pending_payment' | null
  /**
   * Stage 4B — which arrangement produced the place above.
   *
   * ``my_booking_status`` says a place exists; it cannot say what
   * bought it. Reading it as though it could is how the Individual
   * ticket card came to announce "Payment in progress" for a Payment
   * Option checkout the member had started elsewhere, and "Ticket
   * purchased" for a ticket they never bought. ``null`` when there is
   * no booking. Descriptive only — nothing is granted on its strength.
   */
  my_booking_origin?: BookingOrigin | null
  /** Stage 4B.1 — the viewer's purchases of the Options offered on
   *  this Gathering, so a card already bought stops selling itself.
   *  Empty for a signed-out reader. */
  my_option_purchases?: MemberOptionPurchase[]
  can_book: boolean
  can_cancel_booking: boolean
  recurrence_series_id: string | null
  recurrence_label: string | null
  recurrence_index: number | null
  recurrence_total: number | null
  /** Semantic Gathering Series membership (migration 105). Populated
   *  by the backend when the Event belongs to a Series; ``series_title``
   *  is a hydrated convenience so the ACCESS row can render "Included
   *  with {series_title}" without a second fetch. */
  series_id: string | null
  series_title: string | null
  series_slug?: string | null
  /** Cover art for the parent Series. Used as a hero-image fallback
   *  when the Event has no ``thumbnail_url``. */
  series_cover_image_url?: string | null
  /** Slug of the *published* Offer Page targeting this Event's Series,
   *  if one exists. Lets a "Buy series pass" CTA route to the right
   *  public page without a second round-trip. */
  /** True when the viewer holds a valid, in-window Series pass
   *  scoped to this Event's series. Lets the booking UI show the
   *  correct state (Reserve vs Pass required) without triggering a
   *  speculative POST. */
  user_has_series_pass?: boolean
  is_public: boolean
  thumbnail_url: string | null
  status: 'active' | 'cancelled' | 'archived'
  /** Gatherings 2.0 vocabulary; see `lib/gatheringTypes.ts`. Legacy
   *  values ('all_members', 'pathway_required') are normalised
   *  server-side and will not appear on new responses. */
  booking_access_type: string
  booking_required_pathway_id: string | null
  user_has_pathway_access: boolean
  pass_credits_remaining?: number | null
  /** Gathering identity + attendance metadata. */
  gathering_type: string
  attendance_format: 'online' | 'in_person' | 'hybrid'
  venue_name: string | null
  /** Member-safe locality (suburb + region) derived server-side
   *  from ``venue_address``; always exposed. Filters out street-
   *  address fragments — see ``_derive_venue_locality`` on the
   *  backend. */
  venue_locality: string | null
  /** Display name of the Gathering's host (User who created the row). */
  host_name: string | null
  /** Public recording URL — surfaces the "Watch replay" CTA on
   *  archive cards. Detail responses also expose it. */
  recording_url: string | null
  /** Standalone paid Gatherings — null unless the access type is
   *  `paid_separately` AND the caretaker has set a price. */
  ticket_price_cents: number | null
  ticket_currency: string | null
  /** Mirrors the platform's `standalone_gathering_sales_enabled` flag
   *  so the UI can render "Ticket sales aren't open yet" instead of a
   *  Buy button that would immediately 503. */
  sales_enabled: boolean
}

export interface EventDetail extends EventSummary {
  /** Stage 3 — Payment Options that include this Gathering, as Ways to
   *  join cards. Empty while the feature is off, and never contains
   *  the individual ticket: that keeps its own booking control. */
  payment_option_ways_to_join?: WaysToJoinArrangement[]
  /** Stage 4 — as above, for the Gathering surface. */
  discount_codes_enabled?: boolean
  location_url: string | null
  // recording_url inherited from EventSummary
  /** Full venue address + arrival instructions — the server scrubs
   *  these for non-attendees, so treat null as "not permitted to
   *  see" rather than "not set". */
  venue_address: string | null
  access_instructions: string | null
  // thumbnail_url and status inherited from EventSummary
}

export interface SeriesBookingResult {
  booked: number
  already_booked: number
  skipped_full: number
  skipped_closed: number
  total_in_series: number
}

export interface EventBooking {
  booking_id: string
  user_id: string
  name: string | null
  email: string
  booked_at: string
  status: 'confirmed' | 'cancelled' | 'pending_payment'
  source: string | null
  note: string | null
  attendance_status: 'pending' | 'attended' | 'no_show' | null
  attendance_marked_at: string | null
  /** Stage 3: DB-authoritative access-source label — Paid ticket,
   * Complimentary, Creator added, Included, Cancelled, Payment pending. */
  access_source: string
  /** Present only when a linked PaymentTransaction is 'succeeded'. */
  amount_paid_cents: number | null
  currency: string | null
  purchased_at: string | null
}

export interface CreatorMemberDetail {
  id: string
  display_name: string
  email: string
  space_role: 'learner' | 'moderator' | 'creator'
  joined_at: string
  is_creator: boolean
  image: MemberImage
}

export interface MemberBookingItem {
  booking_id: string
  event_id: string
  event_title: string
  event_starts_at: string
  event_location_type: string
  booking_status: 'confirmed' | 'cancelled'
  attendance_status: 'pending' | 'attended' | 'no_show' | null
  booked_at: string
}

export interface AddMemberResponse {
  result: 'added_as_member' | 'pending_invite_created' | 'invite_created' | 'already_member' | 'invite_already_pending'
  message: string
}

export interface MemberProfile {
  id: string
  display_name: string
  avatar_url: string | null
  space_role: 'learner' | 'moderator' | 'creator'
  joined_at: string
  bio: string | null
  profile_tagline: string | null
  is_creator: boolean
  image: MemberImage
}

export interface MemberPathwayAccessItem {
  id: string
  slug: string
  title: string
  pathway_status: string
  access_type: string
  price_cents: number | null
  currency: string | null
  billing_interval: string | null
  access_state: string           // accessible | locked | coming_soon | draft | archived
  access_label: string           // Free | Included | Purchased | Subscribed | Locked | Coming soon | Draft
  access_source: string | null
  total_steps: number
  completed_steps: number
  progress_pct: number
  last_activity_at: string | null
  enrollment_status: string | null
}

export interface PublicProfile {
  id: string
  display_name: string
  avatar_url: string | null
  bio: string | null
  profile_tagline: string | null
  is_creator: boolean
  image: MemberImage
  joined_platform: string | null   // own profile only
  spaces_led: string[]
}

export interface PostAuthor {
  id: string
  name: string | null
  // No email. Every member who could read a post used to receive the
  // author's address; ``display_name`` is what a surface renders, and
  // the API resolves it (neutral "Member" when there is no name).
  display_name: string
}

export interface ReactionCount {
  emoji: string
  count: number
  reacted: boolean
}

export interface CommentItem {
  id: string
  body: string
  image_url: string | null
  author: PostAuthor
  created_at: string
  reactions: ReactionCount[]
  // Community Phase 1
  parent_comment_id?: string | null
  parent_author_name?: string | null
  mentioned_user_ids?: string[]
}

/** Community Phase 1 — poll payload attached to a post. Result-visibility
 *  fields are resolved server-side; the client just renders what it's told. */
export interface PollViewData {
  allow_multiple: boolean
  is_anonymous: boolean
  show_results_before_vote: boolean
  closes_at: string | null
  total_voters: number
  user_has_voted: boolean
  can_edit: boolean
  is_closed: boolean
  show_results: boolean
  options: {
    id: string
    label: string
    position: number
    vote_count: number
    voted: boolean
  }[]
}

export interface StepComment {
  id: string
  body: string
  author: PostAuthor
  created_at: string
}

export type PostTypeValue =
  | 'reflection' | 'question' | 'poll' | 'announcement' | 'celebration' | 'share'
  // Legacy values are still round-tripped by the API.
  | 'prompt' | 'discussion'

export interface PostSummary {
  id: string
  post_type: PostTypeValue
  title: string | null
  body: string
  /** The first image, kept for compatibility with every surface that
   *  read it before a post could carry several. */
  image_url: string | null
  /** Every image on the post, in the order the author attached them.
   *
   *  Optional because fc-api and fc-web deploy from one push but not
   *  in one instant: a new page can briefly read a response without
   *  it. Read through `postImages()`, which falls back to
   *  `image_url`. */
  image_urls?: string[]
  is_pinned: boolean
  author: PostAuthor
  comment_count: number
  created_at: string
  reactions: ReactionCount[]
  // Community Phase 1
  mentioned_user_ids?: string[]
  poll?: PollViewData | null
}

export interface PostDetail extends Omit<PostSummary, 'comment_count'> {
  comments: CommentItem[]
  /** Where this discussion lives. Resolved server-side from the
   *  Channel the access gate already loaded. Nullable only for
   *  robustness against an older payload — reaching a PostDetail at
   *  all means the viewer may open this Channel's feed, so the name
   *  is always safe to link. */
  channel_slug?: string | null
  channel_name?: string | null
  channel_type?: string | null
  /** PATHWAYS / GATHERINGS / SERIES / PRIVATE / OPEN DISCUSSIONS, or
   *  null for the two system Channels, which belong to no group. */
  channel_group_label?: string | null
}

export interface ManualMember {
  id: string
  first_name: string
  last_name: string | null
  display_name: string
  email: string | null
  phone: string | null
  notes: string | null
  pass_label: string | null
  payment_option_id: string | null
  payment_option_name: string | null
  payment_status: 'unpaid' | 'pending' | 'paid' | 'complimentary'
  status: 'offline' | 'managed' | 'invited' | 'converted'
  created_at: string
  updated_at: string
}

export interface ManualMemberPathwayAccess {
  pathway_id: string
  pathway_title: string
  pathway_slug: string
  grant_id: string
  granted_at: string
  notes: string | null
}

export interface DirectMessageItem {
  id: string
  sender_id: string
  sender_name: string
  body: string
  is_read: boolean
  created_at: string
}

export interface MessageThreadSummary {
  thread_id: string
  other_user_id: string
  other_user_name: string
  last_message: string | null
  last_message_at: string | null
  unread_count: number
}

export interface MessageThreadDetail {
  thread_id: string
  space_id: string
  creator_id: string
  creator_name: string
  member_id: string
  member_name: string
  messages: DirectMessageItem[]
  unread_count: number
}

export interface PathwayUnlockOption {
  id: string
  name: string
  payment_type: string
}

/**
 * The resolved picture for a member, decided server-side.
 *
 * `kind` says which rung of the ladder they landed on — their own
 * photo, the Fresh Collective card for their initial, the neutral card,
 * or the letter alone. `initial` is present for every kind: it is the
 * card's alt text and the client's own last resort.
 */
export interface MemberImage {
  kind: 'photo' | 'alphabet' | 'neutral' | 'initial'
  url: string | null
  initial: string | null
  /** The card to draw if `url` fails to load. Photos only — see
   *  `services/member_image.MemberImage.fallback_url`. */
  fallback_url?: string | null
}

export interface UserProfile {
  id: string
  email: string
  name: string | null
  role: string
  bio: string | null
  display_name: string | null
  profile_tagline: string | null
  avatar_url: string | null
  is_public: boolean
  has_completed_onboarding: boolean
  has_completed_creator_onboarding: boolean
  interests: string[]
  /** "Include me in Ways to Connect" — the member's own switch over
   *  Recognition. Symmetric: off means they are shown to nobody and
   *  nobody is shown to them. Unrelated to the deployment feature
   *  flag that decides whether the surface exists at all. */
  ways_to_connect_enabled: boolean
  // SEC-009 — null = unverified. Frontend surfaces a verification
  // banner + resend action when this is null.
  email_verified_at: string | null
}

export interface NotificationPrefs {
  space_id: string
  space_slug: string
  space_name: string
  weekly_digest_email: boolean
  daily_digest_email: boolean
  admin_broadcast_email: boolean
  gathering_reminder_email: boolean
  new_post_email: boolean
  comment_reply_email: boolean
  direct_message_email: boolean
  pathway_comment_email: boolean
  new_pathway_email: boolean
  push_enabled: boolean
  push_gathering_reminders: boolean
  push_replies: boolean
  push_announcements: boolean
}

export interface NotificationItem {
  id: string
  notification_type: string
  title: string
  message: string
  url: string | null
  is_read: boolean
  created_at: string
  read_at: string | null
}

export interface NotificationsResponse {
  notifications: NotificationItem[]
  unread_count: number
}

/**
 * A Gathering a former member still holds a paid place at. Preserved
 * on departure and reachable through the per-reservation exception —
 * not a membership, and not a route to the Collective's other
 * Gatherings.
 */
export interface RetainedReservation {
  event_id: string
  event_title: string
  starts_at: string
  ends_at: string | null
  space_slug: string
  space_name: string
  booking_id: string
}

/** One person removed from a Collective, for the creator's view. */
export interface RemovedMember {
  user_id: string
  display_name: string
  email: string
  removal_kind: string | null
  removal_reason: string | null
  note: string | null
  rejoin_blocked: boolean
  /** Audit: the removal was taken while a plan was collecting. */
  payment_action_required: boolean
  /** Live: money is still outstanding now. Derived server-side from
   *  the plans themselves, so it clears itself when a plan is
   *  cancelled — by creator or admin — or ends naturally. */
  payment_action_outstanding: boolean
  live_payment_plan_id: string | null
  removed_at: string | null
  removed_by_display_name: string | null
  may_rejoin: boolean
}

export interface SpaceMembership {
  space_id: string
  space_name: string
  space_slug: string
  role: 'learner' | 'moderator' | 'creator'
  joined_at: string
  status: string
}

// ---------------------------------------------------------------------------
// Creator Studio
// ---------------------------------------------------------------------------

export interface GuidancePanel {
  guidance_start_title: string | null
  guidance_start_body: string | null
  guidance_focus_title: string | null
  guidance_focus_body: string | null
  guidance_links_title: string | null
  guidance_links_body: string | null
}

export interface CreatorSpaceDetail extends GuidancePanel {
  /** Whether the viewer owns this Collective (not merely moderates it). */
  is_owner?: boolean
  /**
   * Whether Offerings is available to this creator in THIS Collective.
   *
   * Resolved entirely server-side: the ``OFFERINGS_ENABLED`` master
   * switch AND the ``OFFERINGS_PILOT_COLLECTIVES`` allow-list, answered
   * by the same `offering_pilot.offerings_available_for` predicate the
   * member side already uses. There is deliberately no corresponding
   * list, slug or Collective id anywhere in the frontend — this field
   * is the only thing the UI knows about the pilot.
   *
   * Optional on the type because an older cached payload may not carry
   * it; every reader must treat a missing value as `false`.
   */
  offerings_available?: boolean
  id: string
  slug: string
  name: string
  tagline: string | null
  description: string | null
  about_content: string | null
  is_public: boolean
  /** See `SpaceResponse.auto_grant_role`. Locks Settings + hides join. */
  auto_grant_role?: string | null
  status: string
  timezone: string
  cover_image_url: string | null
  /** The creator's header choice and the image it resolves to — see
   *  `lib/collectiveHeaderImage`. Absent reads as 'location'. */
  header_image_preference?: string | null
  header_image_url?: string | null
  /** Optional "hosted by" mark shown subtly beside the collective name. */
  logo_url?: string | null
  themes: string[]
  pricing_type: PricingType
  /** Which door membership comes through. Read together with
   *  `pricing_type` as a single membership arrangement — see
   *  `lib/membershipArrangement`, which is the only thing that should
   *  interpret either column for a creator. The backend has always
   *  sent this (`creator.schemas.SpaceDetail`); it was simply never
   *  declared here, so the Pricing tab could not see it. */
  join_policy?: JoinPolicy
  pricing_amount_cents: number | null
  pricing_currency: string
  pricing_note: string | null
  has_paid_internal_content: boolean
  included_access_summary: string | null
  paid_content_summary: string | null
  derived_has_paid_internal_content: boolean
  /** When membership starts having to be paid for.
   *
   *  `_at` is the authoritative UTC instant; `_on` is that instant
   *  read back in the Collective's own timezone, which is the day the
   *  creator chose and the only one worth showing them. Both null
   *  when no transition is set — which is a paid Collective that
   *  charges new joiners and leaves existing members alone. */
  paid_membership_effective_at: string | null
  paid_membership_effective_on: string | null
  /** How many current members would be paused if that date passed
   *  now: active, not the owner, holding no subscription. Zero on a
   *  Collective that does not charge for membership. */
  members_needing_subscription: number
  /** Whether learners can see each other. Edited on the Collective
   *  Home settings tab; enforced server-side for the Members tile,
   *  the Members nav tab, the directory itself and Recognition. */
  show_member_directory: boolean
  // Atlas v1.2 identity fields — hydrated by the creator space detail response.
  location_id?: string | null
  location?: {
    id: string
    key: string
    name: string
    description: string | null
    hero_artwork_url: string | null
    thumbnail_artwork_url: string | null
    /** Long-form Atlas Entry from World Management — read-only in
     *  Creator Studio; helps the Creator understand the feeling and
     *  story of the chosen island. Editing lives in /admin/atlas. */
    atlas_entry?: string | null
  } | null
  colour_palette_key?: string | null
  colour_palette?: {
    key: string
    name: string
    palette: { primary: string; secondary: string; accent: string; background: string }
  } | null
  atmosphere_keys?: string[]
  atmosphere_labels?: string[]
  identity_statement?: string | null
  welcome_message?: string | null
  // Place & Feel — Discovery pillar. connection_style is set by
  // the Creator through Place & Feel; primary_place is the resolved
  // Geographic Location (null when connection_style is 'online').
  connection_style?: 'online' | 'in_person' | 'both'
  primary_place?: {
    id: string
    slug: string
    name: string
    region: string | null
    country_code: string
  } | null
}

/** How members experience a pathway. Guided Experience is the
 *  original per-step flow; Knowledge Guide renders the whole pathway
 *  as one continuous reference document. Same content model either
 *  way — the type only affects the member surface. */
export type PathwayType = 'guided_experience' | 'knowledge_guide'

/** `public` — anyone may find it and read its About page.
 *  `members` — only active members of the Collective may.
 *  Governs discovery only; it grants no access to any step. */
export type PathwayVisibility = 'public' | 'members'

export interface CreatorPathway {
  id: string
  slug: string
  title: string
  description: string | null
  practice_body: string | null
  cover_image_url: string | null
  status: 'draft' | 'active' | 'coming_soon' | 'archived'
  access_type: 'free' | 'included' | 'one_time' | 'subscription' | 'included_with_offer'
  /** Who may *discover* this Pathway. A separate question from
   *  `access_type`, which decides who may begin it — see
   *  `spaces/pathway_visibility.py`. Optional so a payload written
   *  before migration 191 still compiles; absent means `public`,
   *  which is what those rows are. */
  visibility?: PathwayVisibility
  pricing_mode: 'legacy' | 'payment_options'
  price_cents: number | null
  /** Stage 2B — whether the saved price is an active offer. While the
   *  gate below is off this is a mirror of pricing_mode + access_type
   *  + price, maintained server-side, and the API refuses writes to
   *  it. */
  direct_purchase_enabled?: boolean
  /** Stage 2B gate — whether individual purchase can run alongside
   *  Payment Options yet. */
  multiple_purchase_options_enabled?: boolean
  currency: string | null
  billing_interval: string | null
  is_sequential: boolean
  pathway_type: PathwayType
  position: number
  step_count: number
  updated_at: string | null
  created_at: string
}

export interface CreatorStep {
  id: string
  slug: string
  title: string
  content_type: 'text' | 'video' | 'reflection' | 'exercise' | 'audio'
  content_body: string | null
  content_url: string | null
  estimated_minutes: number | null
  is_required: boolean
  position: number
  section_position: number | null
  section_id: string | null
  reflection_enabled: boolean
  discussion_enabled: boolean
  banner_image_url?: string | null
  // Drip scheduling — populated by the creator step endpoint.
  release_type?: ReleaseType
  release_offset_days?: number | null
  release_at?: string | null
  release_timezone?: string | null
  release_previous_state?: 'completed' | 'started'
  /** ``'draft'`` or ``'published'`` — see ``lib/stepPublication``. */
  publication_status?: StepPublicationStatus
}

export interface CreatorEvent {
  id: string
  title: string
  description: string | null
  /**
   * Null while a duplicated Gathering is still a dateless draft —
   * migration 175 made the column nullable so a duplicate can exist
   * before its date is chosen. Creator surfaces must handle it; member
   * surfaces never see one, because publishing without dates is
   * refused.
   */
  starts_at: string | null
  ends_at: string | null
  location_type: 'zoom' | 'in_person' | 'async_recorded'
  location_url: string | null
  recording_url: string | null
  is_published: boolean
  is_public: boolean
  requires_booking: boolean
  capacity: number | null
  /** Creator-side mirror of the public display setting. */
  show_remaining_publicly?: boolean
  /** "Notify Collective members" — read only at first publication. */
  notify_members?: boolean
  booking_closes_at: string | null
  booking_note: string | null
  booked_count: number
  attended_count: number
  no_show_count: number
  thumbnail_url: string | null
  status: 'active' | 'cancelled' | 'archived'
  recurrence_series_id: string | null
  recurrence_label: string | null
  recurrence_index: number | null
  recurrence_total: number | null
  /** Semantic Gathering Series membership (migration 105).
   *  Distinct from ``recurrence_series_id`` above: a bulk-created
   *  batch may set both; a hand-created event can be attached to a
   *  Series independently. */
  series_id: string | null
  created_at: string
  /** Gatherings 2.0 vocabulary — see `lib/gatheringTypes.ts`. */
  gathering_type: string
  attendance_format: 'online' | 'in_person' | 'hybrid'
  venue_name: string | null
  /** Public location label — the only location a viewer who has
   *  not booked ever sees. See app/spaces/venue_projection.py. */
  venue_locality: string | null
  venue_address: string | null
  access_instructions: string | null
  booking_access_type: string
  booking_required_pathway_id: string | null
  /** Standalone paid Gatherings — nullable except on published paid events. */
  ticket_price_cents: number | null
  ticket_currency: string | null
  /** Creator-facing sales aggregate; null for non-paid Gatherings. */
  ticket_sales: TicketSalesSummary | null
}

export interface TicketSalesSummary {
  status: 'open' | 'sold_out' | 'closed' | 'cancelled' | 'ended' | 'not_paid'
  paid_ticket_count: number
  complimentary_count: number
  confirmed_booking_count: number
  active_hold_count: number
  remaining_capacity: number | null
  gross_ticket_revenue_cents: number
  revenue_currency: string | null
  has_completed_ticket_sales: boolean
  has_active_payment_holds: boolean
  sales_enabled: boolean
  /** Stage 3 — whether this Gathering may be included in a Payment
   *  Option. A different question from `sales_enabled`, which is about
   *  its own ticket, and answered by the backend rather than derived
   *  here. */
  payment_option_gatherings_enabled?: boolean
  stripe_mode: 'test' | 'live'
}

export interface CreatorPost {
  id: string
  post_type: string
  title: string | null
  body: string
  image_url: string | null
  is_pinned: boolean
  is_visible: boolean
  created_at: string
  author_name: string
}

export type MediaAssetType = 'image' | 'video' | 'audio' | 'document' | 'other'
export type MediaAssetStatus = 'active' | 'archived'

export interface CreatorMediaAsset {
  id: string
  space_id: string
  uploaded_by_user_id: string
  title: string
  description: string | null
  /** Optional alt text used when this asset is rendered (images, covers). */
  alt_text: string | null
  /** Comma-separated tag list (lightweight, no separate tag table). */
  tags: string | null
  original_filename: string
  stored_filename: string
  storage_path: string
  file_url: string
  mime_type: string
  media_type: MediaAssetType
  file_size_bytes: number
  extension: string
  status: MediaAssetStatus
  /** Unified Library folder — nullable ("All items"). */
  folder_id?: string | null
  /** Count of pathway-block references (read-only). */
  usage_count: number
  created_at: string
  updated_at: string
}

// ── Unified Library ─────────────────────────────────────────────────
//
// One creator surface over two backing stores. The creator never sees
// which store an item lives in — the frontend just reads
// ``LibraryItem`` from ``GET /api/creator/spaces/{slug}/library``.

/** Category the unified Library sorts items into. Maps loosely to
 *  MIME family for files; ``link`` is the SpaceResource kind. */
export type LibraryMediaType = 'image' | 'video' | 'audio' | 'document'

export interface LibraryFolder {
  id: string
  name: string
  position: number
  item_count: number
}

export interface LibraryFileInfo {
  url: string
  mime_type: string | null
  size_bytes: number | null
  original_filename: string | null
  media_type: LibraryMediaType
  extension: string | null
}

export interface LibraryLinkInfo {
  url: string
  resource_type: string
}

export interface LibraryItem {
  /** 'file' = ``CreatorMediaAsset``; 'link' = ``SpaceResource``.
   *  Implementation detail — used only to route mutations to the
   *  right endpoint. Not surfaced to the creator. */
  kind: 'file' | 'link'
  id: string
  title: string
  description: string | null
  folder_id: string | null
  used_in_count: number
  file: LibraryFileInfo | null
  link: LibraryLinkInfo | null
  created_at: string
  updated_at: string
}

export interface LibraryListResponse {
  items: LibraryItem[]
  total: number
  limit: number
  offset: number
  folders: LibraryFolder[]
}

export interface StepResource {
  id: string
  resource_type: 'video' | 'audio' | 'pdf' | 'file' | 'link'
  title: string
  description: string | null
  url: string | null
  file_name: string | null
  file_size: number | null
  mime_type: string | null
  position: number
  is_downloadable: boolean
  created_at: string
}

export type JoinPolicy = 'open' | 'purchase_required'

export type CollectiveArea =
  | 'about' | 'home' | 'gatherings' | 'pathways'
  | 'conversations' | 'members' | 'messages'
  // Fixed public like 'about' — it is a purchasing surface. Also gated
  // by the Offerings feature flag, which the backend applies when it
  // builds ``area_access``, so while the feature is off this value
  // simply never appears and every surface hides together.
  | 'offerings'

export type AreaPolicy = 'public' | 'members' | 'active_access'

export interface JoiningOptionSchedule {
  id: string
  name: string
  schedule_type: string
  total_amount_cents: number
  installment_amount_cents: number | null
  installment_count: number | null
  interval: string | null
  currency: string
  is_member_checkoutable: boolean
}

export interface JoiningOption {
  id: string
  name: string
  description: string | null
  buyer_note: string | null
  /** Headline figure only. The commitment lives on `schedules`. */
  price_cents: number | null
  currency: string
  payment_type: string
  term_start_date: string | null
  term_end_date: string | null
  /** Published, checkoutable ways to pay. The checkout endpoint
   *  requires the chosen schedule's id, so a door without these
   *  cannot complete a purchase. */
  schedules: JoiningOptionSchedule[]
  /** What buying this grants, from the option's own grant rows —
   *  the same rows fulfilment reads. */
  included_titles?: string[]
  /** Session allowance from the Series grant, where there is one. */
  sessions_per_week?: number | null
  sessions_total?: number | null
}

/**
 * One member's own view of belonging to one Collective.
 *
 * Mirrors `collective_membership_view.membership_state`. Everything
 * about money in `subscription` comes from the agreement the member
 * actually signed, never from the Collective's current list price —
 * a creator who re-priced yesterday has not re-priced them.
 */
export interface MembershipAgreement {
  id: string
  status: 'pending' | 'active' | 'past_due' | 'cancel_scheduled' | 'ended' | 'cancelled' | 'failed'
  amount_cents: number
  currency: string
  interval: string
  interval_count: number
  /** Paid once, with nothing to renew. Every surface branches on
   *  this: no renewal date, no cancel-renewal, no card to keep
   *  current — each would imply a future charge that is not coming. */
  is_one_time: boolean
  /** Paid, and waiting on fulfilment rather than on the member. */
  awaiting_payment_verification?: boolean
  current_period_end: string | null
  cancel_at_period_end: boolean
  /** When the next charge falls, or null when renewal is off. */
  renews_at: string | null
  /** When access runs out, or null when it is renewing. */
  access_until: string | null
  /** Only while recovery is running. */
  grace_expires_at: string | null
  started_at: string | null
  ended_at: string | null
}

export interface MembershipState {
  /** ``timezone`` is the Collective's own — the reference every
   *  membership date is rendered in, on screen and in email. */
  space: { id: string, slug: string, name: string, timezone?: string | null }
  is_member: boolean
  membership_status: string | null
  is_owner: boolean
  offer: {
    pricing_type: PricingType
    amount_cents: number | null
    currency: string
    is_paid: boolean
    /** Monthly and annual only — a one-off joining fee has no
     *  subscription to open, so nothing may imply it does. */
    subscribable: boolean
  }
  transition: {
    effective_at: string | null
    effective_on: string | null
    has_passed: boolean
    /** This member still has to do something about it. */
    action_needed: boolean
  }
  subscription: MembershipAgreement | null
  actions: {
    can_subscribe: boolean
    subscribe_refusal: string | null
    can_cancel_renewal: boolean
    can_resume: boolean
    can_update_payment_method: boolean
    can_continue_checkout: boolean
  }
}

export type PricingType = 'free' | 'paid_one_time' | 'paid_monthly' | 'paid_annual' | 'invite_only' | 'coming_soon'

export type ResourceType = 'link' | 'file' | 'replay' | 'guide' | 'template' | 'audio' | 'video' | 'other'

export interface CollectiveResource {
  id: string
  title: string
  description: string | null
  resource_type: ResourceType
  url: string | null
  file_name: string | null
  file_size: number | null
  sort_order: number
  created_at: string
  scope?: 'general' | 'pathway'
  pathway_id?: string | null
  source?: string
}

export interface PathwayResourceItem {
  id: string
  title: string
  description: string | null
  resource_type: string
  url: string | null
  file_name: string | null
  file_size: number | null
  mime_type: string | null
  is_downloadable: boolean
  step_id: string | null
  step_title: string | null
  source: string
}

export interface PathwayResourceGroup {
  pathway_id: string
  pathway_title: string
  pathway_slug: string
  access_label: string
  resources: PathwayResourceItem[]
}

export interface AggregatedResourcesResponse {
  standalone_resources: CollectiveResource[]
  pathway_resource_groups: PathwayResourceGroup[]
}

export interface ResourcePathwayInfo {
  id: string
  slug: string
  title: string
}

export interface CreatorResource extends CollectiveResource {
  /** v2 status — includes 'archived' */
  status: 'draft' | 'published' | 'archived'
  /** v2 many-to-many. Empty array = General. */
  pathways: ResourcePathwayInfo[]
  /** Count of pathway-block references (read-only) */
  usage_count: number
  /** Legacy back-compat fields — still populated, but new UI uses `pathways`. */
  scope: 'general' | 'pathway'
  pathway_id: string | null
  updated_at: string
}

export interface ResourceUsageReference {
  kind: 'step_block' | 'about_block'
  pathway_id: string | null
  pathway_title: string | null
  pathway_slug: string | null
  step_id: string | null
  step_title: string | null
  step_slug: string | null
  href: string | null
}

export interface ResourceUsageResponse {
  resource_id: string
  references: ResourceUsageReference[]
}

export interface MediaUsageReference {
  kind: string
  pathway_id: string | null
  pathway_title: string | null
  pathway_slug: string | null
  step_id: string | null
  step_title: string | null
  step_slug: string | null
  label: string | null
}

export interface MediaUsageResponse {
  media_id: string
  references: MediaUsageReference[]
}

/**
 * The public introduction to a Collective whose inside is private.
 *
 * Mirrors the server allowlist in
 * ``spaces.schemas.PublicCollectiveAbout``. Deliberately NOT an
 * extension of `SpaceResponse`: the point of the allowlist is that a
 * field added to the private payload is invisible here unless somebody
 * writes it in.
 */
export interface PublicCollectiveAbout {
  slug: string
  name: string
  tagline: string | null
  description: string | null
  /** The creator's public story. */
  about_content: string | null
  cover_image_url: string | null
  logo_url: string | null
  /** See `lib/collectiveHeaderImage`. Defaults to 'location' for
   *  every Collective that has not chosen. */
  header_image_preference?: string | null
  header_image_url?: string | null
  location_hero_artwork_url: string | null
  location_thumbnail_artwork_url: string | null
  location_name: string | null
  themes: string[]
  creator_name: string | null
  creator_only: boolean
}

export interface PublicSpaceCard {
  id: string
  slug: string
  name: string
  tagline: string | null
  description: string | null
  cover_image_url: string | null
  is_public: boolean
  pathway_count: number
  member_count: number
  creator_name: string | null
  themes: string[]
  pricing_type: PricingType
  pricing_amount_cents: number | null
  pricing_currency: string
  pricing_note: string | null
  has_paid_internal_content: boolean
  included_access_summary: string | null
  paid_content_summary: string | null
  derived_has_paid_internal_content: boolean
  /** Atlas v1.2 — the collective's assigned Location artwork. Prefer the
   *  thumbnail for card displays, hero for large previews, and fall back
   *  to `cover_image_url` for legacy spaces with no Location assigned. */
  location_hero_artwork_url?: string | null
  location_thumbnail_artwork_url?: string | null
  /** Where the Collective lives, e.g. "Moon Lagoon". */
  location_name?: string | null
  /** The creator's header choice, and the image it resolves to —
   *  see `lib/collectiveHeaderImage`. */
  header_image_preference?: string | null
  header_image_url?: string | null
  min_paid_pathway_price_cents: number | null
  /** How someone becomes a member. Authoritative over
   *  `pricing_type` for any statement about joining. */
  join_policy?: JoinPolicy
  /** A Collective whose membership the platform grants from creator
   *  eligibility rather than from a Join button — World Builders
   *  today. Drives the "For Creators" badge and sends a non-member to
   *  `/for-creators` rather than to pages they cannot open. */
  creator_only?: boolean
}

export interface SpaceInvitation {
  id: string
  space_id: string
  email: string
  name: string | null
  role: 'learner' | 'moderator' | 'creator'
  note: string | null
  invited_by_id: string
  token: string
  payment_option_id: string | null
  payment_option_name: string | null
  payment_status: string
  sent_at: string | null
  created_at: string
}

export interface SpaceAccessStatus {
  is_member: boolean
  membership_role: 'learner' | 'moderator' | 'creator' | null
  has_pending_request: boolean
  has_pending_invite: boolean
}

/**
 * What an invited or approved person may buy — a deliberately thin
 * allowlist, mirroring the backend's ``JoiningOffer``.
 *
 * Carries nothing from inside the Collective: no About story, no
 * guidance bodies, no Pathways, Gatherings or Conversations, no member
 * data and no counts. Adding a field here means adding it on the
 * server first, which is the direction that mistake should run.
 */
export interface JoiningOffer {
  space: {
    slug: string
    name: string
    tagline: string | null
    creator_name: string | null
    timezone: string | null
    /** False for a private Collective — do not link to About. */
    about_readable: boolean
  }
  terms: {
    pricing_type: string | null
    amount_cents: number | null
    currency: string | null
    is_paid: boolean
    one_time: boolean
    /** Is payment required to join right now? */
    fee_applies: boolean
  }
  /** Which of the viewer's own records admits them. */
  eligibility: 'invitation' | 'approval'
  can_subscribe: boolean
  subscribe_refusal: string | null
}

export interface AccessRequest {
  id: string
  space_id: string
  user_id: string
  user_display_name: string
  user_email: string
  status: 'pending' | 'approved' | 'declined'
  message: string | null
  created_at: string
  /**
   * Approved and not yet admitted, whether or not a fee is owed.
   *
   * Survives a creator making membership free: the signal is the
   * approval's own `admitted_at`, not the price.
   */
  awaiting_admission?: boolean
  /**
   * Approved, and still not a member because the fee is unpaid.
   *
   * Only ever true on a paid Collective: approval there establishes
   * eligibility to join rather than granting membership, so the person
   * is in neither the pending queue nor the member list until they pay.
   * Computed by the server per row from live facts, so it stops being
   * true the moment they pay or are added by hand.
   */
  awaiting_payment?: boolean
}

export interface InviteLookupResponse {
  id: string
  space_id: string
  space_name: string
  space_slug: string
  email: string
  name: string | null
  role: 'learner' | 'moderator' | 'creator'
}

export interface ContinueResponse {
  space_slug: string
  pathway_slug: string
  pathway_title: string
  step_slug: string
  step_title: string
  all_complete: boolean
}

export type StepBlockType =
  | 'heading'
  | 'text'
  | 'image'
  | 'video_embed'
  | 'audio'
  | 'file_download'
  | 'link'
  | 'reflection_prompt'
  | 'exercise'
  | 'callout'
  | 'divider'
  | 'embed'
  | 'button'
  | 'resource'
  | 'columns'

export interface StepBlockMedia {
  id: string
  title: string
  file_url: string
  media_type: MediaAssetType
  mime_type: string
  original_filename: string
}

/** Live snapshot of the linked SpaceResource included in step/about block responses. */
export interface StepBlockResource {
  id: string
  title: string
  description: string | null
  resource_type: ResourceType
  url: string | null
  file_name: string | null
  status: 'draft' | 'published'
  scope: 'general' | 'pathway'
}

export interface StepBlock {
  id: string
  step_id: string
  block_type: StepBlockType
  position: number
  content: string | null
  label: string | null
  caption: string | null
  /** Optional creator-supplied title for a media block (video, audio,
   *  file download). ``null`` on every block authored before the field
   *  existed, and on every block type that does not offer it. */
  heading: string | null
  /** Exercise blocks only: whether members get a private response
   *  area. ``null`` means enabled — every block authored before the
   *  field existed. Absent from ``PathwayAboutBlock`` on purpose. */
  response_enabled: boolean | null
  embed_url: string | null
  media_asset_id: string | null
  media_asset: StepBlockMedia | null
  resource_id: string | null
  resource: StepBlockResource | null
  container_style: string | null
  created_at: string
  updated_at: string
}

export interface PathwayAboutBlock {
  id: string
  pathway_id: string
  block_type: StepBlockType
  position: number
  content: string | null
  label: string | null
  caption: string | null
  /** Optional creator-supplied title for a media block (video, audio,
   *  file download). ``null`` on every block authored before the field
   *  existed, and on every block type that does not offer it. */
  heading: string | null
  embed_url: string | null
  media_asset_id: string | null
  media_asset: StepBlockMedia | null
  resource_id: string | null
  resource: StepBlockResource | null
  container_style: string | null
  created_at: string
  updated_at: string
}

// ---------------------------------------------------------------------------
// Creator Billing
// ---------------------------------------------------------------------------

export interface CreatorPlanOut {
  // Identity + pricing
  id: string
  name: string
  slug: string
  description: string | null
  /** Null for Organisation ("Talk to us"). Every other plan has a price. */
  monthly_price_cents: number | null
  currency: string

  // Legacy DB-backed limit fields (kept for admin plan-editor UI and
  // backwards compatibility; the canonical values live in the capability
  // fields below).
  transaction_fee_basis_points: number | null
  collective_limit: number | null
  pathway_limit: number | null
  media_storage_limit_mb: number | null
  creator_admin_seat_limit: number | null

  // Canonical capability record (mirrors backend/app/creator/plan_config.py).
  // Numeric fields left as `null` mean "to be defined in creator plan design"
  // — render "To be defined" in the UI, never guess a value.
  tagline: string
  positioning: string

  active_collective_limit: number | null
  member_allowance_per_collective: number | null
  pooled_member_allowance: number | null
  caretaker_limit_per_collective: number | null
  storage_allowance_mb: number | null

  /** 'atlas_subset' | 'atlas_full' | 'atlas_and_cornerstones' */
  location_scope: string
  /** 'basic' | 'standard' | 'advanced' */
  analytics_level: string

  paid_offers_enabled: boolean
  pathways_enabled: boolean
  gatherings_enabled: boolean
  resources_enabled: boolean
  automations_enabled: boolean
  commercial_use: boolean
  approval_required: boolean
  /** False for Organisation — no self-service subscription. */
  is_self_service: boolean
  /** False for Organisation — no self-service checkout. */
  is_purchasable: boolean

  card_headline: string
  card_features: string[]
}

export interface CreatorInvoiceOut {
  id: string
  number: string | null
  created_at: string
  period_start: string | null
  period_end: string | null
  amount_paid_cents: number
  amount_due_cents: number
  currency: string
  /** paid | open | draft | uncollectible | void | unknown */
  status: string
  hosted_invoice_url: string | null
  invoice_pdf: string | null
  description: string | null
}

export interface CreatorInvoicesResponse {
  invoices: CreatorInvoiceOut[]
  /** ``false`` when the caller has no live Stripe subscription
   *  (Founding Creator, Community, no plan) — the UI renders a
   *  "not applicable" state rather than an empty list. */
  billed_via_stripe: boolean
}


export interface CreatorSubscriptionOut {
  id: string
  status: 'active' | 'trialing' | 'past_due' | 'cancelled' | 'unpaid'
  starts_at: string
  ends_at: string | null
  stripe_connected: boolean
  /** 'stripe_paid' when the sub is Stripe-billed, 'manual_grant' when
   *  admin-comped (Founding Creator, Community). */
  source?: 'stripe_paid' | 'manual_grant'
  /** Why a manual grant was made, from the backend's PLAN_GRANT_REASONS.
   *  Null for Stripe-billed subs. `source` alone cannot tell a
   *  complimentary grant from any other administrative one. */
  grant_reason?:
    | 'comp' | 'beta' | 'migration' | 'correction'
    | 'temporary' | 'replacement' | 'internal' | 'other'
    | null
  /** Renewal date from Stripe. Populated for source='stripe_paid' subs. */
  current_period_end?: string | null
  /** True when the creator has scheduled a cancellation at period end. */
  cancel_at_period_end?: boolean
  /** Fresh Collective's 7-day grace deadline after a failed invoice. */
  grace_expires_at?: string | null
  /** Populated when a Pro → Creator downgrade is scheduled. */
  pending_downgrade_plan_slug?: string | null
  pending_downgrade_effective_at?: string | null
}

export interface CreatorUsage {
  collectives_used: number
  pathways_used: number
  media_storage_used_mb: number | null
}

/** One of the nine states the backend derives from Stripe's own fields. */
export type ConnectOnboardingState =
  | 'not_started'
  | 'onboarding'
  | 'verifying'
  | 'action_required'
  | 'transfers_only'
  | 'ready'
  | 'restricted'
  | 'unsupported'
  | 'closed'

/** A single outstanding Stripe requirement, as the backend stores it. */
export interface ConnectRequirementEntry {
  description: string | null
  /** 'user' means the creator must act; 'stripe' means Stripe is reviewing. */
  awaiting_action_from: string | null
  restricts_capabilities: string[]
  errors: unknown[]
}

/**
 * Mirrors the backend ``ConnectStatusResponse``
 * (``GET /api/creator/stripe-connect/status``).
 *
 * The frontend treats every field here as authoritative and derives no
 * state of its own — the backend already projected it from Stripe's v2 and
 * v1 account objects.
 *
 * Note the two separate facts that are easy to conflate: ``state ===
 * 'ready'`` says the Stripe account *can* be paid out to, while
 * ``connect_routing_enabled`` says Fresh Collective is actually sending
 * sales through it. Only the second means a creator's money has moved to
 * the new path.
 */
/** One actual bank payout, as Stripe reported it. */
export interface CreatorBankPayout {
  amount_cents: number
  currency: string
  /** Stripe's own status. ``paid`` is the only one that means the money
   *  reached the bank. */
  status: 'pending' | 'in_transit' | 'paid' | 'failed' | 'canceled'
  arrival_date: string | null
  initiated_at: string | null
}

export interface CreatorBankPayoutsResponse {
  payouts: CreatorBankPayout[]
  /** When Fresh Collective last read these from Stripe. */
  synced_at: string | null
  /** Another page of already-imported payouts exists. */
  has_more: boolean
  /** Stripe has confirmed there are no older payouts left to import. False
   *  while the import is still walking backwards — the page must say so
   *  rather than present a partial history as complete. */
  history_complete: boolean
}

export interface CreatorStripeConnectStatus {
  connected: boolean
  state: ConnectOnboardingState
  /** 'test' | 'live'. Never shown to creators. */
  stripe_mode: string
  /** Never rendered — present for support tooling only. */
  stripe_account_id: string | null

  transfers_status: string | null
  transfers_status_codes: string[]
  payouts_status: string | null
  payouts_status_codes: string[]
  transfers_enabled: boolean
  payouts_enabled: boolean

  details_submitted: boolean
  requirements: ConnectRequirementEntry[]
  requirements_deadline: string | null
  action_required: boolean

  external_account_count: number
  payout_interval: string | null
  payout_delay_days: number | null
  /** The payout bank account, masked. Null when Stripe has told us nothing
   *  — a real state, not an error. Never an account or routing number. */
  bank_name: string | null
  bank_last4: string | null
  bank_currency: string | null

  /** True only when FC routes this creator's sales through Connect. */
  connect_routing_enabled: boolean

  /** Whether the creator has acknowledged how the fees fall. A precondition
   *  for routing, never a trigger for it. */
  fee_disclosure_acknowledged: boolean
  fee_disclosure_acknowledged_at: string | null
  fee_disclosure_version: string | null

  last_synced_at: string | null
  last_sync_source: string | null
  last_error_message: string | null
}


/** One Connect-routed sale, as the creator sees it. Mirrors the backend
 *  ``ConnectEarningOut`` — deliberately carries no Stripe ids and no recovery
 *  internals. */
export interface ConnectEarningRow {
  payment_transaction_id: string
  created_at: string
  currency: string
  sale_amount_cents: number
  platform_fee_cents: number
  /** Null until Stripe has told us. Shown as "being confirmed", never zero. */
  processing_fee_cents: number | null
  /** What was transferred, or what will be once the fee is known. */
  creator_amount_cents: number | null
  status: string
  /** Plain-language wording composed by the backend. */
  status_label: string
  amount_is_estimate: boolean
  refunded_amount_cents: number
  /** Present only for a payment-plan instalment. */
  installment_number: number | null
}

/** ``GET|POST /api/admin/creators/{user_id}/stripe-connect[/enable|/disable]``.
 *
 *  Mirrors the backend ``ConnectReadinessResponse``. All three endpoints
 *  return this same shape, so an enable or disable response *is* the
 *  refreshed readiness and needs no follow-up fetch. */
export interface AdminConnectReadiness {
  creator_user_id: string
  stripe_mode: string
  /** Whether every condition for enabling routing holds. */
  ready_to_enable: boolean
  /** Machine-readable reasons it does not. Empty when ready. */
  blockers: string[]

  onboarding_state: string | null
  payouts_status: string | null
  payouts_enabled: boolean
  has_stripe_account: boolean
  fee_disclosure_acknowledged: boolean
  fee_disclosure_version: string | null
  /** Non-null when this creator's sales already route through Connect. */
  routing_enabled_at: string | null
}


/** ``GET /api/creator/stripe-connect/earnings``. */
export interface ConnectEarningsResponse {
  currency: string
  sale_total_cents: number
  platform_fee_total_cents: number
  processing_fee_total_cents: number
  creator_total_cents: number
  sent_total_cents: number
  awaiting_total_cents: number
  row_count: number
  rows: ConnectEarningRow[]
}


export interface CreatorPaymentSetup {
  creator_billing_connected: boolean
  member_payments_connected: boolean  // True when FC platform Stripe is configured for member checkout
  stripe_connect_connected: boolean   // True when creator's own Stripe Connect account is active (Phase 2+)
  stripe_test_mode: boolean           // True when platform is using Stripe test keys
}

export interface CreatorBillingResponse {
  /** Present only for Creator accounts (Free / Plus / Pro). Null when the
   *  authenticated user is a Platform Owner — Platform Owners are their own
   *  account type and do not belong to any creator subscription plan.
   *  Also null when a creator has no active/trialing CreatorSubscription
   *  (the "not configured" state — see has_active_plan below). */
  current_plan: CreatorPlanOut | null
  /** Present only for Creator accounts. Null for Platform Owners AND for
   *  creators in the "not configured" state. */
  subscription: CreatorSubscriptionOut | null
  usage: CreatorUsage
  /** Empty for Platform Owners; the plan lineup is meaningless for that account type. */
  available_plans: CreatorPlanOut[]
  payment_setup: CreatorPaymentSetup
  /** True when the user is the Fresh Collective Platform Owner. */
  is_platform_owner: boolean
  /** True iff the user has an active/trialing CreatorSubscription OR
   *  is the Platform Owner. Powers the "not configured" warning card
   *  when false. */
  has_active_plan: boolean
  /** True iff the current plan's PlanCapability.paid_offers_enabled is
   *  True. Platform Owner is True. Community is False. */
  plan_permits_paid_offers: boolean
}


// ---------------------------------------------------------------------------
// Public Payment Options
//
// The published, member-visible projection of a Payment Option and its
// schedules. Read by ``lib/paymentPlan.ts``. These outlived the retired
// Offer Pages surface that first exposed them; commerce plumbing itself
// is unchanged.
// ---------------------------------------------------------------------------











/** Published PaymentOptionSchedule in the public projection of a
 *  Payment Option. */
export interface PublicPaymentOptionSchedule {
  id: string
  name: string
  description: string | null
  schedule_type: string
  total_amount_cents: number | null
  upfront_amount_cents: number | null
  installment_amount_cents: number | null
  installment_count: number | null
  interval: string | null
  currency: string
  buyer_note: string | null
  /** Backend-authoritative — see
   *  ``PaymentOptionScheduleSummary.is_member_checkoutable``. */
  is_member_checkoutable: boolean
}

/** Published PaymentOption + its published schedules. */
export interface PublicPaymentOption {
  id: string
  name: string
  description: string | null
  payment_type: string
  sessions_per_week: number | null
  total_sessions: number | null
  price_per_session_cents: number | null
  effective_price_cents: number | null
  currency: string
  buyer_note: string | null
  schedules: PublicPaymentOptionSchedule[]
}





/** Minimal shared shape used by block editor sub-components. */
export interface EditorBlock {
  id: string
  block_type: StepBlockType
  position: number
  content: string | null
  label: string | null
  caption: string | null
  /** Optional media-block title. See ``StepBlock.heading``. */
  heading: string | null
  /** Exercise blocks only, and step blocks only: whether members get a
   *  private response area. ``null`` means enabled.
   *
   *  Optional here, unlike on ``StepBlock``, because ``EditorBlock`` is
   *  the shape both the step editor and the About-page editor pass
   *  through — and ``pathway_about_blocks`` has no such column. Making
   *  it required told AboutPageEditor to supply a field that cannot
   *  exist, which is TypeScript correctly noticing that About blocks
   *  and step blocks are not the same thing. */
  response_enabled?: boolean | null
  embed_url: string | null
  media_asset_id: string | null
  media_asset: StepBlockMedia | null
  resource_id: string | null
  resource: StepBlockResource | null
  container_style: string | null
}

// ---------------------------------------------------------------------------
// Access Passes (Phase B)
// ---------------------------------------------------------------------------

export interface AccessPassSummary {
  id: string
  pass_type: 'pathway_access' | 'term_pass' | 'class_pass' | 'event_ticket' | 'retreat_booking' | 'membership' | 'bundle'
  status: 'pending' | 'active' | 'used' | 'expired' | 'cancelled' | 'suspended'
  valid_from: string
  valid_until: string | null
  total_credits: number | null
  used_credits: number
  remaining_credits: number | null
  credits_per_week: number | null
  eligible_pathway_id: string | null
  eligible_series_id: string | null
  option_name: string | null
  pathway_title: string | null
  payment_option_id: string | null
  option_included_items: string[]
  access_source: string | null
  payment_transaction_id: string | null
  created_at: string
}

export interface AccessPassAdminSummary extends AccessPassSummary {
  user_id: string | null
  member_name: string | null
  member_email: string | null
  total_bookings: number
  recent_bookings: number
}


// ---------------------------------------------------------------------------
// Activity Engine — mirrors backend `ActivityOut` / `ActivityListResponse`.
// ---------------------------------------------------------------------------

export type ActivityCategory =
  | 'personal'
  | 'conversations'
  | 'gatherings'
  | 'pathways'
  | 'collective'
  | 'account'

/**
 * Unseen Collective activity, per Collective and category.
 *
 * Notifications 2.0 Phase 2. Nothing renders these yet — the numbered
 * indicators are Phase 3. `total` on each row is the sum of its three
 * categories, and the top-level `total` the sum of the rows, so Your
 * World and a Collective's own badge are the same arithmetic rather
 * than two counts that have to be kept in step.
 */
export interface CollectiveUnseen {
  collective_id: string
  conversations: number
  pathways: number
  gatherings: number
  total: number
  /** Channel ids carrying unseen Conversations — one entry per Channel
   *  however many discussions it holds, so the selector marks each
   *  with a single dot while `conversations` stays the true total.
   *  Empty when nothing is unseen.
   *
   *  Optional because fc-web and fc-api redeploy from one push but not
   *  in one instant: for a few seconds a new page can read an old
   *  response that has no such field. Call sites already cope — the
   *  Conversations page reads it as `?.conversation_channels ?? []` —
   *  and this makes the type say so rather than promise a field that
   *  can briefly be absent. */
  conversation_channels?: string[]
  /** Unread direct messages in this Collective, for the caller.
   *
   *  Its own field, never folded into `total` — Your World shows an
   *  activity badge and a message indicator as two separate things.
   *
   *  Optional for the same reason as the field above: fc-api and
   *  fc-web deploy from one push but not in one instant, so a new
   *  page can briefly read a response without it. Read it as
   *  `?.unread_messages ?? 0`. */
  unread_messages?: number
}

export interface UnseenCountsResponse {
  collectives: CollectiveUnseen[]
  total: number
  /** The highest activity sequence that existed when this response
   *  was built. A section page captures it *before* fetching content
   *  and returns it with the ids it rendered, so anything published
   *  mid-visit is numbered above it and cannot be marked seen. */
  as_of_sequence: number
}

export interface ActivityOut {
  id: string
  event_type: string
  category: ActivityCategory | string
  priority: string
  actor_user_id: string | null
  /** Null on a shared Collective activity — the row describes a
   *  piece of content rather than a person. */
  recipient_user_id: string | null
  collective_id: string | null
  pathway_id: string | null
  gathering_id: string | null
  conversation_id: string | null
  resource_id: string | null
  /** Writer-supplied. Callers read ``payload.title`` for the visible
   *  title and ``payload.url`` for the target URL. Missing fields
   *  degrade to a per-event-type fallback in the UI. */
  payload: { title?: string; url?: string; [k: string]: unknown }
  read_at: string | null
  archived_at: string | null
  created_at: string
}

export interface ActivityListResponse {
  activities: ActivityOut[]
  next_before: string | null
}

// ---------------------------------------------------------------------------
// Gathering Series (Step 2 — Creator UI)
// ---------------------------------------------------------------------------

export type GatheringSeriesStatus = 'draft' | 'published' | 'archived'

/** See `lib/seriesArchive`. */
export type SeriesLifecycle =
  | 'draft' | 'scheduled' | 'running' | 'completed' | 'archived'

export interface CreatorGatheringSeriesSummary {
  id: string
  slug: string
  title: string
  starts_at: string
  ends_at: string | null
  status: GatheringSeriesStatus
  cover_image_url: string | null
  gathering_count: number
  payment_option_count: number
  updated_at: string
  /**
   * Where the Series sits in its life, derived by the server at read
   * time from `status` and the dates — draft / scheduled / running /
   * completed / archived. `status` beside it is the unchanged stored
   * value, which has no "completed": a term that finished last month
   * is still `published` until a creator archives it.
   *
   * Optional because older callers of the list endpoint do not ask
   * for a scope and the field is not stored.
   */
  lifecycle?: SeriesLifecycle | null
}

export interface CreatorGatheringSeries {
  id: string
  space_id: string
  slug: string
  title: string
  description: string | null
  starts_at: string
  ends_at: string | null
  status: GatheringSeriesStatus
  cover_image_url: string | null
  /** Set on first publish, never cleared. Frontend keys off this
   *  to decide whether Delete (never published) or Archive is the
   *  correct lifecycle action to expose. */
  published_at: string | null
  /** "Notify Collective members about this Series" — one announcement
   *  for the whole term, read only at first publication. */
  notify_members?: boolean
  created_at: string
  updated_at: string
}

/** Ways to pay for a single Payment Option — same access
 *  entitlement, different Stripe cadence. Backend model:
 *  ``PaymentOptionSchedule``. Creator-facing labels are handled in
 *  the UI (schedule_type → "Pay in full" / "Weekly instalments"). */
export interface CreatorPaymentOptionSchedule {
  id: string
  payment_option_id: string
  name: string
  description: string | null
  schedule_type: 'pay_in_full' | 'recurring_installments' | 'manual'
  status: 'draft' | 'published' | 'archived'
  total_amount_cents: number | null
  upfront_amount_cents: number | null
  installment_amount_cents: number | null
  installment_count: number | null
  interval: string | null
  stripe_interval: string | null
  stripe_interval_count: number | null
  currency: string
  buyer_note: string | null
  internal_note: string | null
  position: number
  created_at: string
  updated_at: string
}

/** Polymorphic attachment now exposed by the PaymentOption
 *  serialiser (post-migration-105). Frontend keys on
 *  ``attaches_to_kind`` to decide which authoring surface a row
 *  belongs to. */
export type PaymentOptionAttachesToKind = 'pathway' | 'event_series'

export interface CreatorSeriesPaymentOption {
  id: string
  space_id: string
  pathway_id: string | null
  attaches_to_kind: PaymentOptionAttachesToKind
  attaches_to_id: string
  grants_pathway_id: string | null
  name: string
  description: string | null
  payment_type: 'free' | 'one_time' | 'term_pass' | 'subscription'
  status: 'draft' | 'published' | 'archived'
  term_start_date: string | null
  term_end_date: string | null
  sessions_per_week: number | null
  total_sessions: number | null
  price_per_session_cents: number | null
  calculated_total_cents: number | null
  override_total_cents: number | null
  effective_price_cents: number | null
  currency: string
  buyer_note: string | null
  internal_note: string | null
  position: number
  created_at: string
  updated_at: string
}

// ---------------------------------------------------------------------------
// Offerings — digital products a Collective sells (B4–B7)
// ---------------------------------------------------------------------------

import type { CollectivePaletteMeta } from '@/lib/collectivePalette'

/** ``draft`` | ``published`` | ``retired``. */
export type OfferingStatus = 'draft' | 'published' | 'retired'

/** ``free`` | ``one_time``. Null until the creator reaches Pricing. */
export type OfferingPricingKind = 'free' | 'one_time'

/** The machine-readable validation state of one file. */
export type OfferingFileValidationStatus =
  | 'pending' | 'passed' | 'rejected' | 'error' | 'quarantined'

export interface CreatorOffering {
  id: string
  slug: string
  title: string
  summary: string | null
  description: string | null
  /** The **resolved** cover: the creator's upload, else the chosen
   *  category's current World Artwork, else null for the gradient. */
  cover_image_url: string | null
  /** The creator's own upload, if any. Null when the cover shown
   *  comes from the shared category. */
  custom_cover_url: string | null
  /** The shared category chosen, or null. */
  default_cover_key: string | null
  status: OfferingStatus
  pricing_kind: OfferingPricingKind | null
  price_cents: number | null
  fulfilment_kind?: string | null
  file_count: number
  files_passed: number
  acquisition_count?: number
  published_at: string | null
  retired_at: string | null
  created_at?: string | null
  updated_at: string | null
}

export interface OfferingRequirement {
  id: string
  met: boolean
  message: string
}

export interface OfferingReadiness {
  ready: boolean
  requirements: OfferingRequirement[]
  offering_limit: number | null
}

/** One curated default cover. */
/**
 * One shared Offering cover category.
 *
 * ``key`` is what choosing it stores on the Offering —
 * ``default_cover_key`` — not a URL. The image is managed by an
 * administrator in World Settings → World Artwork and resolved at read
 * time, so replacing it reaches every Offering using the category.
 *
 * ``image_url`` and ``thumbnail_url`` are null for a category whose
 * artwork has not been uploaded yet, which is a legitimate state:
 * ``has_artwork`` says so plainly, and the picker shows its own
 * placeholder rather than an empty frame.
 */
export interface OfferingCover {
  key: string
  label: string
  description: string
  image_url: string | null
  thumbnail_url: string | null
  has_artwork: boolean
}

export interface OfferingFile {
  id: string
  filename: string
  content_type: string
  byte_size: number
  description: string | null
  sort_order: number
  resource_count: number
  validation_status: OfferingFileValidationStatus
  /** Checking | Ready | Not accepted | On hold — the only one to show. */
  status_label: string
  rejection_reason: string | null
  available_to_purchasers: boolean
  replacement_pending: boolean
  replaces_file_id: string | null
  created_at: string | null
  validated_at: string | null
}

/** The Files tab payload: the bundle plus the room left in the plan. */
export interface OfferingFileList {
  files: OfferingFile[]
  resources_used: number
  resources_allowed: number
  bytes_used: number
  bytes_allowed: number
  max_file_bytes: number
  zip_bundles_allowed: boolean
  plan_name: string
}

/** One file as a member sees it — never a storage key unless they own it. */
export interface MemberOfferingFile {
  id: string
  name: string
  type_label: string
  size_label: string
  byte_size: number
  description: string | null
  resource_count: number
  download_url: string | null
}

export interface MemberOffering {
  id: string
  slug: string
  title: string
  summary: string | null
  description: string | null
  cover_image_url: string | null
  status: OfferingStatus
  pricing_kind: OfferingPricingKind | null
  price_cents: number | null
  fulfilment_kind: string | null
  published_at: string | null
  retired_at: string | null
  collective: {
    slug: string
    name: string
    logo_url: string | null
    colour_palette: CollectivePaletteMeta | null
  }
  creator: { name: string } | null
  about_blocks: PathwayAboutBlock[]
  files: MemberOfferingFile[]
  file_count: number
  total_resources: number
  viewer_owns: boolean
  viewer_manages: boolean
  /** A word for what this is, derived from the files — never from the
   *  cover image, which is an illustration. */
  category_label: string
  /** "$24", "Free", or "" when pricing has not been chosen. */
  price_label: string
  // ── Acquisition (Phase C/D) ────────────────────────────────────────
  /** Resolved server-side by the same function the write paths guard
   *  with, so the page cannot offer a button the endpoint refuses. */
  can_acquire: boolean
  /** A stable reason code when ``can_acquire`` is false and the viewer
   *  does not already own it. Null otherwise — owning is not a
   *  refusal. */
  acquire_blocked: string | null
  acquire_message: string | null
  /** The viewer has no session. They are shown the real action with an
   *  account step in front of it, never a disabled button. */
  requires_account: boolean
  /** Whether acquiring would change this person's membership. Drives
   *  the transparency notice, and is false for somebody who already
   *  belongs — no unnecessary messaging. */
  will_join_collective: boolean
  /** Stage 4 — may a member type a discount code on this surface?
   *  Resolved server-side from UNIVERSAL_DISCOUNT_CODES_ENABLED. */
  discount_codes_enabled?: boolean
}

/** One card in a Collective's Offerings catalogue. */
export interface OfferingCard {
  id: string
  slug: string
  title: string
  summary: string | null
  cover_image_url: string | null
  category_label: string
  pricing_kind: OfferingPricingKind | null
  price_cents: number | null
  price_label: string
  file_count: number
  total_resources: number
  fulfilment_kind: string | null
  viewer_owns: boolean
  has_downloadable_files: boolean
}

/** One Offering in Your Collection. */
export interface CollectionItem {
  entitlement_id: string
  offering_id: string
  slug: string
  title: string
  summary: string | null
  cover_image_url: string | null
  category_label: string
  acquired_at: string
  offering_status: OfferingStatus
  collective: { slug: string; name: string } | null
  creator_name: string | null
  file_count: number
  total_resources: number
  files_available: boolean
  href: string | null
}

export interface YourCollection {
  items: CollectionItem[]
  count: number
}

/** What ``POST .../acquire`` returns on success. */
export interface AcquireResult {
  acquired: boolean
  already_owned: boolean
  joined_collective: boolean
  collective_name: string
  offering_slug: string
  collective_slug: string
}


/**
 * Inviting a Collective's members from a spreadsheet.
 *
 * Both shapes are counts and line numbers. The preview deliberately
 * does not hand back the rows it read: a creator needs to know how many
 * people fall into each bucket and which lines it could not read, and
 * echoing somebody's contact list through a second response is a way
 * for it to end up somewhere it should not be.
 */
export interface MemberImportPreview {
  /** The file's own headings, so a wrong guess can be corrected. */
  headings: string[]
  email_column: string | null
  name_column: string | null

  rows_read: number
  valid: number
  invalid: number
  duplicates: number
  already_member: number
  already_invited: number
  /** How many invitations confirming would actually create. */
  invitable: number

  /** Line numbers only — never what was written on them. */
  invalid_lines: number[]
  duplicate_lines: number[]
  /** The file held more rows than one import may carry. */
  truncated: boolean
  /**
   * The file was readable but no column looked like an email address.
   * Every count is zero; `headings` is what to choose from.
   */
  needs_email_column: boolean
  /** Shown to the creator when something needs their attention. */
  message: string | null
  collective_name: string
}

export interface MemberImportResult {
  invited: number
  already_member: number
  already_invited: number
  invalid: number
  duplicates: number
  truncated: boolean
  collective_name: string
}
