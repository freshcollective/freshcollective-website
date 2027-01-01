"""FC-API-12 Phase 1 — the pool can now say what is holding it.

The recurrence was diagnosable only by reading code, because nothing
recorded pool state. These tests pin the instrumentation that closes
that gap, and they pin it *behaviourally*: each one drives a real
engine with a deliberately tiny pool and reads back what the telemetry
observed, rather than asserting that a function was called.

Two properties matter more than the numbers:

* **It must not open a connection.** A measurement that consumes the
  resource it measures is worse than no measurement. ``pool_snapshot``
  is asserted to be callable against a fully exhausted pool.
* **It must never break acquisition.** Telemetry failure has to be
  invisible to the request that triggered it.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_pool_telemetry.py
"""

from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import TimeoutError as SQLATimeoutError

from app.core import pool_telemetry as pt


@pytest.fixture(autouse=True)
def _clean_counters():
    pt.reset_for_tests()
    yield
    pt.reset_for_tests()


@pytest.fixture
def tiny_engine(db):
    """A real engine with a one-connection pool and a short timeout.

    Deliberately a *real* database — the counters under test are the
    ones SQLAlchemy maintains against live connections, and a mock pool
    would only prove the test's own arithmetic. The URL comes from the
    configured test database, so this needs no credentials of its own.

    ``pool_timeout`` is 1 second rather than production's 30 so an
    exhaustion test takes a second instead of half a minute. The
    *timeout value* is not what is under test; the reporting is.
    """
    from app.core.config import settings

    eng = create_engine(
        settings.database_url,
        poolclass=pt.InstrumentedQueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=1,
    )
    pt.install(eng)
    try:
        yield eng
    finally:
        eng.dispose()


# ---------------------------------------------------------------------------
# It measures the thing it claims to measure
# ---------------------------------------------------------------------------


class TestItRecordsWhatHappened:
    def test_a_checkout_is_counted_and_its_hold_measured(self, tiny_engine):
        with tiny_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            time.sleep(0.05)
        snap = pt.pool_snapshot(tiny_engine)
        assert snap["hold_count"] >= 1
        assert snap["hold_max"] >= 0.05
        assert snap["wait_count"] >= 1

    def test_peak_checked_out_survives_the_connection_being_returned(
        self, tiny_engine,
    ):
        """Peak is the figure the error message quotes, so it must not
        reset to zero the moment pressure eases."""
        with tiny_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        assert pt.pool_snapshot(tiny_engine)["checked_out"] == 0
        assert pt.pool_snapshot(tiny_engine)["peak_checked_out"] >= 1

    def test_a_waiting_acquisition_has_its_wait_measured(self, tiny_engine):
        """The leading indicator. Public pool events all fire after a
        connection is handed over, which is why this needed a pool
        subclass at all — so it is worth proving it works."""
        holder_ready = threading.Event()
        release = threading.Event()

        def hold():
            with tiny_engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                holder_ready.set()
                release.wait(timeout=5)

        t = threading.Thread(target=hold, daemon=True)
        t.start()
        assert holder_ready.wait(timeout=5)
        try:
            pt.reset_for_tests()  # ignore the holder's own checkout
            def waiter():
                with tiny_engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
            w = threading.Thread(target=waiter, daemon=True)
            w.start()
            time.sleep(0.4)          # let it queue
            release.set()
            w.join(timeout=5)
        finally:
            release.set()
            t.join(timeout=5)

        assert pt.pool_snapshot(tiny_engine)["wait_max"] >= 0.3


# ---------------------------------------------------------------------------
# The exhaustion path — the incident itself
# ---------------------------------------------------------------------------


