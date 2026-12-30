import { test, describe } from 'node:test'
import assert from 'node:assert/strict'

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
  TREND_MIN_BAR,
  TREND_ZERO_BAR,
  type SeriesAttendanceSummary,
  type SeriesAttendeeRow,
  type SeriesSessionRow,
} from './seriesAttendance.ts'

/**
 * Display rules for the Series attendance report.
 *
 * The arithmetic is the server's and is tested there. What these pin
 * is the half that can quietly lie on screen: a missing rate must
 * never render as 0%, "not recorded" must never render as absence,
 * and a sort must not promote a row with nothing to rate.
 */

function summary(over: Partial<SeriesAttendanceSummary> = {}): SeriesAttendanceSummary {
  return {
    completed_sessions: 8,
    total_sessions: 10,
    unfinished_sessions: 2,
    cancelled_sessions: 0,
    unique_attendees: 12,
    total_attendances: 48,
    average_attendance_per_session: 6,
    total_absences: 12,
    eligible_bookings: 60,
    not_recorded: 3,
    attendance_rate: 80,
    ...over,
  }
}

function attendee(over: Partial<SeriesAttendeeRow> = {}): SeriesAttendeeRow {
  return {
    user_id: 'u1', name: 'Amy', email: 'amy@example.com',
    sessions_booked: 4, sessions_attended: 3, sessions_absent: 1,
    sessions_not_recorded: 0, attendance_rate: 75,
    ...over,
  }
}

describe('a missing rate is never zero per cent', () => {
  test('null renders as a dash', () => {
    assert.equal(formatRate(null), '—')
    assert.equal(formatRate(undefined), '—')
  })

  test('a genuine nought still renders as 0%', () => {
    // The distinction the whole report rests on: nobody booked is
    // not the same as nobody came.
    assert.equal(formatRate(0), '0%')
  })

  test('rates round rather than sprawl', () => {
    assert.equal(formatRate(18.2), '18%')
    assert.equal(formatRate(100), '100%')
  })

  test('an average does the same', () => {
    assert.equal(formatAverage(null), '—')
    assert.equal(formatAverage(0), '0')
    assert.equal(formatAverage(6), '6')
    assert.equal(formatAverage(6.25), '6.3')
  })
})

describe('session status', () => {
  test('each state has its own word', () => {
    assert.equal(sessionStatusLabel('completed'), 'Completed')
    assert.equal(sessionStatusLabel('not_finished'), 'Not finished')
    assert.equal(sessionStatusLabel('future'), 'Scheduled')
    assert.equal(sessionStatusLabel('cancelled'), 'Cancelled')
  })

  test('only the actionable one draws the eye', () => {
    // Not finished is the single state a creator can do something
    // about, so it is the only one that is not quiet or done.
    assert.equal(sessionStatusTone('not_finished'), 'warn')
    assert.equal(sessionStatusTone('completed'), 'ok')
    assert.equal(sessionStatusTone('cancelled'), 'quiet')
    assert.equal(sessionStatusTone('future'), 'quiet')
  })
})

describe('the matrix legend names four distinct things', () => {
  test('no booking is not absence', () => {
    assert.equal(matrixStateLabel('none'), 'No booking')
    assert.equal(matrixStateLabel('absent'), 'Absent')
    assert.notEqual(matrixStateLabel('none'), matrixStateLabel('absent'))
  })

  test('not recorded says what it is', () => {
    assert.match(matrixStateLabel('not_recorded'), /not recorded/)
  })
})

describe('the donut', () => {
  test('carries not-recorded as its own slice', () => {
    const segs = donutSegments(summary())
    assert.deepEqual(segs.map((s) => s.tone),
      ['attended', 'absent', 'not_recorded'])
    assert.equal(segs[2].value, 3)
  })

  test('drops empty slices rather than drawing nothing', () => {
    const segs = donutSegments(summary({ not_recorded: 0, total_absences: 0 }))
    assert.deepEqual(segs.map((s) => s.tone), ['attended'])
  })

  test('an untouched series draws no slices at all', () => {
    const segs = donutSegments(summary({
      total_attendances: 0, total_absences: 0, not_recorded: 0,
    }))
    assert.deepEqual(segs, [])
  })
})

