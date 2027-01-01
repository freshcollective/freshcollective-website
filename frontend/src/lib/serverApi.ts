import { cache } from 'react'
import { cookies } from 'next/headers'
import { apiUrl, resolveMediaUrl } from './api'
import { SESSION_COOKIE } from './session'
import type { AccessPassAdminSummary, AccessPassSummary, AccessRequest, ActivityListResponse, CreatorBillingResponse, CreatorMemberDetail, CreatorStripeConnectStatus, InviteLookupResponse, ManualMember, MessageThreadDetail, MessageThreadSummary, MemberBookingItem, NotificationPrefs, PublicCollectiveAbout, PublicSpaceCard, SpaceAccessStatus, SpaceSummary, UnseenCountsResponse } from '@/types/platform'

// Re-export so existing callers keep working. The canonical definition
// lives in ``@/lib/activeSpaceCookie`` because the proxy middleware also
// needs it and cannot import from a module that pulls in ``next/headers``.
import { ACTIVE_SPACE_COOKIE } from './activeSpaceCookie'
import { extractApiErrorFromResponse } from './apiError'
import { buildOutcome, classifyStatus } from './fetchOutcome'
import type { FetchOutcome } from './fetchOutcome'
import type { BrandAssetGroup } from '@/lib/brandAssets'
import type { BrandOverrides, BrandRole } from '@/lib/brand'
import type { WaysToConnectPayload, WaysToConnectResult } from '@/lib/waysToConnect'
export { ACTIVE_SPACE_COOKIE }

async function fetchWithSession(path: string): Promise<Response> {
  const cookieStore = await cookies()
  const token = cookieStore.get(SESSION_COOKIE)?.value ?? ''
  return fetch(apiUrl(path), {
    headers: { Cookie: `${SESSION_COOKIE}=${token}` },
    next: { revalidate: 0 },
  })
}

/** Exported alias for pages that need to hit an endpoint outside the
 *  helpers below (e.g. the manual-releases page). Same session cookie
 *  wiring — do not re-implement this anywhere else. */
export async function serverFetch(path: string): Promise<Response> {
  return fetchWithSession(path)
}


// ---------------------------------------------------------------------------
// Conversation Channels
// ---------------------------------------------------------------------------

export interface ChannelSummaryLite {
  id: string
  slug: string
  name: string
  description: string | null
  /** Always populated by the server — either the type-driven default
   *  icon (🌱🌍🛤📅🔒💬) or a stored override. */
  icon_emoji: string | null
  channel_type: string
  /** Frontend groups channels under this heading. `null` means the
   *  channel belongs in the un-headed system row at the very top. */
  group_label: string | null
  is_default: boolean
  is_system: boolean
  is_archived: boolean
  show_in_navigation: boolean
  member_posting_allowed: boolean
  comments_allowed: boolean
  polls_allowed: boolean
  scheduling_allowed: boolean
  pathway_id: string | null
  gathering_id: string | null
  series_id: string | null
  /** Resolved server-side so the Creator Studio card + member
   *  selector can render "Linked to · <name>" without a sibling
   *  fetch. Populated only for the corresponding channel_type. */
  pathway_title: string | null
  pathway_archived: boolean
  gathering_title: string | null
  gathering_archived: boolean
  series_title: string | null
  series_archived: boolean
  /** Every linked experience, titles resolved server-side. The three
   *  singular fields above name only the first of each kind and are
   *  kept for older callers. */
  linked_experiences?: {
    type: 'pathway' | 'gathering' | 'series'
    id: string
    title: string | null
    is_archived: boolean
  }[]
}

export const getMemberChannels = cache(async (spaceSlug: string): Promise<ChannelSummaryLite[]> => {
  const res = await fetchWithSession(`/api/spaces/${spaceSlug}/channels`)
  if (!res.ok) return []
  return res.json()
})

export interface ChannelManageDetail extends ChannelSummaryLite {
  post_count: number
  private_member_count: number
  created_at: string
  updated_at: string
}

export const getCreatorChannels = cache(async (spaceSlug: string): Promise<ChannelManageDetail[]> => {
  const res = await fetchWithSession(`/api/creator/spaces/${spaceSlug}/channels`)
  if (!res.ok) return []
  return res.json()
})

/**
 * The public introduction to a Collective whose inside is private.
 *
 * Unauthenticated and identical for every caller, so it is safe for a
 * crawler — which is the point: World Builders' About page is meant to
 * be indexable. 404 when the Collective is not one of the named
 * discoverable ones, which is also what a missing slug returns, so
 * this cannot be used to discover that a private Collective exists.
 *
 * The fields are an allowlist on the server
 * (``spaces.schemas.PublicCollectiveAbout``) — none of the guidance
 * bodies, the Pathway list, the joining options or the member counts
 * are in it.
 */
export const getPublicCollectiveAbout = cache(
  async (slug: string): Promise<PublicCollectiveAbout | null> => {
    try {
      const res = await fetch(
        apiUrl(`/api/public/spaces/${encodeURIComponent(slug)}/about`),
        { cache: 'no-store' },
      )
      if (!res.ok) return null
      return res.json()
    } catch {
      return null
    }
  },
)

export const getPublicSpaces = cache(async (): Promise<PublicSpaceCard[]> => {
  try {
    const res = await fetch(apiUrl('/api/public/spaces'), { cache: 'no-store' })
    if (!res.ok) return []
    return res.json()
  } catch {
    return []
  }
})

export interface PurchaseByTokenResponse {
  status: 'pending' | 'paid' | 'consumed' | 'cancelled' | 'expired' | 'refunded'
  kind: 'creator_subscription' | 'collective_membership' | 'pathway' | 'gathering'
  plan_slug: string | null
  plan_display_name: string | null
  claim_email: string | null
  claim_email_has_account: boolean
  payer_bound: boolean
  claim_token_expired: boolean
  consumed_by_current_user: boolean
}

/** Fetch the safe summary of a PurchaseIntent by claim token. Returns
 *  null on 404 or network error so the caller can render an "invalid
 *  link" state without a try/catch. Forwards the session cookie so
 *  the backend can compute ``consumed_by_current_user`` correctly. */
export const getPurchaseByToken = cache(
  async (token: string): Promise<PurchaseByTokenResponse | null> => {
    try {
      const cookieStore = await cookies()
      const sessionToken = cookieStore.get(SESSION_COOKIE)?.value ?? ''
      const res = await fetch(
        apiUrl(`/api/purchases/by-token?token=${encodeURIComponent(token)}`),
        {
          cache: 'no-store',
          headers: sessionToken
            ? { Cookie: `${SESSION_COOKIE}=${sessionToken}` }
            : {},
        },
      )
      if (!res.ok) return null
      return res.json()
    } catch {
      return null
    }
  },
)

