/**
 * Disconnect mid-stream on a **proxied /api/\*** route.
 *
 * The BFF-proxy half of the pair. Used to establish that our proxy
 * releases the upstream on client disconnect (76 of 76) and that F5's
 * ``clientDisconnects`` counter sees the event.
 *
 *   node dc.mjs <port> [path] [bytesBeforeClose]
 *
 * Target host is fixed at loopback by construction — there is no host
 * argument to get wrong.
 */

import { connect } from 'node:net'
import { clamp, onCleanup } from './guard.mjs'

const port = clamp('port', process.argv[2], 65_535, 0)
if (!port) {
  console.error('usage: node dc.mjs <port> [path] [bytesBeforeClose]')
  process.exit(2)
}
const path = process.argv[3] ?? '/api/stream'
if (!path.startsWith('/api/')) {
  console.error(`dc.mjs is for proxied /api/* routes; got "${path}". `
    + 'Use dcpage.mjs for page routes.')
  process.exit(2)
}
const bytesBeforeClose = clamp('bytes', process.argv[4], 8 * 1024 * 1024, 150 * 1024)

const sock = connect(port, '127.0.0.1', () => {
  sock.write(`GET ${path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n`)
})
onCleanup(() => sock.destroy())
let got = 0
sock.on('data', (d) => {
  got += d.length
  if (got >= bytesBeforeClose) sock.destroy()
})
sock.on('close', () => process.exit(0))
sock.on('error', () => process.exit(0))
setTimeout(() => sock.destroy(), 10_000).unref()
