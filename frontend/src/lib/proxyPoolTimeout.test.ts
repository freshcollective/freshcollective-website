import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, test } from 'node:test'

/**
 * FC-API-12 Phase 1 — how the BFF must treat a backend 503.
 *
 * fc-api now answers a database connection-pool timeout with 503 plus
 * `Retry-After` rather than an unattributed 500. Two properties of this
 * proxy make that safe, and both are one careless edit away from being
 * untrue:
 *
 *   1. **It does not retry.** A pool timeout usually means no
 *      connection was obtained and nothing happened — but a handler
 *      that releases and re-acquires mid-request (`_replace_stored_image`,
 *      from the first FC-API-12 fix) can commit, return its connection,
 *      and then be refused the second one. A proxy-level retry of such
 *      a POST would redo committed work. fc-api already withholds
 *      `Retry-After` from unsafe methods; this asserts the proxy has no
 *      retry of its own to be tempted by it.
 *
 *   2. **It passes the backend's status through untouched.** If the
 *      proxy rewrote 503 to 500 or 502, the distinction the backend
 *      change exists to draw — overload versus defect — would be lost
 *      before anyone saw it.
 *
 * Source-shape assertions, matching `proxyBodyHandling.test.ts`: this
 * handler is a Next route that needs a running server and a reachable
 * upstream to exercise, and the properties worth guarding are
 * structural.
 */

const SRC = join(import.meta.dirname, '..')

function readProxy(): string {
  return readFileSync(join(SRC, 'app/api/[...path]/route.ts'), 'utf8')
}

describe('the BFF and a backend pool timeout', () => {
  test('there is exactly one upstream call site, so nothing can be replayed', () => {
    /**
     * The precise form of "does not retry": a retry needs a second
     * upstream call, and there is only one. Counting call sites is
     * stronger than grepping for loop keywords — the one `for` in this
     * file copies `Set-Cookie` headers, which an earlier, blunter
     * version of this test flagged as a retry.
     */
    const source = readProxy()
    const calls = source.match(/\bfetch\(/g) ?? []
    assert.equal(
      calls.length, 1,
      `expected exactly one upstream fetch, found ${calls.length} — `
      + 'confirm a mutating request cannot be sent twice after a 503',
    )
  })

  test('no explicit retry mechanism is configured', () => {
    const source = readProxy()
    assert.ok(
      !/\.retry\(|retries\s*[:=]|maxRetries/.test(source),
      'the proxy gained retry configuration',
    )
  })

  test('the backend status is returned unchanged', () => {
    const source = readProxy()
    assert.ok(
      /status:\s*backendResponse\.status/.test(source),
      'the proxy no longer passes the upstream status through, so a 503 '
      + 'may be being rewritten',
    )
  })

  test('only transport failures are rewritten, never an answered request', () => {
    const source = readProxy()
    // 504 on abort and 502 on unreachable are the proxy's own failures.
    // Both live in the catch branch; a backend that *answered* — including
    // with 503 — must return through the success path above.
    assert.ok(/jsonResponse\(504/.test(source))
    assert.ok(/jsonResponse\(502/.test(source))
    assert.ok(
      !/jsonResponse\(503/.test(source),
      'the proxy now synthesises its own 503, which would be '
      + 'indistinguishable from the backend reporting pool exhaustion',
    )
  })

  test('the proxy timeout still matches the documented race', () => {
    /**
     * fc-api waits up to `pool_timeout` (30s) for a connection; this
     * proxy aborts at `REQUEST_TIMEOUT_MS`. They are currently equal,
     * which means a request refused at the very end of the pool's window
     * races the proxy's abort — the client may see either the backend's
     * 503 or the proxy's 504.
     *
     * Asserted so the equality is a recorded fact rather than a
     * coincidence. Neither value may be raised (an explicit constraint
     * on this work); if either is ever *lowered*, this test should be
     * updated deliberately along with the incident notes.
     */
    const source = readProxy()
    assert.ok(
      /const REQUEST_TIMEOUT_MS = 30_000/.test(source),
      'the proxy request timeout changed — re-check the interaction with '
      + "fc-api's 30s pool_timeout",
    )
  })
})
