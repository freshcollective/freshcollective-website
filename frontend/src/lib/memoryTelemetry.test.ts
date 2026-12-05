import { test, describe, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

import {
  CATEGORIES,
  INTERVAL_MS,
  TELEMETRY_TAG,
  THRESHOLDS,
  buildSample,
  classify,
  crossedThreshold,
  readCgroup,
  recordClientDisconnect,
  recordCompletion,
  recordFinish,
  recordPageDisconnect,
  recordPageRequest,
  recordSlotRefused,
  recordStart,
  recordTimeout,
  recordUpstreamError,
  resetTelemetry,
  rollInterval,
  STATE_KEY,
} from './memoryTelemetry.ts'

/**
 * F5 — the memory instrument.
 *
 * Two OOM restarts were investigated without any of these numbers, and
 * both stalled in the same place: nothing outside the process could see
 * RSS, external memory, or how many requests were in flight. This
 * module is that instrument, so its tests are about two things — that
 * the numbers are right, and that **nothing derived from a request's
 * content can reach a log line**. The second matters more: the
 * instrument is meant to stay on permanently, and the thing that makes
 * that safe is bounded cardinality and no request data, not good
 * intentions.
 */

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(SRC, p), 'utf8')

const USAGE = {
  rss: 327_155_712, heapUsed: 101_000_000, heapTotal: 140_000_000,
  external: 48_000_000, arrayBuffers: 12_000_000,
} as unknown as NodeJS.MemoryUsage

const CG = { current: 248_061_952, max: 2_147_483_648, anon: 200_000_000, file: 16_105_472 }

beforeEach(() => resetTelemetry())

describe('categories cannot leak a path, a slug or an id', () => {
  test('a recognised first segment becomes that category', () => {
    assert.equal(classify('spaces/embody/pathways/home-practice'), 'spaces')
    assert.equal(classify('creator/spaces/embody/media'), 'creator')
    assert.equal(classify('auth/me'), 'auth')
    assert.equal(classify('uploads/media/embody/x.png'), 'uploads')
  })

  test('anything unrecognised collapses to other, never echoed', () => {
    // The guarantee. A slug, an id, a traversal attempt, an email and
    // an empty path must each produce a member of the closed list — and
    // specifically ``other``, so none of their text survives.
    for (const path of [
      'embody',
      'life-in-full-colour/know-yourself',
      '7d49a806-e24b-4cca-9cb0-07469de70461',
      '../../etc/passwd',
      '',
      'SPACES-but-not-quite',
      'user@example.test',
    ]) {
      const c = classify(path)
      assert.ok(
        (CATEGORIES as readonly string[]).includes(c),
        `"${path}" produced "${c}", which is not in the closed list`,
      )
      assert.equal(c, 'other', `"${path}" should be other, got "${c}"`)
    }
  })

  test('the first segment is read case-insensitively', () => {
    assert.equal(classify('SPACES/embody'), 'spaces')
  })

  test('only the first segment is ever read', () => {
    // A recognised word in a later segment must not reclassify, or a
    // Collective named "admin" would be mislabelled.
    assert.equal(classify('spaces/admin/pathways'), 'spaces')
    assert.equal(classify('embody/creator'), 'other')
  })

  test('the list is closed and small', () => {
    assert.equal(CATEGORIES.length, 7)
    assert.deepEqual([...CATEGORIES].sort(), [
      'admin', 'auth', 'checkout', 'creator', 'other', 'spaces', 'uploads',
    ])
  })

  test('a sample can only ever carry those seven keys', () => {
    // Cardinality, asserted on the emitted shape rather than on the
    // classifier — this is what reaches the log.
    for (const path of ['spaces/a', 'embody', 'nonsense/x', '']) {
      recordCompletion(classify(path), 10)
    }
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.deepEqual(Object.keys(s.byCategory).sort(), [...CATEGORIES].sort())
  })
})

