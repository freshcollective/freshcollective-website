import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

import { collectivePath, DASHBOARD_PATH } from './routes.ts'

describe('collectivePath', () => {
  it('is the Collective dashboard, not one of its sections', () => {
    assert.equal(collectivePath('moonlit-circle'), '/spaces/moonlit-circle')
  })

  it('does not land a new member in Conversations', () => {
    // The reported defect: accepting an invitation dropped the member
    // into /community while both welcome messages pointed at the
    // dashboard.
    assert.ok(!collectivePath('moonlit-circle').includes('/community'))
  })

  it('is not the member dashboard', () => {
    // Two different "dashboards": /dashboard is the member's own
    // world across every Collective; this one is a single Collective.
    assert.notEqual(collectivePath('moonlit-circle'), DASHBOARD_PATH)
  })
})

describe('every admission surface agrees on the destination', () => {
  // A source contract, because the drift this guards against is four
  // files writing the same path by hand — which no unit test of the
  // helper can catch on its own. Each of these routes somebody to a
  // Collective immediately after they are admitted to it, so each
  // must go through the helper rather than building the path inline.
  const SURFACES = [
    ['accepting an invitation',
     'src/app/invites/[token]/InviteAcceptClient.tsx'],
    ['joining from the About page',
     'src/app/spaces/[slug]/about/SpaceAboutCTA.tsx'],
    ['the joining offer',
     'src/app/spaces/[slug]/join/JoinOfferClient.tsx'],
    ['returning from membership checkout',
     'src/app/checkout/membership/MembershipReturnFlow.tsx'],
  ]

  for (const [what, file] of SURFACES) {
    it(`${what} uses the shared destination`, () => {
      const src = readFileSync(file, 'utf8')
      assert.ok(
        src.includes("from '@/lib/routes'"),
        `${file} should import the shared route helper`,
      )
      assert.ok(
        src.includes('collectivePath('),
        `${file} should route through collectivePath()`,
      )
    })
  }
})
