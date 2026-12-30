import Link from 'next/link'
import { notFound } from 'next/navigation'

import { getActiveCreatorSpace, getCreatorSeriesAttendance } from '@/lib/serverApi'
import type { SeriesAttendanceReport } from '@/lib/seriesAttendance'
import SeriesAttendanceClient from './SeriesAttendanceClient'

/**
 * Gathering Series attendance report.
 *
 * Server component, one request. Every figure — sessions, attendees,
 * the matrix, each attendee's history — arrives together, because a
 * twenty-session term with forty members would otherwise be hundreds
 * of round trips for a page that only reads.
 */

interface Props {
  params: Promise<{ seriesSlug: string }>
}

export const metadata = {
  title: 'Series attendance · Creator Studio · Fresh Collective',
}

export default async function SeriesAttendancePage({ params }: Props) {
  const { seriesSlug } = await params
  const activeSpace = await getActiveCreatorSpace()

  if (!activeSpace) {
    return (
      <div className="w-full max-w-[1180px] px-8 py-8 md:px-10 md:py-10">
        <h1 className="font-serif text-2xl text-navy-900 md:text-3xl">
          Series attendance
        </h1>
        <div className="mt-6 rounded-2xl border border-dashed border-slate-200 bg-white p-8 text-center">
          <p className="text-[14px] leading-relaxed text-black">
            Select a Collective first from{' '}
            <Link href="/creator-studio" className="font-medium text-teal-700 hover:underline">
              My World
            </Link>.
          </p>
        </div>
      </div>
    )
  }

  // 403 and 404 both mean "not yours or not there". Neither is
  // distinguished here, for the same reason the API does not
  // distinguish them to a stranger.
  const report = (await getCreatorSeriesAttendance(
    activeSpace.slug, seriesSlug,
  )) as SeriesAttendanceReport | null
  if (!report) notFound()

  return (
    <SeriesAttendanceClient report={report} spaceSlug={activeSpace.slug} />
  )
}
