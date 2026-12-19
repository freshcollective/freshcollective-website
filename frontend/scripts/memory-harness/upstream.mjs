/**
 * A stand-in for fc-api that streams forever and reports who ended it.
 *
 * This is the script that exonerated our BFF proxy. By recording
 * ``aborted`` and ``closedEarly`` per request it answers the question
 * revisions 3 and 4 of the OOM investigation got wrong: when a client
 * disconnects mid-stream, does anything tell the upstream to stop?
 * Across 76 disconnects through a real ``next start``, the answer was
 * yes every time — Next cancels the Response body it is handed, and
 * that propagates into undici without our AbortController.
 *
 * Two modes, and the difference between them is the most important
 * thing this directory records:
 *
 *   ``MODE=finite`` (**the default**) answers a small JSON body and
 *     ends, which is what fc-api actually does. Every realistic
 *     scenario runs in this mode.
 *   ``MODE=stream`` must be asked for by name. It streams forever,
 *     which is **not** a stand-in for fc-api: a page that fetches
 *     during render will buffer an infinite response without bound,
 *     which produced ~270 MiB per request and looked exactly like the
 *     production failure. It was an artefact of this script. The mode
 *     is kept because an unbounded render-time fetch is a real shape
 *     worth testing — but a result from it is never evidence about
 *     Next itself.
 *
 * The default was the other way round once, and that is precisely how
 * the retracted finding happened: the streaming stub was reached by
 * doing nothing in particular. Dangerous behaviour should have to be
 * named.
 *
 * Binds loopback only. Serves no real content and reads no real data:
 * every byte it emits is the letter "a".
 */

import { createServer } from 'node:http'
import { writeFileSync } from 'node:fs'
import { clamp, LIMITS, onCleanup } from './guard.mjs'

const port = clamp('PORT', process.env.PORT, 65_535, 4319)
const reportPath = process.env.REPORT ?? null
const chunkKiB = clamp('CHUNK_KIB', process.env.CHUNK_KIB, 1024, 64)

const seen = {
  opened: 0, aborted: 0, closedEarly: 0, finished: 0, bytesWritten: 0,
}
const report = () => {
  if (reportPath) {
    try { writeFileSync(reportPath, JSON.stringify(seen)) } catch { /* ignore */ }
  }
}

const chunk = Buffer.alloc(chunkKiB * 1024, 0x61)
// Finite unless told otherwise. An unrecognised value is finite too:
// a typo must not select the unbounded mode.
const mode = process.env.MODE === 'stream' ? 'stream' : 'finite'

const server = createServer((req, res) => {
  seen.opened += 1; report()

  if (mode === 'finite') {
    // Shaped like fc-api: a small JSON body, then end. Empty
    // collections are enough — the page renders, and nothing here
    // stands in for real creator or member content.
    // A bare array, because that is what the pages under test actually
    // expect. The first finite mode answered an *object*
    // (``{items, artwork, results}``) and every page 500'd on it —
    // ``X.map is not a function`` — so a whole memory comparison ran
    // against error pages on both sides of an upgrade before anyone
    // noticed. An empty array satisfies ``.map``, ``.some`` and
    // ``.find``, which is every shape the render paths use, and the
    // pages come back 200.
    res.writeHead(200, { 'content-type': 'application/json' })
    res.end('[]')
    seen.finished += 1; report()
    return
  }

  res.writeHead(200, { 'content-type': 'application/octet-stream' })
  let stopped = false
  const stop = () => { stopped = true }
  req.on('aborted', () => { seen.aborted += 1; stop(); report() })
  res.on('close', () => {
    if (!res.writableFinished) { seen.closedEarly += 1; stop(); report() }
  })
  res.on('finish', () => { seen.finished += 1; report() })
  const pump = setInterval(() => {
    if (stopped || res.writableEnded || res.destroyed) {
      clearInterval(pump)
      return
    }
    res.write(chunk)
    seen.bytesWritten += chunk.length
    report()
  }, 20)
  onCleanup(() => clearInterval(pump))
})

// Loopback only. Never 0.0.0.0: this streams unbounded data to anyone
// who asks, and it has no business being reachable off this machine.
server.listen(port, '127.0.0.1', () => {
  console.log(
    `memory-harness upstream: 127.0.0.1:${port} mode=${mode}`
    + (mode === 'stream' ? ` (${chunkKiB} KiB chunks, unbounded)` : ''),
  )
})
onCleanup(() => server.close())
setTimeout(() => {
  console.log('memory-harness upstream: deadline reached, closing')
  server.close()
  process.exit(0)
}, LIMITS.maxSeconds * 1000).unref()
