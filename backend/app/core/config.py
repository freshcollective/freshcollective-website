import re

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# A leaf module that imports nothing from ``app`` — see
# ``app/core/url_policy.py``. Importing the *policy* here is safe;
# importing ``app.core.public_url`` would not be, because that reads
# ``settings``, which does not exist until this module finishes.
from app.core.url_policy import offending_markers


# Cloudflare R2 account IDs are 32-character hex strings — the value
# shown as "Account ID" in the R2 dashboard. Case-insensitive because
# DNS is case-insensitive and R2 accepts either form as the endpoint
# subdomain.
_R2_ACCOUNT_ID_RE = re.compile(r"[a-fA-F0-9]{32}")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    database_url: str
    # JWT signing/verification. Required for the web service (auth
    # dependency graph invokes encode/decode); NOT required for
    # background jobs that never handle HTTP auth (see
    # ``fc_service_role`` below). The boot-time validator
    # ``_check_service_role_configuration`` enforces the web-role
    # requirement — for a job-role service, ``jwt_secret`` may be
    # unset and no code path in that service ever reaches
    # ``app.core.security``.
    jwt_secret: str | None = None
    jwt_algorithm: str = "HS256"
    jwt_expire_days: int = 7
    # Which browser origin may call this API — the CORS allow-list in
    # ``app/main.py``, and nothing else. On Render this is wired to
    # fc-web's ``RENDER_EXTERNAL_URL``, so in production its value is
    # ``https://fc-web-….onrender.com`` by construction.
    #
    # NOT the address to give a member. That is ``public_app_url``
    # below, reached through ``app/core/public_url.py``. The two were
    # used interchangeably, which is how a Render host reached a
    # password-reset email.
    frontend_origin: str = "http://localhost:3000"
    app_env: str = "development"

    # Service role — controls which production-boot invariants apply.
    #
    #   web (default)  — the fc-api / fc-web ASGI service. Full
    #                    validation applies: R2 required in production,
    #                    JWT secret required in every env.
    #   job            — a background/cron service that never handles
    #                    HTTP auth and never touches R2 uploads
    #                    (e.g. fc-refund-reconciler,
    #                    fc-fip3-grace-reconciler). Skips the web-only
    #                    validators so the job doesn't pay the R2/JWT
    #                    tax for capabilities it doesn't use.
    #
    # Setting FC_SERVICE_ROLE=job on the web service would be a real
    # regression (uploads would fall back to ephemeral disk in
    # production). Defensive check + doc kept in Rule 5 below.
    fc_service_role: str = "web"

    # Per-job opt-out from the boot-time Stripe validator. Most
    # background jobs DO call Stripe (fc-refund-reconciler reads
    # /creates Stripe Refund objects) and must fail-fast at deploy
    # if STRIPE_SECRET_KEY is unset in production — that's the
    # default (``True``). DB-only jobs (fc-creator-subscription-
    # grace-reconciler is the current example — it only sweeps
    # rows with ``grace_expires_at < now`` and never touches
    # Stripe) set ``FC_JOB_REQUIRES_STRIPE=false`` in their Render
    # env so they can boot on ``DATABASE_URL`` alone.
    #
    # Only consulted when ``fc_service_role='job'``. Web services
    # always require Stripe in production regardless.
    fc_job_requires_stripe: bool = True

    # Stripe — set both values in .env before accepting real payments.
    # Leave blank/unset in development to disable Stripe endpoints gracefully.
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None

    # Stripe recurring Price IDs for Creator subscriptions. These live in
    # Stripe (Products → Prices) and are looked up by env var so no ID is
    # ever hard-coded in application source. Leave unset in development
    # when Stripe itself is not configured — the checkout service reports
    # an isolated "not configured" state rather than pretending to work.
    # Country new Connect recipient accounts are created in. Stripe
    # derives the account's default currency and its fee structure
    # from this, and it cannot be changed after activation, so it is
    # configuration rather than a literal. FC's platform account is AU.
    stripe_connect_account_country: str = "AU"
    # Signing secret for the Accounts v2 event destination. Deliberately
    # NOT ``stripe_webhook_secret``: v1 events and v2 core events arrive
    # on different endpoints with different payload contracts and
    # different secrets, and sharing one would mean a rotation on either
    # side silently breaking the other. Stripe returns this secret only
    # when the event destination is created — see
    # ``scripts/create_connect_event_destination.py``.
    stripe_v2_webhook_secret: str | None = None
    # Name of the event destination FC creates, used by that script to
    # recognise its own destination rather than making a second one.
    stripe_v2_event_destination_name: str = "fc-connect-account-lifecycle"
    stripe_price_id_creator: str | None = None
    stripe_price_id_pro: str | None = None

    # The canonical public address of the app — ``https://freshcollective.au``
    # in production. The single source for every member-facing link:
    # emails, Stripe return URLs, anything a person sees or clicks.
    #
    # Distinct from ``frontend_origin`` on purpose. That one is a CORS
    # origin and is pinned to the platform host; this one is the
    # product's identity and follows the custom domain. They were
    # conflated, and because this was never declared in the blueprint
    # the fallback below quietly resolved every link to the Render host.
    #
    # Always read through ``app.core.public_url.public_app_url()``, never
    # by string-concatenating this value.
    public_app_url: str | None = None

    # Standalone Gathering ticket sales — hard-off by default. Even when
    # set to True, the checkout endpoint additionally refuses to create a
    # Session in live Stripe mode unless the operator has explicitly
    # confirmed the payout / merchant-of-record decision. See
    # docs/dev-testing-safety.md and the Stage 1 audit for details.
    standalone_gathering_sales_enabled: bool = False

    # The second key for live standalone Gathering ticket sales.
    #
    # ``standalone_gathering_sales_enabled`` alone is enough in Stripe
    # test mode. In live mode it is not: this flag must *also* be set,
    # and setting it is the operator stating that the payout and
    # merchant-of-record arrangements for ticket money have been
    # settled. Two keys because the consequence of being wrong is
    # taking a member's money for a session nobody can be paid for,
    # and because the first flag is the kind of thing somebody turns
    # on to try something out.
    #
    # The guard that reads this previously existed only as a comment
    # promising a later stage, which meant live mode rested on the
    # convention that production used test keys. It no longer does.
    standalone_gathering_live_confirmed: bool = False

    # FIP4A — public member checkout for finite payment plans
    # (``PaymentOptionSchedule.schedule_type='recurring_installments'``).
    # Hard-off by default. When True, member surfaces (Pathway detail
    # checkout, Series ways-to-join) present published recurring
    # schedules alongside pay-in-full choices and the unified
    # /api/checkout endpoint opens the existing FIP2 setup flow.
    #
    # Backend remains authoritative: the flag is consumed by
    # ``_schedule_is_member_checkoutable`` in ``spaces/routes.py`` and
    # surfaces to the frontend as the per-schedule
    # ``is_member_checkoutable`` field. The frontend never
    # independently decides checkoutability from an env var.
    #
    # Production-readiness prerequisites (before flipping to True in
    # live) are recorded in
    # ``docs/finite-payment-plans-stripe-config.md`` §5–§6:
    # external grace-expiry scheduler in place, Dashboard retry
    # setting confirmed "Leave the subscription past due".
    finite_plan_member_checkout_enabled: bool = False

    # Stage 1B.2A — shadow comparison for the purchase-arrangement
    # resolver. Hard-off by default, and off is the only value it
    # should hold in production without an explicit decision.
    #
    # When True, the member Series ways-to-join endpoint additionally
    # asks ``purchase_arrangements.arrangements_for`` the same question
    # it just answered, compares the two, and logs any disagreement.
    # The existing projection stays authoritative: the comparison runs
    # after the response is built, cannot alter it, and swallows its
    # own errors — a shadow that can break the page it shadows is
    # worse than no shadow.
    #
    # When False nothing is computed at all: the call site checks the
    # flag before doing any work, so a member request costs exactly
    # what it cost before.
    purchase_arrangements_shadow: bool = False

    # Stage 1B.2B — the member Series "Ways to Join" display, built
    # from the shared purchase-arrangement resolver instead of the
    # legacy projection. Hard-off by default.
    #
    # Display only. Checkout is untouched either way: the resolver
    # carries the same ``payment_option_id`` and
    # ``payment_option_schedule_id`` the legacy payload carried, and
    # those are what the member hands back, so the arrangement a member
    # chooses is the arrangement checkout prices.
    #
    # Deliberately separate from ``purchase_arrangements_shadow``. The
    # shadow only *compares* and can run forever at no risk; this one
    # changes what a member reads, and must not inherit the shadow's
    # permission to be on.
    #
    # Flip to True only after the shadow observation window has closed
    # clean and the change has been verified on a real Series.
    purchase_arrangements_member_display: bool = False

    # Stage 1B.3 — the checkout-validation shadow. Hard-off by default.
    #
    # When True, a Gathering Series checkout that has already passed
    # every guard asks the resolver to re-derive the same arrangement
    # from the identifiers the member supplied, and logs whether the
    # two agree on identity, currency, immediate charge, total and
    # instalment shape.
    #
    # The comparison runs **after** the authoritative decision is made
    # and before Stripe is contacted. It cannot change the outcome: it
    # reads, compares, logs, and swallows its own failures. A resolver
    # bug must never cost a member their purchase.
    #
    # Deliberately its own flag rather than reusing
    # ``purchase_arrangements_shadow``. That one compares a *display*
    # and is safe to leave on indefinitely; this one runs on the path
    # where money is about to move, so the decision to observe it is
    # separate.
    purchase_arrangements_checkout_shadow: bool = False

    # Stage 2B — simultaneous direct and Payment Option purchasing for
    # one Pathway. Hard-off by default, and off is the only value it
    # should hold without an explicit product decision.
    #
    # Flag OFF (today): ``Pathway.pricing_mode`` stays authoritative.
    # A Pathway in ``payment_options`` mode refuses the direct door; a
    # ``legacy`` Pathway sells its own price. Member display, creator
    # controls and both checkout doors behave exactly as they did
    # before this flag existed, and ``direct_purchase_enabled`` is
    # read by nothing.
    #
    # Flag ON: ``direct_purchase_enabled`` becomes authoritative for
    # the direct door, and a Payment Option granting the Pathway no
    # longer takes that door off sale. The member must name which
    # arrangement they are buying — which they already do, because the
    # direct door and the Option door are different requests carrying
    # different identifiers — and each is priced from its own rows.
    #
    # Turning it on does not put any dormant price back on sale: the
    # 183 backfill set ``direct_purchase_enabled`` true only for the
    # Pathways the direct door already sold, so a Pathway whose price
    # went dormant behind an Option stays dormant until a creator says
    # otherwise.
    pathway_multiple_purchase_options_enabled: bool = False

    # Stage 3 — standalone Gatherings inside a Payment Option. Hard-off
    # by default.
    #
    # Flag OFF: a Payment Option carrying any ``grant_kind='gathering'``
    # grant is unfulfillable, exactly as it has been since Stage 0 — it
    # is hidden from members, refused at the till, and the creator
    # editor says so. Nothing about that changes.
    #
    # Flag ON: such an Option becomes sellable, and buying it holds a
    # seat on every Gathering it grants before Stripe is contacted,
    # then confirms those bookings on payment. The existing capacity
    # lock, hold expiry and duplicate-booking rules are reused rather
    # than restated — a second reservation system is the one thing
    # §7 rules out.
    #
    # Deliberately its own flag rather than riding on
    # ``standalone_gathering_sales_enabled``: that one governs direct
    # ticket sales, which are live. This governs a different purchase
    # route to the same seat, and the decision to open it is separate.
    standalone_gathering_payment_options_enabled: bool = False

    # Stage 4 — discount codes across every supported purchase, and
    # across finite instalment plans. Hard-off by default.
    #
    # Flag OFF: discount codes behave exactly as they have since v1 —
    # Payment Option pay-in-full (and the Offering door that delegates
    # to it), nothing else. A finite-plan checkout carrying a code is
    # refused with the same 400 and the same wording; the direct
    # Pathway and Gathering doors do not read a code at all.
    #
    # Flag ON: a Collective-wide code also reaches the direct Pathway,
    # direct Gathering and Gathering Series doors, and a code may be
    # used on a finite plan — where it discounts the whole commitment
    # and every instalment carries its share.
    #
    # What this flag deliberately does NOT gate: the per-instalment
    # amount lookup in the two invoice gates, or the final-instalment
    # column they read. A plan established while this was on must keep
    # billing correctly if it is later switched off, so the machinery
    # that *services* a discounted plan is unconditional and only the
    # machinery that *creates* one is flagged. Turning this off stops
    # new discounted plans; it never strands an established one.
    universal_discount_codes_enabled: bool = False

    # Stage 5A — paid Collective membership billing.
    #
    # Governs BOTH the payment requirement at the join door and the
    # membership checkout that Stage 5A.1 adds, deliberately as one
    # switch: a gate without a checkout makes a paid Collective
    # unjoinable, and a checkout without a gate leaves the free door
    # open beside it. Neither half is safe alone, so neither half gets
    # its own flag.
    #
    # Default off, and unrelated to ``universal_discount_codes_enabled``.
    paid_collective_membership_enabled: bool = False

    # Stage 3 — how long a seat may stay reserved for a payment plan
    # that has never taken its first payment.
    #
    # Deliberately distinct from every later-instalment rule. A plan
    # that has paid once and then failed is ``payment_problem``, and
    # that has its own recovery process which this never touches — a
    # confirmed booking is never released by a clock. This governs
    # only the window between opening a plan and its first successful
    # payment, where no money has moved and somebody else may want the
    # place.
    #
    # Generous on purpose. Stripe bills a subscription schedule when
    # it activates, so the normal gap between completed setup and the
    # first invoice is minutes; a day means something is wrong. And
    # the deadline is never the sole reason a seat is released — the
    # sweep still asks Stripe what became of the session first, and an
    # unanswered question leaves the seat held.
    gathering_plan_initial_payment_hours: int = 24

    # Creator Plan guard — when enabled, paid checkout against a
    # creator-owned Space with no active/trialing CreatorSubscription
    # raises NoActiveCreatorPlanError (translated to HTTP 409 by every
    # checkout entry point). When disabled, checkout falls back to
    # fee_bps=0 with a Sentry warning — the "grace mode" retained
    # through the deploy window that adds this feature until Fresh
    # Collective founders have been manually assigned an explicit
    # Founding Creator subscription.
    #
    # Default False so a fresh Blueprint sync does not accidentally
    # 409 EMBODY checkout in production. Flip to True via Render
    # Dashboard AFTER the manual Founding Creator assignment for
    # Lindsey is verified. See docs/creator-plan-rollout.md if it
    # exists, otherwise the commit body of the introducing PR.
    creator_plan_guard_enabled: bool = False

    # Stripe Checkout Session lifetime for standalone Gathering tickets, in
    # minutes. Stripe supports 30–1440 minutes; we default to the platform
    # minimum so abandoned holds free up capacity quickly. Any change must
    # also fit within Stripe's supported range.
    gathering_checkout_expiry_minutes: int = 30

    # Email (Resend).
    #
    #   RESEND_API_KEY  — when unset, all email sends log a WARN and skip;
    #                     use this for local development.
    #   EMAIL_FROM      — RFC 5322 sender used on every message. When
    #                     unset, sends fail loudly with an ERROR (no
    #                     silent fallback to another domain). Format:
    #                     "Display Name <address@domain>".
    #   EMAIL_REPLY_TO  — optional distinct Reply-To. When unset,
    #                     replies go to EMAIL_FROM (the usual case).
    resend_api_key: str | None = None
    email_from: str | None = None
    email_reply_to: str | None = None
    # Resend inbound webhook secret (Svix format, e.g. "whsec_...").
    # When unset, the /api/webhooks/comms/resend receiver refuses
    # every payload with a 401 — no accidental "signature verified"
    # state in development.
    resend_webhook_secret: str | None = None

    # FC-API-12 — the outbound Resend socket timeout, in seconds.
    #
    # The SDK already defaults to 30, and that default IS applied. The
    # problem is the number, not its absence: the database pool's own
    # timeout is also 30 seconds, and `notification_service` sends
    # email *inside an open session*. So one stalled send can hold a
    # connection for exactly as long as a waiting request is willing to
    # queue for one — which is how an email provider hiccup becomes a
    # QueuePool exhaustion.
    #
    # 10 seconds puts a clear ceiling well inside the pool's window: a
    # stalled send now fails and releases its connection with 20
    # seconds to spare, instead of racing the pool timeout. Resend
    # normally answers in well under a second, so this trades no real
    # deliverability for a bounded hold.
    #
    # Note `requests` treats this as a per-socket-operation timeout
    # (connect, then read between bytes) rather than a deadline for the
    # whole call, so a server dribbling bytes can still exceed it. It
    # is a bound on stalls, not a guarantee of total duration — which is
    # why Phase 3 moving the send out of the session remains the real
    # fix, and this is only the immediate safeguard.
    resend_timeout_seconds: int = 10

    # Platform owner — the founder / operator of Fresh Collective. Surfaces
    # as the "Owner" role badge in World Management. Only one person ever
    # holds this. Platform staff without founder status get the "admin"
    # role in the DB and render as their own badge, not Owner.
    platform_owner_email: str | None = None

    # SEC-010 Step 2 — shared authentication credential for the BFF's
    # X-Fc-Client-IP claim. When set on both fc-web and fc-api (same
    # value, entered via each service's Render Environment page), the
    # BFF forwards ``X-Fc-Bff-Auth: <secret>`` + ``X-Fc-Client-IP: <ip>``
    # on outbound calls; fc-api's rate-limit key function trusts the
    # forwarded client IP only after ``secrets.compare_digest`` verifies
    # the credential. When None (local dev, or unset in production for
    # any reason), the authenticated branch is skipped entirely and
    # every request is treated as public-path traffic — the header is
    # silently ignored, never trusted.
    #
    # Rotation: generate a new value, paste on fc-api, paste on fc-web.
    # Sequential restarts create a ~90-second window where limiter
    # accuracy briefly degrades but no security regression occurs.
    internal_bff_secret: str | None = None

    # SEC-007 — shared authentication credential for the four
    # ``/api/internal/*`` endpoints (dispatch-due, reconcile-shadow,
    # dev-test-send, send-event-reminders). Previously these endpoints
    # authenticated by string-comparing ``X-Internal-Token`` against
    # ``jwt_secret``, which conflated two distinct identity systems:
    # possession of the internal-endpoint credential would also mint
    # arbitrary user/admin session JWTs.
    #
    # Independent from ``jwt_secret`` and ``internal_bff_secret`` by
    # design — different trust domains with different rotation
    # cadences and blast radii. Do NOT reuse. Do NOT log. Compared
    # only via ``secrets.compare_digest``; see
    # ``app.core.internal_auth.verify_internal_token``.
    #
    # When None (unset), every ``/api/internal/*`` request fails
    # closed with 401 regardless of the presented token — better to
    # reject a legitimate cron than silently fall back to a more-
    # privileged credential.
    internal_comms_secret: str | None = None

    # Platform timezone — the local frame Fresh Collective operates in.
    # All period boundaries (month, financial year) are anchored here
    # rather than at UTC midnight, so "This month" and "This FY" mean
    # what the operator experiences on the wall clock, not what UTC says.
    # The Australian financial year runs 1 July → 30 June in this zone.
    platform_timezone: str = "Australia/Sydney"

    # Communications Layer — rollout control (Milestone 5c).
    #
    #   COMMS_SHADOW      — when True, every emit() at an instrumented
    #                       trigger site also drives the M5b routing
    #                       pipeline in shadow mode. The legacy
    #                       communication path remains authoritative;
    #                       shadow observations never dispatch. Default
    #                       False keeps the new pipeline entirely dormant
    #                       in production.
    #   COMMS_LIVE_TOPICS — comma-separated topic and/or category keys
    #                       promoted to live routing. For each key in
    #                       this list, the legacy trigger no-ops and
    #                       the routing pipeline creates delivery_mode=
    #                       'live' intents that the worker dispatches.
    #                       Cutover is config-controlled only; there is
    #                       no database toggle or admin UI that can
    #                       flip a topic live. Recommended cutover
    #                       order: direct_messages, gatherings,
    #                       pathways, conversations, account,
    #                       moderation, creator_updates,
    #                       platform_updates. Requires 3 consecutive
    #                       UTC days of 100% shadow parity per the
    #                       admin parity report before promotion.
    comms_shadow: bool = False
    # R2A cutover (2026-08-23) — the four flows migrated in that
    # milestone are always live. Every emit for these topics routes
    # through the Communications Layer; the legacy trigger paths
    # for the same events no-op via ``is_event_live()`` guards.
    #
    # Any deployment that must keep a topic on the legacy path
    # (e.g. a rollback) can override this env var to omit that
    # topic. Adding a topic here is a code change, deliberately —
    # topic promotion should always ride a PR.
    #
    # Topic keys:
    #   * security      — account.password_reset_requested
    #   * account       — collective.invitation.sent  (invite emails
    #                     ride the same preference-locked account
    #                     category as password reset),
    #                     account.welcome_after_signup,
    #                     creator.plan_activated
    #   * gatherings    — gathering.booking.confirmed
    #   * conversations — community.post.published,
    #                     community.comment.created
    #   * purchases     — purchase.completed, payment.instalment_failed,
    #                     access.suspended, payment.recovered,
    #                     purchase.plan_completed (all R3 events;
    #                     category is default-enabled + locked)
    # ``pathways`` added so ``pathway.published`` actually delivers.
    # Only that event is emitted in the topic — ``pathway.step_added``
    # and ``pathway.enrolment.completed`` have no emitters — and the
    # legacy ``trigger_new_step`` carries no ``is_event_live`` guard,
    # so the new-section announcement keeps working through the legacy
    # path exactly as before. Set here rather than in the Dashboard:
    # a blueprint sync reasserts render.yaml, and this value is not
    # declared there.
    comms_live_topics: str = (
        "security,account,gatherings,conversations,purchases,pathways,"
        # The Collective welcome. Its own topic, carrying exactly one
        # event, so naming it here activates that email and nothing
        # else. Without this entry ``schedule_routing_if_needed``
        # returns early and the event is written but never delivered —
        # which is how the welcome shipped silent.
        "collective_welcome"
    )
    # Minimum age (seconds) an event must reach before the shadow
    # reconciler will attempt to compare it. Gives both the legacy
    # BackgroundTasks trigger and the shadow routing task time to
    # complete before parity is assessed. Configurable so cron
    # cadence and infrastructure latency can be tuned without a code
    # change; default 60 seconds is conservative.
    comms_reconciler_min_event_age_seconds: int = 60

    # Community Care — Stage 2A ships review muscle behind this flag.
    # When False (the default), the /api/admin/community-care/* endpoints
    # respond with 503 so a half-built surface can't be discovered by
    # accident. Flip to True only when the review UI has been signed off
    # and the caretakers on rota are ready to work cases.
    # Business event recording (BI-1). Defaults to ON, unlike the
    # feature flags around it: an absent or mistyped configuration must
    # record history rather than lose it, because a dropped event cannot
    # be recovered later while an unwanted one can be ignored. Setting
    # it false is an emergency measure — every suppressed event is
    # logged at WARNING naming what was dropped, so a disabled recorder
    # is visible rather than quietly becoming the normal state.
    business_events_enabled: bool = True

    community_care_enabled: bool = False

    # Discovery, Connection & Belonging — the peer pillar (Your World,
    # Explore Collectives, Discover Places, Ways to Connect). Phase 0
    # ships the data foundation only; nothing user-visible is gated by
    # this flag yet. Later phases add API endpoints and navigation
    # entries that will refuse to render when this is False.
    # See docs/foundations/discovery-connection-belonging-v1.1.md.
    discovery_pillar_enabled: bool = False

    # Offerings — digital products sold inside a Collective.
    #
    # Phase A ships the data foundation only: three tables, the private
    # ``offering-files`` storage namespace, and the download authoriser.
    # Nothing user-visible exists yet — no navigation, no browse, no
    # purchase — so with this False the migration and the storage
    # infrastructure deploy safely without activating anything.
    #
    # **Resolved in Phase B — the required separation.** This flag
    # governs *feature availability*: the creator surfaces, the member
    # surfaces, Offering covers, and (later) acquisition. It does
    # **not** govern access to files a member already owns.
    #
    # Phase A gated downloads on it and flagged that for revisiting.
    # Revisited: the download authoriser no longer reads this flag at
    # all, because a release switch must never be able to take away a
    # file somebody paid for. Entitlement decides downloads; this flag
    # decides whether anything new can happen. Turning Offerings off
    # stops new activity and leaves existing ownership intact.
    offerings_enabled: bool = False

    #: Which Collectives may use Offerings while the pilot runs.
    #: Comma-separated slugs and/or Collective ids; ``*`` for all.
    #:
    #: **Empty means NO Collective**, not every Collective. A cleared
    #: value turns a controlled pilot off rather than turning it into a
    #: public launch — see ``services.offering_pilot`` for why that
    #: direction was chosen. Both this and ``offerings_enabled`` must
    #: say yes.
    offerings_pilot_collectives: str = ""

    # Ways to Connect — gated separately from Discover Places. The two
    # shipped behind one flag because they were built as one pillar;
    # they are not ready at the same time, and turning the pillar on
    # to launch Discover Places must not publish Recognition as a side
    # effect. Mirrors the frontend's NEXT_PUBLIC_WAYS_TO_CONNECT_ENABLED,
    # which is a separate deployment control — the API refuses while
    # this is False regardless of what the web app believes.
    # Not to be confused with users.ways_to_connect_enabled, which is
    # one member's participation rather than the surface's existence.
    ways_to_connect_enabled: bool = False

    # Location autocomplete provider for the Place & Feel picker.
    # Currently only 'nominatim' (OpenStreetMap) is supported. The
    # provider abstraction (app/services/location_providers) lets a
    # future adapter (Mapbox, Google Places, OpenCage) slot in
    # without touching routes, models or the Creator UI.
    location_provider: str = "nominatim"
    # Contact address advertised in the picker's outbound requests
    # (Nominatim requires a truthful UA identifying the operator).
    # Falls back to platform_owner_email if unset.
    location_provider_contact: str | None = None

    # Cloudflare R2 — persistent object storage. All six variables must
    # be present for R2 mode to activate; when any are unset the storage
    # module falls back to writing to the local filesystem
    # (``backend/uploads/``) so local dev and tests do not require R2
    # credentials. See ``app/core/storage.py`` and ``app/uploads/routes.py``.
    #
    #   * R2_ACCOUNT_ID          — Cloudflare account ID (subdomain of
    #                              the S3-compatible endpoint URL)
    #   * R2_ACCESS_KEY_ID       — Access key issued for the FC token
    #   * R2_SECRET_ACCESS_KEY   — Secret component; never logged
    #   * R2_BUCKET_PRIVATE      — private bucket ("fc-media")
    #   * R2_BUCKET_PUBLIC       — public bucket ("fc-media-public"),
    #                              scope-limited to ``platform-artwork/*``
    #                              keys — matches the current split in
    #                              ``uploads/routes.py``.
    #   * R2_PUBLIC_BASE_URL     — https origin the public bucket is
    #                              reachable at (R2.dev URL initially;
    #                              custom domain later)
    r2_account_id: str | None = None
    r2_access_key_id: str | None = None
    r2_secret_access_key: str | None = None
    r2_bucket_private: str | None = None
    r2_bucket_public: str | None = None
    r2_public_base_url: str | None = None

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def is_r2_enabled(self) -> bool:
        """R2 storage mode is active iff every credential + bucket name +
        public URL is set. Missing any one falls back to filesystem
        (dev/test-friendly). Boolean is checked at every call site — see
        the module docstring in ``app/core/storage.py``.

        Production safety is enforced separately by
        ``_check_r2_configuration`` below — production boots refuse
        to start with an incomplete R2 config, and any environment
        refuses to start with a partial one. Those checks fire before
        this property ever returns False in a production process."""
        return all(
            v
            for v in (
                self.r2_account_id,
                self.r2_access_key_id,
                self.r2_secret_access_key,
                self.r2_bucket_private,
                self.r2_bucket_public,
                self.r2_public_base_url,
            )
        )

    @model_validator(mode="after")
    def _check_r2_configuration(self) -> "Settings":
        """Refuse to boot if R2 is misconfigured in a way that would
        silently downgrade production uploads to ephemeral disk, or
        in a way that would surface as an opaque boto3 error at
        upload time instead of a clear error at deploy time.

        Rules fired at Settings() instantiation (i.e., fc-api boot):

          1. **Trim whitespace on every R2 var.** Copy-paste from the
             Render dashboard commonly picks up trailing newlines or
             spaces which turn into invalid hostnames or keys later.
             Idempotent when values are already clean.

          2. **Production requires full R2.** If ``APP_ENV=production``
             and any R2 variable is missing, raise. On Render this
             aborts the deploy — the previous fc-api image continues
             to serve, so no upload ever lands on the ephemeral disk
             in a production-marked container.

          3. **No partial config anywhere.** If any R2 variable is set
             AND any other is missing, raise regardless of env. Catches
             half-configured local dev before it silently mixes R2
             writes with filesystem reads (or vice versa).

          4. **R2_ACCOUNT_ID format.** Cloudflare R2 account IDs are
             32-character hex strings. The value is interpolated into
             ``https://{id}.r2.cloudflarestorage.com`` as the S3 API
             endpoint (``core/storage.py``). Anything else — a template
             placeholder like ``<account>``, a full URL pasted in,
             surrounding quotes — makes boto3's hostname validator
             reject the endpoint at upload time with a cryptic
             ``Invalid endpoint`` message. Catching the format at
             boot surfaces the problem clearly, names the env var,
             and fails the deploy so the previous image keeps serving.

        Local dev and every existing test remain unaffected because
        they set zero R2 variables — the ``no-R2-and-not-production``
        branch is silent and returns the filesystem fallback.
        """
        # Rule 1 — trim whitespace on every R2 var in place.
        for name in (
            "r2_account_id",
            "r2_access_key_id",
            "r2_secret_access_key",
            "r2_bucket_private",
            "r2_bucket_public",
            "r2_public_base_url",
        ):
            raw = getattr(self, name)
            if raw is not None and raw != raw.strip():
                object.__setattr__(self, name, raw.strip())

        r2_vars = {
            "R2_ACCOUNT_ID": self.r2_account_id,
            "R2_ACCESS_KEY_ID": self.r2_access_key_id,
            "R2_SECRET_ACCESS_KEY": self.r2_secret_access_key,
            "R2_BUCKET_PRIVATE": self.r2_bucket_private,
            "R2_BUCKET_PUBLIC": self.r2_bucket_public,
            "R2_PUBLIC_BASE_URL": self.r2_public_base_url,
        }
        # Post-trim: whitespace-only values are now empty strings,
        # which the ``if v`` truthiness check correctly treats as
        # missing.
        present = sorted(k for k, v in r2_vars.items() if v)
        missing = sorted(k for k, v in r2_vars.items() if not v)

        # Rule 2 — production requires the full set — but only for the
        # web service role. Background jobs (fc_service_role='job')
        # that never handle uploads legitimately do not need R2. Their
        # own boot must still satisfy Rules 3–4 (no partial config,
        # valid account-id format) if any R2 var IS set — that
        # catches accidental copy-paste of R2 vars onto a job service.
        if (
            self.app_env == "production"
            and self.fc_service_role == "web"
            and missing
        ):
            raise ValueError(
                "R2 storage is required in production but is not fully "
                f"configured. Missing env vars: {', '.join(missing)}. "
                "Set every R2_* env var on fc-api, or set "
                "APP_ENV=development if this environment is intentionally "
                "using the filesystem fallback (never for production). "
                "If this service is a background job that never handles "
                "uploads, set FC_SERVICE_ROLE=job to skip the R2 check."
            )

        # Rule 3 — partial config is always an error.
        if present and missing:
            raise ValueError(
                "R2 storage is partially configured. Missing env vars: "
                f"{', '.join(missing)}. Either set every R2_* env var, "
                f"or unset {', '.join(present)} to fall back to "
                "filesystem storage. Refusing to boot with a mix — "
                "would silently direct some uploads at R2 and others "
                "at ephemeral disk."
            )

        # Rule 4 — R2_ACCOUNT_ID must be a 32-char hex string.
        # Only applied when the value is present; the presence/partial
        # rules above own the missing-value cases.
        if self.r2_account_id and not _R2_ACCOUNT_ID_RE.fullmatch(
            self.r2_account_id
        ):
            raise ValueError(
                "R2_ACCOUNT_ID must be a 32-character hex string (the "
                "value shown as 'Account ID' in the Cloudflare R2 "
                "dashboard) — not a URL, not surrounded by ``<>``, no "
                f"embedded whitespace. Received {len(self.r2_account_id)} "
                "characters. Fix the R2_ACCOUNT_ID env var on fc-api "
                "in the Render dashboard and redeploy."
            )

        return self

    @model_validator(mode="after")
    def _check_service_role_configuration(self) -> "Settings":
        """Enforce web-role invariants that don't apply to background jobs.

        * ``fc_service_role`` must be one of the known values.
        * When role is ``web``, ``JWT_SECRET`` must be set (encode/decode
          of auth tokens happens on every authenticated request; a
          missing secret would surface as an opaque 500 at request
          time). Job services never touch ``app.core.security`` and
          therefore need no JWT secret.
        """
        role = self.fc_service_role
        if role not in ("web", "job"):
            raise ValueError(
                f"FC_SERVICE_ROLE={role!r} is not a known value. "
                "Set to 'web' (default) for the fc-api / fc-web service, "
                "or 'job' for a background/cron service that does not "
                "handle HTTP auth or uploads."
            )
        if role == "web" and not self.jwt_secret:
            raise ValueError(
                "JWT_SECRET is required for the web service (auth "
                "encode/decode). Set JWT_SECRET on fc-api, or set "
                "FC_SERVICE_ROLE=job if this is a background job that "
                "never signs or verifies auth tokens."
            )
        return self

    @model_validator(mode="after")
    def _check_stripe_configuration(self) -> "Settings":
        """Refuse to boot when Stripe is misconfigured in a way that
        would either take real money in a sandbox environment, or
        silently degrade production to a "checkout unavailable" state.

        Symmetric with ``_check_r2_configuration`` above — same shape,
        same failure mode: raise at ``Settings()`` instantiation so on
        Render the deploy is aborted before the new fc-api image starts
        serving traffic.

        Rules
        -----

          1. **Whitespace trim on both Stripe vars.** Copy-paste from the
             Stripe / Render dashboards commonly picks up trailing
             newlines. Idempotent when values are already clean.

          2. **Production requires BOTH env vars.** ``STRIPE_SECRET_KEY``
             and ``STRIPE_WEBHOOK_SECRET`` are both required for
             signature verification to work AND for the checkout code
             path to reach Stripe. Missing either one in production
             turns every purchase attempt into a 503 — better to
             fail-fast at deploy so the previous image keeps serving.

          3. **``sk_live_*`` is forbidden outside production.** A live
             Stripe key in a staging or local-dev environment can
             charge real cards; catching it at boot prevents accidents.

          4. **Production refuses a ``sk_test_*`` key.** The inverse of
             rule 3: a test-mode key in production would silently take
             *play* money for a real transaction. This should be a
             deploy-time abort, not a discovery in the ops channel.

        Local dev with no Stripe configured remains unaffected —
        both vars unset falls out of every rule as a no-op.
        """
        # Rule 1 — trim whitespace on both vars in place.
        for name in ("stripe_secret_key", "stripe_webhook_secret"):
            raw = getattr(self, name)
            if raw is not None and raw != raw.strip():
                object.__setattr__(self, name, raw.strip())
        # Post-trim: whitespace-only values are now empty strings; the
        # ``or None`` normalises those back to "not set".
        for name in ("stripe_secret_key", "stripe_webhook_secret"):
            raw = getattr(self, name)
            if raw == "":
                object.__setattr__(self, name, None)

        secret = self.stripe_secret_key
        webhook = self.stripe_webhook_secret
        is_production = self.app_env == "production"
        is_web = self.fc_service_role == "web"
        is_job = self.fc_service_role == "job"

        # Rule 2 — production requires the vars each role actually uses.
        # * STRIPE_SECRET_KEY — every service that makes Stripe API
        #   calls in production needs it (fc-api checkout AND background
        #   jobs like the refund reconciler that actually call Stripe).
        #   Jobs that never touch Stripe (fc-creator-subscription-grace-
        #   reconciler is DB-only) opt out via
        #   ``FC_JOB_REQUIRES_STRIPE=false`` so their cron can boot on
        #   ``DATABASE_URL`` alone.
        # * STRIPE_WEBHOOK_SECRET — only the web service verifies
        #   incoming webhook signatures. Background jobs never handle
        #   webhooks. Requiring it on a job would be paying for a
        #   capability the job doesn't have.
        job_uses_stripe = is_job and self.fc_job_requires_stripe
        required_stripe_vars: list[tuple[str, str | None]] = []
        if is_web or job_uses_stripe:
            required_stripe_vars.append(("STRIPE_SECRET_KEY", secret))
        if is_web:
            required_stripe_vars.append(("STRIPE_WEBHOOK_SECRET", webhook))
        missing = [n for n, v in required_stripe_vars if not v]
        if is_production and missing:
            raise ValueError(
                "Stripe is required in production but is not fully "
                f"configured. Missing env vars: {', '.join(missing)}. "
                "Set the required vars in the Render dashboard, or set "
                "APP_ENV=development if this environment is intentionally "
                "unable to take payments."
            )

        # Rule 3 — no live keys outside production.
        if secret and secret.startswith("sk_live_") and not is_production:
            raise ValueError(
                "STRIPE_SECRET_KEY is a LIVE key (sk_live_…) but "
                f"APP_ENV={self.app_env!r}, not 'production'. Refusing "
                "to boot — a live key in a non-production environment "
                "can charge real cards during testing. Use a Stripe "
                "test-mode key (sk_test_…) or set APP_ENV=production."
            )

        # Rule 4 — production refuses a test key.
        if is_production and secret and secret.startswith("sk_test_"):
            raise ValueError(
                "STRIPE_SECRET_KEY is a TEST key (sk_test_…) but "
                "APP_ENV=production. Refusing to boot — production must "
                "use a live key so real member purchases actually clear. "
                "Rotate the env var on fc-api to the sk_live_… key from "
                "the Stripe Dashboard."
            )

        return self

    @property
    def stripe_api_enabled(self) -> bool:
        """Whether this process can make Stripe **API** calls.

        Only the secret key. A background job that transfers money,
        reads an account or issues a refund needs nothing else — it
        never receives a webhook, and ``STRIPE_WEBHOOK_SECRET`` is
        deliberately absent from every cron environment.

        The boot rules above already say exactly this: a job in
        production is required to have ``STRIPE_SECRET_KEY`` and is
        required *not* to need the webhook secret. This property is the
        runtime half of the same statement, which
        :attr:`stripe_enabled` could not be — it answers a different
        question.
        """
        return bool(self.stripe_secret_key)

    @property
    def stripe_enabled(self) -> bool:
        """Whether the whole payment loop is wired: API out, webhook in.

        Deliberately stricter than :attr:`stripe_api_enabled`, and the
        right gate for anything that takes money. Creating a Checkout
        Session in an environment that cannot verify the completion
        webhook would charge a member with no path to fulfilment, so
        every checkout entry point keeps asking this one.
        """
        return bool(self.stripe_secret_key and self.stripe_webhook_secret)

    @property
    def stripe_v2_webhooks_enabled(self) -> bool:
        """Whether the Accounts v2 intake can verify a signature.

        Separate from ``stripe_enabled`` on purpose: an environment may
        legitimately take payments (v1) long before it has a Connect event
        destination, and the v2 intake must refuse rather than pretend when
        its own secret is unset.
        """
        return bool(self.stripe_secret_key and self.stripe_v2_webhook_secret)

    @property
    def stripe_mode(self) -> str:
        """'live' when STRIPE_SECRET_KEY starts with sk_live_, 'test' otherwise."""
        if self.stripe_secret_key and self.stripe_secret_key.startswith("sk_live_"):
            return "live"
        return "test"

    @property
    def resolved_public_app_url(self) -> str:
        """The origin for every member-facing link.

        Falls back to ``frontend_origin`` so local development and the
        test suite keep working with nothing configured. In production
        that fallback is a misconfiguration rather than a convenience —
        it yields the Render host — and
        ``_check_public_app_url`` below refuses to boot rather than let
        it reach a member.

        Prefer ``app.core.public_url.public_app_url(path)`` over reading
        this directly: it owns the slash joining and refuses an
        already-absolute URL.
        """
        return (self.public_app_url or self.frontend_origin).rstrip("/")

    @model_validator(mode="after")
    def _check_public_app_url(self) -> "Settings":
        """Refuse to boot in production with a non-public link origin.

        Every member-facing link — password reset, email verification,
        Gathering reminders, Stripe return URLs — is built from
        ``resolved_public_app_url``. When ``PUBLIC_APP_URL`` is unset
        that resolves to ``FRONTEND_ORIGIN``, which on Render is the
        platform host. Nothing failed: members received working links to
        ``fc-web-….onrender.com`` for as long as it took someone to
        notice.

        A silent wrong answer is the failure mode worth trading for a
        loud refusal, so this follows the R2 and Stripe guards above: on
        Render a raise aborts the deploy and the previous image keeps
        serving.

        Applies to background jobs as well as the web service — the
        Gathering reminder cron sends email, so a job with the wrong
        origin is exactly as visible to a member.

        Development and test are untouched: they are not production, and
        ``localhost`` is the correct answer there.
        """
        if self.app_env != "production":
            return self

        resolved = (self.public_app_url or self.frontend_origin or "").strip()
        offending = offending_markers(resolved)
        if not resolved or offending:
            raise ValueError(
                "PUBLIC_APP_URL is not set to the public domain, so every "
                "member-facing link would be built from "
                f"{resolved or '(empty)'}"
                + (f" — a {offending[0]} host." if offending else ".")
                + " Set PUBLIC_APP_URL to the canonical public address "
                "(e.g. https://freshcollective.au). FRONTEND_ORIGIN is the "
                "CORS origin and is deliberately the platform host; it is "
                "not a substitute."
            )
        return self


settings = Settings()
