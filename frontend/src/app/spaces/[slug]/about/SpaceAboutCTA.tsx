'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import Link from 'next/link'

import {
  PUBLIC_ABOUT_CTA_HREF,
  PUBLIC_ABOUT_CTA_LABEL,
} from '@/lib/publicCollectiveAbout'
import { apiUrl } from '@/lib/api'
import { isPaidPricingType } from '@/lib/pricing'
import { publicJoinCta } from '@/lib/publicJoinCta'
import VerifyEmailBanner from '@/components/settings/VerifyEmailBanner'
import JoiningDoors from './JoiningDoors'
import SubscribeButton from '@/components/membership/SubscribeButton'
import {
  formatDay, JOIN_LABEL, joinVerb, offerPhrase, owesConversion,
  paidJoinAction,
} from '@/lib/membership'
import type { CollectivePaletteMeta } from '@/lib/collectivePalette'
import { collectivePath } from '@/lib/routes'
import type {
  JoinPolicy, JoiningOption, MembershipState, PricingType,
} from '@/types/platform'

type CTAState = 'idle' | 'loading' | 'joined' | 'requested' | 'error'

interface Props {
  slug: string
  isPublic: boolean
  isMember: boolean
  isLoggedIn: boolean
  hasPendingRequest: boolean
  hasPendingInvite: boolean
  canManage: boolean
  pricingType: PricingType
  /** When set, membership is auto-managed by Fresh Collective. Non-members
   *  see a soft restricted state — no join button, no self-service CTA. */
  autoGrantRole?: string | null
  /** 'open' keeps the free Join action exactly as it was. */
  joinPolicy?: JoinPolicy
  /** Published, creator-nominated doors. Only consulted when the
   *  policy is purchase_required. */
  joiningOptions?: JoiningOption[]
  /** Stage 4 — whether a discount code may be offered on these doors.
   *  Resolved server-side from UNIVERSAL_DISCOUNT_CODES_ENABLED. */
  discountCodesEnabled?: boolean
  /** Collective palette, so the purchase CTAs feel like this place. */
  palette?: CollectivePaletteMeta | null
  /**
   * The viewer's own membership and billing state for this Collective,
   * from `/membership/state`. Only fetched where membership is priced,
   * so null means either "not applicable" or "signed out" — never
   * "not a member", which `isMember` answers.
   */
  membershipState?: MembershipState | null
  /** The viewer's email address, and whether they have verified it.
   *  Both null when signed out. Every door below — joining,
   *  requesting access, buying — is refused by the backend until
   *  verification completes, so offering one would be offering a
   *  refusal. */
  viewerEmail?: string | null
  emailVerified?: boolean
}