describe('the trend chart scales to the busiest session', () => {
  const point = (id: string, attended: number, starts_at: string | null = null) => ({
    event_id: id, title: id, starts_at,
    attended, eligible: attended, attendance_rate: 100,
  })

  test('the peak is full height and the rest are proportional', () => {
    const h = trendBarPixels([point('a', 10), point('b', 5)], 100)
    assert.deepEqual(h, [100, 50])
  })

  test('attendance actually changes the height', () => {
    // The defect this replaced: every bar came out the same height
    // whatever the number printed above it. Distinct inputs must
    // produce distinct heights.
    const h = trendBarPixels([point('a', 8), point('b', 4), point('c', 1)], 100)
    assert.deepEqual(new Set(h).size, 3)
    assert.ok(h[0] > h[1] && h[1] > h[2])
  })

  test('one attendee in a large term is still visible', () => {
    const h = trendBarPixels([point('a', 40), point('b', 1)], 104)
    assert.equal(h[1], TREND_MIN_BAR)
  })

  test('nobody is shorter than somebody, so a nought reads as one', () => {
    const h = trendBarPixels([point('a', 40), point('b', 1), point('c', 0)], 104)
    assert.equal(h[2], TREND_ZERO_BAR)
    assert.ok(h[2] < h[1])
  })

  test('a series nobody attended is a flat baseline, not NaN', () => {
    const h = trendBarPixels([point('a', 0), point('b', 0)])
    assert.deepEqual(h, [TREND_ZERO_BAR, TREND_ZERO_BAR])
  })

  test('an empty series produces no bars', () => {
    assert.deepEqual(trendBarPixels([]), [])
  })
})

describe('the most and least attended lines', () => {
  const fmt = {
    day: (iso: string) => iso.slice(8, 10).replace(/^0/, '') + ' Oct',
    time: (iso: string) => (iso.slice(11, 13) === '09' ? '9:00 am' : '6:00 pm'),
  }
  const point = (id: string, attended: number, starts_at: string | null, title = 'EMBODY') => ({
    event_id: id, title, starts_at,
    attended, eligible: attended, attendance_rate: 100,
  })
  const trend = [
    point('a', 5, '2026-10-15T09:00:00'),
    point('b', 0, '2026-10-24T09:00:00'),
    point('c', 5, '2026-10-29T09:00:00'),
  ]

  test('it names the count and the dates, not the title three times', () => {
    const line = extremeSessionsSentence(['a', 'c'], trend, fmt)
    assert.equal(line, '5 attendees — 15 Oct and 29 Oct.')
    assert.doesNotMatch(line!, /EMBODY/)
  })

  test('every tied session is represented', () => {
    const four = [
      point('a', 2, '2026-10-01T09:00:00'),
      point('b', 2, '2026-10-08T09:00:00'),
      point('c', 2, '2026-10-15T09:00:00'),
      point('d', 2, '2026-10-22T09:00:00'),
    ]
    assert.equal(
      extremeSessionsSentence(['a', 'b', 'c', 'd'], four, fmt),
      '2 attendees — 1 Oct, 8 Oct, 15 Oct and 22 Oct.',
    )
  })

  test('a nought is still a sentence, and plural', () => {
    assert.equal(
      extremeSessionsSentence(['b'], trend, fmt),
      '0 attendees — 24 Oct.',
    )
  })

  test('one attendee is singular', () => {
    const one = [point('a', 1, '2026-10-15T09:00:00')]
    assert.equal(extremeSessionsSentence(['a'], one, fmt), '1 attendee — 15 Oct.')
  })

  test('two sittings on one day are told apart by their times', () => {
    const sameDay = [
      point('a', 3, '2026-10-24T09:00:00'),
      point('b', 3, '2026-10-24T18:00:00'),
    ]
    assert.equal(
      extremeSessionsSentence(['a', 'b'], sameDay, fmt),
      '3 attendees — 24 Oct (9:00 am) and 24 Oct (6:00 pm).',
    )
  })

  test('and by their titles when even the time is the same', () => {
    const clash = [
      point('a', 3, '2026-10-24T09:00:00', 'EMBODY Morning'),
      point('b', 3, '2026-10-24T09:00:00', 'EMBODY Studio'),
    ]
    const line = extremeSessionsSentence(['a', 'b'], clash, fmt)!
    assert.match(line, /EMBODY Morning/)
    assert.match(line, /EMBODY Studio/)
  })

  test('it reads chronologically whatever order the ids arrive in', () => {
    assert.equal(
      extremeSessionsSentence(['c', 'a'], trend, fmt),
      '5 attendees — 15 Oct and 29 Oct.',
    )
  })

  test('a session with no date falls back to its title', () => {
    const undated = [point('a', 4, null, 'EMBODY')]
    assert.equal(extremeSessionsSentence(['a'], undated, fmt), '4 attendees — EMBODY.')
  })

  test('nothing to say when the server named no extreme', () => {
    // Every session tied: the server sends no least-attended set at
    // all, and the line must disappear rather than render empty.
    assert.equal(extremeSessionsSentence([], trend, fmt), null)
  })
})

