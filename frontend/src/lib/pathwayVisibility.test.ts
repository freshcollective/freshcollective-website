import { test, describe } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

/**
 * Visibility and access are two questions now.
 *
 * `access_type` was carrying both, and its labels promised the opposite
 * of what the product did: "Members only" told a creator that
 * non-members could not *see* an `included` Pathway, while in production
 * every About page answered 200 to anyone, and "Public" conflated
 * costs-nothing with visible-to-strangers.
 *
 * Migration 191 split them. `Pathway.visibility` is `public` or
 * `members` and decides discovery; `access_type` plus membership plus
 * entitlements still decide who may begin it.
 *
 * The behaviour is enforced server-side and pinned by
 * `backend/tests/test_pathway_discoverability.py` — including the
 * invariant that matters most, that widening discovery never widens
 * access. These assert only what a creator and a visitor are *shown*,
 * which is the half that lives here.
 */

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(SRC, p), 'utf8')

/** Source with comments stripped — ban the use, not the word. */
const code = (p: string) =>
  read(p).replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')

const CARD = 'components/spaces/PathwayCard.tsx'
const SETTINGS = 'app/creator-studio/pathways/[pathwaySlug]/PathwaySettingsClient.tsx'
const NEW_PATHWAY = 'app/creator-studio/pathways/new/NewPathwayClient.tsx'

describe('the creator control', () => {
  test('Visibility is its own section with the agreed wording', () => {
    const src = read(SETTINGS)
    assert.match(src, /function VisibilitySection\(/)
    assert.match(src, /label: 'Publicly discoverable'/)
    assert.match(src, /label: 'Collective members only'/)
    assert.match(
      src,
      /Anyone can see this Pathway and read its About page\. Beginning the Pathway still requires the appropriate access\./,
    )
    assert.match(
      src,
      /Only active members of this Collective can discover this Pathway and read its About page\. Beginning the Pathway still requires the appropriate access\./,
    )
  })

  test('both descriptions say visibility does not grant access', () => {
    // The sentence that stops a creator publishing work they meant to
    // keep behind a purchase.
    const src = read(SETTINGS)
    const i = src.indexOf('function VisibilitySection')
    const block = src.slice(i, src.indexOf('function AccessPricingSection'))
    const promises = block.match(
      /Beginning the Pathway still requires the appropriate access/g,
    )
    assert.equal(promises?.length, 2, 'both choices must carry the caveat')
  })

  test('it is rendered separately from Access, and before it', () => {
    const src = read(SETTINGS)
    assert.match(src, /<VisibilitySection/)
    assert.ok(
      src.indexOf('<VisibilitySection') < src.indexOf('<AccessPricingSection'),
      'discovery is the question a creator asks first',
    )
  })

  test('it is saved, and defaults to public for an older row', () => {
    const src = code(SETTINGS)
    assert.match(src, /useState<string>\(pathway\.visibility \?\? 'public'\)/)
    assert.match(src, /^\s*visibility,$/m, 'not included in the PATCH body')
  })

  test('an unsaved change is noticed', () => {
    // Otherwise the creator switches it, navigates away and loses it
    // with no warning.
    const src = code(SETTINGS)
    assert.match(src, /visibility !== savedVisibility/)
    assert.match(src, /setSavedVisibility\(visibility\)/)
  })
})

describe('the Access labels no longer promise discoverability', () => {
  test('neither creator surface uses a visibility word for access', () => {
    for (const f of [SETTINGS, NEW_PATHWAY]) {
      const src = code(f)
      assert.ok(
        !/label: 'Public'/.test(src),
        `${f}: "Public" describes visibility, not price`,
      )
      assert.ok(
        !/label: 'Members only'/.test(src),
        `${f}: "Members only" promised non-members could not see it`,
      )
    }
  })

  test('they name what they actually govern', () => {
    for (const f of [SETTINGS, NEW_PATHWAY]) {
      const src = read(f)
      assert.match(src, /label: 'Free'/)
      assert.match(src, /label: 'Included with membership'/)
    }
  })

  test('no access description claims to control who can see it', () => {
    // The specific false promise being retired: "can see or begin".
    for (const f of [SETTINGS, NEW_PATHWAY]) {
      const src = code(f)
      assert.ok(
        !/can see or begin/i.test(src),
        `${f} still claims access controls visibility`,
      )
    }
  })
})

describe('the public card offers a way in rather than a login wall', () => {
  test('an anonymous visitor on an included Pathway gets Learn more', () => {
    // Life in Full Colour → Know Yourself. `included` was the only
    // access type with no route to its own About page: the card and its
    // action both went to /login and the About chip was suppressed.
    const src = read(CARD)
    assert.match(src, /Learn more →/)
    assert.ok(
      !/href="\/login"/.test(src),
      'the card still sends somebody to a login wall',
    )
  })

  test('the whole card opens the About page, not login', () => {
    assert.match(read(CARD), /href=\{anonIncluded \? aboutHref : overviewHref\}/)
  })

  test('the label no longer promises a join that has not been offered', () => {
    const src = code(CARD)
    for (const gone of ['Join to begin', 'Join to read']) {
      assert.ok(!src.includes(gone), `${gone} is still rendered on the card`)
    }
  })

  test('the access badge is no longer suppressed for a visitor', () => {
    // It was hidden alongside the broken CTA, so a signed-out visitor
    // could not see that the Pathway came with membership — the one
    // fact that would explain the price to them.
    const src = code(CARD)
    assert.ok(
      !/!anonIncluded && badge/.test(src),
      'the badge is still hidden from anonymous visitors',
    )
    assert.match(src, /\{badge && \(/)
  })

  test('a locked paid Pathway keeps the behaviour it already had', () => {
    // Trust Yourself and Embrace Yourself. The whole card already
    // linked to the About page and must continue to.
    const src = read(CARD)
    const i = src.indexOf('if (locked) {')
    assert.ok(i > 0, 'the locked branch is gone')
    assert.match(src.slice(i, i + 400), /<Link href=\{aboutHref\}/)
  })
})

describe('the type carries the new field', () => {
  test('visibility is a two-value union, documented as discovery-only', () => {
    const src = read('types/platform.ts')
    assert.match(src, /export type PathwayVisibility = 'public' \| 'members'/)
    assert.match(src, /grants no access to any step/)
  })
})
