/**
 * Reading a Gathering Series attendance report.
 *
 * The server does every calculation — see
 * ``backend/app/creator/series_attendance.py`` for the definitions
 * and why each one is what it is. Nothing here recomputes a figure;
 * these are display helpers only, so the screen and the CSV cannot
 * disagree about a number.
 *
 * The one rule worth restating on this side: a rate of ``null`` means
 * **no eligible bookings**, not 0%. "Nobody was booked" and "nobody
 * came" are different facts, and a dash is the honest rendering of
 * the first. Every formatter below preserves that distinction, which
 * is why none of them defaults a null to zero.
 */

export type SessionReportStatus =
  | 'completed'
  | 'not_finished'
  | 'future'
  | 'cancelled'

export type MatrixState = 'attended' | 'absent' | 'not_recorded' | 'none'

export interface SeriesAttendanceHeader {
  space_slug: string
  space_name: string
  space_timezone: string | null
  series_slug: string
  series_title: string
  series_status: string
  starts_at: string | null
  ends_at: string | null
}

export interface SeriesAttendanceSummary {
  completed_sessions: number
  total_sessions: number
  unfinished_sessions: number
  cancelled_sessions: number
  unique_attendees: number
  total_attendances: number
  average_attendance_per_session: number | null
  total_absences: number
  eligible_bookings: number
  not_recorded: number
  attendance_rate: number | null
}

export interface SeriesSessionRow {
  event_id: string
  title: string
  starts_at: string | null
  ends_at: string | null
  report_status: SessionReportStatus
  event_status: string
  confirmed_bookings: number
  attended: number
  absent: number
  not_recorded: number
  attendance_rate: number | null
  counts_towards_totals: boolean
}

export interface SeriesAttendeeRow {
  user_id: string
  name: string | null
  email: string | null
  sessions_booked: number
  sessions_attended: number
  sessions_absent: number
  sessions_not_recorded: number
  attendance_rate: number | null
}

export interface SeriesAttendeeHistoryItem {
  event_id: string
  title: string
  starts_at: string | null
  ticket_label: string
  payment_label: string
  attendance_status: string
  counts_towards_totals: boolean
}

export interface SeriesMatrixRow {
  user_id: string
  name: string | null
  cells: { event_id: string; state: MatrixState }[]
}

export interface TrendPoint {
  event_id: string
  title: string
  starts_at: string | null
  attended: number
  eligible: number
  attendance_rate: number | null
}

export interface DayOfWeekRow {
  weekday: number
  label: string
  completed_sessions: number
  total_attendances: number
  average_attendance: number | null
  attendance_rate: number | null
}

export interface BookingTypeRow {
  label: string
  bookings: number
  attended: number
  attendance_rate: number | null
}

export interface SeriesAttendanceReport {
  header: SeriesAttendanceHeader
  summary: SeriesAttendanceSummary
  sessions: SeriesSessionRow[]
  attendees: SeriesAttendeeRow[]
  trend: TrendPoint[]
  matrix: SeriesMatrixRow[]
  day_of_week: DayOfWeekRow[]
  booking_types: BookingTypeRow[]
  histories: Record<string, SeriesAttendeeHistoryItem[]>
  most_attended: string[]
  least_attended: string[]
}

/**
 * A rate, or an em dash.
 *
 * Never "0%" for an absent value. A creator reading 0% concludes
 * nobody turned up; the truth may be that nobody was booked, and the
 * report must not conflate a quiet week with a failed one.
 */
export function formatRate(rate: number | null | undefined): string {
  if (rate === null || rate === undefined) return '—'
  return `${Math.round(rate)}%`
}

/** "7 of 10" — the completed-sessions headline. */
export function formatCompletion(done: number, total: number): string {
  return `${done} of ${total}`
}

/** An average, to one decimal, or an em dash when there is none. */
export function formatAverage(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return Number.isInteger(value) ? String(value) : value.toFixed(1)
}

/** What a session's status chip says. */
export function sessionStatusLabel(status: SessionReportStatus): string {
  switch (status) {
    case 'completed':    return 'Completed'
    case 'cancelled':    return 'Cancelled'
    case 'future':       return 'Scheduled'
    case 'not_finished': return 'Not finished'
  }
}

/**
 * The chip's tone.
 *
 * ``not_finished`` is amber rather than red: a Gathering nobody
 * finished is not broken, it is unrecorded, and it is the one the
 * creator can still act on. Cancelled and scheduled are both quiet —
 * neither needs anything from anybody.
 */
export function sessionStatusTone(
  status: SessionReportStatus,
): 'ok' | 'warn' | 'quiet' {
  if (status === 'completed') return 'ok'
  if (status === 'not_finished') return 'warn'
  return 'quiet'
}

