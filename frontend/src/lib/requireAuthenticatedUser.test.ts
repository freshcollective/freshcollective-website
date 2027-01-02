/**
 * Unit tests for the pure auth-decision function.
 *
 * The runtime wrapper `requireAuthenticatedUser` collects two inputs
 * (cookie present, live user profile from the backend) and passes them
 * to `resolveAuthAction`. All the branching lives in the pure function
 * so this test file can exercise every path without mocking
 * `next/headers` or `next/navigation`.
 *
 * Run with the built-in Node test runner:
 *
 *     node --experimental-strip-types --test src/lib/requireAuthenticatedUser.test.ts
 */

import { strict as assert } from 'node:assert'
import { describe, test } from 'node:test'
// @ts-expect-error - Node-native import path
import { resolveAuthAction } from './resolveAuthAction.ts'
// @ts-expect-error - Node-native import path
import { appendSearch } from './loginReturn.ts'
import { readFileSync } from 'node:fs'
// @ts-expect-error - Node-native import path
import type { UserProfile } from '../types/platform.ts'

const FAKE_USER: UserProfile = {
  id: 'user_abc123',
  email: 'test@example.com',
  name: 'Test Name',
  role: 'user',
  bio: null,
  display_name: null,
  profile_tagline: null,
  avatar_url: null,
  is_public: true,
  has_completed_onboarding: false,
  has_completed_creator_onboarding: false,
  interests: [],
}


describe('resolveAuthAction — the failure modes all redirect', () => {
  test('no cookie → redirect with next preserved', () => {
    const out = resolveAuthAction({
      hasToken: false, user: null,
      pathname: '/dashboard', loginPath: '/login',
    })
    assert.deepEqual(out, {
      action: 'redirect',
      to: '/login?next=%2Fdashboard',
    })
  })

  test('cookie present but backend returned no user → redirect', () => {
    // Covers the whole "cookie exists but is not usable" family under
    // one branch: forged cookie, expired signature, deleted user, or
    // suspended account all surface as ``user === null`` from the
    // backend's authoritative ``/api/auth/me``. The middleware alone
    // cannot catch this; the guard must.
    const out = resolveAuthAction({
      hasToken: true, user: null,
      pathname: '/dashboard', loginPath: '/login',
    })
    assert.deepEqual(out, {
      action: 'redirect',
      to: '/login?next=%2Fdashboard',
    })
  })

  test('valid session + live user → render (never redirect)', () => {
    const out = resolveAuthAction({
      hasToken: true, user: FAKE_USER,
      pathname: '/dashboard', loginPath: '/login',
    })
    assert.deepEqual(out, { action: 'render', user: FAKE_USER })
  })
})


describe('resolveAuthAction — next parameter is preserved across every protected pathname', () => {
  for (const pathname of [
    '/dashboard',
    '/profile',
    '/settings/notifications',
    '/creator-studio',
    '/creator-studio/collective',
    '/creator-studio/pathways',
    '/onboarding',
    '/creator-onboarding',
    '/notifications',
    '/world',
    '/build-your-collective',
  ]) {
    test(`redirects preserve next=${pathname}`, () => {
      const out = resolveAuthAction({
        hasToken: false, user: null,
        pathname, loginPath: '/login',
      })
      assert.equal(out.action, 'redirect')
      if (out.action !== 'redirect') return
      assert.equal(
        out.to,
        `/login?next=${encodeURIComponent(pathname)}`,
      )
    })
  }

  test('pathnames with query-shaped characters are encoded', () => {
    const out = resolveAuthAction({
      hasToken: false, user: null,
      pathname: '/spaces/foo/pathways/bar/steps/1',
      loginPath: '/login',
    })
    assert.deepEqual(out, {
      action: 'redirect',
      to: '/login?next=%2Fspaces%2Ffoo%2Fpathways%2Fbar%2Fsteps%2F1',
    })
  })
})


describe('resolveAuthAction — admin login door is honoured for /admin/* paths', () => {
  test('admin path with no cookie → /admin/login?next=/admin/…', () => {
    const out = resolveAuthAction({
      hasToken: false, user: null,
      pathname: '/admin/users/abc',
      loginPath: '/admin/login',
    })
    assert.deepEqual(out, {
      action: 'redirect',
      to: '/admin/login?next=%2Fadmin%2Fusers%2Fabc',
    })
  })

  test('admin path with stale cookie / no live user → /admin/login?next=/admin/…', () => {
    // A stale cookie for a deleted admin must not render admin chrome.
    // The layout bounces through /admin/login, not through /login.
    const out = resolveAuthAction({
      hasToken: true, user: null,
      pathname: '/admin/dashboard',
      loginPath: '/admin/login',
    })
    assert.deepEqual(out, {
      action: 'redirect',
      to: '/admin/login?next=%2Fadmin%2Fdashboard',
    })
  })
})


