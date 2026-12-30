import { test, describe } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  ALREADY_HAVE_ACCOUNT,
  LOG_IN_LABEL,
  freeInclusionCopy,
  primaryJoinLabel,
  publicJoinCta,
} from './publicJoinCta.ts'

/**
 * A logged-out visitor arriving from an external link.
 *
 * The pages they land on are the ones most likely to be read by
 * somebody who has never used Fresh Collective, and every one of them
 * used to say "Sign in" — an instruction that reader cannot follow.
 *
 * These cover the decision itself. The surfaces that consume it are
 * asserted against source at the bottom, the same way the other
 * public-copy contracts in this directory are.
 */

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(SRC, p), 'utf8')
const code = (p: string) => read(p)
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/^\s*\/\/.*$/gm, '')

describe('a logged-out new visitor is offered an account first', () => {
  test('a free Collective', () => {
    assert.equal(primaryJoinLabel('collective', false), 'Join free')
  })

  test('a free Pathway', () => {
    assert.equal(primaryJoinLabel('pathway', false), 'Join free to begin')
  })

  test('a free Gathering and a free Series both say book', () => {
    assert.equal(primaryJoinLabel('gathering', false), 'Join free to book')
    assert.equal(primaryJoinLabel('series', false), 'Join free to book')
  })

  test('the secondary action is always offered, never hidden', () => {
    const cta = publicJoinCta({
      kind: 'collective', destination: '/spaces/x/about', isPaid: false,
    })
    assert.equal(cta.secondaryPrompt, ALREADY_HAVE_ACCOUNT)
    assert.equal(cta.secondaryLabel, LOG_IN_LABEL)
    assert.match(cta.secondaryHref, /^\/login\?next=/)
  })
})

describe('a paid thing is never described as free', () => {
  // The account is free. That is not a statement about the
  // Collective, and it is certainly not one about the experience.
  for (const kind of ['collective', 'pathway', 'gathering', 'series'] as const) {
    test(`${kind}`, () => {
      const label = primaryJoinLabel(kind, true)
      assert.equal(label, 'Create a free account to continue')
      assert.ok(
        !/^Join free/.test(label),
        'a paid experience is being offered as a free join',
      )
    })
  }

  test('"free" survives only as a description of the account', () => {
    const label = primaryJoinLabel('pathway', true)
    assert.match(label, /free account/)
  })
})

describe('restricted admission changes what the button may promise', () => {
  test('invite only promises nothing the visitor may not hold', () => {
    // Signed out we do not know who they are, so "to accept" would
    // assume an invitation that may not exist. The Collective's
    // admission model is not the viewer's standing in it.
    const label = primaryJoinLabel('collective', false, 'invite_only')
    assert.equal(label, 'Create a free account')
    assert.ok(!/Join free/.test(label))
    assert.ok(!/accept/i.test(label), 'implies an invitation we cannot see')
  })

  test('a private Collective names the request, not the joining', () => {
    const label = primaryJoinLabel('pathway', false, 'request_access')
    assert.equal(label, 'Create a free account to request access')
  })

  test('a paid restricted Collective still leads with the cost', () => {
    // Being invited does not make it free; the fee outranks the
    // restriction in what the visitor most needs to know.
    assert.equal(
      primaryJoinLabel('collective', true, 'invite_only'),
      'Create a free account to continue',
    )
  })
})

describe('the destination survives both doors', () => {
  const dest = '/spaces/embody/pathways/awaken/about'

  test('signup and login carry the same next', () => {
    const cta = publicJoinCta({ kind: 'pathway', destination: dest, isPaid: false })
    const encoded = encodeURIComponent(dest)
    assert.equal(cta.primaryHref, `/signup?next=${encoded}`)
    assert.equal(cta.secondaryHref, `/login?next=${encoded}`)
  })

  test('an unsafe destination falls back rather than redirecting off-site', () => {
    for (const bad of ['//evil.example', '/\\evil.example', 'https://evil.example', '']) {
      const cta = publicJoinCta({ kind: 'collective', destination: bad, isPaid: false })
      assert.ok(
        cta.primaryHref.includes(encodeURIComponent('/dashboard')),
        `${bad} was not rejected`,
      )
    }
  })

  test('a path with a query string is preserved whole', () => {
    const withQuery = '/spaces/embody/events/evt_1?from=newsletter'
    const cta = publicJoinCta({ kind: 'gathering', destination: withQuery, isPaid: false })
    assert.ok(cta.primaryHref.endsWith(encodeURIComponent(withQuery)))
  })
})

