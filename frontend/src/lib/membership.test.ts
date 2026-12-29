/**
 * Stage 5A.4a — membership recognition and money, as rules.
 *
 * Two defects the authenticated walkthrough found, pinned so they
 * cannot return:
 *
 *   1. A paying member was shown "Join collective", because
 *      membership was read from the privacy-filtered member
 *      *directory* rather than from the viewer's own memberships.
 *   2. One amount was written three ways — "$29/month", "$29 AUD /
 *      month" and "A$29.00" — the first of which tells a member the
 *      digits and leaves them guessing the currency.
 */

import { test, describe } from 'node:test'
import assert from 'node:assert/strict'

import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

import {
  formatDay, formatMoment, formatMoney, formatRecurring, isFormerMember,
  JOIN_LABEL, joinVerb, membershipPriceLine, offerPhrase, owesConversion,
  paidJoinAction, recognisesMembership, REJOIN_LABEL, rejoinLabel,
  subscribeRefusalMessage,
} from './membership.ts'
import type { MembershipState } from '../types/platform.ts'

const m = (slug: string) => ({ space_slug: slug })

describe('recognisesMembership', () => {
  test('a member is recognised when the directory is hidden', () => {
    // The defect exactly: show_member_directory=false means the
    // directory returns nothing, so directoryMatch is false.
    assert.equal(
      recognisesMembership({
        memberships: [m('life-in-full-colour')],
        slug: 'life-in-full-colour',
        directoryMatch: false,
      }),
      true,
    )
  })

  test('a member is recognised when the directory is visible', () => {
    assert.equal(
      recognisesMembership({
        memberships: [m('life-in-full-colour')],
        slug: 'life-in-full-colour',
        directoryMatch: true,
      }),
      true,
    )
  })

  test('the directory alone is still a yes', () => {
    // An owner predating auto-membership has no membership row but
    // does appear in the directory. Either source is sufficient.
    assert.equal(
      recognisesMembership({
        memberships: [],
        slug: 'life-in-full-colour',
        directoryMatch: true,
      }),
      true,
    )
  })

  test('a non-member is not recognised', () => {
    assert.equal(
      recognisesMembership({
        memberships: [m('somewhere-else')],
        slug: 'life-in-full-colour',
        directoryMatch: false,
      }),
      false,
    )
  })

  test('a signed-out visitor has no memberships and is not recognised', () => {
    assert.equal(
      recognisesMembership({ memberships: [], slug: 'anything' }),
      false,
    )
  })

  test('another Collective’s membership does not count', () => {
    assert.equal(
      recognisesMembership({
        memberships: [m('a'), m('b')],
        slug: 'c',
        directoryMatch: false,
      }),
      false,
    )
  })
})

function state(over: Partial<MembershipState> = {}): MembershipState {
  return {
    space: { id: 's', slug: 'c', name: 'C' },
    is_member: true,
    membership_status: 'active',
    is_owner: false,
    offer: {
      pricing_type: 'paid_monthly', amount_cents: 2900, currency: 'AUD',
      is_paid: true, subscribable: true,
    },
    transition: {
      effective_at: null, effective_on: null, has_passed: false,
      action_needed: false,
    },
    subscription: null,
    actions: {
      can_subscribe: true, subscribe_refusal: null,
      can_cancel_renewal: false, can_resume: false,
      can_update_payment_method: false, can_continue_checkout: false,
    },
    ...over,
  } as MembershipState
}

describe('owesConversion', () => {
  test('a member facing a transition who may subscribe owes one', () => {
    assert.equal(owesConversion(state({
      transition: { effective_at: '2027-01-01T00:00:00', effective_on: '2027-01-01', has_passed: false, action_needed: true },
    })), true)
  })

  test('nothing is owed when no transition is pending', () => {
    assert.equal(owesConversion(state()), false)
  })

  test('nothing is offered while the feature flag is off', () => {
    // can_subscribe is false when billing is disabled, so the action
    // must not appear — offering a door that refuses is worse than
    // offering none.
    assert.equal(owesConversion(state({
      transition: { effective_at: '2027-01-01T00:00:00', effective_on: '2027-01-01', has_passed: false, action_needed: true },
      actions: { ...state().actions, can_subscribe: false, subscribe_refusal: 'membership_billing_unavailable' },
    })), false)
  })

  test('an absent state owes nothing', () => {
    assert.equal(owesConversion(null), false)
  })
})

