# Memory harness

Scripts for measuring fc-web's memory under adverse client behaviour,
built to investigate two OOM restarts — 18 November and 1 December 2026,
both on the 512 MiB plan, both with memory growing **outside the V8
heap**.

They are kept for the reason they are worth keeping: they refuted their
own first result. A harness that can only confirm is not an instrument,
and the controls here are the part that did the work.

## What it found

**The leak this harness was built to confirm is not there.** That is the
finding, and it reverses revisions 3 to 5 of the investigation.

The first reproduction ran 40 mid-stream disconnects against `/` and
watched fc-web go from 187 MiB to 4,947 MiB — external memory 4.9 MiB to
4,586 MiB, heap flat, killed by the OOM killer. Read as the Next 16.2.4
compression-stream leak that
[vercel/next.js#96173](https://github.com/vercel/next.js/pull/96173)
fixed, it matched the production signature well enough to become the
headline conclusion.

It was an artefact of this directory. The server under test was pointed
at `upstream.mjs`, which **streams forever by default**, and `/` fetches
the API during render — so every request buffered an unbounded response.
Nothing about Next was being measured.

The controls, all against the same build of Next 16.2.4:

| upstream | encoding | client | requests | RSS |
|---|---|---|---|---|
| streams forever | gzip | disconnects | 6 | 241 → **1,866** MiB, halted |
| streams forever | identity | disconnects | 6 | 247 → **1,865** MiB, halted |
| finite | gzip | disconnects | 150 | 238 → 380 MiB |
| finite | gzip | disconnects | +450 more | plateau 307–353 MiB |
| finite | gzip | reads it all | 150 | 353 → 393 MiB |
| finite | identity | disconnects | 150 | 393 → 405 MiB |
| nothing listening | gzip | disconnects | 150 | 234 → 283 MiB |

Two rows carry the argument. **Removing gzip changes nothing** against
the streaming upstream (1,865 against 1,866 MiB), so compression is not
the mechanism. And against a realistic upstream, 600 disconnects
*plateau* — RSS even falls between rounds — so there is no accumulation
to find.

The PR's own account agrees: #96173 retains **~256 KiB per unclosed
stream**, three orders of magnitude below what was reported. At that
rate it would take roughly two thousand disconnects to cost fc-web
512 MiB.

### Whether our Next contains the fix

Verified by grepping the published tarballs for `releaseCompressionStream`,
not inferred from version numbers or dates:

| release | date | fix present |
|---|---|---|
| **16.2.4** (installed) | Apr 2026 | no |
| 16.2.12 (last 16.2.x) | 25 Jul 2026 | no |
| **16.3.0** | 3 Aug 2026 | **yes** — first stable release with it |
| 16.4.6 (latest) | 9 Nov 2026 | yes |

So we do run a release without the fix. It is simply not the cause of
the two production OOMs, and upgrading would not have prevented them.

### What remains real

Two things, neither of them the production cause:

1. **An unbounded render-time fetch.** `/` awaits the API during render
   with no bound on the response size. Against fc-api that is finite and
   harmless; against a hung or runaway upstream it is ~270 MiB per
   in-flight render. `--scenario unbounded-fetch` is kept to exercise it.
2. **Our proxy was exonerated, and that still holds** — 76 of 76
   disconnects released the upstream. Next cancels the Response body it
   is handed and that propagates into undici without our
   `AbortController`. See `cancel-probe.mjs`.

**The production cause of 18 November and 1 December is open again.**
Keeping these scripts is how the next hypothesis gets tested against a
control instead of on its own.

## Running it

Nothing here starts a server. That is deliberate: the harness provokes
OOM conditions, and booting a server should not be a side effect of a
single command.

`run.mjs` starts the stub upstream itself, in the mode the scenario
needs. Point the server at that port before starting it — **never at a
real fc-api**:

```bash
cd frontend
npm run build
API_INTERNAL_URL=http://127.0.0.1:4619 npx next start -p 4620

# in another shell
node scripts/memory-harness/run.mjs --port 4620 --requests 150
```

Read the memory numbers from **fc-web's own telemetry lines** (`F5`,
`src/lib/memoryTelemetry.ts`), not from RSS alone. RSS cannot separate an
external-memory leak from a heap one, and that separation is the entire
finding. Note that `arrayBuffers` is a subset of `external` — adding
them together double-counts.

### Scenarios

| `--scenario` | upstream | What it is for |
|---|---|---|
| `page-disconnect` | finite | gzip + mid-stream disconnect — the realistic test |
| `page-complete` | finite | read to completion — shows completion does not leak |
| `page-nogzip` | finite | `identity` encoding — removes compression from the picture |
| `api-disconnect` | streams | mid-stream disconnect on a proxied `/api/*` route |
| `unbounded-fetch` | streams | the artefact, kept deliberately — see above |