/** Fetch a single publicly-visible Collective by slug. Returns null on
 *  404 / network error / unlisted (private, draft, auto-grant) so the
 *  caller can render a not-found state without a try/catch. */
export const getPublicSpace = cache(
  async (slug: string): Promise<PublicSpaceCard | null> => {
    try {
      const res = await fetch(
        apiUrl(`/api/public/spaces/${encodeURIComponent(slug)}`),
        { cache: 'no-store' },
      )
      if (!res.ok) return null
      return res.json()
    } catch {
      return null
    }
  },
)

export const getSpace = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/spaces/${slug}`)
  if (!res.ok) return null
  return res.json()
})

/**
 * The joining offer for somebody holding an invitation or an approval.
 *
 * Null for everybody else, because the endpoint answers 404 to anyone
 * without eligibility — the same answer a slug that does not exist
 * gets, so a private Collective is never confirmed to exist by a
 * refusal. The page treats null as "nothing to show here".
 */
export const getJoiningOffer = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/spaces/${slug}/joining-offer`)
  if (!res.ok) return null
  return res.json()
})

export const getSpacePathways = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/spaces/${slug}/pathways`)
  if (!res.ok) return []
  return res.json()
})

// ---------------------------------------------------------------------------
// Member-facing Gathering Series (M1). Endpoints live in
// backend/app/spaces/_series_member_routes.py.
// ---------------------------------------------------------------------------

/**
 * ``scope`` mirrors ``getCreatorGatheringSeriesList``: ``upcoming``
 * for scheduled and running Series, ``archive`` for Series that have
 * naturally finished, omitted for every published Series unfiltered
 * (the pre-``scope`` behaviour, kept for any other caller). The
 * classification is the server's — see ``services/series_lifecycle``.
 */
export const getSpaceGatheringSeries = cache(async (
  slug: string, scope?: 'upcoming' | 'archive',
) => {
  const query = scope ? `?scope=${scope}` : ''
  const res = await fetchWithSession(`/api/spaces/${slug}/gathering-series${query}`)
  if (!res.ok) return []
  return res.json()
})

export const getSpaceGatheringSeriesDetail = cache(async (
  slug: string, seriesSlug: string,
) => {
  const res = await fetchWithSession(
    `/api/spaces/${slug}/gathering-series/${seriesSlug}`,
  )
  if (!res.ok) return null
  return res.json()
})

export const getSpaceGatheringSeriesAboutBlocks = cache(async (
  slug: string, seriesSlug: string,
) => {
  const res = await fetchWithSession(
    `/api/spaces/${slug}/gathering-series/${seriesSlug}/about-blocks`,
  )
  if (!res.ok) return []
  return res.json()
})

export const getSpaceGatheringSeriesPaymentOptions = cache(async (
  slug: string, seriesSlug: string,
) => {
  const res = await fetchWithSession(
    `/api/spaces/${slug}/gathering-series/${seriesSlug}/payment-options`,
  )
  if (!res.ok) return []
  return res.json()
})

/** Rich About blocks for an individual Gathering. Backed by the same
 *  polymorphic ``pathway_about_blocks`` table (``owner_kind='event'``)
 *  populated via the creator About tab. Visibility parity with the
 *  Event detail endpoint: published + is_public OR paid_separately OR
 *  member. Non-200 → empty array so the member page falls back to the
 *  legacy short-description path. */
export const getSpaceEventAboutBlocks = cache(async (
  slug: string, eventId: string,
) => {
  const res = await fetchWithSession(
    `/api/spaces/${slug}/events/${eventId}/about-blocks`,
  )
  if (!res.ok) return []
  return res.json()
})

export const getPathway = cache(async (spaceSlug: string, pathwaySlug: string) => {
  const res = await fetchWithSession(`/api/spaces/${spaceSlug}/pathways/${pathwaySlug}`)
  if (!res.ok) return null
  return res.json()
})

export const getPathwayOverview = cache(async (spaceSlug: string, pathwaySlug: string) => {
  const res = await fetchWithSession(`/api/spaces/${spaceSlug}/pathways/${pathwaySlug}/overview`)
  if (!res.ok) return null
  return res.json()
})

/** Full continuous document for a Knowledge Guide pathway. Returns null
 *  on any non-200 response — the caller (KG view) treats this as
 *  "content not yet available" and renders an empty state rather than
 *  a hard error. */
/**
 * A Knowledge Guide, and which kind of "no" it was.
 *
 * The same shape and the same reason as :func:`getStepOutcome`: the
 * ``/guide`` endpoint also depends on ``get_current_user``, and the
 * Pathway page also folded its refusal into ``notFound()``. No
 * production Pathway is a Knowledge Guide today, so this instance of
 * the fault was latent rather than live — fixed alongside the step one
 * because it is the same root cause, and a second 404-instead-of-sign-in
 * left in place would be found the week somebody publishes a free guide.
 */
export const getKnowledgeGuideOutcome = cache(async (
  spaceSlug: string, pathwaySlug: string,
): Promise<{ status: number | null; guide: Record<string, unknown> | null }> => {
  try {
    const res = await fetchWithSession(
      `/api/spaces/${spaceSlug}/pathways/${pathwaySlug}/guide`,
    )
    if (!res.ok) return { status: res.status, guide: null }
    return { status: res.status, guide: await res.json() }
  } catch {
    return { status: null, guide: null }
  }
})

/**
 * A step, and — when there isn't one — which kind of "no" it was.
 *
 * ``getStep`` above answers ``null`` for every non-OK status, and the
 * step page turned that into "404 — Page not found". So a signed-out
 * visitor who followed a **Begin** button on a *free* Pathway was told
 * the Pathway did not exist, because 401 and 404 were the same value by
 * the time the page saw them. That was the EMBODY Free Monthly
 * Challenges report.
 *
 * ``status`` is carried rather than classified here. ``fetchOutcome``
 * folds 401 into ``failure`` on the reasoning that every protected page
 * runs ``requireAuthenticatedUser`` first — true of the pages it was
 * written for, and the Pathway step page is the exception: it is
 * legitimately reachable while signed out, so 401 there is an ordinary
 * "please sign in" rather than a session that died mid-request. Rather
 * than reclassify 401 globally and change what every existing consumer
 * does with it, this one caller gets the raw status and decides.
 *
 * It replaces the ``null``-returning ``getStep`` outright rather than
 * sitting beside it. Two helpers asking one question is how the page
 * ended up able to tell a visitor the wrong thing.
 */
export const getStepOutcome = cache(async (
  spaceSlug: string, pathwaySlug: string, stepSlug: string,
): Promise<{ status: number | null; step: StepDetailish | null }> => {
  try {
    const res = await fetchWithSession(
      `/api/spaces/${spaceSlug}/pathways/${pathwaySlug}/steps/${stepSlug}`,
    )
    if (!res.ok) return { status: res.status, step: null }
    return { status: res.status, step: (await res.json()) as StepDetailish }
  } catch {
    // Never completed — no status exists. Treated as a failure by the
    // caller, never as "this step is not here".
    return { status: null, step: null }
  }
})

/** Structural minimum this helper promises; the page narrows it. */
type StepDetailish = Record<string, unknown>

export const getSteps = cache(async (spaceSlug: string, pathwaySlug: string) => {
  const res = await fetchWithSession(`/api/spaces/${spaceSlug}/pathways/${pathwaySlug}/steps`)
  if (!res.ok) return []
  return res.json()
})

export const getSpaceMembers = cache(async (spaceSlug: string) => {
  const res = await fetchWithSession(`/api/spaces/${spaceSlug}/members`)
  if (!res.ok) return []
  return res.json()
})

export const getPublicProfile = cache(async (userId: string) => {
  const res = await fetchWithSession(`/api/profile/${userId}`)
  if (!res.ok) return null
  return res.json()
})

export const getCommunityFeed = cache(async (
  spaceSlug: string,
  channelSlug?: string,
) => {
  const suffix = channelSlug ? `?channel=${encodeURIComponent(channelSlug)}` : ''
  const res = await fetchWithSession(`/api/spaces/${spaceSlug}/community${suffix}`)
  if (!res.ok) return []
  return res.json()
})

export const getCommunityPost = cache(async (spaceSlug: string, postId: string) => {
  const res = await fetchWithSession(`/api/spaces/${spaceSlug}/community/${postId}`)
  if (!res.ok) return null
  return res.json()
})

export const getSpaceEvent = cache(async (spaceSlug: string, eventId: string) => {
  const res = await fetchWithSession(`/api/spaces/${spaceSlug}/events/${eventId}`)
  if (!res.ok) return null
  return res.json()
})

export const getSpacePathwaysProgress = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/spaces/${slug}/pathways-progress`)
  if (!res.ok) return []
  return res.json()
})