describe('formatMoney', () => {
  test('AUD names itself rather than using a bare dollar sign', () => {
    assert.equal(formatMoney(2900, 'AUD'), 'A$29')
  })

  test('whole dollars carry no decimals', () => {
    assert.equal(formatMoney(29000, 'AUD'), 'A$290')
  })

  test('an amount with cents shows both', () => {
    assert.equal(formatMoney(2950, 'AUD'), 'A$29.50')
  })

  test('USD is distinguished too, or the ambiguity just moves', () => {
    assert.equal(formatMoney(4900, 'USD'), 'US$49')
  })

  test('a non-dollar currency keeps its own symbol', () => {
    assert.equal(formatMoney(2900, 'GBP'), '£29')
  })

  test('NZD is not mistaken for AUD', () => {
    assert.equal(formatMoney(2900, 'NZD'), 'NZ$29')
  })

  test('a missing currency falls back to AUD rather than throwing', () => {
    assert.equal(formatMoney(2900, ''), 'A$29')
  })
})

describe('formatRecurring', () => {
  test('monthly', () => {
    assert.equal(formatRecurring(2900, 'AUD', 'month'), 'A$29/month')
  })

  test('annual', () => {
    assert.equal(formatRecurring(29000, 'AUD', 'year'), 'A$290/year')
  })

  test('one-time says once, never per-anything', () => {
    assert.equal(formatRecurring(19900, 'AUD', 'one_time'), 'A$199 once')
  })

  test('a multi-interval agreement pluralises', () => {
    assert.equal(formatRecurring(2900, 'AUD', 'month', 3), 'A$29/3 months')
  })
})

describe('offerPhrase', () => {
  test('quotes the Collective’s current list price', () => {
    assert.equal(offerPhrase(state()), 'A$29/month')
  })

  test('an annual offer is quoted per year', () => {
    assert.equal(offerPhrase(state({
      offer: { pricing_type: 'paid_annual', amount_cents: 29000, currency: 'AUD', is_paid: true, subscribable: true },
    })), 'A$290/year')
  })

  test('a one-off joining fee is quoted once', () => {
    assert.equal(offerPhrase(state({
      offer: { pricing_type: 'paid_one_time', amount_cents: 19900, currency: 'AUD', is_paid: true, subscribable: true },
    })), 'A$199 once')
  })

  test('a free Collective offers nothing to quote', () => {
    assert.equal(offerPhrase(state({
      offer: { pricing_type: 'free', amount_cents: null, currency: 'AUD', is_paid: false, subscribable: false },
    })), null)
  })
})

describe('an agreement is quoted on its own terms, not the list price', () => {
  test('a member who joined at A$29 still reads A$29 after a reprice', () => {
    // The agreement's frozen amount and the Collective's current
    // offer are different numbers and must stay that way.
    const s = state({
      offer: { pricing_type: 'paid_monthly', amount_cents: 3900, currency: 'AUD', is_paid: true, subscribable: true },
      subscription: {
        id: 'cm', status: 'active', amount_cents: 2900, currency: 'AUD',
        interval: 'month', interval_count: 1, is_one_time: false,
        current_period_end: null, cancel_at_period_end: false,
        renews_at: null, access_until: null, grace_expires_at: null,
        started_at: null, ended_at: null,
      },
    })
    assert.equal(
      formatRecurring(
        s.subscription!.amount_cents, s.subscription!.currency,
        s.subscription!.interval, s.subscription!.interval_count,
      ),
      'A$29/month',
    )
    assert.equal(offerPhrase(s), 'A$39/month')
  })
})

