/**
 * Stage 5A.4e — the joining surface for a private paid Collective.
 *
 * Asserted against the real source, not a rebuilt copy of its logic:
 * what these hold is that the page stays **thin** and stays
 * **server-gated**, and both are properties a future edit would undo
 * quietly rather than loudly.
 *
 * The page cannot widen eligibility — the endpoint answers 404 without
 * it — so what is worth pinning on this side is narrower: that the page
 * asks the gated endpoint and nothing else, that it does not reach for
 * Collective content, that it does not offer a link to a page which
 * 404s for this viewer, and that the invitation redirect now lands
 * here rather than on an About page that does not render.
 */

import assert from 'node:assert/strict'
import { describe, test } from 'node:test'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const read = (p: string) => readFileSync(join(HERE, '..', p), 'utf8')

const PAGE = read('app/spaces/[slug]/join/page.tsx')
const CLIENT = read('app/spaces/[slug]/join/JoinOfferClient.tsx')
const INVITE = read('app/invites/[token]/InviteAcceptClient.tsx')
const API = read('lib/serverApi.ts')

describe('the page reads only the eligibility-gated endpoint', () => {
  test('it fetches the joining offer', () => {
    assert.match(PAGE, /getJoiningOffer\(/)
    assert.match(API, /\/api\/spaces\/\$\{slug\}\/joining-offer/)
  })

  test('it does not reach for the Collective itself', () => {
    // ``getSpace`` is the private boundary. Calling it here would
    // either 404 (pointless) or, if it ever stopped 404ing, hand this
    // page the whole private payload.
    assert.doesNotMatch(PAGE, /getSpace\(/)
    assert.doesNotMatch(PAGE, /getSpacePathways\(/)
    assert.doesNotMatch(PAGE, /getSpaceMembers\(/)
    assert.doesNotMatch(PAGE, /getSpaceEvents\(/)
  })

  test('no offer means not found, for every reason alike', () => {
    assert.match(PAGE, /notFound\(\)/)
  })

  test('it is not indexable', () => {
    // A joining page for one named person, on a Collective whose
    // existence is not public.
    assert.match(PAGE, /index:\s*false/)
  })

  test('About is linked only where About would render', () => {
    assert.match(PAGE, /offer\.space\.about_readable\s*&&/)
  })
})

describe('the action follows the arrangement', () => {
  test('a fee goes through the shared checkout button', () => {
    assert.match(CLIENT, /<SubscribeButton\b/)
  })

  test('no fee offers a plain join instead', () => {
    // The case that would otherwise strand somebody: approved while
    // the Collective charged, then it became free.
    assert.match(CLIENT, /terms\.fee_applies\s*\?/)
    assert.match(CLIENT, /\/api\/spaces\/\$\{space\.slug\}\/join/)
  })

  test('the verb comes from the shared helper', () => {
    // "Subscribe" is reserved for a recurring commitment.
    assert.match(CLIENT, /joinVerb\(/)
    assert.doesNotMatch(CLIENT, /label="Subscribe"/)
  })

  test('money is formatted by the shared formatter', () => {
    // One money idiom. A second would drift from every other surface.
    assert.match(CLIENT, /formatRecurring\(/)
  })

  test('a refusal is shown in words, never as a code', () => {
    assert.match(CLIENT, /subscribeRefusalMessage\(/)
  })

  test('the browser never sends an amount', () => {
    // The server prices every membership. If this inverts, a price
    // becomes something a client can propose.
    assert.doesNotMatch(CLIENT, /amount_cents:\s*\d/)
    assert.doesNotMatch(CLIENT, /body:\s*JSON\.stringify/)
  })
})

describe('an invited member lands somewhere that renders', () => {
  test('the 402 goes to the joining surface, not About', () => {
    assert.match(INVITE, /\/spaces\/\$\{detail\.space_slug\}\/join/)
    assert.doesNotMatch(INVITE, /\/spaces\/\$\{detail\.space_slug\}\/about/)
  })
})