class TestExhaustionIsReportable:
    def test_snapshot_works_while_the_pool_is_fully_exhausted(
        self, tiny_engine,
    ):
        """The property the whole module rests on.

        ``pool_snapshot`` is called from the timeout handler, when by
        definition there is no connection to be had. If it needed one
        it would deadlock or raise exactly when it is most needed.
        """
        with tiny_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            snap = pt.pool_snapshot(tiny_engine)   # pool is saturated here
            assert snap["checked_out"] == 1
            assert snap["capacity"] == 1
            assert "pool_error" not in snap

    def test_a_timeout_is_counted_and_reported(self, tiny_engine, caplog):
        with tiny_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            with pytest.raises(SQLATimeoutError):
                with tiny_engine.connect() as second:
                    second.execute(text("SELECT 1"))
            snap = pt.record_pool_timeout(tiny_engine)
        assert snap["timeouts"] == 1
        assert snap["checked_out"] >= 1

    def test_saturation_is_noticed(self, tiny_engine):
        with tiny_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        assert pt.pool_snapshot(tiny_engine)["saturation_events"] >= 1

    def test_overflow_is_never_reported_as_negative(self, tiny_engine):
        """SQLAlchemy counts overflow from ``-pool_size``, so an idle
        pool of five reads ``-5``. Correct internally, actively
        confusing in an incident log — "overflow=-5" invites the reader
        to wonder what a negative connection is."""
        assert pt.pool_snapshot(tiny_engine)["overflow"] == 0
        from app.core.database import engine

        assert pt.pool_snapshot(engine)["overflow"] >= 0


class TestTheTimeoutHandler:
    """A pool timeout used to surface as an unhandled 500 attributed to
    whichever query asked first — which is how this incident came to be
    filed against ``get_optional_user``, a frame that holds nothing."""

    def _app_with_failing_dependency(self):
        from fastapi import Depends
        from fastapi.testclient import TestClient

        import app.main as m

        def _timeout():
            raise SQLATimeoutError(
                "QueuePool limit of size 5 overflow 10 reached", None, None,
            )

        route = "/__test_pool_timeout_probe"
        if not any(getattr(r, "path", None) == route for r in m.app.routes):
            @m.app.get(route)
            def _probe(_=Depends(_timeout)):  # pragma: no cover
                return {"ok": True}

        return TestClient(m.app, raise_server_exceptions=False), route

    def test_a_pool_timeout_answers_503_not_500(self):
        """503 with ``Retry-After``: the request was valid and would have
        succeeded moments earlier or later. 500 would report a defect
        that is not there and tell the client nothing useful."""
        client, route = self._app_with_failing_dependency()
        res = client.get(route)
        assert res.status_code == 503
        assert res.headers.get("retry-after") == "5"
        assert "capacity" in res.json()["detail"]

    def test_the_timeout_is_counted(self):
        client, route = self._app_with_failing_dependency()
        before = pt.pool_snapshot()["timeouts"]
        client.get(route)
        assert pt.pool_snapshot()["timeouts"] == before + 1

    def test_the_request_is_labelled_in_the_report(self):
        """The whole point of the handler: the log says which surface
        was refused, not merely that something was.

        Asserted against the logger object rather than ``caplog``,
        because alembic's ``fileConfig`` disables every ``app.*`` logger
        under pytest — a ``caplog`` assertion here does not fail, it
        passes vacuously, which is worse.
        """
        from unittest.mock import patch

        client, route = self._app_with_failing_dependency()
        with patch.object(pt, "logger") as log:
            client.get(route)

        assert log.error.called
        rendered = " ".join(str(a) for a in log.error.call_args.args)
        assert "__test_pool_timeout_probe" in rendered
        assert "GET" in rendered

    def test_the_handler_is_specific_to_pool_acquisition(self):
        """``sqlalchemy.exc.TimeoutError`` means one thing — "a
        connection pool timed out on getting a connection" — and is
        **not** a subclass of the builtin ``TimeoutError``, which since
        Python 3.11 is also ``asyncio.TimeoutError``.

        Pinned rather than reasoned about: if a future SQLAlchemy
        reparented it under the builtin, this handler would silently
        start converting every unrelated network timeout — Stripe, R2,
        Resend — into a 503 claiming the database was at capacity.
        """
        assert not issubclass(SQLATimeoutError, TimeoutError)
        assert SQLATimeoutError.__mro__[1].__name__ == "SQLAlchemyError"

    def test_an_unrelated_timeout_is_not_caught_by_the_handler(self):
        """The other half of the same guarantee, from the outside."""
        from fastapi import Depends
        from fastapi.testclient import TestClient

        import app.main as m

        def _unrelated():
            raise TimeoutError("an R2 read timed out")

        route = "/__test_unrelated_timeout_probe"
        if not any(getattr(r, "path", None) == route for r in m.app.routes):
            @m.app.get(route)
            def _probe(_=Depends(_unrelated)):  # pragma: no cover
                return {"ok": True}

        client = TestClient(m.app, raise_server_exceptions=False)
        before = pt.pool_snapshot()["timeouts"]
        res = client.get(route)
        assert res.status_code == 500          # not converted to 503
        assert pt.pool_snapshot()["timeouts"] == before

    def test_the_traceback_is_preserved_for_sentry(self):
        """Handling the exception stops Sentry's FastAPI integration
        reporting it, so the traceback has to be passed through
        deliberately — it is what named the refused dependency in the
        original incident."""
        from unittest.mock import patch

        client, route = self._app_with_failing_dependency()
        with patch.object(pt, "logger") as log:
            client.get(route)

        assert log.error.call_args.kwargs.get("exc_info") is not None

    def test_the_pool_figures_are_attached_as_sentry_context(self):
        """The log message carries only the numbers that fit in a
        sentence; peak, wait and hold should be readable in Sentry
        without parsing prose out of the Render log."""
        from unittest.mock import MagicMock, patch

        client, route = self._app_with_failing_dependency()
        scope = MagicMock()
        fake = MagicMock()
        fake.get_client.return_value.is_active.return_value = True
        fake.get_current_scope.return_value = scope
        with patch.dict("sys.modules", {"sentry_sdk": fake}):
            client.get(route)

        scope.set_context.assert_called_once()
        name, payload = scope.set_context.call_args.args
        assert name == "db_pool"
        assert payload["capacity"] == 15
        # Counts only — the label belongs in the Render log, matching
        # ``capture_job_summary``'s rule.
        assert all(isinstance(v, (int, float)) for v in payload.values())
        assert "hold_max_label" not in payload

    def test_sentry_reporting_failure_does_not_change_the_response(self):
        from unittest.mock import MagicMock, patch

        client, route = self._app_with_failing_dependency()
        fake = MagicMock()
        fake.get_client.side_effect = RuntimeError("sentry is broken")
        with patch.dict("sys.modules", {"sentry_sdk": fake}):
            res = client.get(route)
        assert res.status_code == 503

    def test_retry_after_is_sent_on_safe_methods_only(self):
        """A pool timeout usually means nothing happened — but a handler
        that releases and re-acquires mid-request can commit, return its
        connection, and then be refused the second one. Retrying such a
        POST would redo committed work."""
        from fastapi import Depends
        from fastapi.testclient import TestClient

        import app.main as m

        def _timeout():
            raise SQLATimeoutError("QueuePool limit reached", None, None)

        route = "/__test_pool_timeout_methods"
        if not any(getattr(r, "path", None) == route for r in m.app.routes):
            @m.app.get(route)
            def _g(_=Depends(_timeout)):  # pragma: no cover
                return {}

            @m.app.post(route)
            def _p(_=Depends(_timeout)):  # pragma: no cover
                return {}

        client = TestClient(m.app, raise_server_exceptions=False)
        get_res = client.get(route)
        post_res = client.post(route)

        assert get_res.status_code == 503
        assert get_res.headers.get("retry-after") == "5"
        assert post_res.status_code == 503
        assert post_res.headers.get("retry-after") is None

    def test_a_timeout_logs_exactly_one_line(self):
        """Timeouts arrive in bursts. Two lines per event would halve the
        readability of precisely the minutes that matter, so the handler
        deliberately does not log a second time."""
        from unittest.mock import patch

        client, route = self._app_with_failing_dependency()
        with patch.object(pt, "logger") as log:
            client.get(route)

        assert log.error.call_count == 1