describe('subscribeRefusalMessage', () => {
  test('the flag being off is said plainly', () => {
    assert.match(
      subscribeRefusalMessage('membership_billing_unavailable') ?? '',
      /isn.t available yet/,
    )
  })

  test('no refusal is no message', () => {
    assert.equal(subscribeRefusalMessage(null), null)
  })

  test('joining eligibility is explained as a next step, not a dead end', () => {
    // The refusal a private paid Collective now returns. Paying is not
    // the remedy — that is the whole point — so the message has to name
    // what is, and say the fee still applies afterwards.
    const m = subscribeRefusalMessage('membership_join_not_permitted') ?? ''
    assert.match(m, /private/)
    assert.match(m, /Request access/)
    assert.match(m, /once you’re able to join/)
  })

  test('a frozen or full Collective says so plainly', () => {
    assert.match(
      subscribeRefusalMessage('membership_collective_unavailable') ?? '',
      /isn’t accepting new members/,
    )
    assert.match(
      subscribeRefusalMessage('membership_collective_full') ?? '',
      /member limit/,
    )
  })

  test('every backend refusal code has a sentence', () => {
    // An unmapped code falls through to a neutral line, which is safe
    // but tells the member nothing. These are the codes
    // ``collective_membership_eligibility`` can actually return.
    for (const code of [
      'membership_billing_unavailable', 'membership_not_paid',
      'already_subscribed', 'membership_own_collective',
      'membership_auto_managed', 'membership_payment_verifying',
      'membership_not_available_to_you', 'membership_join_not_permitted',
      'membership_collective_unavailable', 'membership_collective_full',
    ]) {
      assert.ok(subscribeRefusalMessage(code), `${code} has no message`)
    }
  })
})


// ===========================================================================
// Stage 5A.4b — the paid Collective CTA
// ===========================================================================

/**
 * The defect, pinned twice over.
 *
 * Production showed **"Join collective"** on a Collective charging
 * A$5.99/month. The control was the membership checkout all along —
 * the right action wearing the free one's words — and it was rendered
 * whether or not billing was switched on, so with the flag off it was
 * a door that refuses.
 */
function paid(over: Partial<MembershipState['actions']> = {},
              offer?: Partial<MembershipState['offer']>): MembershipState {
  return state({
    is_member: false,
    offer: {
      pricing_type: 'paid_monthly', amount_cents: 599, currency: 'AUD',
      is_paid: true, subscribable: true, ...offer,
    },
    actions: { ...state().actions, can_subscribe: true, ...over },
  } as Partial<MembershipState>)
}

describe('paidJoinAction — what the button says', () => {
  test('the reported case: the price is on the button, not "Join collective"', () => {
    const a = paidJoinAction(paid())
    assert.equal(a.kind, 'subscribe')
    assert.equal(a.kind === 'subscribe' && a.label, 'Subscribe — A$5.99/month')
    assert.notEqual(a.kind === 'subscribe' && a.label, 'Join collective')
  })

  test('annual membership says per year', () => {
    const a = paidJoinAction(paid({}, {
      pricing_type: 'paid_annual', amount_cents: 999,
    }))
    assert.equal(a.kind === 'subscribe' && a.label, 'Subscribe — A$9.99/year')
  })

  test('a one-time membership says once, never per-anything', () => {
    const a = paidJoinAction(paid({}, {
      pricing_type: 'paid_one_time', amount_cents: 799,
    }))
    // "Subscribe — A$7.99 once" is what production showed on 15 Dec,
    // and it contradicts itself in four words: Subscribe promises a
    // recurring relationship, once denies it. A one-time membership
    // creates no Stripe subscription, has no renewal and no period, so
    // the verb has to be Join.
    assert.equal(
      a.kind === 'subscribe' && a.label, 'Join Collective — A$7.99 once',
    )
  })

  test('Subscribe is reserved for the two recurring arrangements', () => {
    // The whole convention in one table. Free is not here because it
    // never reaches paidJoinAction — it gets JOIN_LABEL directly.
    const cases: Array<[string, number, string]> = [
      ['paid_monthly', 599, 'Subscribe — A$5.99/month'],
      ['paid_annual', 999, 'Subscribe — A$9.99/year'],
      ['paid_one_time', 799, 'Join Collective — A$7.99 once'],
    ]
    for (const [pricing_type, amount_cents, expected] of cases) {
      const a = paidJoinAction(paid({}, { pricing_type, amount_cents }))
      assert.equal(a.kind === 'subscribe' && a.label, expected, pricing_type)
    }
  })

  test('joinVerb says Subscribe only for a recurring commitment', () => {
    assert.equal(joinVerb('paid_monthly'), 'Subscribe')
    assert.equal(joinVerb('paid_annual'), 'Subscribe')
    assert.equal(joinVerb('paid_one_time'), 'Join Collective')
    assert.equal(joinVerb('free'), 'Join Collective')
    // An unknown or absent arrangement must not claim a subscription.
    assert.equal(joinVerb(undefined), 'Join Collective')
    assert.equal(joinVerb('something_new'), 'Join Collective')
  })

  test('the free label has one spelling', () => {
    // Three surfaces render it; a second spelling is how they drift.
    assert.equal(JOIN_LABEL, 'Join Collective')
  })

  test('an offer with no amount still offers a usable button', () => {
    const a = paidJoinAction(paid({}, { amount_cents: null, is_paid: false }))
    // Still a verb, still arrangement-appropriate: the default pricing
    // type in this fixture is monthly.
    assert.equal(a.kind === 'subscribe' && a.label, 'Subscribe')
  })

  test('the label never hard-codes an amount', () => {
    // A$5.99 is this test Collective's price, not the product's.
    const a = paidJoinAction(paid({}, { amount_cents: 12345 }))
    assert.equal(a.kind === 'subscribe' && a.label, 'Subscribe — A$123.45/month')
  })
})

