/**
 * Where Stripe sends a member back after membership checkout.
 *
 * Extracted from `SubscribeButton` because it shipped broken and
 * nothing could have caught it: the component is `.tsx`, the test
 * runner only collects `src/**\/*.test.ts`, and the two strings were
 * built inline. They are the only part of that component with rules
 * worth asserting, so they live here where a test can reach them.
 *
 * What went wrong, on 26 December, for the first person to buy through
 * the eligibility-gated joining page:
 *
 *     const back = returnTo ?? `${origin}/checkout/membership?...`
 *     success_url: `${back}&checkout=complete`
 *
 * `JoinOfferClient` passes `returnTo="/spaces/<slug>/join"`, a path.
 * The `??` branch skipped the origin entirely, so Stripe was handed
 * `/spaces/<slug>/join&checkout=complete` and answered HTTP 400
 * `url_invalid` — which surfaced to the member as a bare "We couldn't
 * start checkout."
 *
 * Two faults in that one line, and the second outlives the first:
 * the URL was relative, *and* the separator was wrong. `&` is only
 * correct because the default branch already carries `?collective=`;
 * appended to a bare path it puts `checkout=complete` in the path
 * rather than the query. Both are gone here — `URL` resolves the
 * origin and `searchParams` picks the separator, so neither can be
 * got wrong by hand again.
 *
 * The same absolutise-in-the-component pattern every working checkout
 * already uses: `PurchaseScheduleButton` does
 * `${window.location.origin}${returnBase}`, `AcquireOffering` and
 * `CheckoutButton` do `origin + pathname`.
 */

/** Where Stripe sends a member who completed payment. */
function confirmationPage(origin: string, slug: string): string {
  const u = new URL('/checkout/membership', origin)
  u.searchParams.set('collective', slug)
  return u.toString()
}

function withOutcome(url: string, outcome: string): string {
  const u = new URL(url)
  u.searchParams.set('checkout', outcome)
  return u.toString()
}

export interface MembershipCheckoutUrls {
  successUrl: string
  cancelUrl: string
}

/**
 * Build the pair Stripe requires.
 *
 * `successUrl` is **always** the shared membership confirmation page,
 * whatever `returnTo` says. That page is the only surface that waits
 * for the webhook to activate the membership before claiming anything
 * — it polls, shows "processing", and only then offers the way into
 * the Collective. Sending a buyer straight back to the page they came
 * from would show them a joining offer they have just paid for,
 * because activation has not landed yet.
 *
 * `cancelUrl` is where `returnTo` applies: somebody who abandons
 * checkout should land back where they started, with their
 * eligibility untouched — abandoning spends nothing, which is the
 * rule `collective_membership_eligibility` already enforces.
 *
 * `returnTo` is a developer-supplied prop, not user input, and is
 * resolved against `origin` so a path and a full URL both work.
 */
export function membershipCheckoutUrls(
  origin: string,
  slug: string,
  returnTo?: string | null,
): MembershipCheckoutUrls {
  const confirmation = confirmationPage(origin, slug)
  const back = returnTo
    ? new URL(returnTo, origin).toString()
    : confirmation

  return {
    successUrl: withOutcome(confirmation, 'complete'),
    cancelUrl: withOutcome(back, 'cancelled'),
  }
}