export const getSpaceEvents = cache(async (
  slug: string,
  scope?: 'upcoming' | 'archive',
) => {
  const suffix = scope ? `?scope=${scope}` : ''
  const res = await fetchWithSession(`/api/spaces/${slug}/events${suffix}`)
  if (!res.ok) return []
  return res.json()
})

export const getContinue = cache(async () => {
  const res = await fetchWithSession('/api/me/continue')
  if (!res.ok) return null
  return res.json()
})

export const getMe = cache(async () => {
  const res = await fetchWithSession('/api/auth/me')
  if (!res.ok) return null
  return res.json()
})

/**
 * Upcoming Gatherings the member paid for in Collectives they have
 * left. Empty for almost everybody — see
 * ``spaces.retained_reservations``. Returns [] on failure so the
 * Membership page renders without the band rather than erroring.
 */
export const getRetainedReservations = cache(async () => {
  const res = await fetchWithSession('/api/me/retained-reservations')
  if (!res.ok) return []
  return res.json()
})

export const getMyMemberships = cache(async () => {
  const res = await fetchWithSession('/api/auth/me/memberships')
  if (!res.ok) return []
  return res.json()
})

/**
 * The signed-in viewer's own membership state for one Collective.
 *
 * Authoritative, unlike the member *directory*: the directory is
 * privacy-filtered and returns nothing for learners when
 * `show_member_directory` is off, which is the default. Deriving
 * "am I a member" from it told a paying member they were not one —
 * see the Stage 5A.4 walkthrough.
 *
 * Null on any failure, and callers must treat null as "unknown"
 * rather than "not a member": an About page that hides someone's own
 * membership because a fetch failed is the bug this replaced.
 */
export const getMyMembershipState = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/spaces/${slug}/membership/state`)
  if (!res.ok) return null
  return res.json()
})

/**
 * Every Collective membership this member pays for, or must.
 *
 * Separate from ``getMyMemberships`` on purpose — see the endpoint's
 * own note. That one answers "which Collectives am I in?" and is read
 * by six surfaces; this one carries agreements and belongs to the one
 * page that manages them.
 *
 * An empty list on failure, like its sibling: the Membership settings
 * page showing no subscriptions is a far better failure than the page
 * not rendering.
 */
export const getMyMembershipSubscriptions = cache(async () => {
  const res = await fetchWithSession('/api/auth/me/membership-subscriptions')
  if (!res.ok) return []
  return res.json()
})

// ---------------------------------------------------------------------------
// Ways to Connect
// ---------------------------------------------------------------------------

/**
 * What the signed-in member currently shares with other people.
 *
 * The only getter in this file that does not fold failure into an
 * empty array, and deliberately so. Everywhere else an empty list is
 * a harmless "nothing to show"; here it is a *claim* — "you have not
 * crossed paths with anyone yet" — and making that claim because a
 * request failed would be a lie the page could not take back.
 *
 * Three outcomes, kept apart:
 *
 *   ok           the member's real contexts, possibly none
 *   unavailable  the backend flag is off (503) — a deployment
 *                mismatch, not a fact about this member
 *   error        anything else; the page says so and offers a retry
 *
 * No caching wrapper: Recognition is derived fresh on every read by
 * design, and ``fetchWithSession`` already opts out of Next's cache.
 */
export async function getWaysToConnect(): Promise<WaysToConnectResult> {
  try {
    const res = await fetchWithSession('/api/ways-to-connect')

    // The surface is not enabled on this deployment. The member has
    // done nothing wrong and has no state to report.
    if (res.status === 503) return { status: 'unavailable' }

    if (!res.ok) return { status: 'error' }

    const data = (await res.json()) as WaysToConnectPayload
    if (!data || !Array.isArray(data.people)) return { status: 'error' }

    return { status: 'ok', data }
  } catch {
    return { status: 'error' }
  }
}


// ---------------------------------------------------------------------------
// Creator Studio
// ---------------------------------------------------------------------------

export const getCreatorSpaces = cache(async () => {
  const res = await fetchWithSession('/api/creator/spaces')
  if (!res.ok) return []
  return res.json()
})

// ---------------------------------------------------------------------------
// The Atlas — admin surface for curated Locations (Atlas v1.1, Ch. 9-12)
// ---------------------------------------------------------------------------

export const getAdminLocations = cache(async () => {
  const res = await fetchWithSession('/api/admin/atlas/locations')
  if (!res.ok) return []
  return res.json()
})

export const getAdminLocation = cache(async (key: string) => {
  const res = await fetchWithSession(`/api/admin/atlas/locations/${key}`)
  if (!res.ok) return null
  return res.json()
})

// ---------------------------------------------------------------------------
// Physical Locations — admin surface for real-world Places (Discover Places).
// Distinct from The Atlas above (mythic worldview for Collectives).
// See docs/foundations/discovery-connection-belonging-location-model.md.
// ---------------------------------------------------------------------------

export async function getAdminPhysicalLocations(
  opts?: { q?: string; status?: string; country?: string; sort?: string },
) {
  const params = new URLSearchParams()
  if (opts?.q) params.set('q', opts.q)
  if (opts?.status) params.set('status', opts.status)
  if (opts?.country) params.set('country', opts.country)
  if (opts?.sort) params.set('sort', opts.sort)
  const qs = params.toString()
  const res = await fetchWithSession(
    `/api/admin/physical-locations${qs ? `?${qs}` : ''}`
  )
  if (!res.ok) return []
  return res.json()
}

export const getAdminPhysicalLocation = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/admin/physical-locations/${slug}`)
  if (!res.ok) return null
  return res.json()
})

