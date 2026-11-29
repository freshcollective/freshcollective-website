import { test, describe } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

import {
  MEMBERSHIP_AMOUNT_MAX_CENTS,
  formatAccessFallbackCopy,
  formatCollectiveAccessLabel,
  formatCollectivePricingSummary,
  formatPaidSeparatelyCopy,
  membershipAmountToInput,
  parseMembershipAmountCents,
} from './pricing.ts'

/**
 * What the public pages say about joining.
 *
 * `pricing_type` and `join_policy` answer different questions and can
 * legitimately disagree. EMBODY charges nothing for membership itself
 * (`pricing_type: 'free'`) but membership only arrives with a term
 * purchase (`join_policy: 'purchase_required'`), so the About page
 * said "Free to join" in one column and "Membership comes with your
 * first purchase" in another.
 *
 * The policy is authoritative for any claim about *joining*. Nothing
 * else about pricing display changes.
 */

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(SRC, p), 'utf8')

/** EMBODY as production serves it. */
const embody = {
  pricing_type: 'free' as const,
  pricing_amount_cents: null,
  pricing_currency: 'AUD',
  join_policy: 'purchase_required' as const,
  has_paid_internal_content: true,
  paid_content_summary:
    'EMBODY term access and in-person session bookings are paid separately',
  min_paid_pathway_price_cents: null,
}

const openCollective = { ...embody, join_policy: 'open' as const }

describe('a purchase-required Collective', () => {
  test('does not claim to be free to join', () => {
    // The reported inconsistency, as an assertion.
    assert.equal(
      formatCollectiveAccessLabel(embody),
      'Membership comes with a purchase',
    )
    assert.ok(!formatCollectiveAccessLabel(embody).includes('Free to join'))
  })

  test('says the same thing in the quick-facts row', () => {
    // Wording agreed with the product decision that split the two
    // columns; the point is unchanged — this Collective is not free to
    // join, and the card must not imply it is.
    assert.equal(
      formatCollectivePricingSummary(embody),
      'Membership with purchase',
    )
  })

  test('does not append a second, competing price', () => {
    // "Membership comes with a purchase · pathways from $18" would
    // read as two different prices for one doorway.
    const summary = formatCollectivePricingSummary({
      ...embody, min_paid_pathway_price_cents: 1800,
    })
    assert.ok(!summary.includes('·'), summary)
  })

  test('the policy wins even when pricing_type says something else', () => {
    for (const pricing_type of
      ['free', 'paid_one_time', 'paid_monthly', 'invite_only', 'coming_soon'] as const) {
      assert.equal(
        formatCollectiveAccessLabel({ ...embody, pricing_type }),
        'Membership comes with a purchase',
        pricing_type,
      )
    }
  })
})

describe('an open Collective is untouched', () => {
  test('still reads Free to join', () => {
    assert.equal(formatCollectiveAccessLabel(openCollective), 'Free to join')
  })

  test('says only what joining costs — nothing about what is inside', () => {
    // The suffix is deliberately gone. It used to read "Free to join ·
    // EMBODY term access and in-person session bookings are paid
    // separately", or worse "· pathways from $180 AUD" — a number that
    // described one paid Pathway and ignored Gatherings and Offerings
    // entirely. The card answers one question now.
    assert.equal(formatCollectivePricingSummary(openCollective), 'Free to join')
  })

  test('no Pathway price can reach the card any more', () => {
    // The specific misleading output, as a regression: EMBODY showed
    // "pathways from $180 AUD" while most of its content is included
    // with a term purchase.
    const withPathwayPrice = {
      ...openCollective, min_paid_pathway_price_cents: 18000,
    }
    const summary = formatCollectivePricingSummary(withPathwayPrice)
    assert.equal(summary, 'Free to join')
    assert.ok(!/180/.test(summary), 'a Pathway price reached the card')
    assert.ok(!/pathways from/i.test(summary))
  })

  test('a Collective that has never heard of join_policy behaves as before', () => {
    // Every existing Collective, and any caller that has not hydrated
    // the field.
    const legacy = { ...embody, join_policy: undefined }
    assert.equal(formatCollectiveAccessLabel(legacy), 'Free to join')
    const nulled = { ...embody, join_policy: null }
    assert.equal(formatCollectiveAccessLabel(nulled), 'Free to join')
  })

  test('every other pricing_type still renders exactly as it did', () => {
    // Amended by Stage 5A.4a. The non-priced labels are unchanged;
    // the priced one now names its currency, because "$45 AUD" was
    // one of three spellings of the same money the authenticated
    // walkthrough found across the product, and a bare "$" belongs to
    // at least five currencies.
    const base = { ...openCollective, has_paid_internal_content: false,
      paid_content_summary: null }
    assert.equal(formatCollectiveAccessLabel(base), 'Free to join')
    assert.equal(formatCollectiveAccessLabel(
      { ...base, pricing_type: 'invite_only' }), 'Invite only')
    assert.equal(formatCollectiveAccessLabel(
      { ...base, pricing_type: 'coming_soon' }), 'Paid — coming soon')
    assert.equal(formatCollectiveAccessLabel(
      { ...base, pricing_type: 'paid_one_time', pricing_amount_cents: 4500 }),
      'A$45 once')
    assert.equal(formatCollectiveAccessLabel(
      { ...base, pricing_type: 'paid_monthly', pricing_amount_cents: 2000 }),
      'A$20/month')
    assert.equal(formatCollectivePricingSummary(base), 'Free to join')
  })
})

