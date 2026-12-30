import {
  getMe,
  getMyMemberships,
  getMyMembershipState,
  getMySpaceAccess,
  getPublicCollectiveAbout,
  getSpace,
  getSpaceEvents,
  getSpaceMembers,
} from '@/lib/serverApi'
import { publicAboutAsSpace } from '@/lib/publicCollectiveAbout'
import { resolveMediaUrl } from '@/lib/api'
import {
  formatAccessFallbackCopy,
  formatCollectiveAccessLabel,
  formatCollectivePricingSummary,
  formatPaidSeparatelyCopy,
  isPaidPricingType,
} from '@/lib/pricing'
import {
  additionalPaidTitles,
  buildJoiningAccessSummary,
  listPhrase,
} from '@/lib/joiningAccessSummary'
import { formatGatheringDate } from '@/lib/dateTime'
import { recognisesMembership } from '@/lib/membership'
import { notFound } from 'next/navigation'
import Link from 'next/link'
import Avatar from '@/components/ui/Avatar'
import type {
  EventSummary, MemberProfile, MembershipState, SpaceMembership,
  SpaceResponse, UserProfile,
} from '@/types/platform'
import SpaceAboutCTA from './SpaceAboutCTA'
import MarkdownBody from '@/components/ui/MarkdownBody'
import type { Metadata } from 'next'
import { collectiveMetadata } from '@/lib/collectiveSeo'
import { exploreIslandLabel, islandHref } from '@/lib/islandPage'

interface Props {
  params: Promise<{ slug: string }>
}

/**
 * A Collective's own SEO identity, from what its creator already wrote.
 *
 * This page rather than the layout: ``/spaces/[slug]`` redirects a
 * non-member here, so this is where a shared link and a crawler both
 * land. The layout wraps member-only areas whose metadata differs.
 *
 * ``getSpace`` is the privacy boundary and it is already in place —
 * ``GET /api/spaces/{slug}`` returns 401 to an anonymous caller for a
 * non-public Collective and 404 for a non-active one. Crawlers are
 * anonymous, so a restricted Collective yields ``null`` here and gets
 * the generic fallback: its name never reaches the markup.
 */
export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { slug } = await params
  let space = (await getSpace(slug)) as SpaceResponse | null
  if (!space) {
    // A Collective that is discoverable and private inside — World
    // Builders — has a public introduction, and that page is MEANT to
    // be indexed: a prospective creator should be able to find it from
    // a search engine. Resolved from the allowlisted public payload,
    // so the markup carries only what that payload carries.
    //
    // The endpoint answers 404 for every other private Collective, so
    // the protection below is unchanged for them: a crawler is
    // anonymous, gets null, and the Collective's name never reaches
    // the markup.
    const about = await getPublicCollectiveAbout(slug)
    space = about ? publicAboutAsSpace(about) : null
  }
  if (!space) {
    // Unreachable, private or draft — all the same answer, and none of
    // them name anything.
    return {
      title: 'Collective · Fresh Collective',
      robots: { index: false, follow: false },
    }
  }
  return collectiveMetadata(
    {
      name: space.name,
      tagline: space.tagline,
      description: space.description,
      isPublic: space.is_public,
      location: space.location as { hero_artwork_url?: string | null } | null,
    },
    slug,
  )
}