/** Public read of the active Physical Locations catalogue. Unlike the
 *  admin helpers above, this hits the public /api/places surface — no
 *  session cookie required, no draft / hidden / archived rows. */
export const getPublicPlaces = cache(async () => {
  try {
    const res = await fetch(apiUrl('/api/places'), { cache: 'no-store' })
    if (!res.ok) return []
    return res.json()
  } catch {
    return []
  }
})

/** Public read of a single active Physical Location's detail — powers
 *  ``/discover-places/[slug]``. Returns null for missing / draft /
 *  hidden / archived rows so the page can 404 cleanly. */
export const getPublicPlace = cache(async (slug: string) => {
  try {
    const res = await fetch(apiUrl(`/api/places/${slug}`), { cache: 'no-store' })
    if (!res.ok) return null
    return res.json()
  } catch {
    return null
  }
})

// ---------------------------------------------------------------------------
// Mother World — platform-wide snapshot used by the World Management overview
// page. Mirrors the shape of `AdminPlatformOverview` in backend/schemas.py.
// ---------------------------------------------------------------------------

export interface MotherWorldMoment {
  kind: 'collective' | 'creator' | 'transaction' | 'gathering' | 'signup'
  message: string
  when: string
  href: string | null
}

export interface MotherWorldHealth {
  platform_ok: boolean
  stripe_ok: boolean
  webhook_configured: boolean
  standalone_gathering_sales_enabled: boolean
  /** Stage 1B.2A observation window; absent on older responses. */
  purchase_arrangements_shadow?: boolean
  stripe_mode: 'test' | 'live' | string
  last_backup_at: string | null
}

/** A creator whose Connect onboarding is finished and whose sales are not
 *  yet routed through it. Mirrors the backend ``ConnectRoutingReadyCreator``. */
export interface ConnectRoutingReadyCreator {
  user_id: string
  /** Their name, or their email when they have not set one. */
  name: string
}

/** Money Fresh Collective is owed back by a creator, because a refund's
 *  Connect reversal could not complete. Mirrors the backend
 *  ``ConnectRecoveryOutstandingOut``. */
/**
 * Membership money nobody has resolved — mirrors the server's
 * ``MembershipMoneyOut``.
 *
 * Derived on read, so an entry disappears when the refund completes,
 * the billing stops, or the membership finally lands. There is no
 * resolve step and nothing to clear.
 */
export interface MembershipMoneyOutstanding {
  kind: 'refund' | 'billing' | 'unfulfilled'
  agreement_id: string | null
  user_id: string | null
  space_id: string | null
  amount_cents: number
  currency: string
  detail: string
}

export interface ConnectRecoveryOutstanding {
  creator_user_id: string
  creator_name: string
  currency: string
  outstanding_cents: number
  transaction_count: number
  /** Set only when a single transaction is outstanding. */
  sample_transaction_id?: string | null
}

export interface MotherWorldOverview {
  total_collectives: number
  active_collectives: number
  draft_collectives: number
  archived_collectives: number
  total_users: number
  admin_users: number
  creator_users: number
  /**
   * Accounts whose platform ROLE is `user`. Despite the name this is NOT
   * the number of people who belong to a Collective — a creator who joins
   * someone else's Collective is excluded, and an account that joined
   * nothing is included. Use `unique_members` for membership questions.
   */
  member_users: number
  /** Distinct people with at least one active membership. Counted once. */
  unique_members: number
  /** Active memberships. Somebody in three Collectives contributes three. */
  total_memberships: number
  /** People with active memberships in two or more Collectives. */
  multi_collective_members: number
  /** total_memberships / unique_members, or null with no members. */
  memberships_per_member: number | null
  pending_access_requests: number
  pending_invitations: number
  total_gross_cents: number
  succeeded_transactions: number
  upcoming_gatherings: number
  total_gross_cents_today: number
  total_gross_cents_7d: number
  failed_transactions_7d: number
  recent_moments: MotherWorldMoment[]
  world_health: MotherWorldHealth
  /** Optional so an overview served by an older backend still parses. */
  connect_routing_ready?: ConnectRoutingReadyCreator[]
  connect_recovery_outstanding?: ConnectRecoveryOutstanding[]
  membership_money_outstanding?: MembershipMoneyOutstanding[]
}

export const getMotherWorldOverview = cache(async (): Promise<MotherWorldOverview | null> => {
  const res = await fetchWithSession('/api/admin/platform/overview')
  if (!res.ok) return null
  return res.json()
})

// ---------------------------------------------------------------------------
// Platform Artwork — shared interface assets owned by the platform itself
// (not by any Atlas Location). Managed from /admin/settings/artwork.
// ---------------------------------------------------------------------------

export type { BrandAsset, BrandAssetGroup } from '@/lib/brandAssets'

export interface PlatformArtworkItem {
  key: string
  title: string
  description: string
  image_url: string | null
  thumbnail_url: string | null
  updated_at: string | null
}

export interface PublicPlatformArtwork {
  key: string
  image_url: string | null
  thumbnail_url: string | null
}

/**
 * Admin brand overrides for the whole app, resolved once per request.
 *
 * Deliberately NOT a ``fetchWithSession`` call. This endpoint is
 * public, so skipping the cookie keeps the request cacheable and — far
 * more importantly — keeps pages that are statically rendered today
 * from becoming dynamic just because their chrome carries a logo. The
 * 60-second revalidate is generous for artwork that changes a handful
 * of times a year, and a failure returns ``{}`` so every surface falls
 * back to the approved bundled defaults rather than to nothing.
 */
