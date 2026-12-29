import type { JoinPolicy, PricingType } from '@/types/platform'

/**
 * One question, one control: how does membership of this Collective work?
 *
 * The problem this solves
 * -----------------------
 * Two columns answered overlapping halves of that question, and
 * Creator Studio exposed them on two different tabs. ``pricing_type``
 * sat under Pricing as "Free / Paid monthly / Paid annually / Paid one
 * time"; ``join_policy`` sat under Access & Visibility as "How people
 * join — Free to join / Purchase required". Both read as *is joining
 * free or paid*, and nothing stopped a creator answering twice.
 *
 * Tom's Test Collective held the mild version: free to join **and**
 * A$5.99/month. The severe version was saveable too — purchase
 * required **and** a monthly price — and that one is unpayable, because
 * ``POST /api/spaces/{slug}/membership/checkout`` refuses a
 * purchase-required Collective outright. A creator could store a price
 * nobody could ever pay, with no warning anywhere.
 *
 * So the two columns are now written by one choice. An arrangement maps
 * to exactly one ``(pricing_type, join_policy)`` pair, which makes the
 * contradictory pairs unreachable from the form rather than merely
 * discouraged. The backend refuses them independently — see
 * ``creator.routes._refuse_unsellable_membership_price`` — because a
 * surface that cannot express a bad state is not the same thing as a
 * rule.
 *
 * What is deliberately *not* done
 * -------------------------------
 * Neither column is collapsed into the other, and no migration runs.
 * They remain the two different facts they always were — what
 * membership costs, and which door it comes through — and every
 * enforcement path still reads the column it always read. This is a
 * presentation seam, not a data model change, which is why a
 * Collective already storing any pair keeps behaving exactly as it
 * does today.
 */
export type MembershipArrangement =
  | 'free'
  | 'paid_monthly'
  | 'paid_annual'
  | 'paid_one_time'
  /** Membership arrives attached to a Payment Option purchase. Stored
   *  as ``join_policy: 'purchase_required'`` with no membership fee of
   *  its own — the Option carries the price. */
  | 'purchase_required'
  | 'invite_only'
  /** Retired. Readable so a Collective still holding it renders its own
   *  state truthfully; never newly chosen. */
  | 'coming_soon'

/**
 * The Pricing tab's choices, in the order a creator reads them.
 *
 * ``commercial`` mirrors ``plan_guards.guard_paid_offers_enabled``
 * exactly: it early-returns for ``pricing_type == 'free'`` and
 * otherwise requires ``paid_offers_enabled``. That is why
 * ``purchase_required`` is **not** marked commercial — it stores a free
 * pricing type, no guard refuses it, and nothing about Payment Options
 * is plan-gated today. Marking it commercial would take away something
 * a Community creator can already do, which is a different decision
 * from the one being made here.
 */
export const ARRANGEMENT_OPTIONS: {
  value: MembershipArrangement
  label: string
  commercial: boolean
  retired?: boolean
}[] = [
  { value: 'free',              label: 'Free',                             commercial: false },
  { value: 'paid_one_time',     label: 'Paid — one time',                  commercial: true },
  { value: 'paid_monthly',      label: 'Paid — monthly',                   commercial: true },
  { value: 'paid_annual',       label: 'Paid — annual',                    commercial: true },
  { value: 'purchase_required', label: 'Membership comes with a purchase', commercial: false },
  { value: 'invite_only',       label: 'Invite only',                      commercial: true },
  { value: 'coming_soon',       label: 'Paid — coming soon',               commercial: true, retired: true },
]

/**
 * The arrangements that are really a stored ``pricing_type``.
 *
 * Everything in the table except ``purchase_required``, which is a
 * ``join_policy`` value and never a pricing type. Derived rather than
 * listed twice, so adding an arrangement cannot leave the two out of
 * step.
 */
const PRICING_TYPE_ARRANGEMENTS: MembershipArrangement[] =
  ARRANGEMENT_OPTIONS
    .map((o) => o.value)
    .filter((v) => v !== 'purchase_required')

interface ArrangementSource {
  pricing_type?: PricingType | null
  join_policy?: JoinPolicy | null
}

