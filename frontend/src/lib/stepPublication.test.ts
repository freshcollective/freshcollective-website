import { test, describe } from 'node:test'
import assert from 'node:assert/strict'

import {
  DRAFT,
  PUBLISHED,
  STEP_UNAVAILABLE_BODY,
  STEP_UNAVAILABLE_HEADING,
  isStepUnavailableRequest,
  stepUnavailableHref,
  bulkPublishAvailable,
  bulkPublishConfirmation,
  bulkPublishLabel,
  bulkPublishResult,
  draftSummary,
  isDraft,
  previewDraftNotice,
  publishConfirmation,
  resolveStatus,
  returnToDraftConfirmation,
  statusLabel,
  statusTone,
} from './stepPublication.ts'

/**
 * Display rules for draft and published Pathway Steps.
 *
 * Who may see a draft is decided and tested on the server. What these
 * pin is the half a creator reads before they act: that an absent
 * field is not read as a draft, that a warning says what returning to
 * draft actually costs, and that Publish does not promise members will
 * see something when the Pathway around it is still shut.
 */

describe('reading the status the API sent', () => {
  test('a missing field is published, not a draft', () => {
    // An older payload, or a surface not yet taught the field, is
    // describing content that is already live. Defaulting the other
    // way would paint every step in it as unfinished.
    assert.equal(resolveStatus(undefined), PUBLISHED)
    assert.equal(resolveStatus(null), PUBLISHED)
  })

  test('anything unrecognised is a draft', () => {
    // Matches the server's resolve_publication_status, which fails
    // closed for the same reason: unfinished work in front of members
    // is the one mistake that cannot be taken back.
    assert.equal(resolveStatus('live'), DRAFT)
    assert.equal(resolveStatus(''), DRAFT)
    assert.equal(resolveStatus('Published'), DRAFT)
  })

  test('the two real values read as themselves', () => {
    assert.equal(resolveStatus('draft'), DRAFT)
    assert.equal(resolveStatus('published'), PUBLISHED)
  })

  test('isDraft answers about a step', () => {
    assert.equal(isDraft({ publication_status: 'draft' }), true)
    assert.equal(isDraft({ publication_status: 'published' }), false)
    assert.equal(isDraft({}), false)
  })
})

describe('the chip', () => {
  test('says Published rather than Live', () => {
    // A published step inside an unopened Pathway is not live, and the
    // chip must not say it is.
    assert.equal(statusLabel('published'), 'Published')
    assert.equal(statusLabel('draft'), 'Draft')
    assert.equal(statusLabel(undefined), 'Published')
  })

  test('a draft is quiet, not a warning', () => {
    assert.equal(statusTone('draft'), 'draft')
    assert.equal(statusTone('published'), 'published')
  })
})

describe('the draft summary above the list', () => {
  const draft = { publication_status: 'draft' }
  const live = { publication_status: 'published' }

  test('a finished Pathway says nothing', () => {
    assert.equal(draftSummary([live, live]), null)
    assert.equal(draftSummary([]), null)
  })

  test('it counts only the drafts', () => {
    assert.equal(
      draftSummary([live, draft, live, draft]),
      '2 steps are drafts and cannot be seen by members.',
    )
  })

  test('it is grammatical for one', () => {
    assert.equal(
      draftSummary([draft, live]),
      '1 step is a draft and cannot be seen by members.',
    )
  })

  test('a Knowledge Guide calls them sections', () => {
    assert.equal(
      draftSummary([draft, draft], 'section'),
      '2 sections are drafts and cannot be seen by members.',
    )
    assert.equal(
      draftSummary([draft], 'section'),
      '1 section is a draft and cannot be seen by members.',
    )
  })
})

describe('the Publish warning', () => {
  test('on a live Pathway it says what members gain', () => {
    const text = publishConfirmation('Week two', 'active')
    assert.match(text, /Week two/)
    assert.match(text, /will be able to open/)
  })

  test('and warns that a finished member becomes unfinished', () => {
    // The scenario a creator does not think of: somebody who had
    // completed the whole Pathway is no longer at 100%.
    assert.match(publishConfirmation('Week two', 'active'), /unfinished again/)
  })

  test('on a Pathway that is not open it promises nothing', () => {
    // Building a new Pathway: publishing its steps changes nothing a
    // member sees, because the outer door is still shut.
    const text = publishConfirmation('Week one', 'draft')
    assert.match(text, /not open to members yet/)
    assert.doesNotMatch(text, /will be able to open/)
  })

  test('coming soon is not open either', () => {
    assert.match(
      publishConfirmation('Week one', 'coming_soon'),
      /not open to members yet/,
    )
  })

  test('a Knowledge Guide publishes a section', () => {
    assert.match(
      publishConfirmation('Chapter two', 'active', 'section'),
      /this section/,
    )
  })
})

