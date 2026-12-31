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
