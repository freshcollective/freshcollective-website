'use client'

/**
 * Gathering Series attendance report.
 *
 * Read-only, by design and not merely by omission: there is no
 * mutation anywhere in this file. Corrections still happen where they
 * always have — Reopen the individual Gathering, fix it, Finish it
 * again — and every row here links to that page rather than
 * reimplementing a slice of it.
 *
 * Every figure comes from the server in one request, including each
 * attendee's history, so opening a detail panel costs nothing and a
 * forty-person term is not forty round trips.
 *
 * Visual language is the single-gathering dashboard's: the same
 * metric cards, the same attendance ring, the same chip tones. A
 * creator moving between the two should not feel they have changed
 * product.
 */

import { useMemo, useState } from 'react'
import Link from 'next/link'

import { formatCalendarDate } from '@/lib/dateTime'

import {
  attendanceSentence,
  donutSegments,
  filterAttendees,
  formatAverage,
  formatCompletion,
  formatRate,
  historicalCaveat,
  matrixStateLabel,
  sessionStatusLabel,
  sessionStatusTone,
  sortAttendees,
  sortSessions,
  extremeSessionsSentence,
  trendBarPixels,
  TREND_PLOT_HEIGHT,
  type AttendeeSortKey,
  type MatrixState,
  type SeriesAttendanceReport,
  type SeriesAttendeeRow,
  type SessionSortKey,
} from '@/lib/seriesAttendance'

type Tab = 'overview' | 'sessions' | 'attendees'

const INK = 'var(--fc-ink-primary, #0C1826)'
const MUTED = 'rgba(12,24,38,0.60)'
const FAINT = 'rgba(12,24,38,0.45)'
const CARD =
  'rounded-[var(--fc-radius-lg,14px)] border border-[color:var(--fc-border-hairline,rgba(15,30,55,0.08))] bg-white'

/** The matrix palette. Absent and no-booking are deliberately far
 *  apart — conflating them is the report's easiest mistake. */
const CELL: Record<MatrixState, { bg: string; fg: string; mark: string }> = {
  attended:     { bg: '#38A09E', fg: '#FFFFFF', mark: '●' },
  absent:       { bg: 'rgba(185,28,28,0.12)', fg: '#B91C1C', mark: '×' },
  not_recorded: { bg: 'rgba(217,119,6,0.14)', fg: '#A3600B', mark: '?' },
  none:         { bg: 'transparent', fg: 'rgba(12,24,38,0.22)', mark: '·' },
}

function fmtDate(iso: string | null, tz: string | null): string {
  if (!iso) return '—'
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(iso)
  const d = new Date(hasZone ? iso : `${iso}Z`)
  if (Number.isNaN(d.getTime())) return '—'
  try {
    return d.toLocaleDateString('en-AU', {
      day: 'numeric', month: 'short', year: 'numeric',
      ...(tz ? { timeZone: tz } : {}),
    })
  } catch {
    return d.toLocaleDateString('en-AU')
  }
}

/** "15 Oct" — a session's day inside a Series everybody already
 *  knows the year of. The chart and the most/least lines are read as
 *  one row of dates, so the year is noise in both. */
function fmtDayMonth(iso: string | null, tz: string | null): string {
  if (!iso) return '\u2014'
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(iso)
  const d = new Date(hasZone ? iso : `${iso}Z`)
  if (Number.isNaN(d.getTime())) return '\u2014'
  try {
    return d.toLocaleDateString('en-AU', {
      day: 'numeric', month: 'short',
      ...(tz ? { timeZone: tz } : {}),
    })
  } catch {
    return d.toLocaleDateString('en-AU', { day: 'numeric', month: 'short' })
  }
}

function fmtTime(iso: string | null, tz: string | null): string {
  if (!iso) return ''
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(iso)
  const d = new Date(hasZone ? iso : `${iso}Z`)
  if (Number.isNaN(d.getTime())) return ''
  try {
    return d.toLocaleTimeString('en-AU', {
      hour: 'numeric', minute: '2-digit', hour12: true,
      ...(tz ? { timeZone: tz } : {}),
    }).replace(/\s*([ap])\.?m\.?$/i, (_m, p) => ` ${p.toLowerCase()}m`)
  } catch {
    return ''
  }
}