export const getBrandOverrides = cache(async (): Promise<BrandOverrides> => {
  try {
    const res = await fetch(apiUrl('/api/brand-assets'), {
      next: { revalidate: 60 },
    })
    if (!res.ok) return {}
    const rows = (await res.json()) as Array<{
      role: string
      source: string
      image_url: string | null
    }>
    const out: BrandOverrides = {}
    for (const row of rows) {
      // Only an admin upload is an override. A row reporting the
      // bundled default carries the same path the client already
      // knows, and a missing role must stay missing.
      if (row.source === 'custom' && row.image_url) {
        out[row.role as BrandRole] = row.image_url
      }
    }
    return out
  } catch {
    return {}
  }
})

export const getAdminBrandAssets = cache(
  async (): Promise<BrandAssetGroup[]> => {
    const res = await fetchWithSession('/api/admin/brand-assets')
    if (!res.ok) return []
    return res.json()
  },
)

export const getAdminPlatformArtwork = cache(async (): Promise<PlatformArtworkItem[]> => {
  const res = await fetchWithSession('/api/admin/platform-artwork')
  if (!res.ok) return []
  return res.json()
})

export const getPublicPlatformArtwork = cache(async (): Promise<PublicPlatformArtwork[]> => {
  const res = await fetchWithSession('/api/platform-artwork')
  if (!res.ok) return []
  return res.json()
})

/** Build a `(key) => resolved URL | null` lookup over the public
 *  Platform Artwork list. Prefers the hero image and falls back to the
 *  thumbnail; returns null when the key is unknown or the row has no
 *  uploaded image (callers show an atmospheric fallback in that case).
 *
 *  Shared by /for-creators, /checkout/creator, /signup/creator and
 *  /ecosystem-interest so image resolution and fallback logic can't
 *  drift between marketing surfaces. */
export function buildPlatformArtLookup(
  items: PublicPlatformArtwork[],
): (key: string) => string | null {
  const byKey = new Map(items.map((a) => [a.key, a]))
  return (key: string) => {
    const item = byKey.get(key)
    if (!item) return null
    return resolveMediaUrl(item.image_url ?? item.thumbnail_url ?? undefined) ?? null
  }
}

// ---------------------------------------------------------------------------
// Admin Collectives — Gallery/List redesign feed
// ---------------------------------------------------------------------------

export type AdminCollectiveHealth = 'healthy' | 'quiet' | 'needs_attention'

export interface AdminCollectiveRow {
  id: string
  name: string
  slug: string
  status: 'active' | 'draft' | 'archived' | string
  is_public: boolean
  has_paid_internal_content: boolean
  creator_id: string | null
  creator_name: string | null
  creator_email: string | null
  member_count: number
  pathway_count: number
  gathering_count: number
  resource_count: number
  created_at: string
  updated_at: string
  cover_image_url: string | null
  location_id: string | null
  location_name: string | null
  // Curated hero artwork of the Atlas Location the collective lives in.
  // Same source the member-facing CollectiveIdentityHeader uses. This is
  // the collective's true visual identity under Atlas v1.2.
  location_hero_artwork_url: string | null
  last_activity_at: string | null
  next_gathering_at: string | null
  new_members_7d: number
  health: AdminCollectiveHealth
  activity_phrase: string
}

export const getAdminCollectives = cache(async (): Promise<AdminCollectiveRow[]> => {
  const res = await fetchWithSession('/api/admin/platform/collectives')
  if (!res.ok) return []
  return res.json()
})

// ---------------------------------------------------------------------------
// Admin Creators — Gallery/List redesign feed
// ---------------------------------------------------------------------------

export type AdminCreatorHealth = 'flourishing' | 'new' | 'quiet' | 'needs_support'

export interface AdminCreatorCollectiveChip {
  id: string
  slug: string
  name: string
  location_name: string | null
  location_hero_artwork_url: string | null
}

export interface AdminCreatorRow {
  id: string
  name: string | null
  email: string
  role: string
  created_at: string
  collective_count: number
  published_collective_count: number
  draft_collective_count: number
  plan_name: string
  plan_slug: string | null
  plan_transaction_fee_basis_points: number | null
  has_active_plan: boolean
  subscription_status: string
  avatar_url: string | null
  collectives: AdminCreatorCollectiveChip[]
  total_members_reached: number
  last_activity_at: string | null
  next_gathering_at: string | null
  new_members_30d: number
  health: AdminCreatorHealth
  activity_phrase: string
}

export const getAdminCreators = cache(async (): Promise<AdminCreatorRow[]> => {
  const res = await fetchWithSession('/api/admin/platform/creators')
  if (!res.ok) return []
  return res.json()
})

export interface AdminAvailablePlan {
  id: string
  slug: string
  name: string
  transaction_fee_basis_points: number
  monthly_price_cents: number
  is_active: boolean
}

export const getAdminCreatorPlans = cache(async (): Promise<AdminAvailablePlan[]> => {
  const res = await fetchWithSession('/api/admin/creator-plans')
  if (!res.ok) return []
  const rows = (await res.json()) as Array<Record<string, unknown>>
  // The admin/creator-plans endpoint returns a wider row shape
  // (AdminCreatorPlanRow). We only need these four fields for the
  // Change Plan picker; strip the rest so unknown drift is inert.
  return rows.map((r) => ({
    id: String(r.id ?? ''),
    slug: String(r.slug ?? ''),
    name: String(r.name ?? ''),
    transaction_fee_basis_points: Number(r.transaction_fee_basis_points ?? 0),
    monthly_price_cents: Number(r.monthly_price_cents ?? 0),
    is_active: Boolean(r.is_active),
  }))
})

// ---------------------------------------------------------------------------
// Build Your Collective — the guided creator ritual (Atlas v1.2, Chapter 4)
// ---------------------------------------------------------------------------

export const getBuildYourCollectiveOptions = cache(async () => {
  const res = await fetchWithSession('/api/creator/build-your-collective/options')
  if (!res.ok) return null
  return res.json()
})

export const getBuildYourCollectiveDraft = cache(async () => {
  const res = await fetchWithSession('/api/creator/build-your-collective/draft')
  if (!res.ok) return null
  const data = await res.json()
  return data // may be null (no draft yet) or { data: {...} }
})

export const getActiveCreatorSpace = cache(async (): Promise<SpaceSummary | null> => {
  const spaces: SpaceSummary[] = await getCreatorSpaces()
  if (!spaces.length) return null
  const cookieStore = await cookies()
  const slug = cookieStore.get(ACTIVE_SPACE_COOKIE)?.value
  if (slug) {
    const found = spaces.find(s => s.slug === slug)
    if (found) return found
  }
  return spaces[0]
})

