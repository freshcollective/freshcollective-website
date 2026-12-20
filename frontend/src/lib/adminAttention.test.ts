/**
 * The Connect-routing attention line.
 *
 * The rules under test are all "when does this appear and when does it go
 * away", because the item is derived rather than stored — there is no
 * dedup key or resolve step to test, only the condition.
 */

import { describe, test } from 'node:test'
import assert from 'node:assert/strict'
// @ts-expect-error - Node-native import
import { connectRoutingItems, membershipMoneyItems } from './adminAttention.ts'

describe('connectRoutingItems', () => {
  test('a ready creator gets a line naming them, linking to their page', () => {
    const items = connectRoutingItems([{ user_id: 'usr_7', name: 'Ada Lovelace' }])
    assert.equal(items.length, 1)
    assert.equal(items[0].label, 'Ada Lovelace is ready for Stripe Connect routing.')
    assert.equal(items[0].href, '/admin/creators/usr_7')
  })

  test('one line per creator, not a count — the link is the useful part', () => {
    const items = connectRoutingItems([
      { user_id: 'usr_1', name: 'One' },
      { user_id: 'usr_2', name: 'Two' },
      { user_id: 'usr_3', name: 'Three' },
    ])
    assert.equal(items.length, 3)
    assert.deepEqual(items.map((i) => i.href), [
      '/admin/creators/usr_1',
      '/admin/creators/usr_2',
      '/admin/creators/usr_3',
    ])
  })

  test('nobody ready means no line at all', () => {
    // The backend drops a creator from this list the moment routing is
    // enabled or readiness lapses, so an empty list is how the item clears.
    assert.deepEqual(connectRoutingItems([]), [])
  })

  test('an older backend that does not send the field is not an error', () => {
    assert.deepEqual(connectRoutingItems(undefined), [])
  })

  test('routine, not critical — nothing is broken and no money is stuck', () => {
    const items = connectRoutingItems([{ user_id: 'usr_1', name: 'One' }])
    assert.equal(items[0].severity, 'routine')
  })

  test('the name is taken verbatim, so an email fallback reads correctly', () => {
    // users.name is nullable; the backend substitutes the email.
    const items = connectRoutingItems([
      { user_id: 'usr_9', name: 'nameless@example.com' },
    ])
    assert.equal(
      items[0].label,
      'nameless@example.com is ready for Stripe Connect routing.',
    )
  })
})


// ---------------------------------------------------------------------------
// Money Fresh Collective is owed back
// ---------------------------------------------------------------------------

// @ts-expect-error - Node-native import
import { connectRecoveryItems } from './adminAttention.ts'

const owed = (overrides: Record<string, unknown> = {}) => ({
  creator_user_id: 'usr_1',
  creator_name: 'Ada Lovelace',
  currency: 'AUD',
  outstanding_cents: 151,
  transaction_count: 1,
  sample_transaction_id: 'txn_abc',
  ...overrides,
})