describe('the counters count the right events', () => {
  test('start and finish move the in-flight gauge', () => {
    recordStart(); recordStart()
    let s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG,
      uploads: { count: 0, bytes: 0 } })
    assert.equal(s.activeProxied, 2)
    recordFinish()
    s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG,
      uploads: { count: 0, bytes: 0 } })
    assert.equal(s.activeProxied, 1)
  })

  test('the gauge never goes negative', () => {
    // A finish without a start would otherwise drift the gauge
    // permanently below zero and make every later reading a lie.
    recordFinish(); recordFinish()
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG,
      uploads: { count: 0, bytes: 0 } })
    assert.equal(s.activeProxied, 0)
  })

  test('completion records per category, and sums declared bytes', () => {
    recordCompletion('spaces', 1_000)
    recordCompletion('spaces', 2_500)
    recordCompletion('auth', 40)
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.completions, 3)
    assert.deepEqual(s.byCategory.spaces, { count: 2, bytesOutDeclared: 3_500 })
    assert.deepEqual(s.byCategory.auth, { count: 1, bytesOutDeclared: 40 })
    assert.deepEqual(s.byCategory.admin, { count: 0, bytesOutDeclared: 0 })
  })

  test('a streamed response with no declared length still counts', () => {
    // Counted, with 0 bytes — the request happened even though its size
    // is unknown. Dropping it would undercount exactly the streaming
    // responses the investigation cares about.
    recordCompletion('spaces', 0)
    recordCompletion('spaces', Number.NaN)
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.byCategory.spaces.count, 2)
    assert.equal(s.byCategory.spaces.bytesOutDeclared, 0)
  })

  test('disconnects, timeouts, upstream errors and refusals are distinct', () => {
    recordClientDisconnect()
    recordTimeout(); recordTimeout()
    recordUpstreamError()
    recordSlotRefused()
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.clientDisconnects, 1)
    assert.equal(s.timeouts, 2)
    assert.equal(s.upstreamErrors, 1)
    assert.equal(s.slotsRefused, 1)
  })

  test('rolling the interval zeroes the counters but not the gauge', () => {
    // The gauge describes *now* and must survive the roll; a request
    // in flight at the minute boundary is still in flight after it.
    recordStart()
    recordCompletion('spaces', 100)
    recordClientDisconnect()
    rollInterval()
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG,
      uploads: { count: 0, bytes: 0 } })
    assert.equal(s.completions, 0)
    assert.equal(s.clientDisconnects, 0)
    assert.equal(s.byCategory.spaces.count, 0)
    assert.equal(s.activeProxied, 1, 'the in-flight gauge was wrongly reset')
  })
})

describe('the sample reports what the container is doing', () => {
  test('every field the investigation asked for is present', () => {
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 3_600.7, cgroup: CG })
    assert.equal(s.tag, TELEMETRY_TAG)
    assert.equal(s.uptimeSec, 3_601)
    for (const k of ['rss', 'heapUsed', 'heapTotal', 'external', 'arrayBuffers',
                     'cgroupCurrent', 'cgroupMax', 'cgroupAnon', 'cgroupFile',
                     'activeProxied', 'activeUploads', 'inFlightUploadBytes'] as const) {
      assert.ok(typeof s[k] === 'number', `${k} missing`)
    }
  })

  test('external and arrayBuffers are carried, being the implicated categories', () => {
    // The OOM arithmetic implicates memory outside V8's 259 MiB heap
    // cap, and these two are the only process-level view of it.
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.external, 48_000_000)
    assert.equal(s.arrayBuffers, 12_000_000)
  })

  test('the percentage is of the container limit, not of RSS', () => {
    // Render kills on memory.current, which is always above process
    // RSS. Reporting RSS as the percentage would understate how close
    // the container is to its limit — confirmed on 2 December, where
    // the process was 312 MiB and the container 345 MiB.
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.pctOfLimit, 11.6)
    assert.ok(s.rss > (s.cgroupCurrent ?? 0) * 0.9)  // the two differ
  })

  test('the 2 December production reading reproduces exactly', () => {
    // Regression against a real measurement: 248061952 of 2147483648
    // was reported by the dashboard as 11.6%.
    const s = buildSample({
      memoryUsage: USAGE, uptimeSec: 1,
      cgroup: { current: 248_061_952, max: 2_147_483_648, anon: null, file: null },
    })
    assert.equal(s.pctOfLimit, 11.6)
  })

  test('the 1 December fatal reading would have read 91%', () => {
    const s = buildSample({
      memoryUsage: USAGE, uptimeSec: 1,
      cgroup: { current: Math.round(466 * 1048576), max: 512 * 1048576,
                anon: null, file: null },
    })
    assert.equal(s.pctOfLimit, 91)
  })

  test('an unmeasurable container degrades to null, never to zero', () => {
    // Null means "not measurable here". Zero would read as an empty
    // container and make a local sample look like a healthy production
    // one.
    const s = buildSample({
      memoryUsage: USAGE, uptimeSec: 1,
      cgroup: { current: null, max: null, anon: null, file: null },
    })
    assert.equal(s.pctOfLimit, null)
    assert.equal(s.cgroupCurrent, null)
  })
})