/** People removed from this Collective — caretaker-only. Carries the
 *  removal reason and note, which appear on no other surface. */
export const getRemovedMembers = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/removed-members`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorSpace = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}`)
  if (!res.ok) return null
  return res.json()
})

export interface SpaceBillingContext {
  space_id: string
  space_slug: string
  space_name: string
  space_creator_user_id: string | null
  selected_space_is_platform_owned: boolean
  effective_transaction_fee_basis_points: number
  effective_currency: string
  viewer_is_platform_admin: boolean
  viewer_is_space_owner: boolean
}

/** Per-Space billing context — separates viewer role (permission) from
 *  selected-Space ownership (account-type card copy). Fetched by
 *  Creator Studio Payments received + Payment Plans page so the SSR
 *  layer can pass truthful ownership info to the client. */
export const getSpaceBillingContext = cache(
  async (slug: string): Promise<SpaceBillingContext | null> => {
    const res = await fetchWithSession(
      `/api/creator/spaces/${slug}/billing-context`,
    )
    if (!res.ok) return null
    return res.json() as Promise<SpaceBillingContext>
  },
)

/**
 * Header context for the shared collective page header.
 *
 * Resolves the active collective from the same authoritative source
 * used everywhere else (the middleware-synced ``fc_creator_space``
 * cookie) and returns the identity data the header needs — plus the
 * summary so pages can re-use the slug + status without a second
 * fetch. Returns null when the creator has no collectives yet.
 *
 * The header MUST render from this same object as the page itself,
 * otherwise the banner and the page data can drift out of sync.
 */
export const getActiveCollectiveHeader = cache(async () => {
  const space = await getActiveCreatorSpace()
  if (!space) return null
  const detail = await getCreatorSpace(space.slug) as import('@/types/platform').CreatorSpaceDetail | null
  return {
    space,
    detail,
    // Convenience shortcuts for the header component's props.
    name: space.name,
    status: space.status,
    location: detail?.location ?? null,
    coverImageUrl: detail?.cover_image_url ?? null,
  }
})

export const getCreatorPathways = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/pathways`)
  if (!res.ok) return []
  return res.json()
})

// ── Gathering Series ───────────────────────────────────────────────

/**
 * Gathering Series for a Collective.
 *
 * ``scope`` mirrors ``getCreatorEvents``: ``upcoming`` for drafts,
 * scheduled and running Series, ``archive`` for completed and
 * archived ones, omitted for everything. The classification is the
 * server's — see ``services/series_lifecycle``.
 */
export const getCreatorGatheringSeriesList = cache(async (
  slug: string, scope?: 'upcoming' | 'archive',
) => {
  const query = scope ? `?scope=${scope}` : ''
  const res = await fetchWithSession(
    `/api/creator/spaces/${slug}/gathering-series${query}`,
  )
  if (!res.ok) return []
  return res.json()
})

/**
 * The consolidated attendance report for one Gathering Series.
 *
 * Returns ``null`` for any non-ok response so the page can answer
 * ``notFound()`` once. 403 and 404 are deliberately not told apart:
 * the API refuses a Collective the caller does not manage, and a
 * page that distinguished the two would leak which Series exist.
 */
export const getCreatorSeriesAttendance = cache(
  async (slug: string, seriesSlug: string) => {
    const res = await fetchWithSession(
      `/api/creator/spaces/${slug}/gathering-series/${seriesSlug}/attendance`,
    )
    if (!res.ok) return null
    return res.json()
  },
)

export const getCreatorGatheringSeries = cache(
  async (slug: string, seriesSlug: string) => {
    const res = await fetchWithSession(
      `/api/creator/spaces/${slug}/gathering-series/${seriesSlug}`,
    )
    if (!res.ok) return null
    return res.json()
  },
)

export const getCreatorSeriesGatherings = cache(
  async (slug: string, seriesSlug: string) => {
    const res = await fetchWithSession(
      `/api/creator/spaces/${slug}/gathering-series/${seriesSlug}/gatherings`,
    )
    if (!res.ok) return []
    return res.json()
  },
)

export const getCreatorSeriesPaymentOptions = cache(
  async (slug: string, seriesSlug: string) => {
    const res = await fetchWithSession(
      `/api/creator/spaces/${slug}/gathering-series/${seriesSlug}/payment-options`,
    )
    if (!res.ok) return []
    return res.json()
  },
)

/** Payment schedules for a given series-attached Payment Option.
 *  Cached per (slug, seriesSlug, optionId) tuple during a request. */
export const getCreatorSeriesOptionSchedules = cache(
  async (slug: string, seriesSlug: string, optionId: string) => {
    const res = await fetchWithSession(
      `/api/creator/spaces/${slug}/gathering-series/${seriesSlug}/payment-options/${optionId}/schedules`,
    )
    if (!res.ok) return []
    return res.json()
  },
)

// getSpaceResources removed — member-facing Resources page retired.
// Members access resources via Pathways (Guided or Knowledge Guide);
// no aggregated list endpoint exists any more.

export const getCreatorResources = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/resources`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorPathway = cache(async (slug: string, pathwaySlug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/pathways/${pathwaySlug}`)
  if (!res.ok) return null
  return res.json()
})

export const getCreatorSteps = cache(async (slug: string, pathwaySlug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/pathways/${pathwaySlug}/steps`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorSections = cache(async (slug: string, pathwaySlug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/pathways/${pathwaySlug}/sections`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorStep = cache(async (slug: string, pathwaySlug: string, stepSlug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/pathways/${pathwaySlug}/steps/${stepSlug}`)
  if (!res.ok) return null
  return res.json()
})

export const getCreatorEvents = cache(async (
  slug: string,
  scope?: 'upcoming' | 'archive',
) => {
  const suffix = scope ? `?scope=${scope}` : ''
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/events${suffix}`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorEvent = cache(async (slug: string, eventId: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/events/${eventId}`)
  if (!res.ok) return null
  return res.json()
})

export const getCreatorEventBookings = cache(async (slug: string, eventId: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/events/${eventId}/bookings`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorMembers = cache(async (slug: string): Promise<CreatorMemberDetail[]> => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/members`)
  if (!res.ok) return []
  return res.json()
})

