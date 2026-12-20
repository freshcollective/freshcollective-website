'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'

import { apiUrl } from '@/lib/api'
import SubscribeButton from '@/components/membership/SubscribeButton'
import {
  JOIN_LABEL, ONE_TIME_INTERVAL, formatRecurring, joinVerb,
  subscribeRefusalMessage,
} from '@/lib/membership'
import type { JoiningOffer } from '@/types/platform'
import { collectivePath } from '@/lib/routes'

/**
 * The decision, and the one action that follows from it.
 *
 * Three outcomes, decided by the server rather than here:
 *
 *  * a fee applies and ``can_subscribe`` is true — checkout, through
 *    the same ``SubscribeButton`` every other paid door uses, so the
 *    price still comes from the server and never travels from the
 *    browser;
 *  * no fee applies — a plain join, because the creator made membership
 *    free while this person was approved and waiting. Without this they
 *    would sit approved and unadmitted forever: ``approve`` refuses a
 *    non-pending request and the join door used to refuse every private
 *    Collective;
 *  * refused — the refusal's own message, which already says what to do.
 *
 * The verb follows the arrangement, from the shared helper: "Subscribe"
 * is reserved for a recurring commitment, so a one-time membership is
 * never offered as a subscription.
 */
export default function JoinOfferClient({ offer }: { offer: JoiningOffer }) {
  const router = useRouter()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const { space, terms } = offer
  const tealBtn =
    'block w-full rounded-xl px-4 py-2.5 text-center text-[14px] font-semibold text-white transition-opacity hover:opacity-90'
  const tealStyle = {
    background:
      'linear-gradient(135deg, var(--fc-accent, #38A09E) 0%, var(--fc-accent-strong, #55B8B6) 100%)',
  }

  // The same formatter every other membership surface uses, so the
  // commitment travels with the price here too: "A$29/month" or
  // "A$7.99 once", never a bare amount beside a membership.
  const interval = terms.one_time
    ? ONE_TIME_INTERVAL
    : terms.pricing_type === 'paid_annual' ? 'year' : 'month'
  const offerPhrase =
    terms.amount_cents && terms.currency
      ? formatRecurring(terms.amount_cents, terms.currency, interval)
      : null

  async function joinFree() {
    setBusy(true)
    setError(null)
    try {
      const res = await fetch(apiUrl(`/api/spaces/${space.slug}/join`), {
        method: 'POST',
        credentials: 'include',
      })
      if (res.ok) {
        router.push(collectivePath(space.slug))
        return
      }
      const body = await res.json().catch(() => ({}))
      setError(
        typeof body.detail === 'string'
          ? body.detail
          : 'Could not join. Please try again.',
      )
    } catch {
      setError('Something went wrong. Please try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex flex-col gap-5">
      <header className="flex flex-col gap-2 text-center">
        <h1 className="text-[22px] font-semibold text-navy-900">
          {space.name}
        </h1>
        {space.tagline && (
          <p className="text-[14px] text-black">{space.tagline}</p>
        )}
        {space.creator_name && (
          <p className="text-[12px] text-slate-500">
            Hosted by {space.creator_name}
          </p>
        )}
      </header>

      <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-center text-[13px] text-black">
        {offer.eligibility === 'invitation'
          ? `You’ve been invited to join ${space.name}.`
          : `Your request to join ${space.name} was approved.`}
        {terms.fee_applies && offerPhrase && (
          <>
            {' '}
            Membership is{' '}
            <span className="font-semibold">{offerPhrase}</span>
            {terms.one_time ? ' — there’s no renewal.' : '.'}
          </>
        )}
        {!terms.fee_applies && ' There’s nothing to pay.'}
      </div>

      {terms.fee_applies ? (
        offer.can_subscribe ? (
          <SubscribeButton
            slug={space.slug}
            label={
              offerPhrase
                ? `${joinVerb(terms.pricing_type)} — ${offerPhrase}`
                : joinVerb(terms.pricing_type)
            }
            className={tealBtn}
            style={tealStyle}
            returnTo={`/spaces/${space.slug}/join`}
          />
        ) : (
          <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-2.5 text-center text-[13px] font-medium text-slate-500">
            {subscribeRefusalMessage(offer.subscribe_refusal)
              ?? 'Membership isn’t available to you right now.'}
          </div>
        )
      ) : (
        <div className="flex flex-col gap-2">
          <button
            onClick={joinFree}
            disabled={busy}
            className={tealBtn + ' disabled:opacity-60'}
            style={tealStyle}
          >
            {busy ? 'Joining…' : JOIN_LABEL}
          </button>
          {error && (
            <p className="text-center text-[12px] text-red-500">{error}</p>
          )}
        </div>
      )}
    </div>
  )
}
