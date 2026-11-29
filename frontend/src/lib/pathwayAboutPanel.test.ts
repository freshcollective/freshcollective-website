import { test, describe } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

import { isPathwayLocked } from './pathwayAccess.ts'

/**
 * "Pay in full", no price, and an Unlock button that went nowhere.
 *
 * Life in Full Colour's 🍋 Know Yourself is `access_type: 'included'` —
 * it costs nothing beyond membership of the Collective. Its public
 * About page showed a purchase panel: "Pay in full", "15 steps",
 * **Unlock**, "Secure checkout via Stripe", and no price at all,
 * because there is no price to show.
 *
 * Both actions were dead ends, and for the same reason. `locked` only
 * ever meant "no access", and this page read it as "needs buying":
 *
 *   * **Unlock** → `/checkout`, which redirects when
 *     `isPathwayLocked` is false — and it is false for `included` —
 *     so the visitor went to the Pathway overview, which redirects a
 *     locked viewer back to the About page. Three hops, landing where
 *     they started.
 *   * **View all steps** → the same overview, so the same round trip,
 *     in one hop.
 *
 * `isPathwayLocked` is the authority on "is there something to buy",
 * shared with the checkout page and the Pathway card, so asking it
 * here is what keeps the three surfaces agreeing.
 */

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(SRC, p), 'utf8')
const code = (p: string) =>
  read(p).replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')

const ABOUT = 'app/spaces/[slug]/pathways/[pathway-slug]/about/page.tsx'
const CHECKOUT = 'app/spaces/[slug]/pathways/[pathway-slug]/checkout/page.tsx'

/**
 * Each branch name appears twice in the page — once in the access
 * badge and once in the CTA button — so the regions are named rather
 * than sliced by offset. Guessing cost two false failures while this
 * file was being written.
 */
function badgeRegion(): string {
  const src = read(ABOUT)
  const start = src.indexOf('{/* Access badge */}')
  return src.slice(start, src.indexOf('{/* Step count */}', start))
}
function buttonRegion(): string {
  const src = read(ABOUT)
  const start = src.indexOf('{/* CTA button */}')
  return src.slice(start, src.indexOf('{/* Link to the full overview', start))
}
/** Just the membership arm of a region. */
function membershipArm(region: string): string {
  const i = region.indexOf('needsMembership ? (')
  return region.slice(i, region.indexOf('needsPurchase ? (', i))
}