describe('free and paid Collectives describe an inclusion differently', () => {
  test('a free Collective says free, and says what joining gets them', () => {
    const copy = freeInclusionCopy({
      kind: 'pathway', collectiveName: 'EMBODY', collectiveIsFree: true,
    })!
    assert.equal(copy.heading, 'Free to explore')
    assert.equal(copy.body, 'Join EMBODY for free and get access to this Pathway.')
    // The sentence that invented a transaction.
    assert.ok(!/additional cost/i.test(copy.body))
  })

  test('a paid Collective keeps its own wording', () => {
    // Null, deliberately: on a paid Collective "included at no
    // additional cost" is true and useful, and the caller falls back
    // to it rather than being handed a sentence claiming free.
    assert.equal(
      freeInclusionCopy({
        kind: 'pathway', collectiveName: 'EMBODY', collectiveIsFree: false,
      }),
      null,
    )
  })

  test('a Series is booked, not explored', () => {
    const copy = freeInclusionCopy({
      kind: 'series', collectiveName: 'EMBODY', collectiveIsFree: true,
    })!
    assert.equal(copy.heading, 'Free to book')
    assert.match(copy.body, /this Gathering Series/)
  })

  test('a guide is called a guide', () => {
    const copy = freeInclusionCopy({
      kind: 'pathway', collectiveName: 'EMBODY', collectiveIsFree: true,
      noun: 'guide',
    })!
    assert.match(copy.body, /access to this guide/)
  })

  test('an unnamed Collective still reads as a sentence', () => {
    for (const name of [null, undefined, '', '   ']) {
      const copy = freeInclusionCopy({
        kind: 'pathway', collectiveName: name, collectiveIsFree: true,
      })!
      assert.match(copy.body, /^Join this collective for free/)
    }
  })
})