**The finite upstream is the default everywhere.** `run.mjs` with no
`--scenario` runs `page-disconnect` against it, and `upstream.mjs` run
directly is finite too — `MODE=stream` has to be asked for by name, and
an unrecognised value stays finite so a typo cannot select it. The
default used to be the other way round, and that is precisely how the
retracted finding happened: the streaming stub was reached by doing
nothing in particular. Dangerous behaviour should have to be named.

The two streaming scenarios **narrow the general caps**, and a flag can
lower them further but never raise them:

| `--scenario` | requests | concurrency | RSS ceiling |
|---|---|---|---|
| `unbounded-fetch` | 12 | 1 | 1,024 MiB |
| `api-disconnect` | 200 | 8 | 1,024 MiB |
| everything else | 2,000 | 32 | 1,536 MiB |

`unbounded-fetch` costs ~270 MiB per request, so at the general caps it
would be 2,000 requests against a 1,536 MiB ceiling — a run that can
only ever end by halting. Twelve requests show the shape, which is all
the scenario is for. The run prints the caps that applied, so a
narrowed run is never a surprise.

A result from `unbounded-fetch` says nothing about Next; a result from
`page-disconnect` alone says nothing either, until `page-nogzip` and
`page-complete` have been run beside it.

### Flags

| Flag | Default | Hard ceiling |
|---|---|---|
| `--port` | — (required) | — |
| `--requests` | 40 | 2,000 |
| `--concurrency` | 1 | 32 |
| `--seconds` | 180 | 600 |
| `--max-rss-mib` | 1,536 | 1,536 |
| `--upstream-port` | `port - 1` | — |

`--upstream-port` must match the `API_INTERNAL_URL` the server was
started with, or the page's render-time fetch fails and every scenario
reads flat for the wrong reason.

A flag may lower a ceiling, never raise it. `clamp()` in `guard.mjs`
rejects a non-numeric or out-of-range value rather than falling back to
a default silently — a typo that quietly became "unlimited" is exactly
the failure this guards against.

## Safeguards

Each of these exists because of something that actually went wrong
during the investigation.

**Loopback only.** `assertLocalTarget()` parses the target as a URL and
requires `http:` on `127.0.0.1`, `localhost` or `[::1]`. It is an
allowlist of exact hostnames, not a substring match, so
`http://127.0.0.1.freshcollective.au` is refused — a hostname that
*contains* a loopback address resolves to whatever its owner points it
at. `run.mjs` calls it before doing anything else, and `dc.mjs` /
`dcpage.mjs` take a port with no host argument at all, so there is
nothing to get wrong. **There is no way to aim any of this at a Fresh
Collective domain or at a Render service.**

**A memory stopping threshold, not a timer.** `MemoryGuard.check()` runs
before every batch and halts the run if the target's RSS reaches the
ceiling or if host available memory drops below 1 GiB. It is checked per
batch rather than polled on an interval because at the measured
~114 MiB per request a one-second poll is already hundreds of megabytes
too late. This is what lets the leak be *measured* without exhausting
the host — the first manual run killed the machine's responsiveness and
left it ambiguous whether the kernel or my own shell had ended the
server.

**Execution timeout.** `Deadline` caps the run, and each request script
has its own socket timeout, so a hung connection cannot stall the burst
indefinitely.

**Cleanup.** `onCleanup`/`drainCleanups` close sockets and kill spawned
children on normal exit and on every signal. Earlier runs left
`next-server` processes holding ports and log file descriptors, which
made two measurements unreadable before anyone noticed.

**No credentials, no real data.** `upstream.mjs` serves the letter `a`
forever. Nothing here reads an `.env`, authenticates, or touches member
or creator content. The page scenarios fetch `/`, which is public.

**Out of the ordinary test run.** These live in `scripts/`, outside
`src/`, so `npm test`'s `src/**/*.test.ts` glob never collects them and
no production bundle can import them. They are plain `.mjs` with no
dependency beyond Node's standard library, so they are not a runtime
dependency of anything.

## Files

| File | Role |
|---|---|
| `run.mjs` | Orchestrator — validates the target, drives the burst, enforces the limits, reports |
| `guard.mjs` | Every safeguard: allowlist, limits, memory guard, deadline, cleanup |
| `dcpage.mjs` | One mid-stream disconnect on a page route |
| `dc.mjs` | One mid-stream disconnect on a proxied `/api/*` route |
| `upstream.mjs` | Stub fc-api. Answers small JSON by default; `MODE=stream` streams forever and reports `aborted`/`closedEarly` |
| `cancel-probe.mjs` | Isolated check of whether `cancel()`/`abort()` release an undici upstream |

`cancel-probe.mjs` needs no server — it is self-contained, and it is the
script that refuted the proxy hypothesis:

```
cancel releases   ok
abort releases    ok
dropped does not  the leak shape
```

## Context

Full investigation: artifact `717d3543-3fed-4c7d-88c8-3803217cb04e`.
Revisions 3 to 5 name the compression leak as the cause; the tables
above supersede that. Related in-repo: `src/lib/memoryTelemetry.ts` and
`src/lib/memoryTelemetryEmitter.ts` (the production counters),
`src/app/api/[...path]/route.ts` (the proxy under test).