describe('paidJoinAction — whether there is a button at all', () => {
  test('can_subscribe true is what opens the door', () => {
    assert.equal(paidJoinAction(paid({ can_subscribe: true })).kind, 'subscribe')
  })

  test('billing off offers no action, and says why', () => {
    const a = paidJoinAction(paid({
      can_subscribe: false, subscribe_refusal: 'membership_billing_unavailable',
    }))
    assert.equal(a.kind, 'unavailable')
    assert.match(a.kind === 'unavailable' ? a.message : '', /isn.t available yet/)
  })

  test('each refusal gets its own sentence rather than a button', () => {
    for (const [code, pattern] of [
      ['already_subscribed', /already have a membership/i],
      ['membership_own_collective', /your collective/i],
      ['membership_auto_managed', /managed by Fresh Collective/i],
      ['membership_not_available_to_you', /cannot be purchased/i],
    ] as const) {
      const a = paidJoinAction(paid({ can_subscribe: false, subscribe_refusal: code }))
      assert.equal(a.kind, 'unavailable', code)
      assert.match(a.kind === 'unavailable' ? a.message : '', pattern, code)
    }
  })

  test('a removed or banned member is refused without a code leaking why', () => {
    const a = paidJoinAction(paid({
      can_subscribe: false, subscribe_refusal: 'membership_not_eligible',
    }))
    assert.equal(a.kind, 'unavailable')
    assert.match(a.kind === 'unavailable' ? a.message : '', /isn.t available to you/i)
  })

  test('unknown eligibility is not a reason to offer checkout', () => {
    // The state fetch failed. Guessing "yes" is the failure this
    // function exists to stop.
    const a = paidJoinAction(null)
    assert.equal(a.kind, 'unavailable')
    assert.ok((a.kind === 'unavailable' ? a.message : '').length > 0)
  })

  test('can_subscribe is required to be exactly true', () => {
    for (const v of [undefined, null, 0, '', 'true'] as unknown[]) {
      const s = paid()
      ;(s.actions as Record<string, unknown>).can_subscribe = v
      assert.equal(paidJoinAction(s).kind, 'unavailable', String(v))
    }
  })
})

/**
 * Branch order in the CTA, asserted against the source.
 *
 * These are ordering guarantees no unit test of a pure function can
 * make, and getting them wrong is how a paid Collective would start
 * offering free membership. Matched on code rather than prose — a
 * comment mentioning "isPublic" must not satisfy them.
 */