describe('every public surface asks the shared helper', () => {
  const SURFACES: [string, string][] = [
    ['the Collective About CTA', 'app/spaces/[slug]/about/SpaceAboutCTA.tsx'],
    ['the Pathway About page', 'app/spaces/[slug]/pathways/[pathway-slug]/about/page.tsx'],
    ['the Gathering page', 'app/spaces/[slug]/events/[eventId]/page.tsx'],
    ['the Series page', 'app/spaces/[slug]/gathering-series/[series-slug]/page.tsx'],
  ]

  for (const [name, file] of SURFACES) {
    test(`${name} uses publicJoinCta rather than its own wording`, () => {
      const src = code(file)
      assert.match(src, /publicJoinCta\(/)
    })
  }

  test('no surface tells a signed-out visitor only to sign in', () => {
    // The exact dead ends this change removes. Comment-stripped, so
    // an explanation of the old copy does not fail the check.
    const banned: [string, RegExp][] = [
      ['app/spaces/[slug]/about/SpaceAboutCTA.tsx', /isPublic \? JOIN_LABEL : 'Request access'/],
      ['app/spaces/[slug]/pathways/[pathway-slug]/about/page.tsx', /'Sign in to begin'/],
      ['components/spaces/GatheringBookingClient.tsx', />\s*Sign in to reserve\s*</],
      ['components/spaces/GatheringTicketPurchaseClient.tsx', />\s*Log in to buy your ticket\s*</],
    ]
    for (const [file, pattern] of banned) {
      assert.ok(
        !pattern.test(code(file)),
        `${file} still leads with a sign-in`,
      )
    }
  })

  test('the Pathway panel no longer claims free on a paid Collective', () => {
    const src = code('app/spaces/[slug]/pathways/[pathway-slug]/about/page.tsx')
    assert.match(src, /freeInclusionCopy\(/)
    assert.match(src, /collectiveIsFree/)
  })

  test('the signed-in experience is untouched', () => {
    // Each surface keeps its authenticated branch. The change is for
    // visitors who have no account; a member must see exactly what
    // they saw before.
    assert.match(
      code('app/spaces/[slug]/pathways/[pathway-slug]/about/page.tsx'),
      /isAuthenticated \?/,
    )
    assert.match(
      code('app/spaces/[slug]/about/SpaceAboutCTA.tsx'),
      /if \(isMember\)/,
    )
    assert.match(
      code('app/spaces/[slug]/gathering-series/[series-slug]/page.tsx'),
      /me\s*\n?\s*\?\s*null/,
    )
  })
})

// ---------------------------------------------------------------------
// Email verification guidance — 30 December 2026
// ---------------------------------------------------------------------

describe('an unverified account is told why, not refused silently', () => {
  const BANNER = 'components/settings/VerifyEmailBanner.tsx'

  test('the guidance names Fresh Collective as the sender', () => {
    // The whole point. Somebody who followed a link to a Collective
    // looks for a message from its creator, finds none, and gives
    // up — or hunts the spam folder for the wrong sender.
    const src = read(BANNER)
    assert.match(src, /verification email from/)
    assert.match(src, /Fresh Collective/)
    assert.match(src, /spam or junk folder/)
  })

  test('it opens the agreed way and asks before continuing', () => {
    const src = read(BANNER)
    assert.match(src, /You&rsquo;re almost there!/)
    assert.match(src, /verify your email address before continuing/)
  })

  test('only the closing instruction differs by context', () => {
    const src = read(BANNER)
    assert.match(src, /return to this page to continue/)
    assert.match(src, /refresh this page to continue/)
    // One wording above that line, so the two surfaces cannot drift.
    assert.equal(src.split('verification email from').length - 1, 1)
  })

  test('the resend action survives', () => {
    const src = read(BANNER)
    assert.match(src, /Resend verification email/)
    assert.match(src, /verify-email\/resend/)
  })

  test('every public surface shows it rather than a door that refuses', () => {
    for (const file of [
      'app/spaces/[slug]/about/SpaceAboutCTA.tsx',
      'app/spaces/[slug]/pathways/[pathway-slug]/about/page.tsx',
      'components/spaces/GatheringBookingClient.tsx',
      'components/spaces/GatheringTicketPurchaseClient.tsx',
      'app/spaces/[slug]/gathering-series/[series-slug]/SeriesSidebar.tsx',
    ]) {
      const src = code(file)
      assert.match(src, /VerifyEmailBanner/, `${file} has no verification notice`)
      assert.match(src, /variant="inline"/, `${file} uses the page-width frame`)
      assert.match(src, /context="page"/, `${file} uses the dashboard wording`)
    }
  })

  test('a verified member sees none of it', () => {
    // Guarded on the state, never rendered unconditionally — so the
    // moment the address is confirmed, a refresh clears it.
    const cta = code('app/spaces/[slug]/about/SpaceAboutCTA.tsx')
    assert.match(cta, /isLoggedIn && !emailVerified/)
    const series = code('app/spaces/[slug]/gathering-series/[series-slug]/SeriesSidebar.tsx')
    assert.match(series, /if \(unverifiedEmail\)/)
  })

  test('an existing member is not stopped by it', () => {
    // The Collective CTA checks membership before verification, so
    // somebody already inside still reaches "Enter collective".
    const src = code('app/spaces/[slug]/about/SpaceAboutCTA.tsx')
    assert.ok(
      src.indexOf('if (isMember)') < src.indexOf('isLoggedIn && !emailVerified'),
      'the verification notice now intercepts existing members',
    )
  })

  test('the dashboard keeps its own closing line', () => {
    assert.match(code('app/dashboard/page.tsx'), /context="dashboard"/)
  })
})
