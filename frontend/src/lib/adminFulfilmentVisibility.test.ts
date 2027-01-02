import { test, describe } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * Admin Payments must distinguish the two axes.
 *
 * ``fulfilment_status='blocked'`` was written by five handlers and read
 * by nothing, so a purchase we collected for and failed to deliver was
 * discoverable only in the logs. These assertions pin the three things
 * that fix it: the status is displayed, it is filterable, and a blocked
 * row carries the Stripe handle an operator follows it up with.
 *
 * Source-level, because this runner has no DOM.
 */

const SRC = dirname(fileURLToPath(import.meta.url))
const page = readFileSync(
  join(SRC, '..', 'app', 'admin', 'payments', 'page.tsx'), 'utf8',
)

describe('payment and fulfilment are presented as separate axes', () => {
  test('the table has both columns, named distinctly', () => {
    assert.match(page, /'Date', 'Type', 'Payment', 'Fulfilment'/)
  })

  test('the payment column is no longer called just "Status"', () => {
    // "Payment: Successful / Fulfilment: Blocked" only reads if the
    // first column stops claiming the generic name.
    assert.ok(!/'Date', 'Type', 'Status'/.test(page))
  })

  test('each row renders both', () => {
    assert.match(page, /StatusPill hue=\{STATUS_HUE\[row\.status\]/)
    assert.match(page, /<FulfilmentCell row=\{row\}/)
  })

  test('the mobile card renders both too', () => {
    // Otherwise a blocked fulfilment would be desktop-only.
    const mobile = page.slice(page.indexOf('function TransactionMobileRow'))
    assert.match(mobile, /STATUS_HUE\[row\.status\]/)
    assert.match(mobile, /<FulfilmentCell row=\{row\}/)
  })
})

describe('blocked is visually the one needing attention', () => {
  test('it is coral, like the other action-required states', () => {
    const hues = page.slice(
      page.indexOf('const FULFILMENT_HUE'),
      page.indexOf('const FULFILMENT_OPTIONS'),
    )
    assert.match(hues, /blocked: 'coral'/)
    assert.match(hues, /applied: 'teal'/)
    assert.match(hues, /pending: 'gold'/)
  })

  test('it uses the existing badge primitive', () => {
    const cell = page.slice(
      page.indexOf('function FulfilmentCell'),
      page.indexOf('function StatusPill'),
    )
    assert.match(cell, /<StatusPill hue=\{FULFILMENT_HUE/)
  })
})

describe('filtering for blocked fulfilments', () => {
  test('the filter exists and is labelled', () => {
    assert.match(page, /label="Fulfilment" value=\{fulfilment\}/)
  })

  test('blocked is offered first and says why it matters', () => {
    const opts = page.slice(
      page.indexOf('const FULFILMENT_OPTIONS'),
      page.indexOf('const PAYOUT_HUE'),
    )
    assert.match(opts, /\['blocked', 'Blocked — needs attention'\]/)
    // Immediately after "all", so it is the first real choice.
    assert.ok(opts.indexOf("'blocked'") < opts.indexOf("'pending'"))
  })

  test('the filter is actually applied to the rows', () => {
    assert.match(
      page,
      /if \(fulfilment !== 'all' && r\.fulfilment_status !== fulfilment\) return false/,
    )
  })

  test('it participates in the memo dependencies', () => {
    assert.match(page, /\[rows, search, status, fulfilment, type, payout, creator\]/)
  })

  test('it counts towards "clear filters"', () => {
    assert.match(page, /fulfilment !== 'all'/)
  })
})

describe('the Stripe reference for follow-up', () => {
  test('it comes from the payments endpoint, not the ledger', () => {
    // The ledger deliberately exposes no provider IDs — it is a
    // reporting surface. The admin payments endpoint is the one
    // designed to carry them, and is admin-gated the same way.
    assert.match(
      page,
      /\/api\/admin\/payments\?fulfilment_status=blocked/,
    )
  })

  test('the ledger row type claims no provider IDs', () => {
    const rowType = page.slice(
      page.indexOf('interface LedgerRow'),
      page.indexOf('const PERIOD_OPTIONS') > 0
        ? page.indexOf('const PERIOD_OPTIONS')
        : page.indexOf('const STATUS_HUE'),
    )
    assert.ok(!/provider_payment_intent_id/.test(rowType))
    assert.ok(!/provider_checkout_session_id/.test(rowType))
  })

  test('the lookup is not narrowed by the selected period', () => {
    // An unfulfilled purchase needs chasing whenever it happened.
    const fetchLine = page.slice(
      page.indexOf('/api/admin/payments?fulfilment_status=blocked') - 200,
      page.indexOf('/api/admin/payments?fulfilment_status=blocked') + 120,
    )
    assert.ok(!/period=\$\{period\}/.test(fetchLine))
  })

  test('the reference is shown only on a blocked row', () => {
    const cell = page.slice(
      page.indexOf('function FulfilmentCell'),
      page.indexOf('function StatusPill'),
    )
    assert.match(cell, /blocked && detail\?\.ref &&/)
    assert.match(cell, /const blocked = row\.fulfilment_status === 'blocked'/)
  })

  test('a blocked row with no reference says so rather than rendering blank', () => {
    const cell = page.slice(
      page.indexOf('function FulfilmentCell'),
      page.indexOf('function StatusPill'),
    )
    assert.match(cell, /No Stripe reference/)
  })

  test('it falls back from payment intent to checkout session', () => {
    assert.match(
      page,
      /provider_payment_intent_id \?\? b\.provider_checkout_session_id/,
    )
  })
})

describe('no new payment actions were added', () => {
  const cell = page.slice(
    page.indexOf('function FulfilmentCell'),
    page.indexOf('function StatusPill'),
  )

  test('the fulfilment cell has no buttons or handlers', () => {
    assert.ok(!/<button/i.test(cell))
    assert.ok(!/onClick/.test(cell))
  })

  test('nothing offers a refund or a replay', () => {
    // Bans the action, not the word: the tooltips name a replay
    // deliberately, because telling the admin which fix applies is the
    // point of the classification. What must not exist is a control.
    const code = cell
      .replace(/'[^'\n]*'/g, "''")
      .replace(/"[^"\n]*"/g, '""')
      .replace(/\/\*[\s\S]*?\*\//g, '')
    assert.ok(!/<button/i.test(code))
    assert.ok(!/onClick/.test(code))
    assert.ok(!/fetch\(/.test(code))
  })
})

describe('the blocked reason distinguishes temporary from permanent', () => {
  test('a classifier exists rather than raw strings on screen', () => {
    assert.match(page, /function classifyBlock/)
  })

  test('ineligibility is marked as needing a decision', () => {
    const fn = page.slice(
      page.indexOf('function classifyBlock'),
      page.indexOf('const PAYOUT_HUE'),
    )
    assert.match(fn, /membership_ineligible/)
    assert.match(fn, /needsDecision: true/)
  })

  test('a data fault is not marked as needing a decision', () => {
    const fn = page.slice(
      page.indexOf('function classifyBlock'),
      page.indexOf('const PAYOUT_HUE'),
    )
    // The fall-through case: anything that is not ineligibility.
    assert.match(fn, /needsDecision: false/)
  })

  test('an unrecorded reason says so rather than guessing', () => {
    const fn = page.slice(
      page.indexOf('function classifyBlock'),
      page.indexOf('const PAYOUT_HUE'),
    )
    assert.match(fn, /Reason not recorded/)
  })

  test('the two classes are visually distinct', () => {
    const cell = page.slice(
      page.indexOf('function FulfilmentCell'),
      page.indexOf('function StatusPill'),
    )
    assert.match(cell, /classified\.needsDecision \? WM_HUE\.coral\.text/)
  })

  test('each class explains what to do', () => {
    const cell = page.slice(
      page.indexOf('function FulfilmentCell'),
      page.indexOf('function StatusPill'),
    )
    assert.match(cell, /a replay will not fix this/i)
    assert.match(cell, /re-send the Stripe event/i)
  })

  test('the reason and plan come from the payments endpoint', () => {
    assert.match(page, /fulfilment_blocked_reason: string \| null/)
    assert.match(page, /purchase_plan_id: string \| null/)
  })

  test('a blocked instalment shows its plan', () => {
    const cell = page.slice(
      page.indexOf('function FulfilmentCell'),
      page.indexOf('function StatusPill'),
    )
    assert.match(cell, /detail\?\.planId/)
    assert.match(cell, /plan \{detail\.planId\}/)
  })

  test('still no actions on the row', () => {
    const cell = page.slice(
      page.indexOf('function FulfilmentCell'),
      page.indexOf('function StatusPill'),
    )
    assert.ok(!/<button/i.test(cell))
    assert.ok(!/onClick/.test(cell))
  })
})

/**
 * F1/F2 — the four states an administrator has to tell apart.
 *
 * A blocked transaction on its own says "we took money and delivered
 * nothing". It does not say whether the bleeding has stopped. Two rows
 * reading `Payment: Successful / Fulfilment: Blocked` can mean very
 * different things:
 *
 *   * a cancellation was recorded — only the money already taken is
 *     outstanding, and it can wait for a person;
 *   * no cancellation was recorded — Stripe is probably charging the
 *     member again next week, and this cannot wait.
 *
 * Source-level assertions, like the rest of this file: the runner has
 * no DOM, and what is being pinned is that the page asks for and
 * renders the fields at all.
 */
describe('a blocked row says whether money is still being taken', () => {
  test('the page requests the plan status and collection flag', () => {
    assert.match(page, /purchase_plan_status/)
    assert.match(page, /further_collection_possible/)
  })

  test('an outstanding cancellation is surfaced, and marked as needing attention', () => {
    assert.match(page, /Cancellation outstanding — further payments may be collected/)
    // Coral is the palette's attention hue; a muted grey here would
    // read as informational and this is the urgent case.
    const idx = page.indexOf('Cancellation outstanding — further payments may be collected')
    assert.ok(idx > -1)
    assert.match(page.slice(Math.max(0, idx - 400), idx), /WM_HUE\.coral\.text/)
  })

  test('the settled case is distinguishable from it', () => {
    assert.match(page, /Cancellation recorded/)
  })

  test('a refund shows on the row, so resolved money stops reading as outstanding', () => {
    assert.match(page, /Refunded \{fmtMoney\(row\.refunded_amount_cents/)
  })
})

describe('local knowledge is not presented as Stripe’s state', () => {
  test('the copy says what was recorded, never what Stripe confirms', () => {
    // The distinction is real: a recorded cancellation was accepted by
    // Stripe at the time, not re-verified just now. Claiming live
    // provider knowledge would invite an operator to skip checking.
    assert.match(page, /Cancellation recorded/)
    assert.doesNotMatch(page, /Stripe confirms/i)
    assert.doesNotMatch(page, /Confirmed (?:with|by) Stripe/i)
    assert.doesNotMatch(page, /Cancelled at Stripe/i)
  })

  test('the outstanding case does not assert Stripe IS collecting', () => {
    // "may still be collecting" is the honest claim — we know no
    // cancellation is recorded, not that an invoice is scheduled.
    assert.match(page, /may still be collecting/)
  })
})

/**
 * F1 — an unresolved removal is visible to a Platform Admin.
 *
 * When a removal leaves a plan live (Stripe refused the cancellation,
 * or the plan's grants could not be read), somebody is being charged
 * for a Collective they are not in. The durable signal for that was
 * `SpaceMembership.payment_action_required`, which appears on the
 * *creator's* Removed People view and on no administrator surface —
 * so finding one meant reading a log.
 *
 * These rows are `fulfilment_status='applied'`, correctly: those
 * instalments were delivered, before the removal. So the blocked
 * filter neither returns them nor should, and the warning cannot be
 * gated on the blocked state.
 */
describe('a plan outliving its member is surfaced', () => {
  test('the page fetches them separately from blocked rows', () => {
    assert.match(page, /payments\?plan_member_removed=true/)
  })

  test('the warning text names both halves of the problem', () => {
    assert.match(page, /Member removed — plan still live/)
  })

  test('it is marked as needing attention', () => {
    const idx = page.indexOf('Member removed — plan still live')
    assert.ok(idx > -1)
    assert.match(page.slice(Math.max(0, idx - 400), idx), /WM_HUE\.coral\.text/)
  })

  test('it is not gated on the row being blocked', () => {
    // The bug this guards: `departed && ...` inside a `blocked && ...`
    // branch would render for exactly none of the rows it describes.
    const decl = page.match(/const departed = [^\n]*/)
    assert.ok(decl, 'no `departed` flag found')
    assert.doesNotMatch(decl[0], /blocked/)
  })
})