export default function SeriesAttendanceClient({
  report, spaceSlug,
}: {
  report: SeriesAttendanceReport
  spaceSlug: string
}) {
  const [tab, setTab] = useState<Tab>('overview')
  const { header, summary } = report
  const tz = header.space_timezone
  const caveat = historicalCaveat(summary)

  const gatheringHref = (eventId: string) =>
    `/creator/spaces/${spaceSlug}/events/${eventId}/attendance`

  return (
    <div className="w-full max-w-[1180px] px-5 py-6 md:px-10 md:py-10">
      {/* ── Back, then header ───────────────────────────────────── */}
      <Link
        href={`/creator-studio/gathering-series/${header.series_slug}`}
        className="inline-flex items-center gap-1.5 text-[12.5px] font-medium"
        style={{ color: MUTED }}
      >
        ← Back to {header.series_title}
      </Link>

      <header className={`${CARD} mt-4 p-5 md:p-6`}>
        <p className="text-[12px]" style={{ color: FAINT }}>{header.space_name}</p>
        <h1 className="mt-1 font-serif text-[26px] leading-tight md:text-[30px]" style={{ color: INK }}>
          {header.series_title}
        </h1>
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px]" style={{ color: MUTED }}>
          <Chip tone={header.series_status === 'published' ? 'ok' : 'quiet'}>
            {header.series_status}
          </Chip>
          {/* The Series window is a pair of CALENDAR DATES, not
              instants: ``<input type="date">`` stores them as
              ``YYYY-MM-DDT00:00:00`` and ``YYYY-MM-DDT23:59:59``.
              Read as UTC and shown in Melbourne, that end-of-day
              encoding lands on the following morning — which is why
              this page said 13 Dec where the Series itself said 12.
              ``formatCalendarDate`` reads the date part and formats
              it with no timezone round-trip, exactly as the Series
              page does, so the two cannot drift apart again.
              Session rows below are genuine instants and keep the
              timezone-aware formatter. */}
          <span>
            {header.starts_at ? formatCalendarDate(header.starts_at) : '\u2014'}
            {header.ends_at ? ` – ${formatCalendarDate(header.ends_at)}` : ''}
          </span>
          {tz && <span style={{ color: FAINT }}>· times shown in {tz}</span>}
        </div>
        <p className="mt-3 max-w-[70ch] text-[13.5px] leading-relaxed" style={{ color: MUTED }}>
          {attendanceSentence(summary)}
        </p>
      </header>

      {/* ── Six headline figures ────────────────────────────────── */}
      <section className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6" aria-label="Series attendance summary">
        <Metric
          label="Sessions"
          value={formatCompletion(summary.completed_sessions, summary.total_sessions)}
          caption="Completed of scheduled"
        />
        <Metric
          label="Unique attendees"
          value={String(summary.unique_attendees)}
          caption="People who came at least once"
        />
        <Metric
          label="Total attendances"
          value={String(summary.total_attendances)}
          caption="One per attended booking"
          tone="success"
        />
        <Metric
          label="Average per session"
          value={formatAverage(summary.average_attendance_per_session)}
          caption="Across completed sessions"
        />
        <Metric
          label="Attendance rate"
          value={formatRate(summary.attendance_rate)}
          caption="Attended ÷ eligible bookings"
          tone="success"
        />
        <Metric
          label="Total absences"
          value={String(summary.total_absences)}
          caption="Booked and did not attend"
          tone="muted"
        />
      </section>

      {caveat && (
        <p
          className="mt-3 rounded-[10px] border px-4 py-2.5 text-[12.5px] leading-relaxed"
          style={{
            borderColor: 'rgba(217,119,6,0.30)',
            background: 'rgba(217,119,6,0.07)',
            color: '#7A4A0B',
          }}
          role="status"
        >
          {caveat}
        </p>
      )}

      {/* ── Tabs ─────────────────────────────────────────────────── */}
      <div className="mt-6 flex gap-1 border-b" style={{ borderColor: 'rgba(15,30,55,0.10)' }} role="tablist">
        {([
          ['overview', 'Overview'],
          ['sessions', `Sessions (${report.sessions.length})`],
          ['attendees', `Attendees (${report.attendees.length})`],
        ] as [Tab, string][]).map(([key, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={tab === key}
            onClick={() => setTab(key)}
            className="-mb-px px-4 py-2.5 text-[13.5px] font-medium transition-colors"
            style={{
              color: tab === key ? INK : MUTED,
              borderBottom: tab === key
                ? '2px solid var(--fc-accent, #38A09E)'
                : '2px solid transparent',
            }}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="mt-5">
        {tab === 'overview' && <OverviewTab report={report} />}
        {tab === 'sessions' && (
          <SessionsTab report={report} tz={tz} gatheringHref={gatheringHref} />
        )}
        {tab === 'attendees' && (
          <AttendeesTab report={report} tz={tz} gatheringHref={gatheringHref} />
        )}
      </div>

      {/* ── Exports ──────────────────────────────────────────────── */}
      <section className={`${CARD} mt-6 p-5`}>
        <h2 className="font-serif text-[17px]" style={{ color: INK }}>Export</h2>
        <p className="mt-1 text-[12.5px]" style={{ color: MUTED }}>
          Both files carry the figures on this page, calculated the same way.
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <a
            href={`/api/creator/spaces/${spaceSlug}/gathering-series/${header.series_slug}/attendance/sessions.csv`}
            className="rounded-full border px-4 py-2 text-[13px] font-medium"
            style={{ borderColor: 'rgba(15,30,55,0.16)', color: INK }}
          >
            Session summary (CSV)
          </a>
          <a
            href={`/api/creator/spaces/${spaceSlug}/gathering-series/${header.series_slug}/attendance/detail.csv`}
            className="rounded-full border px-4 py-2 text-[13px] font-medium"
            style={{ borderColor: 'rgba(15,30,55,0.16)', color: INK }}
          >
            Detailed attendance (CSV)
          </a>
        </div>
      </section>

      <p className="mt-6 text-[11.5px] italic leading-relaxed" style={{ color: FAINT }}>
        Attendance rate = attended ÷ eligible bookings, where an eligible
        booking is one that was confirmed when the Gathering was finished.
        Cancelled bookings, and bookings made after a Gathering was finished,
        are excluded from the denominator. Future, unfinished and cancelled
        Gatherings are shown for context and are excluded from every figure
        above. Series rates aggregate attendances and eligible bookings
        rather than averaging each session&rsquo;s percentage.
      </p>
    </div>
  )
}


// ---------------------------------------------------------------------------
// Overview
// ---------------------------------------------------------------------------

function OverviewTab({ report }: { report: SeriesAttendanceReport }) {
  const { summary, trend, day_of_week: dow, booking_types: types } = report
  const segments = donutSegments(summary)
  const bars = trendBarPixels(trend)
  const most = new Set(report.most_attended)
  const least = new Set(report.least_attended)
  const tz = report.header.space_timezone
  const dateFormat = {
    day: (iso: string) => fmtDayMonth(iso, tz),
    time: (iso: string) => fmtTime(iso, tz),
  }
  const mostLine = extremeSessionsSentence(report.most_attended, trend, dateFormat)
  const leastLine = extremeSessionsSentence(report.least_attended, trend, dateFormat)

  return (
    <div className="space-y-4">
      {/* Overall */}
      <section className={`${CARD} p-5`}>
        <h2 className="font-serif text-[17px]" style={{ color: INK }}>Overall attendance</h2>
        <div className="mt-4 flex flex-wrap items-center gap-6">
          <AttendanceRing rate={summary.attendance_rate} />
          <div className="space-y-2 text-[13px]">
            {segments.length === 0 ? (
              <p style={{ color: MUTED }}>Nothing has been recorded yet.</p>
            ) : segments.map((s) => (
              <Legend
                key={s.tone}
                label={s.label}
                value={s.value}
                color={CELL[s.tone === 'attended' ? 'attended'
                  : s.tone === 'absent' ? 'absent' : 'not_recorded'].bg}
              />
            ))}
            <p className="pt-1 text-[12px]" style={{ color: FAINT }}>
              {summary.eligible_bookings} eligible booking
              {summary.eligible_bookings === 1 ? '' : 's'} across{' '}
              {summary.completed_sessions} completed session
              {summary.completed_sessions === 1 ? '' : 's'}
              {summary.not_recorded > 0 && (
                <> · {summary.not_recorded} not counted</>
              )}
            </p>
          </div>
        </div>
      </section>

      {/* Trend */}
      <section className={`${CARD} p-5`}>
        <h2 className="font-serif text-[17px]" style={{ color: INK }}>Attendance across the series</h2>
        {trend.length === 0 ? (
          <p className="mt-2 text-[13px]" style={{ color: MUTED }}>
            No completed sessions yet.
          </p>
        ) : (
          <>
            {/* Each column is its own little chart: a value, a plot
                area of a DEFINITE height, and a date. The definite
                height is the point — a bar sized as a fraction of a
                column that sized itself to its contents has nothing
                to be a fraction of, which is how every bar here once
                came out the same 3px high regardless of attendance.
                Heights are therefore pixels, measured against
                ``TREND_PLOT_HEIGHT``. */}
            <div className="mt-4 overflow-x-auto">
              <div className="flex min-w-fit items-end gap-2">
                {trend.map((p, i) => (
                  <div key={p.event_id} className="flex w-12 shrink-0 flex-col items-center gap-1">
                    <span className="text-[11px] font-semibold" style={{ color: INK }}>
                      {p.attended}
                    </span>
                    <div
                      className="flex w-full items-end"
                      style={{
                        height: TREND_PLOT_HEIGHT,
                        borderBottom: '1px solid rgba(15,30,55,0.14)',
                      }}
                    >
                      <div
                        title={`${p.title} — ${p.attended} of ${p.eligible} (${formatRate(p.attendance_rate)})`}
                        style={{
                          height: bars[i],
                          width: '100%',
                          borderRadius: p.attended > 0 ? '4px 4px 0 0' : 2,
                          background: most.has(p.event_id)
                            ? 'linear-gradient(180deg,#38A09E,#55B8B6)'
                            : least.has(p.event_id)
                              ? 'rgba(185,28,28,0.35)'
                              : 'rgba(56,160,158,0.45)',
                        }}
                      />
                    </div>
                    <span className="text-[10px] leading-tight" style={{ color: FAINT }}>
                      {fmtDayMonth(p.starts_at, tz)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
            <div className="mt-3 space-y-1 text-[12.5px]" style={{ color: MUTED }}>
              {mostLine && (
                <p>
                  <strong style={{ color: INK }}>Most attended:</strong>{' '}
                  {mostLine}
                </p>
              )}
              {leastLine && (
                <p>
                  <strong style={{ color: INK }}>Least attended:</strong>{' '}
                  {leastLine}
                </p>
              )}
            </div>
          </>
        )}
      </section>

      {/* Day of week + booking type */}
      <div className="grid gap-4 lg:grid-cols-2">
        <section className={`${CARD} p-5`}>
          <h2 className="font-serif text-[17px]" style={{ color: INK }}>By day of the week</h2>
          {dow.length === 0 ? (
            <p className="mt-2 text-[13px]" style={{ color: MUTED }}>Nothing completed yet.</p>
          ) : (
            <Table
              head={['Day', 'Sessions', 'Attendances', 'Average', 'Rate']}
              rows={dow.map((d) => [
                d.label,
                String(d.completed_sessions),
                String(d.total_attendances),
                formatAverage(d.average_attendance),
                formatRate(d.attendance_rate),
              ])}
            />
          )}
        </section>

        <section className={`${CARD} p-5`}>
          <h2 className="font-serif text-[17px]" style={{ color: INK }}>By booking type</h2>
          {types.length === 0 ? (
            <p className="mt-2 text-[13px]" style={{ color: MUTED }}>Nothing completed yet.</p>
          ) : (
            <Table
              head={['Type', 'Bookings', 'Attended', 'Rate']}
              rows={types.map((t) => [
                t.label, String(t.bookings), String(t.attended),
                formatRate(t.attendance_rate),
              ])}
            />
          )}
        </section>
      </div>
    </div>
  )
}


// ---------------------------------------------------------------------------
// Sessions
// ---------------------------------------------------------------------------

function SessionsTab({
  report, tz, gatheringHref,
}: {
  report: SeriesAttendanceReport
  tz: string | null
  gatheringHref: (id: string) => string
}) {
  const [key, setKey] = useState<SessionSortKey>('date')
  const [dir, setDir] = useState<'asc' | 'desc'>('asc')
  const rows = useMemo(() => sortSessions(report.sessions, key, dir), [report.sessions, key, dir])

  const sortBtn = (k: SessionSortKey, label: string) => (
    <button
      type="button"
      onClick={() => { if (key === k) setDir(dir === 'asc' ? 'desc' : 'asc'); else { setKey(k); setDir('asc') } }}
      className="font-semibold uppercase tracking-[0.1em]"
      style={{ color: key === k ? INK : FAINT, fontSize: 10.5 }}
    >
      {label}{key === k ? (dir === 'asc' ? ' ↑' : ' ↓') : ''}
    </button>
  )

  if (rows.length === 0) {
    return <Empty>This Series has no Gatherings yet.</Empty>
  }

  return (
    <div className={`${CARD} overflow-hidden`}>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[820px] text-[13px]">
          <thead>
            <tr style={{ background: 'rgba(15,30,55,0.025)' }}>
              <Th>{sortBtn('date', 'Session')}</Th>
              <Th>Status</Th>
              <Th align="right">{sortBtn('booked', 'Confirmed')}</Th>
              <Th align="right">{sortBtn('attended', 'Attended')}</Th>
              <Th align="right">Absent</Th>
              <Th align="right">Not recorded</Th>
              <Th align="right">{sortBtn('rate', 'Rate')}</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {rows.map((s) => (
              <tr key={s.event_id} className="border-t" style={{ borderColor: 'rgba(15,30,55,0.06)' }}>
                <Td>
                  <div style={{ color: INK }}>{s.title}</div>
                  <div className="text-[11.5px]" style={{ color: FAINT }}>
                    {fmtDate(s.starts_at, tz)} {fmtTime(s.starts_at, tz)}
                  </div>
                </Td>
                <Td>
                  <Chip tone={sessionStatusTone(s.report_status)}>
                    {sessionStatusLabel(s.report_status)}
                  </Chip>
                  {!s.counts_towards_totals && (
                    <div className="mt-0.5 text-[10.5px]" style={{ color: FAINT }}>
                      Not in totals
                    </div>
                  )}
                </Td>
                <Td align="right">{s.confirmed_bookings}</Td>
                <Td align="right">{s.counts_towards_totals ? s.attended : '—'}</Td>
                <Td align="right">{s.counts_towards_totals ? s.absent : '—'}</Td>
                <Td align="right">{s.counts_towards_totals ? s.not_recorded : '—'}</Td>
                <Td align="right">{formatRate(s.attendance_rate)}</Td>
                <Td align="right">
                  <Link
                    href={gatheringHref(s.event_id)}
                    className="font-medium"
                    style={{ color: 'var(--fc-accent-700, #246B6A)' }}
                  >
                    View
                  </Link>
                </Td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}


// ---------------------------------------------------------------------------
// Attendees + matrix + detail panel
// ---------------------------------------------------------------------------

function AttendeesTab({
  report, tz, gatheringHref,
}: {
  report: SeriesAttendanceReport
  tz: string | null
  gatheringHref: (id: string) => string
}) {
  const [query, setQuery] = useState('')
  const [key, setKey] = useState<AttendeeSortKey>('name')
  const [dir, setDir] = useState<'asc' | 'desc'>('asc')
  const [open, setOpen] = useState<SeriesAttendeeRow | null>(null)

  const rows = useMemo(
    () => sortAttendees(filterAttendees(report.attendees, query), key, dir),
    [report.attendees, query, key, dir],
  )
  const completed = report.trend
  const titleById = new Map(report.sessions.map((s) => [s.event_id, s.title]))

  const sortBtn = (k: AttendeeSortKey, label: string) => (
    <button
      type="button"
      onClick={() => { if (key === k) setDir(dir === 'asc' ? 'desc' : 'asc'); else { setKey(k); setDir('asc') } }}
      className="font-semibold uppercase tracking-[0.1em]"
      style={{ color: key === k ? INK : FAINT, fontSize: 10.5 }}
    >
      {label}{key === k ? (dir === 'asc' ? ' ↑' : ' ↓') : ''}
    </button>
  )

  if (report.attendees.length === 0) {
    return <Empty>Nobody has a booking on a completed Gathering in this Series yet.</Empty>
  }

  return (
    <div className="space-y-4">
      <input
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="Search by name or email"
        aria-label="Search attendees"
        className="w-full max-w-[340px] rounded-lg border px-3 py-2 text-[13px]"
        style={{ borderColor: 'rgba(15,30,55,0.16)' }}
      />

      <div className={`${CARD} overflow-hidden`}>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] text-[13px]">
            <thead>
              <tr style={{ background: 'rgba(15,30,55,0.025)' }}>
                <Th>{sortBtn('name', 'Attendee')}</Th>
                <Th align="right">{sortBtn('booked', 'Booked')}</Th>
                <Th align="right">{sortBtn('attended', 'Attended')}</Th>
                <Th align="right">{sortBtn('absent', 'Absent')}</Th>
                <Th align="right">Not recorded</Th>
                <Th align="right">{sortBtn('rate', 'Rate')}</Th>
                <Th />
              </tr>
            </thead>
            <tbody>
              {rows.map((a) => (
                <tr key={a.user_id} className="border-t" style={{ borderColor: 'rgba(15,30,55,0.06)' }}>
                  <Td>
                    <div style={{ color: INK }}>{a.name || 'Unnamed'}</div>
                    {a.email && (
                      <div className="text-[11.5px]" style={{ color: FAINT }}>{a.email}</div>
                    )}
                  </Td>
                  <Td align="right">{a.sessions_booked}</Td>
                  <Td align="right">{a.sessions_attended}</Td>
                  <Td align="right">{a.sessions_absent}</Td>
                  <Td align="right">{a.sessions_not_recorded}</Td>
                  <Td align="right">{formatRate(a.attendance_rate)}</Td>
                  <Td align="right">
                    <button
                      type="button"
                      onClick={() => setOpen(a)}
                      className="font-medium"
                      style={{ color: 'var(--fc-accent-700, #246B6A)' }}
                    >
                      View
                    </button>
                  </Td>
                </tr>
              ))}
              {rows.length === 0 && (
                <tr><Td>No attendee matches that search.</Td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* ── Matrix ─────────────────────────────────────────────── */}
      <section className={`${CARD} p-5`}>
        <h2 className="font-serif text-[17px]" style={{ color: INK }}>Attendance matrix</h2>
        <p className="mt-1 text-[12.5px]" style={{ color: MUTED }}>
          Completed sessions only, in order. Scroll sideways for longer Series.
        </p>
        <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1.5 text-[12px]" style={{ color: MUTED }}>
          {(['attended', 'absent', 'not_recorded', 'none'] as MatrixState[]).map((s) => (
            <span key={s} className="inline-flex items-center gap-1.5">
              <span
                className="inline-flex h-4 w-4 items-center justify-center rounded text-[10px]"
                style={{
                  background: CELL[s].bg, color: CELL[s].fg,
                  border: s === 'none' ? '1px dashed rgba(12,24,38,0.18)' : 'none',
                }}
                aria-hidden="true"
              >
                {CELL[s].mark}
              </span>
              {matrixStateLabel(s)}
            </span>
          ))}
        </div>

        {completed.length === 0 ? (
          <p className="mt-4 text-[13px]" style={{ color: MUTED }}>
            No completed sessions to chart yet.
          </p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="border-separate" style={{ borderSpacing: 2 }}>
              <thead>
                <tr>
                  <th
                    className="sticky left-0 z-10 bg-white px-2 pb-2 text-left text-[10.5px] font-semibold uppercase tracking-[0.1em]"
                    style={{ color: FAINT, minWidth: 150 }}
                  >
                    Attendee
                  </th>
                  {completed.map((p) => (
                    <th
                      key={p.event_id}
                      className="px-1 pb-2 text-[10px] font-medium"
                      style={{ color: FAINT, minWidth: 34 }}
                      title={p.title}
                    >
                      {p.starts_at ? fmtDate(p.starts_at, tz).replace(/ \d{4}$/, '') : '—'}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {report.matrix
                  .filter((m) => rows.some((r) => r.user_id === m.user_id))
                  .map((m) => (
                    <tr key={m.user_id}>
                      <td
                        className="sticky left-0 z-10 bg-white px-2 text-[12.5px] whitespace-nowrap"
                        style={{ color: INK, maxWidth: 190, overflow: 'hidden', textOverflow: 'ellipsis' }}
                      >
                        {m.name || 'Unnamed'}
                      </td>
                      {m.cells.map((c) => (
                        <td key={c.event_id} className="p-0">
                          <span
                            className="mx-auto flex h-6 w-7 items-center justify-center rounded text-[11px]"
                            style={{
                              background: CELL[c.state].bg,
                              color: CELL[c.state].fg,
                              border: c.state === 'none'
                                ? '1px dashed rgba(12,24,38,0.14)' : 'none',
                            }}
                            title={`${titleById.get(c.event_id) ?? ''} — ${matrixStateLabel(c.state)}`}
                          >
                            {CELL[c.state].mark}
                          </span>
                        </td>
                      ))}
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {open && (
        <AttendeePanel
          attendee={open}
          report={report}
          tz={tz}
          gatheringHref={gatheringHref}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  )
}


function AttendeePanel({
  attendee, report, tz, gatheringHref, onClose,
}: {
  attendee: SeriesAttendeeRow
  report: SeriesAttendanceReport
  tz: string | null
  gatheringHref: (id: string) => string
  onClose: () => void
}) {
  const history = report.histories[attendee.user_id] ?? []
  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center p-0 md:items-center md:p-4"
      style={{ background: 'rgba(0,0,0,0.45)' }}
      role="dialog"
      aria-modal="true"
      aria-label={`Attendance for ${attendee.name || 'this attendee'}`}
      onClick={onClose}
    >
      <div
        className="max-h-[88dvh] w-full max-w-[620px] overflow-y-auto rounded-t-2xl bg-white md:rounded-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b px-5 py-4" style={{ borderColor: 'rgba(15,30,55,0.08)' }}>
          <div>
            <h3 className="font-serif text-[19px]" style={{ color: INK }}>
              {attendee.name || 'Unnamed'}
            </h3>
            {attendee.email && (
              <p className="text-[12.5px]" style={{ color: MUTED }}>{attendee.email}</p>
            )}
            <p className="mt-0.5 text-[12px]" style={{ color: FAINT }}>
              {report.header.series_title}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-full px-2 py-1 text-[13px]"
            style={{ color: MUTED }}
            aria-label="Close"
          >
            ✕
          </button>
        </div>

        <div className="grid grid-cols-2 gap-3 px-5 py-4 md:grid-cols-5">
          <Metric label="Booked" value={String(attendee.sessions_booked)} compact />
          <Metric label="Attended" value={String(attendee.sessions_attended)} tone="success" compact />
          <Metric label="Absent" value={String(attendee.sessions_absent)} tone="muted" compact />
          <Metric label="Not recorded" value={String(attendee.sessions_not_recorded)} compact />
          <Metric label="Rate" value={formatRate(attendee.attendance_rate)} tone="success" compact />
        </div>

        <div className="px-5 pb-5">
          <h4 className="text-[10.5px] font-semibold uppercase tracking-[0.14em]" style={{ color: FAINT }}>
            Attendance history
          </h4>
          {history.length === 0 ? (
            <p className="mt-2 text-[13px]" style={{ color: MUTED }}>
              No bookings on a completed session.
            </p>
          ) : (
            <ul className="mt-2 divide-y" style={{ borderColor: 'rgba(15,30,55,0.06)' }}>
              {history.map((h) => (
                <li key={h.event_id} className="flex items-center justify-between gap-3 py-2.5">
                  <div className="min-w-0">
                    <div className="truncate text-[13px]" style={{ color: INK }}>{h.title}</div>
                    <div className="text-[11.5px]" style={{ color: FAINT }}>
                      {fmtDate(h.starts_at, tz)} · {h.ticket_label}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <Chip tone={
                      h.attendance_status === 'attended' ? 'ok'
                        : h.attendance_status === 'absent' ? 'stop' : 'warn'
                    }>
                      {h.attendance_status === 'booked'
                        ? 'Not recorded' : h.attendance_status}
                    </Chip>
                    <Link
                      href={gatheringHref(h.event_id)}
                      className="text-[12px] font-medium"
                      style={{ color: 'var(--fc-accent-700, #246B6A)' }}
                    >
                      Open
                    </Link>
                  </div>
                </li>
              ))}
            </ul>
          )}
          <p className="mt-3 text-[11.5px] italic" style={{ color: FAINT }}>
            This panel is read-only. To change an attendance record, open the
            Gathering and use Reopen.
          </p>
        </div>
      </div>
    </div>
  )
}


// ---------------------------------------------------------------------------
// Small shared pieces — same shapes as the single-gathering dashboard
// ---------------------------------------------------------------------------

function Metric({
  label, value, caption, tone, compact,
}: {
  label: string
  value: string
  caption?: string
  tone?: 'success' | 'muted'
  compact?: boolean
}) {
  const accent = tone === 'success' ? 'var(--fc-accent-700, #246B6A)'
    : tone === 'muted' ? 'rgba(12,24,38,0.55)'
    : INK
  return (
    <div className={compact ? '' : `${CARD} p-4`}>
      <div className="text-[10.5px] font-semibold uppercase tracking-[0.14em]" style={{ color: 'rgba(12,24,38,0.55)' }}>
        {label}
      </div>
      <div className={`mt-1.5 font-serif leading-none ${compact ? 'text-[20px]' : 'text-[26px]'}`} style={{ color: accent }}>
        {value}
      </div>
      {caption && (
        <p className="mt-1.5 text-[11.5px] leading-snug" style={{ color: 'rgba(12,24,38,0.60)' }}>
          {caption}
        </p>
      )}
    </div>
  )
}

/** The dashboard's ring, with one addition: a rate of ``null`` draws
 *  an empty ring and a dash rather than a confident 0%. */
function AttendanceRing({ rate }: { rate: number | null }) {
  const r = 40
  const c = 2 * Math.PI * r
  const pct = rate ?? 0
  const offset = c * (1 - pct / 100)
  return (
    <svg width={110} height={110} viewBox="0 0 110 110" role="img"
      aria-label={rate === null ? 'No attendance rate available' : `${Math.round(rate)}% attendance`}>
      <circle cx={55} cy={55} r={r} fill="none" stroke="rgba(12,24,38,0.08)" strokeWidth={10} />
      {rate !== null && (
        <circle
          cx={55} cy={55} r={r} fill="none" stroke="url(#series-ring-grad)"
          strokeWidth={10} strokeDasharray={c} strokeDashoffset={offset}
          strokeLinecap="round" transform="rotate(-90 55 55)"
        />
      )}
      <defs>
        <linearGradient id="series-ring-grad" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#38A09E" />
          <stop offset="100%" stopColor="#55B8B6" />
        </linearGradient>
      </defs>
      <text x="55" y="60" textAnchor="middle" fontFamily="Georgia, serif" fontSize="20" fill="#0C1826">
        {formatRate(rate)}
      </text>
    </svg>
  )
}

function Legend({ label, value, color }: { label: string; value: number; color: string }) {
  return (
    <div className="flex items-center gap-2">
      <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: color }} />
      <span style={{ color: 'rgba(12,24,38,0.65)' }}>{label}</span>
      <strong style={{ color: INK }}>{value}</strong>
    </div>
  )
}

function Chip({ tone, children }: { tone: 'ok' | 'warn' | 'quiet' | 'stop'; children: React.ReactNode }) {
  const map = {
    ok:    { bg: 'rgba(56,160,158,0.12)', fg: '#246B6A' },
    warn:  { bg: 'rgba(217,119,6,0.12)',  fg: '#A3600B' },
    stop:  { bg: 'rgba(185,28,28,0.10)',  fg: '#B91C1C' },
    quiet: { bg: 'rgba(15,30,55,0.06)',   fg: 'rgba(12,24,38,0.60)' },
  }[tone]
  return (
    <span
      className="inline-block rounded-full px-2 py-0.5 text-[11px] font-medium capitalize"
      style={{ background: map.bg, color: map.fg }}
    >
      {children}
    </span>
  )
}

function Th({ children, align }: { children?: React.ReactNode; align?: 'right' }) {
  return (
    <th
      className="px-3 py-2.5 text-[10.5px] font-semibold uppercase tracking-[0.1em]"
      style={{ color: FAINT, textAlign: align ?? 'left' }}
    >
      {children}
    </th>
  )
}

function Td({ children, align }: { children?: React.ReactNode; align?: 'right' }) {
  return (
    <td className="px-3 py-2.5 align-top" style={{ textAlign: align ?? 'left', color: 'rgba(12,24,38,0.80)' }}>
      {children}
    </td>
  )
}

function Table({ head, rows }: { head: string[]; rows: string[][] }) {
  return (
    <div className="mt-3 overflow-x-auto">
      <table className="w-full min-w-[380px] text-[13px]">
        <thead>
          <tr>{head.map((h, i) => <Th key={h} align={i === 0 ? undefined : 'right'}>{h}</Th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-t" style={{ borderColor: 'rgba(15,30,55,0.06)' }}>
              {r.map((cell, j) => <Td key={j} align={j === 0 ? undefined : 'right'}>{cell}</Td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div className="rounded-2xl border border-dashed p-8 text-center text-[13.5px]"
      style={{ borderColor: 'rgba(15,30,55,0.14)', color: MUTED }}>
      {children}
    </div>
  )
}