describe('SpaceAboutCTA branch order', () => {
  const HERE = dirname(fileURLToPath(import.meta.url))
  const cta = readFileSync(
    join(HERE, '..', 'app', 'spaces', '[slug]', 'about', 'SpaceAboutCTA.tsx'),
    'utf8',
  )
  const at = (needle: string) => {
    const i = cta.indexOf(needle)
    assert.notEqual(i, -1, `not found in source: ${needle}`)
    return i
  }

  test('a purchase_required Collective is handled before paid pricing', () => {
    assert.ok(at("joinPolicy === 'purchase_required'") < at('isPaidPricingType(pricingType)'))
  })

  test('paid pricing is handled before the public free-join branch', () => {
    // If this inverts, a public paid Collective offers free joining.
    assert.ok(at('isPaidPricingType(pricingType)') < at('if (isPublic) {'))
  })

  test('the signed-out branch comes before paid pricing', () => {
    assert.ok(at('if (!isLoggedIn) {') < at('isPaidPricingType(pricingType)'))
  })

  test('an existing member is handled before any join door', () => {
    assert.ok(at('if (isMember) {') < at('isPaidPricingType(pricingType)'))
  })

  test('the paid branch asks paidJoinAction rather than deciding itself', () => {
    assert.match(cta, /const action = paidJoinAction\(membershipState\)/)
  })

  test('the free-join label is gone from the paid branch', () => {
    // The whole defect: SubscribeButton carrying the free door's words.
    assert.doesNotMatch(cta, /label="Join collective"/)
  })

  test('checkout still goes through SubscribeButton', () => {
    assert.match(cta, /<SubscribeButton\b/)
  })
})


// ===========================================================================
// Stage 5A.4b — one period, one date, everywhere
// ===========================================================================

/**
 * Production showed 20 December in Account Settings and 21 December in
 * the cancellation email, for the same Stripe period.
 *
 * Two causes, both here. Membership instants arrive UTC-naive
 * ("2026-12-20T14:00:00", no offset) because the columns are
 * `DateTime(timezone=False)`, and `new Date()` reads a bare string like
 * that as *local* time. And nothing passed a timezone, so the browser's
 * own was used — a different answer for every reader.
 */
const MELBOURNE = 'Australia/Melbourne'
const PERTH = 'Australia/Perth'
//: 14:00 UTC on the 20th — already 01:00 on the 21st in Melbourne.
const CROSSES_MIDNIGHT = '2026-12-20T14:00:00'

describe('formatDay — payment dates', () => {
  test('a naive instant is read as UTC, not as browser-local', () => {
    // The bug: without the Z this parsed as 14:00 local and rendered
    // the 20th wherever the reader happened to be.
    assert.equal(formatDay(CROSSES_MIDNIGHT, MELBOURNE), '21 December 2026')
  })

  test('an instant that already carries a zone is unchanged', () => {
    assert.equal(
      formatDay('2026-12-20T14:00:00Z', MELBOURNE), '21 December 2026',
    )
  })

  test('the Collective’s timezone decides, not the reader’s', () => {
    // Same instant, two Collectives, two correct answers.
    assert.equal(formatDay(CROSSES_MIDNIGHT, MELBOURNE), '21 December 2026')
    assert.equal(formatDay(CROSSES_MIDNIGHT, PERTH), '20 December 2026')
  })

  test('daylight saving is applied, not assumed', () => {
    // 1 July is AEST (+10); 1 January is AEDT (+11). A fixed offset
    // would get one of these wrong.
    assert.equal(formatDay('2026-06-30T14:30:00', MELBOURNE), '1 July 2026')
    assert.equal(formatDay('2026-12-31T13:30:00', MELBOURNE), '1 January 2027')
  })

  test('an unknown timezone renders a date rather than throwing', () => {
    // Intl raises RangeError on a bad timeZone. A date that cannot be
    // displayed must not take the page with it.
    assert.ok(formatDay(CROSSES_MIDNIGHT, 'Not/AZone'))
    assert.ok(formatDay(CROSSES_MIDNIGHT, ''))
  })

  test('nothing in, nothing out', () => {
    assert.equal(formatDay(null, MELBOURNE), null)
    assert.equal(formatDay('not a date', MELBOURNE), null)
  })
})