/** What a matrix cell means, for the legend and the title attribute. */
export function matrixStateLabel(state: MatrixState): string {
  switch (state) {
    case 'attended':     return 'Attended'
    case 'absent':       return 'Absent'
    case 'not_recorded': return 'Booked, attendance not recorded'
    case 'none':         return 'No booking'
  }
}

/**
 * The donut's three slices.
 *
 * ``not_recorded`` is shown but sits outside the rate, which is why
 * it is returned alongside rather than folded into either of the
 * other two. Rendering it as absence would invent a record; dropping
 * it would hide one.
 */
export function donutSegments(summary: SeriesAttendanceSummary): {
  label: string
  value: number
  tone: 'attended' | 'absent' | 'not_recorded'
}[] {
  const segments: {
    label: string
    value: number
    tone: 'attended' | 'absent' | 'not_recorded'
  }[] = [
    { label: 'Attended', value: summary.total_attendances, tone: 'attended' },
    { label: 'Absent', value: summary.total_absences, tone: 'absent' },
    { label: 'Not recorded', value: summary.not_recorded, tone: 'not_recorded' },
  ]
  return segments.filter((s) => s.value > 0)
}

/**
 * How tall the trend chart is drawn, in pixels.
 *
 * Pixels rather than percentages, and the reason is the bug this
 * replaced: the bars lived in a shrink-wrapped flex column, so
 * ``height: 60%`` resolved against an auto height — which is to say
 * against nothing — and every session rendered at the same 3px stub
 * whether four people came or none. A percentage is only a height
 * when its parent has one. These are measured against a plot area
 * the component gives a definite height, so a bar cannot silently
 * collapse again.
 */
export const TREND_PLOT_HEIGHT = 104

/** The shortest a bar with somebody in it may be drawn. A single
 *  attendee in a forty-person term is 2.6px of 104 — below the
 *  threshold where a reader can see it is there at all. */
export const TREND_MIN_BAR = 6

/** And the height of a bar with nobody in it. Deliberately smaller
 *  than ``TREND_MIN_BAR``: a session nobody attended must be
 *  distinguishable at a glance from one person attending, which is
 *  exactly what a shared minimum would hide. It is drawn rather than
 *  omitted because a gap in the row reads as a missing session. */
export const TREND_ZERO_BAR = 2

/**
 * Bar heights for the trend chart, in pixels, scaled to the busiest
 * session.
 *
 * Scaled to the peak rather than to the attendance rate: the chart
 * answers "how many people came", and a 100%-attended session of two
 * should not tower over a 60%-attended session of thirty. A series
 * nobody attended is every bar on the baseline, which is the honest
 * drawing of it — not a flat row of full-height bars, and not NaN.
 */
export function trendBarPixels(
  trend: TrendPoint[], plotHeight: number = TREND_PLOT_HEIGHT,
): number[] {
  const peak = trend.reduce((m, p) => Math.max(m, p.attended), 0)
  if (peak <= 0) return trend.map(() => TREND_ZERO_BAR)
  return trend.map((p) => (
    p.attended <= 0
      ? TREND_ZERO_BAR
      : Math.max(TREND_MIN_BAR, Math.round((plotHeight * p.attended) / peak))
  ))
}

/**
 * "15 Oct, 19 Oct and 22 Oct" — a list a person would say aloud.
 */
function joinList(parts: string[]): string {
  if (parts.length <= 1) return parts[0] ?? ''
  return `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`
}

/** The date and time formatters the sentence borrows from the page,
 *  so one Collective's timezone is applied in one place. */
export interface SessionDateFormat {
  /** A session's day, without the year: "15 Oct". */
  day: (iso: string) => string
  /** A session's start time: "9:00 am". May return '' when unknown. */
  time: (iso: string) => string
}

/**
 * "5 attendees — 15 Oct, 19 Oct, 22 Oct and 29 Oct."
 *
 * What the most- and least-attended lines say. It used to repeat the
 * Gathering titles, which in a weekly Series are the same title ten
 * times over: "EMBODY, EMBODY, EMBODY" named the sessions without
 * identifying any of them. The count is the fact the creator came
 * for and the date is what tells two sessions apart.
 *
 * Which sessions are named is not decided here — the server picks
 * the tied extremes and this only reads them out, so the reporting
 * rules stay in one place.
 */
