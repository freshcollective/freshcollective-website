/**
 * Run a memory scenario against a local fc-web and report the numbers.
 *
 * The orchestrator. It starts the stub upstream, drives a burst through
 * an already-running local ``next start``, and — the part that makes
 * this safe to run — **stops before the host is exhausted**.
 *
 * The first time this was run by hand it killed the server and left me
 * unsure whether the kernel or my own shell had done it. That ambiguity
 * cost a whole round of the investigation. The guard here removes it: a
 * run either completes, or it halts with a stated reason, and the
 * numbers are reported either way — which is how ``unbounded-fetch``
 * was caught halting at 1,866 MiB on six requests while the realistic
 * scenario plateaued across six hundred.
 *
 *   node run.mjs --port 4620 --requests 40 --scenario page-disconnect
 *
 * Scenarios
 *   page-disconnect   gzip, mid-stream disconnect on a page route,
 *                     against a realistic finite upstream
 *   page-complete     the same, read to completion
 *   page-nogzip       the same, identity encoding
 *   api-disconnect    mid-stream disconnect on a proxied /api/* route
 *   unbounded-fetch   page route against an upstream that streams
 *                     forever. Grows ~270 MiB per request, and it is
 *                     the trap this directory exists to document: that
 *                     number is this script's own doing, not Next's.
 *
 * It never starts ``next`` itself. Running the server is a deliberate,
 * visible step: this harness provokes OOM conditions, and it should not
 * be possible to trigger one with a single command that also happens to
 * boot a server.
 */

import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'
import {
  Deadline, LIMITS, MemoryGuard, assertLocalTarget, clamp,
  drainCleanups, hostAvailableMiB, onCleanup, pidOnPort, rssMiB,
} from './guard.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))

function arg(name, fallback = null) {
  const i = process.argv.indexOf(`--${name}`)
  return i > -1 && process.argv[i + 1] ? process.argv[i + 1] : fallback
}

/**
 * `upstream` is part of the scenario, not part of the operator's setup.
 * Getting it wrong is what produced the false reproduction: a page that
 * fetches during render, pointed at a stub that streams forever, grows
 * ~270 MiB per request no matter what else is true. Only `finite` says
 * anything about Next.
 */
const SCENARIOS = {
  'page-disconnect': { script: 'dcpage.mjs', path: '/', env: {}, upstream: 'finite' },
  'page-complete': { script: null, path: '/', env: {}, upstream: 'finite' },
  'page-nogzip': { script: 'dcpage.mjs', path: '/', env: { NO_GZIP: '1' }, upstream: 'finite' },
  'api-disconnect': {
    script: 'dc.mjs', path: '/api/stream', env: {}, upstream: 'stream',
    // The upstream streams forever here too, but the body is proxied
    // rather than buffered into a render, so the cost per request is
    // bounded by the proxy. Still worth narrowing.
    caps: { requests: 200, concurrency: 8, targetRssMiB: 1_024 },
  },
  'unbounded-fetch': {
    script: 'dcpage.mjs', path: '/', env: {}, upstream: 'stream',
    // ~270 MiB per request, measured. At the general caps this would
    // be 2,000 requests against a 1,536 MiB ceiling — a scenario that
    // can only ever end by halting, and which has no business being
    // reachable at that size. Six requests is enough to show the
    // shape, which is all this scenario is for.
    caps: { requests: 12, concurrency: 1, targetRssMiB: 1_024 },
  },
}

const port = clamp('port', arg('port'), 65_535, 0)
const scenario = arg('scenario', 'page-disconnect')
const upstreamPort = clamp('upstream-port', arg('upstream-port'), 65_535, port ? port - 1 : 0)

// A scenario may narrow the general ceilings and never widen them, so
// the cap that applies is always the smaller of the two. This is read
// before the flags are, because the flags are clamped against it.
const caps = SCENARIOS[scenario]?.caps ?? {}
const cap = (name, general) => Math.min(general, caps[name] ?? general)

const requestCap = cap('requests', LIMITS.maxRequests)
const requests = clamp('requests', arg('requests'), requestCap, Math.min(40, requestCap))
const concurrency = clamp('concurrency', arg('concurrency'),
  cap('concurrency', LIMITS.maxConcurrency), 1)
const seconds = clamp('seconds', arg('seconds'), LIMITS.maxSeconds, 180)
const ceilingCap = cap('targetRssMiB', LIMITS.defaultTargetRssMiB)
const ceiling = clamp('max-rss-mib', arg('max-rss-mib'), ceilingCap, ceilingCap)


