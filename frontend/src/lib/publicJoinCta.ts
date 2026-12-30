/**
 * What a logged-out visitor is asked to do on a public experience page.
 *
 * Someone following an external link to a Collective, Pathway,
 * Gathering or Series is the most likely person on the platform *not*
 * to have an account — and every one of those pages met them with
 * "Sign in", an instruction they cannot follow. The signup button in
 * the header is the only way through and is easy to miss.
 *
 * So account creation becomes the primary action and signing in the
 * visible secondary one. The decision lives here rather than on four
 * pages because four copies drift, and this wording has to survive
 * the difference between *three separate free-or-paid questions* that
 * the old copy kept collapsing:
 *
 *   1. a Fresh Collective account — always free;
 *   2. membership of the Collective — free or paid;
 *   3. the experience itself — free or paid.
 *
 * A paid experience is never described as free because the account is.
 * That is the whole reason {@link publicJoinCta} takes `isPaid`
 * separately from `kind`.
 *
 * What this does NOT do: grant anything. It writes a label and two
 * hrefs. Creating an account confers no membership, satisfies no
 * invitation, approval or payment requirement, and enrols nobody —
 * every one of those is the backend's to decide, afterwards, at the
 * door the visitor arrives back at.
 */

import { isSafeReturnPath, DEFAULT_RETURN_PATH } from './loginReturn.ts'

/** The public pages this covers. */
export type PublicExperienceKind =
  | 'collective'
  | 'pathway'
  | 'gathering'
  | 'series'

/**
 * Why a visitor may not simply join, when that is already known.
 *
 * `null` means no standing restriction — the ordinary case. The
 * others do not *block* account creation (an account is exactly what
 * an invitee needs in order to accept), they change what the button
 * may honestly promise.
 *
 * Both describe the **Collective's** admission model, never the
 * viewer's standing in it. Signed out we do not know who they are,
 * so nothing here may imply they hold an invitation.
 */
export type JoinRestriction = 'invite_only' | 'request_access' | null

export interface PublicJoinCta {
  /** Primary action — always account creation, always free. */
  primaryLabel: string
  primaryHref: string
  /** Secondary action, always offered and never hidden in a corner. */
  secondaryPrompt: string
  secondaryLabel: string
  secondaryHref: string
}

/** One spelling of the secondary action, everywhere. */
export const ALREADY_HAVE_ACCOUNT = 'Already have an account?'
export const LOG_IN_LABEL = 'Log in'

/**
 * The label for the primary button.
 *
 * Paid experiences get the neutral form: "Join free to begin" beside a
 * price would read as the price being waived, which is the confusion
 * this whole change exists to remove. A restricted Collective gets a
 * form that promises entry to nothing, because the invitation or the
 * approval — not the account — is what admits them.
 */
export function primaryJoinLabel(
  kind: PublicExperienceKind,
  isPaid: boolean,
  restriction: JoinRestriction = null,
): string {
  if (isPaid) return 'Create a free account to continue'
  // Deliberately NOT "to accept". ``invite_only`` describes how the
  // Collective admits people, not whether *this* visitor holds an
  // invitation — and signed out we cannot know, because we do not
  // know who they are. Promising them something to accept would be
  // a guess dressed as a fact. The page says "Invite only" beside
  // this; the button only has to be honest about the account.
  if (restriction === 'invite_only') return 'Create a free account'
  // Accurate in a way the above cannot be: anyone with an account
  // may lodge a request on a private Collective, invitation or not.
  if (restriction === 'request_access') return 'Create a free account to request access'
  switch (kind) {
    case 'collective': return 'Join free'
    case 'pathway':    return 'Join free to begin'
    case 'gathering':
    case 'series':     return 'Join free to book'
  }
}

/**
 * Where both actions send the visitor, and where they come back to.
 *
 * `next` is the platform's existing mechanism and is reused rather
 * than reinvented: `/signup` reads it, `/login` reads it, and signup
 * issues a session immediately — so a new visitor lands back on the
 * page they came from with no extra step. Validated through
 * `isSafeReturnPath` for the same reason the login helper does it: an
 * unchecked `next` is an open redirect.
 */
export function publicJoinCta(options: {
  kind: PublicExperienceKind
  /** The page to return to — normally the current path. */
  destination: string
  /** Does the thing being offered cost money? Not the account. */
  isPaid: boolean
  restriction?: JoinRestriction
}): PublicJoinCta {
  const { kind, destination, isPaid, restriction = null } = options
  const back = isSafeReturnPath(destination) ? destination : DEFAULT_RETURN_PATH
  const next = encodeURIComponent(back)
  return {
    primaryLabel: primaryJoinLabel(kind, isPaid, restriction),
    primaryHref: `/signup?next=${next}`,
    secondaryPrompt: ALREADY_HAVE_ACCOUNT,
    secondaryLabel: LOG_IN_LABEL,
    secondaryHref: `/login?next=${next}`,
  }
}

/**
 * How an included experience is described, when it costs nothing of
 * its own.
 *
 * The old copy said "Included with Collective membership" and "at no
 * additional cost" regardless of what membership cost. On a *paid*
 * Collective both are true and useful — there genuinely is no extra
 * charge. On a *free* one they invent a transaction: there is no
 * membership fee for this to be additional to, and a visitor reads
 * "no additional cost" as "additional to something".
 *
 * Returns `null` when the Collective charges, so the caller keeps its
 * existing accurate wording rather than this one.
 */
export function freeInclusionCopy(options: {
  kind: Exclude<PublicExperienceKind, 'collective'>
  collectiveName: string | null | undefined
  collectiveIsFree: boolean
  /** A guide is a Pathway wearing a different word. */
  noun?: string
}): { heading: string; body: string } | null {
  const { collectiveName, collectiveIsFree, kind, noun } = options
  if (!collectiveIsFree) return null
  const name = (collectiveName || '').trim() || 'this collective'
  const thing = noun ?? (
    kind === 'pathway' ? 'Pathway'
      : kind === 'series' ? 'Gathering Series'
        : 'Gathering'
  )
  return {
    heading: kind === 'pathway' ? 'Free to explore' : 'Free to book',
    body: `Join ${name} for free and get access to this ${thing}.`,
  }
}