export default async function SpaceAboutPage({ params }: Props) {
  const { slug } = await params

  const [privateSpace, members, me, events] = await Promise.all([
    getSpace(slug) as Promise<SpaceResponse | null>,
    getSpaceMembers(slug) as Promise<MemberProfile[]>,
    getMe() as Promise<UserProfile | null>,
    getSpaceEvents(slug) as Promise<EventSummary[]>,
  ])

  // A Collective that is discoverable on Explore and private inside.
  //
  // World Builders is the one today: its card is public so a
  // prospective creator can find it, and ``GET /api/spaces/{slug}``
  // answers 404 to them because ``visibility='private'`` is now
  // enforced. Without this fallback the card would lead to a 404 —
  // which is what it did before this release.
  //
  // The fallback is an explicitly allowlisted payload, NOT a relaxed
  // version of the private one: no guidance bodies, no Pathway list,
  // no joining options, no member counts. See
  // ``lib/publicCollectiveAbout`` and the server's
  // ``PublicCollectiveAbout``.
  // The page needs no flag for which payload it got. Everything
  // member-shaped is already absent from the public one, and the
  // visitor call to action is decided by ``SpaceAboutCTA`` from
  // ``autoGrantRole && !isMember`` — true for a public visitor on this
  // page, and already the branch that handled them.
  //
  // Deliberately NOT viewer-aware: this page is identical for every
  // caller so it stays cacheable and indexable, which is the point of
  // making it public. The per-viewer nuance — a lapsed creator being
  // sent to their account rather than to the creator pitch — lives on
  // the Explore card, where the viewer is already resolved.
  const publicAbout = privateSpace ? null : await getPublicCollectiveAbout(slug)
  const space: SpaceResponse | null =
    privateSpace ?? (publicAbout ? publicAboutAsSpace(publicAbout) : null)

  if (!space) notFound()

  // Authoritative aggregate counts come from the space detail endpoint.
  // The /api/spaces/{slug}/members list is privacy-filtered for
  // learner-role viewers (hides learners when show_member_directory=False),
  // so members.filter(...).length would silently render "0 members" in the
  // stats row and sidebar for every ordinary member. Identity-display uses
  // (spaceCreators, avatarMembers) may still be derived from the visible
  // list — those intentionally only show people the viewer is allowed to see.
  const learnerCount   = space.learner_count ?? 0
  const leaderCount    = space.leader_count ?? 0
  const memberCount    = learnerCount + leaderCount
  const pathwayCount   = space.pathways?.length ?? 0
  const gatheringCount = events.length
  // From the Space payload, not the member directory: the directory is
  // member-only, and "Led by …" is public attribution that a visitor
  // deciding whether to join should still see.
  const creatorName    = space.creator_name ?? null

  const currentUserMember = me ? members.find((m) => m.id === me.id) : null
  // Membership comes from the viewer's own memberships, never from the
  // directory above.
  //
  // The directory hides learners when ``show_member_directory`` is off
  // — the default — so ``members.find(...)`` answered "not a member"
  // for ordinary members, and a person already paying for this
  // Collective was shown "Join collective". The comment on the counts
  // a few lines up had already caught this for *numbers*; recognition
  // was reading from the same filtered list.
  //
  // ``getMyMemberships`` is the layout's own fetch, deduplicated by
  // ``cache()`` within a request, so this costs nothing extra. The
  // directory lookup is kept only for the viewer's *role*, which it
  // reports correctly: creators and moderators are never filtered out
  // of it.
  const myMemberships: SpaceMembership[] = me ? await getMyMemberships() : []
  const isSpaceMember     = recognisesMembership({
    memberships: myMemberships,
    slug,
    directoryMatch: !!currentUserMember,
  })
  const currentUserRole   = currentUserMember?.space_role ?? null
  const canManage         = currentUserRole === 'creator' || currentUserRole === 'moderator'

  // What this member may still have to do about paying. Only asked
  // where membership is actually priced — a free Collective has no
  // conversion to prompt, and this is an authenticated call on a page
  // most visitors reach signed out.
  const membershipState = (me && isPaidPricingType(space.pricing_type))
    ? await getMyMembershipState(slug)
    : null

  // Check if logged-in non-member has a pending access request or pending invite
  const myAccess = me && !isSpaceMember ? await getMySpaceAccess(slug) : null

  // Atlas v1.2 — the collective's assigned Location is the primary visual
  // identity. The right-hand sidebar uses the Location thumbnail (falling
  // back to the hero, then the legacy space cover, then a subtle gradient).
  // The main About card no longer repeats a hero banner — the layout-level
  // CollectiveIdentityHeader already establishes visual identity.
  const locationName = space.location?.name ?? null
  // Whether this card can offer the island page. True only on the
  // private payload: the public About shim has a Location name and
  // artwork but no story, atmosphere or palette, so the page it would
  // link to would be empty. See ``app/spaces/[slug]/island``.
  const canExploreIsland = privateSpace !== null
  const sidebarArtworkUrl = resolveMediaUrl(
    space.location?.thumbnail_artwork_url
      ?? space.location?.hero_artwork_url
      ?? space.cover_image_url,
  )
  const logoUrl = resolveMediaUrl(space.logo_url ?? undefined)
  const avatarMembers = members.slice(0, 5)

  // Effective paid content = manual toggle OR auto-detected from paid pathways
  const effectiveHasPaidContent = space.has_paid_internal_content || space.derived_has_paid_internal_content

  // There is deliberately no local minimum-price derivation here.
  // ``space.min_paid_pathway_price_cents`` is the single source of
  // truth, derived by ``spaces/pathway_pricing.py`` and shared with the
  // Explore listing. This page used to compute its own from
  // ``pathway.price_cents``, which is the legacy column and stays stale
  // once a Pathway moves to ``pricing_mode='payment_options'`` — so it
  // advertised "Pathways from $5 AUD" for a Pathway whose published
  // Payment Option sells at $2. Both surfaces below read the backend
  // field: the quick-facts row via ``formatCollectivePricingSummary``
  // and the Access card via ``formatPaidSeparatelyCopy``.

  // A purchase-required Collective sells entry and content in one
  // transaction, so its Access card describes one purchase.
  const isPurchaseRequired = (space.join_policy ?? 'open') === 'purchase_required'
  const joiningOptions = space.joining_options ?? []
  const joiningSummary = isPurchaseRequired
    ? buildJoiningAccessSummary(space.name, joiningOptions)
    : null
  // "Paid separately" is honest only when something really is sold on
  // top of the joining purchase.
  const additionalPaid = isPurchaseRequired
    ? additionalPaidTitles(
        space.pathways
          .filter((p) => (p.access_type === 'one_time' || p.access_type === 'subscription')
            && p.status === 'active')
          .map((p) => p.title),
        joiningSummary?.includedTitles ?? [],
      )
    : []

  // Paid-separately copy — priority: creator summary > derived price > generic.
  // Reads the same backend-derived price as the quick-facts row above;
  // it used to build its own string from the local derivation and so
  // repeated the stale legacy price in a second place on the page.
  const paidSeparatelyCopy = formatPaidSeparatelyCopy(space)
  // Shown only when nothing paid is being described. Says what joining
  // costs and nothing about what is inside — the previous copy claimed
  // "all available content is included", which a Collective holding
  // configured-but-not-yet-checkoutable paid content contradicts.
  const accessFallbackCopy = formatAccessFallbackCopy(space)

  return (
    <div className="max-w-5xl">

      {/* ── Navy intro card ── */}
      <div
        className="mb-8 overflow-hidden rounded-2xl px-7 py-7"
        style={{
          background: '#071824',
          border: '1px solid rgba(66,199,198,0.10)',
          boxShadow: '0 4px 24px rgba(7,24,36,0.18), 0 1px 4px rgba(0,0,0,0.10)',
        }}
      >
        <div
          className="mb-3 h-[2px] w-8 rounded-full"
          style={{ background: 'linear-gradient(90deg, #55D7D2 0%, transparent 100%)' }}
        />
        <h1 className="mb-2 leading-snug">
          <span
            className="inline-block text-2xl font-semibold"
            style={{
              background: 'linear-gradient(90deg, #55D7D2 0%, #D9FFFD 50%, #FFFFFF 100%)',
              WebkitBackgroundClip: 'text',
              WebkitTextFillColor: 'transparent',
              backgroundClip: 'text',
            }}
          >
            About
          </span>
        </h1>
        <p className="text-[14px] leading-relaxed" style={{ color: '#FFFFFF' }}>
          Learn more about this collective, who it&apos;s for, and what you&apos;ll find inside.
        </p>
      </div>

      {/* ── Two-column layout ── */}
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_272px] lg:items-start">

        {/* ── Left: main content ── */}
        <div className="flex flex-col gap-6">

          {/* Main about card */}
          {/* TODO: Collective About content can be expanded into a richer creator-managed editor later. */}
          <div
            className="overflow-hidden rounded-2xl bg-white"
            style={{ border: '1px solid rgba(0,0,0,0.07)', boxShadow: '0 1px 4px rgba(0,0,0,0.04)' }}
          >
            {/* Atlas v1.2 — the old cover_image_url banner is intentionally
                omitted here. Collective visual identity is established by
                the CollectiveIdentityHeader at the layout level. */}
            <div className="px-7 py-7">
              <div className="mb-5 flex items-center gap-3">
                {logoUrl && (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={logoUrl}
                    alt=""
                    aria-hidden="true"
                    className="h-9 w-9 shrink-0 rounded-lg object-contain"
                    style={{
                      background: 'rgba(12,24,38,0.04)',
                      border: '1px solid rgba(12,24,38,0.08)',
                      padding: 3,
                    }}
                  />
                )}
                <div>
                  <h2 className="text-xl font-semibold text-navy-900">{space.name}</h2>
                  {space.tagline && (
                    <p className="mt-0.5 text-[13px] italic text-black" style={{ fontFamily: 'Georgia, serif' }}>
                      {space.tagline}
                    </p>
                  )}
                </div>
              </div>

              {/* Quick facts row */}
              <div className="mb-6 flex flex-wrap gap-x-5 gap-y-2.5">
                <span className="flex items-center gap-1.5 text-[13px] text-black">
                  <span>{space.is_public ? '🌐' : '🔒'}</span>
                  <span>{space.is_public ? 'Public' : 'Private'}</span>
                </span>
                {learnerCount > 0 && (
                  <span className="flex items-center gap-1.5 text-[13px] text-black">
                    <span>👥</span>
                    <span>{learnerCount} {learnerCount === 1 ? 'member' : 'members'}</span>
                  </span>
                )}
                {leaderCount > 0 && (
                  <span className="flex items-center gap-1.5 text-[13px] text-black">
                    <span>✦</span>
                    <span>{leaderCount} {leaderCount === 1 ? 'leader' : 'leaders'}</span>
                  </span>
                )}
                {pathwayCount > 0 && (
                  <span className="flex items-center gap-1.5 text-[13px] text-black">
                    <span>🧭</span>
                    <span>{pathwayCount} {pathwayCount === 1 ? 'pathway' : 'pathways'}</span>
                  </span>
                )}
                {gatheringCount > 0 && (
                  <span className="flex items-center gap-1.5 text-[13px] text-black">
                    <span>📅</span>
                    <span>{gatheringCount} upcoming {gatheringCount === 1 ? 'gathering' : 'gatherings'}</span>
                  </span>
                )}
                <span className="flex items-center gap-1.5 text-[13px] text-black">
                  <span>🏷️</span>
                  <span>{formatCollectivePricingSummary(space)}</span>
                </span>
                {creatorName && (
                  <span className="flex items-center gap-1.5 text-[13px] text-black">
                    <span>✨</span>
                    <span>Led by {creatorName}</span>
                  </span>
                )}
              </div>

              <div className="mb-6 h-px" style={{ background: 'rgba(0,0,0,0.06)' }} />

              {/* About content — prefers about_content, falls back to description */}
              {(space.about_content ?? space.description) ? (
                <MarkdownBody content={(space.about_content ?? space.description)!} />
              ) : (
                <p className="text-[14px] text-black">
                  This collective doesn&apos;t have an About description yet.
                </p>
              )}
            </div>
          </div>

          {/* Upcoming public sessions — shown to non-members when events are publicly visible.
              Suppressed for auto-managed collectives (World Builders) so the About page reads
              as an information card, not an invitation. */}
          {!isSpaceMember && !space.auto_grant_role && events.length > 0 && (
            <div
              className="overflow-hidden rounded-2xl bg-white"
              style={{ border: '1px solid rgba(0,0,0,0.07)', boxShadow: '0 1px 4px rgba(0,0,0,0.04)' }}
            >
              <div className="border-b border-border px-6 py-4">
                <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-black">
                  Upcoming sessions
                </p>
              </div>
              <div className="divide-y divide-border">
                {events.slice(0, 3).map((event) => {
                  const { day, month, time } = formatGatheringDate(event.starts_at, space.timezone)
                  return (
                    <div key={event.id} className="flex items-center gap-4 px-6 py-4">
                      <div className="shrink-0 text-center">
                        <div className="text-xl font-bold leading-none text-navy-900">{day}</div>
                        <div
                          className="text-[10px] font-semibold uppercase tracking-wide"
                          style={{ color: 'var(--fc-accent, #0d9488)' }}
                        >{month}</div>
                      </div>
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-[14px] font-medium text-navy-900">{event.title}</p>
                        <p className="text-[12px] text-black">{time}</p>
                      </div>
                    </div>
                  )
                })}
              </div>
              <div className="border-t border-border px-6 py-4">
                <p className="text-[13px] text-black">
                  Join to book your spot in these sessions.{' '}
                </p>
              </div>
            </div>
          )}

        </div>

        {/* ── Right: summary card (sticky) ── */}
        <div className="lg:sticky lg:top-6">
          <div
            className="overflow-hidden rounded-2xl bg-white"
            style={{ border: '1px solid rgba(0,0,0,0.07)', boxShadow: '0 1px 4px rgba(0,0,0,0.04)' }}
          >
            {/* Atlas v1.2 — sidebar leads with the Location artwork so the
                compact card reads as an identity card for the collective:
                Location thumbnail → hero → legacy cover → subtle gradient. */}
            {sidebarArtworkUrl ? (
              <div className="relative h-32 w-full overflow-hidden">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={sidebarArtworkUrl} alt="" aria-hidden="true" className="h-full w-full object-cover" />
              </div>
            ) : (
              <div
                className="h-16 w-full"
                style={{
                  background: 'linear-gradient(135deg, #071824 0%, #073B3A 55%, #0F5E5C 100%)',
                }}
              />
            )}

            <div className="p-5">
              <div className="mb-3 flex items-center gap-2.5">
                {logoUrl && (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={logoUrl}
                    alt=""
                    aria-hidden="true"
                    className="h-7 w-7 shrink-0 rounded-md object-contain"
                    style={{
                      background: 'rgba(12,24,38,0.04)',
                      border: '1px solid rgba(12,24,38,0.08)',
                      padding: 2,
                    }}
                  />
                )}
                <div className="min-w-0">
                  <h3 className="truncate text-[15px] font-semibold text-navy-900">{space.name}</h3>
                  {locationName && (
                    <p
                      className="text-[11px] italic"
                      style={{ color: 'rgba(12,24,38,0.55)', fontFamily: 'Georgia, serif' }}
                    >
                      {locationName}
                    </p>
                  )}
                </div>
              </div>

              {/* The island, as a door.
                  Only offered when the island page will actually open:
                  this card also renders from the public About shim,
                  which carries a Location name and artwork but no
                  story, atmosphere or palette — there would be nothing
                  to show. ``canExploreIsland`` is that condition.

                  A plain link rather than making the whole card
                  clickable: the card already contains links and
                  avatars, and nesting interactive elements inside an
                  anchor is invalid markup and unreachable by
                  keyboard. */}
              {canExploreIsland && locationName && (
                <Link
                  href={islandHref(slug)}
                  className="mb-4 inline-flex items-center gap-1 text-[12.5px] font-semibold text-teal-700 underline-offset-2 transition-colors hover:text-teal-800 hover:underline focus-visible:underline"
                >
                  {exploreIslandLabel(locationName)}
                  <span aria-hidden="true">&rarr;</span>
                </Link>
              )}
              {space.tagline && (
                <p className="mb-4 text-[13px] leading-relaxed text-black">{space.tagline}</p>
              )}

              {/* Stats */}
              {(memberCount > 0 || pathwayCount > 0 || gatheringCount > 0) && (
                <div className="mb-4 flex gap-5">
                  {learnerCount > 0 && (
                    <div>
                      <p className="text-[20px] font-semibold text-navy-900">{learnerCount}</p>
                      <p className="text-[11px] text-black">{learnerCount === 1 ? 'member' : 'members'}</p>
                    </div>
                  )}
                  {leaderCount > 0 && (
                    <div>
                      <p className="text-[20px] font-semibold text-navy-900">{leaderCount}</p>
                      <p className="text-[11px] text-black">{leaderCount === 1 ? 'leader' : 'leaders'}</p>
                    </div>
                  )}
                  {pathwayCount > 0 && (
                    <div>
                      <p className="text-[20px] font-semibold text-navy-900">{pathwayCount}</p>
                      <p className="text-[11px] text-black">{pathwayCount === 1 ? 'pathway' : 'pathways'}</p>
                    </div>
                  )}
                  {gatheringCount > 0 && (
                    <div>
                      <p className="text-[20px] font-semibold text-navy-900">{gatheringCount}</p>
                      <p className="text-[11px] text-black">upcoming</p>
                    </div>
                  )}
                </div>
              )}

              {/* Member avatar stack */}
              {avatarMembers.length > 0 && (
                <div className="mb-5 flex items-center">
                  <div className="flex -space-x-2">
                    {avatarMembers.map((m) => (
                      <div key={m.id} className="rounded-full ring-2 ring-white">
                        <Avatar name={m.display_name} avatarUrl={m.avatar_url} size="sm" />
                      </div>
                    ))}
                  </div>
                  {memberCount > 5 && (
                    <span className="ml-2 text-[12px] text-black">+{memberCount - 5} more</span>
                  )}
                </div>
              )}

              {/* Pricing */}
              <div className="mb-4 rounded-xl border border-slate-100 bg-slate-50 px-4 py-3">
                <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-black">Access</p>
                <p className="text-[15px] font-semibold text-navy-900">{formatCollectiveAccessLabel(space)}</p>

                {isPurchaseRequired ? (
                  /* A joining purchase is one purchase. Describing it
                     as "included / paid separately" — the shape of a
                     free Collective with paid content inside — told
                     visitors they had to pay twice. What the purchase
                     grants is derived from the nominated options' own
                     grant rows, so the page cannot claim one thing
                     while fulfilment does another. */
                  <div className="mt-2 space-y-1.5">
                    <div>
                      <p className="text-[10px] font-semibold uppercase tracking-wide text-black">
                        Your purchase includes
                      </p>
                      <p className="text-[12px] text-black">
                        {joiningSummary?.sentence
                          ?? `Your purchase brings you into ${space.name}.`}
                      </p>
                      {joiningSummary?.allowanceNote && (
                        <p className="mt-1 text-[12px] text-black">
                          {joiningSummary.allowanceNote}
                        </p>
                      )}
                      {/* Creator copy for what comes with membership
                          itself — community, updates, resources. Kept
                          beneath the derived list as support, never as
                          the authority on what was bought. */}
                      {space.included_access_summary?.trim() && (
                        <p className="mt-1 text-[12px] text-black">
                          {space.included_access_summary.trim()}
                        </p>
                      )}
                    </div>
                    {/* Only when something genuinely is sold on top. */}
                    {additionalPaid.length > 0 && (
                      <div>
                        <p className="text-[10px] font-semibold uppercase tracking-wide text-black">
                          Also available separately
                        </p>
                        <p className="text-[12px] text-black">
                          {listPhrase(additionalPaid)}
                        </p>
                      </div>
                    )}
                  </div>
                ) : effectiveHasPaidContent ? (
                  <div className="mt-2 space-y-1.5">
                    <div>
                      <p className="text-[10px] font-semibold uppercase tracking-wide text-black">Included</p>
                      <p className="text-[12px] text-black">
                        {space.included_access_summary?.trim() || 'Available community content'}
                      </p>
                    </div>
                    <div>
                      <p className="text-[10px] font-semibold uppercase tracking-wide text-black">Paid separately</p>
                      <p className="text-[12px] text-black">{paidSeparatelyCopy}</p>
                    </div>
                  </div>
                ) : accessFallbackCopy ? (
                  <p className="mt-1 text-[12px] text-black">{accessFallbackCopy}</p>
                ) : null}
              </div>

              <div className="mb-4 h-px" style={{ background: 'rgba(0,0,0,0.06)' }} />

              {/* CTAs */}
              <SpaceAboutCTA
                slug={slug}
                isPublic={space.is_public}
                isMember={isSpaceMember}
                membershipState={membershipState as MembershipState | null}
                viewerEmail={me?.email ?? null}
                emailVerified={!me || !!me.email_verified_at}
                isLoggedIn={!!me}
                hasPendingRequest={myAccess?.has_pending_request ?? false}
                hasPendingInvite={myAccess?.has_pending_invite ?? false}
                canManage={canManage}
                pricingType={space.pricing_type}
                autoGrantRole={space.auto_grant_role ?? null}
                joinPolicy={space.join_policy ?? 'open'}
                joiningOptions={space.joining_options ?? []}
                discountCodesEnabled={space.discount_codes_enabled === true}
                palette={space.colour_palette ?? null}
              />
            </div>
          </div>
        </div>

      </div>
    </div>
  )
}
