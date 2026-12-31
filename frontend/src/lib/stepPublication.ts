/**
 * Draft and published Pathway Steps, as the screen says them.
 *
 * The rule itself is the server's — ``app/spaces/step_visibility.py``
 * decides who is shown which step, and a member is never sent a draft
 * at all. Nothing here is a permission check, and hiding a row in the
 * browser would not be one. These are the words and the counts.
 *
 * Two of them carry a promise a creator will hold us to, so they are
 * written once and tested rather than typed into a button:
 *
 *   * publishing says what members will be able to do, and when the
 *     Pathway is not open yet it says that too, because "members can
 *     now see this" would not be true;
 *   * returning to draft says what members lose and what they keep.
 *     A creator pressing it needs to know that nobody's completion is
 *     deleted before they press it, not afterwards.
 */

import type { StepPublicationStatus } from '@/types/platform'

export const DRAFT: StepPublicationStatus = 'draft'
export const PUBLISHED: StepPublicationStatus = 'published'

/**
 * The effective status of whatever the API sent.
 *
 * Absent means published: an older payload, or any surface that has
 * not been taught the field, describes content that is already live.
 * Anything unrecognised is a draft, matching the server's
 * ``resolve_publication_status`` — the two read the same bytes and
 * must not reach different answers about them.
 */
export function resolveStatus(
  value: string | null | undefined,
): StepPublicationStatus {
  if (value === undefined || value === null) return PUBLISHED
  return value === PUBLISHED ? PUBLISHED : DRAFT
}

export function isDraft(step: { publication_status?: string | null }): boolean {
  return resolveStatus(step.publication_status) === DRAFT
}

/** The chip's word. "Published" rather than "Live": a published step in
 *  a Pathway that is still a draft is not live, and the chip must not
 *  claim it is. */
export function statusLabel(value: string | null | undefined): string {
  return resolveStatus(value) === PUBLISHED ? 'Published' : 'Draft'
}

/**
 * The chip's tone, matching the Payment Option and Payment Plan chips
 * a creator already reads elsewhere in Creator Studio: teal for
 * published, quiet grey for a draft. A draft is not a warning — it is
 * the normal state of work in progress.
 */
export function statusTone(
  value: string | null | undefined,
): 'published' | 'draft' {
  return resolveStatus(value) === PUBLISHED ? 'published' : 'draft'
}

/**
 * "2 steps are drafts and are not visible to members."
 *
 * Shown above the step list whenever any step is a draft, because the
 * per-row chips answer "which one" and a creator who has been drafting
 * for a week needs the answer to "is anything waiting". Returns null
 * when there is nothing to say, so a finished Pathway says nothing.
 */
export function draftSummary(
  steps: { publication_status?: string | null }[],
  unit: 'step' | 'section' = 'step',
): string | null {
  const n = steps.filter(isDraft).length
  if (n === 0) return null
  const noun = n === 1 ? unit : `${unit}s`
  return `${n} ${noun} ${n === 1 ? 'is a draft' : 'are drafts'}`
    + ' and cannot be seen by members.'
}

/**
 * What the Publish button promises, which depends on the Pathway.
 *
 * Publishing a step inside a Pathway that is not itself open changes
 * nothing a member can see — the Pathway is the outer door and it is
 * still shut. Saying "members can now see this" there would be a
 * straightforward lie, and the creator would discover it by checking.
 */
export function publishConfirmation(
  stepTitle: string,
  pathwayStatus: string,
  unit: 'step' | 'section' = 'step',
): string {
  const live = pathwayStatus === 'active'
  if (!live) {
    return `Publish "${stepTitle}"?\n\n`
      + `This Pathway is not open to members yet, so nothing changes for`
      + ` them today. The ${unit} will be part of the Pathway when you`
      + ` open it.`
  }
  return `Publish "${stepTitle}"?\n\n`
    + `Members with access to this Pathway will be able to open this`
    + ` ${unit}, and it will be added to their progress. Members who had`
    + ` finished every other ${unit} will see the Pathway as unfinished`
    + ` again.`
}

/**
 * What returning to draft actually does, said plainly.
 *
 * The first line is the loss and the second is the reassurance, in
 * that order: a creator deciding this needs the consequence before the
 * comfort. Both are true — the step leaves every member-facing surface
 * on the next request, and not one ``StepProgress`` row is touched.
 */
export function returnToDraftConfirmation(
  stepTitle: string,
  unit: 'step' | 'section' = 'step',
): string {
  return `Return "${stepTitle}" to draft?\n\n`
    + `Members will no longer see this ${unit}, and anyone reading it`
    + ` will find it gone. It leaves their progress count while it is a`
    + ` draft.\n\n`
    + `Nothing anybody has done is deleted. Completions and reflections`
    + ` are kept exactly as they are, and count again the moment you`
    + ` publish the ${unit} again.`
}

