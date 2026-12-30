'use client'

/**
 * SEC-009 — warm banner shown wherever an unverified account is about
 * to meet something it cannot do yet. Includes a resend action.
 *
 * The banner is UI-only; every trust action is enforced by the
 * backend via ``get_verified_current_user``. This surface exists so
 * legitimate users have a clear, calm route to complete verification
 * — no scary red bar, no hostage-taking modal.
 *
 * Why it now says who the email is from
 * -------------------------------------
 * Somebody who followed an external link to a Collective is trying to
 * join *that* Collective, and will look for a message from its
 * creator. The verification email comes from Fresh Collective, so a
 * banner that does not say so sends them hunting for the wrong
 * sender — and then to the spam folder for a message that was never
 * going to be there. Naming the sender is the whole difference
 * between a five-second step and an abandoned signup.
 *
 * ``context`` adapts only the closing instruction. On /dashboard
 * "return here" is meaningless because they are already somewhere
 * general; on a Collective, Pathway, Gathering or Series page it is
 * exactly what they need to be told. Everything above that line is
 * identical by design — one wording wherever we ask for this.
 */

import { useState } from 'react'

export type VerifyEmailContext = 'page' | 'dashboard'

export default function VerifyEmailBanner({
  email, context = 'dashboard', variant = 'page',
}: {
  email: string
  /** ``page`` closes with "return to this page"; ``dashboard`` with
   *  the general form. Nothing else differs. */
  context?: VerifyEmailContext
  /** ``page`` keeps the full-width chrome /dashboard composes it
   *  with. ``inline`` drops it so the same notice sits inside a
   *  narrow CTA card without inheriting page padding. The notice
   *  itself is identical — one wording, two frames. */
  variant?: 'page' | 'inline'
}) {
  const [state, setState] = useState<'idle' | 'sending' | 'sent' | 'error'>('idle')
  const [error, setError] = useState<string | null>(null)

  async function resend() {
    setState('sending')
    setError(null)
    try {
      const res = await fetch('/api/auth/verify-email/resend', {
        method: 'POST',
        credentials: 'include',
      })
      if (res.ok) {
        setState('sent')
      } else {
        // 429 rate-limited, or 401 (session expired mid-flow) — surface
        // a generic-and-warm hint rather than a raw status code.
        setState('error')
        setError(
          res.status === 429
            ? "You've asked a few times just now. Try again in a minute."
            : 'We couldn’t send a fresh link right now. Please try again shortly.',
        )
      }
    } catch {
      setState('error')
      setError('We couldn’t reach Fresh Collective to resend. Please try again.')
    }
  }

  return (
    <div
      className={
        variant === 'inline' ? '' : 'mx-auto max-w-[1440px] px-6 pt-6 md:px-10'
      }
      role="status"
      aria-live="polite"
    >
      <div
        className="rounded-2xl border p-5 md:p-6"
        style={{
          borderColor: '#E4DAC6',
          background: '#F6EFE0',
          color: '#0C1826',
        }}
      >
        <p className="font-serif text-[17px] leading-snug md:text-[18px]">
          You&rsquo;re almost there!
        </p>
        <p className="mt-2 text-[14px] leading-relaxed opacity-90 md:text-[15px]">
          Please verify your email address before continuing.
        </p>
        <p className="mt-2 text-[14px] leading-relaxed opacity-90 md:text-[15px]">
          We&rsquo;ve sent you a verification email from{' '}
          <span className="font-medium">Fresh Collective</span> to{' '}
          <span className="font-medium">{email}</span>. If you can&rsquo;t find
          it in your inbox, please check your spam or junk folder.
        </p>
        <p className="mt-2 text-[14px] leading-relaxed opacity-90 md:text-[15px]">
          {context === 'page'
            ? 'Once you’ve verified your email, return to this page to continue.'
            : 'Once you’ve verified your email, refresh this page to continue.'}
        </p>

        {state === 'sent' ? (
          <p className="mt-3 text-[14px] font-medium" style={{ color: '#3A6B4E' }}>
            A fresh link is on its way — please check your inbox.
          </p>
        ) : (
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={resend}
              disabled={state === 'sending'}
              className="rounded-full px-4 py-2 text-[14px] font-medium transition disabled:opacity-60"
              style={{
                background: '#0C1826',
                color: '#FAFAF8',
              }}
            >
              {state === 'sending' ? 'Sending…' : 'Resend verification email'}
            </button>
            {state === 'error' && error ? (
              <span className="text-[13px]" style={{ color: '#7A4A3A' }}>
                {error}
              </span>
            ) : null}
          </div>
        )}
      </div>
    </div>
  )
}
