"""What the database connection pool is doing, and who is holding it.

FC-API-12 (1 Jan 2027, recurrence). When the pool exhausted, the only
evidence was the exception raised by whichever request happened to be
waiting — ``get_optional_user`` querying a ``User`` row. That frame is
the *victim*: it is simply the first query on the media read path, so
it is where the wait expires. Nothing recorded what was actually
holding the fifteen connections, how long they had been held, or how
close to saturated the pool had been in the minutes before. This
module is the answer to "what was holding connections", asked in
advance rather than reconstructed afterwards.

What it records, and what each is for
-------------------------------------
``checkedout`` / ``overflow`` / peak
    The counters behind the error string itself — "QueuePool limit of
    size 5 overflow 10 reached". Read straight off the pool, which
    keeps them in memory.

wait — how long an acquisition queued before it got a connection
    The leading indicator. Hold duration tells you a request was slow;
    wait time tells you *other* requests were made slow by it. This is
    the number that should fall when Phase 2 and Phase 4 land, and it
    is measured rather than inferred so the effect is provable.

hold — how long a connection stayed checked out
    Attributed to a label (below), because "a connection was held for
    eleven seconds" is not actionable and "``GET /api/uploads`` held a
    connection for eleven seconds" is.

label — request path or background job name
    A ``ContextVar`` set once per HTTP request by middleware and once
    per tick by each background loop. The three in-process loops share
    this pool with every HTTP request, so telling a slow endpoint from
    a slow sweeper matters and is otherwise guesswork.

Deliberately cheap
------------------
Everything here is in-memory arithmetic on counters the pool already
maintains. **Nothing in this module opens a database connection** —
which would be a self-defeating way to measure connection pressure.
There is no query, no table and no write.

Deliberately quiet
------------------
Logging on every checkout would produce tens of thousands of lines an
hour and bury the signal. Instead:

* a checkout that *waited* past :data:`WAIT_WARN_SECONDS` logs once;
* a connection *held* past :data:`HOLD_WARN_SECONDS` logs once, on
  checkin, with its label;
* saturation logs at most once per :data:`SATURATION_LOG_INTERVAL`
  seconds, however often it is reached;
* a pool timeout always logs, with the full snapshot — it is rare by
  construction and is the event this module exists for.

Sampling rather than summing
----------------------------
Hold and wait are kept as a running count, total and maximum rather
than a list of observations. A list would grow without bound in a
long-lived process, and the three numbers answer every question that
matters here without retaining anything per-request.

What it does not do
-------------------
It does not change pool size, overflow or timeout, and it cannot: it
only reads. It does not force a connection to be acquired — notably,
it does not make ``get_db`` resolve a connection eagerly, which would
turn every request that never queries into one that does and make the
exhaustion worse while measuring it.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator

from sqlalchemy.pool import QueuePool

logger = logging.getLogger(__name__)


#: A checkout that queued longer than this is reported. Well under the
#: 30-second pool timeout so pressure is visible long before refusal.
WAIT_WARN_SECONDS = 1.0

#: A connection held longer than this is reported with its label. The
#: media read path and the notification loop are both expected to sit
#: above this today; that is the point.
HOLD_WARN_SECONDS = 5.0

#: Saturation (no spare capacity) is logged at most this often.
SATURATION_LOG_INTERVAL = 60.0

#: Key under which the checkout timestamp and label are stashed on the
#: pool entry's own ``.info`` dict — SQLAlchemy's documented
#: per-connection scratch space, cleared when the connection is
#: returned. Namespaced so it cannot collide with anything else.
_INFO_KEY = "_fc_pool_telemetry"

#: The current request path or background job name. ``None`` until
#: something sets it — a connection taken outside any labelled scope
#: reports ``unlabelled`` rather than guessing.
_context: ContextVar[str | None] = ContextVar("fc_pool_context", default=None)


@dataclass
class _Counters:
    """Running totals. Mutated under :attr:`lock`.

    Count/total/max rather than a list of samples: a long-lived web
    process would otherwise accumulate one entry per checkout forever.
    """

    peak_checkedout: int = 0
    peak_overflow: int = 0
    saturation_events: int = 0
    timeouts: int = 0

    wait_count: int = 0
    wait_total: float = 0.0
    wait_max: float = 0.0
    wait_over_warn: int = 0

    hold_count: int = 0
    hold_total: float = 0.0
    hold_max: float = 0.0
    hold_over_warn: int = 0

    #: Label of the single longest hold observed, so the worst offender
    #: is named rather than merely counted.
    hold_max_label: str | None = None

    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _last_saturation_log: float = 0.0


_counters = _Counters()


# ---------------------------------------------------------------------------
# Labelling
# ---------------------------------------------------------------------------


def set_pool_context(label: str | None) -> Any:
    """Label whatever takes connections next on this task/thread.

    Returns the ``ContextVar`` token so a caller can restore the
    previous value; middleware does not bother, because each request
    runs in its own context.
    """
    return _context.set(label)


def current_pool_context() -> str:
    return _context.get() or "unlabelled"


@contextmanager
def pool_context(label: str) -> Iterator[None]:
    """Label a block — used by the in-process background loops so their
    connection use is distinguishable from HTTP traffic."""
    token = _context.set(label)
    try:
        yield
    finally:
        _context.reset(token)


# ---------------------------------------------------------------------------
# The pool
# ---------------------------------------------------------------------------


class InstrumentedQueuePool(QueuePool):
    """``QueuePool`` that times how long an acquisition waited.

    SQLAlchemy's public pool events all fire *after* a connection has
    been handed over, so none of them can say how long the caller
    queued for it — and that is the number this incident most needed.
    ``_do_get`` is the conventional override point for a pool subclass
    and is reached through the documented ``poolclass=`` parameter.

    Failure here must never cost a request its connection, so the
    timing is arranged so that the only code outside the ``try`` is
    ``super()._do_get()`` itself: if the measurement raises, the
    connection is already returned.
    """

    def _do_get(self):  # type: ignore[override]
        started = time.monotonic()
        entry = super()._do_get()
        try:
            waited = time.monotonic() - started
            _record_wait(waited)
            info = getattr(entry, "info", None)
            if info is not None:
                info[_INFO_KEY] = (time.monotonic(), current_pool_context())
        except Exception:  # pragma: no cover — telemetry must not break acquisition
            logger.debug("pool telemetry: wait accounting failed", exc_info=True)
        return entry


def _record_wait(waited: float) -> None:
    with _counters.lock:
        _counters.wait_count += 1
        _counters.wait_total += waited
        if waited > _counters.wait_max:
            _counters.wait_max = waited
        if waited >= WAIT_WARN_SECONDS:
            _counters.wait_over_warn += 1
            over = True
        else:
            over = False
    if over:
        logger.warning(
            "db pool: waited %.2fs for a connection (context=%s)",
            waited, current_pool_context(),
        )


# ---------------------------------------------------------------------------
# Checkout / checkin accounting
# ---------------------------------------------------------------------------


def _on_checkout(dbapi_conn: Any, connection_record: Any, connection_proxy: Any) -> None:
    """Peak tracking and saturation detection.

    The checkout timestamp itself is stamped in ``_do_get`` rather than
    here, because only ``_do_get`` knows the wait that preceded it. This
    listener re-stamps only if that did not happen — which is the case
    for a pool class other than :class:`InstrumentedQueuePool`, so the
    hold half of this module keeps working either way.
    """
    try:
        pool = connection_proxy._pool if connection_proxy is not None else None
        if pool is None:
            return
        info = getattr(connection_record, "info", None)
        if info is not None and _INFO_KEY not in info:
            info[_INFO_KEY] = (time.monotonic(), current_pool_context())
        _note_levels(pool)
    except Exception:  # pragma: no cover — telemetry must not break checkout
        logger.debug("pool telemetry: checkout accounting failed", exc_info=True)


def _overflow_in_use(pool: Any) -> int:
    """Overflow connections actually in use, never negative.

    SQLAlchemy's ``overflow()`` counts *from* ``-pool_size``, so it
    reads ``-5`` on an idle pool of five. That is correct internally and
    actively misleading in an incident log, where "overflow=-5" invites
    the reader to wonder what a negative connection is. Clamped to the
    question a human is actually asking: how many beyond the base pool
    are out right now.
    """
    try:
        return max(0, pool.overflow())
    except Exception:  # pragma: no cover — never let a read raise
        return 0


def _note_levels(pool: Any) -> None:
    checked_out = pool.checkedout()
    overflow = _overflow_in_use(pool)
    capacity = pool.size() + pool._max_overflow
    saturated = checked_out >= capacity > 0

    should_log = False
    with _counters.lock:
        if checked_out > _counters.peak_checkedout:
            _counters.peak_checkedout = checked_out
        if overflow > _counters.peak_overflow:
            _counters.peak_overflow = overflow
        if saturated:
            _counters.saturation_events += 1
            now = time.monotonic()
            if now - _counters._last_saturation_log >= SATURATION_LOG_INTERVAL:
                _counters._last_saturation_log = now
                should_log = True
    if should_log:
        logger.warning(
            "db pool saturated: %s/%s checked out (overflow=%s) context=%s",
            checked_out, capacity, overflow, current_pool_context(),
        )


def _on_checkin(dbapi_conn: Any, connection_record: Any) -> None:
    """Hold duration, attributed to whoever checked the connection out.

    The ``try`` here is load-bearing rather than defensive habit.
    **SQLAlchemy does not swallow a checkin listener's exception**, and
    ``pool._return_conn()`` runs *after* ``dispatch.checkin`` — so a
    listener that raises stops the connection going back to the pool
    at all. Unguarded, this function would cause the exact exhaustion
    it exists to measure, one connection per checkin. Pinned by a test
    that demonstrates the hazard with an unguarded listener and then
    the guarantee with this one.
    """
    try:
        info = getattr(connection_record, "info", None)
        if info is None:
            return
        stamped = info.pop(_INFO_KEY, None)
        if not stamped:
            return
        started, label = stamped
        held = time.monotonic() - started
        over = False
        with _counters.lock:
            _counters.hold_count += 1
            _counters.hold_total += held
            if held > _counters.hold_max:
                _counters.hold_max = held
                _counters.hold_max_label = label
            if held >= HOLD_WARN_SECONDS:
                _counters.hold_over_warn += 1
                over = True
        if over:
            logger.warning(
                "db pool: connection held %.2fs by %s", held, label,
            )
    except Exception:  # pragma: no cover — telemetry must not break checkin
        logger.debug("pool telemetry: checkin accounting failed", exc_info=True)


def install(engine: Any) -> None:
    """Attach the listeners to ``engine``. Idempotent."""
    from sqlalchemy import event

    if getattr(engine, "_fc_pool_telemetry_installed", False):
        return
    event.listen(engine, "checkout", _on_checkout)
    event.listen(engine, "checkin", _on_checkin)
    try:
        engine._fc_pool_telemetry_installed = True
    except Exception:  # pragma: no cover — engine without attribute support
        pass


# ---------------------------------------------------------------------------
# Reading it back
# ---------------------------------------------------------------------------


def pool_snapshot(engine: Any | None = None) -> dict[str, Any]:
    """Current pool state and running totals.

    **Opens no connection.** Every figure is either an in-memory pool
    counter or one of our own running totals, so this is safe to call
    from an exception handler while the pool is exhausted — which is
    exactly when it is most wanted.

    Carries no identifiers: no user, no email, no path parameters, no
    connection string. The label is a route *template* or a job name.
    """
    if engine is None:
        from app.core.database import engine as default_engine
        engine = default_engine

    out: dict[str, Any] = {}
    try:
        pool = engine.pool
        size = pool.size()
        max_overflow = pool._max_overflow
        out.update(
            pool_size=size,
            max_overflow=max_overflow,
            capacity=size + max_overflow,
            checked_out=pool.checkedout(),
            overflow=_overflow_in_use(pool),
            checked_in=pool.checkedin(),
        )
    except Exception:  # pragma: no cover — never let a snapshot raise
        out["pool_error"] = "unavailable"

    with _counters.lock:
        c = _counters
        out.update(
            peak_checked_out=c.peak_checkedout,
            peak_overflow=c.peak_overflow,
            saturation_events=c.saturation_events,
            timeouts=c.timeouts,
            wait_count=c.wait_count,
            wait_avg=round(c.wait_total / c.wait_count, 4) if c.wait_count else 0.0,
            wait_max=round(c.wait_max, 4),
            wait_over_warn=c.wait_over_warn,
            hold_count=c.hold_count,
            hold_avg=round(c.hold_total / c.hold_count, 4) if c.hold_count else 0.0,
            hold_max=round(c.hold_max, 4),
            hold_max_label=c.hold_max_label,
            hold_over_warn=c.hold_over_warn,
        )
    return out


def _attach_sentry_context(snap: dict[str, Any]) -> None:
    """Put the pool figures on the Sentry event the log line produces.

    Sentry's logging integration turns the ``logger.error`` below into
    an event, grouped on the format string — so a recurring exhaustion
    is one issue with a rising count rather than a stream of
    near-duplicates. The message alone, though, carries only the few
    numbers that fit in a sentence. This attaches the whole snapshot as
    structured context so peak, wait and hold are readable in Sentry
    without parsing prose out of the Render log.

    Counts only, matching ``capture_job_summary``'s rule: the label is
    deliberately left out, because it is in the Render log and Sentry
    context is for the aggregate a person needs in order to decide to
    go and look.

    Never raises. Reporting failure must not change the response.
    """
    try:
        import sentry_sdk

        if not sentry_sdk.get_client().is_active():
            return
        numeric = {
            k: v for k, v in snap.items() if isinstance(v, (int, float))
        }
        sentry_sdk.get_current_scope().set_context("db_pool", numeric)
    except Exception:  # pragma: no cover — reporting is never load-bearing
        logger.debug("pool telemetry: Sentry context failed", exc_info=True)


def record_pool_timeout(
    engine: Any | None = None, *, what: str | None = None,
    exc: BaseException | None = None,
) -> dict[str, Any]:
    """Note a pool timeout, report it once, and return the snapshot.

    The snapshot is taken at the moment of refusal, which is the one
    moment the pool's own counters describe the incident rather than
    its aftermath.

    **One report per timeout, emitted here.** Callers get the snapshot
    back to attach to a response, but must not log it again: timeouts
    arrive in bursts, and two lines per event halves the readability of
    precisely the minutes that matter. ``what`` is the caller's
    description of the refused work, folded into this one line.

    ``exc`` preserves the traceback. This matters more than it looks:
    handling the exception stops Sentry's FastAPI integration reporting
    it, and the traceback is what named ``get_optional_user:97`` in the
    original incident. That frame is the victim rather than the cause,
    but it still identifies which dependency was refused — so the
    traceback is passed through deliberately rather than traded away
    for a tidier response.
    """
    with _counters.lock:
        _counters.timeouts += 1
    snap = pool_snapshot(engine)
    _attach_sentry_context(snap)
    logger.error(
        "db pool timeout%s: %s/%s checked out, overflow=%s, context=%s, "
        "peak=%s, longest hold %.2fs by %s",
        f" serving {what}" if what else "",
        snap.get("checked_out"), snap.get("capacity"), snap.get("overflow"),
        current_pool_context(), snap.get("peak_checked_out"),
        snap.get("hold_max") or 0.0, snap.get("hold_max_label"),
        exc_info=exc,
    )
    return snap


def reset_for_tests() -> None:
    """Clear the running totals. Tests only — there is no production
    caller, and a reset in production would discard the evidence."""
    global _counters
    _counters = _Counters()


__all__ = [
    "HOLD_WARN_SECONDS",
    "InstrumentedQueuePool",
    "SATURATION_LOG_INTERVAL",
    "WAIT_WARN_SECONDS",
    "current_pool_context",
    "install",
    "pool_context",
    "pool_snapshot",
    "record_pool_timeout",
    "reset_for_tests",
    "set_pool_context",
]