describe('reading the cgroup', () => {
  const files: Record<string, string> = {
    '/cg/memory.current': '248061952\n',
    '/cg/memory.max': '2147483648\n',
    '/cg/memory.stat': 'anon 200000000\nfile 16105472\nslab 23125520\n',
  }
  const fake = (p: string) => {
    if (!(p in files)) throw new Error('ENOENT')
    return files[p]
  }

  test('it reads current, max and the two stat fields', () => {
    const cg = readCgroup(fake as never, '/cg')
    assert.deepEqual(cg, {
      current: 248_061_952, max: 2_147_483_648,
      anon: 200_000_000, file: 16_105_472,
      // This fixture has no memory.peak or memory.events, as this
      // host does not — the degraded path is the normal one locally.
      peak: null, eventsMax: null, eventsOomKill: null,
    })
  })

  test('an absent cgroup yields all nulls and does not throw', () => {
    // Local development and any non-cgroup-v2 host. An instrument that
    // crashes the server it measures is worse than no instrument.
    const cg = readCgroup(((): string => { throw new Error('ENOENT') }) as never, '/nope')
    assert.deepEqual(cg, {
      current: null, max: null, anon: null, file: null,
      peak: null, eventsMax: null, eventsOomKill: null,
    })
  })

  test('an unlimited cgroup reads as null rather than NaN', () => {
    // ``memory.max`` is the literal string "max" when no limit is set.
    const unlimited = { ...files, '/cg/memory.max': 'max\n' }
    const cg = readCgroup(((p: string) => {
      if (!(p in unlimited)) throw new Error('ENOENT')
      return unlimited[p]
    }) as never, '/cg')
    assert.equal(cg.max, null)
    assert.equal(cg.current, 248_061_952)
  })

  test('a stat field that is absent is null, not zero', () => {
    const partial = { '/cg/memory.stat': 'slab 1\n' }
    const cg = readCgroup(((p: string) => {
      if (!(p in partial)) throw new Error('ENOENT')
      return partial[p]
    }) as never, '/cg')
    assert.equal(cg.anon, null)
    assert.equal(cg.file, null)
  })
})

describe('cadence', () => {
  test('one line a minute', () => {
    assert.equal(INTERVAL_MS, 60_000)
  })

  test('upward crossings only', () => {
    assert.equal(crossedThreshold(50, 62), 60)
    assert.equal(crossedThreshold(62, 50), null, 'a fall must not emit')
    assert.equal(crossedThreshold(76, 70), null)
  })

  test('a jump past several thresholds reports the highest', () => {
    // The 1 December shape: 73% to 91% in about thirty minutes. One
    // line naming 85 is more useful than three lines.
    assert.equal(crossedThreshold(73, 91), 85)
  })

  test('oscillating at a threshold emits once, not per wobble', () => {
    assert.equal(crossedThreshold(59, 61), 60)
    assert.equal(crossedThreshold(61, 62), null)
    assert.equal(crossedThreshold(62, 63), null)
  })

  test('an unmeasurable percentage never crosses', () => {
    assert.equal(crossedThreshold(null, 91), null)
    assert.equal(crossedThreshold(50, null), null)
  })

  test('the thresholds sit below the level that killed us', () => {
    // 91% was fatal on 512 MiB. Every threshold must fire before that.
    for (const t of THRESHOLDS) assert.ok(t < 91, `${t} is too late`)
    assert.deepEqual([...THRESHOLDS], [60, 75, 85])
  })
})

