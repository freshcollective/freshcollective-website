import { test, describe } from 'node:test'
import assert from 'node:assert/strict'

import {
  ARRANGEMENT_OPTIONS,
  arrangementBlurb,
  arrangementColumns,
  chargesMembershipFee,
  resolveArrangement,
  supportsTransition,
  usesJoiningDoors,
  type MembershipArrangement,
} from './membershipArrangement.ts'

/**
 * One question, one control.
 *
 * ``pricing_type`` and ``join_policy`` are two columns that each
 * answered half of "how does membership work", and Creator Studio
 * exposed them on two different tabs. A creator could answer twice.
 *
 * Tom's Test Collective held the mild version — free to join *and*
 * A$5.99/month — which reads as a contradiction and left an advertised
 * price with no checkout the member-facing page would offer. The severe
 * version was saveable too: purchase required *and* a monthly price,
 * which the membership checkout refuses outright, so the fee could
 * never be paid by anyone.
 *
 * These pin the mapping that makes both unreachable from the form. The
 * backend refuses them independently — see
 * ``backend/tests/test_collective_membership_arrangement.py`` — because
 * a surface that cannot express a bad state is not the same thing as a
 * rule.
 */

describe('reading what a Collective is actually running', () => {
  test('a free Collective is free', () => {
    assert.equal(
      resolveArrangement({ pricing_type: 'free', join_policy: 'open' }),
      'free',
    )
  })

  test('each paid pricing type is its own arrangement', () => {
    for (const t of ['paid_monthly', 'paid_annual', 'paid_one_time'] as const) {
      assert.equal(resolveArrangement({ pricing_type: t, join_policy: 'open' }), t)
    }
  })

  test('invite only and the retired type are preserved, not coerced', () => {
    // A Collective holding either must render its own state truthfully.
    // Resolving them to 'free' would convert them on the next save.
    assert.equal(
      resolveArrangement({ pricing_type: 'invite_only', join_policy: 'open' }),
      'invite_only',
    )
    assert.equal(
      resolveArrangement({ pricing_type: 'coming_soon', join_policy: 'open' }),
      'coming_soon',
    )
  })

  test('purchase-required is its own arrangement', () => {
    assert.equal(
      resolveArrangement({
        pricing_type: 'free', join_policy: 'purchase_required',
      }),
      'purchase_required',
    )
  })

  test('the old contradictory pair reads as what is actually in force', () => {
    // join_policy is enforced with no feature flag — join_space refuses
    // a purchase-required Collective unconditionally, while the pricing
    // gate waits on PAID_COLLECTIVE_MEMBERSHIP_ENABLED. So this
    // Collective is purchase-required in practice, whatever its price
    // column advertises, and saying so is what lets a creator save out
    // of it rather than being shown a price nobody can pay.
    for (const t of ['paid_monthly', 'paid_annual', 'paid_one_time'] as const) {
      assert.equal(
        resolveArrangement({ pricing_type: t, join_policy: 'purchase_required' }),
        'purchase_required',
      )
    }
  })

  test('an absent or unreadable value falls back to free', () => {
    // The platform default, and what every Collective had before either
    // column existed. A surprise byte must not take the page with it.
    assert.equal(resolveArrangement({}), 'free')
    assert.equal(resolveArrangement({ pricing_type: null }), 'free')
    assert.equal(
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      resolveArrangement({ pricing_type: 'something_new' as any }),
      'free',
    )
  })

  test('an unreadable pricing type still yields to a stored policy', () => {
    assert.equal(
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      resolveArrangement({ pricing_type: 'nonsense' as any, join_policy: 'purchase_required' }),
      'purchase_required',
    )
  })
})

