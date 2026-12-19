/**
 * What fc-web's memory is doing, written to the log where it survives.
 *
 * Why this exists
 * ---------------
 * Render has OOM-restarted this service twice — 18 November and
 * 1 December 2026 — and both investigations stalled on the same wall:
 * from outside the process there is no way to see RSS, external memory
 * or how many requests were in flight. Every answer so far has needed a
 * human in a Render shell, which can only sample *after* a restart has
 * already destroyed the state worth looking at.
 *
 * So this is an instrument, not a feature. It answers the questions the
 * fourth revision of that investigation could not:
 *
 *   * Does the warm plateau hold flat across a week, or ratchet?
 *   * Does memory return to plateau after a traffic spike?
 *   * Do client disconnects correlate with growth in ``external``?
 *   * Which *kind* of request precedes a step?
 *
 * A log line rather than an endpoint
 * ----------------------------------
 * An endpoint needs authentication, adds a public surface, and only
 * answers when somebody asks. A log line is already captured by Render,
 * costs nothing to read, and — the point — is still there after the
 * process has died, which is exactly when it is needed.
 *
 * What can never appear here
 * --------------------------
 * There are only two sources of data in this module: numbers read from
 * the process and the cgroup, and counters keyed by a **fixed enum**.
 * Nothing derived from a request's content can reach a log line — no
 * path, slug, id, user, session, cookie, header, token or body. That
 * property is what makes it safe to leave on permanently, and
 * :func:`classify` is where it is enforced: an unrecognised first path
 * segment collapses to ``other`` rather than being echoed.
 *
 * Not per request
 * ---------------
 * At ~62,000 requests a week, a line per request is a bill and an
 * unreadable stream. Per-request facts arrive as counters on the
 * interval line instead.
 *
 * Two halves of the traffic
 * -------------------------
 * The first version of this instrument counted proxied ``/api/*``
 * requests only, and that gap mattered: during the burst that produced
 * the retracted finding in revision 5 of the investigation, the line
 * read ``completions=0, clientDisconnects=0`` while forty page
 * requests were in flight. Half the service was unmeasured through two
 * incidents.
 *
 * The ``page*`` counters close it. They are incremented from
 * ``src/proxy.ts``, which is middleware, because its matcher already
 * covers every page route and the alternatives — a custom server, or a
 * patched framework internal — are not worth a counter. Document
 * navigations and RSC navigation requests both pass through it, so
 * both are counted.
 *
 * What middleware cannot give is completion or bytes: it returns
 * before the page renders. So there is no ``pageCompletions`` field
 * and no page byte figure, deliberately —
 * ``pageRequests - pageDisconnects`` is an estimate a reader can make
 * knowingly, and naming it a completion count would make it look like
 * a measurement.
 *
 * ``pageDisconnects`` is an observed count rather than a complete one,
 * and its accuracy is version-dependent — see the field's own note
 * before comparing it across a framework upgrade.
 */

import { largeUploadBytesInFlight, largeUploadsInFlight } from './uploadConcurrency.ts'

/** Marks the log line so a Render search can find only these. */
export const TELEMETRY_TAG = 'fc-web.mem'

/**
 * The only request categories that can ever be logged.
 *
 * A **closed** list, derived from the first segment of the proxied
 * path. Bounded cardinality is the whole point: the second segment is
 * a Collective slug, a Pathway slug or an id, and none of those may
 * reach a log line. Seven keys, stable across releases, with no member
 * or Collective identity in any of them.
 */
export const CATEGORIES = [
  'spaces', 'creator', 'auth', 'uploads', 'checkout', 'admin', 'other',
] as const

export type Category = (typeof CATEGORIES)[number]

/**
 * Which category a proxied path belongs to.
 *
 * Takes the path as the proxy already joined it (no leading slash, no
 * ``/api`` prefix) and reads only its first segment. Anything not on
 * the list is ``other`` — including the empty string, a traversal
 * attempt, or a segment that happens to look like a slug.
 */
export function classify(joinedPath: string): Category {
  const first = (joinedPath || '').split('/', 1)[0].toLowerCase()
  // ``uploads`` is kept separate from ``spaces`` even though its keys
  // live under a Collective: upload traffic is the one category whose
  // memory cost is known to be large, so it must be visible on its own.
  return (CATEGORIES as readonly string[]).includes(first)
    ? (first as Category)
    : 'other'
}