describe('what must never reach a log line', () => {
  test('the sample carries no string field but the fixed tag', () => {
    // The structural guarantee, asserted over the emitted object: if
    // the only string in it is a constant, no request content can be
    // in it.
    recordCompletion(classify('spaces/embody/pathways/home-practice'), 1)
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    const strings: string[] = []
    const walk = (v: unknown): void => {
      if (typeof v === 'string') strings.push(v)
      else if (v && typeof v === 'object') Object.values(v).forEach(walk)
    }
    walk(s)
    assert.deepEqual(strings, [TELEMETRY_TAG],
      `unexpected strings in the sample: ${JSON.stringify(strings)}`)
  })

  test('object keys are the fixed enum plus known field names', () => {
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    const keys = new Set<string>()
    const walk = (v: unknown): void => {
      if (v && typeof v === 'object') {
        for (const [k, inner] of Object.entries(v)) { keys.add(k); walk(inner) }
      }
    }
    walk(s)
    for (const k of keys) {
      assert.ok(/^[a-zA-Z]+$/.test(k), `key ${k} is not a plain identifier`)
    }
  })

  test('the module reads no header, cookie or body', () => {
    // Banned as a use, not as a word: the docstring explains at length
    // what must not appear, so the source is read comment-stripped.
    const src = read('lib/memoryTelemetry.ts')
      .replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
    for (const banned of ['cookies', 'headers.get', 'request.', 'arrayBuffer(']) {
      assert.ok(!src.includes(banned), `telemetry touches ${banned}`)
    }
  })
})

describe('the proxy is instrumented without being changed', () => {
  const PROXY = 'app/api/[...path]/route.ts'
  const code = () => read(PROXY)
    .replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')

  test('every event the design listed is recorded', () => {
    const src = code()
    for (const fn of ['recordStart(', 'recordFinish(', 'recordCompletion(',
                      'recordClientDisconnect', 'recordTimeout(',
                      'recordUpstreamError(', 'recordSlotRefused(']) {
      assert.ok(src.includes(fn), `${fn} is not wired`)
    }
  })

  test('the disconnect listener is registered once and released', () => {
    assert.match(code(),
      /request\.signal\.addEventListener\('abort', recordClientDisconnect, \{ once: true \}\)/)
  })

  test('the AbortController is NOT wired to request.signal', () => {
    // F5 observes; F1 acts. Keeping them apart is what makes the first
    // week of data attributable — and aborting an in-flight request can
    // lose a write fc-api has already accepted, which needs its own
    // testing.
    const src = code()
    assert.ok(!/controller\.abort\(\)\s*\)\s*;?\s*request\.signal/.test(src))
    assert.ok(!src.includes('signal: request.signal'))
    assert.match(src, /setTimeout\(\(\) => controller\.abort\(\), timeoutMs\)/)
  })

  test('the gate, the thresholds and the body paths are untouched', () => {
    // The proxy's behaviour must be byte-identical this release.
    const src = code()
    assert.match(src, /if \(needsSlot\(method, request\.headers\.get\('content-length'\)\)\)/)
    assert.match(src, /isLargeBody\(request\.headers\.get\('content-length'\)\) && request\.body/)
    assert.match(src, /await request\.arrayBuffer\(\)/)
    assert.match(src, /return new Response\(backendResponse\.body, \{/)
  })

  test('a refused upload still decrements the gauge before returning', () => {
    // The early return would otherwise leak the in-flight count
    // upward forever, and the gauge is the one number a reader trusts
    // to describe *now*.
    const src = code()
    const i = src.indexOf('recordSlotRefused()')
    assert.ok(i > 0)
    const branch = src.slice(i, i + 200)
    assert.ok(branch.includes('recordFinish()'), 'the 429 path does not finish')
  })
})

describe('the emitter does not change the process it measures', () => {
  const EMITTER = 'lib/memoryTelemetryEmitter.ts'

  test('the interval is unref’d so it cannot hold the process open', () => {
    assert.match(read(EMITTER), /timer\.unref\(\)/)
  })

  test('starting twice does not double every count', () => {
    assert.match(read(EMITTER), /if \(started\) return/)
  })

  test('a cold baseline is emitted before the first request', () => {
    // Both OOM investigations wanted this figure and neither had it.
    const src = read(EMITTER)
    const i = src.indexOf('started = true')
    assert.ok(src.slice(i, i + 400).includes('tick(true)'))
  })

  test('it is started under the nodejs runtime guard', () => {
    const src = read('instrumentation.ts')
    const i = src.indexOf("NEXT_RUNTIME === 'nodejs'")
    assert.ok(i > 0)
    assert.ok(src.slice(i).includes('startMemoryTelemetry()'))
  })
})


describe('the counters are shared across module copies', () => {
  /**
   * The defect the local harness caught, as a test.
   *
   * Next compiles `instrumentation.ts` into its own top-level bundle,
   * so this module is instantiated twice: once in the graph the
   * emitter imports and once in the graph the BFF proxy imports. The
   * first version of this instrument held its counters in module
   * scope, and a real `next start` driving 41 proxied requests
   * reported `completions=0, clientDisconnects=0` — the proxy was
   * incrementing one object and the emitter reading another.
   *
   * These pin the mechanism that fixes it. They would all still pass
   * with module-scope counters inside a single test process, which is
   * exactly why the first version's unit tests were green and the
   * instrument was still broken — so the first test asserts the
   * *mechanism*, not just the behaviour.
   */

  test('state lives on the global registry under a shared symbol', () => {
    // The assertion that module scope cannot satisfy.
    const key = Symbol.for('fc-web.memoryTelemetry.state')
    assert.equal(STATE_KEY, key, 'the key must be registry-wide, not realm-local')
    recordStart()
    const held = (globalThis as Record<symbol, unknown>)[key]
    assert.ok(held, 'no state object on globalThis')
    assert.equal((held as { activeProxied: number }).activeProxied, 1)
  })

  test('a second import of this module sees the same counters', async () => {
    // The closest a single-process test can get to two bundles: a
    // cache-busted re-import is a distinct module instance.
    recordCompletion('spaces', 123)
    const other = await import(`./memoryTelemetry.ts?copy=${Date.now()}`)
    const s = other.buildSample({
      memoryUsage: USAGE, uptimeSec: 1, cgroup: CG,
      uploads: { count: 0, bytes: 0 },
    })
    assert.equal(s.completions, 1,
      'a second module instance saw its own zeroed counters')
    assert.equal(s.byCategory.spaces.count, 1)
  })

  test('the registry holds one fixed-shape object, not a growing cache', () => {
    // The investigation audited fc-web *against* globalThis caches, so
    // this one has to be defensibly bounded: a fixed set of integers
    // and two fixed category maps, with no key that varies with a
    // request. Stage 3 added the three page fields; the list is spelled
    // out so an accidental addition fails here rather than growing the
    // object quietly.
    resetTelemetry()
    for (const p of ['spaces/a', 'embody/x', 'creator/y', 'nonsense/z']) {
      recordCompletion(classify(p), 1)
    }
    for (const p of ['/spaces/a', '/embody/x', '/nonsense/z']) recordPageRequest(p)
    const held = (globalThis as Record<symbol, unknown>)[STATE_KEY] as Record<string, unknown>
    assert.deepEqual(Object.keys(held).sort(), [
      'activeProxied', 'byCategory', 'clientDisconnects', 'completions',
      'pageByCategory', 'pageDisconnects', 'pageRequests',
      'peakActiveProxied', 'slotsRefused', 'timeouts', 'upstreamErrors',
    ])
    assert.equal(Object.keys(held.byCategory as object).length, CATEGORIES.length)
    // Four distinct page paths, two of them unrecognised: still seven.
    assert.equal(Object.keys(held.pageByCategory as object).length, CATEGORIES.length)
  })

  test('reset replaces the shared object rather than a local one', () => {
    recordStart(); recordCompletion('auth', 5)
    resetTelemetry()
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG,
      uploads: { count: 0, bytes: 0 } })
    assert.equal(s.activeProxied, 0)
    assert.equal(s.completions, 0)
  })
})