describe('every surface that states the joining cost', () => {
  test('the About Access card and quick-facts row use these helpers', () => {
    const page = read('app/spaces/[slug]/about/page.tsx')
    assert.match(page, /formatCollectiveAccessLabel\(space\)/)
    // Was `formatCollectivePricingSummary({ ...space` — the spread
    // existed to override min_paid_pathway_price_cents with a locally
    // derived value, which is the bug. The space is now passed as the
    // backend served it.
    assert.match(page, /formatCollectivePricingSummary\(space\)/)
    assert.match(page, /formatPaidSeparatelyCopy\(space\)/)
  })

  test('the Explore card does too', () => {
    assert.match(
      read('components/explore/CollectiveCard.tsx'),
      /formatCollectivePricingSummary\(space\)/,
    )
  })

  test('and the Explore card is given the policy to read', () => {
    // It consumes PublicSpaceCard, which had no join_policy — so the
    // card said "Free to join" for EMBODY with no way to know better.
    const types = read('types/platform.ts')
    const block = types.slice(
      types.indexOf('export interface PublicSpaceCard {'),
    )
    assert.match(block.slice(0, block.indexOf('\n}')), /join_policy\?: JoinPolicy/)
    // toSpaceWithMeta spreads the card, so nothing drops it in transit.
    assert.match(read('components/explore/spaceMeta.ts'), /\.\.\.card/)
  })

  test('pricing display is not rewritten, only the joining claim', () => {
    const src = read('lib/pricing.ts')
    // The pricing_type switch survives intact for everything that is
    // genuinely about price rather than about joining.
    for (const kept of
      ['paid_one_time', 'paid_monthly', 'paid_annual', 'invite_only', 'coming_soon']) {
      assert.ok(src.includes(kept), `${kept} handling was removed`)
    }
    assert.match(src, /min_paid_pathway_price_cents/)
    assert.match(src, /paid_content_summary/)
  })
})


describe("creator copy is never re-cased", () => {
  /**
   * ``inlineCase`` is gone with the suffix it served.
   *
   * It lower-cased the first letter of creator-written copy so it
   * could be embedded after "Free to join · ", and carried a
   * two-capitals rule because lower-casing unconditionally turned a
   * creator's own "EMBODY term access" into "eMBODY term access" — on
   * the public card that introduces their Collective. The joining line
   * no longer embeds creator copy at all, so the helper had no caller
   * left and was removed rather than kept warm.
   *
   * The lesson outlives it: the one place creator copy still surfaces
   * is the Access card's paid-separately line, and that must return it
   * exactly as written. These are the cases that used to need
   * protecting, asserted against the surface that still shows them.
   */
  const paidSeparately = (paid_content_summary: string) =>
    formatPaidSeparatelyCopy({ ...openCollective, paid_content_summary })

  test('a proper name or acronym keeps its capitals', () => {
    for (const written of [
      'EMBODY term access',
      'AI resources available',
      'NHS-funded places',
      'ÉCOLE sessions',
    ]) {
      assert.equal(paidSeparately(written), written)
    }
  })

  test('ordinary sentence case is also left alone', () => {
    // The old helper lower-cased these for inline embedding. Nothing
    // embeds them now, so they keep the capital the creator typed.
    for (const written of [
      'Paid pathways available',
      'Access sold separately',
      'Élan sessions',
    ]) {
      assert.equal(paidSeparately(written), written)
    }
  })

  test('odd openings survive intact', () => {
    for (const written of [
      '3 paid pathways',
      '$20 term passes',
      '\u201cDeep Dive\u201d sold separately',
      'X',
    ]) {
      assert.equal(paidSeparately(written), written)
    }
  })

  test('and the joining line never carries creator copy at all', () => {
    // The structural guarantee behind all of the above: whatever a
    // creator writes, it cannot appear on the Explore card.
    const summary = formatCollectivePricingSummary({
      ...openCollective,
      paid_content_summary: 'EMBODY term access',
      min_paid_pathway_price_cents: 18000,
    })
    assert.ok(!summary.includes('EMBODY'))
    assert.ok(!summary.includes('term access'))
  })
})


