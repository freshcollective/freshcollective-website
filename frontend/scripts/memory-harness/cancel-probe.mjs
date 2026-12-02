/**
 * Does cancelling a fetch response body release the upstream?
 *
 * Isolated from Next entirely — this tests only the runtime contract,
 * and it is what narrowed the OOM investigation from "our proxy leaks"
 * to a single answerable question. Results, 2 December 2026:
 *
 *   body.cancel() after a partial read   -> upstream RELEASED
 *   AbortController.abort() mid-stream   -> upstream RELEASED
 *   response obtained, never read        -> NOT released  <- the leak shape
 *
 * So retention is not automatic, and the question became whether Next
 * cancels the stream it is handed (it does) or drops it.
 *
 * Self-contained: starts its own loopback server, needs no arguments,
 * and exits in a couple of seconds.
 */

import { createServer } from 'node:http'
import { onCleanup } from './guard.mjs'

const seen = { opened: 0, aborted: 0, closedEarly: 0, finished: 0 }

const server = createServer((req, res) => {
  seen.opened += 1
  res.writeHead(200, { 'content-type': 'application/octet-stream' })
  let stopped = false
  req.on('aborted', () => { seen.aborted += 1; stopped = true })
  res.on('close', () => {
    if (!res.writableFinished) { seen.closedEarly += 1; stopped = true }
  })
  res.on('finish', () => { seen.finished += 1 })
  const chunk = Buffer.alloc(64 * 1024, 0x61)
  const pump = setInterval(() => {
    if (stopped || res.writableEnded) { clearInterval(pump); return }
    res.write(chunk)
  }, 20)
  onCleanup(() => clearInterval(pump))
})

await new Promise((r) => server.listen(0, '127.0.0.1', r))
onCleanup(() => server.close())
const url = `http://127.0.0.1:${server.address().port}/stream`

async function scenario(name, run) {
  const before = { ...seen }
  try { await run() } catch { /* an aborted fetch rejects; that is the point */ }
  await new Promise((r) => setTimeout(r, 300))
  const delta = Object.fromEntries(
    Object.keys(seen).map((k) => [k, seen[k] - before[k]]))
  const released = delta.aborted > 0 || delta.closedEarly > 0
  console.log(`  ${name.padEnd(44)} released=${String(released).padEnd(5)} ${JSON.stringify(delta)}`)
  return released
}

console.log('=== does the upstream learn the consumer went away? ===')

const a = await scenario('A  body.cancel() after a partial read', async () => {
  const res = await fetch(url)
  const reader = res.body.getReader()
  await reader.read()
  await reader.cancel()
})

const b = await scenario('B  AbortController.abort() mid-stream', async () => {
  const ac = new AbortController()
  const res = await fetch(url, { signal: ac.signal })
  const reader = res.body.getReader()
  await reader.read()
  ac.abort()
  await reader.read()
})

const c = await scenario('C  response obtained, never read, dropped', async () => {
  await fetch(url)
})

console.log()
console.log(`  cancel() releases : ${a}   (expected true)`)
console.log(`  abort()  releases : ${b}   (expected true)`)
console.log(`  dropped  releases : ${c}   (expected false — the leak shape)`)
server.close()
process.exit(a && b && !c ? 0 : 1)