describe('the requirements added after revision 5', () => {
  const CG_FULL = {
    current: 248_061_952, max: 2_147_483_648, anon: 200_000_000,
    file: 16_105_472, peak: 489_000_000, eventsMax: 3, eventsOomKill: 1,
  }

  test('peak concurrency is reported, not just the instantaneous gauge', () => {
    // At ~7 requests a minute the gauge reads 0 almost always — it
    // would have shown 0 straight through the 1 December spike. The
    // peak is what says concurrency happened at all.
    recordStart(); recordStart(); recordStart()
    recordFinish(); recordFinish(); recordFinish()
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG_FULL,
      uploads: { count: 0, bytes: 0 } })
    assert.equal(s.activeProxied, 0, 'the gauge is back to zero')
    assert.equal(s.peakActiveProxied, 3, 'but the interval saw three at once')
  })

  test('the peak rolls down to what is still in flight, not to zero', () => {
    // A request open at the minute boundary is a real floor for the
    // next interval's peak.
    recordStart(); recordStart()
    recordFinish()
    rollInterval()
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG_FULL,
      uploads: { count: 0, bytes: 0 } })
    assert.equal(s.activeProxied, 1)
    assert.equal(s.peakActiveProxied, 1)
  })

  test('memory.peak and memory.events are read and reported', () => {
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG_FULL })
    assert.equal(s.cgroupPeak, 489_000_000)
    assert.equal(s.cgroupEventsMax, 3)
    assert.equal(s.cgroupEventsOomKill, 1)
  })

  test('the peak is also expressed as a percentage of the limit', () => {
    // So a reader can compare it against the live figure without doing
    // arithmetic, which is how the 91% reading was missed for a day.
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG_FULL })
    assert.equal(s.pctOfLimit, 11.6)
    assert.equal(s.pctOfLimitPeak, 22.8)
  })

  test('an absent memory.peak or memory.events reads as null', () => {
    // Not every kernel has memory.peak, and this host has neither — so
    // the degraded path is the normal one locally.
    const files: Record<string, string> = { '/cg/memory.current': '100\n', '/cg/memory.max': '200\n' }
    const cg = readCgroup(((pth: string) => {
      if (!(pth in files)) throw new Error('ENOENT')
      return files[pth]
    }) as never, '/cg')
    assert.equal(cg.peak, null)
    assert.equal(cg.eventsMax, null)
    assert.equal(cg.eventsOomKill, null)
    assert.equal(cg.current, 100)
  })

  test('memory.events is parsed by field, not by position', () => {
    // The real file carries low/high/max/oom/oom_kill/oom_group_kill
    // and "max" is a *count of times the limit was hit*, not the limit.
    // Reading it positionally would silently report the wrong number.
    const events = 'low 0\nhigh 4\nmax 7\noom 2\noom_kill 1\noom_group_kill 0\n'
    const cg = readCgroup(((pth: string) => {
      if (pth === '/cg/memory.events') return events
      throw new Error('ENOENT')
    }) as never, '/cg')
    assert.equal(cg.eventsMax, 7)
    assert.equal(cg.eventsOomKill, 1)
  })

  test('the sample still carries no string but the tag', () => {
    // Re-asserted after adding fields: the privacy guarantee is
    // structural, and new fields are where it would be lost.
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG_FULL })
    const strings: string[] = []
    const walk = (v: unknown): void => {
      if (typeof v === 'string') strings.push(v)
      else if (v && typeof v === 'object') Object.values(v).forEach(walk)
    }
    walk(s)
    assert.deepEqual(strings, [TELEMETRY_TAG])
  })
})