/**
 * Stale legacy pricing on the public About page.
 *
 * Production, as reported: Test Pathway sits at
 * ``pricing_mode='payment_options'`` and still carries
 * ``price_cents=500`` in the legacy column the switch left behind. Its
 * live price is a published Payment Option — Test Connect Instalments,
 * two weekly payments of $2, $4 committed — whose own
 * ``override_total_cents`` and ``calculated_total_cents`` are both
 * NULL, because the commerce UI treats schedules as the source of
 * truth.
 *
 * The backend now derives 400 from that schedule and serves it as
 * ``min_paid_pathway_price_cents``. Two things had to be fixed for this
 * number to reach the page: it threw the backend value away and
 * re-derived its own from ``pathway.price_cents`` (advertising $5), and
 * before that the backend's own derivation read the Option's NULL
 * authoring columns (advertising nothing at all).
 *
 * $4 is the total commitment, not the $2 instalment: a visitor
 * comparing Collectives is comparing what they are signing up for.
 */
describe('a payment-options Pathway with a stale legacy price', () => {
  /** The Collective as the detail endpoint serves it. */
  const staleCollective = {
    ...openCollective,
    paid_content_summary: null,
    has_paid_internal_content: true,
    // The backend's answer: the published plan's total commitment.
    min_paid_pathway_price_cents: 400,
    // The stale column, present in the payload and now unread. Kept in
    // the fixture precisely because the bug was reading it.
    pathways: [{
      title: 'Test Pathway',
      status: 'active',
      access_type: 'one_time',
      pricing_mode: 'payment_options',
      price_cents: 500,
    }],
  }

  test('the quick-facts row no longer quotes a Pathway price at all', () => {
    const summary = formatCollectivePricingSummary(staleCollective)
    assert.equal(summary, 'Free to join')
    // The stale-price defect cannot reach this surface any more,
    // because no content price does. The Access card below is still
    // where that bug has to be guarded, and still is.
    assert.ok(!/\$4|\$5/.test(summary), summary)
    assert.ok(!summary.includes('$5'), summary)
  })

  test('the Access card quotes $4, never $5', () => {
    // The second place the stale price surfaced on the same page.
    const copy = formatPaidSeparatelyCopy(staleCollective)
    assert.equal(copy, 'Pathways from $4 AUD')
    assert.ok(!copy.includes('$5'), copy)
  })

  test('neither surface falls back to the generic copy', () => {
    // The second reported symptom. A Collective that plainly sells
    // something must not read as though it sells nothing.
    assert.ok(
      !formatPaidSeparatelyCopy(staleCollective)
        .includes('Paid pathways available separately'),
    )
    // The joining line carries no content price of any kind now, so
    // this half of the pair asserts the absence instead.
    assert.ok(
      !/pathways from \$/.test(formatCollectivePricingSummary(staleCollective)),
    )
  })

  test('the instalment amount is not the headline', () => {
    // $2 is what leaves the member's account on the first Friday. The
    // commitment is $4, and that is what a comparison surface shows.
    const summary = formatCollectivePricingSummary(staleCollective)
    const copy = formatPaidSeparatelyCopy(staleCollective)
    assert.ok(!summary.includes('$2'), summary)
    assert.ok(!copy.includes('$2'), copy)
  })

  test('the stale column cannot reach either surface', () => {
    // Drive the real failure mode: if anything still derived from
    // price_cents, dropping the backend field would resurrect $5.
    // It must degrade to the generic copy instead.
    const withoutBackendValue = {
      ...staleCollective, min_paid_pathway_price_cents: null,
    }
    const summary = formatCollectivePricingSummary(withoutBackendValue)
    const copy = formatPaidSeparatelyCopy(withoutBackendValue)
    assert.ok(!summary.includes('$5'), summary)
    assert.ok(!copy.includes('$5'), copy)
    assert.equal(copy, 'Paid pathways available separately')
  })
})