/** The member-facing preview marker. Shown on a step only a caretaker
 *  can be looking at, so it is addressed to them. */
export function previewDraftNotice(unit: 'step' | 'section' = 'step'): string {
  return `Draft — this ${unit} is not visible to members yet.`
    + ' You are seeing it because you look after this Collective.'
}

/**
 * Whether "Publish all draft steps" is offered at all.
 *
 * Only while the Pathway is not open to members. Publishing several
 * steps into a live Pathway would announce each of them separately,
 * and five "new step" notifications from one click is the thing this
 * whole feature exists to avoid — so the bulk action belongs to the
 * one situation where it is silent: building a Pathway before anyone
 * is inside it. The server refuses it with 409 in every other case;
 * this is why the button is not there to press.
 */
export function bulkPublishAvailable(
  pathwayStatus: string | null | undefined,
  steps: { publication_status?: string | null }[],
): boolean {
  if (pathwayStatus === 'active') return false
  return steps.some(isDraft)
}

/** "Publish all 12 draft steps" — the button, counting what it will do. */
export function bulkPublishLabel(
  steps: { publication_status?: string | null }[],
  unit: 'step' | 'section' = 'step',
): string {
  const n = steps.filter(isDraft).length
  return `Publish all ${n} draft ${n === 1 ? unit : `${unit}s`}`
}

/**
 * The confirmation, which has to say the number and the limit of it.
 *
 * A creator pressing this is about to change twelve things at once, so
 * the count comes first. The second line is the reassurance that
 * matters most here: their Pathway is still not open, and opening it
 * is still their decision to make separately.
 */
export function bulkPublishConfirmation(
  steps: { publication_status?: string | null }[],
  unit: 'step' | 'section' = 'step',
): string {
  const n = steps.filter(isDraft).length
  const noun = n === 1 ? unit : `${unit}s`
  return `Publish all ${n} draft ${noun}?\n\n`
    + `They will be part of this Pathway, in the order they are in now,`
    + ` with their content unchanged.\n\n`
    + `This does not open the Pathway. It is still not visible to`
    + ` members, and nobody is notified — you open it yourself when you`
    + ` are ready.`
}

/** What to say after it worked. */
export function bulkPublishResult(
  publishedCount: number,
  unit: 'step' | 'section' = 'step',
): string {
  if (publishedCount === 0) {
    return `There were no draft ${unit}s left to publish.`
  }
  const noun = publishedCount === 1 ? unit : `${unit}s`
  return `${publishedCount} ${noun} published. The Pathway itself is`
    + ' still not open to members.'
}

// ---------------------------------------------------------------------------
// Landing on a step that is no longer there
// ---------------------------------------------------------------------------

/**
 * The query parameter that asks the Pathway page to explain itself.
 *
 * A member who was told about a step keeps that notification after the
 * creator returns the step to draft — notification history is history,
 * and deleting it would be a worse answer than a dead link. So the
 * dead link stops being dead: the step page sends them to the Pathway
 * with this flag, and the Pathway says why they are not where they
 * expected to be.
 *
 * A flag rather than the message itself, so the copy lives here where
 * it is tested and not in a URL where it could be rewritten by anyone
 * who can send a link.
 */
export const STEP_UNAVAILABLE_PARAM = 'step-unavailable'

export function stepUnavailableHref(
  spaceSlug: string, pathwaySlug: string,
): string {
  return `/spaces/${spaceSlug}/pathways/${pathwaySlug}`
    + `?${STEP_UNAVAILABLE_PARAM}=1`
}

export function isStepUnavailableRequest(
  value: string | string[] | undefined,
): boolean {
  return value === '1'
}

/**
 * What the Pathway says to somebody who followed a link to a step that
 * is not there any more.
 *
 * Deliberately vague about *why*, and that is not evasion — the page
 * genuinely does not know. A 404 from the step endpoint covers a step
 * returned to draft, a step deleted, and a slug that was never right,
 * and telling the three apart would mean the server disclosing which
 * steps exist but are hidden. "The creator may be updating its
 * content" is the honest reading of the common case without asserting
 * it.
 *
 * It also says what they *can* do, because a dead end that only
 * apologises is still a dead end.
 */
export const STEP_UNAVAILABLE_HEADING = 'This step is currently unavailable.'

//: Lowercase "step", capitalised "Pathway", matching the member-facing
//: voice around it — "Complete the previous step first", "Steps for
//: this pathway are coming soon". A Pathway is a named thing in this
//: product; a step is one part of one.
export const STEP_UNAVAILABLE_BODY =
  'The creator may be updating its content. You can continue exploring'
  + ' the other available steps in this Pathway.'