describe('a failing diagnostic cannot take the server down', () => {
  const EMITTER = 'lib/memoryTelemetryEmitter.ts'

  test('the whole sample-and-emit is wrapped', () => {
    // readCgroup guards its own reads, but process.memoryUsage(),
    // buildSample and JSON.stringify are outside that guard, and a
    // throw inside an interval callback has nowhere to go.
    const src = read(EMITTER)
    const i = src.indexOf('function tick(')
    const body = src.slice(i, src.indexOf('\n}', i))
    assert.match(body, /try \{/)
    assert.match(body, /\} catch \(err\) \{/)
    assert.match(body, /\} finally \{/)
  })

  test('it warns once per process, not once a minute', () => {
    assert.match(read(EMITTER), /if \(!warned\) \{/)
  })

  test('the counters still roll after a failed sample', () => {
    // Otherwise one bad sample would skew every line after it.
    const src = read(EMITTER)
    const i = src.indexOf('} finally {')
    assert.match(src.slice(i, i + 120), /rollInterval\(\)/)
  })

  test('a failure is not reported to Sentry', () => {
    // An instrument that cannot read memory is an operational
    // curiosity, not an application error — and sixty identical
    // events an hour would be worse than silence.
    //
    // Read comment-stripped: ban the use, not the word. The module
    // docstring mentions Sentry because this starts alongside it, and
    // an earlier version of this test failed on that sentence. Third
    // time in this investigation.
    const src = read(EMITTER)
      .replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
    assert.ok(!src.includes('Sentry'), 'the emitter reports to Sentry')
    assert.ok(!src.includes('captureException'))
  })
})

describe('page routes are counted too (Stage 3)', () => {
  const PROXY = 'proxy.ts'
  const stripped = (p: string) => read(p)
    .replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')

  test('an arrival is counted, and classified by first segment only', () => {
    recordPageRequest('/spaces/embody/pathways/free-monthly-challenges')
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.pageRequests, 1)
    assert.equal(s.pageByCategory.spaces, 1)
    // The slug, the Pathway and the depth are all gone.
    assert.equal(s.pageByCategory.other, 0)
  })

  test('a page pathname has a leading slash and the proxy path does not', () => {
    // `classify` was written for the path as the BFF proxy joins it —
    // no leading slash. Handing it a pathname unchanged would make
    // every page request `other`, which would look like working
    // instrumentation and measure nothing.
    recordPageRequest('/creator-studio/pathways')
    recordPageRequest('creator-studio/pathways')
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.pageByCategory.creator, 0, 'creator-studio is not creator')
    assert.equal(s.pageByCategory.other, 2, 'both spellings agree')
  })

  test('the root path is counted, not dropped', () => {
    // `/` is the page the whole false reproduction ran against, and it
    // is the one most likely to be hit by a crawler.
    recordPageRequest('/')
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.pageRequests, 1)
    assert.equal(s.pageByCategory.other, 1)
  })

  test('a disconnect is counted separately from an arrival', () => {
    recordPageRequest('/spaces/embody')
    recordPageDisconnect()
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.pageRequests, 1)
    assert.equal(s.pageDisconnects, 1)
  })

  test('nothing invents a page completion count', () => {
    // Middleware returns before the page renders. An approximation
    // named `completions` would be read as a measurement, which is the
    // same conflation that left the proxy timeout covering headers
    // only. `pageRequests - pageDisconnects` is the reader's estimate
    // to make, knowingly.
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.ok(!('pageCompletions' in s))
    // And no byte figure, because there is nothing to measure.
    assert.equal(typeof s.pageByCategory.spaces, 'number')
  })

  test('the page counters roll with the interval', () => {
    recordPageRequest('/spaces/embody')
    recordPageDisconnect()
    rollInterval()
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.equal(s.pageRequests, 0)
    assert.equal(s.pageDisconnects, 0)
    for (const c of CATEGORIES) assert.equal(s.pageByCategory[c], 0, c)
  })

  test('every category has a page slot, so a key cannot appear later', () => {
    // Bounded cardinality is the safety property. A slot created on
    // first use would mean the key set depends on traffic.
    const s = buildSample({ memoryUsage: USAGE, uptimeSec: 1, cgroup: CG })
    assert.deepEqual(Object.keys(s.pageByCategory).sort(), [...CATEGORIES].sort())
  })

  test('middleware observes the signal and never cancels with it', () => {
    // The whole point of putting this in `proxy.ts` is that it is
    // supported and passive. Using `request.signal` to abort anything
    // would make an instrument into behaviour.
    const src = stripped(PROXY)
    assert.match(src, /request\.signal\.addEventListener\('abort'/)
    assert.ok(!/\.abort\(/.test(src), 'middleware aborts something')
    assert.ok(!/AbortController/.test(src), 'middleware creates a controller')
  })

  test('the observation cannot throw into the routing path', () => {
    // Every visitor's navigation passes through this file. A missing
    // counter costs a diagnostic; a thrown error costs the page.
    const src = stripped(PROXY)
    const i = src.indexOf('function observe')
    assert.ok(i > 0, 'the observation is not isolated in its own function')
    const fn = src.slice(i, src.indexOf('\n}', i))
    assert.match(fn, /try \{/)
    assert.match(fn, /\} catch \{/)
  })

  test('it is counted before any routing decision is made', () => {
    // A redirect returns early. Counting after the decision would
    // silently miss every unauthenticated visitor sent to a login
    // door — exactly the traffic a crawler generates.
    const src = stripped(PROXY)
    assert.ok(
      src.indexOf('observe(request, pathname)') < src.indexOf('decide(pathname'),
      'the counter runs after the routing decision',
    )
  })

  test('middleware imports nothing that needs a filesystem', () => {
    // `readCgroup` takes `readFileSync` as a parameter rather than
    // importing it, which is what makes this module safe to pull into
    // middleware. If that ever changes, this breaks here rather than
    // at build time.
    const telemetry = read('lib/memoryTelemetry.ts')
    assert.ok(!/from 'node:/.test(telemetry), 'the telemetry module imports a node builtin')
    assert.ok(!/from 'node:/.test(read('lib/uploadConcurrency.ts')))
  })
})