export const getMemberBookings = cache(async (slug: string, userId: string): Promise<MemberBookingItem[]> => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/members/${userId}/bookings`)
  if (!res.ok) return []
  return res.json()
})

export const getManualMembers = cache(async (slug: string): Promise<ManualMember[]> => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/manual-members`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorInvitations = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/invitations`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorPosts = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/community`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorMedia = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/media`)
  if (!res.ok) return []
  return res.json()
})

/** Unified Library — every asset (files + links) in one payload,
 *  plus the folder list so the sidebar can render without a second
 *  round trip. Server filters via query params:
 *    ?type=image|video|audio|document|link|any
 *    ?folder=<id>|none|all
 *    ?q=<search>
 */
export const getCreatorLibrary = cache(async (
  slug: string,
  opts: {
    type?: 'image' | 'video' | 'audio' | 'document' | 'link' | 'any'
    folder?: string
    q?: string
    limit?: number
    offset?: number
  } = {},
) => {
  const params = new URLSearchParams()
  if (opts.type) params.set('type', opts.type)
  if (opts.folder) params.set('folder', opts.folder)
  if (opts.q) params.set('q', opts.q)
  if (opts.limit !== undefined) params.set('limit', String(opts.limit))
  if (opts.offset !== undefined) params.set('offset', String(opts.offset))
  const qs = params.toString() ? `?${params.toString()}` : ''
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/library${qs}`)
  if (!res.ok) return { items: [], total: 0, limit: 50, offset: 0, folders: [] }
  return res.json()
})

export const getCreatorStepResources = cache(async (slug: string, pathwaySlug: string, stepSlug: string) => {
  const res = await fetchWithSession(
    `/api/creator/spaces/${slug}/pathways/${pathwaySlug}/steps/${stepSlug}/resources`,
  )
  if (!res.ok) return []
  return res.json()
})

export const getStepResources = cache(async (spaceSlug: string, pathwaySlug: string, stepSlug: string) => {
  const res = await fetchWithSession(
    `/api/spaces/${spaceSlug}/pathways/${pathwaySlug}/steps/${stepSlug}/resources`,
  )
  if (!res.ok) return []
  return res.json()
})

export const getCreatorStepBlocks = cache(async (slug: string, pathwaySlug: string, stepSlug: string) => {
  const res = await fetchWithSession(
    `/api/creator/spaces/${slug}/pathways/${pathwaySlug}/steps/${stepSlug}/blocks`,
  )
  if (!res.ok) return []
  return res.json()
})

export const getStepBlocks = cache(async (spaceSlug: string, pathwaySlug: string, stepSlug: string) => {
  const res = await fetchWithSession(
    `/api/spaces/${spaceSlug}/pathways/${pathwaySlug}/steps/${stepSlug}/blocks`,
  )
  if (!res.ok) return []
  return res.json()
})

export const getStepComments = cache(async (spaceSlug: string, pathwaySlug: string, stepSlug: string) => {
  const res = await fetchWithSession(
    `/api/spaces/${spaceSlug}/pathways/${pathwaySlug}/steps/${stepSlug}/comments`,
  )
  if (!res.ok) return []
  return res.json()
})

export const getCreatorPathwayAboutBlocks = cache(async (spaceSlug: string, pathwaySlug: string) => {
  const res = await fetchWithSession(
    `/api/creator/spaces/${spaceSlug}/pathways/${pathwaySlug}/about-blocks`,
  )
  if (!res.ok) return []
  return res.json()
})

export const getPathwayAboutBlocks = cache(async (spaceSlug: string, pathwaySlug: string) => {
  const res = await fetchWithSession(
    `/api/spaces/${spaceSlug}/pathways/${pathwaySlug}/about-blocks`,
  )
  if (!res.ok) return []
  return res.json()
})

export const getMySpaceAccess = cache(async (slug: string): Promise<SpaceAccessStatus | null> => {
  try {
    const res = await fetchWithSession(`/api/spaces/${slug}/my-access`)
    if (!res.ok) return null
    return res.json()
  } catch {
    return null
  }
})

export const getInviteByToken = cache(async (token: string): Promise<InviteLookupResponse | null> => {
  try {
    const res = await fetch(apiUrl(`/api/invites/${token}`), { next: { revalidate: 0 } })
    if (!res.ok) return null
    return res.json()
  } catch {
    return null
  }
})

export const getCreatorAccessRequests = cache(async (slug: string): Promise<AccessRequest[]> => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/access-requests`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorPasses = cache(async (slug: string): Promise<AccessPassAdminSummary[]> => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/passes`)
  if (!res.ok) return []
  return res.json()
})