describe('an Option priced by its own columns still renders', () => {
  /**
   * The pay-in-full / one-time shape, where ``effective_price_cents``
   * is populated and agrees with the schedule. Retained deliberately:
   * the schedule-aware backend rewrite must not regress the Options
   * that were already priced correctly.
   */
  const payInFullCollective = {
    ...openCollective,
    paid_content_summary: null,
    has_paid_internal_content: true,
    min_paid_pathway_price_cents: 200,
    pathways: [{
      title: 'Pay In Full Pathway',
      status: 'active',
      access_type: 'one_time',
      pricing_mode: 'payment_options',
      price_cents: 200,
    }],
  }

  test('the quick-facts row shows no Option price', () => {
    // Life in Full Colour, as reported: the card quoted a Pathway
    // price while two of its three Pathways are included with
    // membership.
    assert.equal(
      formatCollectivePricingSummary(payInFullCollective),
      'Free to join',
    )
  })

  test('the Access card shows it', () => {
    assert.equal(
      formatPaidSeparatelyCopy(payInFullCollective),
      'Pathways from $2 AUD',
    )
  })
})

describe('a legacy Pathway still prices normally', () => {
  const legacyCollective = {
    ...openCollective,
    paid_content_summary: null,
    has_paid_internal_content: true,
    // Legacy mode: the backend derives from price_cents, and the two
    // agree. This is the case that must not regress while fixing the
    // other one.
    min_paid_pathway_price_cents: 1800,
    pathways: [{
      title: 'Legacy Pathway',
      status: 'active',
      access_type: 'one_time',
      pricing_mode: 'legacy',
      price_cents: 1800,
    }],
  }

  test('the quick-facts row ignores the backend-derived minimum', () => {
    // It is still the right number, and the Access card below still
    // quotes it. The joining line is simply no longer where a content
    // price belongs.
    assert.equal(
      formatCollectivePricingSummary(legacyCollective),
      'Free to join',
    )
  })

  test('the Access card shows it too', () => {
    assert.equal(
      formatPaidSeparatelyCopy(legacyCollective),
      'Pathways from $18 AUD',
    )
  })

  test('a Collective with nothing paid inside reads the same as one with', () => {
    // Which is the point: the joining line does not vary with what is
    // inside. It used to say "· all included" here and "· pathways
    // from $X" otherwise.
    assert.equal(
      formatCollectivePricingSummary({
        ...openCollective,
        has_paid_internal_content: false,
        paid_content_summary: null,
        min_paid_pathway_price_cents: null,
      }),
      'Free to join',
    )
  })
})

describe('creator-supplied copy keeps its precedence', () => {
  test('the Access card prefers the creator summary over any price', () => {
    // Unchanged from the inline version: the creator describing what
    // they sell outranks a derived number.
    assert.equal(
      formatPaidSeparatelyCopy({
        ...openCollective,
        paid_content_summary: 'Term passes sold separately',
        min_paid_pathway_price_cents: 200,
      }),
      'Term passes sold separately',
    )
  })

  test('whitespace-only copy is not treated as copy', () => {
    assert.equal(
      formatPaidSeparatelyCopy({
        ...openCollective,
        paid_content_summary: '   ',
        min_paid_pathway_price_cents: 200,
      }),
      'Pathways from $2 AUD',
    )
  })

  test('the Access card is not lower-cased the way the inline suffix is', () => {
    // It opens a line of its own rather than following "Free to join ·",
    // so sentence case is correct there. Asserted because the two
    // helpers sit next to each other and share a shape.
    assert.equal(
      formatPaidSeparatelyCopy({
        ...openCollective,
        paid_content_summary: 'Paid pathways available',
      }),
      'Paid pathways available',
    )
  })

  test('the quick-facts row prefers neither — it quotes no content price', () => {
    // There used to be a deliberate asymmetry here: the Access card
    // preferred the creator's copy while this row preferred the derived
    // price. The asymmetry is gone because this row no longer quotes
    // either.
    assert.equal(
      formatCollectivePricingSummary({
        ...openCollective,
        paid_content_summary: 'Term passes sold separately',
        min_paid_pathway_price_cents: 200,
      }),
      'Free to join',
    )
  })
})

