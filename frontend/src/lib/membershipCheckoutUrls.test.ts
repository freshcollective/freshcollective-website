import { describe, it } from 'node:test'
import assert from 'node:assert/strict'

import { membershipCheckoutUrls } from './membershipCheckoutUrls.ts'

const ORIGIN = 'https://freshcollective.au'
const SLUG = 'moonlit-circle'

describe('the default branch — About page, no returnTo', () => {
  it('sends a completed checkout to the confirmation page', () => {
    const { successUrl } = membershipCheckoutUrls(ORIGIN, SLUG)
    assert.equal(
      successUrl,
      'https://freshcollective.au/checkout/membership'
        + '?collective=moonlit-circle&checkout=complete',
    )
  })

  it('sends an abandoned checkout to the same page', () => {
    const { cancelUrl } = membershipCheckoutUrls(ORIGIN, SLUG)
    assert.equal(
      cancelUrl,
      'https://freshcollective.au/checkout/membership'
        + '?collective=moonlit-circle&checkout=cancelled',
    )
  })
})

describe('the returnTo branch — the joining page', () => {
  const RETURN_TO = `/spaces/${SLUG}/join`

  it('still sends a completed checkout to the confirmation page', () => {
    // Not back to the joining offer: that page would show an offer
    // they have just paid for, because activation has not landed yet.
    const { successUrl } = membershipCheckoutUrls(ORIGIN, SLUG, RETURN_TO)
    assert.equal(
      successUrl,
      'https://freshcollective.au/checkout/membership'
        + '?collective=moonlit-circle&checkout=complete',
    )
  })

  it('sends an abandoned checkout back to the joining offer', () => {
    const { cancelUrl } = membershipCheckoutUrls(ORIGIN, SLUG, RETURN_TO)
    assert.equal(
      cancelUrl,
      'https://freshcollective.au/spaces/moonlit-circle/join'
        + '?checkout=cancelled',
    )
  })
})

describe('what Stripe rejected on 26 December', () => {
  const RETURN_TO = `/spaces/${SLUG}/join`

  it('every URL is absolute', () => {
    // Stripe answered HTTP 400 url_invalid because success_url was
    // the bare path `/spaces/<slug>/join&checkout=complete`.
    for (const returnTo of [undefined, RETURN_TO]) {
      const { successUrl, cancelUrl } =
        membershipCheckoutUrls(ORIGIN, SLUG, returnTo)
      for (const url of [successUrl, cancelUrl]) {
        assert.ok(
          url.startsWith('https://'),
          `Stripe refuses a relative URL: ${url}`,
        )
        assert.equal(new URL(url).origin, ORIGIN)
      }
    }
  })

  it('the outcome is a query parameter, not part of the path', () => {
    // The second fault, which outlives the first: `&` appended to a
    // bare path puts `checkout=complete` in the path.
    const { cancelUrl } = membershipCheckoutUrls(ORIGIN, SLUG, RETURN_TO)
    const u = new URL(cancelUrl)
    assert.equal(u.pathname, '/spaces/moonlit-circle/join')
    assert.equal(u.searchParams.get('checkout'), 'cancelled')
  })

  it('never produces a doubled separator', () => {
    for (const returnTo of [undefined, RETURN_TO, '/spaces/x/join?a=1']) {
      const { successUrl, cancelUrl } =
        membershipCheckoutUrls(ORIGIN, SLUG, returnTo)
      for (const url of [successUrl, cancelUrl]) {
        assert.ok(!url.includes('??'), url)
        assert.ok(!url.includes('&&'), url)
        assert.equal((url.match(/\?/g) ?? []).length, 1, url)
      }
    }
  })

  it('keeps a query string the caller already supplied', () => {
    const { cancelUrl } =
      membershipCheckoutUrls(ORIGIN, SLUG, '/spaces/x/join?from=email')
    const u = new URL(cancelUrl)
    assert.equal(u.searchParams.get('from'), 'email')
    assert.equal(u.searchParams.get('checkout'), 'cancelled')
  })

  it('the confirmation page can read the Collective back', () => {
    // /checkout/membership redirects to /settings/membership without
    // it, so a lost `collective` would strand the buyer.
    const { successUrl } = membershipCheckoutUrls(ORIGIN, SLUG)
    assert.equal(new URL(successUrl).searchParams.get('collective'), SLUG)
  })
})
