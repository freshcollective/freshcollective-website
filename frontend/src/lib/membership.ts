/**
 * One place that knows how to talk about a Collective membership.
 *
 * Four surfaces describe the same agreement — the Collective's About
 * page, the post-Stripe return, Account Settings, and a lapsed
 * member's prompt to come back. They must not word the same facts
 * differently, and they must not each invent their own currency
 * formatting, so the phrasing and the maths live here.
 */

import type { MembershipState } from '@/types/platform'

/**
 * An amount as the member agreed to it, with the currency said out loud.
 *
 * The walkthrough found one amount written three ways — `$29/month`,
 * `$29 AUD / month` and (on Stripe's own page) `A$29.00`. The first is
 * the problem: at least five currencies use a bare `$`, so it tells a
 * member the digits and leaves them guessing the money.
 *
 * `en-US` with `currencyDisplay: 'symbol'` is what produces the
 * disambiguating forms — `A$29`, `NZ$29`, `£29`, `€29` — where the
 * `en-AU` locale collapses AUD, USD and NZD all to `$`. The locale is
 * a formatting choice, not a statement about the reader: it is picked
 * because it is the one that distinguishes the dollars.
 *
 * USD is the single case `en-US` still renders bare, naturally enough,
 * so it is named explicitly. Without that the ambiguity would simply
 * move: a Collective charging USD would show `$29` to a member who
 * has every reason to read it as Australian.
 *
 * Whole dollars carry no decimals, because `A$29/month` is what a
 * creator typed and `A$29.00/month` is not; an amount with cents
 * shows both.
 */
export function formatMoney(cents: number, currency: string): string {
  const amount = cents / 100
  const code = (currency || 'AUD').toUpperCase()
  const formatted = new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: code,
    currencyDisplay: 'symbol',
    minimumFractionDigits: Number.isInteger(amount) ? 0 : 2,
    maximumFractionDigits: 2,
  }).format(amount)
  return code === 'USD' ? formatted.replace('$', 'US$') : formatted
}

/**
 * "A$29/month", "A$290/year", or "A$199 paid once".
 *
 * The commitment travels with the price deliberately. A bare "A$199"
 * beside a membership reads as a subscription to anyone who has seen
 * one, and the whole point of the one-time arrangement is that it is
 * not.
 */
export function formatRecurring(
  cents: number, currency: string, interval: string, intervalCount = 1,
): string {
  const money = formatMoney(cents, currency)
  if (interval === ONE_TIME_INTERVAL) return `${money} once`
  const every = intervalCount > 1 ? `${intervalCount} ${interval}s` : interval
  return `${money}/${every}`
}

/** Matches the backend's ``ONE_TIME_INTERVAL``. */
export const ONE_TIME_INTERVAL = 'one_time'

/** A date a person can read, in their own locale's long form. */
/**
 * A stored instant, as a `Date`.
 *
 * Membership timestamps arrive UTC-naive — "2026-12-20T14:00:00", no
 * offset — because the columns are `DateTime(timezone=False)`.
 * `new Date()` reads a bare string like that as **local** time, so a
 * browser in Melbourne turned 14:00 UTC into 14:00 local and showed
 * the 20th while the email, correctly, said the 21st. That split is
 * the one production produced.
 */
function parseInstant(iso: string | null | undefined): Date | null {
  if (!iso) return null
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(iso)
  const d = new Date(hasZone ? iso : `${iso}Z`)
  return Number.isNaN(d.getTime()) ? null : d
}

/**
 * A membership date, in the Collective's timezone.
 *
 * `timeZone` comes from the Collective — there is no per-member one —
 * and is the same reference the emails use, so the two surfaces agree.
 * An unknown or malformed zone falls back to rendering without one
 * rather than throwing: `Intl` raises `RangeError` on a bad timeZone,
 * and a date that cannot be displayed must not take the page with it.
 *
 * Use for **payment** dates. For the moment access stops, use
 * {@link formatMoment} — a bare date promises a whole day that a
 * period ending at 1:00 am does not give.
 */
export function formatDay(
  iso: string | null, timeZone?: string | null,
): string | null {
  const d = parseInstant(iso)
  if (!d) return null
  const opts: Intl.DateTimeFormatOptions = {
    day: 'numeric', month: 'long', year: 'numeric',
  }
  if (timeZone) {
    try {
      return d.toLocaleDateString('en-AU', { ...opts, timeZone })
    } catch {
      // Unknown zone — fall through to the zone-less rendering.
    }
  }
  return d.toLocaleDateString('en-AU', opts)
}

/**
 * The moment access ends — date and time, in the Collective's zone.
 *
 * "until 21 December" tells somebody whose period ends at 1:00 am that
 * they have the whole of the 21st. They have an hour of it. No
 * timezone abbreviation: "AEDT" means little to most readers and the
 * time is already rendered where the Collective is.
 */