describe('connectRecoveryItems', () => {
  test('names the creator, the amount, and who is owed', () => {
    const [item] = connectRecoveryItems([owed()])
    assert.match(item.label, /Ada Lovelace/)
    assert.match(item.label, /\$1\.51/)
    assert.match(item.label, /owes Fresh Collective/)
  })

  test('says the member was refunded, so nobody reads it as a failed refund', () => {
    // The misreading that would send an operator looking in entirely the
    // wrong place. No customer is out of pocket here.
    const [item] = connectRecoveryItems([owed()])
    assert.match(item.label, /member was refunded/)
  })

  test('says why the money is outstanding', () => {
    const [item] = connectRecoveryItems([owed()])
    assert.match(item.label, /could not take the creator’s share back/)
  })

  test('never claims the refund failed', () => {
    const label = connectRecoveryItems([owed()])[0].label.toLowerCase()
    for (const wrong of ['refund failed', 'failed refund', 'payment failed']) {
      assert.ok(!label.includes(wrong), `must not say "${wrong}"`)
    }
  })

  test('critical, because it is outstanding money and not a prompt', () => {
    assert.equal(connectRecoveryItems([owed()])[0].severity, 'critical')
  })

  test('a single transaction links straight to that payment', () => {
    const [item] = connectRecoveryItems([owed()])
    assert.equal(item.href, '/admin/payments?txn=txn_abc')
  })

  test('several link to the payments list instead', () => {
    const [item] = connectRecoveryItems([
      owed({ transaction_count: 3, sample_transaction_id: null, outstanding_cents: 500 }),
    ])
    assert.equal(item.href, '/admin/payments')
    assert.match(item.label, /3 refunded sales/)
  })

  test('one sale reads as singular', () => {
    assert.match(connectRecoveryItems([owed()])[0].label, /a refunded sale/)
  })

  test('the amount is formatted in the row’s own currency', () => {
    const [item] = connectRecoveryItems([
      owed({ currency: 'NZD', outstanding_cents: 200 }),
    ])
    assert.match(item.label, /2\.00/)
  })

  test('nothing owed means no line — this is how it clears', () => {
    // The backend drops the row once recovery completes or the amount
    // reaches zero, so an empty list is the resolved state.
    assert.deepEqual(connectRecoveryItems([]), [])
    assert.deepEqual(connectRecoveryItems(undefined), [])
  })

  test('one line per creator and currency', () => {
    const items = connectRecoveryItems([
      owed({ creator_user_id: 'usr_1', currency: 'AUD' }),
      owed({ creator_user_id: 'usr_1', currency: 'NZD', outstanding_cents: 200 }),
      owed({ creator_user_id: 'usr_2', creator_name: 'Grace' }),
    ])
    assert.equal(items.length, 3)
  })
})

// ---------------------------------------------------------------------------
// Stage 5A.4f — membership money that has not landed
// ---------------------------------------------------------------------------

describe('membershipMoneyItems', () => {
  // Money here is rendered by this module's own ``formatMoney`` —
  // ``Intl`` at ``en-AU``, so AUD reads as a bare "$29.00" rather than
  // the "A$29" the membership surfaces use. That is the known
  // formatter split, deliberately not widened here: these lines sit
  // beside the Connect ones and must read like them.
  test('an unfinished refund says so, and reads as critical', () => {
    const items = membershipMoneyItems([{
      kind: 'refund', agreement_id: null, user_id: 'u1', space_id: 's1',
      amount_cents: 2900, currency: 'AUD',
      detail: 'refund failed since 20 Dec',
    }])
    assert.equal(items.length, 1)
    assert.match(items[0].label, /A refund of \$29\.00 has not completed/)
    assert.equal(items[0].severity, 'critical')
  })

  test('billing still running is named as still running', () => {
    // The one an operator must act on fastest: a card is being charged
    // for something nobody received.
    const items = membershipMoneyItems([{
      kind: 'billing', agreement_id: 'cm1', user_id: 'u1', space_id: 's1',
      amount_cents: 2900, currency: 'AUD',
      detail: 'still billable at Stripe with no membership granted',
    }])
    assert.match(items[0].label, /still being billed with no membership/)
  })

  test('a paid-but-unfulfilled membership is named plainly', () => {
    const items = membershipMoneyItems([{
      kind: 'unfulfilled', agreement_id: 'cm1', user_id: 'u1',
      space_id: 's1', amount_cents: 799, currency: 'AUD',
      detail: 'paid, and not a member',
    }])
    assert.match(items[0].label, /\$7\.99 was paid and did not become/)
  })

  test('nothing outstanding produces no lines', () => {
    assert.deepEqual(membershipMoneyItems([]), [])
    assert.deepEqual(membershipMoneyItems(undefined), [])
  })

  test('one line per item, never a count', () => {
    // A line saying "3 need attention" sends an admin looking for which.
    const items = membershipMoneyItems([
      { kind: 'refund', agreement_id: null, user_id: 'a', space_id: 's',
        amount_cents: 100, currency: 'AUD', detail: 'x' },
      { kind: 'billing', agreement_id: 'b', user_id: 'b', space_id: 's',
        amount_cents: 200, currency: 'AUD', detail: 'y' },
    ])
    assert.equal(items.length, 2)
  })
})