export default function SpaceAboutCTA({
  slug,
  isPublic,
  isMember,
  isLoggedIn,
  hasPendingRequest,
  hasPendingInvite,
  canManage,
  pricingType,
  autoGrantRole,
  joinPolicy = 'open',
  joiningOptions = [],
  discountCodesEnabled = false,
  palette = null,
  membershipState = null,
  viewerEmail = null,
  emailVerified = true,
}: Props) {
  const router = useRouter()
  const [state, setState] = useState<CTAState>('idle')
  const [error, setError] = useState<string | null>(null)

  async function handleJoin() {
    setState('loading')
    setError(null)
    try {
      const res = await fetch(apiUrl(`/api/spaces/${slug}/join`), {
        method: 'POST',
        credentials: 'include',
      })
      if (res.ok) {
        setState('joined')
        router.push(collectivePath(slug))
      } else {
        const body = await res.json().catch(() => ({}))
        // The join door answers with a structured detail for anything
        // it can explain — a fee that is owed, or a fee that cannot be
        // paid right now — and only a bare string for the rest.
        // Reading the string alone turned every explained refusal into
        // "Could not join. Please try again.", which is both unhelpful
        // and wrong: trying again is exactly what will not work.
        const detail = body?.detail
        setError(
          typeof detail === 'string'
            ? detail
            : (typeof detail?.message === 'string'
                ? detail.message
                : 'Could not join. Please try again.'),
        )
        setState('error')
      }
    } catch {
      setError('Something went wrong. Please try again.')
      setState('error')
    }
  }

  async function handleRequestAccess() {
    setState('loading')
    setError(null)
    try {
      const res = await fetch(apiUrl(`/api/spaces/${slug}/request-access`), {
        method: 'POST',
        credentials: 'include',
      })
      if (res.ok) {
        // An approval the viewer already holds is not a pending
        // request, and showing "Request pending" would tell somebody
        // who may pay right now to sit and wait. Only reachable from a
        // stale page — the purchase button takes this branch's place
        // once the server says ``can_subscribe`` — so the honest answer
        // is to refetch and let the CTA re-decide.
        const body = await res.json().catch(() => ({}))
        if (body?.already_approved === true) {
          router.refresh()
          return
        }
        setState('requested')
      } else {
        const body = await res.json().catch(() => ({}))
        setError(typeof body.detail === 'string' ? body.detail : 'Could not send request. Please try again.')
        setState('error')
      }
    } catch {
      setError('Something went wrong. Please try again.')
      setState('error')
    }
  }

  const tealBtn = 'block w-full rounded-xl px-4 py-2.5 text-center text-[14px] font-semibold text-white transition-opacity hover:opacity-90'
  // Palette-aware primary CTA. Falls back to Fresh Collective teal.
  const tealStyle = {
    background:
      'linear-gradient(135deg, var(--fc-accent, #38A09E) 0%, var(--fc-accent-strong, #55B8B6) 100%)',
  }
  const ghostBtn = 'block w-full rounded-xl border border-slate-200 px-4 py-2 text-center text-[13px] font-medium text-black transition-colors hover:bg-slate-50'

  /**
   * The private Collective's own door: ask to be let in, or wait.
   *
   * One renderer because there are now two ways to arrive at it — a
   * free private Collective, and a paid one whose purchase was refused
   * for want of an invitation or approval. Two copies would be two
   * places for the wording to drift, and the paid caller needs the
   * extra line explaining that approval is not the end of it.
   *
   * ``note`` is the refusal's own message, shown above the button so
   * the visitor knows the fee still applies once they are approved.
   * Null for the free door, which has nothing extra to say.
   */
  function privateRequestDoor(note: string | null) {
    if (hasPendingRequest || state === 'requested') {
      return (
        <div className="flex flex-col gap-2">
          <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-2.5 text-center text-[13px] font-medium text-slate-500">
            Request pending
          </div>
          {note && (
            <p className="text-center text-[12px] text-slate-500">{note}</p>
          )}
        </div>
      )
    }
    return (
      <div className="flex flex-col gap-2">
        {note && (
          <p className="text-center text-[12px] text-slate-500">{note}</p>
        )}
        <button
          onClick={handleRequestAccess}
          disabled={state === 'loading'}
          className={tealBtn + ' disabled:opacity-60'}
          style={tealStyle}
        >
          {state === 'loading' ? 'Sending…' : 'Request access'}
        </button>
        {error && <p className="text-center text-[12px] text-red-500">{error}</p>}
      </div>
    )
  }

  // Auto-managed collectives (e.g. World Builders) — non-members see a
  // soft restricted state. No self-service join and no request-access:
  // both endpoints refuse these Collectives outright, so offering
  // either would be a button that cannot work.
  //
  // This branch used to stop there, deliberately — "no speculative
  // 'become a Creator' CTA" — on the reasoning that World Builders was
  // not discoverable, so anybody reading this had arrived by a link
  // and did not need recruiting. That reasoning no longer holds: the
  // Collective now has a public card on Explore and a public About
  // page, and a visitor who followed them there has asked, in effect,
  // how to get in. The answer is the creator route, so it is offered.
  //
  // Members fall through to the normal "Enter collective" flow below.
  if (autoGrantRole && !isMember) {
    return (
      <div className="flex flex-col gap-3">
        <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-center text-[13px] text-slate-600">
          Exclusively for Fresh Collective Creators. Membership is granted
          automatically when you become one.
        </div>
        <Link
          href={PUBLIC_ABOUT_CTA_HREF}
          className={tealBtn}
          style={tealStyle}
        >
          {PUBLIC_ABOUT_CTA_LABEL}
        </Link>
      </div>
    )
  }

  // Already a member.
  //
  // Belonging and paying to belong are different facts, so this branch
  // can carry both: someone who is inside still sees the way in, and a
  // member of a Collective that has started charging *also* sees the
  // subscription they now owe. Hiding the second because the first is
  // true would leave a converting member with no way to act before
  // their deadline — and showing only the second would tell somebody
  // who already belongs that they do not.
  if (isMember) {
    const owesSubscription = owesConversion(membershipState)
    const deadline = membershipState?.transition.effective_on ?? null
    return (
      <div className="flex flex-col gap-2">
        {owesSubscription && (
          <>
            <p
              className="rounded-xl border px-4 py-2.5 text-[13px] leading-relaxed"
              style={{
                borderColor: '#E6C4BA',
                background: '#FBEDE9',
                color: '#0C1826',
              }}
            >
              {deadline
                ? `Membership payment required from ${formatDay(
                    deadline, membershipState?.space?.timezone,
                  )}.`
                : 'This collective now needs a paid membership.'}
              {' '}{joinVerb(membershipState?.offer?.pricing_type) === 'Subscribe'
                ? 'Subscribe to keep access to members-only experiences.'
                : 'Rejoin to keep access to members-only experiences.'}
            </p>
            <SubscribeButton
              slug={slug}
              label={
                // Same rule as the join button below: the verb follows
                // the arrangement, so a one-time membership is never
                // offered as a subscription.
                offerPhrase(membershipState!)
                  ? `${joinVerb(membershipState?.offer?.pricing_type)}`
                    + ` — ${offerPhrase(membershipState!)}`
                  : joinVerb(membershipState?.offer?.pricing_type)
              }
              className={tealBtn}
              style={tealStyle}
            />
          </>
        )}
        <Link
          href={`/spaces/${slug}`}
          className={owesSubscription ? ghostBtn : tealBtn}
          style={owesSubscription ? undefined : tealStyle}
        >
          Enter collective
        </Link>
        {canManage && (
          <Link href="/creator-studio" className={ghostBtn}>
            Manage collective
          </Link>
        )}
      </div>
    )
  }

  // Signed in, and not verified yet.
  //
  // Placed after the member and caretaker branches on purpose: an
  // existing member is already inside and has nothing here to be
  // stopped from doing. Everything below this line — purchase-
  // required, paid membership, free joining, requesting access —
  // calls an endpoint behind ``get_verified_current_user``, so each
  // of those buttons would be a door that refuses. The notice says
  // why, and keeps the resend action within reach.
  if (isLoggedIn && !emailVerified) {
    return (
      <VerifyEmailBanner
        email={viewerEmail ?? ''}
        context="page"
        variant="inline"
      />
    )
  }

  // Purchase-required: there is no free door, for anyone. Checked
  // before the signed-out branch below — that one offers "Join
  // collective", which promises free membership this Collective does
  // not have — and before the pricing_type branches, which are
  // display strings while this is the server-enforced policy.
  //
  // Deliberately after the member / manager / pending-invite states
  // above: someone who is already inside is not shown a door.
  if (joinPolicy === 'purchase_required') {
    return (
      <JoiningDoors
        slug={slug}
        options={joiningOptions}
        isLoggedIn={isLoggedIn}
        discountCodesEnabled={discountCodesEnabled}
        isMember={isMember}
        palette={palette}
      />
    )
  }

  // Not logged in — and most likely without an account at all.
  //
  // This branch used to offer one button, to sign in. Somebody who
  // followed an external link here and has never used Fresh
  // Collective could not act on it, and the header's signup link is
  // easy to miss. Account creation is the primary action now, with
  // signing in beside it rather than instead of it.
  //
  // The wording comes from ``publicJoinCta`` so this page, the
  // Pathway, the Gathering and the Series cannot drift apart, and so
  // the three separate free-or-paid questions stay separate: the
  // account is free, this Collective may not be, and neither answers
  // for any experience inside it.
  //
  // Nothing is granted here. The visitor returns to this page and
  // meets exactly the door they would have met anyway — free join,
  // paid checkout, invitation or access request — each still decided
  // by the server.
  if (!isLoggedIn) {
    const cta = publicJoinCta({
      kind: 'collective',
      destination: `/spaces/${slug}/about`,
      isPaid: isPaidPricingType(pricingType),
      restriction: pricingType === 'invite_only'
        ? 'invite_only'
        : !isPublic ? 'request_access' : null,
    })
    return (
      <div className="flex flex-col gap-2">
        <Link href={cta.primaryHref} className={tealBtn} style={tealStyle}>
          {cta.primaryLabel}
        </Link>
        <p className="text-center text-[12.5px] text-slate-600">
          {cta.secondaryPrompt}{' '}
          <Link
            href={cta.secondaryHref}
            className="font-medium underline underline-offset-2"
            style={{ color: 'var(--fc-accent, #0f766e)' }}
          >
            {cta.secondaryLabel}
          </Link>
        </p>
      </div>
    )
  }

  // Has pending invite
  if (hasPendingInvite) {
    return (
      <div className="flex flex-col gap-2">
        <div
          className="rounded-xl border px-4 py-2.5 text-center text-[13px] font-medium"
          style={{
            borderColor: 'var(--fc-accent-line, #99f6e4)',
            background: 'var(--fc-accent-soft, #f0fdfa)',
            color: 'var(--fc-accent, #0f766e)',
          }}
        >
          You have a pending invite — check your email
        </div>
        <Link href="/login" className={ghostBtn}>
          Sign in to accept
        </Link>
      </div>
    )
  }

  // Invite-only pricing — no self-service join or request
  if (pricingType === 'invite_only') {
    return (
      <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-2.5 text-center text-[13px] font-medium text-slate-500">
        Invite only
      </div>
    )
  }

  // Coming-soon pricing — no join button yet
  if (pricingType === 'coming_soon') {
    return (
      <div className="rounded-xl border border-amber-100 bg-amber-50 px-4 py-2.5 text-center text-[13px] font-medium text-amber-700">
        Paid access coming soon
      </div>
    )
  }

  // Paid collective. Monthly membership is a real recurring
  // subscription and opens Stripe through the Stage 5A.1 endpoint;
  // the server prices it, so nothing about the amount travels from
  // here.
  //
  // Annual and one-off joining fees are NOT wired to a purchase
  // journey yet (Stage 5A.3c), and the rule for those is that the
  // page must not imply otherwise — a button that opened a checkout
  // which refuses would be worse than saying so. They keep a link to
  // the existing enquiry route rather than a payment action.
  if (isPaidPricingType(pricingType)) {
    // Signed out is already handled above, before this branch is
    // reached — so by here the member is signed in and the action is
    // a real checkout rather than a trip to the login page.
    //
    // All three paid arrangements open the same endpoint: the server
    // reads the Collective's pricing and chooses subscription or
    // payment mode. Asking the browser to know which would be asking
    // it to know a price, which is the one thing it must not.
    //
    // What the button says, and whether there is one at all, comes
    // from ``paidJoinAction`` — the backend's ``can_subscribe`` is the
    // authority, and the label quotes the Collective's own offer. This
    // branch stays above the ``isPublic`` one below on purpose: a
    // public paid Collective must never fall through to free joining.
    const action = paidJoinAction(membershipState)
    if (action.kind === 'subscribe') {
      return (
        <SubscribeButton
          slug={slug}
          label={action.label}
          className={tealBtn}
          style={tealStyle}
        />
      )
    }
    // Refused for want of an invitation or an approval — so offer the
    // door that fixes it.
    //
    // Stage 5A.4d. The refusal message already said "request access
    // from its creator", and on a private paid Collective there was no
    // way to do it: this branch sits above the private request-access
    // flow below and returned a message box instead of reaching it. A
    // visitor was told what to do and given nothing to do it with.
    //
    // The fee is not waived by asking — the same message that follows
    // the request says so, and the purchase button only appears once
    // the server's ``can_subscribe`` turns true. What changes is that
    // the first step exists.
    if (
      membershipState?.actions.subscribe_refusal
        === 'membership_join_not_permitted'
      && !isPublic
      && isLoggedIn
    ) {
      return privateRequestDoor(action.message)
    }
    // Not actionable, and deliberately not a free-join button: this
    // Collective charges for membership whether or not it can be
    // bought this minute.
    return (
      <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-2.5 text-center text-[13px] font-medium text-slate-500">
        {action.message}
      </div>
    )
  }

  // Public collective — join flow
  if (isPublic) {
    // Membership Terms sit beside the action they apply to. Subtle,
    // and only on the surface where someone is about to become a
    // member — not on every page of the Collective.

    if (state === 'joined') {
      return (
        <div
          className="rounded-xl border px-4 py-2.5 text-center text-[13px] font-medium"
          style={{
            borderColor: 'var(--fc-accent-line, #99f6e4)',
            background: 'var(--fc-accent-soft, #f0fdfa)',
            color: 'var(--fc-accent, #0f766e)',
          }}
        >
          Joined! Redirecting…
        </div>
      )
    }
    return (
      <div className="flex flex-col gap-2">
        <button
          onClick={handleJoin}
          disabled={state === 'loading'}
          className={tealBtn + ' disabled:opacity-60'}
          style={tealStyle}
        >
          {state === 'loading' ? 'Joining…' : JOIN_LABEL}
        </button>
        {error && <p className="text-center text-[12px] text-red-500">{error}</p>}
      </div>
    )
  }

  // Private collective — request access flow
  return privateRequestDoor(null)
}