// ── Counters ────────────────────────────────────────────────────────
//
// Held on a process-wide registry rather than in module scope, and
// that is not a style choice — module scope does not work here.
//
// Next compiles ``instrumentation.ts`` into its own top-level bundle,
// separate from the route handlers. So this module is instantiated
// **twice**: once in the graph the emitter imports, once in the graph
// the BFF proxy imports. With ``let`` at module scope the proxy
// increments one object and the emitter reads a different one, and the
// log line reports zeros forever while traffic flows.
//
// That is not a guess. The first build of this instrument did exactly
// that: a local harness drove 41 proxied requests through a real
// ``next start`` and the interval line reported
// ``completions=0, clientDisconnects=0``. ``.next/server/`` has
// ``instrumentation.js`` as its own entry, which is the explanation.
//
// ``Symbol.for`` keys the global registry, so every copy of this module
// in the process resolves the same state object. The shape is fixed and
// small — six integers and seven fixed category slots — so this is a
// singleton, not the kind of unbounded ``globalThis`` cache the
// investigation went looking for and did not find.

interface CategoryCount { count: number; bytesOutDeclared: number }

interface TelemetryState {
  activeProxied: number
  /**
   * The highest ``activeProxied`` reached since the last roll.
   *
   * The instantaneous gauge is sampled once a minute and will almost
   * always read 0 on a service handling ~7 requests a minute — it
   * would have shown 0 straight through the 1 December spike. The peak
   * is what says concurrency happened at all, which is the variable
   * the leading hypothesis turns on.
   */
  peakActiveProxied: number
  completions: number
  clientDisconnects: number
  timeouts: number
  upstreamErrors: number
  slotsRefused: number
  byCategory: Record<Category, CategoryCount>
  /**
   * Page-route arrivals this interval, counted in middleware.
   *
   * F5's original counters covered proxied ``/api/*`` traffic only, so
   * the page renders — the other half of the service — were invisible.
   * During the burst that produced revision 5's retracted finding the
   * line read ``completions=0, clientDisconnects=0`` while 40 page
   * requests were in flight, which is how a whole class of traffic
   * went unmeasured through two incidents.
   */
  pageRequests: number
  /**
   * Page-route clients **observed** going away before their response
   * finished — not guaranteed to be the complete population.
   *
   * Read it as a floor. ``request.signal``'s ``abort`` carries no
   * contract that it fires for every mid-stream disconnect, and **how
   * often it fires has changed between Next versions**. Against a real
   * ``next start`` driving a known number of disconnects:
   *
   * - 16.2.4 — 20 of 20.
   * - 16.4.6 — 10–13 of 20, and 13 of 20 on 5 December 2026. Summing
   *   two intervals did not recover the difference, so the missing
   *   ones are lost rather than late.
   * - 16.5.3 — 20 of 20, then 611 of about 620 in a sustained run
   *   (19 December 2026).
   *
   * On 16.5.3 the figure is therefore close to a total again, rather
   * than the substantial under-count 16.4.6 produced. That is a
   * measured improvement on those runs and **not a guarantee of
   * completeness**: the abort signal still promises nothing, 611 of
   * about 620 is itself short, and both measurements come from a
   * developer machine rather than production. Keep reading it as a
   * floor.
   *
   * What holds on every version tested is the direction of the error:
   * 0 of 25 completed requests were ever counted as disconnects. It
   * under-reports and never over-reports, so **a non-zero reading is
   * trustworthy evidence that disconnects are happening** — it is only
   * the magnitude that is incomplete.
   *
   * The consequence for reading the logs: **do not compare disconnect
   * rates across a framework upgrade** without accounting for this.
   * The 16.4.6 to 16.5.3 boundary, deployed 19 December 2026, is one
   * such boundary and it runs the opposite way to the usual warning:
   * expect the figure to **rise** sharply against pre-upgrade lines.
   * That rise is restored detection, not a change in traffic.
   *
   * Deliberately not worked around. Improving the figure further would
   * mean extra instrumentation or a framework workaround, and a floor
   * is enough for the question it exists to answer: whether
   * disconnects coincide with memory growth at all.
   */
  pageDisconnects: number
  /**
   * Page arrivals by area, reusing the same closed enum.
   *
   * A count only, with no byte figure: middleware returns before the
   * page renders, so there is nothing to measure the size of. Leaving
   * the field out is better than carrying a zero that reads like a
   * measurement.
   */
  pageByCategory: Record<Category, number>
}