/**
 * The arrangement a stored Collective is actually running.
 *
 * ``join_policy`` is asked first, and that order is the safety
 * property rather than a preference. It is the column the server
 * enforces without a feature flag: ``join_space`` refuses a
 * purchase-required Collective unconditionally, while the pricing gate
 * waits on ``PAID_COLLECTIVE_MEMBERSHIP_ENABLED``. So for a Collective
 * holding the contradictory pair, purchase-required is what is *in
 * force*, and naming it is what lets the form show the truth and then
 * save the Collective out of the contradiction.
 *
 * Anything unreadable resolves to ``free`` — the platform default and
 * what every Collective had before either column existed.
 */
export function resolveArrangement(
  space: ArrangementSource,
): MembershipArrangement {
  if (space.join_policy === 'purchase_required') return 'purchase_required'
  const pricing = space.pricing_type
  return PRICING_TYPE_ARRANGEMENTS.includes(pricing as MembershipArrangement)
    ? (pricing as MembershipArrangement)
    : 'free'
}

/**
 * The two columns an arrangement writes.
 *
 * Both are always returned, never one. Sending only the field that
 * changed is how the contradiction was reachable in the first place —
 * flipping the policy on a Collective that already carried a price left
 * the price behind.
 */
export function arrangementColumns(
  arrangement: MembershipArrangement,
): { pricing_type: PricingType; join_policy: JoinPolicy } {
  if (arrangement === 'purchase_required') {
    // The Payment Option holds the price, so membership itself carries
    // none. The backend clears ``pricing_amount_cents`` for a free
    // pricing type, which is what normalises a Collective saved out of
    // the old unsellable pair.
    return { pricing_type: 'free', join_policy: 'purchase_required' }
  }
  return { pricing_type: arrangement as PricingType, join_policy: 'open' }
}

/** Does this arrangement charge a membership fee of its own? */
export function chargesMembershipFee(a: MembershipArrangement): boolean {
  return a === 'paid_monthly' || a === 'paid_annual' || a === 'paid_one_time'
}

/**
 * Can members of a Collective on this arrangement hold a subscription a
 * transition date could require?
 *
 * Narrower than {@link chargesMembershipFee}, and the gap is
 * ``paid_one_time``: a one-off joining fee is a purchase, not an
 * agreement, so there is nothing for a date to require. Mirrors
 * ``membership_pricing.transition_supported``.
 */
export function supportsTransition(a: MembershipArrangement): boolean {
  return a === 'paid_monthly' || a === 'paid_annual'
}

/** Does this arrangement let people in through nominated Payment Options? */
export function usesJoiningDoors(a: MembershipArrangement): boolean {
  return a === 'purchase_required'
}

/**
 * What the chosen arrangement actually means, in a sentence.
 *
 * Two things each line is careful not to say. It does not promise that
 * membership includes everything inside the Collective — the
 * per-experience access settings decide that, and a creator who
 * believed otherwise would price their work wrongly. And it describes
 * the *arrangement* rather than announcing that checkout is live,
 * because paid membership is still behind a flag; the sentence stays
 * true either way.
 */
export function arrangementBlurb(a: MembershipArrangement): string {
  const separately =
    ' You can still offer individual experiences for separate purchase.'
  switch (a) {
    case 'paid_monthly':
      return 'Members pay this amount each month to belong to your'
        + ' Collective.' + separately
    case 'paid_annual':
      return 'Members pay this amount each year to belong to your'
        + ' Collective.' + separately
    case 'paid_one_time':
      return 'Members pay this amount once for ongoing membership in'
        + ' your Collective.' + separately
    case 'purchase_required':
      return 'Membership itself has no separate price. People come in by'
        + ' buying one of the options you choose below, and that one'
        + ' purchase brings them both membership and everything the'
        + ' option grants.'
    case 'invite_only':
      return 'People can only join your Collective by invitation.'
        + separately
    case 'coming_soon':
      return 'This arrangement is no longer offered. Choose Free,'
        + ' Invite only, a paid membership type, or membership with a'
        + ' purchase.'
    case 'free':
    default:
      // Free is a statement about **price**, not about admission. The
      // previous wording — "Anyone can join your Collective without
      // paying" — read as both, and was wrong about the second for
      // every private Collective: those still admit by invitation or
      // by an approved access request. Who may join is the Visibility
      // and access tab's question, and this sentence now says so
      // rather than quietly answering it.
      return 'Membership costs nothing. Who can join is still decided'
        + ' by your Visibility and access settings — openly on a public'
        + ' Collective, by invitation or an approved access request on'
        + ' a private one.' + separately
  }
}
