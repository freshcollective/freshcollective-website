import { test, describe } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

import { loginReturnFor, isSafeReturnPath } from './loginReturn.ts'

/**
 * "404 — Page not found" was the wrong answer to "please sign in".
 *
 * EMBODY published 🌟 Free Monthly Challenges, a free Guided
 * Experience. A signed-out visitor who clicked **Begin** landed on
 * ``/spaces/embody/pathways/free-monthly-challenges/start-here`` and was
 * told the page did not exist. The step was there the whole time.
 *
 * Two layers, one root cause — two helpers disagreeing about what
 * "access" means for an anonymous viewer:
 *
 *   * ``compute_pathway_access`` returns ``access_type === 'free'`` for
 *     ``user is None``, so the overview reported ``user_has_access:
 *     true`` to a stranger and the Pathway page took its
 *     "skip-the-overview" shortcut into step one;
 *   * ``get_step`` depends on ``get_current_user`` and 401s a stranger
 *     whatever the Pathway costs.
 *
 * Then ``getStep`` collapsed every non-OK status to ``null`` and the
 * page did ``if (!step) notFound()``, so 401 and 404 were the same value
 * by the time anything could act on them.
 *
 * The gate is unchanged: ``free`` means no payment, never no account.
 * These pin the two things that *did* change — the shortcut asks whether
 * the viewer has a session, and the refusal is rendered as what it is.
 */

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(SRC, p), 'utf8')

const STEP_PAGE = 'app/spaces/[slug]/pathways/[pathway-slug]/[step-slug]/page.tsx'
const PATHWAY_PAGE = 'app/spaces/[slug]/pathways/[pathway-slug]/page.tsx'
const API = 'lib/serverApi.ts'

