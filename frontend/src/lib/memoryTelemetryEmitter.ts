/**
 * Starting the memory instrument, and the one place it writes.
 *
 * Split from ``memoryTelemetry`` so that module stays pure and
 * testable: everything here touches the clock, the filesystem or
 * stdout, and none of it can be exercised under the node test runner
 * without doing so for real.
 *
 * Called once per server process from ``instrumentation.register()``,
 * alongside the Sentry initialisation and under the same
 * ``NEXT_RUNTIME === 'nodejs'`` guard — fc-web has no Edge runtime, and
 * the cgroup files this reads exist in neither Edge nor the browser.
 */

import { readFileSync } from 'node:fs'

import {
  INTERVAL_MS,
  TELEMETRY_TAG,
  buildSample,
  crossedThreshold,
  readCgroup,
  rollInterval,
  type MemorySample,
} from './memoryTelemetry.ts'

let started = false
let lastPct: number | null = null
/** One warning per process, not one a minute. */
let warned = false

/**
 * One line, one JSON object, on stdout.
 *
 * ``console.log`` rather than a logging library: Render captures stdout
 * already, this is the only thing in fc-web that logs on a schedule,
 * and a dependency added to an investigation into memory would be a
 * poor joke. One object per line so a log search can filter on the tag
 * and a paste into ``jq`` works.
 */
function emit(sample: MemorySample, reason: 'interval' | `threshold:${number}`): void {
  console.log(JSON.stringify({ ...sample, reason }))
}

/**
 * Sample now, emit if the interval or a crossing says so.
 *
 * Wrapped whole, because a diagnostic must not be able to take down
 * the service it measures. ``readCgroup`` guards its own filesystem
 * reads, but ``process.memoryUsage()``, ``buildSample`` and
 * ``JSON.stringify`` are all outside that guard, and a throw inside an
 * interval callback has nowhere to go — it would surface as an
 * unhandled error in the server process.
 *
 * A failure is reported once and quietly: ``console.warn`` rather than
 * Sentry, because an instrument that cannot read memory is an
 * operational curiosity and not an application error, and sixty
 * identical events an hour would be worse than silence. The counters
 * still roll, so one bad sample costs one line rather than skewing
 * every line after it.
 */
function tick(force: boolean): void {
  try {
    const sample = buildSample({
      memoryUsage: process.memoryUsage(),
      uptimeSec: process.uptime(),
      cgroup: readCgroup(readFileSync as never),
    })
    const crossed = crossedThreshold(lastPct, sample.pctOfLimit)
    lastPct = sample.pctOfLimit
    if (crossed !== null) {
      emit(sample, `threshold:${crossed}`)
    } else if (force) {
      emit(sample, 'interval')
    }
  } catch (err) {
    if (!warned) {
      warned = true
      console.warn(
        `[${TELEMETRY_TAG}] sampling failed; telemetry is off for this process:`,
        err instanceof Error ? err.message : String(err),
      )
    }
  } finally {
    if (force) rollInterval()
  }
}

/**
 * Begin sampling. Idempotent, because ``register()`` can in principle
 * run more than once in development and two intervals would double
 * every count.
 *
 * The timer is ``unref``'d so it can never be the reason a process
 * fails to exit — an instrument must not change the lifecycle of the
 * thing it measures, which is the whole lesson of the defect it was
 * built to investigate.
 */
export function startMemoryTelemetry(): void {
  if (started) return
  started = true
  // One line immediately, so a cold baseline is always on the record
  // before any request arrives. Both OOM investigations wanted this
  // figure and neither had it.
  tick(true)
  const timer = setInterval(() => tick(true), INTERVAL_MS)
  timer.unref()
}

/** Test seam for the idempotence guard. */
export function resetEmitterForTests(): void {
  started = false
  lastPct = null
  warned = false
}
