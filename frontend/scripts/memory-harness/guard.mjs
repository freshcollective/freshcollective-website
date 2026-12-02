/**
 * The safety rails every script in this directory goes through.
 *
 * This harness exists to provoke abnormal memory growth on purpose. It
 * reproduced a 4.6 GiB external-memory leak and got a local server
 * killed by the OOM killer, which is exactly what it is for — and
 * exactly why it must never be pointed at anything real, and must never
 * take the host down with it.
 *
 * Four rails:
 *
 *   1. ``assertLocalTarget`` — an allowlist of loopback hosts. Not a
 *      denylist of production names: a denylist is one typo away from
 *      being wrong, and the set of things this may legitimately talk to
 *      is tiny and closed.
 *   2. ``MemoryGuard`` — watches the target process and stops the run
 *      before the host is exhausted. The point is to *measure* runaway
 *      growth, not to experience it.
 *   3. ``Deadline`` — a wall-clock cap, so a wedged server cannot leave
 *      a loop running.
 *   4. ``onCleanup`` — one registry for sockets and children, drained on
 *      normal exit and on every signal.
 *
 * No credentials, no cookies, no member or creator data. Every request
 * this harness sends is unauthenticated, which is also why it can only
 * ever reach a local server: a real one would simply refuse it.
 */

import { readFileSync } from 'node:fs'
import { execFileSync } from 'node:child_process'

/** The only hosts any script here may address. */
const ALLOWED_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]'])

/**
 * Refuse anything that is not loopback.
 *
 * Checked on the parsed URL's hostname rather than by substring, so
 * ``http://127.0.0.1.freshcollective.au/`` — which resolves to someone
 * else's server while *containing* a loopback address — is refused.
 */
export function assertLocalTarget(target) {
  let url
  try {
    url = new URL(target.includes('://') ? target : `http://${target}`)
  } catch {
    throw new Error(`memory-harness: "${target}" is not a URL`)
  }
  if (!ALLOWED_HOSTS.has(url.hostname)) {
    throw new Error(
      `memory-harness: refusing to target "${url.hostname}". `
      + `This harness deliberately provokes memory exhaustion and may only `
      + `address a local server (${[...ALLOWED_HOSTS].join(', ')}). `
      + `Start one with scripts/memory-harness/run.mjs.`,
    )
  }
  if (url.protocol !== 'http:') {
    throw new Error(
      `memory-harness: refusing "${url.protocol}" — a local harness server `
      + `speaks plain http, and requiring it is one more thing standing `
      + `between this and a real deployment.`,
    )
  }
  return url
}

/** Hard ceilings. A flag may lower these, never raise them. */
export const LIMITS = {
  maxRequests: 2_000,
  maxConcurrency: 32,
  maxSeconds: 600,
  /** Stop if the target process passes this. */
  defaultTargetRssMiB: 1_536,
  /** Stop if the host has less than this left, whatever the target is doing. */
  minHostAvailableMiB: 1_024,
}

export function clamp(name, value, max, fallback) {
  const n = Number.parseInt(value ?? '', 10)
  if (!Number.isFinite(n) || n <= 0) return fallback
  if (n > max) {
    console.warn(`memory-harness: ${name}=${n} exceeds the cap of ${max}; using ${max}`)
    return max
  }
  return n
}

/** MiB of memory the host still has, read from /proc/meminfo. */
export function hostAvailableMiB() {
  try {
    const raw = readFileSync('/proc/meminfo', 'utf8')
    const m = /^MemAvailable:\s+(\d+) kB$/m.exec(raw)
    return m ? Math.floor(Number(m[1]) / 1024) : null
  } catch {
    return null
  }
}

/** The pid listening on a local port, or null. */
export function pidOnPort(port) {
  for (const probe of [
    () => execFileSync('ss', ['-ltnpH', `sport = :${port}`], { encoding: 'utf8' }),
    () => execFileSync('lsof', ['-ti', `tcp:${port}`, '-sTCP:LISTEN'], { encoding: 'utf8' }),
  ]) {
    try {
      const out = probe()
      const m = /pid=(\d+)/.exec(out) ?? /^(\d+)$/m.exec(out.trim())
      if (m) return Number(m[1])
    } catch { /* try the next probe */ }
  }
  return null
}

/** A process's RSS in MiB, or null if it is gone. */
export function rssMiB(pid) {
  if (!pid) return null
  try {
    const m = /^VmRSS:\s+(\d+) kB$/m.exec(readFileSync(`/proc/${pid}/status`, 'utf8'))
    return m ? Math.round(Number(m[1]) / 1024) : null
  } catch {
    return null
  }
}

/**
 * Stops a run before the host is exhausted.
 *
 * Two independent conditions, because either alone can be fooled: the
 * target's own RSS (which is what we are measuring, and which a wedged
 * process may stop reporting) and the host's remaining memory (which
 * protects everything else running on this machine, including the
 * editor this was written in).
 *
 * ``check()`` is called before every single request rather than on a
 * timer. At ~114 MiB per request — the measured figure for the defect
 * this reproduces — a one-second timer is already several hundred
 * megabytes too slow.
 */
export class MemoryGuard {
  constructor({ pid, targetRssMiB = LIMITS.defaultTargetRssMiB }) {
    this.pid = pid
    this.ceiling = Math.min(targetRssMiB, LIMITS.defaultTargetRssMiB)
    this.stopped = null
    this.peakRssMiB = 0
  }

  check() {
    if (this.stopped) return this.stopped
    const rss = rssMiB(this.pid)
    if (rss !== null) {
      if (rss > this.peakRssMiB) this.peakRssMiB = rss
      if (rss >= this.ceiling) {
        this.stopped = `target RSS reached ${rss} MiB (ceiling ${this.ceiling} MiB)`
        return this.stopped
      }
    }
    const avail = hostAvailableMiB()
    if (avail !== null && avail < LIMITS.minHostAvailableMiB) {
      this.stopped = `host has only ${avail} MiB available `
        + `(floor ${LIMITS.minHostAvailableMiB} MiB)`
      return this.stopped
    }
    return null
  }
}

/** A wall-clock cap. */
export class Deadline {
  constructor(seconds) {
    this.limit = Math.min(seconds, LIMITS.maxSeconds)
    this.startedAt = Date.now()
  }
  get expired() { return (Date.now() - this.startedAt) / 1000 >= this.limit }
  get elapsed() { return Math.round((Date.now() - this.startedAt) / 1000) }
}

// ── Cleanup ─────────────────────────────────────────────────────────

const cleanups = []
let draining = false

/** Register something to close. Drained once, on any exit path. */
export function onCleanup(fn) { cleanups.push(fn) }

export function drainCleanups() {
  if (draining) return
  draining = true
  for (const fn of cleanups.reverse()) {
    try { fn() } catch { /* a failed cleanup must not block the rest */ }
  }
}

for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.on(signal, () => { drainCleanups(); process.exit(130) })
}
process.on('exit', drainCleanups)
process.on('uncaughtException', (err) => {
  drainCleanups()
  console.error('memory-harness: aborted —', err?.message ?? err)
  process.exit(1)
})