function emptyByCategory(): Record<Category, CategoryCount> {
  const out = {} as Record<Category, CategoryCount>
  for (const c of CATEGORIES) out[c] = { count: 0, bytesOutDeclared: 0 }
  return out
}

function emptyPageByCategory(): Record<Category, number> {
  const out = {} as Record<Category, number>
  for (const c of CATEGORIES) out[c] = 0
  return out
}

function freshState(): TelemetryState {
  return {
    activeProxied: 0,
    peakActiveProxied: 0,
    completions: 0,
    clientDisconnects: 0,
    timeouts: 0,
    upstreamErrors: 0,
    slotsRefused: 0,
    byCategory: emptyByCategory(),
    pageRequests: 0,
    pageDisconnects: 0,
    pageByCategory: emptyPageByCategory(),
  }
}

/** The registry key. Exported so a test can assert the mechanism. */
export const STATE_KEY = Symbol.for('fc-web.memoryTelemetry.state')

type Registry = { [STATE_KEY]?: TelemetryState }

/** The one state object, whichever copy of this module asks. */
export function telemetryState(): TelemetryState {
  const registry = globalThis as Registry
  return (registry[STATE_KEY] ??= freshState())
}

/** A proxied request has started. Paired with :func:`recordFinish`. */
export function recordStart(): void {
  const s = telemetryState()
  s.activeProxied += 1
  if (s.activeProxied > s.peakActiveProxied) s.peakActiveProxied = s.activeProxied
}

/**
 * A proxied request's handler has returned.
 *
 * Deliberately separate from :func:`recordCompletion`: the handler
 * returns while the response body is still streaming, and conflating
 * those two is the same mistake that left the proxy's own timeout
 * covering headers only.
 */
export function recordFinish(): void {
  const s = telemetryState()
  s.activeProxied = Math.max(0, s.activeProxied - 1)
}

/**
 * A response was handed back to the client.
 *
 * ``bytesOutDeclared`` is the upstream's ``Content-Length`` where it
 * gave one, and 0 where it streamed without declaring a length. Named
 * for what it is: a declared figure, not a measurement, so a reader
 * does not mistake it for bytes on the wire.
 */
export function recordCompletion(category: Category, bytesOutDeclared: number): void {
  const s = telemetryState()
  s.completions += 1
  const slot = s.byCategory[category]
  slot.count += 1
  if (Number.isFinite(bytesOutDeclared) && bytesOutDeclared > 0) {
    slot.bytesOutDeclared += bytesOutDeclared
  }
}

/**
 * The client went away before the response finished.
 *
 * The most valuable number in this module. It is the trigger the
 * leading hypothesis depends on — retained native resources on
 * mid-stream disconnect — and it has never been counted here.
 *
 * **A persistent zero is a finding, not a bug.** If this stays at 0
 * through a traffic spike that moves ``external``, then either the
 * platform is not surfacing disconnects on ``request.signal`` or they
 * are not happening, and the hypothesis needs rethinking rather than
 * fixing.
 */
export function recordClientDisconnect(): void {
  telemetryState().clientDisconnects += 1
}

/**
 * A page request arrived.
 *
 * Counted in middleware, which is the only supported place that sees
 * every page route without a custom server. ``pathname`` is read for
 * its **first segment only** and then discarded — :func:`classify`
 * collapses anything unrecognised to ``other``, so no slug, id or
 * query can reach a log line. The argument is a path, never stored.
 *
 * Deliberately not paired with a completion counter. Middleware
 * returns before the page renders, so it cannot observe completion or
 * bytes, and inventing an approximation and calling it ``completions``
 * would repeat the conflation that left the proxy's own timeout
 * covering headers only. ``pageRequests - pageDisconnects`` is an
 * estimate a reader can make knowingly; it is not offered as a fact.
 */
export function recordPageRequest(pathname: string): void {
  const s = telemetryState()
  s.pageRequests += 1
  // ``classify`` expects the path as the proxy joins it: no leading
  // slash. A page pathname has one.
  s.pageByCategory[classify((pathname || '').replace(/^\/+/, ''))] += 1
}

/** A page-route client went away before its response finished. */
export function recordPageDisconnect(): void {
  telemetryState().pageDisconnects += 1
}

