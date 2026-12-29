import { test, describe } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

/**
 * Joining a Collective, from the outside.
 *
 * Free joining is the default and must stay untouched; purchase-
 * required removes the free door and offers the creator's chosen
 * Payment Options instead. The rule is enforced server-side — these
 * pin the client so it agrees rather than invents.
 */

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(SRC, p), 'utf8')

describe('the About call to action', () => {
  const cta = () => read('app/spaces/[slug]/about/SpaceAboutCTA.tsx')

  test('an open Collective keeps its free Join action', () => {
    const src = cta()
    assert.match(src, /\/api\/spaces\/\$\{slug\}\/join/)
    assert.ok(src.includes("joinPolicy = 'open'"), 'and open is the default')
  })

  test('purchase-required replaces it with the doors', () => {
    const src = cta()
    assert.match(src, /if \(joinPolicy === 'purchase_required'\)/)
    assert.match(src, /<JoiningDoors/)
  })

  test('the policy is checked before the display-only pricing branches', () => {
    // pricing_type is a display string; join_policy is the enforced
    // rule. If pricing branches ran first, a Collective marked
    // "coming_soon" would hide doors that actually work.
    const src = cta()
    assert.ok(
      src.indexOf("joinPolicy === 'purchase_required'") <
      src.indexOf("pricingType === 'invite_only'"),
    )
  })

  test('the page passes the real values through', () => {
    const page = read('app/spaces/[slug]/about/page.tsx')
    assert.match(page, /joinPolicy=\{space\.join_policy \?\? 'open'\}/)
    assert.match(page, /joiningOptions=\{space\.joining_options \?\? \[\]\}/)
  })
})

