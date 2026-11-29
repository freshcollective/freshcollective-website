import Link from 'next/link'
import PathwayCover from '@/components/ui/PathwayCover'
import {
  isPathwayLocked,
  cardAccessBadge,
  formatPathwayPrice,
} from '@/lib/pathwayAccess'
import type { PathwaySummary } from '@/types/platform'
import { openLabel, unitCountLabel } from '@/lib/pathwayTerminology'

interface PathwayCardProps {
  pathway: PathwaySummary
  spaceSlug: string
  isAuthenticated?: boolean
}

const LockIcon = () => (
  <svg className="h-3.5 w-3.5 text-slate-500" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2.5} aria-hidden="true">
    <path strokeLinecap="round" strokeLinejoin="round" d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z" />
  </svg>
)

export default function PathwayCard({ pathway, spaceSlug, isAuthenticated = true }: PathwayCardProps) {
  const isComingSoon = pathway.status === 'coming_soon'
  // Locked only if paid AND the user does not already have access
  const locked = !isComingSoon && isPathwayLocked(pathway.access_type) && !pathway.user_has_access
  const overviewHref = `/spaces/${spaceSlug}/pathways/${pathway.slug}`
  const aboutHref = `/spaces/${spaceSlug}/pathways/${pathway.slug}/about`

  const badge = cardAccessBadge(pathway.access_type, pathway.user_has_access)
  const isIncludedWithOffer = pathway.access_type === 'included_with_offer'
  const offerLabel = isIncludedWithOffer && locked && pathway.unlock_offer_names?.length
    ? `Included with ${pathway.unlock_offer_names[0]}`
    : null
  // Stage 2B — the card must not advertise a price nobody may pay.
  //
  // Gate shut: unchanged, ``pricing_mode`` decides. Gate open: the
  // backend decides, because a stored ``price_cents`` outlives the
  // offer behind it — Stage 2A made preserving a price the default,
  // so "an amount is set" stopped meaning "it is for sale".
  const simultaneousPurchasing = pathway.multiple_purchase_options_enabled === true
  const directAvailable = simultaneousPurchasing
    ? pathway.direct_purchase_available === true
    : pathway.pricing_mode !== 'payment_options'
  const priceLabel = locked && !isIncludedWithOffer
    ? (directAvailable
        ? formatPathwayPrice(pathway.price_cents, pathway.currency, pathway.billing_interval)
        : 'Payment options')
    : null
  // "5 sections" for a Knowledge Guide, "5 steps" for a Guided
  // Experience. Derived from ``pathway_type``, never from the title.
  const stepLabel = unitCountLabel(pathway, pathway.step_count)

  const baseClass = 'group flex flex-col overflow-hidden rounded-2xl border border-border bg-white'
  const hoverClass = 'shadow-sm transition-all hover:-translate-y-1 hover:shadow-lg hover:border-[color:var(--fc-accent-line,rgba(56,160,158,0.20))]'
  const cardClass = `${baseClass} ${isComingSoon ? 'opacity-75' : hoverClass}`

  const descriptionEl = pathway.description ? (
    <p className="mb-4 flex-1 text-[13px] leading-relaxed text-black line-clamp-2">
      {pathway.description}
    </p>
  ) : <div className="flex-1" />

  // ── Coming soon: non-interactive card ──
  if (isComingSoon) {
    return (
      <div className={cardClass}>
        <PathwayCover slug={pathway.slug} title={pathway.title} coverImageUrl={pathway.cover_image_url} isComingSoon />
        <div className="flex flex-1 flex-col p-4">
          {descriptionEl}
          <div className="flex items-center gap-2 border-t border-border pt-3">
            <span
              className="rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
              style={{ background: 'rgba(148,163,184,0.12)', color: '#64748B' }}
            >
              Coming soon
            </span>
            {stepLabel && (
              <span className="text-[11px] text-black">{stepLabel}</span>
            )}
          </div>
        </div>
      </div>
    )
  }

  // ── Locked: entire card links to About page (mini sales page) ──
  if (locked) {
    return (
      <Link href={aboutHref} className={cardClass}>
        <div className="relative">
          <PathwayCover slug={pathway.slug} title={pathway.title} coverImageUrl={pathway.cover_image_url} isComingSoon={false} />
          <div
            className="absolute right-3 top-3 flex h-7 w-7 items-center justify-center rounded-full shadow-sm"
            style={{ background: 'rgba(255,255,255,0.92)' }}
          >
            <LockIcon />
          </div>
        </div>
        <div className="flex flex-1 flex-col p-4">
          {descriptionEl}
          <div className="flex items-center justify-between border-t border-border pt-3">
            <div className="flex w-full items-center justify-between gap-3">
              <div className="flex items-center gap-2">
                {offerLabel && (
                  <span
                    className="shrink-0 rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
                    style={{
                      background: 'var(--fc-accent-soft, rgba(56,160,158,0.10))',
                      color: 'var(--fc-accent, #0f766e)',
                    }}
                  >
                    {offerLabel}
                  </span>
                )}
                {priceLabel && (
                  <span
                    className="shrink-0 rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
                    style={{ background: 'rgba(214,177,63,0.12)', color: '#7A5A00' }}
                  >
                    {priceLabel}
                  </span>
                )}
                {stepLabel && (
                  <span className="text-[11px] text-black">{stepLabel}</span>
                )}
              </div>
              <div className="ml-auto text-right">
                <span
                  className="block text-[13px] font-semibold transition-opacity group-hover:opacity-80"
                  style={{ color: 'var(--fc-accent, #0f766e)' }}
                >
                  Learn more →
                </span>
                {!isIncludedWithOffer && (
                  <span className="block text-[10px] text-black mt-0.5">
                    Secure checkout via Stripe
                  </span>
                )}
              </div>
            </div>
          </div>
        </div>
      </Link>
    )
  }

  // An anonymous visitor on a members-included Pathway.
  //
  // This used to send the whole card *and* its action to ``/login``,
  // labelled "Join to begin", and suppress the About link entirely —
  // so ``access_type: 'included'`` was the only type with no way to
  // read its own About page. Life in Full Colour's *Know Yourself* was
  // a dead end to every signed-out visitor, while *Trust Yourself*
  // (``one_time``) correctly opened its About page, because
  // ``isPathwayLocked`` covers the paid types and not this one.
  //
  // A Pathway's card is only rendered to someone the server has already
  // decided may discover it — ``visibility`` governs that now, and a
  // members-only Pathway never reaches this component for a
  // non-member. So reaching here means the About page is theirs to
  // read, and the honest action is "Learn more", with the join or
  // purchase decision taken on the About page itself.
  const isIncluded = pathway.access_type === 'included' || pathway.access_type === 'included_with_offer'
  const anonIncluded = !isAuthenticated && isIncluded

  // ── Accessible: stretched link for click-anywhere + secondary About link ──
  // The absolute <Link> covers the card (z-0); card content sits in z-10 layer.
  // Secondary links (About, Begin) are siblings of the stretched link — valid HTML.
  return (
    <div className={`${cardClass} relative`}>
      <Link
        href={anonIncluded ? aboutHref : overviewHref}
        className="absolute inset-0 z-0 rounded-2xl"
        tabIndex={-1}
        aria-hidden="true"
      />

      <div className="relative z-10">
        <PathwayCover slug={pathway.slug} title={pathway.title} coverImageUrl={pathway.cover_image_url} isComingSoon={false} />
      </div>

      <div className="relative z-10 flex flex-1 flex-col p-4">
        {descriptionEl}
        <div className="flex items-center justify-between border-t border-border pt-3">
          <div className="flex w-full items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              {badge && (
                <span
                  className="shrink-0 rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
                  style={
                    badge.variant === 'free'
                      ? { background: 'rgba(16,185,129,0.10)', color: '#065F46' }
                      : badge.variant === 'included'
                      ? {
                          background: 'var(--fc-accent-soft, rgba(56,160,158,0.10))',
                          color: 'var(--fc-accent, #0f766e)',
                        }
                      : {
                          background: 'var(--fc-accent-soft, rgba(56,160,158,0.12))',
                          color: 'var(--fc-accent, #0f766e)',
                        }
                  }
                >
                  {badge.label}
                </span>
              )}
              {stepLabel && (
                <span className="text-[11px] text-black">{stepLabel}</span>
              )}
            </div>
            <div className="ml-auto flex items-center gap-2">
              {anonIncluded ? (
                // One action, and it opens the page that can explain
                // the Pathway and then offer the join. No second
                // "About" chip beside it: the whole card already goes
                // there, so two links to one destination would be
                // noise.
                <Link
                  href={aboutHref}
                  className="text-[13px] font-semibold transition-opacity group-hover:opacity-80"
                  style={{ color: 'var(--fc-accent, #0f766e)' }}
                >
                  Learn more →
                </Link>
              ) : (
                <>
                  <Link
                    href={aboutHref}
                    className="rounded-full border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-black transition-colors hover:border-[color:var(--fc-accent-line,rgba(56,160,158,0.30))] hover:text-[color:var(--fc-accent,#0d9488)]"
                  >
                    About
                  </Link>
                  <Link
                    href={overviewHref}
                    className="text-[13px] font-semibold transition-opacity group-hover:opacity-80"
                    style={{ color: 'var(--fc-accent, #0f766e)' }}
                  >
                    {openLabel(pathway)} →
                  </Link>
                </>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