export function recordTimeout(): void { telemetryState().timeouts += 1 }
export function recordUpstreamError(): void { telemetryState().upstreamErrors += 1 }
export function recordSlotRefused(): void { telemetryState().slotsRefused += 1 }

/** Test seam. Never called in production. */
export function resetTelemetry(): void {
  (globalThis as Registry)[STATE_KEY] = freshState()
}

// ── The cgroup ──────────────────────────────────────────────────────

export interface CgroupReading {
  current: number | null
  max: number | null
  anon: number | null
  file: number | null
  /**
   * ``memory.peak`` — the high-water mark for this container's
   * lifetime. Not resettable by us and not per interval, which is
   * exactly its value: after a restart it is the only record of how
   * high the *previous* life got, and neither OOM investigation had
   * that figure.
   *
   * Added in a recent kernel, so absent on some hosts. Null there.
   */
  peak: number | null
  /**
   * From ``memory.events``: how many times the limit was reached, and
   * how many OOM kills occurred.
   *
   * **These count the current container's lifetime only** — a restart
   * zeroes them. So a reading of 0 is not "we have never been near the
   * limit", it is "not since this container started". A rising
   * ``eventsMax`` with no kill is the early warning the dashboard
   * smooths away.
   */
  eventsMax: number | null
  eventsOomKill: number | null
}

/**
 * Container memory, or nulls.
 *
 * ``memory.current`` is the figure Render's percentage is computed
 * from and the figure it kills on — confirmed on 2 December by
 * arithmetic (344.8 MiB ÷ 512 MiB = 67.4%, matching the dashboard) and
 * then by direct reading of ``memory.max``. The process's own RSS is
 * always lower, so reporting RSS alone would understate how close the
 * container is to its limit.
 *
 * ``file`` is here because it is the reclaimable cushion, and watching
 * it fall is how we learned the container had less give than it
 * appeared to: it dropped from 39.8 MiB to 15.4 MiB between the two
 * samples.
 *
 * Absent locally and on any non-cgroup-v2 host, so every field is
 * nullable and nothing throws. A null means "not measurable here", not
 * zero.
 */
export function readCgroup(
  readFileSync: (p: string, enc: 'utf8') => string,
  root = '/sys/fs/cgroup',
): CgroupReading {
  const num = (file: string): number | null => {
    try {
      const raw = readFileSync(`${root}/${file}`, 'utf8').trim()
      if (raw === 'max') return null
      const n = Number.parseInt(raw, 10)
      return Number.isFinite(n) ? n : null
    } catch {
      return null
    }
  }
  const statField = (name: string): number | null => {
    try {
      const raw = readFileSync(`${root}/memory.stat`, 'utf8')
      for (const line of raw.split('\n')) {
        const [k, v] = line.split(' ')
        if (k === name) {
          const n = Number.parseInt(v, 10)
          return Number.isFinite(n) ? n : null
        }
      }
      return null
    } catch {
      return null
    }
  }
  const eventField = (name: string): number | null => {
    try {
      const raw = readFileSync(`${root}/memory.events`, 'utf8')
      for (const line of raw.split('\n')) {
        const [k, v] = line.split(' ')
        if (k === name) {
          const n = Number.parseInt(v, 10)
          return Number.isFinite(n) ? n : null
        }
      }
      return null
    } catch {
      return null
    }
  }
  return {
    current: num('memory.current'),
    max: num('memory.max'),
    anon: statField('anon'),
    file: statField('file'),
    peak: num('memory.peak'),
    eventsMax: eventField('max'),
    eventsOomKill: eventField('oom_kill'),
  }
}

// ── The sample ──────────────────────────────────────────────────────

export interface MemorySample {
  tag: string
  uptimeSec: number
  rss: number
  heapUsed: number
  heapTotal: number
  external: number
  arrayBuffers: number
  cgroupCurrent: number | null
  cgroupMax: number | null
  cgroupAnon: number | null
  cgroupFile: number | null
  cgroupPeak: number | null
  cgroupEventsMax: number | null
  cgroupEventsOomKill: number | null
  /** Percentage of the container limit in use, or null when unmeasurable. */
  pctOfLimit: number | null
  /** High-water mark of the container's lifetime, as a percentage. */
  pctOfLimitPeak: number | null
  activeProxied: number
  peakActiveProxied: number
  activeUploads: number
  inFlightUploadBytes: number
  completions: number
  clientDisconnects: number
  timeouts: number
  upstreamErrors: number
  slotsRefused: number
  byCategory: Record<Category, CategoryCount>
  pageRequests: number
  pageDisconnects: number
  pageByCategory: Record<Category, number>
}

