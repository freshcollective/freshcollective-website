import { strict as assert } from 'node:assert'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, it } from 'node:test'

/**
 * "Subscribe" is reserved for a recurring commitment.
 *
 * Production testing on 15 December found the About page offering a
 * one-time membership as **"Subscribe — A$7.99 once"**, which
 * contradicts itself in four words. A one-time membership creates no
 * Stripe subscription, has no renewal to cancel and no period to run
 * out, so the verb has to be Join.
 *
 * The label logic lives in ``membership.joinVerb`` and is unit-tested
 * there. These are the *surfaces*: React components, asserted against
 * source because the harness is node:test with no DOM, the same reason
 * ``stage0PaymentGuidance.test.ts`` gives. Absence checks read
 * comment-stripped source — ban the use, not the word.
 */

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(SRC, p), 'utf8')
const code = (p: string) => read(p)
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/^\s*\/\/.*$/gm, '')

const ABOUT = 'app/spaces/[slug]/about/SpaceAboutCTA.tsx'
const SETTINGS = 'app/settings/membership/MembershipSubscriptions.tsx'

describe('no surface hard-codes the membership verb', () => {
  it('the About page asks joinVerb rather than writing Subscribe', () => {
    const src = code(ABOUT)
    assert.match(src, /joinVerb\(/)
    // A literal 'Subscribe' label is how the one-time defect happened.
    assert.ok(
      !/label=\{?\s*['"]Subscribe/.test(src),
      'the About page hard-codes a Subscribe label again',
    )
    assert.ok(
      !/`Subscribe — \$\{/.test(src),
      'the About page builds a Subscribe label by hand again',
    )
  })

  it('Account Settings asks joinVerb too', () => {
    const src = code(SETTINGS)
    assert.match(src, /joinVerb\(/)
    assert.ok(
      !/['"]Subscribe again['"]/.test(src),
      '"Subscribe again" is back; it should be "Rejoin Collective"',
    )
  })

  it('an ended membership is offered Rejoin at the current price', () => {
    // The label used to be the literal 'Rejoin Collective' on the
    // reasoning that the price is "decided at checkout, not by this
    // label". The price is indeed decided there; what a member is
    // *told* before pressing it is this surface's job, and a bare
    // Rejoin sent them to Stripe to find out what it now costs.
    //
    // Asked of the surface, not of the wording: ``rejoinLabel`` reads
    // the Collective's current offer and is unit-tested in
    // ``membership.test.ts``. A hard-coded label here is the drift
    // this file exists to catch.
    const src = code(SETTINGS)
    assert.match(src, /rejoinLabel\(/)
    assert.ok(
      !/label=\{?\s*['"]Rejoin/.test(src),
      'Account Settings hard-codes a Rejoin label again',
    )
  })

  it('a returning member is never quoted their old price', () => {
    // The card printed the ended agreement's own amount directly
    // above the Rejoin button, which charges today's. One decision,
    // two numbers.
    const src = code(SETTINGS)
    assert.match(src, /membershipPriceLine\(/)
    assert.ok(
      !/formatRecurring\(\s*sub\./.test(src),
      'the settings card reads the old agreement amount again',
    )
  })

  it('the free join button uses the one shared label', () => {
    const src = code(ABOUT)
    assert.match(src, /JOIN_LABEL/)
    assert.ok(
      !/['"]Join collective['"]/.test(src),
      'a second spelling of the join label is how the surfaces drift',
    )
  })
})

describe('no surface offers an action billing cannot honour', () => {
  it('the unfinished-checkout card obeys can_continue_checkout', () => {
    // Authenticated verification of a8d8932 found "Not finished",
    // A$5.99/month and a Continue checkout button that could only
    // answer "Paid membership isn't available yet". The server decides;
    // the card must not render the action on its own reasoning.
    const src = code(SETTINGS)
    assert.match(src, /actions\.can_continue_checkout\s*&&/)
  })

  it('and explains itself when the action is withheld', () => {
    // A withheld button with no sentence tells somebody the hold-up
    // is theirs. The explanation is conditioned on the same server
    // answer, so the two cannot disagree.
    const src = code(SETTINGS)
    assert.match(src, /!actions\.can_continue_checkout/)
    assert.match(src, /membership_billing_unavailable/)
    assert.match(src, /temporarily unavailable/)
  })

  it('the join door surfaces the reason it was given', () => {
    // A structured refusal read as a bare string became "Could not
    // join. Please try again." — unhelpful, and wrong: trying again
    // is exactly what will not work.
    const src = code(ABOUT)
    assert.match(src, /detail\?\.message/)
  })
})

describe('creator billing keeps its own vocabulary', () => {
  it('nothing in the shared helper touches creator subscriptions', () => {
    // The brief was explicit: do not globally replace legitimate uses
    // of Subscription. Creator plans genuinely recur.
    const src = code('lib/membership.ts')
    assert.ok(!/creator/i.test(src.match(/export function joinVerb[\s\S]{0,320}/)?.[0] ?? ''))
  })

  it('joinVerb only ever answers one of two strings', () => {
    // Asserted on the source so a third branch cannot be added without
    // this failing: the convention is two verbs, not a vocabulary.
    const src = code('lib/membership.ts')
    const fn = src.slice(src.indexOf('export function joinVerb'))
      .slice(0, 300)
    assert.match(fn, /'Subscribe'/)
    assert.match(fn, /JOIN_LABEL/)
    assert.ok(!/'Join'/.test(fn), 'a bare "Join" would be a third spelling')
  })
})

describe('an invited member reaches checkout rather than a dead end', () => {
  const INVITE = 'app/invites/[token]/InviteAcceptClient.tsx'

  it('a 402 routes to the Collective rather than showing an error', () => {
    // The backend now refuses invitation acceptance on a paid
    // Collective — the invitation grants eligibility, not a free
    // membership. It deliberately does not consume the invitation, so
    // the invitee is eligible to buy; this is the half that gets them
    // in front of the button.
    //
    // 5A.4e moved the destination from About to the joining surface.
    // About does not render for a ``visibility='private'`` Collective —
    // 404 to anybody without an active membership — so the old
    // destination was a dead end on exactly the Collectives most likely
    // to be invitation-only.
    const src = code(INVITE)
    assert.match(src, /res\.status === 402/)
    assert.match(src, /router\.push\(`\/spaces\/\$\{detail\.space_slug\}\/join`\)/)
  })

  it('a structured detail no longer collapses to a generic error', () => {
    // The handler read `detail` as a string only, so any object detail
    // became "Could not accept invite." — which is how a 402 would
    // have read before this.
    const src = code(INVITE)
    assert.match(src, /detail\?\.message/)
  })
})
