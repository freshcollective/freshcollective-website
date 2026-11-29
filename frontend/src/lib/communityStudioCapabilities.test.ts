import { test, describe } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(SRC, p), 'utf8')

/**
 * These files explain at length *why* commerce is hidden on Community,
 * so a raw substring check would trip on the explanation rather than a
 * regression.
 */
const codeOnly = (p: string) =>
  read(p)
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1')

const SIDEBAR = 'app/creator-studio/CreatorStudioSidebar.tsx'
const COMMERCIAL_ROUTES = [
  'app/creator-studio/payment-options/page.tsx',
  'app/creator-studio/discount-codes/page.tsx',
  'app/creator-studio/payments/page.tsx',
  'app/creator-studio/payment-plans/page.tsx',
  'app/creator-studio/access/page.tsx',
]

describe('Creator Studio navigation is plan-aware, not capability-only', () => {
  test('every commercial nav item is plan-gated', () => {
    const src = codeOnly(SIDEBAR)
    // Each item is one object literal on one line; the plan flag must
    // appear on the same line as the href.
    for (const href of [
      '/creator-studio/payment-options',
      '/creator-studio/discount-codes',
      '/creator-studio/payments',
      '/creator-studio/payment-plans',
      '/creator-studio/access',
    ]) {
      const line = src.split('\n').find((l) => l.includes(`href: '${href}'`))
      assert.ok(line, `no nav entry for ${href}`)
      assert.match(
        line,
        /requiresPaidOffers: true/,
        `${href} must be hidden from plans without paid offers`,
      )
    }
  })

  test('non-commercial tools are NOT plan-gated', () => {
    const src = codeOnly(SIDEBAR)
    // A Community creator must keep everything their plan includes:
    // pathways, gatherings, resources, conversations, people.
    for (const href of [
      '/creator-studio/community',
      '/creator-studio/people',
    ]) {
      const line = src.split('\n').find((l) => l.includes(`href: '${href}'`))
      assert.ok(line, `no nav entry for ${href}`)
      assert.ok(
        !line.includes('requiresPaidOffers'),
        `${href} is non-commercial and must stay visible on Community`,
      )
    }
  })

  test('nothing bypasses the plan gate', () => {
    // This began as a check that "paused" could not sneak a
    // commercial item past the plan filter — Offer Pages was both
    // paused and commercial, and "Coming later" is misleading to a
    // plan that will never unlock it. Offer Pages is retired, so that
    // example is gone, but the property is the one worth keeping: the
    // filter is on the plan flag alone, and no condition is OR-ed
    // alongside it.
    const src = codeOnly(SIDEBAR)
    assert.match(src, /items\.filter\(\s*\(\{ requiresPaidOffers \}\) =>/)
    assert.ok(
      !/paused \|\| !requiresPaidOffers/.test(src),
      'paused must not bypass the plan gate',
    )
  })

  test('a fully gated group renders nothing, not a bare heading', () => {
    const src = codeOnly(SIDEBAR)
    assert.match(src, /if \(visible\.length === 0\) return null/)
  })

  test('the gate is driven by the resolved plan capability', () => {
    const layout = codeOnly('app/creator-studio/layout.tsx')
    assert.match(layout, /current_plan\?\.paid_offers_enabled/)
    // Platform Owner always commercial; a fetch failure must hide, not
    // expose.
    assert.match(layout, /is_platform_owner/)
    assert.match(layout, /let paidOffersEnabled = false/)
  })
})

describe('direct navigation does not grant commercial capability', () => {
  test('every commercial route gates on the resolved plan', () => {
    for (const route of COMMERCIAL_ROUTES) {
      const src = codeOnly(route)
      assert.match(
        src,
        /paid_offers_enabled/,
        `${route} must check the plan, not just creator capability`,
      )
      assert.match(
        src,
        /PlanUpgradeNotice/,
        `${route} must render the upgrade notice rather than the tool`,
      )
    }
  })

  test('the notice points at a real upgrade surface', () => {
    const src = codeOnly('components/creator/PlanUpgradeNotice.tsx')
    assert.match(src, /href="\/creator-studio\/billing"/)
    // Must not send a Community creator into the prototype signup flow.
    assert.ok(!src.includes('/signup/creator'))
    assert.ok(!src.includes('/checkout/next'))
    assert.ok(!src.includes('preview=true'))
  })

  test('platform owner is never locked out of commercial routes', () => {
    for (const route of COMMERCIAL_ROUTES) {
      const src = codeOnly(route)
      assert.match(src, /is_platform_owner/, `${route} must exempt the owner`)
    }
  })
})

describe('membership arrangements mirror the backend guard', () => {
  const FORM = 'app/creator-studio/settings/CollectiveSettingsForm.tsx'
  const TABLE = 'lib/membershipArrangement.ts'

  test('what is non-commercial is exactly what stores a free pricing type', () => {
    // The guard early-returns for pricing_type == 'free' and otherwise
    // requires paid_offers_enabled. Two arrangements store that type:
    // 'free' itself, and 'purchase_required' — which carries no
    // membership fee because the Payment Option carries the price. So
    // both are non-commercial, and the rest are refused on Community
    // today. The table must not be a prettier guess.
    const table = read(TABLE)
    const options = table.slice(table.indexOf('ARRANGEMENT_OPTIONS'))
    for (const value of ['free', 'purchase_required']) {
      const i = options.indexOf(`'${value}'`)
      assert.ok(i > -1, `${value} missing from the option table`)
      assert.match(
        options.slice(i, i + 160), /commercial: false/,
        `${value} stores a free pricing type, so no plan refuses it`,
      )
    }
    for (const value of [
      'paid_one_time', 'paid_monthly', 'paid_annual',
      'invite_only', 'coming_soon',
    ]) {
      const i = options.indexOf(`'${value}'`)
      assert.ok(i > -1, `${value} missing from the option table`)
      assert.match(
        options.slice(i, i + 160), /commercial: true/,
        `${value} must require a paid plan`,
      )
    }
  })

  test('the two columns are only ever written together', () => {
    // The whole point of the arrangement: sending just the field that
    // changed is how a paid price got stranded on a purchase-required
    // Collective, where nothing can pay it.
    const cols = read(TABLE)
    const fn = cols.slice(cols.indexOf('export function arrangementColumns'))
    assert.match(fn, /pricing_type: 'free', join_policy: 'purchase_required'/)
    assert.match(fn, /join_policy: 'open'/)
    assert.match(codeOnly(FORM), /\.\.\.arrangementColumns\(arrangement\)/)
  })

  test('paid types are unselectable without the capability', () => {
    // Matched against whitespace-collapsed source: Stage 5A.0 added a
    // retired-type clause ahead of this one and wrapped the expression
    // over several lines. The guard is what matters, not its layout.
    const src = codeOnly(FORM).replace(/\s+/g, ' ')
    assert.match(src, /commercial && !paidOffersEnabled/)
  })

  test('a value already saved stays selectable', () => {
    // Otherwise a Collective holding a paid arrangement from an earlier
    // plan renders a select that misreports its own state, with no way
    // back to Free. Compared against the *stored* arrangement, not the
    // creator's current selection.
    const src = codeOnly(FORM)
    assert.match(src, /value !== savedArrangement/)
    assert.match(src, /const savedArrangement = resolveArrangement\(space\)/)
  })

  test('an upgrade affordance replaces a silent dead end', () => {
    const src = codeOnly(FORM)
    assert.match(src, /Paid pricing is available on Creator plans/)
    assert.match(src, /creator-studio\/billing/)
  })
})

describe('Account → Plan states Community as a real plan', () => {
  const ACCOUNT = 'app/creator-studio/account/AccountTabbedShell.tsx'

  test('it no longer says "No active plan"', () => {
    const src = codeOnly(ACCOUNT)
    assert.ok(
      !src.includes('No active plan'),
      'Community is a deliberate $0 plan, not an absence',
    )
    assert.ok(!src.includes('Once you subscribe to a plan'))
  })

  test('a $0 plan reads as Free, not $0 / month', () => {
    const src = codeOnly(ACCOUNT)
    assert.match(src, /monthly_price_cents === 0\s*\n?\s*\?\s*'Free'/)
  })

  test('plan bullets come from the backend capability record', () => {
    const src = codeOnly(ACCOUNT)
    assert.match(src, /plan\.card_features/)
  })

  test('a non-commercial plan gets an upgrade CTA', () => {
    const src = codeOnly(ACCOUNT)
    assert.match(src, /paid_offers_enabled \? 'Manage plan →' : 'Upgrade plan →'/)
    assert.match(src, /creator-studio\/billing/)
  })
})