# ---------------------------------------------------------------------------
# Attribution — "what was holding connections"
# ---------------------------------------------------------------------------


class TestAttribution:
    def test_a_hold_is_attributed_to_its_label(self, tiny_engine):
        with pt.pool_context("job:test_publisher"):
            with tiny_engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                time.sleep(0.02)
        assert pt.pool_snapshot(tiny_engine)["hold_max_label"] == "job:test_publisher"

    def test_an_unlabelled_hold_says_so_rather_than_guessing(self, tiny_engine):
        with tiny_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        assert pt.pool_snapshot(tiny_engine)["hold_max_label"] == "unlabelled"

    def test_the_label_is_restored_after_the_block(self):
        assert pt.current_pool_context() == "unlabelled"
        with pt.pool_context("job:a"):
            assert pt.current_pool_context() == "job:a"
            with pt.pool_context("job:b"):
                assert pt.current_pool_context() == "job:b"
            assert pt.current_pool_context() == "job:a"
        assert pt.current_pool_context() == "unlabelled"

    def test_the_label_propagates_into_a_worker_thread(self):
        """The three background loops dispatch through
        ``asyncio.to_thread``, which copies the context. If that did not
        hold, every job's connections would report ``unlabelled`` and
        the attribution would be worthless for the exact callers it was
        built for."""
        import asyncio

        seen: list[str] = []

        async def go():
            with pt.pool_context("job:propagation"):
                await asyncio.to_thread(lambda: seen.append(pt.current_pool_context()))

        asyncio.run(go())
        assert seen == ["job:propagation"]


