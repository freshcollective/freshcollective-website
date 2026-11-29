'use client'

import { useEffect, useState } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import type { BuildYourCollectiveOptions } from '@/lib/build-your-collective/types'
import type { CreatorSpaceDetail } from '@/types/platform'
import CollectiveHomePanelSafe from '../assets/CollectiveHomePanelSafe'
import CollectiveSettingsForm from './CollectiveSettingsForm'
import CollectiveHomeTab from './CollectiveHomeTab'
import DangerZone from './DangerZone'
import AreaPolicyForm from './AreaPolicyForm'
import OperatingDetailsForm from './OperatingDetailsForm'
import WelcomeEmailForm from './WelcomeEmailForm'

export type SettingsTab = 'place' | 'details' | 'visibility' | 'pricing' | 'about' | 'members'

const DEFAULT_TAB: SettingsTab = 'place'

const TAB_ORDER: { key: SettingsTab; label: string; helper?: string }[] = [
  { key: 'place',      label: 'Place & Feel', helper: 'How do you want your place to feel? Island, atmosphere and colour palette.' },
  { key: 'details',    label: 'Details',      helper: 'The name, tagline, description and operating details that define this collective.' },
  { key: 'visibility', label: 'Access & Visibility', helper: 'Who can find this collective, and which areas they can reach.' },
  { key: 'pricing',    label: 'Pricing',      helper: 'How membership works, and what it costs to belong here.' },
  { key: 'about',      label: 'About Page',   helper: 'This is the public page people see before joining your collective. Use it to explain what the collective is, who it is for and what people can expect.' },
  // Key stays ``members``: no page links to ``?tab=members``, so a
  // rename would buy nothing and cost every bookmark. Only the label
  // was wrong — the tab is about the Home a member arrives on, not the
  // sidebar panel the old name pointed at.
  { key: 'members',    label: 'Collective Home', helper: 'What members arrive on, and what they can reach from here.' },
]

function isValidTab(v: string | null): v is SettingsTab {
  return v === 'place' || v === 'details' || v === 'visibility' || v === 'pricing'
    || v === 'about' || v === 'members'
}

/** Accept older bookmarks / focus links that used the previous key.
 *  ``?tab=artwork`` was the old name for what is now ``?tab=place``. */
function normalizeTabParam(v: string | null): SettingsTab {
  if (v === 'artwork') return 'place'
  return isValidTab(v) ? v : DEFAULT_TAB
}

interface Props {
  spaceDetail: CreatorSpaceDetail
  atmosphereNames: string[]
  buildOptions: BuildYourCollectiveOptions | null
  /** Whether the resolved creator plan unlocks paid offers. Gates the
   *  paid pricing types on the Pricing tab. */
  paidOffersEnabled?: boolean
}

/**
 * SettingsTabbedShell — client wrapper that owns tab state and
 * dispatches to the correct rendering path.
 *
 *  - Details / Visibility / Pricing / About: routed through the single
 *    ``CollectiveSettingsForm`` (kept mounted so in-flight state
 *    survives tab switches).
 *  - Collective Home: ``CollectiveHomeTab`` — member directory, Home
 *    tiles and sidebar guidance, each with its own save.
 *  - Artwork: ``CollectiveHomePanel`` (presentational — links out to
 *    the collective builder for actual editing).
 */