if (!port || !SCENARIOS[scenario]) {
  console.error(
    'usage: node run.mjs --port <next port> [--requests N] [--concurrency N]\n'
    + '                   [--seconds N] [--max-rss-mib N] [--scenario S]\n'
    + `scenarios: ${Object.keys(SCENARIOS).join(', ')}\n`
    + 'Start the server yourself first:\n'
    + '  node scripts/memory-harness/upstream.mjs            # PORT=<upstream>\n'
    + '  API_INTERNAL_URL=http://127.0.0.1:<upstream> npx next start -p <port>',
  )
  process.exit(2)
}

// Rail 1. Nothing below runs until the target is known to be loopback.
assertLocalTarget(`http://127.0.0.1:${port}`)

const pid = pidOnPort(port)
if (!pid) {
  console.error(
    `memory-harness: nothing is listening on 127.0.0.1:${port}. `
    + 'Start a local next server first — see the usage above.',
  )
  process.exit(2)
}

const guard = new MemoryGuard({ pid, targetRssMiB: ceiling })
const deadline = new Deadline(seconds)
const { script, path: routePath, env, upstream: mode } = SCENARIOS[scenario]

// The stub stands in for fc-api. Every scenario needs one, because `/`
// fetches during render — point the server's API_INTERNAL_URL at
// `--upstream-port` before starting it.
let upstream = null
if (mode) {
  upstream = spawn(process.execPath, [join(HERE, 'upstream.mjs')], {
    env: { ...process.env, PORT: String(upstreamPort), MODE: mode },
    stdio: 'ignore',
  })
  onCleanup(() => upstream?.kill('SIGKILL'))
  await new Promise((r) => setTimeout(r, 500))
}

const startRss = rssMiB(pid)
console.log(`memory-harness: scenario=${scenario} target=127.0.0.1:${port} pid=${pid}`)
console.log(`  upstream=${mode ?? 'none'} on 127.0.0.1:${upstreamPort}`)
console.log(`  requests=${requests} concurrency=${concurrency} deadline=${deadline.limit}s`)
if (Object.keys(caps).length) {
  console.log(`  this scenario narrows the general caps: ${JSON.stringify(caps)}`)
}
console.log(`  stop if target RSS >= ${guard.ceiling} MiB or host < ${LIMITS.minHostAvailableMiB} MiB`)
console.log(`  start: target RSS ${startRss} MiB, host available ${hostAvailableMiB()} MiB`)

function one() {
  return new Promise((resolve) => {
    if (script === null) {
      // page-complete: read the whole response, then resolve.
      fetch(`http://127.0.0.1:${port}${routePath}`, {
        headers: { 'accept-encoding': 'gzip' },
      })
        .then((r) => r.arrayBuffer())
        .then(() => resolve(), () => resolve())
      return
    }
    const child = spawn(
      process.execPath, [join(HERE, script), String(port), routePath],
      { env: { ...process.env, ...env }, stdio: 'ignore' },
    )
    onCleanup(() => child.kill('SIGKILL'))
    child.on('exit', () => resolve())
    child.on('error', () => resolve())
  })
}

let sent = 0
let halted = null
while (sent < requests) {
  // Rail 2, checked before every batch rather than on a timer: at the
  // measured ~114 MiB per request, a one-second poll is already
  // hundreds of megabytes too late.
  const stop = guard.check()
  if (stop) { halted = stop; break }
  if (deadline.expired) { halted = `deadline of ${deadline.limit}s reached`; break }

  const batch = Math.min(concurrency, requests - sent)
  await Promise.all(Array.from({ length: batch }, one))
  sent += batch
}

const endRss = rssMiB(pid)
console.log()
console.log('=== result ===')
console.log(`  requests sent     ${sent} of ${requests}`)
console.log(`  halted            ${halted ?? 'no — completed'}`)
console.log(`  target RSS        ${startRss} -> ${endRss ?? 'process gone'} MiB`)
console.log(`  target peak RSS   ${guard.peakRssMiB} MiB`)
console.log(`  elapsed           ${deadline.elapsed}s`)
console.log(`  host available    ${hostAvailableMiB()} MiB`)
console.log()
console.log("  Read fc-web's own telemetry lines for external/arrayBuffers —")
console.log('  RSS alone cannot distinguish an external-memory leak from a')
console.log('  heap one, and that distinction is the whole finding.')

drainCleanups()
process.exit(0)
