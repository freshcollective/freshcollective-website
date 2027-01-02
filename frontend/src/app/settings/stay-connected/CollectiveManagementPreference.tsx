'use client'

/**
 * Managing your Collectives — the creator-facing half of what used to
 * be "Community".
 *
 * Topic ``collective_updates`` used to map to category ``community``,
 * which also carries ``conversations``. One switch therefore governed
 * two unrelated things: a post in a channel you follow (you, as a
 * member) and somebody joining a Collective (you, as the person who
 * runs it). Migration 196 split them. This control is the second half.
 *
 * Built exactly like ``WelcomeEmailPreference`` beside it, and for the
 * same reason: this preference cannot hang off a membership the way
 * every per-Collective card on this page does, because it is about the
 * Collectives you *run* rather than the ones you belong to.
 *
 *   GET   /api/comms/preferences/me   → the two
 *         (collective_management × channel) cells
 *   PATCH /api/comms/preferences/me   → set one cell's priority
 *
 * Both endpoints already existed. Two channels rather than one,
 * because email and in-platform are adjustable independently — a
 * creator who wants the in-app badge without the inbox traffic should
 * be able to say so.
 *
 * Rendered for every member rather than only for creators. A
 * client-side "is this person a creator" guess would have to read
 * membership rows, and an owner who holds no membership row of their
 * own is precisely the case that made the Gathering booking
 * notification reach nobody. Hiding the switch from a creator is a
 * worse failure than showing it to a member who runs nothing, for whom
 * it is simply inert.
 */

import { useCallback, useEffect, useState } from 'react'
import { apiUrl } from '@/lib/api'
import { Switch } from '@/components/platform'

const CATEGORY = 'collective_management'
const ON = 'immediate'
const OFF = 'silent'

const CHANNELS: { channel: string; label: string; description: string }[] = [
  {
    channel: 'email_transactional',
    label: 'Email',
    description:
      'Hear by email when somebody joins, or asks to join, a Collective you manage.',
  },
  {
    channel: 'in_app',
    label: 'In Fresh Collective',
    description:
      'Show these in your notifications when you’re here.',
  },
]

interface PreferenceCell {
  channel: string
  priority: string
  is_locked: boolean
  origin: 'override' | 'default'
}

interface PreferenceCategoryRow {
  category_key: string
  cells: PreferenceCell[]
}

interface MyPreferences {
  categories: PreferenceCategoryRow[]
}

function readCells(body: MyPreferences): Record<string, PreferenceCell> {
  const row = body.categories.find((c) => c.category_key === CATEGORY)
  const out: Record<string, PreferenceCell> = {}
  for (const cell of row?.cells ?? []) out[cell.channel] = cell
  return out
}

export default function CollectiveManagementPreference() {
  const [cells, setCells] = useState<Record<string, PreferenceCell>>({})
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState<string | null>(null)
  const [saved, setSaved] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // Absent when the category has not been seeded — an older backend,
  // or a frontend deployed ahead of migration 196. The control hides
  // itself rather than offering switches that write nowhere.
  const [present, setPresent] = useState(true)

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const res = await fetch(apiUrl('/api/comms/preferences/me'), {
          credentials: 'include',
        })
        if (!res.ok) throw new Error(String(res.status))
        const body: MyPreferences = await res.json()
        const found = readCells(body)
        if (cancelled) return
        if (Object.keys(found).length === 0) {
          setPresent(false)
          return
        }
        setCells(found)
      } catch {
        // A read failure leaves the switches alone rather than
        // guessing. Showing "off" because a request failed would be a
        // lie a creator might act on.
        if (!cancelled) setPresent(false)
      } finally {
        if (!cancelled) setLoaded(true)
      }
    })()
    return () => { cancelled = true }
  }, [])

  const onToggle = useCallback(async (channel: string, next: boolean) => {
    const previous = cells[channel]
    setCells((c) => ({
      ...c,
      [channel]: { ...c[channel], priority: next ? ON : OFF },
    }))
    setSaving(channel)
    setSaved(null)
    setError(null)
    try {
      const res = await fetch(apiUrl('/api/comms/preferences/me'), {
        method: 'PATCH',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          preferences: [{
            category_key: CATEGORY,
            channel,
            priority: next ? ON : OFF,
          }],
        }),
      })
      if (!res.ok) throw new Error(String(res.status))
      const body: MyPreferences = await res.json()
      // Trust what came back, not what was sent.
      setCells(readCells(body))
      setSaved(channel)
      window.setTimeout(() => setSaved(null), 1800)
    } catch {
      if (previous) setCells((c) => ({ ...c, [channel]: previous }))
      setError('That change didn’t save. Please try again.')
    } finally {
      setSaving(null)
    }
  }, [cells])

  if (!present) return null

  return (
    <section className="mb-5 rounded-2xl border border-slate-200 bg-white px-5 py-4">
      <h2 className="text-[15px] font-medium text-navy-900">
        Managing your Collectives
      </h2>
      <p className="mt-1 text-[12.5px] leading-relaxed text-slate-600">
        Stay informed about new members, access requests and other activity
        relating to the Collectives you manage. Separate from the
        conversation notifications below, so you can keep one without
        the other.
      </p>
      <div className="mt-3 divide-y divide-slate-100">
        {CHANNELS.map(({ channel, label, description }) => {
          const cell = cells[channel]
          const id = `stay-connected-collective-management-${channel}`
          return (
            <div key={channel} className="flex items-start gap-4 py-2.5">
              <div className="min-w-0 flex-1">
                <label
                  htmlFor={id}
                  className="block cursor-pointer text-[13.5px] font-medium text-navy-900"
                >
                  {label}
                </label>
                <p className="mt-0.5 text-[12px] leading-relaxed text-slate-600">
                  {description}
                </p>
              </div>
              <div className="flex shrink-0 items-center gap-2 pt-1">
                <span
                  className={[
                    'text-[11px] font-medium transition-opacity',
                    saved === channel
                      ? 'opacity-100 text-teal-700'
                      : 'opacity-0',
                  ].join(' ')}
                  aria-hidden="true"
                >
                  Saved
                </span>
                <Switch
                  id={id}
                  checked={(cell?.priority ?? ON) !== OFF}
                  disabled={
                    !loaded || saving === channel || Boolean(cell?.is_locked)
                  }
                  onChange={(e) => void onToggle(channel, e.target.checked)}
                />
              </div>
            </div>
          )
        })}
      </div>
      <span aria-live="polite" aria-atomic="true" className="sr-only">
        {saving ? 'Saving' : saved ? 'Saved' : ''}
      </span>
      {error && <p className="mt-2 text-[12px] text-rose-700">{error}</p>}
    </section>
  )
}