export function formatMoment(
  iso: string | null, timeZone?: string | null,
): string | null {
  const d = parseInstant(iso)
  if (!d) return null
  const dayOpts: Intl.DateTimeFormatOptions = {
    day: 'numeric', month: 'long', year: 'numeric',
  }
  const timeOpts: Intl.DateTimeFormatOptions = {
    hour: 'numeric', minute: '2-digit', hour12: true,
  }
  const render = (zone?: string) => {
    const z = zone ? { timeZone: zone } : {}
    const day = d.toLocaleDateString('en-AU', { ...dayOpts, ...z })
    const time = d
      .toLocaleTimeString('en-AU', { ...timeOpts, ...z })
      .replace(/\s*([ap])\.?m\.?$/i, (_m, p) => ` ${p.toLowerCase()}m`)
    return `${day} at ${time}`
  }
  if (timeZone) {
    try {
      return render(timeZone)
    } catch {
      // Unknown zone — fall through.
    }
  }
  return render()
}

/**
 * What the member is being offered, if anything, in one phrase.
 *
 * Null when there is nothing to offer — which is a complete answer
 * and the reason a caller should render nothing rather than an empty
 * price.
 */
export function offerPhrase(state: MembershipState): string | null {
  const { offer } = state
  if (!offer.is_paid || !offer.amount_cents) return null
  if (offer.pricing_type === 'paid_one_time') {
    return formatRecurring(
      offer.amount_cents, offer.currency, ONE_TIME_INTERVAL,
    )
  }
  const interval = offer.pricing_type === 'paid_annual' ? 'year' : 'month'
  return formatRecurring(offer.amount_cents, offer.currency, interval)
}

/**
 * Is this agreement still running, or is it over?
 *
 * The distinction decides whose price a surface may quote. While an
 * agreement is live the member pays **its** amount, and that is the
 * honest figure to show them. Once it has ended, that amount is
 * history: coming back is a new agreement at whatever the Collective
 * charges today, which is the rule the 26 December production
 * walkthrough established and the one a stale price would quietly
 * break.
 */
export function agreementIsLive(
  status: string | null | undefined,
): boolean {
  return status === 'pending' || status === 'active'
    || status === 'past_due' || status === 'cancel_scheduled'
}

/**
 * The price to show beside a Collective in the member's own list.
 *
 * Their agreement's amount while it is live; the Collective's current
 * offer once it is over. Null when neither applies — a free
 * Collective has no price to show, and showing "A$0" instead of
 * nothing would invent one.
 */
export function membershipPriceLine(state: MembershipState): string | null {
  const sub = state.subscription
  if (sub && agreementIsLive(sub.status)) {
    return formatRecurring(
      sub.amount_cents, sub.currency, sub.interval, sub.interval_count,
    )
  }
  return offerPhrase(state)
}

/**
 * What the button says to somebody coming back.
 *
 * "Rejoin Collective" alone sent a returning member to Stripe to find
 * out what it now costs. The previous reasoning was that the price is
 * "decided at checkout, not by this label" — true of where the amount
 * is *authoritative*, and the wrong conclusion about what to tell
 * somebody before they press it.
 *
 * The figure is always the Collective's **current** offer. A former
 * member's own agreement is not consulted, because it is exactly the
 * number that must not reappear: a A$4 founding rate from a year ago
 * is not what rejoining costs.
 *
 * Returns the bare verb when membership is free today — there is no
 * price to name, and "Rejoin for A$0" would be a worse answer than
 * "Rejoin Collective". Free rejoining stays free.
 */
export const REJOIN_LABEL = 'Rejoin Collective'

export function rejoinLabel(state: MembershipState): string {
  const phrase = offerPhrase(state)
  return phrase ? `Rejoin for ${phrase}` : REJOIN_LABEL
}

/**
 * Why a member cannot subscribe, said in words rather than a code.
 *
 * Only the refusals a member can actually encounter and do something
 * about are translated. Anything else falls through to a neutral
 * sentence rather than leaking a backend code into the page.
 */
export function subscribeRefusalMessage(code: string | null): string | null {
  switch (code) {
    case null:
      return null
    case 'membership_billing_unavailable':
      return 'Paid membership isn’t available yet.'
    case 'membership_not_paid':
      return 'This collective doesn’t charge for membership.'
    case 'already_subscribed':
      return 'You already have a membership subscription here.'
    case 'membership_own_collective':
      return 'This is your collective — your membership of it never lapses.'
    case 'membership_auto_managed':
      return 'Membership of this collective is managed by Fresh Collective.'
    case 'membership_payment_verifying':
      return 'Your payment is being confirmed — please don’t pay again. '
        + 'Your membership will start as soon as it clears.'
    case 'membership_not_available_to_you':
      return 'Membership of this collective cannot be purchased right now. '
        + 'Please contact the collective’s creator.'
    // Joining eligibility, which paying does not satisfy. Said as a
    // next step rather than a dead end: the way in is an invitation or
    // an approval, and the fee still applies once they have one.
    case 'membership_join_not_permitted':
      return 'This collective is private. Request access from its creator — '
        + 'membership can be purchased once you’re able to join.'
    case 'membership_collective_unavailable':
      return 'This collective isn’t accepting new members at the moment.'
    case 'membership_collective_full':
      return 'This collective has reached its member limit. Please contact '
        + 'its creator.'
    default:
      return 'Membership isn’t available to you right now.'
  }
}