describe('the Return to draft warning', () => {
  const text = returnToDraftConfirmation('Week two')

  test('the loss comes before the reassurance', () => {
    // A creator deciding this needs the consequence first.
    assert.ok(text.indexOf('no longer see') < text.indexOf('is deleted'))
  })

  test('it says members lose sight of it', () => {
    assert.match(text, /will no longer see this step/)
    assert.match(text, /leaves their progress count/)
  })

  test('it promises nothing is deleted, because nothing is', () => {
    assert.match(text, /Nothing anybody has done is deleted/)
    assert.match(text, /Completions and reflections/)
    assert.match(text, /count again/)
  })

  test('it names the step so the wrong row cannot be confirmed blind', () => {
    assert.match(text, /"Week two"/)
  })
})

describe('the preview marker', () => {
  test('it is addressed to the one person who can see it', () => {
    assert.match(previewDraftNotice(), /not visible to members yet/)
    assert.match(previewDraftNotice(), /look after this Collective/)
    assert.match(previewDraftNotice('section'), /this section/)
  })
})

describe('publishing every draft at once', () => {
  const draft = { publication_status: 'draft' }
  const live = { publication_status: 'published' }

  test('it is offered while the Pathway is not open', () => {
    assert.equal(bulkPublishAvailable('draft', [draft, live]), true)
    assert.equal(bulkPublishAvailable('coming_soon', [draft]), true)
    assert.equal(bulkPublishAvailable('archived', [draft]), true)
  })

  test('and never once it is open', () => {
    // N steps into a live Pathway is N announcements. The server
    // refuses it with 409; this is why the button is not there.
    assert.equal(bulkPublishAvailable('active', [draft, draft]), false)
  })

  test('nor when there is nothing to publish', () => {
    assert.equal(bulkPublishAvailable('draft', [live, live]), false)
    assert.equal(bulkPublishAvailable('draft', []), false)
  })

  test('the button counts what it will do', () => {
    assert.equal(
      bulkPublishLabel([draft, live, draft, draft]),
      'Publish all 3 draft steps',
    )
    assert.equal(bulkPublishLabel([draft]), 'Publish all 1 draft step')
    assert.equal(
      bulkPublishLabel([draft, draft], 'section'),
      'Publish all 2 draft sections',
    )
  })

  test('the confirmation leads with the count', () => {
    const text = bulkPublishConfirmation([draft, draft, live])
    assert.match(text, /^Publish all 2 draft steps\?/)
  })

  test('it promises the order and the content are untouched', () => {
    const text = bulkPublishConfirmation([draft, draft])
    assert.match(text, /in the order they are in now/)
    assert.match(text, /content unchanged/)
  })

  test('and that the Pathway stays shut', () => {
    // The reassurance that matters most: this is not the Publish
    // button for the Pathway, and nobody is told anything.
    const text = bulkPublishConfirmation([draft])
    assert.match(text, /does not open the Pathway/)
    assert.match(text, /nobody is notified/)
  })

  test('the result reports what the server actually published', () => {
    assert.match(bulkPublishResult(12), /^12 steps published/)
    assert.match(bulkPublishResult(1), /^1 step published/)
    assert.match(bulkPublishResult(3), /still not open to members/)
  })

  test('and says plainly when there was nothing to do', () => {
    // Somebody published the last draft in another tab.
    assert.match(bulkPublishResult(0), /no draft steps left/)
  })
})

describe('landing on a step that is no longer there', () => {
  test('the step page sends them to the Pathway, flagged', () => {
    assert.equal(
      stepUnavailableHref('embody', 'home-practice'),
      '/spaces/embody/pathways/home-practice?step-unavailable=1',
    )
  })

  test('only the exact flag counts', () => {
    // A flag, not the message: the copy cannot be rewritten by
    // anybody who can send a link.
    assert.equal(isStepUnavailableRequest('1'), true)
    assert.equal(isStepUnavailableRequest('true'), false)
    assert.equal(isStepUnavailableRequest(undefined), false)
    assert.equal(isStepUnavailableRequest(['1', '1']), false)
  })

  test('the message is the agreed wording', () => {
    assert.equal(
      STEP_UNAVAILABLE_HEADING,
      'This step is currently unavailable.',
    )
    assert.equal(
      STEP_UNAVAILABLE_BODY,
      'The creator may be updating its content. You can continue'
      + ' exploring the other available steps in this Pathway.',
    )
  })

  test('it speaks the way the pages around it do', () => {
    // Lowercase "step", capitalised "Pathway". The member-facing
    // surfaces either side say "Complete the previous step first" and
    // "Steps for this pathway are coming soon"; a notice that
    // capitalised Step mid-sentence would read as borrowed from
    // somewhere else.
    const text = `${STEP_UNAVAILABLE_HEADING} ${STEP_UNAVAILABLE_BODY}`
    assert.doesNotMatch(text, /\bStep\b/)
    assert.match(text, /\bPathway\b/)
  })

  test('it never says why, because the page does not know', () => {
    // Draft, deleted and never-existed all arrive as one 404.
    // Distinguishing them would mean disclosing which steps exist
    // but are hidden.
    const text = `${STEP_UNAVAILABLE_HEADING} ${STEP_UNAVAILABLE_BODY}`
    assert.doesNotMatch(text, /draft/i)
    assert.doesNotMatch(text, /deleted|removed|unpublished/i)
  })

  test('and it offers somewhere to go', () => {
    assert.match(STEP_UNAVAILABLE_BODY, /continue exploring/)
  })
})