describe('writing the two columns back', () => {
  test('every arrangement produces both columns, always', () => {
    for (const { value } of ARRANGEMENT_OPTIONS) {
      const cols = arrangementColumns(value)
      assert.ok('pricing_type' in cols, `${value}: no pricing_type`)
      assert.ok('join_policy' in cols, `${value}: no join_policy`)
    }
  })

  test('only purchase-required closes the free door', () => {
    for (const { value } of ARRANGEMENT_OPTIONS) {
      assert.equal(
        arrangementColumns(value).join_policy,
        value === 'purchase_required' ? 'purchase_required' : 'open',
        `${value}: wrong door`,
      )
    }
  })

  test('purchase-required carries no membership fee of its own', () => {
    // The Payment Option holds the price. This is the half that makes
    // the unsellable pair unreachable: choosing this arrangement always
    // writes a free pricing type, and the backend clears the stored
    // amount for a free type.
    assert.deepEqual(arrangementColumns('purchase_required'), {
      pricing_type: 'free',
      join_policy: 'purchase_required',
    })
  })

  test('the paid arrangements keep their own pricing type', () => {
    for (const t of ['paid_monthly', 'paid_annual', 'paid_one_time'] as const) {
      assert.deepEqual(arrangementColumns(t), {
        pricing_type: t, join_policy: 'open',
      })
    }
  })

  test('no arrangement can write the pair that cannot be paid', () => {
    // The property the whole change rests on, asserted over the table
    // rather than case by case — so a seventh arrangement added later
    // cannot quietly reintroduce it.
    const PAID = ['paid_monthly', 'paid_annual', 'paid_one_time']
    for (const { value } of ARRANGEMENT_OPTIONS) {
      const { pricing_type, join_policy } = arrangementColumns(value)
      assert.ok(
        !(PAID.includes(pricing_type) && join_policy === 'purchase_required'),
        `${value} writes a membership fee no member could pay`,
      )
    }
  })

  test('a Collective is saved out of the bad pair, not back into it', () => {
    // Resolve then write: the round trip is the repair. A stored
    // (paid_monthly, purchase_required) becomes
    // (free, purchase_required) on the next save.
    const stored = {
      pricing_type: 'paid_monthly' as const,
      join_policy: 'purchase_required' as const,
    }
    assert.deepEqual(arrangementColumns(resolveArrangement(stored)), {
      pricing_type: 'free',
      join_policy: 'purchase_required',
    })
  })

  test('a healthy Collective round-trips unchanged', () => {
    // Nobody's settings move because they opened the tab.
    const healthy = [
      { pricing_type: 'free', join_policy: 'open' },
      { pricing_type: 'paid_monthly', join_policy: 'open' },
      { pricing_type: 'paid_annual', join_policy: 'open' },
      { pricing_type: 'paid_one_time', join_policy: 'open' },
      { pricing_type: 'invite_only', join_policy: 'open' },
      { pricing_type: 'coming_soon', join_policy: 'open' },
      { pricing_type: 'free', join_policy: 'purchase_required' },
    ] as const
    for (const stored of healthy) {
      assert.deepEqual(
        arrangementColumns(resolveArrangement(stored)),
        { pricing_type: stored.pricing_type, join_policy: stored.join_policy },
        `${stored.pricing_type} / ${stored.join_policy} did not survive the round trip`,
      )
    }
  })
})

describe('what each arrangement switches on', () => {
  test('an amount field appears only where membership charges a fee', () => {
    const charging: MembershipArrangement[] = [
      'paid_monthly', 'paid_annual', 'paid_one_time',
    ]
    for (const { value } of ARRANGEMENT_OPTIONS) {
      assert.equal(
        chargesMembershipFee(value), charging.includes(value),
        `${value}: wrong answer for the amount field`,
      )
    }
  })

  test('a transition date is offered only where a subscription exists', () => {
    // Narrower than charging a fee, and the gap is paid_one_time: a
    // one-off joining fee is a purchase, not an agreement, so there is
    // nothing for a date to require. Mirrors
    // membership_pricing.transition_supported.
    assert.ok(supportsTransition('paid_monthly'))
    assert.ok(supportsTransition('paid_annual'))
    assert.ok(!supportsTransition('paid_one_time'))
    assert.ok(!supportsTransition('free'))
    assert.ok(!supportsTransition('purchase_required'))
    assert.ok(!supportsTransition('invite_only'))
  })

  test('doors appear only for the arrangement that uses them', () => {
    for (const { value } of ARRANGEMENT_OPTIONS) {
      assert.equal(
        usesJoiningDoors(value), value === 'purchase_required',
        `${value}: wrong answer for the doors section`,
      )
    }
  })

  test('nothing both charges a fee and sells doors', () => {
    // Those are the two admission models, and an arrangement is one or
    // the other. Overlapping is the contradiction being removed.
    for (const { value } of ARRANGEMENT_OPTIONS) {
      assert.ok(
        !(chargesMembershipFee(value) && usesJoiningDoors(value)),
        `${value} tries to be both admission models at once`,
      )
    }
  })
})

