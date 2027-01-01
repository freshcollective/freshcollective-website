import Link from 'next/link'
import { getSpace, getSpaceEvents, getSpaceGatheringSeries } from '@/lib/serverApi'
import { requireArea } from '@/lib/areaAccess'
import ArchivedGatheringsList from '@/components/spaces/ArchivedGatheringsList'
import { SeriesCard, type SeriesSummary } from '@/components/spaces/MemberGatheringsGrid'
import { occurrenceCountAmong, standaloneAmong } from '@/lib/seriesArchive'
import type { EventSummary, SpaceResponse } from '@/types/platform'

/**
 * Member-facing archive of past Gatherings.
 *
 * Two kinds of past thing, same as the main landing:
 *
 *   * Gathering Series that have naturally finished — fetched with
 *     ``?scope=archive``, which only ever returns a Series whose
 *     calendar end date has passed in the Collective's own timezone
 *     (never an explicitly ``archived`` one — those stay exactly as
 *     invisible to members as they always were). Presented as the
 *     same card the main landing uses for a current Series.
 *   * Individual Gatherings whose end time has passed
 *     (``?scope=archive`` on the events endpoint), minus the ones
 *     folded into a Series card above — except a Gathering whose
 *     Series is *not* in that list (draft, or put away) stays listed
 *     here in its own right, since there is no card for it to be
 *     reached through.
 */

interface Props {
  params: Promise<{ slug: string }>
}

export default async function SpaceEventsArchivePage({ params }: Props) {
  const { slug } = await params

  const [space, events, series] = await Promise.all([
    getSpace(slug),
    getSpaceEvents(slug, 'archive'),
    getSpaceGatheringSeries(slug, 'archive'),
  ]) as [SpaceResponse | null, EventSummary[], SeriesSummary[]]


  // A child of the gatherings area — never more reachable than the
  // doorway it sits behind.
  requireArea(space, 'gatherings')
  const timezone = space?.timezone ?? 'Australia/Melbourne'

  const visibleSeriesIds = new Set(series.map((s) => s.id))
  const standaloneEvents = standaloneAmong(events, visibleSeriesIds)
  const groupedCount = occurrenceCountAmong(events, visibleSeriesIds)
  const isEmpty = series.length === 0 && standaloneEvents.length === 0

  return (
    <div className="max-w-3xl">

      {/* Back link */}
      <div className="mb-6">
        <Link
          href={`/spaces/${slug}/events`}
          className="text-sm text-black transition-colors hover:text-[color:var(--fc-accent,#0d9488)]"
        >
          ← Upcoming Gatherings
        </Link>
      </div>

      {/* Heading — matches the intro style of the main page but calmer */}
      <div className="mb-8">
        <div className="mb-3 h-[2px] w-8 rounded-full"
             style={{ background: 'linear-gradient(90deg, #55D7D2 0%, transparent 100%)' }} />
        <h1 className="mb-2 font-serif text-2xl text-navy-900 md:text-3xl">
          Past Gatherings
        </h1>
        <p className="text-[14px] leading-relaxed text-black">
          Revisit previous Gatherings, recordings and shared resources from this Collective.
        </p>
      </div>

      {isEmpty ? (
        <ArchivedGatheringsList
          events={[]}
          spaceSlug={slug}
          timezone={timezone}
          emptyMessage="There are no past Gatherings to revisit yet."
        />
      ) : (
        <div className="space-y-8">
          {series.length > 0 && (
            <section>
              <div className="mb-3 flex items-baseline justify-between">
                <h2 className="font-serif text-[17px] text-navy-900">Gathering Series</h2>
                <span className="text-[12px] text-slate-500">
                  {series.length} Series
                </span>
              </div>
              <ul className="grid gap-4 sm:grid-cols-2">
                {series.map((s) => (
                  <li key={s.id}>
                    <SeriesCard spaceSlug={slug} series={s} />
                  </li>
                ))}
              </ul>
            </section>
          )}

          {standaloneEvents.length > 0 && (
            <section>
              {series.length > 0 && (
                <div className="mb-3 flex items-baseline justify-between">
                  <h2 className="font-serif text-[17px] text-navy-900">Past Gatherings</h2>
                  {groupedCount > 0 && (
                    <span className="text-[12px] text-slate-500">
                      {groupedCount} more {groupedCount === 1 ? 'session' : 'sessions'} inside the Series above
                    </span>
                  )}
                </div>
              )}
              <ArchivedGatheringsList
                events={standaloneEvents}
                spaceSlug={slug}
                timezone={timezone}
                emptyMessage="There are no past Gatherings to revisit yet."
              />
            </section>
          )}
        </div>
      )}
    </div>
  )
}