describe('formatMoment — when access actually stops', () => {
  test('carries the time, because the date alone overpromises', () => {
    // "until 21 December" tells someone whose access ends at 1:00 am
    // that they have the whole day. They have an hour of it.
    assert.equal(
      formatMoment(CROSSES_MIDNIGHT, MELBOURNE),
      '21 December 2026 at 1:00 am',
    )
  })

  test('agrees with the backend, to the minute', () => {
    // The backend renders '21 December 2026 at 1:00 am' for this exact
    // instant and timezone. Both surfaces must say the same thing.
    assert.equal(
      formatMoment(CROSSES_MIDNIGHT, MELBOURNE),
      '21 December 2026 at 1:00 am',
    )
  })

  test('no timezone abbreviation is shown', () => {
    const out = formatMoment(CROSSES_MIDNIGHT, MELBOURNE) ?? ''
    assert.doesNotMatch(out, /AEDT|AEST|GMT|UTC|\+1[01]/)
  })

  test('an afternoon moment reads as pm', () => {
    assert.match(formatMoment('2026-12-20T05:30:00', MELBOURNE) ?? '', /pm$/)
  })

  test('an unknown timezone still produces a moment', () => {
    assert.ok(formatMoment(CROSSES_MIDNIGHT, 'Not/AZone'))
  })

  test('nothing in, nothing out', () => {
    assert.equal(formatMoment(null, MELBOURNE), null)
  })
})

describe('the two helpers answer the same question differently', () => {
  test('a payment date is a day; an expiry is a moment', () => {
    assert.equal(formatDay(CROSSES_MIDNIGHT, MELBOURNE), '21 December 2026')
    assert.equal(
      formatMoment(CROSSES_MIDNIGHT, MELBOURNE),
      '21 December 2026 at 1:00 am',
    )
  })
})

// ---------------------------------------------------------------------
// Stage 5A close-out — rejoining quotes today's price, never yesterday's
// ---------------------------------------------------------------------

/** An agreement, shaped like the API's. */
function agreement(over: Record<string, unknown> = {}) {
  return {
    id: 'a1', status: 'ended', amount_cents: 400, currency: 'AUD',
    interval: 'month', interval_count: 1, is_one_time: false,
    current_period_end: null, cancel_at_period_end: false,
    renews_at: null, access_until: null, grace_expires_at: null,
    started_at: null, ended_at: '2026-12-15T00:00:00',
    ...over,
  }
}

/** A former member of a Collective now charging A$5.99/month. */
function returning(over: Partial<MembershipState> = {}): MembershipState {
  return state({
    is_member: false,
    membership_status: 'removed',
    offer: {
      pricing_type: 'paid_monthly', amount_cents: 599, currency: 'AUD',
      is_paid: true, subscribable: true,
    },
    subscription: agreement() as MembershipState['subscription'],
    ...over,
  })
}

describe('rejoinLabel', () => {
  test('monthly membership names the price and the frequency', () => {
    assert.equal(rejoinLabel(returning()), 'Rejoin for A$5.99/month')
  })

  test('annual membership says year, not month', () => {
    assert.equal(
      rejoinLabel(returning({
        offer: {
          pricing_type: 'paid_annual', amount_cents: 5999, currency: 'AUD',
          is_paid: true, subscribable: true,
        },
      })),
      'Rejoin for A$59.99/year',
    )
  })

  test('a one-off joining fee is never offered as a subscription', () => {
    // "once" rather than a cadence, from the shared formatter — the
    // whole point of the one-time arrangement is that nothing renews.
    assert.equal(
      rejoinLabel(returning({
        offer: {
          pricing_type: 'paid_one_time', amount_cents: 4900, currency: 'AUD',
          is_paid: true, subscribable: true,
        },
      })),
      'Rejoin for A$49 once',
    )
  })

  test('the price quoted is the current one, not the old agreement', () => {
    // The defect this exists to stop: the member paid A$4/month, the
    // Collective now charges A$5.99, and the button must say A$5.99.
    const label = rejoinLabel(returning({
      subscription: agreement({ amount_cents: 400 }) as MembershipState['subscription'],
    }))
    assert.equal(label, 'Rejoin for A$5.99/month')
    assert.ok(!label.includes('4'), 'the old rate leaked into the label')
  })

  test('a Collective that is free today names no price', () => {
    // Free rejoining stays free. "Rejoin for A$0" would be worse than
    // saying nothing about money at all.
    assert.equal(
      rejoinLabel(returning({
        offer: {
          pricing_type: 'free', amount_cents: null, currency: 'AUD',
          is_paid: false, subscribable: false,
        },
      })),
      REJOIN_LABEL,
    )
  })

  test('a currency other than AUD is still said out loud', () => {
    assert.equal(
      rejoinLabel(returning({
        offer: {
          pricing_type: 'paid_monthly', amount_cents: 999, currency: 'USD',
          is_paid: true, subscribable: true,
        },
      })),
      'Rejoin for US$9.99/month',
    )
  })
})

