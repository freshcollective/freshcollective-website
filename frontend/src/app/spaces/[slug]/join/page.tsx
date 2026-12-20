import { notFound } from 'next/navigation'
import Link from 'next/link'

import { getJoiningOffer, getMe } from '@/lib/serverApi'
import JoinOfferClient from './JoinOfferClient'
import type { JoiningOffer } from '@/types/platform'

type Props = { params: Promise<{ slug: string }> }

/**
 * Complete your membership — the one page an invited or approved person
 * can always reach.
 *
 * Why this page exists. A Collective with ``visibility='private'``
 * answers 404 from ``GET /api/spaces/{slug}`` to anybody without an
 * active membership, and the public About fallback is allowlisted to
 * World Builders alone. So on a private **paid** Collective the invited
 * and the approved had nowhere to pay: the 402 from invite acceptance
 * and the approval notification both pointed at an About page that does
 * not render for them.
 *
 * The private boundary is not relaxed to fix that. This page reads one
 * purpose-built endpoint, ``/joining-offer``, which serves a thin
 * allowlist — what the Collective is, who runs it, what it costs — and
 * only to somebody holding a pending invitation or an approved access
 * request. **Eligibility is decided server-side.** This page cannot
 * widen it: without eligibility the endpoint returns 404 and so does
 * this route.
 *
 * Deliberately absent, because the endpoint does not carry them: the
 * About story, the guidance bodies, Pathways, Gatherings,
 * Conversations, any member data and any count. None of that is needed
 * to decide whether to pay, and none of it belongs to somebody who has
 * not joined.
 *
 * ``noindex``: a joining page for one named person is not a public
 * document, and for a private Collective its existence is not public
 * either.
 */
export const metadata = {
  title: 'Complete your membership · Fresh Collective',
  robots: { index: false, follow: false },
}

export default async function JoinPage({ params }: Props) {
  const { slug } = await params

  const [offer, me] = await Promise.all([
    getJoiningOffer(slug) as Promise<JoiningOffer | null>,
    getMe(),
  ])

  // No eligibility, no Collective, or signed out — one answer for all
  // three. The endpoint already refuses to distinguish them, and this
  // page must not either.
  if (!offer || !me) notFound()

  return (
    <main className="mx-auto w-full max-w-[560px] px-5 py-12">
      <JoinOfferClient offer={offer} />

      {offer.space.about_readable && (
        <p className="mt-6 text-center text-[13px]">
          <Link
            href={`/spaces/${offer.space.slug}/about`}
            className="text-black underline underline-offset-2"
          >
            Read more about this collective
          </Link>
        </p>
      )}
    </main>
  )
}