export const getMyPasses = cache(async (slug: string): Promise<AccessPassSummary[]> => {
  const res = await fetchWithSession(`/api/spaces/${slug}/my-passes`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorBilling = cache(async (): Promise<CreatorBillingResponse | null> => {
  try {
    const res = await fetchWithSession('/api/creator/billing')
    if (!res.ok) return null
    return res.json()
  } catch {
    return null
  }
})

/** The creator's Stripe Connect state, as Fresh Collective has it stored.
 *
 *  Server-rendered so the Billing page arrives with the state already in
 *  place rather than flashing a spinner. Safe to read here because the
 *  endpoint answers from FC's own projection and makes no Stripe call —
 *  see ``app/creator/connect_routes.py``.
 *
 *  Returns null on any failure so the panel can offer "try again" instead
 *  of the page failing around it. */
export const getCreatorStripeConnectStatus = cache(
  async (): Promise<CreatorStripeConnectStatus | null> => {
    try {
      const res = await fetchWithSession('/api/creator/stripe-connect/status')
      if (!res.ok) return null
      return res.json()
    } catch {
      return null
    }
  },
)


// ---------------------------------------------------------------------------
// Activity Engine — "Recent Moments" panels
//
// Recipient scope is always the current caller. ``collectiveId`` narrows
// the result to a single collective, so the same endpoint powers both
// the Your-World feed ("across your world") and each collective's
// sidebar panel ("in this place").
//
// ``recent_moments=true`` restricts the result to the curated Recent
// Moments whitelist on the backend (see ``RECENT_MOMENTS`` in
// ``app.models.activity``). Attention-required and history-only events
// are excluded so this helper is safe to call from any RM surface.
// ---------------------------------------------------------------------------

/**
 * Fetch the caller's stored notification preferences for a single
 * collective. Returns null when the fetch fails; callers render a
 * per-collective error state rather than blocking the whole page.
 *
 * Used by ``/settings/stay-connected`` — pages call this with
 * ``Promise.all`` across the caller's memberships so all requests
 * fly in parallel.
 */
export const getSpaceNotificationPrefs = cache(async (
  spaceSlug: string,
): Promise<NotificationPrefs | null> => {
  try {
    const res = await fetchWithSession(`/api/spaces/${spaceSlug}/notification-settings`)
    if (!res.ok) return null
    return (await res.json()) as NotificationPrefs
  } catch {
    return null
  }
})

/**
 * Unseen activity counts for every Collective this member belongs to.
 *
 * One round trip for all of them — a member in ten Collectives costs
 * the same as a member in one. Unused until Phase 3 renders the
 * indicators; it exists now so that phase is pure UI.
 *
 * Fails to zeroes rather than throwing: a missing badge is a far
 * better outcome than a page that will not render.
 */
export const getUnseenCounts = cache(async (
  collectiveId?: string,
): Promise<UnseenCountsResponse> => {
  const params = new URLSearchParams()
  if (collectiveId) params.set('collective_id', collectiveId)
  const qs = params.toString()
  try {
    const res = await fetchWithSession(
      `/api/activities/unseen-counts${qs ? `?${qs}` : ''}`,
    )
    if (!res.ok) return { collectives: [], total: 0, as_of_sequence: 0 }
    return (await res.json()) as UnseenCountsResponse
  } catch {
    return { collectives: [], total: 0, as_of_sequence: 0 }
  }
})

export const getRecentActivities = cache(async (
  limit: number,
  collectiveId?: string,
): Promise<ActivityListResponse> => {
  const params = new URLSearchParams({
    limit: String(limit),
    recent_moments: 'true',
  })
  if (collectiveId) params.set('collective_id', collectiveId)
  try {
    const res = await fetchWithSession(`/api/activities?${params.toString()}`)
    if (!res.ok) return { activities: [], next_before: null }
    return (await res.json()) as ActivityListResponse
  } catch {
    return { activities: [], next_before: null }
  }
})


// ---------------------------------------------------------------------------
// Direct messages
//
// These return a ``FetchOutcome`` rather than swallowing failures into an
// empty list or a null, which is the convention above. That convention hid
// a real outage: the messages endpoints answered 500 for every member for
// three weeks and the pages rendered a tidy empty inbox throughout. New
// surfaces should prefer this shape; see ``lib/fetchOutcome``.
// ---------------------------------------------------------------------------

/** Read a JSON endpoint, keeping "empty", "missing" and "broken" apart. */
async function loadJson<T>(path: string): Promise<FetchOutcome<T>> {
  let res: Response
  try {
    res = await fetchWithSession(path)
  } catch (err) {
    // Never completed — no status exists, so this can only be a failure.
    return buildOutcome<T>({
      status: null,
      message: err instanceof Error ? err.message : null,
    })
  }

  if (classifyStatus(res.status) !== 'ok') {
    return buildOutcome<T>({
      status: res.status,
      message: await extractApiErrorFromResponse(res),
    })
  }

  try {
    return buildOutcome<T>({ status: res.status, data: (await res.json()) as T })
  } catch {
    // A 2xx we cannot parse is broken, not empty.
    return buildOutcome<T>({ status: res.status })
  }
}

export const getSpaceMessageThreads = cache(async (
  slug: string,
): Promise<FetchOutcome<MessageThreadSummary[]>> =>
  loadJson<MessageThreadSummary[]>(`/api/spaces/${slug}/messages`))

export const getSpaceMessageThread = cache(async (
  slug: string,
  threadId: string,
): Promise<FetchOutcome<MessageThreadDetail>> =>
  loadJson<MessageThreadDetail>(`/api/spaces/${slug}/messages/${threadId}`))

/** The signed-in member's private conversations, newest activity first. */
export const getPeerThreads = cache(async () => {
  const res = await fetchWithSession('/api/messages')
  if (!res.ok) return []
  return res.json()
})

/** One private conversation. Null when it is not the caller's — the API
 *  answers 404 for somebody else's thread and for one that does not
 *  exist, so this cannot distinguish them either. */
export const getPeerThread = cache(async (threadId: string) => {
  const res = await fetchWithSession(`/api/messages/${encodeURIComponent(threadId)}`)
  if (!res.ok) return null
  return res.json()
})

// ---------------------------------------------------------------------------
// Offerings (B6 / B7)
// ---------------------------------------------------------------------------
//
// Same shape as the Pathway helpers above: ``cache``-wrapped, session
// cookie forwarded, a null/empty fallback rather than a throw so a page
// renders its own empty state instead of a 500. Every one of these
// returns nothing while the feature flag is off — the backend answers
// 404 — which is what keeps the Creator Studio pages inert in
// production without the frontend needing its own copy of the flag.

export const getCreatorOfferings = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/creator/spaces/${slug}/offerings`)
  if (!res.ok) return []
  return res.json()
})

export const getCreatorOffering = cache(async (slug: string, offeringSlug: string) => {
  const res = await fetchWithSession(
    `/api/creator/spaces/${slug}/offerings/${offeringSlug}`,
  )
  if (!res.ok) return null
  return res.json()
})

export const getCreatorOfferingReadiness = cache(async (
  slug: string, offeringSlug: string,
) => {
  const res = await fetchWithSession(
    `/api/creator/spaces/${slug}/offerings/${offeringSlug}/readiness`,
  )
  if (!res.ok) return null
  return res.json()
})

export const getCreatorOfferingFiles = cache(async (
  slug: string, offeringSlug: string,
) => {
  const res = await fetchWithSession(
    `/api/creator/spaces/${slug}/offerings/${offeringSlug}/files`,
  )
  if (!res.ok) return null
  return res.json()
})

export const getCreatorOfferingAboutBlocks = cache(async (
  slug: string, offeringSlug: string,
) => {
  const res = await fetchWithSession(
    `/api/creator/spaces/${slug}/offerings/${offeringSlug}/about-blocks`,
  )
  if (!res.ok) return []
  return res.json()
})

/** The five curated default covers. Platform-wide, so no Collective. */
export const getOfferingCovers = cache(async () => {
  const res = await fetchWithSession('/api/creator/offering-covers')
  if (!res.ok) return []
  return res.json()
})

/** The member detail page — and the creator's Preview target. */
export const getMemberOffering = cache(async (
  slug: string, offeringSlug: string,
) => {
  const res = await fetchWithSession(`/api/spaces/${slug}/offerings/${offeringSlug}`)
  if (!res.ok) return null
  return res.json()
})

/**
 * A Collective's published Offerings catalogue.
 *
 * Answers for anonymous visitors, so there is no session to require —
 * ``fetchWithSession`` forwards the cookie when there is one and the
 * backend decides what each caller sees.
 *
 * Returns ``null`` rather than an empty list when the request fails, so
 * the page can tell "no Offerings yet" apart from "this area is closed"
 * (feature off, or a Collective the viewer cannot see → 404).
 */
export const getMemberOfferings = cache(async (slug: string) => {
  const res = await fetchWithSession(`/api/spaces/${slug}/offerings`)
  if (!res.ok) return null
  return res.json()
})

/** Your Collection — everything this member has acquired, anywhere. */
export const getYourCollection = cache(async () => {
  const res = await fetchWithSession('/api/me/collection')
  if (!res.ok) return null
  return res.json()
})