describe('resolveAuthAction — happy path returns the user for every role', () => {
  for (const role of ['user', 'creator', 'admin']) {
    test(`role=${role} is returned unchanged (role-based gating is a layer above)`, () => {
      const user = { ...FAKE_USER, role }
      const out = resolveAuthAction({
        hasToken: true, user,
        pathname: '/dashboard', loginPath: '/login',
      })
      assert.deepEqual(out, { action: 'render', user })
    })
  }
})


describe('the stale-session door keeps the Collective too', () => {
  // Two guards lead to the same login page and they fail differently.
  //
  // No session cookie at all → the proxy redirects, and ``decide``
  // carries the search.
  //
  // A cookie that is *present but stale* → the proxy's presence-only
  // check waves it through, the page renders, the backend rejects it
  // and ``requireAuthenticatedUser`` redirects. That path builds its
  // ``next`` from the ``x-pathname`` header, which is a bare path.
  //
  // So an expired session lost the Collective while a signed-out one
  // kept it. The proxy now also forwards ``x-search`` and the guard
  // combines them through ``appendSearch``.

  test('the proxy forwards the search for the guard to read', () => {
    const source = readFileSync('src/proxy.ts', 'utf8')
    assert.ok(
      /forwardHeaders\.set\('x-search', request\.nextUrl\.search\)/.test(source),
      'x-search is no longer forwarded — an expired session would lose '
        + 'the Collective while a signed-out one keeps it',
    )
  })

  test('the guard combines the two headers', () => {
    const source = readFileSync('src/lib/requireAuthenticatedUser.ts', 'utf8')
    assert.ok(source.includes("h.get('x-search')"), 'x-search is not read')
    assert.ok(source.includes('appendSearch('), 'the search is not validated')
  })

  test('x-pathname stays a bare path', () => {
    // Two layouts compare it to an exact route; folding the search
    // into it would break those comparisons, which is why the search
    // travels in a header of its own.
    const source = readFileSync('src/proxy.ts', 'utf8')
    assert.ok(/forwardHeaders\.set\('x-pathname', pathname\)/.test(source))
  })

  test('the combined destination is what resolveAuthAction redirects to', () => {
    const next = appendSearch('/creator-studio/people', '?collective=embody')
    const d = resolveAuthAction({
      hasToken: true, user: null, pathname: next, loginPath: '/login',
    })
    assert.equal(d.action, 'redirect')
    assert.equal(
      d.to,
      '/login?next=' + encodeURIComponent('/creator-studio/people?collective=embody'),
    )
  })
})


describe('appendSearch — one definition, used by both guards', () => {
  test('the ordinary case', () => {
    assert.equal(
      appendSearch('/creator-studio/people', '?collective=embody'),
      '/creator-studio/people?collective=embody',
    )
  })

  test('nothing to append', () => {
    assert.equal(appendSearch('/x', ''), '/x')
    assert.equal(appendSearch('/x', '?'), '/x')
    assert.equal(appendSearch('/x', null), '/x')
    assert.equal(appendSearch('/x', undefined), '/x')
  })

  test('a leading ? is added when missing and never doubled', () => {
    assert.equal(appendSearch('/x', 'a=1'), '/x?a=1')
    assert.equal(appendSearch('/x', '?a=1'), '/x?a=1')
  })

  test('a search that makes the whole value unsafe is dropped', () => {
    for (const evil of ['?a=\t', '?a=\n', '?a=\r', '?a=\u0000']) {
      assert.equal(appendSearch('/x', evil), '/x', JSON.stringify(evil))
    }
  })

  test('an absurd length is dropped rather than carried', () => {
    assert.equal(appendSearch('/x', '?a=' + 'y'.repeat(4000)), '/x')
  })

  test('the path is returned unchanged when it is itself unsafe', () => {
    // Defence in depth: the callers only pass proxy-generated paths,
    // but a bad path must not be made worse by appending to it.
    assert.equal(appendSearch('//evil.com', '?a=1'), '//evil.com')
  })
})