export default function SettingsTabbedShell({
  spaceDetail, atmosphereNames, buildOptions, paidOffersEnabled = false,
}: Props) {
  const router = useRouter()
  const searchParams = useSearchParams()
  const [tab, setTab] = useState<SettingsTab>(() => normalizeTabParam(searchParams.get('tab')))

  // Sync tab state to the URL when it changes elsewhere (e.g. Home
  // page focus links point to specific tabs). Keeps browser back /
  // forward + shareable bookmarks working.
  useEffect(() => {
    const fromUrl = normalizeTabParam(searchParams.get('tab'))
    if (fromUrl !== tab) setTab(fromUrl)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams])

  function selectTab(next: SettingsTab) {
    setTab(next)
    const params = new URLSearchParams(searchParams.toString())
    if (next === DEFAULT_TAB) params.delete('tab')
    else params.set('tab', next)
    const qs = params.toString()
    router.replace(qs ? `?${qs}` : '?', { scroll: false })
  }

  void buildOptions

  const activeHelper = TAB_ORDER.find((t) => t.key === tab)?.helper

  return (
    <>
      {/* ── Tab bar ── */}
      <div className="mb-4 flex flex-wrap items-center gap-1.5">
        {TAB_ORDER.map(({ key, label }) => {
          const isActive = key === tab
          return (
            <button
              key={key}
              type="button"
              onClick={() => selectTab(key)}
              aria-current={isActive ? 'page' : undefined}
              className="rounded-full px-4 py-1.5 text-[13px] font-medium transition-colors"
              style={
                isActive
                  ? {
                      background: 'linear-gradient(135deg, #38A09E 0%, #55B8B6 100%)',
                      color: '#ffffff',
                      border: '1px solid rgba(56,160,158,0.35)',
                    }
                  : {
                      background: 'white',
                      color: '#0f766e',
                      border: '1px solid rgba(56,160,158,0.20)',
                    }
              }
            >
              {label}
            </button>
          )
        })}
      </div>

      {/* Per-tab helper copy */}
      {activeHelper && (
        <p
          className="mb-6 max-w-2xl text-[13.5px] italic leading-relaxed"
          style={{ color: 'rgba(12, 24, 38, 0.60)', fontFamily: 'Georgia, serif' }}
        >
          {activeHelper}
        </p>
      )}

      {/* Place & Feel — the emotional / visual identity of the
          Collective. Island (internally the Atlas Location) +
          atmosphere + colour palette. Presentational: edits happen
          in the build-your-collective flow. */}
      {tab === 'place' && (
        <div className="mb-5">
          <CollectiveHomePanelSafe
            slug={spaceDetail.slug}
            location={spaceDetail.location ?? null}
            atmosphereNames={atmosphereNames}
            colourPalette={spaceDetail.colour_palette ?? null}
          />
        </div>
      )}

      {/* Details tab — main identity/settings form PLUS the
          "Where does this Collective operate?" section
          (OperatingDetailsForm). The operating details are the
          real-world / practical settings and are deliberately kept
          apart from the island / atmosphere / palette on Place & Feel. */}
      {tab === 'details' && (
        <div className="mb-5">
          <OperatingDetailsForm space={spaceDetail} />
        </div>
      )}

      {/* Collective Home tab — directory, Home tiles, sidebar
          guidance. Each section saves itself; see CollectiveHomeTab
          for why they are in that order. */}
      {tab === 'members' && <CollectiveHomeTab space={spaceDetail} />}

      {/* Access & Visibility — which areas each kind of viewer may
          reach, and the welcome a first-time member receives.
          Auto-managed Collectives are excluded: their membership is
          computed, not chosen.

          *How* someone becomes a member is no longer decided here. It
          was, as a "How people join" radio pair, and that made two
          tabs both answer "is joining free or paid" — so a Collective
          could be set free to join and A$5.99/month at once. The
          choice lives on Pricing now, as one arrangement that writes
          both columns. See ``lib/membershipArrangement``. */}
      {tab === 'visibility' && !spaceDetail.auto_grant_role && (
        <div className="mb-5 space-y-5">
          <AreaPolicyForm slug={spaceDetail.slug} />
          {/* The welcome a first-time member receives. It sits with
              joining rather than with Details because that is what it
              is about: the moment somebody gets in. Excluded for
              auto-managed Collectives for the same reason the joining
              policy is — their membership is computed, not chosen, and
              nobody "joins" one. */}
          <WelcomeEmailForm slug={spaceDetail.slug} />
        </div>
      )}

      {/* Main settings form — kept mounted so in-flight field state
          survives tab switches. Internally conditional on `tab` prop. */}
      <div className={tab === 'members' || tab === 'place' ? 'hidden' : ''}>
        <CollectiveSettingsForm
          space={spaceDetail}
          tab={tab === 'members' || tab === 'place' ? 'details' : tab}
          paidOffersEnabled={paidOffersEnabled}
        />
      </div>

      {/* Danger zone — draft-Collective permanent delete. Renders only
          for drafts; the component self-hides for active/archived
          Collectives (archive lifecycle for those is a separate
          future feature). Always at the bottom, regardless of active
          tab, so a creator can find it without hunting. */}
      <DangerZone
        slug={spaceDetail.slug}
        name={spaceDetail.name}
        status={spaceDetail.status}
      />
    </>
  )
}