/**
 * Does the signed-in viewer belong to this Collective?
 *
 * The rule, as a function, because getting it wrong is what shipped
 * "Join collective" to a paying member for six months.
 *
 * The viewer's **own memberships** are the authority. The member
 * *directory* is not, and must never be: it is privacy-filtered and
 * returns nothing for learners whenever `show_member_directory` is
 * off, which is the default — so a member of a private-directory
 * Collective looked like a stranger to their own Collective.
 *
 * The directory is still consulted as a second yes, never as a no.
 * It reports creators and moderators faithfully, and an owner who
 * predates auto-membership can appear there without a membership
 * row. Either source saying "yes" is enough; only both staying
 * silent means not a member.
 */
export function recognisesMembership(options: {
  memberships: { space_slug: string }[]
  slug: string
  directoryMatch?: boolean
}): boolean {
  const { memberships, slug, directoryMatch = false } = options
  return memberships.some((m) => m.space_slug === slug) || directoryMatch
}

/**
 * Does this member still owe a subscription to keep their access?
 *
 * True only when all three hold: a transition is pending for them,
 * they may actually subscribe, and there is therefore something to
 * act on. False while the feature flag is off, because
 * `can_subscribe` is false then — an action that cannot be completed
 * should not be offered.
 */
export function owesConversion(state: MembershipState | null): boolean {
  if (!state) return false
  return state.transition.action_needed && state.actions.can_subscribe
}


/**
 * What a signed-in non-member should be offered on a paid Collective.
 *
 * Two faults this replaces, both found in production on 18 November.
 *
 * The button was labelled **"Join collective"** while actually being
 * the membership checkout — the right action wearing the words of the
 * free one. A member on a Collective charging A$5.99/month was invited
 * to "join" and would have been taken to Stripe.
 *
 * And it was rendered unconditionally, so with billing switched off it
 * was a door that refuses: the checkout answers
 * ``membership_billing_unavailable`` and the button reports it only
 * after being pressed. ``owesConversion`` already refuses to offer an
 * action that cannot complete; this is the same rule applied to the
 * other side of the same page.
 *
 * ``can_subscribe`` is the authority and is asked for strictly, which
 * also decides the cases that have no opinion of their own: a banned
 * or removed member, an auto-managed Collective, somebody already
 * subscribed. Each arrives here as ``false`` plus a refusal code, and
 * each gets the sentence that belongs to it rather than a button.
 *
 * A **null** state — the fetch failed, so eligibility is unknown —
 * deliberately reads as "not yet". Offering checkout on a guess is the
 * failure this function exists to stop, and the quiet notice is the
 * honest answer when the page cannot say.
 */
export type PaidJoinAction =
  | { kind: 'subscribe'; label: string }
  | { kind: 'unavailable'; message: string }

/** The label for joining a free Collective. One spelling, one place. */
export const JOIN_LABEL = 'Join Collective'

/**
 * "Subscribe" or "Join Collective", decided by the arrangement.
 *
 * ``Subscribe`` is reserved for a recurring commitment, because that
 * is what the word means to the person reading it. A one-time
 * membership is a purchase, not a subscription — it creates no Stripe
 * subscription, has no renewal to cancel and no period to run out — so
 * offering it as "Subscribe — A$7.99 once" promised a relationship the
 * product does not have, and contradicted itself in four words.
 *
 * Creator billing keeps ``Subscription`` throughout: those genuinely
 * are recurring, and this function is not reached from them.
 */
export function joinVerb(pricingType: string | null | undefined): string {
  return pricingType === 'paid_monthly' || pricingType === 'paid_annual'
    ? 'Subscribe'
    : JOIN_LABEL
}

/**
 * Has this person been a member of this Collective and left?
 *
 * ``removed`` is the one terminal value ``SpaceMembershipStatus``
 * has, and it covers every way out — leaving, being removed, an
 * auto-role lapsing. ``paused`` is deliberately not included: a
 * paused member is still a member and is not rejoining anything.
 */
export function isFormerMember(state: MembershipState | null): boolean {
  return state?.membership_status === 'removed' && !state.is_member
}

export function paidJoinAction(state: MembershipState | null): PaidJoinAction {
  if (state?.actions.can_subscribe === true) {
    // The price belongs on the button. ``offerPhrase`` reads the
    // Collective's own offer, so monthly, annual and one-time each say
    // what they are — and nothing here knows an amount.
    //
    // Somebody who has been here before gets "Rejoin for …" instead:
    // the action is different and so is the word for it, but the price
    // is the same current one, never the rate they used to pay.
    if (isFormerMember(state)) {
      return { kind: 'subscribe', label: rejoinLabel(state) }
    }
    const phrase = offerPhrase(state)
    const verb = joinVerb(state.offer.pricing_type)
    return {
      kind: 'subscribe',
      label: phrase ? `${verb} — ${phrase}` : verb,
    }
  }
  return {
    kind: 'unavailable',
    message:
      subscribeRefusalMessage(state?.actions.subscribe_refusal ?? null)
      ?? 'Membership isn’t available right now.',
  }
}
