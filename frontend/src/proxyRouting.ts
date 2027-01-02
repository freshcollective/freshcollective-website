/**
 * Pure routing logic for the proxy (middleware).
 *
 * Extracted from ``proxy.ts`` so it can be unit-tested without pulling
 * in ``next/server``. The proxy's runtime shim in ``proxy.ts`` composes
 * these helpers with the request cookie and issues the redirect.
 *
 * The single most important invariant enforced here:
 *
 *   ``/admin/login`` is a PUBLIC auth page, even though it sits under
 *   the ``/admin`` protected prefix. Auth-route matching happens BEFORE
 *   protected-prefix matching so the admin door is always reachable.
 */

// Relative, not the ``@/`` alias: this module is imported directly by
// ``proxyRouting.test.ts`` under node's own test runner, which has no
// bundler to resolve path aliases.
import { appendSearch } from './lib/loginReturn.ts'

/**
 * Collective routes are no longer gated here.
 *
 * The proxy sees only the shape of a URL. Since migration 137 the
 * answer depends on the Collective: one may publish its Gatherings to
 * everyone while another keeps them for members holding active
 * access, and ``/spaces/x/events`` looks identical in both. A
 * path-shape allowlist cannot express that, and while it tried, it
 * was wrong in both directions at once — it sent signed-out visitors
 * to /login for Gatherings the API served anonymously, and let
 * ``/pathways`` through for Collectives that wanted it closed.
 *
 * Two authorities deciding one question is the failure mode this
 * codebase keeps rediscovering, so there is now one: every Collective
 * page resolves its own area access server-side via
 * ``SpaceResponse.area_access`` and calls ``notFound()``, and every
 * API endpoint behind it refuses independently. Both answer 404
 * rather than redirecting, so a refusal never confirms that an area
 * exists — and nothing paints before disappearing.
 *
 * Unconditionally-private roots (/dashboard, /admin, /creator*,
 * /settings, /profile, /onboarding) keep their proxy protection,
 * where a URL's shape really is the whole answer.
 */
/**
 * The one exception, and why it is not a reversal of the above.
 *
 * ``/spaces/{slug}/messages`` is a member's private correspondence.
 * Unlike Gatherings or Pathways, it is not configurable: the platform
 * fixes it at members-only, and the backend says so in one value —
 * ``AREA_MESSAGES: (POLICY_MEMBERS,)`` in ``app/spaces/area_policies.py``,
 * a single-element tuple, which that file defines as "fixed: a creator
 * cannot change it and the Creator Studio panel does not offer it".
 *
 * So this is not a second authority guessing at a per-Collective
 * answer. It is the case the note above sets aside — "unconditionally
 * private … where a URL's shape really is the whole answer" — and it
 * belongs with ``/dashboard`` and ``/settings``, not with the areas
 * whose access only the API can know.
 *
 * What it fixes: a member following a direct-message link from their
 * email while signed out. The page's own
 * ``requireAuthenticatedUser()`` would send them to login and back,
 * but it never ran — ``spaces/[slug]/layout.tsx`` resolves the
 * Collective first, gets nothing for a private one viewed
 * anonymously, and calls ``notFound()``. The member saw "page not
 * found" where their conversation should have been.
 *
 * It also closes a disclosure that existed before it: anonymous
 * visitors used to get 307 on a public Collective's messages URL and
 * 404 on a private one, which told them which was which. Now both
 * redirect to login, and nothing is learned before signing in.
 *
 * Authenticated visitors are untouched. They pass through exactly as
 * before, to the same layout and the same ``notFound()`` — a signed-in
 * non-member gains nothing here.
 */