describe('membershipPriceLine', () => {
  test('a live agreement shows what that member actually pays', () => {
    // A founding rate is real while it is running, and showing the
    // Collective's current price to somebody on an older one would be
    // the same defect pointing the other way.
    assert.equal(
      membershipPriceLine(returning({
        is_member: true, membership_status: 'active',
        subscription: agreement({
          status: 'active', amount_cents: 400,
        }) as MembershipState['subscription'],
      })),
      'A$4/month',
    )
  })

  test('an ended agreement shows the current offer instead', () => {
    assert.equal(membershipPriceLine(returning()), 'A$5.99/month')
  })

  test('a cancelled agreement is over too', () => {
    assert.equal(
      membershipPriceLine(returning({
        subscription: agreement({
          status: 'cancelled', amount_cents: 400,
        }) as MembershipState['subscription'],
      })),
      'A$5.99/month',
    )
  })

  test('a renewal already cancelled is still live until it runs out', () => {
    assert.equal(
      membershipPriceLine(returning({
        subscription: agreement({
          status: 'cancel_scheduled', amount_cents: 400,
        }) as MembershipState['subscription'],
      })),
      'A$4/month',
    )
  })

  test('no agreement and no price means no line', () => {
    assert.equal(
      membershipPriceLine(state({
        subscription: null,
        offer: {
          pricing_type: 'free', amount_cents: null, currency: 'AUD',
          is_paid: false, subscribable: false,
        },
      })),
      null,
    )
  })
})

describe('paidJoinAction offers rejoining to somebody who has left', () => {
  test('a former member is asked to rejoin, at the current price', () => {
    const action = paidJoinAction(returning())
    assert.equal(action.kind, 'subscribe')
    assert.equal(
      action.kind === 'subscribe' ? action.label : '',
      'Rejoin for A$5.99/month',
    )
  })

  test('a first-time joiner is not told they are rejoining', () => {
    const action = paidJoinAction(state({
      is_member: false, membership_status: null,
      offer: {
        pricing_type: 'paid_monthly', amount_cents: 599, currency: 'AUD',
        is_paid: true, subscribable: true,
      },
    }))
    assert.equal(
      action.kind === 'subscribe' ? action.label : '',
      'Subscribe — A$5.99/month',
    )
  })

  test('a paused member is not rejoining — they never left', () => {
    assert.equal(isFormerMember(state({
      is_member: false, membership_status: 'paused',
    })), false)
  })

  test('no button at all when the person may not come back', () => {
    // rejoin_blocked, a ban, an admin removal and an auto-role
    // restriction all arrive here as can_subscribe=false plus a
    // refusal code. The label must never be the thing that decides.
    const action = paidJoinAction(returning({
      actions: {
        ...state().actions,
        can_subscribe: false,
        subscribe_refusal: 'membership_not_available_to_you',
      },
    }))
    assert.equal(action.kind, 'unavailable')
  })

  test('a private Collective still asks for an invitation first', () => {
    const action = paidJoinAction(returning({
      actions: {
        ...state().actions,
        can_subscribe: false,
        subscribe_refusal: 'membership_join_not_permitted',
      },
    }))
    assert.equal(action.kind, 'unavailable')
    assert.ok(
      action.kind === 'unavailable'
        && action.message.includes('Request access'),
    )
  })
})
