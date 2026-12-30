import { notFound } from 'next/navigation'
import { publicJoinCta } from '@/lib/publicJoinCta'
import MarkdownBody from '@/components/ui/MarkdownBody'
import Link from 'next/link'
import {
  getSpace,
  getSpaceGatheringSeriesDetail,
  getSpaceGatheringSeriesAboutBlocks,
  getSpaceGatheringSeriesPaymentOptions,
  getMe,
} from '@/lib/serverApi'
import { requireArea } from '@/lib/areaAccess'
import { resolveMediaUrl } from '@/lib/api'
import type { CollectivePaletteMeta } from '@/lib/collectivePalette'
import { AboutBlockRenderer } from '@/components/spaces/AboutBlockRenderer'
import SeriesSchedule from './SeriesSchedule'
import RegularSessions from './RegularSessions'
import AccessPending from './AccessPending'
import { SidebarWaysToJoin, SidebarYourAccess } from './SeriesSidebar'
import PurchaseConfirmation from '@/components/commerce/PurchaseConfirmation'
import { PlanRecoveryBanner } from '@/components/commerce/PlanRecoveryBanner'
import type { PathwayAboutBlock } from '@/types/platform'
import { formatCalendarDate } from '@/lib/dateTime'

/**
 * Member Gathering Series page (M1).
 *
 * Composes:
 *   * Hero — cover image + title + date range.
 *   * About — rich block content (falls back to the short
 *     description when no blocks are authored yet).
 *   * Your access / Ways to join — one branch based on whether
 *     the current viewer holds an active Series pass.
 *   * Gatherings in this Series — upcoming first, past
 *     collapsed at the bottom.
 *
 * Every data shape comes from the member-scoped endpoints in
 * ``backend/app/spaces/_series_member_routes.py``.
 */

interface Props {
  params: Promise<{ slug: string; 'series-slug': string }>
  /** ``?checkout=success`` is what a member arrives with after buying a
   *  term pass — this page is the purchase return destination (see
   *  ``returnBase`` in ``SeriesSidebar``). It is the moment "Reserve
   *  your regular sessions" is most useful, so the card opens expanded
   *  rather than waiting to be found. */
  searchParams?: Promise<{ checkout?: string; session_id?: string }>
}

interface AccessSummary {
  has_access: boolean
  option_name: string | null
  valid_from: string | null
  valid_until: string | null
  gatherings_per_week: number | null
  gatherings_total: number | null
  gatherings_used: number | null
  gatherings_remaining: number | null
  used_this_week: number | null
}

interface SeriesGatheringSummary {
  id: string
  title: string
  starts_at: string
  ends_at: string | null
  location_type: string
  venue_name: string | null
  venue_locality: string | null
  attendance_format: string | null
  thumbnail_url: string | null
  booking_access_type: string
  capacity: number | null
  booked_count: number
  spots_remaining: number | null
  my_booking_status: string | null
  is_past: boolean
}

interface SeriesDetail {
  id: string
  slug: string
  title: string
  description: string | null
  cover_image_url: string | null
  starts_at: string
  ends_at: string | null
  total_gathering_count: number
  upcoming_gathering_count: number
  has_purchasable_options: boolean
  access: AccessSummary
  upcoming_gatherings: SeriesGatheringSummary[]
  past_gatherings: SeriesGatheringSummary[]
  member_plan_state?: import('@/types/platform').MemberPlanState | null
}