const SPACE_MESSAGES_URL = /^\/spaces\/[^/?#]+\/messages(?:\/|$)/

/**
 * Conversations, for the same reason and with the same history.
 *
 * The note above was written about direct messages, and every word of
 * it applied to Conversations too — it just had not happened yet. A
 * creator-post notification email's **View Conversation** button
 * opened "page not found" for a recipient who was signed out, because
 * ``spaces/[slug]/layout.tsx`` resolves the Collective first, gets
 * nothing for a non-public one viewed anonymously, and calls
 * ``notFound()`` before the page can offer anybody the door.
 *
 * It also closes the same disclosure: a page-level redirect alone
 * answered 307 on a public Collective's conversation URL and 404 on a
 * private one, which tells an anonymous visitor which is which.
 *
 * Conversations is a members-only area for every Collective, so the
 * URL's shape genuinely is the whole answer and this belongs here
 * rather than with the areas only the API can rule on. Authenticated
 * visitors are untouched: a signed-in non-member reaches the same
 * ``notFound()`` as before.
 */
const SPACE_COMMUNITY_URL = /^\/spaces\/[^/?#]+\/community(?:\/|$)/

function isSpacesRouteProtected(pathname: string): boolean {
  return SPACE_MESSAGES_URL.test(pathname) || SPACE_COMMUNITY_URL.test(pathname)
}

/**
 * Public authentication routes — reachable while signed out. Match is
 * exact-path (with optional trailing slash), never prefix, so an
 * accidentally-named descendant route can never leak past the auth
 * guard.
 */
const AUTH_ROUTES: ReadonlySet<string> = new Set([
  '/login',
  '/signup',
  '/forgot-password',
  '/reset-password',
  '/admin/login',
])

/**
 * Protected top-level roots. Matched with a segment-boundary check
 * (``pathname === prefix`` or ``pathname.startsWith(prefix + '/')``) so
 * we never treat ``/creatorstudio`` as a member of ``/creator``.
 *
 * ``/creator`` and ``/creator-studio`` are separate top-level roots and
 * both appear here explicitly.
 */
const PROTECTED_PREFIXES: readonly string[] = [
  '/dashboard',
  '/admin',
  '/creator',
  '/creator-studio',
  '/profile',
  '/settings',
  '/onboarding',
]

function normalize(pathname: string): string {
  return pathname !== '/' && pathname.endsWith('/') ? pathname.slice(0, -1) : pathname
}

export function isAuthRoute(pathname: string): boolean {
  return AUTH_ROUTES.has(normalize(pathname))
}

export function isProtectedRoute(pathname: string): boolean {
  const p = normalize(pathname)
  // Auth pages are never protected, even when they sit under a
  // protected prefix (e.g. /admin/login lives under /admin).
  if (AUTH_ROUTES.has(p)) return false
  if (p === '/spaces' || p.startsWith('/spaces/')) {
    return isSpacesRouteProtected(p)
  }
  return PROTECTED_PREFIXES.some((prefix) => p === prefix || p.startsWith(prefix + '/'))
}

/** Login destination for a given protected pathname. */
export function loginPathFor(pathname: string): string {
  const p = normalize(pathname)
  return p === '/admin' || p.startsWith('/admin/') ? '/admin/login' : '/login'
}

/**
 * Restrict the ``next`` parameter so the admin door cannot bounce a
 * caller into a non-admin URL. Non-admin ``next`` values pass through
 * unchanged; the target auth page validates them again.
 */
export function safeNextFor(loginPath: string, pathname: string): string {
  if (loginPath !== '/admin/login') return pathname
  return pathname === '/admin' || pathname.startsWith('/admin/') ? pathname : '/admin'
}

/**
 * If ``pathname`` is a legacy Creator Studio URL of the form
 * ``/creator/spaces/[slug]/…``, return the slug so the proxy can sync
 * the active-collective cookie to match. Otherwise ``null``.
 *
 * The URL is authoritative on these routes — the page renders content
 * for the slug in ``params``, so the sidebar (which reads the cookie)
 * MUST agree. Without this sync, opening a bookmarked link, following
 * a link from Your World that targets a non-active collective, or
 * arriving from Build Your Collective all leave the sidebar showing
 * a different collective from the page.
 */
const CREATOR_SPACE_URL = /^\/creator\/spaces\/([^/?#]+)(?:\/|$)/

export function extractCreatorSpaceSlug(pathname: string): string | null {
  const match = pathname.match(CREATOR_SPACE_URL)
  return match ? match[1] : null
}

/**
 * The Creator Studio equivalent, for routes that carry no slug.
 *
 * ``/creator-studio/people`` and its siblings resolve their collective
 * from the active-collective cookie rather than from ``params`` —
 * there is no ``[slug]`` segment to read. That is fine when somebody
 * navigates there from the sidebar, and wrong when they arrive from a
 * link about a *specific* collective: a creator who runs two and has
 * the other one selected lands on the wrong People page.
 *
 * A notification email is exactly that kind of link. So those links
 * carry ``?collective=<slug>`` and this names it, letting the proxy
 * sync the cookie the same way it already does for a path slug. Same
 * mechanism, same cookie, same reason — the link is authoritative
 * about which collective it is about, and nothing else in the request
 * knows.
 *
 * Narrowed to ``/creator-studio`` deliberately: a query parameter that
 * could rewrite the active collective from anywhere is a wider thing
 * than this needs to be.
 *
 * This grants nothing. ``getActiveCreatorSpace`` resolves the cookie
 * against the caller's *own* collectives and falls back to their first
 * one when the slug is not among them, so an unrecognised or
 * hand-edited slug selects nothing it should not — and every page
 * behind it still guards with ``_get_managed_space`` on the API side.
 */
const CREATOR_STUDIO_URL = /^\/creator-studio(?:\/|$)/

export function extractActiveSpaceSlug(
  pathname: string,
  searchParams?: URLSearchParams,
): string | null {
  const fromPath = extractCreatorSpaceSlug(pathname)
  if (fromPath) return fromPath
  if (!CREATOR_STUDIO_URL.test(pathname)) return null
  const slug = searchParams?.get('collective')?.trim()
  // Slug shape only — the value lands in a cookie, so it must not be
  // able to carry a path separator or anything else structural.
  return slug && /^[a-z0-9][a-z0-9-]{0,99}$/i.test(slug) ? slug : null
}

/**
 * The destination to return somebody to after they sign in — the path
 * plus its query string, when keeping the query string is safe.
 *
 * ``next`` used to be the bare pathname, which quietly dropped
 * everything after ``?``. That is not a detail for Creator Studio:
 * its pages have no ``[slug]`` segment and identify their Collective
 * with ``?collective=<slug>``, so a creator who was signed out when
 * they opened a notification arrived at the right *page* for the
 * wrong *Collective* — whichever they happened to have selected last.
 *
 * Two conditions, both necessary.
 *
 * ``safeNext === pathname`` — ``safeNextFor`` rewrites the admin door
 * to a different path when the target is not an admin one, and a
 * query string belonging to the original has no business travelling
 * to a destination that replaced it.
 *
 * ``isSafeReturnPath`` — the combined value is validated as a whole,
 * by the same guard the login and signup pages apply before
 * following it. A search string is attacker-shaped input, so it is
 * checked here rather than assumed benign because the path was.
 * Failing that check falls back to the bare path: losing the query
 * string costs somebody the right Collective, and following a bad
 * one costs them their session.
 */
export function nextWithSearch(
  safeNext: string,
  pathname: string,
  search?: string,
): string {
  if (safeNext !== pathname) return safeNext
  return appendSearch(safeNext, search)
}

/**
 * Pure routing decision for a given (pathname, authenticated) pair.
 * Exported for unit testing.
 *
 * ``search`` is optional so every existing caller and test keeps
 * working; when given, it is preserved into ``next`` under the rules
 * in ``nextWithSearch``.
 */
export type ProxyDecision =
  | { action: 'next' }
  | { action: 'redirect'; to: string; next?: string }

export function decide(
  pathname: string,
  authenticated: boolean,
  search?: string,
): ProxyDecision {
  const protectedRoute = isProtectedRoute(pathname)

  if (protectedRoute && !authenticated) {
    const to = loginPathFor(pathname)
    const safeNext = safeNextFor(to, pathname)
    return {
      action: 'redirect',
      to,
      next: nextWithSearch(safeNext, pathname, search),
    }
  }

  // Auth routes (``/login``, ``/signup``, ``/admin/login``, …) are ALWAYS
  // allowed through. The "already-signed-in → forward" redirect was
  // previously done here on the strength of a valid JWT signature alone,
  // which is unsafe: a JWT signed for a user that no longer exists (test
  // rollback, deleted account) would be bounced to ``/dashboard``, where
  // the layout's authoritative ``requireAuthenticatedUser`` check fails
  // and sends the caller back to ``/login`` — a loop the browser stops
  // with "The page isn't redirecting properly."
  //
  // Instead, the auth pages themselves call ``getMe()`` (authoritative)
  // and forward only when a live user actually exists. ``/admin/login``
  // has done this since it shipped; ``/login`` and ``/signup`` now do
  // the same.
  return { action: 'next' }
}
