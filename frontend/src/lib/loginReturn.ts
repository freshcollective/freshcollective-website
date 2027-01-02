/**
 * Sending somebody to sign in, and bringing them back.
 *
 * One definition of "is this a safe place to return to", because the
 * question now has several askers: the Collective layout, the
 * conversation page, and `resolveAuthAction`.
 *
 * On trusting `x-pathname`
 * ------------------------
 * `proxy.ts` sets that header from `request.nextUrl.pathname` with
 * `Headers.set`, which *replaces* anything the client sent — so the
 * value is internally generated, not forwarded. The matcher covers
 * every page route, so it is always present in practice.
 *
 * It is validated here anyway. The cost is a regex; the cost of being
 * wrong is an open redirect, and "the middleware always runs" is the
 * kind of assumption that holds until somebody narrows a matcher.
 */

/** The fallback when there is no usable path to return to. */
export const DEFAULT_RETURN_PATH = '/dashboard'

/**
 * A `next` long enough to be a problem rather than a destination.
 * Real paths are far shorter; the cap exists so a crafted value
 * cannot bloat a URL or a header.
 */
const MAX_RETURN_PATH_LENGTH = 2048

/** ASCII control characters, including TAB, CR and LF. */
const CONTROL_CHARACTERS = /[\u0000-\u001F\u007F]/

/** The characters browsers silently strip out of a URL before parsing. */
const STRIPPED_BY_BROWSERS = /[\t\r\n]/g

/** A leading slash followed by anything a parser might read as a host. */
const SMUGGLED_HOST = /^\/[/\\]/

/**
 * Whether a `next` value may be followed.
 *
 * The canonical definition — `LoginForm`, `SignupForm`, the login and
 * signup pages and `conversationLinks` all defer to this rather than
 * keeping a copy. Four copies is how two of them came to be weaker
 * than the other two.
 *
 * Three rules, and the third is the one that is easy to miss.
 *
 * **A relative path only.** One leading slash. `https://host` has no
 * leading slash and is rejected by that alone.
 *
 * **Not a smuggled host.** `//host` and `/\host` both start with a
 * slash and are read as a host by most parsers — the usual way an
 * open redirect gets through a "relative path" check.
 *
 * **No control characters.** Browsers strip TAB, CR and LF out of a
 * URL *before* parsing it, so `/<TAB>/evil.com` passes a naive
 * leading-slash test and then becomes `//evil.com` in the address
 * bar. The value is also used server-side in a `Location` header,
 * where a newline is worse still. So control characters are refused
 * outright, and the smuggled-host test is run again against the
 * stripped value — belt and braces, because the cost is a regex and
 * the cost of being wrong is somebody's session handed to another
 * origin.
 *
 * A query string is allowed and expected: Creator Studio pages
 * identify their Collective with `?collective=<slug>`, and losing it
 * across a login round-trip is what this guard has to survive rather
 * than prevent. Anything after `?` is inert here — it is read by the
 * destination page, never followed as a URL.
 */
export function isSafeReturnPath(next: string | null | undefined): boolean {
  if (!next) return false
  if (next.length > MAX_RETURN_PATH_LENGTH) return false
  if (CONTROL_CHARACTERS.test(next)) return false
  if (!next.startsWith('/')) return false
  if (SMUGGLED_HOST.test(next)) return false
  return !SMUGGLED_HOST.test(next.replace(STRIPPED_BY_BROWSERS, ''))
}

/**
 * A destination with its query string, when keeping it is safe.
 *
 * `next` used to be a bare pathname everywhere, which quietly dropped
 * everything after `?`. For Creator Studio that is not a detail: its
 * pages have no `[slug]` segment and name their Collective with
 * `?collective=<slug>`, so a creator who signed in on the way to one
 * arrived at the right page for whichever Collective they last had
 * selected.
 *
 * One definition, because two guards need it — the proxy, for a
 * visitor with no session cookie at all, and
 * `requireAuthenticatedUser`, for one whose cookie is present but
 * stale. Those are different code paths to the same login door, and
 * only fixing the first is how an expired session came to lose the
 * Collective while a signed-out one kept it.
 *
 * The combined value is validated as a whole rather than trusted
 * because the path was: a search string is attacker-shaped input even
 * when the path beside it is not. Failing that check falls back to
 * the bare path — losing the query string costs somebody the right
 * Collective, following a bad one costs them their session.
 */
export function appendSearch(
  path: string,
  search: string | null | undefined,
): string {
  if (!search || search === '?') return path
  const combined = `${path}${search.startsWith('?') ? search : `?${search}`}`
  return isSafeReturnPath(combined) ? combined : path
}

/**
 * The login URL that returns somebody to `pathname`.
 *
 * An unsafe or absent path falls back rather than throwing: the point
 * of this call is always to get somebody signed in, and losing their
 * original destination is a smaller harm than an error page.
 */
export function loginReturnFor(
  pathname: string | null | undefined,
  options: { loginPath?: string; fallback?: string } = {},
): string {
  const loginPath = options.loginPath ?? '/login'
  const fallback = options.fallback ?? DEFAULT_RETURN_PATH
  const destination = isSafeReturnPath(pathname) ? pathname! : fallback
  return `${loginPath}?next=${encodeURIComponent(destination)}`
}
