/**
 * Disconnect mid-stream on a **page** route, with gzip requested.
 *
 * One request, one early close. The interesting behaviour is in what
 * the server is talking to, which is why `run.mjs` owns the upstream
 * mode rather than this script.
 *
 * This is the script that produced the figure the investigation got
 * wrong, so the correction belongs here. Forty of these took a local
 * fc-web from 187 MiB to 4,947 MiB and an OOM kill, which was read as
 * the Next 16.2.4 compression-stream leak that PR #96173 fixed. It was
 * not. The server under test was pointed at `upstream.mjs` in its
 * default streaming mode, and `/` fetches the API during render — so
 * each request buffered an unbounded response. Two measurements settle
 * it: against the streaming upstream the burst grows the same with gzip
 * and without it (1,866 vs 1,865 MiB over six requests), so compression
 * is not the mechanism; and against a finite upstream 600 of these
 * disconnects plateau around 350 MiB rather than accumulating. The real
 * #96173 leak is ~256 KiB per unclosed stream by the PR's own account —
 * three orders of magnitude below what was reported.
 *
 * Two details still carry the shape of the test:
 *
 *   * ``Accept-Encoding: gzip``, so there is a compression stream at
 *     all. `--scenario page-nogzip` is the control that removes it.
 *   * closing after only a couple of kilobytes, which is how crawlers
 *     and cancelled prefetches behave and how people rarely do.
 *
 *   node dcpage.mjs <port> [path] [bytesBeforeClose]
 */

import { connect } from 'node:net'
import { clamp, onCleanup } from './guard.mjs'

const port = clamp('port', process.argv[2], 65_535, 0)
if (!port) {
  console.error('usage: node dcpage.mjs <port> [path] [bytesBeforeClose]')
  process.exit(2)
}
const path = process.argv[3] ?? '/'
const bytesBeforeClose = clamp('bytes', process.argv[4], 8 * 1024 * 1024, 2048)
const encoding = process.env.NO_GZIP ? 'identity' : 'gzip'

const sock = connect(port, '127.0.0.1', () => {
  sock.write(
    `GET ${path} HTTP/1.1\r\nHost: 127.0.0.1\r\n`
    + `Accept-Encoding: ${encoding}\r\nConnection: close\r\n\r\n`,
  )
})
onCleanup(() => sock.destroy())
let got = 0
sock.on('data', (d) => {
  got += d.length
  if (got >= bytesBeforeClose) sock.destroy()
})
sock.on('close', () => process.exit(0))
sock.on('error', () => process.exit(0))
setTimeout(() => sock.destroy(), 5_000).unref()
