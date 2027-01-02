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
    // Names, not the exact array. Pinning the literal list meant every
    // new filter broke this test for no reason — which is what
    // happened when Financial action was added.
    const deps = page.match(/\}, \[rows, search, status[^\]]*\]\)/)
    assert.ok(deps, 'no filter memo dependency array found')
    for (const name of ['rows', 'search', 'status', 'fulfilment', 'type', 'payout', 'creator']) {
      assert.ok(deps[0].includes(name), `memo deps omit ${name}`)
    }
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
    // ``lastIndexOf``: the same words are now also a dropdown option
    // label, and the first occurrence is that, not the rendered
    // warning. Checking the wrong one passed vacuously.
    const idx = page.lastIndexOf('Member removed — plan still live')
    assert.ok(idx > -1)
    const before = page.slice(Math.max(0, idx - 400), idx)
    assert.match(before, /WM_HUE\.coral\.text/)
    assert.match(before, /<span/)
  })

  test('it is not gated on the row being blocked', () => {
    // The bug this guards: `departed && ...` inside a `blocked && ...`
    // branch would render for exactly none of the rows it describes.
    const decl = page.match(/const departed = [^\n]*/)
    assert.ok(decl, 'no `departed` flag found')
    assert.doesNotMatch(decl[0], /blocked/)
  })
})

/**
 * The Financial action filter.
 *
 * The row-level coral warning shipped before this did, which made the
 * state confirmable on a row an operator was already looking at and
 * findable nowhere — the rows are `fulfilment_status='applied'`, so
 * they sit among every ordinary delivered payment. On "all time" that
 * is not findable by eye.
 */
describe('financial action is its own filter', () => {
  test('the dropdown exists and is labelled distinctly from Fulfilment', () => {
    assert.match(page, /label="Financial action"/)
    assert.match(page, /label="Fulfilment"/)
  })

  test('it offers exactly the two approved options', () => {
    assert.match(page, /\['all',\s*'All financial actions'\]/)
    assert.match(page, /\['member_removed',\s*'Member removed — plan still live'\]/)
  })

  test('it is a separate axis, not a value inside Fulfilment', () => {
    // Folding it in would claim the delivery failed, which is untrue,
    // and would make the two mutually exclusive.
    const fulfilmentOpts = page.match(
      /const FULFILMENT_OPTIONS[\s\S]*?\]/,
    )
    assert.ok(fulfilmentOpts)
    assert.doesNotMatch(fulfilmentOpts[0], /member_removed/)
  })

  test('selecting it narrows to rows the API parameter returned', () => {
    // The page already fetches ?plan_member_removed=true for the
    // row-level warning; the filter reuses that result rather than
    // asking the server a second, differently-shaped question.
    assert.match(page, /payments\?plan_member_removed=true/)
    assert.match(
      page,
      /financialAction === 'member_removed'[\s\S]{0,120}memberRemoved !== true/,
    )
  })

  test('it composes with the other filters rather than replacing them', () => {
    // Same predicate chain, so status/type/payout/creator/search and
    // the CSV export all still apply.
    const pred = page.match(/const filtered = useMemo[\s\S]*?\}, \[rows[^\]]*\]\)/)
    assert.ok(pred)
    assert.match(pred[0], /financialAction/)
    assert.match(pred[0], /r\.status !== status/)
    assert.match(pred[0], /r\.creator_id !== creator/)
  })

  test('it is recomputed when the filter or the fetched set changes', () => {
    const deps = page.match(/\}, \[rows, search, status, fulfilment[^\]]*\]\)/)
    assert.ok(deps)
    assert.match(deps[0], /financialAction/)
    assert.match(deps[0], /blockedRefs/)
  })

  test('Clear filters resets it — and Fulfilment, which it never did', () => {
    const clear = page.match(/const clearFilters = \(\) => \{[\s\S]*?\n  \}/)
    assert.ok(clear)
    assert.match(clear[0], /setFinancialAction\('all'\)/)
    // Pre-existing bug: hasFilters counted `fulfilment` but
    // clearFilters never reset it, so the button stayed lit.
    assert.match(clear[0], /setFulfilment\('all'\)/)
  })

  test('it counts towards hasFilters, so the Clear button appears', () => {
    const has = page.match(/const hasFilters =[\s\S]*?\n\n/)
    assert.ok(has)
    assert.match(has[0], /financialAction !== 'all'/)
  })
})

