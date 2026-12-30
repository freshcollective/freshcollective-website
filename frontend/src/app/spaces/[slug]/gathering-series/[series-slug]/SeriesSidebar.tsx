import Link from 'next/link'
import type { PublicJoinCta } from '@/lib/publicJoinCta'
import VerifyEmailBanner from '@/components/settings/VerifyEmailBanner'
import ScheduleChoice from '@/components/commerce/ScheduleChoice'
import {
  paletteHex,
  rgbaFromHex,
  type CollectivePaletteMeta,
} from '@/lib/collectivePalette'
import {
  scheduleKindLabel,
  scheduleShortDescription,
  scheduleTotalLine,
} from '@/lib/paymentPlan'

/**
 * Sidebar for the member Series page — either the member's
 * current access summary or a compact list of Ways to join.
 *
 * The full-width Payment Option cards on the previous pass were
 * far too dense for a 320px column; this file provides a
 * narrower single-column card design tuned for the sidebar.
 * Nothing here talks to the backend — data is hydrated by the
 * server page and passed in.
 */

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

export interface SidebarPaymentSchedule {
  id: string
  name: string
  schedule_type: string
  total_amount_cents: number
  installment_amount_cents: number | null
  installment_count: number | null
  interval: string | null
  currency: string
  /** Single source of truth from the backend — the sidebar must not
   *  re-encode checkout policy. When this is false the schedule is
   *  hidden from members even if it renders fine visually. */
  is_member_checkoutable: boolean
}

export interface SidebarPaymentOption {
  id: string
  name: string
  description: string | null
  allowance_per_week: number | null
  allowance_total: number | null
  included_titles: string[]
  schedules: SidebarPaymentSchedule[]
  viewer_holds_this_option: boolean
}

function formatShortDate(iso: string): string {
  return new Date(iso).toLocaleDateString('en-AU', {
    day: 'numeric', month: 'short', year: 'numeric',
  })
}

// ---------------------------------------------------------------------------
// Your access (member already holds a Series pass)
// ---------------------------------------------------------------------------