describe('the attendee table', () => {
  const rows = [
    attendee({ user_id: 'u1', name: 'Charlie', sessions_attended: 1, attendance_rate: 25 }),
    attendee({ user_id: 'u2', name: 'amy', sessions_attended: 4, attendance_rate: 100 }),
    attendee({ user_id: 'u3', name: 'Ben', sessions_attended: 0, attendance_rate: null,
      sessions_booked: 1, sessions_absent: 0, sessions_not_recorded: 1 }),
  ]

  test('sorts by name case-insensitively', () => {
    const out = sortAttendees(rows, 'name', 'asc').map((r) => r.name)
    assert.deepEqual(out, ['amy', 'Ben', 'Charlie'])
  })

  test('a row with nothing to rate is not the worst attender', () => {
    // Ben has one booking that was never recorded. Ascending by rate
    // he sorts below Charlie's genuine 25%, and he must not be read
    // as having turned up less often — he has no rate at all.
    const asc = sortAttendees(rows, 'rate', 'asc').map((r) => r.name)
    assert.equal(asc[0], 'Ben')
    assert.deepEqual(asc.slice(1), ['Charlie', 'amy'])
  })

  test('descending by rate puts the best first', () => {
    const desc = sortAttendees(rows, 'rate', 'desc').map((r) => r.name)
    assert.equal(desc[0], 'amy')
  })

  test('search matches a name or an email', () => {
    assert.equal(filterAttendees(rows, 'ben').length, 1)
    assert.equal(filterAttendees(rows, 'amy@example').length, 3)  // shared email
    assert.equal(filterAttendees(rows, '   ').length, 3)
    assert.equal(filterAttendees(rows, 'nobody').length, 0)
  })

  test('sorting does not mutate the source', () => {
    const before = rows.map((r) => r.name)
    sortAttendees(rows, 'rate', 'desc')
    assert.deepEqual(rows.map((r) => r.name), before)
  })
})

describe('the sessions table', () => {
  const s = (over: Partial<SeriesSessionRow>): SeriesSessionRow => ({
    event_id: 'e', title: 'S', starts_at: null, ends_at: null,
    report_status: 'completed', event_status: 'active',
    confirmed_bookings: 0, attended: 0, absent: 0, not_recorded: 0,
    attendance_rate: null, counts_towards_totals: true, ...over,
  })

  test('sorts chronologically', () => {
    const rows = [
      s({ event_id: 'late', starts_at: '2026-10-12T07:00:00' }),
      s({ event_id: 'early', starts_at: '2026-10-05T07:00:00' }),
    ]
    assert.deepEqual(
      sortSessions(rows, 'date', 'asc').map((r) => r.event_id),
      ['early', 'late'],
    )
  })

  test('an unrated session sorts below a zero-rated one', () => {
    const rows = [
      s({ event_id: 'zero', attendance_rate: 0 }),
      s({ event_id: 'none', attendance_rate: null }),
    ]
    assert.deepEqual(
      sortSessions(rows, 'rate', 'asc').map((r) => r.event_id),
      ['none', 'zero'],
    )
  })
})

describe('the sentences a creator reads', () => {
  test('the headline names both counts so neither is misread', () => {
    const text = attendanceSentence(summary())
    assert.match(text, /48 attendances/)
    assert.match(text, /8 completed sessions/)
    assert.match(text, /by 12 people/)
  })

  test('it stays grammatical in the singular', () => {
    const text = attendanceSentence(summary({
      total_attendances: 1, completed_sessions: 1, unique_attendees: 1,
    }))
    assert.match(text, /1 attendance across 1 completed session, by 1 person\./)
  })

  test('an unfinished series says so instead of reporting zeros', () => {
    const text = attendanceSentence(summary({ completed_sessions: 0 }))
    assert.match(text, /nothing to report/)
  })

  test('the caveat appears only when something is missing', () => {
    assert.equal(historicalCaveat(summary({ unfinished_sessions: 0 })), null)
    const text = historicalCaveat(summary({ unfinished_sessions: 2 }))!
    assert.match(text, /2 sessions have not been finished/)
    assert.match(text, /nothing here is estimated/)
  })

  test('the caveat is grammatical for a single session', () => {
    const text = historicalCaveat(summary({ unfinished_sessions: 1 }))!
    assert.match(text, /1 session has not been finished/)
    assert.match(text, /it is not included/)
  })
})

describe('completion', () => {
  test('reads as a fraction of what was scheduled', () => {
    assert.equal(formatCompletion(7, 10), '7 of 10')
    assert.equal(formatCompletion(0, 0), '0 of 0')
  })
})