describe('the step page tells sign-in apart from not-found', () => {
  test('a 401 sends the visitor to log in, not to a 404', () => {
    const src = read(STEP_PAGE)
    assert.match(src, /stepOutcome\.status === 401/)
    assert.match(src, /redirect\(loginReturnFor\(/)
  })

  test('the login redirect is decided before the not-found branch', () => {
    // Order is the whole fix. The missing-step branch first would
    // swallow the 401 again and nothing else here would matter.
    const src = read(STEP_PAGE)
    assert.ok(
      src.indexOf('stepOutcome.status === 401') < src.indexOf('if (!step) {'),
      'the 401 branch must come first',
    )
  })

  test('it brings them back to the step they asked for', () => {
    assert.match(
      read(STEP_PAGE),
      /loginReturnFor\(`\/spaces\/\$\{slug\}\/pathways\/\$\{pathwaySlug\}\/\$\{stepSlug\}`\)/,
    )
  })

  test('a genuinely missing step is still a 404', () => {
    // The fix must not turn every failure into a login loop — and the
    // later "step unavailable" redirect must not swallow the 404
    // either. ``notFound()`` is still the last word when nothing above
    // it applies.
    const src = read(STEP_PAGE)
    const branch = src.slice(src.indexOf('if (!step) {'))
    assert.match(branch, /notFound\(\)/)
  })
})


/**
 * A step that is no longer there, for somebody who may still read the
 * Pathway.
 *
 * Found in live verification: a member keeps the "new step" message a
 * creator sent them, the creator returns that step to draft, and the
 * notification becomes a link to a 404. The notification is history
 * and stays as it is; what changed is where the link lands.
 *
 * Both halves are source contracts because neither is reachable from a
 * unit test: one is a redirect inside a server component, the other is
 * the *absence* of a redirect in another one.
 */
describe('a vanished step lands on its Pathway, not a dead end', () => {
  test('only a 404 redirects — no refusal changes shape', () => {
    // A 401 goes to sign-in above. A 403 — a Pathway not yet bought —
    // still renders as it did: "you need to buy this" is not "this
    // step is unavailable".
    const src = read(STEP_PAGE)
    assert.match(src, /stepOutcome\.status === 404 && overview/)
  })

  test('and only for a viewer who may already read the Pathway', () => {
    // ``overview`` is non-null only then, so the redirect discloses
    // nothing they could not already see.
    const src = read(STEP_PAGE)
    const branch = src.slice(src.indexOf('if (!step) {'))
    assert.ok(
      branch.indexOf('overview') < branch.indexOf('stepUnavailableHref'),
      'the access condition must be checked before redirecting',
    )
  })

  test('the Pathway page does not bounce them straight back out', () => {
    // The shortcut that sends a signed-in member to their next step
    // would carry them past the explanation into a step they never
    // asked for. Suppressed exactly as it is for the success banner.
    const src = read(PATHWAY_PAGE)
    assert.match(src, /!isSuccess && !stepUnavailable/)
  })

  test('and says why they are there', () => {
    const src = read(PATHWAY_PAGE)
    assert.match(src, /STEP_UNAVAILABLE_HEADING/)
    assert.match(src, /STEP_UNAVAILABLE_BODY/)
  })
})

describe('the return path cannot become an open redirect', () => {
  test('a relative step path is kept', () => {
    assert.equal(
      loginReturnFor('/spaces/embody/pathways/free-monthly-challenges/start-here'),
      '/login?next=%2Fspaces%2Fembody%2Fpathways%2Ffree-monthly-challenges%2Fstart-here',
    )
  })

  test('a protocol-relative or backslash host is refused', () => {
    for (const hostile of ['//evil.example', '/\\evil.example', 'https://evil.example']) {
      assert.ok(!isSafeReturnPath(hostile), `${hostile} must not be followed`)
      assert.ok(
        !loginReturnFor(hostile).includes('evil.example'),
        `${hostile} reached the redirect`,
      )
    }
  })
})

describe('the shortcut into step one asks about the session', () => {
  test('it is gated on a session cookie, not on user_has_access alone', () => {
    // user_has_access answers a question about price. For a free
    // Pathway it is true for a stranger, which is correct and is what
    // makes free Pathways publicly discoverable — it is not a promise
    // that the step endpoint will serve them.
    const src = read(PATHWAY_PAGE)
    assert.match(src, /const hasSession = Boolean\(\(await cookies\(\)\)\.get\(SESSION_COOKIE\)\?\.value\)/)
    assert.match(src, /!isComingSoon && hasSession && pathway\.steps\.length > 0/)
  })

  test('a locked Pathway still goes to its public About preview', () => {
    // Unchanged. The restricted case was never broken and must not be
    // disturbed by the free-Pathway fix.
    const src = read(PATHWAY_PAGE)
    assert.match(src, /if \(locked\) \{/)
    assert.match(src, /\/about`\)/)
  })

  test('the knowledge-guide branch got the same treatment', () => {
    // Same endpoint shape, same get_current_user dependency, same
    // notFound() collapse. Latent rather than live — no production
    // Pathway is a Knowledge Guide — so it is fixed, not left.
    const src = read(PATHWAY_PAGE)
    assert.match(src, /guideOutcome\.status === 401/)
    assert.ok(
      src.indexOf('guideOutcome.status === 401') < src.indexOf('if (!guide) notFound()'),
    )
  })
})

describe('the API helpers carry the status', () => {
  test('both outcome helpers report it', () => {
    const src = read(API)
    for (const fn of ['getStepOutcome', 'getKnowledgeGuideOutcome']) {
      assert.match(src, new RegExp(`export const ${fn} = cache\\(`), `${fn} missing`)
    }
    assert.match(src, /status: res\.status, step: null/)
    assert.match(src, /status: res\.status, guide: null/)
  })

  test('a request that never completed reports no status, not a 404', () => {
    // null status is a failure. Reading a dropped connection as "this
    // step does not exist" is the mistake fetchOutcome was written for.
    const src = read(API)
    assert.match(src, /return \{ status: null, step: null \}/)
    assert.match(src, /return \{ status: null, guide: null \}/)
  })

  test('the null-collapsing helpers are gone, not left beside them', () => {
    // Two helpers answering one question is how the page ended up able
    // to tell a visitor the wrong thing.
    const src = read(API)
    assert.ok(
      !/export const getStep = cache/.test(src),
      'getStep still exists and can still collapse a 401',
    )
    assert.ok(
      !/export const getKnowledgeGuide = cache/.test(src),
      'getKnowledgeGuide still exists and can still collapse a 401',
    )
  })

  test('no page still imports the removed helpers', () => {
    for (const page of [STEP_PAGE, PATHWAY_PAGE]) {
      const src = read(page)
      assert.ok(!/\bgetStep\b(?!Outcome)/.test(src.split('\n').filter(l => l.startsWith('import')).join('\n')),
        `${page} imports getStep`)
    }
  })
})