interface PaymentOptionScheduleOut {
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

interface PaymentOptionOut {
  id: string
  name: string
  description: string | null
  allowance_per_week: number | null
  allowance_total: number | null
  included_titles: string[]
  schedules: PaymentOptionScheduleOut[]
  viewer_holds_this_option: boolean
}

/** A Series' dates are CALENDAR days, stored ``…T00:00:00`` /
 *  ``…T23:59:59``. ``formatCalendarDate`` reads the day directly —
 *  running 23:59:59 through a timezone rolls the end into the next day. */
function formatDateRange(startsAt: string, endsAt: string | null): string {
  const start = formatCalendarDate(startsAt)
  if (!endsAt) return `Starts ${start} · Ongoing`
  return `${start} – ${formatCalendarDate(endsAt)}`
}

export default async function MemberGatheringSeriesPage({
  params, searchParams,
}: Props) {
  const { slug, 'series-slug': seriesSlug } = await params
  const _search = await searchParams
  const justPurchased = _search?.checkout === 'success'
  // Stage 3E.4 — present only when a purchase has just returned here.
  // ``PurchaseScheduleButton`` already appends it for every Payment
  // Option checkout, this page included, so nothing about the return
  // routing changed to make this work.
  const purchaseSessionId = _search?.session_id ?? null

  const [detail, aboutBlocks, options, space, me]: [
    SeriesDetail | null,
    PathwayAboutBlock[],
    PaymentOptionOut[],
    Awaited<ReturnType<typeof getSpace>>,
    Awaited<ReturnType<typeof getMe>>,
  ] = await Promise.all([
    getSpaceGatheringSeriesDetail(slug, seriesSlug),
    getSpaceGatheringSeriesAboutBlocks(slug, seriesSlug),
    getSpaceGatheringSeriesPaymentOptions(slug, seriesSlug),
    getSpace(slug),
    // Only to tell a signed-out visitor from a member. Fetched in the
    // same batch so it costs a slot, not a round trip.
    getMe(),
  ])


  // A child of the gatherings area — never more reachable than the
  // doorway it sits behind.
  requireArea(space, 'gatherings')
  if (!detail) notFound()

  // Signed out. Reachable whenever a creator has opened the
  // Gatherings area publicly, and until now that visitor was shown
  // purchase buttons that answer 401. ``isPaid`` asks about the
  // Series, never about the account.
  const seriesJoinCta = me
    ? null
    : publicJoinCta({
      kind: 'series',
      destination: `/spaces/${slug}/gathering-series/${seriesSlug}`,
      isPaid: detail.has_purchasable_options === true,
      restriction: space?.pricing_type === 'invite_only'
        ? 'invite_only'
        : space && space.is_public === false ? 'request_access' : null,
    })

  const collectivePalette: CollectivePaletteMeta | null = space?.colour_palette ?? null
  const coverUrl = resolveMediaUrl(detail.cover_image_url ?? undefined)
  const dateRange = formatDateRange(detail.starts_at, detail.ends_at)
  const hasAccess = detail.access.has_access

  return (
    <div className="mx-auto w-full max-w-[1100px] px-5 py-6 md:px-8 md:py-10">
      {/* Back to Gatherings */}
      <div className="mb-4">
        <Link
          href={`/spaces/${slug}/events`}
          className="inline-flex items-center gap-1.5 text-[12px] font-medium text-slate-500 transition-colors hover:text-slate-700"
        >
          <span aria-hidden="true">←</span>
          <span>Back to Gatherings</span>
        </Link>
      </div>

      {/* Hero — full-width above the two-column split.
          Over-image text is *always* white with a heavy layered
          overlay so a pale-logo cover (EMBODY), a scenic photo, or a
          dark stock image all read the same. Hero typography is
          deliberately not palette-tinted — the image supplies the
          colour, the overlay + white typography supply readability. */}
      <header className="mb-6 overflow-hidden rounded-2xl border border-border bg-white">
        {coverUrl ? (
          <div className="relative h-48 w-full md:h-64">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={coverUrl} alt="" className="h-full w-full object-cover" />
            <div
              aria-hidden="true"
              className="absolute inset-0"
              style={{
                // 5-stop gradient: near-opaque black under the text
                // block, thick coverage across the middle to tame busy
                // artwork, still lets the top ~10% of the image
                // breathe. Tested visually on light logo art (EMBODY),
                // scenic art, warm rust art (The Grove), and dark art.
                background:
                  'linear-gradient(to top, rgba(0,0,0,0.86) 0%, rgba(0,0,0,0.70) 22%, rgba(0,0,0,0.50) 46%, rgba(0,0,0,0.32) 72%, rgba(0,0,0,0.20) 100%)',
              }}
            />
            <div
              className="absolute inset-x-0 bottom-0 p-5 md:p-6"
              // Belt-and-braces text shadow — protects the title on
              // extreme edge cases (very high-frequency imagery right
              // under the words).
              style={{ textShadow: '0 1px 14px rgba(0,0,0,0.65)' }}
            >
              <p className="text-[11px] font-semibold uppercase tracking-wider text-white/90">
                {dateRange}
              </p>
              {/* Colour is set inline, not with ``text-white``.
                  ``globals.css`` styles ``h1…h6`` outside any cascade
                  layer, and unlayered rules beat everything in
                  ``@layer utilities`` whatever their specificity — so
                  a Tailwind text-colour class on a heading is
                  silently discarded and the title renders navy on the
                  darkened photograph. The Gathering hero next door
                  has always set this inline, which is why it was
                  never affected. See ``headingColour.test.ts``. */}
              <h1
                className="mt-1 font-serif text-2xl leading-tight md:text-3xl"
                style={{ color: '#FFFFFF' }}
              >
                {detail.title}
              </h1>
            </div>
          </div>
        ) : (
          // No cover — plain card with neutral navy text. No palette
          // tint here either: the shell is Fresh Collective's, and
          // the palette rightly lives on the CTAs + sidebar below.
          <div className="p-6 md:p-8">
            <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              {dateRange}
            </p>
            <h1 className="mt-1 font-serif text-2xl leading-tight text-navy-900 md:text-3xl">
              {detail.title}
            </h1>
          </div>
        )}
      </header>

      {/*
        Two-column split (MF4).

        Source order — About · Sidebar · Schedule — is also the
        mobile order, so a member on a phone sees "how to join"
        before scrolling through the calendar. Grid placement
        promotes the sidebar to a sticky right rail on ≥lg while
        About + Schedule stack in the main column.
      */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_320px] lg:gap-8">
        {/* About — main column, row 1 */}
        <section className="lg:col-start-1 lg:row-start-1">
          {aboutBlocks.length > 0 ? (
            <div className="space-y-4">
              {aboutBlocks.map((b) => (
                <AboutBlockRenderer key={b.id} block={b} collectivePalette={collectivePalette} />
              ))}
            </div>
          ) : detail.description ? (
            <div className="rounded-2xl border border-border bg-white px-6 py-5">
              {/* Through the shared About renderer, so a formatted
                  summary displays and a plain-text one is unchanged. */}
              <MarkdownBody content={detail.description} />
            </div>
          ) : (
            <div className="rounded-2xl border border-dashed border-slate-200 bg-white px-6 py-8 text-center text-[13px] italic text-slate-500">
              No additional details have been provided for this Series.
            </div>
          )}
        </section>

        {/* Sidebar — sits between About and Schedule on mobile;
            sticky right-rail on desktop spanning both rows.

            FIP4B1 — the plan-recovery banner takes precedence over
            the standard ways-to-join CTA when the viewer already
            has a payment_problem/suspended plan for this Series
            (Rule D would refuse a duplicate purchase). For
            payment_problem, access is still live during grace so
            the access summary renders alongside the banner. */}
        <aside className="lg:col-start-2 lg:row-start-1 lg:row-end-3 lg:sticky lg:top-6 lg:self-start">
          {/* Stage 3E.4 — what the member actually bought, above the
              Series' own panels. A Series purchase can include
              Pathways, and until now this page could only speak for
              the Series. Temporary: it is here because a session id
              came back, and it goes when they close it. */}
          {purchaseSessionId && (
            <PurchaseConfirmation
              sessionId={purchaseSessionId}
              palette={collectivePalette}
            />
          )}
          {detail.member_plan_state && (
            <div className="mb-4">
              <PlanRecoveryBanner
                state={detail.member_plan_state}
                timezone={space?.timezone ?? null}
              />
            </div>
          )}
          {hasAccess ? (
            <>
              <SidebarYourAccess access={detail.access} palette={collectivePalette} />
              {/* Offered the moment access is confirmed — including on
                  the hop back from Stripe — and still here on every
                  later visit for anyone who skipped it. Renders nothing
                  when the Series has no remaining sessions to
                  reserve. */}
              <div className="mt-4">
                <RegularSessions
                  spaceSlug={slug}
                  seriesSlug={seriesSlug}
                  palette={collectivePalette}
                  justPurchased={justPurchased}
                  seriesEndsAt={detail.ends_at}
                />
              </div>
            </>
          ) : justPurchased ? (
            /* Paid, but the pass has not landed yet. The AccessPass is
               written by webhook-driven fulfilment, so the redirect
               back from Stripe can arrive first — and the weekly
               payment flow waits on its first payment event. Showing
               "Ways to join" here would offer to sell them the term
               they just bought, which reads as a failed payment and
               invites a second one. Waits instead, then refreshes. */
            <AccessPending
              spaceSlug={slug}
              seriesSlug={seriesSlug}
              palette={collectivePalette}
            />
          ) : detail.member_plan_state ? (
            /* Suspended member — banner already tells them what to
               do; do not add a fresh ways-to-join CTA. */
            null
          ) : (
            <SidebarWaysToJoin
              spaceSlug={slug}
              seriesSlug={seriesSlug}
              options={options}
              hasPurchasable={detail.has_purchasable_options}
              palette={collectivePalette}
              joinCta={seriesJoinCta}
              unverifiedEmail={
                me && !me.email_verified_at ? (me.email ?? '') : null
              }
              discountCodesEnabled={
                (space as { discount_codes_enabled?: boolean } | null)
                  ?.discount_codes_enabled === true
              }
            />
          )}
        </aside>

        {/* Schedule — main column, row 2 */}
        <div className="lg:col-start-1 lg:row-start-2">
          <SeriesSchedule
            spaceSlug={slug}
            upcoming={detail.upcoming_gatherings}
            past={detail.past_gatherings}
            memberHasSeriesAccess={hasAccess}
            palette={collectivePalette}
            timezone={space?.timezone ?? undefined}
          />
        </div>
      </div>
    </div>
  )
}