describe('the two reasons a Pathway can be locked', () => {
  test('included is not something you buy', () => {
    // The fact the whole defect rests on, asserted against the shared
    // predicate rather than restated.
    assert.equal(isPathwayLocked('included'), false)
    assert.equal(isPathwayLocked('free'), false)
    for (const paid of ['one_time', 'subscription', 'included_with_offer'] as const) {
      assert.equal(isPathwayLocked(paid), true, `${paid} should be buyable`)
    }
  })

  test('the About page distinguishes them', () => {
    const src = code(ABOUT)
    assert.match(src, /const needsPurchase = locked && isPathwayLocked\(pathway\.access_type\)/)
    assert.match(src, /const needsMembership = locked && !needsPurchase && !isComingSoon/)
  })

  test('it uses the same predicate the checkout page gates on', () => {
    // They disagreed, which is exactly how Unlock became a redirect
    // loop.
    for (const f of [ABOUT, CHECKOUT]) {
      assert.match(code(f), /isPathwayLocked\(/, `${f} must share the predicate`)
    }
  })
})

describe('a membership-included Pathway explains itself', () => {
  test('it says it is included, and names no price', () => {
    const arm = membershipArm(badgeRegion())
    assert.ok(arm.length > 0, 'no membership branch in the badge')
    assert.match(arm, /Included with Collective membership/)
    assert.match(arm, /at no\s*\n?\s*additional cost/)
    assert.ok(!/priceLabel/.test(arm), 'a price is rendered for a free Pathway')
  })

  test('no purchase language and no Stripe promise', () => {
    // "Pay in full" and "Secure checkout via Stripe" for something
    // with nothing to pay.
    //
    // Read comment-stripped: ban the use, not the word. The branch's
    // own comment explains *why* there is no Stripe line, and an
    // earlier version of this test failed on that sentence.
    const stripComments = (t: string) =>
      t.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
    for (const arm of [
      stripComments(membershipArm(badgeRegion())),
      stripComments(membershipArm(buttonRegion())),
    ]) {
      for (const wrong of ['Pay in full', 'Stripe', 'Unlock', 'checkout']) {
        assert.ok(
          !arm.includes(wrong),
          `the membership panel still says "${wrong}"`,
        )
      }
    }
  })

  test('the price and unlock labels are not even computed for it', () => {
    // Belt and braces: they were derived from `locked`, so a
    // membership-gated Pathway produced an empty price and an
    // "Unlock" label before anything rendered.
    const src = code(ABOUT)
    assert.match(src, /const priceLabel = needsPurchase/)
    assert.match(src, /const unlockLabel = needsPurchase/)
  })
})

describe('the action goes somewhere that works', () => {
  test('signed out: sign in, and come back to this page', () => {
    const src = code(ABOUT)
    assert.match(
      src,
      /loginReturnFor\(`\/spaces\/\$\{slug\}\/pathways\/\$\{pathwaySlug\}\/about`\)/,
    )
    assert.match(read(ABOUT), /Sign in to begin/)
  })

  test('signed in: the Collective’s own About page, which knows how to let them in', () => {
    // Routing through it is what stops this panel becoming a second,
    // ignorant joining door — a paid Collective's fee cannot be walked
    // around by starting from a Pathway.
    const src = code(ABOUT)
    assert.match(src, /const membershipHref = isAuthenticated\s*\n?\s*\? `\/spaces\/\$\{slug\}\/about`/)
    assert.match(read(ABOUT), /Join to begin/)
  })

  test('it never links straight at the join endpoint or a Pathway checkout', () => {
    const arm = membershipArm(buttonRegion())
    assert.ok(arm.length > 0, 'no membership branch in the CTA')
    assert.ok(!/\/join/.test(arm), 'the panel joins the Collective itself')
    assert.ok(!/\/checkout/.test(arm), 'the panel opens a checkout')
  })
})

describe('the dead "View all steps" link is gone', () => {
  test('it renders only for a viewer the overview will serve', () => {
    // The overview redirects anybody without access back to this page,
    // so for a locked viewer the link did nothing, visibly.
    const src = read(ABOUT)
    assert.match(src, /\{!locked && !isComingSoon && \(\s*\n\s*<Link/)
  })

  test('and the ways-to-join block no longer carries one either', () => {
    // That block renders only for a locked viewer, so its copy of the
    // link had the same fault.
    const src = read(ABOUT)
    const i = src.indexOf('<PathwayWaysToJoin')
    const block = src.slice(i, src.indexOf('CTA card', i))
    assert.ok(
      !/viewAllLabel\(pathway\)/.test(block),
      'the ways-to-join block still links to the overview',
    )
  })
})

describe('genuinely paid Pathways are untouched', () => {
  test('Trust Yourself keeps its price, Unlock and Stripe line', () => {
    const badge = badgeRegion()
    assert.match(badge, /priceLabel/)
    assert.match(badge, /Pay in full/)
    const button = buttonRegion()
    assert.match(button, /unlockLabel \?\? 'Unlock'/)
    assert.match(button, /Secure checkout via Stripe/)
    assert.match(button, /\/checkout/)
  })

  test('the ways-to-join panel still shows for a buyable Pathway', () => {
    const src = code(ABOUT)
    assert.match(src, /showWaysToJoin =\s*\n?\s*locked && !isComingSoon && waysToJoin\.length > 0 && !needsMembership/)
  })
})
