import { NextResponse, type NextRequest } from 'next/server'
import { SESSION_COOKIE } from '@/lib/session'
import { ACTIVE_SPACE_COOKIE } from '@/lib/activeSpaceCookie'
import { decide, extractActiveSpaceSlug } from '@/proxyRouting'
import { recordPageDisconnect, recordPageRequest } from '@/lib/memoryTelemetry'

/**
 * Count the page request, and the client that gives up on it.
 *
 * Middleware is the only supported place that sees every page route:
 * its matcher already covers them, and the alternative — a custom
 * server or a patched framework internal — is excluded. The counters
 * it can produce are arrivals and disconnects; it returns before the
 * page renders, so completions and bytes are out of reach and are
 * deliberately not approximated.
 *
 * Wrapped whole, because this is routing. Every visitor's navigation
 * passes through here, and an instrument that can throw is worse than
 * no instrument: a missing counter costs a diagnostic, a thrown error
 * costs the page. ``request.signal`` is observed and never used to
 * cancel anything.
 */
function observe(request: NextRequest, pathname: string): void {
  try {
    recordPageRequest(pathname)
    request.signal.addEventListener('abort', recordPageDisconnect, { once: true })
  } catch {
    // A counter is not worth a redirect loop.
  }
}

export async function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl
  observe(request, pathname)
  // Presence-only auth check (SEC-002). The authoritative session check
  // lives in ``requireAuthenticatedUser`` on the backend side via
  // ``/api/auth/me``; the middleware only needs to know whether a
  // session cookie is present so it can route unauthenticated visitors
  // to the correct login door. This removes the dependency on the JWT
  // signing secret from fc-web.
  const authenticated = !!request.cookies.get(SESSION_COOKIE)?.value

  // The search is passed so a signed-out visitor keeps their whole
  // destination across the login round-trip, not only its path. See
  // ``nextWithSearch`` — Creator Studio identifies its Collective
  // with ``?collective=``, so dropping the query string sent a
  // creator to the right page for the wrong Collective.
  const decision = decide(pathname, authenticated, request.nextUrl.search)
  if (decision.action === 'next') {
    // Expose the request pathname to server components via a request
    // header. App Router does not give layouts/pages the current
    // pathname directly; the admin layout needs it to skip its auth
    // guard for /admin/login (otherwise the layout would redirect the
    // login page back to itself in a loop).
    const forwardHeaders = new Headers(request.headers)
    forwardHeaders.set('x-pathname', pathname)
    // The search travels separately rather than being folded into
    // ``x-pathname``, because two layouts compare that header to an
    // exact route (``/admin/login``, the Collective pages) and a
    // query string would break the comparison.
    //
    // ``requireAuthenticatedUser`` reads both. It is the guard that
    // catches a *stale* session — one whose cookie is present, so the
    // presence-only check above waves it through, and which the
    // backend then rejects. Without the search, an expired session
    // lost the Collective while a signed-out one kept it: same door,
    // two code paths, and only one of them fixed.
    forwardHeaders.set('x-search', request.nextUrl.search)

    // Active-collective sync — the URL is authoritative on
    // /creator/spaces/[slug], and on /creator-studio/… via
    // ?collective=<slug> for the pages that have no slug segment of
    // their own. The sidebar identifies the active collective from the
    // cookie while the page identifies it from the URL; when they
    // disagree, the sidebar shows a different collective from the
    // page — or, on Creator Studio, the page itself shows the wrong
    // one. We rewrite the request cookie so the layout renders THIS
    // request with the correct slug, and set a response cookie so the
    // browser stays in sync for every subsequent navigation.
    const urlSlug = extractActiveSpaceSlug(pathname, request.nextUrl.searchParams)
    const cookieSlug = request.cookies.get(ACTIVE_SPACE_COOKIE)?.value
    if (urlSlug && urlSlug !== cookieSlug) {
      request.cookies.set(ACTIVE_SPACE_COOKIE, urlSlug)
      const response = NextResponse.next({ request: { headers: forwardHeaders } })
      response.cookies.set(ACTIVE_SPACE_COOKIE, urlSlug, {
        path: '/',
        maxAge: 60 * 60 * 24,
        sameSite: 'lax',
      })
      return response
    }

    return NextResponse.next({ request: { headers: forwardHeaders } })
  }

  const url = new URL(decision.to, request.url)
  if (decision.next) url.searchParams.set('next', decision.next)
  return NextResponse.redirect(url)
}

export const config = {
  matcher: [
    '/((?!api/|_next/static|_next/image|favicon\\.ico|.*\\.(?:svg|png|jpg|jpeg|gif|webp|ico)$).*)',
  ],
}