export function SidebarYourAccess({
  access, palette,
}: {
  access: AccessSummary
  palette: CollectivePaletteMeta | null
}) {
  const primary = paletteHex('primary', palette) ?? '#0f766e'
  const eyebrowColour = primary
  const borderColour = rgbaFromHex(primary, 0.24)
  const bgColour = rgbaFromHex(primary, 0.05)
  const validFromStr = access.valid_from ? formatShortDate(access.valid_from) : null
  const validUntilStr = access.valid_until ? formatShortDate(access.valid_until) : null
  const validity = validFromStr && validUntilStr
    ? `${validFromStr} – ${validUntilStr}`
    : validFromStr ? `From ${validFromStr}` : null

  return (
    <div
      className="rounded-2xl border px-5 py-5"
      style={{ borderColor: borderColour, background: bgColour }}
    >
      <p
        className="text-[10.5px] font-semibold uppercase tracking-[0.14em]"
        style={{ color: eyebrowColour }}
      >
        Your access
      </p>
      <p className="mt-1 font-serif text-lg text-navy-900">
        {access.option_name ?? 'Series access'}
      </p>
      {validity && <p className="mt-0.5 text-[12px] text-slate-600">{validity}</p>}

      {(access.gatherings_per_week != null || access.gatherings_total != null) && (
        <ul className="mt-4 space-y-2 text-[13px] text-navy-900">
          {access.gatherings_per_week != null && (
            <li className="flex items-baseline justify-between gap-3">
              <span className="text-slate-600">Each week</span>
              <span className="font-medium">
                {access.used_this_week != null
                  ? `${access.used_this_week} of ${access.gatherings_per_week}`
                  : `${access.gatherings_per_week}`}
              </span>
            </li>
          )}
          {access.gatherings_total != null && (
            <li className="flex items-baseline justify-between gap-3">
              <span className="text-slate-600">In total</span>
              <span className="font-medium">
                {access.gatherings_used != null
                  ? `${access.gatherings_used} of ${access.gatherings_total}`
                  : `${access.gatherings_total}`}
              </span>
            </li>
          )}
          {access.gatherings_remaining != null && (
            <li className="flex items-baseline justify-between gap-3">
              <span className="text-slate-600">Remaining</span>
              <span className="font-semibold" style={{ color: primary }}>
                {access.gatherings_remaining}
              </span>
            </li>
          )}
        </ul>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Ways to join (member doesn't hold a pass)
// ---------------------------------------------------------------------------

export function SidebarWaysToJoin({
  spaceSlug, seriesSlug, options, hasPurchasable, palette,
  discountCodesEnabled = false, joinCta = null, unverifiedEmail = null,
}: {
  spaceSlug: string
  seriesSlug: string
  options: SidebarPaymentOption[]
  hasPurchasable: boolean
  palette: CollectivePaletteMeta | null
  /** Set when the viewer is signed out. The purchase buttons below
   *  POST straight to checkout, which answers 401 for them — so they
   *  rendered a row of actions whose only outcome was "Checkout
   *  failed (401)". Account creation replaces them. */
  joinCta?: PublicJoinCta | null
  /** Signed in, email not yet verified. Every purchase below is
   *  behind ``get_verified_current_user``. */
  unverifiedEmail?: string | null
  /** Stage 4 — whether a discount code may be offered here. Resolved
   *  server-side; the default is off so an un-taught caller shows no
   *  code box rather than one the server refuses. */
  discountCodesEnabled?: boolean
}) {
  const primary = paletteHex('primary', palette) ?? '#0f766e'

  // Signed in but unverified — the same reasoning as signed out,
  // one step later: these buttons POST to checkout, which refuses
  // until the address is confirmed.
  if (unverifiedEmail) {
    return (
      <VerifyEmailBanner
        email={unverifiedEmail}
        context="page"
        variant="inline"
      />
    )
  }


  // Signed out: offer the account, not a checkout that will refuse.
  // Deliberately before every other branch — what this viewer needs
  // is the same whether the Series has one way in or five.
  if (joinCta) {
    return (
      <div className="rounded-2xl border border-slate-200 bg-white px-5 py-5">
        <p className="text-[13px] font-medium text-navy-900">Ways to join</p>
        <p className="mt-1 text-[12px] leading-relaxed text-slate-600">
          Create your free Fresh Collective account to see how to join this
          Series and book its Gatherings.
        </p>
        <a
          href={joinCta.primaryHref}
          className="mt-3 block w-full rounded-xl px-4 py-2.5 text-center text-[14px] font-semibold text-white transition-opacity hover:opacity-90"
          style={{ background: primary }}
        >
          {joinCta.primaryLabel}
        </a>
        <p className="mt-2 text-center text-[12.5px] text-slate-600">
          {joinCta.secondaryPrompt}{' '}
          <a
            href={joinCta.secondaryHref}
            className="font-medium underline underline-offset-2"
            style={{ color: primary }}
          >
            {joinCta.secondaryLabel}
          </a>
        </p>
      </div>
    )
  }
  // Only surface options that (a) the viewer doesn't already hold
  // and (b) have at least one member-checkoutable schedule. The
  // second filter mirrors ``CompactOptionCard``'s own guard so we
  // never render an empty <li>.
  const available = options.filter(
    (o) => !o.viewer_holds_this_option
      && o.schedules.some((s) => s.is_member_checkoutable),
  )
  const held = options.filter((o) => o.viewer_holds_this_option)

  if (!hasPurchasable && options.length === 0) {
    return (
      <div className="rounded-2xl border border-dashed border-slate-200 bg-white px-5 py-6 text-center">
        <p className="text-[13px] font-medium text-navy-900">Ways to join are coming soon.</p>
        <p className="mt-1 text-[12px] leading-relaxed text-slate-600">
          The Creator hasn&rsquo;t published a Payment Option for this Series yet.
        </p>
      </div>
    )
  }

  return (
    <div>
      <p
        className="mb-3 text-[10.5px] font-semibold uppercase tracking-[0.14em]"
        style={{ color: primary }}
      >
        Ways to join
      </p>

      <ul className="space-y-3">
        {available.map((o) => (
          <li key={o.id}>
            <CompactOptionCard
              spaceSlug={spaceSlug}
              seriesSlug={seriesSlug}
              option={o}
              palette={palette}
              discountCodesEnabled={discountCodesEnabled}
            />
          </li>
        ))}
      </ul>

      {held.length > 0 && (
        <div className="mt-4 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-[12px] leading-relaxed text-slate-600">
          You already hold: <strong>{held.map((o) => o.name).join(', ')}</strong>.
          Contact the Creator to change your plan.
        </div>
      )}
    </div>
  )
}

function CompactOptionCard({
  spaceSlug, seriesSlug, option, palette, discountCodesEnabled,
}: {
  spaceSlug: string
  seriesSlug: string
  option: SidebarPaymentOption
  palette: CollectivePaletteMeta | null
  discountCodesEnabled: boolean
}) {
  const primary = paletteHex('primary', palette) ?? '#0f766e'
  const primary_border = rgbaFromHex(primary, 0.14)
  const primary_soft = rgbaFromHex(primary, 0.06)

  // Only render schedules the backend flagged member-checkoutable.
  // Draft rows and recurring-instalment rows (deferred to the
  // Commerce milestone) never surface to members here. The card
  // shape is intentionally multi-schedule ready: when instalments
  // land, the same layout renders both "Pay in full" and
  // "$X/week × N" side by side without further refactor.
  const buyable = option.schedules.filter((s) => s.is_member_checkoutable)
  if (buyable.length === 0) return null

  const allowanceLine = [
    option.allowance_per_week != null ? `${option.allowance_per_week}/week` : null,
    option.allowance_total != null ? `${option.allowance_total} total` : null,
  ].filter(Boolean).join(' · ')

  // "Includes" — Series is always first (implicit); other titles
  // are usually a bundled Pathway or two. Keep to at most two
  // items so the card doesn't grow tall.
  const otherIncludes = option.included_titles.slice(1, 3)

  return (
    <div
      className="rounded-2xl border p-4"
      style={{ borderColor: primary_border, background: primary_soft }}
    >
      <h3 className="font-serif text-[16px] text-navy-900">{option.name}</h3>

      {allowanceLine && (
        <p className="mt-1 text-[12.5px] text-slate-600">{allowanceLine}</p>
      )}

      {otherIncludes.length > 0 && (
        <p className="mt-2 text-[12px] text-slate-600">
          <span className="text-slate-500">Also includes: </span>
          {otherIncludes.join(', ')}
        </p>
      )}

      <div className="mt-3 space-y-3">
        {buyable.map((s, i) => (
          <ScheduleChoice
            key={s.id}
            optionName={option.name}
            schedule={s}
            paymentOptionId={option.id}
            returnBase={`/spaces/${spaceSlug}/gathering-series/${seriesSlug}`}
            palette={palette}
            withDivider={i > 0}
            discountCodesEnabled={discountCodesEnabled}
          />
        ))}
      </div>
    </div>
  )
}