export function extremeSessionsSentence(
  eventIds: string[],
  trend: TrendPoint[],
  fmt: SessionDateFormat,
): string | null {
  const wanted = new Set(eventIds)
  // Trend order, not the order the ids arrived in: the sentence
  // should read chronologically whatever the server sends.
  const points = trend.filter((p) => wanted.has(p.event_id))
  if (points.length === 0) return null

  const tally = (labels: string[]): Map<string, number> => {
    const counts = new Map<string, number>()
    for (const l of labels) counts.set(l, (counts.get(l) ?? 0) + 1)
    return counts
  }

  // A date on its own, unless this list names that date twice — a
  // Series with a morning and an evening sitting would otherwise
  // read "24 Oct, 24 Oct" and leave the creator unable to tell which
  // was which. Time first, then the title, and only where needed:
  // the common case stays a bare list of dates.
  const days = points.map((p) => (p.starts_at ? fmt.day(p.starts_at) : p.title))
  const dayCounts = tally(days)
  const timed = points.map((p, i) => {
    if ((dayCounts.get(days[i]) ?? 0) < 2 || !p.starts_at) return days[i]
    const t = fmt.time(p.starts_at)
    return t ? `${days[i]} (${t})` : days[i]
  })
  const timedCounts = tally(timed)
  const labels = timed.map((l, i) => (
    (timedCounts.get(l) ?? 0) < 2 ? l : `${l} · ${points[i].title}`
  ))

  const n = points[0].attended
  return `${n} attendee${n === 1 ? '' : 's'} — ${joinList(labels)}.`
}

/**
 * Filter and sort the attendee table.
 *
 * Search matches name or email, because a creator looking somebody up
 * has whichever of the two they were given. Identity is still the
 * user id everywhere that matters — this only decides what is shown.
 */
export type AttendeeSortKey =
  | 'name' | 'booked' | 'attended' | 'absent' | 'rate'

export function sortAttendees(
  rows: SeriesAttendeeRow[],
  key: AttendeeSortKey,
  direction: 'asc' | 'desc',
): SeriesAttendeeRow[] {
  const sign = direction === 'asc' ? 1 : -1
  const value = (r: SeriesAttendeeRow): number | string => {
    switch (key) {
      case 'name':     return (r.name || '').toLowerCase()
      case 'booked':   return r.sessions_booked
      case 'attended': return r.sessions_attended
      case 'absent':   return r.sessions_absent
      // A null rate sorts last ascending and first descending, so a
      // row with nothing to rate never masquerades as the worst
      // attender in the list.
      case 'rate':     return r.attendance_rate ?? -1
    }
  }
  return [...rows].sort((a, b) => {
    const av = value(a); const bv = value(b)
    if (av < bv) return -1 * sign
    if (av > bv) return 1 * sign
    return (a.name || '').localeCompare(b.name || '')
  })
}

export function filterAttendees(
  rows: SeriesAttendeeRow[], query: string,
): SeriesAttendeeRow[] {
  const q = query.trim().toLowerCase()
  if (!q) return rows
  return rows.filter(
    (r) => (r.name || '').toLowerCase().includes(q)
      || (r.email || '').toLowerCase().includes(q),
  )
}

export type SessionSortKey = 'date' | 'booked' | 'attended' | 'rate'

export function sortSessions(
  rows: SeriesSessionRow[],
  key: SessionSortKey,
  direction: 'asc' | 'desc',
): SeriesSessionRow[] {
  const sign = direction === 'asc' ? 1 : -1
  const value = (r: SeriesSessionRow): number => {
    switch (key) {
      case 'date':     return r.starts_at ? Date.parse(r.starts_at) : 0
      case 'booked':   return r.confirmed_bookings
      case 'attended': return r.attended
      case 'rate':     return r.attendance_rate ?? -1
    }
  }
  return [...rows].sort((a, b) => (value(a) - value(b)) * sign)
}

/**
 * The sentence under the headline figures.
 *
 * Says out loud what the two counts mean, because "48 attendances by
 * 12 attendees" is the one pair of numbers in this report that gets
 * misread as a contradiction.
 */
export function attendanceSentence(s: SeriesAttendanceSummary): string {
  if (s.completed_sessions === 0) {
    return 'No sessions have been finished yet, so there is nothing to report.'
  }
  const people = s.unique_attendees === 1 ? 'person' : 'people'
  return `${s.total_attendances} attendance${s.total_attendances === 1 ? '' : 's'}`
    + ` across ${s.completed_sessions} completed session`
    + `${s.completed_sessions === 1 ? '' : 's'}, by ${s.unique_attendees}`
    + ` ${people}.`
}

/**
 * The caveat shown when some sessions carry no record.
 *
 * Returned rather than rendered unconditionally so a clean Series
 * says nothing. Where it does appear it is the difference between a
 * creator trusting a low rate and understanding it.
 */
export function historicalCaveat(s: SeriesAttendanceSummary): string | null {
  if (s.unfinished_sessions <= 0) return null
  const n = s.unfinished_sessions
  return `${n} session${n === 1 ? ' has' : 's have'} not been finished, so`
    + ` ${n === 1 ? 'it is' : 'they are'} not included in these figures.`
    + ' Finishing a Gathering adds its attendance to the report;'
    + ' nothing here is estimated.'
}