describe('what the creator is told', () => {
  test('every arrangement has a sentence of its own', () => {
    const seen = new Set<string>()
    for (const { value } of ARRANGEMENT_OPTIONS) {
      const blurb = arrangementBlurb(value)
      assert.ok(blurb.length > 20, `${value}: no real explanation`)
      assert.ok(!seen.has(blurb), `${value}: reuses another arrangement's sentence`)
      seen.add(blurb)
    }
  })

  test('no sentence promises that checkout is live', () => {
    // Paid membership is still behind a flag. Each line describes the
    // arrangement, so it stays true either way.
    for (const { value } of ARRANGEMENT_OPTIONS) {
      const blurb = arrangementBlurb(value).toLowerCase()
      for (const claim of ['now live', 'available now', 'enabled']) {
        assert.ok(!blurb.includes(claim), `${value}: ${claim}`)
      }
    }
  })

  test('the separately-priced reassurance survives', () => {
    // Pathways, Gatherings and Offerings are priced on their own and
    // this change does not touch them. A creator reading the Pricing
    // tab needs to know that.
    for (const a of ['free', 'paid_monthly', 'paid_annual', 'paid_one_time'] as const) {
      assert.match(arrangementBlurb(a), /separate purchase/)
    }
  })

  test('purchase-required says the one purchase does both jobs', () => {
    const blurb = arrangementBlurb('purchase_required')
    assert.match(blurb, /no separate price/)
    assert.match(blurb, /membership and everything the option grants/)
  })

  test('free describes the price, and never promises admission', () => {
    // Stage 5A close-out. "Anyone can join your Collective without
    // paying" answered two questions and got the second one wrong:
    // a private Collective charging nothing still admits only by
    // invitation or an approved access request. Free is a statement
    // about money.
    const blurb = arrangementBlurb('free')
    assert.match(blurb, /costs nothing/i)
    assert.match(blurb, /invitation/i)
    assert.ok(
      !/anyone can join/i.test(blurb),
      'the free blurb promises unrestricted admission again',
    )
  })

  test('no arrangement conflates price with who may join', () => {
    // The same mistake is available to every line here, so it is
    // asked of all of them rather than of the one that made it.
    for (const { value } of ARRANGEMENT_OPTIONS) {
      assert.ok(
        !/anyone can join/i.test(arrangementBlurb(value)),
        `${value}: promises admission the join settings may refuse`,
      )
    }
  })

  test('the retired arrangement points at the ones that exist', () => {
    const blurb = arrangementBlurb('coming_soon')
    assert.match(blurb, /no longer offered/)
    assert.match(blurb, /membership with a purchase/)
  })
})

describe('the table and the resolver cannot drift', () => {
  test('every arrangement in the table resolves back to itself', () => {
    // The round trip over the whole table, so a new arrangement added
    // to ARRANGEMENT_OPTIONS without teaching resolveArrangement about
    // it fails here rather than silently reading as 'free'.
    for (const { value } of ARRANGEMENT_OPTIONS) {
      assert.equal(
        resolveArrangement(arrangementColumns(value)), value,
        `${value} does not survive columns → resolve`,
      )
    }
  })

  test('purchase_required is a policy, never a pricing type', () => {
    // It lives in the same list for the creator's sake, but it is not
    // a value the pricing column can hold — so it must not be matched
    // when read from there.
    assert.equal(
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      resolveArrangement({ pricing_type: 'purchase_required' as any, join_policy: 'open' }),
      'free',
    )
  })
})