describe('the joining doors', () => {
  const doors = () => read('app/spaces/[slug]/about/JoiningDoors.tsx')

  test('they lead into the real checkout, not the prototype', () => {
    // Through the shared button, which is the same one the Series
    // sidebar uses — one purchase, two entry points.
    const src = doors()
    assert.match(src, /ScheduleChoice/)
    const button = read('components/commerce/PurchaseScheduleButton.tsx')
    assert.match(button, /apiUrl\('\/api\/checkout'\)/)
    assert.ok(!/fetch\([^)]*checkout\/member/.test(src), 'no call to the prototype')
    assert.ok(!/href=.*checkout\/member/.test(src), 'no link to the prototype')
  })

  test('the checkout request carries BOTH ids', () => {
    // payment_option_schedule_id is required by UnifiedCheckoutRequest.
    // The first door sent only the option id and 422'd before any
    // business logic ran.
    const button = read('components/commerce/PurchaseScheduleButton.tsx')
    assert.match(button, /payment_option_id: paymentOptionId/)
    assert.match(button, /payment_option_schedule_id: paymentOptionScheduleId/)
  })

  test('a door with several ways to pay lets the member choose', () => {
    const src = doors()
    assert.match(src, /buyable\.map\(\(schedule, i\) =>/)
    assert.match(src, /is_member_checkoutable/)
  })

  test('a schedule the backend would refuse is never offered', () => {
    // The surface reads the backend's flag; it must not re-decide.
    const src = doors()
    assert.match(src, /filter\(\s*\(s\) => s\.is_member_checkoutable,?\s*\)/)
  })

  test('prices come from schedules, never the legacy option columns', () => {
    // Banned as a field access, not as a word — the file documents
    // in prose why those columns are the wrong source.
    const src = doors()
    assert.ok(!/\.override_total_cents/.test(src), 'legacy column read')
    assert.ok(!/\.calculated_total_cents/.test(src), 'legacy column read')
    assert.match(src, /scheduleShortDescription/, 'uses the shared formatter')
  })

  test('no doors is a closed state, never a free join', () => {
    // The escape hatch that must not exist.
    const src = doors()
    assert.match(src, /options\.length === 0/)
    assert.match(src, /Not open for new members right now/)
    assert.ok(
      !/apiUrl\(`\/api\/spaces\/\$\{slug\}\/join`\)/.test(src),
      'no free-join call anywhere in this file',
    )
  })

  test('a signed-out visitor sees the real prices before signing in', () => {
    // Learning the price only after creating an account is the wrong
    // order to learn it in.
    const src = doors()
    assert.match(src, /Sign in to continue/)
    assert.match(src, /priceSummary\(option\)/)
    assert.ok(!src.includes('Sign in to join'), 'not a promise of free membership')
  })

  test('an existing member is not told to join again', () => {
    const src = doors()
    assert.match(src, /isMember/)
    assert.match(src, /Purchase \$\{option\.name\}/)
  })

  test('the copy says membership comes with the purchase', () => {
    // One purchase, not two steps — the product point of the phase.
    assert.match(doors(), /Membership comes with your (first )?purchase/)
  })
})

describe('the Creator Studio control', () => {
  const form = () => read('app/creator-studio/settings/JoiningDoorsForm.tsx')
  const pricing = () => read('app/creator-studio/settings/CollectiveSettingsForm.tsx')
  const shell = () => read('app/creator-studio/settings/SettingsTabbedShell.tsx')
  const table = () => read('lib/membershipArrangement.ts')

  test('the tabs keep their names and URL keys', () => {
    assert.match(shell(), /label: 'Access & Visibility'/)
    assert.match(shell(), /key: 'visibility'/, 'URL key unchanged')
    assert.match(shell(), /key: 'pricing'/, 'URL key unchanged')
  })

  test('joining is chosen on Pricing, and only there', () => {
    // Two tabs both answering "is joining free or paid" is what let a
    // Collective be set free to join and A$5.99/month at once. The
    // arrangement writes both columns from one choice.
    assert.ok(
      !shell().includes('JoinPolicyForm'),
      'the old joining-policy control must not be rendered anywhere',
    )
    assert.match(pricing(), /How does membership work\?/)
    assert.match(pricing(), /setArrangement\(e\.target\.value as MembershipArrangement\)/)
  })

  test('visibility describes discovery and the way in, not price', () => {
    // Stage 5A close-out. "Invite only" was wrong twice over: a
    // private Collective also admits by an approved access request,
    // and what membership costs belongs to the Pricing tab. The two
    // options are asserted as a pair because fixing one and leaving
    // the other would simply move the contradiction.
    const src = pricing()
    assert.match(src, /label: 'Private'/)
    assert.match(src, /requesting access and being approved/)
    assert.ok(
      !/desc: 'Invite only\.'/.test(src),
      'the Private option claims invitations are the only way in again',
    )
    assert.ok(
      !/desc: 'Anyone can find and join\.'/.test(src),
      'the Public option promises free admission again',
    )
    assert.match(src, /subject to any membership fee/)
  })

  test('both admission models are offered as arrangements', () => {
    const src = table()
    assert.match(src, /value: 'free',/)
    assert.match(src, /value: 'purchase_required',/)
    assert.match(src, /value: 'paid_monthly',/)
    assert.match(src, /label: 'Membership comes with a purchase'/)
  })

  test('purchase-required carries no membership fee of its own', () => {
    // The Payment Option holds the price. Storing a membership fee
    // beside it is the pair the membership checkout refuses outright.
    const src = table()
    const fn = src.slice(src.indexOf('export function arrangementColumns'))
    assert.match(fn, /pricing_type: 'free', join_policy: 'purchase_required'/)
    const charges = src.slice(src.indexOf('export function chargesMembershipFee'))
    assert.ok(
      !/purchase_required/.test(charges.slice(0, charges.indexOf('}'))),
      'purchase_required must not read as charging a membership fee',
    )
  })

  test('what is stored is what is shown, even for the old bad pair', () => {
    // join_policy is asked first because it is the column enforced
    // without a feature flag — so for a Collective holding both, that
    // is what is actually in force, and naming it is what lets the
    // creator save their way out.
    const src = table()
    const fn = src.slice(
      src.indexOf('export function resolveArrangement'),
      src.indexOf('export function chargesMembershipFee'),
    )
    assert.ok(
      fn.indexOf("join_policy === 'purchase_required'") < fn.indexOf('pricing_type'),
      'the enforced column is read before the advertised one',
    )
  })

  test('doors are chosen from published options only', () => {
    assert.match(form(), /options\.filter\(\(o\) => o\.status === 'published'\)/)
  })

  test('a creator with no usable doors is warned loudly', () => {
    const src = form()
    assert.match(src, /No ways to join are selected/)
    assert.match(src, /no published Payment Options yet/)
    assert.match(src, /not open for new members right now/)
  })

  test('it explains that buying a door also grants what the option grants', () => {
    assert.match(form(), /one purchase, not two/i)
  })

  test('the doors appear only where they mean something', () => {
    assert.match(pricing(), /usesJoiningDoors\(arrangement\) && \(/)
    assert.match(pricing(), /<JoiningDoorsForm/)
  })

  test('doors save themselves, and say so before the arrangement is saved', () => {
    // Nominating a door writes to each Payment Option while the
    // arrangement writes to the Collective. One button over two
    // endpoints could half-succeed, so there are two honest saves —
    // and the creator is told which is which.
    assert.match(form(), /arrangementSaved/)
    assert.match(form(), /These save as you tick them/)
    assert.match(form(), /\/commerce\/payment-options\/\$\{option\.id\}/)
  })

  test('auto-managed Collectives do not get the control', () => {
    assert.match(shell(), /!spaceDetail\.auto_grant_role && \(/)
  })

  test('changing the arrangement never removes members, and says so', () => {
    assert.match(form(), /never removes anyone/)
  })
})


describe('the shared purchase components', () => {
  const read2 = (p: string) => read(p)

  test('the Series sidebar and the joining doors use one button', () => {
    // Cloning the checkout call is how the two surfaces would drift
    // on what a price or a commitment means.
    const sidebar = read2('app/spaces/[slug]/gathering-series/[series-slug]/SeriesSidebar.tsx')
    const doors = read2('app/spaces/[slug]/about/JoiningDoors.tsx')
    for (const src of [sidebar, doors]) {
      assert.match(src, /from '@\/components\/commerce\/ScheduleChoice'/)
      assert.ok(!/apiUrl\('\/api\/checkout'\)/.test(src), 'no second checkout call')
    }
  })

  test('the button is told where to return, not which series it is', () => {
    const button = read2('components/commerce/PurchaseScheduleButton.tsx')
    assert.match(button, /returnBase: string/)
    assert.ok(!button.includes('seriesSlug'), 'no leftover series coupling')
  })

  test('the finite-plan confirmation step survived the extraction', () => {
    const button = read2('components/commerce/PurchaseScheduleButton.tsx')
    assert.match(button, /PaymentPlanConfirmDialog/)
    assert.match(button, /planConfirmationCopy/)
  })

  test('both surfaces return the buyer to where they started', () => {
    const doors = read2('app/spaces/[slug]/about/JoiningDoors.tsx')
    assert.match(doors, /returnBase = `\/spaces\/\$\{slug\}\/about`/)
    const sidebar = read2('app/spaces/[slug]/gathering-series/[series-slug]/SeriesSidebar.tsx')
    assert.match(sidebar, /returnBase=\{`\/spaces\/\$\{spaceSlug\}\/gathering-series\/\$\{seriesSlug\}`\}/)
  })
})

describe('the purchase-required CTA is evaluated first', () => {
  const cta = () => read('app/spaces/[slug]/about/SpaceAboutCTA.tsx')

  test('before the signed-out branch', () => {
    // That branch renders "Join collective", which promises free
    // membership a purchase-required Collective does not have.
    const src = cta()
    assert.ok(
      src.indexOf("joinPolicy === 'purchase_required'") < src.indexOf('// Not logged in'),
    )
  })

  test('but after the states of people already inside', () => {
    const src = cta()
    const policy = src.indexOf("joinPolicy === 'purchase_required'")
    assert.ok(src.indexOf('hasPendingInvite') > policy || src.indexOf('isMember') < policy)
  })

  test('the Collective palette reaches the purchase buttons', () => {
    assert.match(cta(), /palette=\{palette\}/)
    assert.match(read('app/spaces/[slug]/about/page.tsx'), /palette=\{space\.colour_palette \?\? null\}/)
  })
})