/**
 * Build one sample. Pure given its inputs, so every field and every
 * degraded case is testable without a filesystem or a real process.
 */
export function buildSample(input: {
  memoryUsage: NodeJS.MemoryUsage
  uptimeSec: number
  cgroup: CgroupReading
  uploads?: { count: number; bytes: number }
}): MemorySample {
  const { memoryUsage: m, uptimeSec, cgroup } = input
  const counters = telemetryState()
  const uploads = input.uploads ?? {
    count: largeUploadsInFlight(), bytes: largeUploadBytesInFlight(),
  }
  const asPct = (value: number | null): number | null =>
    value !== null && cgroup.max !== null && cgroup.max > 0
      ? Math.round((value / cgroup.max) * 1000) / 10
      : null
  const pct = asPct(cgroup.current)
  const peakPct = asPct(cgroup.peak)
  return {
    tag: TELEMETRY_TAG,
    uptimeSec: Math.round(uptimeSec),
    rss: m.rss,
    heapUsed: m.heapUsed,
    heapTotal: m.heapTotal,
    external: m.external,
    arrayBuffers: m.arrayBuffers,
    cgroupCurrent: cgroup.current,
    cgroupMax: cgroup.max,
    cgroupAnon: cgroup.anon,
    cgroupFile: cgroup.file,
    cgroupPeak: cgroup.peak,
    cgroupEventsMax: cgroup.eventsMax,
    cgroupEventsOomKill: cgroup.eventsOomKill,
    pctOfLimit: pct,
    pctOfLimitPeak: peakPct,
    activeProxied: counters.activeProxied,
    peakActiveProxied: counters.peakActiveProxied,
    activeUploads: uploads.count,
    inFlightUploadBytes: uploads.bytes,
    completions: counters.completions,
    clientDisconnects: counters.clientDisconnects,
    timeouts: counters.timeouts,
    upstreamErrors: counters.upstreamErrors,
    slotsRefused: counters.slotsRefused,
    byCategory: counters.byCategory,
    pageRequests: counters.pageRequests,
    pageDisconnects: counters.pageDisconnects,
    pageByCategory: counters.pageByCategory,
  }
}

// ── Cadence ─────────────────────────────────────────────────────────

/** Baseline series. One line a minute is ~10k lines a week. */
export const INTERVAL_MS = 60_000

/**
 * Extra samples on the way up, so the approach to a kill is dense even
 * though the interval is coarse.
 *
 * The 1 December incident went from 73% to 91% in about thirty
 * minutes. At a 60-second interval that is ~30 lines, which is enough
 * to see a slope — but the crossings are what make it unmistakable in
 * a log search, and they fire within a request of the threshold rather
 * than up to a minute later.
 */
export const THRESHOLDS = [60, 75, 85] as const

/**
 * Which threshold a move from ``prev`` to ``next`` crossed upward.
 *
 * Upward only, and the highest crossed. A service oscillating around a
 * threshold would otherwise emit a line per oscillation, which is how
 * a diagnostic becomes noise.
 */
export function crossedThreshold(
  prev: number | null, next: number | null,
): number | null {
  if (prev === null || next === null) return null
  let hit: number | null = null
  for (const t of THRESHOLDS) {
    if (prev < t && next >= t) hit = t
  }
  return hit
}

/** The counters that describe an interval, zeroed for the next one. */
export function rollInterval(): void {
  const s = telemetryState()
  // The peak describes the interval just ended, so it rolls with the
  // counters — but it rolls down to whatever is in flight *now*, not
  // to zero: a request still open at the boundary is a real floor for
  // the next interval's peak.
  s.peakActiveProxied = s.activeProxied
  s.completions = 0
  s.clientDisconnects = 0
  s.timeouts = 0
  s.upstreamErrors = 0
  s.slotsRefused = 0
  s.pageRequests = 0
  s.pageDisconnects = 0
  for (const c of CATEGORIES) {
    s.byCategory[c].count = 0
    s.byCategory[c].bytesOutDeclared = 0
    s.pageByCategory[c] = 0
  }
}
