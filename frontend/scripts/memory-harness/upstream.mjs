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
 *   ``MODE=stream`` (default) streams forever. This is what the first
 *     reproduction used, and it is **not** a realistic stand-in for
 *     fc-api. A page that fetches during render will buffer an infinite
 *     response without bound, which produced ~270 MiB per request and
 *     looked exactly like the production failure. It was an artefact of
 *     this script. Keep the mode — an unbounded render-time fetch is a
 *     real shape worth testing — but never read a result from it as
 *     evidence about Next itself.
 *   ``MODE=finite`` answers a small JSON body and ends, which is what
 *     fc-api actually does. This is the mode the controls run in.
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
const mode = process.env.MODE === 'finite' ? 'finite' : 'stream'

const server = createServer((req, res) => {
  seen.opened += 1; report()

  if (mode === 'finite') {
    // Shaped like fc-api: a small JSON body, then end. Empty
    // collections are enough — the page renders, and nothing here
    // stands in for real creator or member content.
    res.writeHead(200, { 'content-type': 'application/json' })
    res.end(JSON.stringify({ items: [], artwork: [], results: [] }))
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