describe('the About page does not re-derive the price', () => {
  /**
   * These match the *use*, not the word. ``price_cents`` still appears
   * in the page's comments — explaining why it is deliberately not read
   * is the thing that stops the derivation coming back — so a blunt
   * ``includes('price_cents')`` check would fail on the documentation
   * rather than on a regression.
   */
  const page = () => read('app/spaces/[slug]/about/page.tsx')

  test('no local minimum is computed over the pathway list', () => {
    assert.ok(!/Math\.min\(/.test(page()), 'a local minimum reappeared')
  })

  test('no pathway price is read in a filter predicate', () => {
    const src = page()
    assert.ok(!/price_cents\s*!=\s*null/.test(src), 'price_cents null-check returned')
    assert.ok(!/price_cents\s*>\s*0/.test(src), 'price_cents > 0 filter returned')
    assert.ok(!/price_cents as number/.test(src), 'price_cents cast returned')
  })

  test('the backend field is what the page reads', () => {
    assert.match(page(), /space\.min_paid_pathway_price_cents/)
  })

  test('and the type system offers it', () => {
    const types = read('types/platform.ts')
    const block = types.slice(types.indexOf('export interface SpaceResponse {'))
    assert.match(
      block.slice(0, block.indexOf('\n}')),
      /min_paid_pathway_price_cents: number \| null/,
    )
  })
})


/**
 * The Access card's line when nothing paid is being described.
 *
 * It used to read "All available content is included." — a claim about
 * the contents of the Collective, derived from a flag about
 * purchasability. Those are not the same thing. A creator can publish
 * paid content that is not currently checkoutable (an instalment plan
 * published before member plans were switched on), and the public flag
 * is false in exactly that case, so the page asserted that everything
 * was included while something published was not.
 *
 * "Joining this Collective is free." answers only what the Access card
 * is asking and makes no claim about what is inside.
 */
describe('the Access card fallback line', () => {
  /** Free to join, nothing paid detected inside. */
  const plainFreeCollective = {
    ...openCollective,
    pricing_note: null,
    paid_content_summary: null,
    has_paid_internal_content: false,
    derived_has_paid_internal_content: false,
    min_paid_pathway_price_cents: null,
  }

  test('a free Collective says what joining costs', () => {
    assert.equal(
      formatAccessFallbackCopy(plainFreeCollective),
      'Joining this Collective is free.',
    )
  })

  test('it no longer claims everything is included', () => {
    // The sentence is gone from what the function returns...
    assert.ok(
      !formatAccessFallbackCopy(plainFreeCollective)
        ?.includes('All available content is included'),
    )

    // ...and from what either file can render. These match the
    // sentence as *code* — a returned string literal, or a JSX text
    // node — not merely as text. Both files now explain in a comment
    // what the old copy was and why it was wrong, and a blunt
    // includes() check fails on that explanation rather than on a
    // regression. Keeping the documentation is worth more than the
    // looser assertion.
    assert.ok(
      !/'All available content is included\.'/.test(read('lib/pricing.ts')),
      'the old sentence is still returned by a helper',
    )
    assert.ok(
      !/>\s*All available content is included\./.test(
        read('app/spaces/[slug]/about/page.tsx'),
      ),
      'the old sentence is still rendered by the page',
    )
  })

  test('it makes no claim about what is inside at all', () => {
    // The point of the change, rather than the wording of it: this line
    // is reached from a purchasability flag, which cannot support a
    // statement about contents either way.
    const copy = formatAccessFallbackCopy(plainFreeCollective) ?? ''
    for (const word of ['included', 'content', 'everything', 'all ']) {
      assert.ok(
        !copy.toLowerCase().includes(word),
        `fallback copy still describes contents: ${copy}`,
      )
    }
  })

  test("the creator's pricing_note still wins", () => {
    assert.equal(
      formatAccessFallbackCopy({
        ...plainFreeCollective,
        pricing_note: 'Sliding scale — pay what you can.',
      }),
      'Sliding scale — pay what you can.',
    )
  })

  test('pricing_note wins on a paid Collective too', () => {
    // Precedence is unchanged, which means it does not depend on
    // pricing_type.
    assert.equal(
      formatAccessFallbackCopy({
        ...plainFreeCollective,
        pricing_type: 'paid_one_time',
        pricing_amount_cents: 4500,
        pricing_note: 'One payment, lifetime access.',
      }),
      'One payment, lifetime access.',
    )
  })

  test('a paid Collective with no note says nothing', () => {
    // The Access label above has already stated the price; repeating it
    // here would read as a second fee.
    assert.equal(
      formatAccessFallbackCopy({
        ...plainFreeCollective,
        pricing_type: 'paid_one_time',
        pricing_amount_cents: 4500,
      }),
      null,
    )
  })

  test('a whitespace-only note is still treated as a note', () => {
    // Pre-existing truthy check, preserved deliberately: trimming here
    // would change which Collectives see their own note, which is not
    // what this change is for.
    assert.equal(formatAccessFallbackCopy({
      ...plainFreeCollective, pricing_note: '   ',
    }), '   ')
  })

  test('the page renders this line and not its own conditional', () => {
    const page = read('app/spaces/[slug]/about/page.tsx')
    assert.match(page, /formatAccessFallbackCopy\(space\)/)
    // The branch used to inline the pricing_note / pricing_type test in
    // JSX, which is why the copy was unreachable from here.
    assert.ok(
      !/space\.pricing_type === 'free' \?/.test(page),
      'the inline pricing_type conditional is back in the JSX',
    )
  })
})

describe('the paid-separately branch is untouched by that change', () => {
  /**
   * Requirement 4, stated as behaviour rather than as a diff: a
   * Collective with paid content inside still goes through
   * ``formatPaidSeparatelyCopy`` and still quotes the backend price.
   */
  const withPaidContent = {
    ...openCollective,
    pricing_note: null,
    paid_content_summary: null,
    has_paid_internal_content: true,
    min_paid_pathway_price_cents: 400,
  }

  test('it still quotes the derived price', () => {
    assert.equal(
      formatPaidSeparatelyCopy(withPaidContent),
      'Pathways from $4 AUD',
    )
  })

  test('it does not fall back to the joining line', () => {
    // The two branches are mutually exclusive in the page; this asserts
    // they also say different things, so a mix-up would be visible.
    assert.notEqual(
      formatPaidSeparatelyCopy(withPaidContent),
      formatAccessFallbackCopy(withPaidContent),
    )
  })

  test('a pricing_note does not leak into the paid-separately line', () => {
    // ``pricing_note`` feeds the fallback only. The paid-separately
    // line has its own creator field, ``paid_content_summary``.
    assert.equal(
      formatPaidSeparatelyCopy({
        ...withPaidContent,
        pricing_note: 'Sliding scale — pay what you can.',
      }),
      'Pathways from $4 AUD',
    )
  })

  test('the page still routes that branch through the helper', () => {
    assert.match(
      read('app/spaces/[slug]/about/page.tsx'),
      /formatPaidSeparatelyCopy\(space\)/,
    )
  })
})


/**
 * The membership amount field — the Stage 5A.4b defect, pinned.
 *
 * Two faults, which had to be fixed together. ``step="1"`` meant the
 * browser refused "5.99" and offered 5 or 6, so a creator could not
 * price in cents at all. And the form re-read a stored amount with
 * ``Math.round(cents / 100)``, so an amount with cents came back as a
 * whole dollar and the next save wrote that rounded figure down.
 * Fixing only the first would have made the second worse.
 */
describe('parseMembershipAmountCents', () => {
  test('the reported case: 5.99 is accepted and stored as 599 cents', () => {
    assert.deepEqual(parseMembershipAmountCents('5.99'), { cents: 599, error: null })
  })

  test('binary floating point does not cost a cent', () => {
    // parseFloat('5.99') * 100 is 598.9999999999999. Truncating would
    // store A$5.98 — the rounding is what makes the integer match the
    // number the creator typed.
    assert.equal(parseMembershipAmountCents('5.99').cents, 599)
    assert.equal(parseMembershipAmountCents('29.50').cents, 2950)
    assert.equal(parseMembershipAmountCents('149.95').cents, 14995)
    assert.equal(parseMembershipAmountCents('0.07').cents, 7)
  })

  test('whole dollars still work', () => {
    assert.deepEqual(parseMembershipAmountCents('49'), { cents: 4900, error: null })
  })

  test('an empty field means no amount, not an error', () => {
    assert.deepEqual(parseMembershipAmountCents(''), { cents: null, error: null })
    assert.deepEqual(parseMembershipAmountCents('   '), { cents: null, error: null })
  })

  test('a leading decimal point is understood, not refused', () => {
    assert.equal(parseMembershipAmountCents('.99').cents, 99)
  })

  test('a third decimal place is refused rather than rounded away', () => {
    // Silently rounding 29.999 to A$30.00 would charge a price nobody
    // chose, which is the failure this whole function exists to avoid.
    const r = parseMembershipAmountCents('29.999')
    assert.equal(r.cents, null)
    assert.match(r.error ?? '', /two decimal places/i)
  })

  test('a negative amount is refused', () => {
    assert.equal(parseMembershipAmountCents('-5').cents, null)
    assert.equal(parseMembershipAmountCents('-5.99').cents, null)
  })

  test('zero is refused, with the way out named', () => {
    const r = parseMembershipAmountCents('0')
    assert.equal(r.cents, null)
    assert.match(r.error ?? '', /clear the field/i)
  })

  test('text and exponent notation are refused', () => {
    for (const bad of ['abc', '1e5', '5,99', '$5.99', '5.9.9', '--1']) {
      assert.equal(parseMembershipAmountCents(bad).cents, null, bad)
    }
  })

  test('an amount past the ceiling is refused rather than overflowing the column', () => {
    const over = String((MEMBERSHIP_AMOUNT_MAX_CENTS + 100) / 100)
    const r = parseMembershipAmountCents(over)
    assert.equal(r.cents, null)
    assert.match(r.error ?? '', /too large/i)
    // and the ceiling itself is accepted
    assert.equal(
      parseMembershipAmountCents(String(MEMBERSHIP_AMOUNT_MAX_CENTS / 100)).cents,
      MEMBERSHIP_AMOUNT_MAX_CENTS,
    )
  })
})

describe('membershipAmountToInput — the reload half of the defect', () => {
  test('cents survive a round trip', () => {
    // The old form did Math.round(599 / 100) and showed "6". Saving
    // again then wrote 600 to the database.
    assert.equal(membershipAmountToInput(599), '5.99')
    assert.equal(parseMembershipAmountCents(membershipAmountToInput(599)).cents, 599)
  })

  test('whole dollars stay whole', () => {
    assert.equal(membershipAmountToInput(4900), '49')
  })

  test('nothing set reads as an empty field', () => {
    assert.equal(membershipAmountToInput(null), '')
    assert.equal(membershipAmountToInput(undefined), '')
    assert.equal(membershipAmountToInput(0), '')
  })

  test('every amount survives the round trip, not just the examples', () => {
    for (const cents of [1, 7, 99, 100, 599, 2950, 14995, 100000, MEMBERSHIP_AMOUNT_MAX_CENTS]) {
      assert.equal(
        parseMembershipAmountCents(membershipAmountToInput(cents)).cents, cents,
        `round trip failed for ${cents}`,
      )
    }
  })
})


/**
 * The membership line on an Explore card, arrangement by arrangement.
 *
 * The card used to describe what was *inside* a Collective — "Free to
 * join · pathways from $180 AUD" — which priced one paid Pathway,
 * ignored Gatherings and Offerings entirely, and read as the price of
 * joining. It now answers one question from the Collective's own
 * membership configuration and from nothing else.
 */
describe('the Explore card states the membership arrangement', () => {
  const base = {
    pricing_type: 'free' as const,
    pricing_amount_cents: null,
    pricing_currency: 'AUD',
    join_policy: 'open' as const,
    has_paid_internal_content: false,
    paid_content_summary: null,
    min_paid_pathway_price_cents: null,
    is_public: true,
  }

  test('free membership', () => {
    assert.equal(formatCollectivePricingSummary(base), 'Free to join')
  })

  test('paid monthly, annual and one-time name their interval', () => {
    assert.equal(
      formatCollectivePricingSummary({
        ...base, pricing_type: 'paid_monthly', pricing_amount_cents: 599,
      }),
      'Membership · A$5.99/month',
    )
    assert.equal(
      formatCollectivePricingSummary({
        ...base, pricing_type: 'paid_annual', pricing_amount_cents: 9900,
      }),
      'Membership · A$99/year',
    )
    assert.equal(
      formatCollectivePricingSummary({
        ...base, pricing_type: 'paid_one_time', pricing_amount_cents: 19900,
      }),
      'Membership · A$199 once',
    )
  })

  test('the currency is named, never a bare dollar sign', () => {
    // At least five currencies use "$". The membership formatter
    // disambiguates and every money surface shares it.
    assert.equal(
      formatCollectivePricingSummary({
        ...base, pricing_type: 'paid_monthly', pricing_amount_cents: 2900,
        pricing_currency: 'USD',
      }),
      'Membership · US$29/month',
    )
  })

  test('membership that comes with a purchase is never free to join', () => {
    assert.equal(
      formatCollectivePricingSummary({
        ...base, join_policy: 'purchase_required',
      }),
      'Membership with purchase',
    )
  })

  test('invite only', () => {
    assert.equal(
      formatCollectivePricingSummary({ ...base, pricing_type: 'invite_only' }),
      'Invitation required',
    )
  })

  test('an invitation never reads as waiving the fee', () => {
    // Both facts, or neither is safe to state. A Collective that
    // charges and is not openly joinable must not look free, and must
    // not look open.
    const summary = formatCollectivePricingSummary({
      ...base, pricing_type: 'paid_monthly', pricing_amount_cents: 2900,
      is_public: false,
    })
    assert.equal(summary, 'Invitation required · membership A$29/month')
    assert.ok(summary.includes('A$29'), 'the fee disappeared')
    assert.ok(summary.includes('Invitation'), 'the invitation disappeared')
  })

  test('a free private Collective still just reads Free to join', () => {
    // No fee to preserve, so nothing to qualify.
    assert.equal(
      formatCollectivePricingSummary({ ...base, is_public: false }),
      'Free to join',
    )
  })

  test('a paid arrangement with no amount saved says so, and does not guess', () => {
    // Half-configured. Inventing a price and falling back to "Free to
    // join" would each be a different lie.
    const summary = formatCollectivePricingSummary({
      ...base, pricing_type: 'paid_monthly', pricing_amount_cents: null,
    })
    assert.equal(summary, 'Membership required')
    assert.ok(!summary.includes('Free'))
  })

  test('the retired pricing type still renders its own state', () => {
    assert.equal(
      formatCollectivePricingSummary({ ...base, pricing_type: 'coming_soon' }),
      'Paid access coming soon',
    )
  })

  test('a legacy row with no join_policy behaves as it always did', () => {
    for (const join_policy of [undefined, null]) {
      assert.equal(
        formatCollectivePricingSummary({ ...base, join_policy } as never),
        'Free to join',
      )
    }
  })

  test('nothing inside the Collective can change the line', () => {
    // The structural guarantee. Every content-pricing input set at
    // once, and the answer is still only about joining.
    assert.equal(
      formatCollectivePricingSummary({
        ...base,
        has_paid_internal_content: true,
        paid_content_summary: 'Term passes sold separately',
        min_paid_pathway_price_cents: 18000,
      }),
      'Free to join',
    )
  })

  test('the wording does not depend on whether checkout is live', () => {
    // There is no flag input, and that is the point: the line states
    // the arrangement, so it stays true whether or not
    // PAID_COLLECTIVE_MEMBERSHIP_ENABLED is on. The About page is
    // where "not available yet" is said, to somebody who tried.
    const src = read('lib/pricing.ts')
    const i = src.indexOf('export function formatCollectiveMembershipSummary')
    const body = src.slice(i, src.indexOf('\n}', i))
    assert.ok(
      !/enabled|flag|billing_enabled/i.test(body),
      'the card reads a feature flag',
    )
  })
})