/**
 * F8 — the two amount-verification states, in the existing interface.
 *
 * They demand opposite responses, so showing them the same way would
 * be worse than showing neither:
 *
 *   * `amount_mismatch` — Stripe collected something other than what
 *     was agreed. A redelivery is *refused*, so it is always a
 *     decision: refund, or deliver deliberately.
 *   * `amount_unverifiable` — the amount could not be checked.
 *     Nothing is known to be wrong, and the next delivery resolves it.
 */
describe('amount verification states are meaningful on the row', () => {
  test('a mismatch reads as a difference from the agreed amount', () => {
    assert.match(page, /Collected amount differs from the agreed/)
  })

  test('a mismatch is classified as needing a decision', () => {
    const idx = page.indexOf("reason.startsWith('amount_mismatch')")
    assert.ok(idx > -1, 'the mismatch branch is missing')
    assert.match(page.slice(idx, idx + 400), /needsDecision: true/)
  })

  test('the agreed figure is shown, not just the collected one', () => {
    // It is carried in the reason suffix precisely so an administrator
    // sees both without opening the note.
    assert.match(page, /expected=/)
    assert.match(page, /function formatAgreed/)
  })

  test('an unverifiable amount is NOT presented as a decision', () => {
    const idx = page.indexOf("reason === 'amount_unverifiable'")
    assert.ok(idx > -1, 'the unverifiable branch is missing')
    assert.match(page.slice(idx, idx + 300), /needsDecision: false/)
    assert.match(page, /Amount not yet verified/)
  })

  test('the mismatch tooltip says a redelivery will not fix it', () => {
    // The generic "permanent" copy is not enough here: the difference
    // is that the webhook actively refuses, which is what tells an
    // administrator not to wait.
    assert.match(page, /A redelivery will NOT fulfil this/)
  })
})

/**
 * Phase 4 — an unresolved exception cannot be hidden.
 *
 * Every financial exception surface on this page is a live query over
 * current state: there is no stored "reviewed" flag, no ageing-out,
 * and no control that dismisses a row. That is the property the whole
 * administrative-visibility claim rests on, so it is asserted rather
 * than assumed — a "mark as reviewed" button added later would look
 * like an improvement and would quietly defeat it.
 */
describe('no action can hide an unresolved financial exception', () => {
  test('the page offers no dismiss, acknowledge or snooze control', () => {
    // Comments may legitimately discuss hiding (the `departed` flag's
    // own comment explains what gating it would have hidden), so the
    // check is against code with comment lines removed.
    const code = page
      .split('\n')
      .filter((l) => !l.trim().startsWith('//') && !l.trim().startsWith('*'))
      .join('\n')
    assert.doesNotMatch(code, /dismiss/i)
    assert.doesNotMatch(code, /acknowledge/i)
    assert.doesNotMatch(code, /snooze/i)
    assert.doesNotMatch(code, /markReviewed|mark_reviewed/i)
  })

  test('every exception surface is a derived filter, not a stored flag', () => {
    // `plan_member_removed` is computed per request from the plan join;
    // `fulfilment_status` is the transaction's own column. Neither is
    // a flag an operator sets, so neither can be set wrongly.
    assert.match(page, /payments\?plan_member_removed=true/)
    assert.match(page, /payments\?fulfilment_status=blocked/)
  })

  test('all six exception types have a surface', () => {
    // 1 blocked fulfilment, 2 mismatched/unverified amount,
    // 3 outstanding cancellation, 4 removed member with a live plan,
    // 5 refund status, 6 payout eligibility.
    assert.match(page, /Blocked — needs attention/)          // 1
    assert.match(page, /Collected amount differs from the agreed/) // 2
    assert.match(page, /Amount not yet verified/)             // 2
    assert.match(page, /Cancellation outstanding/)            // 3
    assert.match(page, /Member removed — plan still live/)    // 4
    assert.match(page, /'refunded',\s*'Refunded'/)            // 5
    assert.match(page, /label="Payout"/)                      // 6
  })
})
