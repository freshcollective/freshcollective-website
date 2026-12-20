/**
 * Stage 5A.4d — approved to join a paid Collective, fee outstanding.
 *
 * Two surfaces, asserted against their real source rather than against
 * a rebuilt copy of their logic. That idiom is deliberate and the
 * reason is recorded three times over in this codebase: a test that
 * builds its own input proves the function and not the pipeline.
 *
 * What is pinned here:
 *
 *  * the paid branch must route a "you are not invited" refusal to the
 *    **request-access door**, not to a message box. The refusal's own
 *    wording tells the visitor to request access, and on a paid private
 *    Collective there was no way to do it — the paid branch sits above
 *    the private flow and returned before reaching it;
 *  * the creator's People list must render an approved-but-unpaid
 *    person as awaiting payment instead of dropping the row;
 *  * approving on a paid Collective must not remove the row from the
 *    list, because the person it names has not joined.
 */

import assert from 'node:assert/strict'
import { describe, test } from 'node:test'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const read = (p: string) => readFileSync(join(HERE, '..', p), 'utf8')

const CTA = read('app/spaces/[slug]/about/SpaceAboutCTA.tsx')
const PEOPLE = read('app/creator-studio/people/PeopleClient.tsx')

const at = (src: string, needle: string) => {
  const i = src.indexOf(needle)
  assert.notEqual(i, -1, `not found in source: ${needle}`)
  return i
}

describe('the paid door offers the step that unblocks it', () => {
  test('a join-not-permitted refusal reaches the request-access door', () => {
    assert.match(CTA, /membership_join_not_permitted/)
    assert.match(CTA, /privateRequestDoor\(action\.message\)/)
  })

  test('the door is one renderer, used by both arrivals', () => {
    // Two copies would be two places for the wording to drift.
    assert.equal(
      (CTA.match(/privateRequestDoor\(/g) || []).length,
      3,  // the declaration plus its two call sites
    )
  })

  test('it is only offered where asking is actually possible', () => {
    // A public Collective has no approval to grant, and a signed-out
    // visitor must keep going to the login door above.
    const i = at(CTA, 'privateRequestDoor(action.message)')
    const guard = CTA.slice(Math.max(0, i - 400), i)
    assert.match(guard, /!isPublic/)
    assert.match(guard, /isLoggedIn/)
  })

  test('the refusal is still shown, not swallowed', () => {
    // The fee is not waived by asking, and the message says so.
    assert.match(CTA, /\{note\}/)
  })

  test('an approval already held is not reported as pending', () => {
    assert.match(CTA, /already_approved/)
    assert.match(CTA, /router\.refresh\(\)/)
  })
})

describe('the creator keeps seeing somebody they approved', () => {
  test('the row renders an awaiting-payment state', () => {
    assert.match(PEOPLE, /request\.awaiting_payment/)
    assert.match(PEOPLE, /Awaiting payment/)
  })

  test('it also shows them when the fee has stopped applying', () => {
    // 5A.4f: the signal is the approval's own consumption mark, not
    // the price. A creator who makes membership free must not watch an
    // approved person disappear from the queue.
    assert.match(PEOPLE, /request\.awaiting_admission/)
    assert.match(PEOPLE, /Not joined yet/)
  })

  test('approving on a paid Collective does not remove the row', () => {
    assert.match(PEOPLE, /onAwaitingPayment/)
    assert.match(PEOPLE, /body\?\.awaiting_payment === true/)
  })

  test('the awaiting-payment row offers revoke, and not approve', () => {
    // It offered nothing when it was written, because Decline refused
    // an approved request with a 409. 5A.4e made an *unused* approval
    // revocable through that same endpoint, so the row now carries the
    // one action that can succeed — and still not Approve, which has
    // already happened.
    const i = at(PEOPLE, 'if (request.awaiting_admission || request.awaiting_payment) {')
    const block = PEOPLE.slice(i, i + 1600)
    assert.match(block, /act\('decline'\)/)
    assert.match(block, /Revoke/)
    assert.doesNotMatch(block, /act\('approve'\)/)
  })

  test('the awaiting-payment branch precedes the actionable row', () => {
    assert.ok(
      at(PEOPLE, 'if (request.awaiting_admission || request.awaiting_payment) {')
      < at(PEOPLE, "act('approve')"),
    )
  })
})