# ---------------------------------------------------------------------------
# It must never become the problem
# ---------------------------------------------------------------------------


class TestItNeverBreaksTheRequest:
    def test_a_failing_recorder_does_not_fail_the_acquisition(
        self, tiny_engine, monkeypatch,
    ):
        """A telemetry bug must cost a log line, never a request."""
        def boom(_waited):
            raise RuntimeError("telemetry is broken")

        monkeypatch.setattr(pt, "_record_wait", boom)
        with tiny_engine.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar() == 1

    def test_a_raising_checkin_listener_would_leak_the_connection(
        self, tiny_engine,
    ):
        """Why the try/except inside ``_on_checkin`` is load-bearing.

        **SQLAlchemy does not swallow a checkin listener's exception**,
        and ``pool._return_conn()`` runs *after* ``dispatch.checkin``
        — so a listener that raises prevents the connection going back
        to the pool at all. Telemetry would then cause the exact
        exhaustion it exists to measure, one connection at a time.

        This demonstrates the hazard with a deliberately unguarded
        listener, so the guarantee in the next test is read as a
        property rather than an accident.
        """
        from sqlalchemy import event

        def unguarded(*_a, **_k):
            raise RuntimeError("an unguarded listener")

        event.listen(tiny_engine, "checkin", unguarded)
        try:
            with pytest.raises(RuntimeError):
                with tiny_engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
            # The hazard, demonstrated: it never came back.
            assert tiny_engine.pool.checkedout() == 1
        finally:
            event.remove(tiny_engine, "checkin", unguarded)

    def test_our_checkin_listener_returns_the_connection_even_when_it_fails(
        self, tiny_engine,
    ):
        """The guarantee. With the real listener, an internal failure
        costs a debug line and nothing else — the connection returns and
        the pool stays usable."""
        from unittest.mock import MagicMock

        broken = MagicMock()
        broken.lock.__enter__.side_effect = RuntimeError("counters broken")
        original = pt._counters
        pt._counters = broken
        try:
            with tiny_engine.connect() as conn:
                assert conn.execute(text("SELECT 1")).scalar() == 1
        finally:
            pt._counters = original

        assert tiny_engine.pool.checkedout() == 0
        with tiny_engine.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar() == 1

    def test_install_is_idempotent(self, tiny_engine):
        """Re-importing a module or re-running startup must not attach a
        second pair of listeners and double every count."""
        pt.install(tiny_engine)
        pt.install(tiny_engine)
        with tiny_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        assert pt.pool_snapshot(tiny_engine)["hold_count"] == 1

    def test_the_snapshot_carries_no_identifiers(self, tiny_engine):
        """Pool telemetry is logged, so it must not carry user,
        recipient or storage-key data. Labels are route prefixes and job
        names by construction — this pins that the snapshot's shape is
        entirely numeric plus that one label."""
        with pt.pool_context("GET /api/uploads"):
            with tiny_engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        snap = pt.pool_snapshot(tiny_engine)
        non_numeric = {
            k: v for k, v in snap.items()
            if not isinstance(v, (int, float)) and v is not None
        }
        assert set(non_numeric) == {"hold_max_label"}
        assert non_numeric["hold_max_label"] == "GET /api/uploads"


# ---------------------------------------------------------------------------
# Production wiring
# ---------------------------------------------------------------------------


class TestTheRealEngineIsInstrumented:
    def test_the_app_engine_uses_the_instrumented_pool(self):
        from app.core.database import engine

        assert isinstance(engine.pool, pt.InstrumentedQueuePool)

    def test_the_pool_budget_is_unchanged(self):
        """Phase 1 is observability. Pool size, overflow and timeout are
        explicitly out of scope and must not drift while we are
        measuring — a changed denominator would make the before/after
        comparison for Phases 2–4 meaningless."""
        from app.core.database import engine

        assert engine.pool.size() == 5
        assert engine.pool._max_overflow == 10
        assert engine.pool._timeout == 30.0
