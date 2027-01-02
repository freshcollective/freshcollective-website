import { redirect } from 'next/navigation'
import { DEFAULT_RETURN_PATH, isSafeReturnPath } from '@/lib/loginReturn'

import AuthPageShell, { AuthTitleAccent } from '@/components/layout/AuthPageShell'
import LoginForm from './LoginForm'
import { getMe, getPathwayOverview, getSpaceEvent } from '@/lib/serverApi'
import type { PathwayWithSteps, EventDetail } from '@/types/platform'

/**
 * Discriminated shape so the login form can render either
 *   "Log in to continue with <pathway title>"
 * or
 *   "Log in to buy your ticket for <Gathering title>"
 * with a single prop.
 */
// Named for its first two members; it is really "why this person was
// sent to log in". Kept as-is rather than renamed, because the type is
// duplicated in LoginForm and a rename would touch more than this
// change needs to.
export type CheckoutContext =
  | { kind: 'pathway'; pathwayTitle: string }
  | { kind: 'gathering'; gatheringTitle: string }
  | { kind: 'ways-to-connect' }

async function getCheckoutContext(next?: string): Promise<CheckoutContext | null> {
  if (!next) return null

  // Ways to Connect — no title to fetch, so no request. The route
  // redirects here when a signed-out visitor reaches it directly, and
  // this turns a bare login form into an explanation of why.
  if (next === '/ways-to-connect') return { kind: 'ways-to-connect' }

  // Pathway purchase — existing pattern (unchanged).
  const pathwayMatch = next.match(/^\/spaces\/([^/?#]+)\/pathways\/([^/?#]+)\/checkout/)
  if (pathwayMatch) {
    const [, spaceSlug, pathwaySlug] = pathwayMatch
    try {
      const pathway = (await getPathwayOverview(spaceSlug, pathwaySlug)) as PathwayWithSteps | null
      if (!pathway) return null
      return { kind: 'pathway', pathwayTitle: pathway.title }
    } catch {
      return null
    }
  }

  // Standalone Gathering ticket — the buyer clicked "Buy your ticket"
  // while signed out. The return URL round-trips them back to the
  // detail page (see GatheringTicketPurchaseClient.nextForAuth).
  // Trust boundary: we only look up the title for the auth-page copy;
  // no price / access / user state is read from the URL.
  const gatheringMatch = next.match(/^\/spaces\/([^/?#]+)\/events\/([^/?#]+)/)
  if (gatheringMatch) {
    const [, spaceSlug, eventId] = gatheringMatch
    try {
      const event = (await getSpaceEvent(spaceSlug, eventId)) as EventDetail | null
      if (!event) return null
      if (event.booking_access_type !== 'paid_separately') return null
      return { kind: 'gathering', gatheringTitle: event.title }
    } catch {
      return null
    }
  }

  return null
}

/**
 * Login page — uses the shared AuthPageShell (full-bleed Atlas artwork,
 * navy overlay, transparent header, minimal footer). This file owns only
 * the login-specific welcome copy and the login form.
 */
export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string }>
}) {
  const { next } = await searchParams

  // Authoritative "already signed in → forward" check. The middleware
  // deliberately does NOT do this on the strength of a valid JWT
  // signature alone (see ``src/proxyRouting.ts::decide``): a stale
  // JWT for a user that no longer exists would loop back through here
  // when the target page's guard rejected them. ``getMe()`` returns
  // ``null`` on any auth failure (401 / deleted user / backend down),
  // so a stale session simply renders the login form.
  const me = await getMe().catch(() => null)
  // ``isSafeReturnPath`` rather than a leading-slash test. This line
  // used to read ``next.startsWith('/')``, which accepts ``//evil.com``
  // — a protocol-relative URL the browser resolves to another origin.
  // The shared guard also refuses the control characters browsers
  // strip before parsing, which turn ``/<TAB>/evil.com`` into the
  // same thing.
  if (me) redirect(isSafeReturnPath(next) ? next! : DEFAULT_RETURN_PATH)

  const checkoutContext = await getCheckoutContext(next)

  return (
    <AuthPageShell
      welcomeTitle={
        <>
          <AuthTitleAccent>Welcome back</AuthTitleAccent>
          <br />
          to your world.
        </>
      }
      welcomeSubtitle="Return to your Collectives, pathways and Gatherings."
    >
      <LoginForm nextUrl={next} checkoutContext={checkoutContext} />
    </AuthPageShell>
  )
}
