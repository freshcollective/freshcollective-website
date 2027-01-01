"""FC-API-12 — the fix, proven rather than asserted.

31 Dec 2026: a burst of 33 ``QueuePool limit ... reached`` errors while
a creator was repeatedly replacing EMBODY Gathering header images. The
investigation traced it to four handlers —
``upload_cover_image``, ``upload_logo``, ``upload_pathway_cover`` and
``upload_event_thumbnail`` — each ``async def`` calling a blocking R2
network call (``save_file``/``delete_file``) directly. In an
``async def`` that runs **on the event loop**, so one slow upload
blocked every other request the process was serving, and the
connection each handler's own authorisation query had already checked
out sat idle, held, for the same duration.

The fix reuses the pattern this codebase already has for exactly this
problem — ``f6d3bac``, 20 Oct 2026 — declare the handler ``def`` so
FastAPI dispatches it to its threadpool, stream the body instead of
buffering it, and (new here) release the database connection with a
commit before the slow part and re-authorise afterwards rather than
trust state that might be a network round-trip stale.

What this file proves, in order
--------------------------------

1. :class:`TestTheGeneralMechanism` — the underlying Starlette/FastAPI
   behaviour, on a throwaway two-route app with nothing else involved.
   This is the rule the real fix depends on; proving it once, in
   isolation, is what makes the endpoint-level tests below readable as
   "the same thing, for real" rather than their own fresh claim.

2. :class:`TestConnectionReleasedDuringTheSlowPart` — a real SQLAlchemy
   engine with its own small pool, reading ``pool.checkedout()``
   *while* a request is in flight. Direct evidence for "connections
   are returned promptly", using the exact counter that produces
   ``QueuePool limit ... reached`` when it runs out.

3. :class:`TestTheFourEndpointsDoNotBlockTheLoop` — the real
   production handlers, with storage mocked to be slow rather than
   network-dependent, each checked against a concurrent call to an
   unrelated, trivially-fast endpoint.

4. :class:`TestReplacementIntegrity` — for the two handlers that had
   the unsafe delete-old-first ordering (pathway cover, Gathering
   thumbnail): a failed replacement must not remove the working image,
   and a record that vanishes mid-upload must not leave an orphaned
   file in storage.

5. :class:`TestAuthorisationIsUnchanged` — the same refusals these
   four handlers always gave, now given from a handler with two
   authorisation checks instead of one.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_upload_event_loop_hardening.py
"""

from __future__ import annotations

import io
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import app.models.community_care  # noqa: F401
from app.auth.dependencies import (
    get_creator_user,
    get_current_user,
    get_verified_creator_user,
)
from app.core.config import settings
from app.core.database import get_db
from app.main import app as real_app
from app.models.platform import (
    Event,
    Pathway,
    PathwayType,
    Space,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)
from app.models.user import User

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------
# 1. The general mechanism — nothing of ours involved yet.
# ---------------------------------------------------------------------------

class TestTheGeneralMechanism:
    """A synchronous blocking call inside ``async def`` blocks the one
    event loop every request shares. The identical call inside ``def``
    does not, because FastAPI dispatches it to its threadpool instead.

    This is Starlette/FastAPI's own documented dispatch behaviour, not
    something this change invented — proving it here, on two routes
    that do nothing but sleep, is what lets the endpoint-level tests
    below be read as "the same rule, applied", rather than a second
    claim that happens to look similar.

    ``TestClient`` must be used as a context manager for this to mean
    anything: outside a ``with`` block it opens a fresh event loop per
    call, and two calls on two different loops were never going to
    contend for anything.
    """

    @staticmethod
    def _build_app() -> FastAPI:
        app = FastAPI()

        @app.get("/slow-blocking")
        async def slow_blocking():
            time.sleep(0.6)
            return {"ok": True}

        @app.get("/slow-threadpool")
        def slow_threadpool():
            time.sleep(0.6)
            return {"ok": True}

        @app.get("/fast")
        def fast():
            return {"ok": True}

        return app

    def test_async_def_blocks_the_whole_process(self):
        app = self._build_app()
        with TestClient(app) as client:
            with ThreadPoolExecutor(max_workers=2) as ex:
                slow = ex.submit(client.get, "/slow-blocking")
                time.sleep(0.05)  # land the fast call inside the slow one's window
                t0 = time.monotonic()
                fast_response = ex.submit(client.get, "/fast").result()
                fast_elapsed = time.monotonic() - t0
                slow.result()

        assert fast_response.status_code == 200
        # The defect, reproduced: an unrelated, trivially-fast request
        # is held up for most of the blocking call's duration.
        assert fast_elapsed > 0.3, (
            f"expected the fast request to be blocked by the slow one; "
            f"it returned in {fast_elapsed:.3f}s"
        )

    def test_def_does_not(self):
        app = self._build_app()
        with TestClient(app) as client:
            with ThreadPoolExecutor(max_workers=2) as ex:
                slow = ex.submit(client.get, "/slow-threadpool")
                time.sleep(0.05)
                t0 = time.monotonic()
                fast_response = ex.submit(client.get, "/fast").result()
                fast_elapsed = time.monotonic() - t0
                slow.result()

        assert fast_response.status_code == 200
        # The fix, in one number: the unrelated request is answered
        # immediately, while the slow one is still running in its own
        # thread.
        assert fast_elapsed < 0.2, (
            f"expected the fast request to be unaffected by the "
            f"threadpool-dispatched slow one; it took {fast_elapsed:.3f}s"
        )


# ---------------------------------------------------------------------------
# 2. Connections released before the slow part — the exact counter
#    that produces "QueuePool limit ... reached" when it runs dry.
# ---------------------------------------------------------------------------

class TestConnectionReleasedDuringTheSlowPart:
    """A dedicated engine with its own tiny pool, pointed at the real
    test database but touching no row any other test created — so this
    has nothing to do with the shared ``db``/SAVEPOINT fixture and
    nothing here can leak into another test's transaction.

    ``pool.checkedout()`` is read from the test process directly
    (everything runs in one process under ``TestClient``), at the
    midpoint of each call's deliberate sleep — long enough that the
    read cannot land in the few milliseconds either handler spends
    actually touching the database.
    """

    @pytest.fixture
    def tiny_pool_app(self):
        engine = create_engine(
            settings.database_url, pool_size=1, max_overflow=0, pool_timeout=2,
        )
        Session = sessionmaker(bind=engine)
        app = FastAPI()
        hold = 0.6

        @app.get("/old-pattern")
        async def old_pattern():
            # The bug: a query (checks a connection out), then a slow
            # operation, THEN commit. The connection sits idle, held,
            # for the whole slow part — exactly what the four upload
            # handlers did.
            db = Session()
            db.execute(text("SELECT 1"))
            time.sleep(hold)
            db.commit()
            db.close()
            return {"ok": True}

        @app.get("/fixed-pattern")
        def fixed_pattern():
            # The fix: commit before the slow operation, so the
            # connection returns to the pool first, and the slow part
            # itself runs in FastAPI's threadpool rather than on the
            # event loop.
            db = Session()
            db.execute(text("SELECT 1"))
            db.commit()
            db.close()
            time.sleep(hold)
            return {"ok": True}

        yield app, engine, hold
        engine.dispose()

    def test_the_old_pattern_holds_its_connection(self, tiny_pool_app):
        app, engine, hold = tiny_pool_app
        with TestClient(app) as client:
            with ThreadPoolExecutor(max_workers=1) as ex:
                fut = ex.submit(client.get, "/old-pattern")
                time.sleep(hold / 2)
                mid_call = engine.pool.checkedout()
                fut.result()

        assert mid_call >= 1, (
            "expected the old pattern's connection to still be checked "
            "out while its slow operation was running"
        )

    def test_the_fixed_pattern_does_not(self, tiny_pool_app):
        app, engine, hold = tiny_pool_app
        with TestClient(app) as client:
            with ThreadPoolExecutor(max_workers=1) as ex:
                fut = ex.submit(client.get, "/fixed-pattern")
                time.sleep(hold / 2)
                mid_call = engine.pool.checkedout()
                fut.result()

        assert mid_call == 0, (
            "expected the fixed pattern to have returned its connection "
            "to the pool before starting the slow operation; found "
            f"{mid_call} still checked out"
        )


# ---------------------------------------------------------------------------
# Fixtures shared by the endpoint-level tests
# ---------------------------------------------------------------------------

@pytest.fixture
def space(make_space):
    return make_space()


@pytest.fixture
def owner(db, space):
    return db.query(User).filter(User.id == space.creator_id).one()


@pytest.fixture
def client(db, owner):
    real_app.dependency_overrides[get_db] = lambda: db
    real_app.dependency_overrides[get_current_user] = lambda: owner
    real_app.dependency_overrides[get_creator_user] = lambda: owner
    real_app.dependency_overrides[get_verified_creator_user] = lambda: owner
    yield TestClient(real_app)
    real_app.dependency_overrides.clear()


@pytest.fixture
def live_client(db, owner):
    """The same overrides as ``client``, but entered as a context
    manager.

    This is not cosmetic. ``starlette.testclient.TestClient`` opens a
    fresh, throwaway event loop for every call made outside a ``with``
    block — confirmed directly: a genuinely blocking ``async def``
    handler, called through a bare ``TestClient`` from two threads,
    showed *no* delay on the second call, because the two calls never
    shared a loop to contend over. Entered as ``with TestClient(...):``,
    one loop persists for the client's lifetime and concurrent calls
    are dispatched onto it exactly as production's single uvicorn
    worker would. Every test below that claims "this does not block
    unrelated requests" uses this fixture, not ``client``, because only
    this one can actually observe that.
    """
    real_app.dependency_overrides[get_db] = lambda: db
    real_app.dependency_overrides[get_current_user] = lambda: owner
    real_app.dependency_overrides[get_creator_user] = lambda: owner
    real_app.dependency_overrides[get_verified_creator_user] = lambda: owner
    with TestClient(real_app) as c:
        yield c
    real_app.dependency_overrides.clear()


def upload(client: TestClient, url: str, name: str, data: bytes, mime: str):
    return client.post(url, files={"file": (name, io.BytesIO(data), mime)})


def _stored_file_exists(url: str | None) -> bool:
    """Whether the bytes behind a ``/api/uploads/...`` URL are present
    on disk. Filesystem-mode only, matching local/test storage — see
    the identical helper and rationale in
    ``test_collective_banner_upload.py``."""
    from app.core import storage

    if not url:
        return False
    if storage.settings.is_r2_enabled:  # pragma: no cover - not in tests
        return True
    rel = url.removeprefix("/api/uploads/")
    return (storage.UPLOAD_DIR / rel).exists()


@pytest.fixture
def pathway(db, space):
    p = Pathway(
        id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:8]}",
        title="A Pathway", pathway_type=PathwayType.guided_experience,
        access_type="free", status="active",
    )
    db.add(p)
    db.flush()
    return p


@pytest.fixture
def event(db, space):
    from datetime import datetime, timedelta

    now = datetime.utcnow()
    ev = Event(
        id=_uid("ev"), space_id=space.id, title="A Gathering",
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=1),
        is_published=True, status="active",
    )
    db.add(ev)
    db.flush()
    return ev


#: (url-building lambda, the real bad-extension detail, a valid filename)
#: Covers all four endpoints with one parametrised block wherever the
#: shape is identical.
def _endpoints(space, pathway, event):
    return {
        "cover": (f"/api/creator/spaces/{space.slug}/cover", "banner.png"),
        "logo": (f"/api/creator/spaces/{space.slug}/logo", "logo.png"),
        "pathway-cover": (
            f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}/cover",
            "cover.png",
        ),
        "event-thumbnail": (
            f"/api/creator/spaces/{space.slug}/events/{event.id}/thumbnail",
            "thumb.png",
        ),
    }


# ---------------------------------------------------------------------------
# 3. The real endpoints, with storage mocked slow, proven non-blocking.
# ---------------------------------------------------------------------------

class TestTheFourEndpointsDoNotBlockTheLoop:
    """Same proof as :class:`TestTheGeneralMechanism`, now against the
    actual production handlers, via ``live_client`` so the two calls
    genuinely share one event loop. Storage is mocked to be slow rather
    than genuinely network-dependent — per the investigation's
    instruction, no real R2 credentials are used or needed.

    The concurrent "unrelated request" is ``/health``: it takes no
    dependencies at all, so its response time reflects nothing but
    whether the event loop was free to answer it — exactly the
    property under test, and with no risk of the two calls touching
    the same database session at once (``/health`` never touches one).
    """

    @pytest.mark.parametrize(
        "kind", ["cover", "logo", "pathway-cover", "event-thumbnail"],
    )
    def test_a_slow_upload_does_not_delay_an_unrelated_request(
        self, live_client, db, space, pathway, event, monkeypatch, kind,
    ):
        from app.creator import routes

        hold = 0.6

        def slow_save(*a, **kw):
            time.sleep(hold)
            return (f"event-thumbnails/{uuid.uuid4().hex}_x.png", "image", 16)

        monkeypatch.setattr(routes, "save_file_streaming", slow_save)

        url, filename = _endpoints(space, pathway, event)[kind]

        with ThreadPoolExecutor(max_workers=2) as ex:
            slow = ex.submit(upload, live_client, url, filename, PNG, "image/png")
            time.sleep(0.05)
            t0 = time.monotonic()
            fast_response = ex.submit(live_client.get, "/health").result()
            fast_elapsed = time.monotonic() - t0
            slow_response = slow.result()

        assert fast_response.status_code == 200
        assert slow_response.status_code == 200, slow_response.text
        assert fast_elapsed < 0.3, (
            f"/health was delayed {fast_elapsed:.3f}s by a concurrent "
            f"{kind} upload — the handler is blocking the event loop"
        )

    def test_the_bare_client_fixture_would_not_have_caught_this(self):
        """The methodology check, pinned as a test in its own right.

        A bare ``TestClient`` — no ``with`` block — opens a fresh event
        loop per call, so two calls never contend for anything
        regardless of what either handler does. Confirmed here against
        a deliberately blocking ``async def`` handler so a future change
        that quietly goes back to the ``client`` fixture for a
        responsiveness assertion fails loudly instead of always
        passing.
        """
        app = FastAPI()

        @app.get("/slow-blocking")
        async def slow_blocking():
            time.sleep(0.4)
            return {"ok": True}

        @app.get("/fast")
        def fast():
            return {"ok": True}

        bare_client = TestClient(app)  # deliberately not entered via `with`
        with ThreadPoolExecutor(max_workers=2) as ex:
            slow = ex.submit(bare_client.get, "/slow-blocking")
            time.sleep(0.05)
            t0 = time.monotonic()
            ex.submit(bare_client.get, "/fast").result()
            fast_elapsed = time.monotonic() - t0
            slow.result()

        assert fast_elapsed < 0.2, (
            "a bare TestClient unexpectedly showed contention between "
            "two calls — if this starts failing, the isolation this "
            "suite relies on to avoid false confidence has changed, "
            "and every test using `live_client` should be re-read"
        )


# ---------------------------------------------------------------------------
# 2B. A concurrent request that genuinely touches the database.
# ---------------------------------------------------------------------------

class TestADatabaseRequiringRequestStaysResponsive:
    """``/health`` proves the event loop is free; it does not prove a
    request that actually needs the database gets served promptly too
    — a separate, slightly stronger claim, asked for directly on
    review.

    The probe runs its query through its own dedicated engine/session,
    not the shared ``db`` fixture: that fixture's session is one
    non-thread-safe Python object, and the fixture's data lives inside
    a SAVEPOINT this test's own transaction holds, invisible to any
    other connection until it commits. A second real connection against
    the same test database sidesteps both problems by reading rows that
    are genuinely, permanently committed — here, a row this fixture
    just committed itself for that exact purpose.
    """

    def test_a_concurrent_db_query_is_not_starved_by_a_slow_upload(
        self, live_client, db, space, monkeypatch,
    ):
        from app.core.database import SessionLocal
        from app.creator import routes

        hold = 0.6

        def slow_save(*a, **kw):
            time.sleep(hold)
            return (f"covers/{space.slug}/{uuid.uuid4().hex}_x.png", "image", 16)

        monkeypatch.setattr(routes, "save_file_streaming", slow_save)

        def probe_query() -> float:
            # A fresh session from the real pool — the same mechanism
            # every production request uses, never the shared fixture
            # session.
            time.sleep(0.05)
            probe = SessionLocal()
            try:
                t0 = time.monotonic()
                probe.execute(text("SELECT 1")).scalar()
                return time.monotonic() - t0
            finally:
                probe.close()

        url = f"/api/creator/spaces/{space.slug}/cover"
        with ThreadPoolExecutor(max_workers=2) as ex:
            slow = ex.submit(upload, live_client, url, "x.png", PNG, "image/png")
            probe_elapsed = ex.submit(probe_query).result()
            slow_response = slow.result()

        assert slow_response.status_code == 200, slow_response.text
        assert probe_elapsed < 0.3, (
            f"a concurrent database query took {probe_elapsed:.3f}s "
            f"while a slow upload was in flight — either the event "
            f"loop or the connection pool is starving unrelated "
            f"database work"
        )


# ---------------------------------------------------------------------------
# 4. Replacement integrity — the two handlers that had the unsafe order.
# ---------------------------------------------------------------------------

class TestReplacementIntegrity:
    """Cover and logo already had the safe ordering, and
    ``test_collective_banner_upload.py`` covers them in depth.
    Pathway cover and Gathering thumbnail did not — both deleted the
    existing file before the replacement existed, with no handling
    around a failed save. These pin the same guarantees for those two,
    now that all four share one helper.
    """

    def test_pathway_cover_storage_failure_keeps_the_old_one(
        self, client, db, space, pathway, monkeypatch,
    ):
        from app.creator import routes

        url, _ = _endpoints(space, pathway, None)["pathway-cover"] if False else (
            f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}/cover", None,
        )
        before = upload(client, url, "one.png", PNG, "image/png").json()
        before_url = before["cover_image_url"]
        assert before_url

        def explode(*a, **kw):
            raise ValueError("storage is unavailable")

        monkeypatch.setattr(routes, "save_file_streaming", explode)
        r = upload(client, url, "two.png", PNG, "image/png")
        assert r.status_code >= 400, r.status_code

        db.expire_all()
        assert db.get(Pathway, pathway.id).cover_image_url == before_url

    def test_event_thumbnail_storage_failure_keeps_the_old_one(
        self, client, db, space, event, monkeypatch,
    ):
        from app.creator import routes

        url = f"/api/creator/spaces/{space.slug}/events/{event.id}/thumbnail"
        before = upload(client, url, "one.png", PNG, "image/png").json()
        before_url = before["thumbnail_url"]
        assert before_url

        def explode(*a, **kw):
            raise ValueError("storage is unavailable")

        monkeypatch.setattr(routes, "save_file_streaming", explode)
        r = upload(client, url, "two.png", PNG, "image/png")
        assert r.status_code >= 400, r.status_code

        db.expire_all()
        assert db.get(Event, event.id).thumbnail_url == before_url

    def test_event_thumbnail_rejected_extension_keeps_the_old_one(
        self, client, db, space, event,
    ):
        url = f"/api/creator/spaces/{space.slug}/events/{event.id}/thumbnail"
        before = upload(client, url, "one.png", PNG, "image/png").json()
        before_url = before["thumbnail_url"]

        r = upload(client, url, "x.gif", b"GIF89a", "image/gif")
        assert r.status_code == 400

        db.expire_all()
        assert db.get(Event, event.id).thumbnail_url == before_url

    def test_record_deleted_mid_upload_does_not_orphan_the_new_file(
        self, client, db, space, event, monkeypatch,
    ):
        """The record (or the creator's access to it) can legitimately
        change while a slow upload is in flight. The newly-written
        file has nothing left to attach to in that case, so it must be
        removed rather than left as an orphan nobody will ever clean
        up — see ``_replace_stored_image``'s ``except HTTPException``
        branch."""
        from app.creator import routes

        deleted: list[str] = []
        monkeypatch.setattr(
            routes, "delete_file", lambda rel: deleted.append(rel),
        )

        real_refetch_target = event.id

        def save_then_vanish(*a, **kw):
            # The Gathering disappears between the authorisation check
            # and the write — e.g. cancelled and cleaned up by another
            # request while this upload was still in flight.
            db.query(Event).filter(Event.id == real_refetch_target).delete()
            db.commit()
            return (f"event-thumbnails/{uuid.uuid4().hex}_x.png", "image", 16)

        monkeypatch.setattr(routes, "save_file_streaming", save_then_vanish)

        url = f"/api/creator/spaces/{space.slug}/events/{event.id}/thumbnail"
        r = upload(client, url, "one.png", PNG, "image/png")

        assert r.status_code == 404
        assert len(deleted) == 1
        assert deleted[0].startswith("event-thumbnails/")


# ---------------------------------------------------------------------------
# 5. Authorisation is unchanged.
# ---------------------------------------------------------------------------

class TestAuthorisationIsUnchanged:
    """The only new authorisation-shaped thing here is that it now
    runs twice per request (once before the upload, once after). Both
    passes must refuse exactly what the single pass always refused."""

    def test_a_non_member_is_refused_on_pathway_cover(
        self, db, space, pathway, make_user,
    ):
        stranger = make_user()
        real_app.dependency_overrides[get_db] = lambda: db
        real_app.dependency_overrides[get_current_user] = lambda: stranger
        real_app.dependency_overrides[get_creator_user] = lambda: stranger
        real_app.dependency_overrides[get_verified_creator_user] = lambda: stranger
        try:
            c = TestClient(real_app)
            url = f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}/cover"
            r = upload(c, url, "one.png", PNG, "image/png")
            assert r.status_code == 403
        finally:
            real_app.dependency_overrides.clear()

    def test_a_creator_of_another_collective_is_refused_on_thumbnail(
        self, db, space, event, make_user, make_space,
    ):
        outsider = make_user(role="creator")
        other = make_space(creator=outsider, status="active")
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=other.id, user_id=outsider.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()
        real_app.dependency_overrides[get_db] = lambda: db
        real_app.dependency_overrides[get_current_user] = lambda: outsider
        real_app.dependency_overrides[get_creator_user] = lambda: outsider
        real_app.dependency_overrides[get_verified_creator_user] = lambda: outsider
        try:
            c = TestClient(real_app)
            url = f"/api/creator/spaces/{space.slug}/events/{event.id}/thumbnail"
            r = upload(c, url, "one.png", PNG, "image/png")
            assert r.status_code in (403, 404)
        finally:
            real_app.dependency_overrides.clear()

    def test_a_nonexistent_event_is_404_not_500(self, client, space):
        url = f"/api/creator/spaces/{space.slug}/events/no-such-event/thumbnail"
        r = upload(client, url, "one.png", PNG, "image/png")
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# 6. Shared Media Library assets survive a replacement.
# ---------------------------------------------------------------------------

class TestSharedMediaLibraryAssetsAreNotDeleted:
    """Raised on review: a Pathway cover can be set to a Media Library
    key via the general field-update endpoint — the "choose an
    existing image" flow, which writes ``media/{slug}/...`` straight
    onto ``cover_image_url`` rather than going through this upload
    endpoint at all. Replacing it with a fresh direct upload must not
    delete that Library asset's bytes: other content may still point
    at the same key, and the Library asset's own row would be left
    referencing nothing.

    Collective cover and logo have no such path — nothing in this
    codebase lets a creator set them to an arbitrary URL, so their
    "previous" value can only ever be a file this same endpoint wrote.
    Asserted explicitly below so that guarantee is not merely assumed.
    """

    def test_a_pathway_cover_set_from_the_library_is_not_deleted_on_replace(
        self, client, db, space, pathway, owner,
    ):
        from app.core.storage import UPLOAD_DIR
        from app.models.platform import CreatorMediaAsset

        key = f"media/{space.slug}/{uuid.uuid4().hex}_library.png"
        (UPLOAD_DIR / "media" / space.slug).mkdir(parents=True, exist_ok=True)
        (UPLOAD_DIR / key).write_bytes(PNG)
        asset = CreatorMediaAsset(
            id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
            title="Library image", original_filename="library.png",
            stored_filename="library.png", storage_path=key,
            file_url=f"/api/uploads/{key}", mime_type="image/png",
            media_type="image", file_size_bytes=len(PNG), extension="png",
            status="active",
        )
        db.add(asset)
        db.flush()

        # The "choose from the Library" flow: a plain field update,
        # not this upload endpoint.
        r = client.patch(
            f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}",
            json={"cover_image_url": f"/api/uploads/{key}"},
        )
        assert r.status_code == 200, r.text
        db.expire_all()
        assert db.get(Pathway, pathway.id).cover_image_url == f"/api/uploads/{key}"

        # Now replace it with a freshly uploaded file.
        url = f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}/cover"
        r2 = upload(client, url, "new.png", PNG, "image/png")
        assert r2.status_code == 200, r2.text

        # The Library asset's bytes, and its row, both survive.
        assert (UPLOAD_DIR / key).exists(), (
            "a Media Library asset's file was deleted by an unrelated "
            "Pathway cover replacement"
        )
        db.expire_all()
        assert db.get(CreatorMediaAsset, asset.id) is not None
        assert db.get(CreatorMediaAsset, asset.id).storage_path == key

    def test_collective_cover_has_no_library_selection_path_to_risk(
        self, client, space,
    ):
        """Documents the guarantee rather than merely relying on it:
        the general Space field-update endpoint does not accept
        ``cover_image_url``, so there is no way to point it at a
        Library asset in the first place."""
        r = client.patch(
            f"/api/creator/spaces/{space.slug}",
            json={"cover_image_url": "/api/uploads/media/x/y.png"},
        )
        assert r.status_code in (200, 422)
        if r.status_code == 200:
            assert r.json().get("cover_image_url") != "/api/uploads/media/x/y.png"


# ---------------------------------------------------------------------------
# 7. Concurrent replacements never leave a record pointing at a
#    deleted file.
# ---------------------------------------------------------------------------

class TestConcurrentReplacementsStayConsistent:
    """The worst-case interleaving, forced deterministically rather
    than hoped for from real thread timing: request B's *entire*
    replacement — re-authorise, upload, write, commit, delete-old —
    runs to completion while request A's own slow upload is still
    "in flight", sandwiched inside it. That is the one ordering that
    would expose a mistake in the two-phase design: if A trusted the
    ``previous`` value it read *before* its own upload rather than
    re-reading it fresh afterwards, A would delete B's brand-new file
    instead of the one it actually superseded.

    Run single-threaded and nested — not with real OS threads — so
    the interleaving order is exact rather than probable, and so the
    one shared ``db`` fixture session is never touched from two
    threads at once.
    """

    def test_a_sandwiched_concurrent_replacement_leaves_no_dangling_pointer(
        self, client, db, space, monkeypatch,
    ):
        from app.creator import routes

        url = f"/api/creator/spaces/{space.slug}/cover"
        first = upload(client, url, "first.png", PNG, "image/png").json()
        first_url = first["cover_image_url"]

        real_save = routes.save_file_streaming
        state = {"calls": 0, "b_url": None}

        def interleaving_save(*a, **kw):
            state["calls"] += 1
            if state["calls"] == 1:
                # Request B, run to completion entirely inside
                # request A's slow part.
                b = upload(client, url, "b.png", PNG, "image/png")
                assert b.status_code == 200, b.text
                state["b_url"] = b.json()["cover_image_url"]
            return real_save(*a, **kw)

        monkeypatch.setattr(routes, "save_file_streaming", interleaving_save)

        a = upload(client, url, "a.png", PNG, "image/png")
        assert a.status_code == 200, a.text
        a_url = a.json()["cover_image_url"]

        assert state["b_url"] is not None
        assert len({first_url, state["b_url"], a_url}) == 3, (
            "expected three distinct files across the original upload "
            "and the two replacements"
        )

        db.expire_all()
        final_url = db.get(Space, space.id).cover_image_url
        # A's commit is outermost, so it wins — but the property under
        # test does not depend on who wins: whichever URL the record
        # holds must point at a file that still exists.
        assert final_url == a_url
        assert _stored_file_exists(final_url), (
            "the record points at a file that was deleted"
        )
        # And B's file — superseded by A before A had ever seen it
        # committed — was correctly identified as A's own "previous"
        # and removed. The first, original file was already removed
        # when B superseded it.
        assert not _stored_file_exists(first_url)
        assert not _stored_file_exists(state["b_url"])


# ---------------------------------------------------------------------------
# 8. A failed final commit cannot corrupt the record or lose the old
#    image.
# ---------------------------------------------------------------------------

class TestAFailedFinalCommit:
    """The commit that actually points the record at the new file can
    itself fail — a constraint violation, a dropped connection. If it
    does, nothing written in memory before the failed commit was ever
    persisted: the record still holds its original value, and since
    ``delete_file`` only ever runs *after* that commit succeeds (see
    ``_replace_stored_image``), the old file was never touched either.
    The newly-uploaded file becomes an orphan — wasted storage, not a
    correctness problem — which is the same trade the October fix
    already accepted for every other best-effort cleanup in this path.
    """

    def test_a_failed_commit_leaves_the_old_image_intact(
        self, client, db, space, monkeypatch,
    ):
        from app.creator import routes

        url = f"/api/creator/spaces/{space.slug}/cover"
        before = upload(client, url, "before.png", PNG, "image/png").json()
        before_url = before["cover_image_url"]

        real_commit = db.commit
        state = {"n": 0}

        def failing_commit(*a, **kw):
            state["n"] += 1
            # Let the *first* commit (releasing the connection before
            # the upload) through; fail the *second* one (the write
            # that would point the record at the new file).
            if state["n"] == 2:
                raise RuntimeError("simulated commit failure")
            return real_commit(*a, **kw)

        monkeypatch.setattr(db, "commit", failing_commit)

        with pytest.raises(RuntimeError):
            upload(client, url, "after.png", PNG, "image/png")

        # Mirrors the established pattern in
        # ``test_a_storage_failure_leaves_the_banner_intact``: restore
        # the real ``commit`` (monkeypatch would do this at teardown
        # anyway, but the session is reused below) and re-read rather
        # than rolling back by hand — ``get_db``'s own ``finally:
        # db.close()`` has already run once for the failed request, and
        # a second, manual rollback on top of that is what actually
        # disturbed the fixture's SAVEPOINT here rather than the
        # production code under test.
        monkeypatch.setattr(db, "commit", real_commit)
        db.expire_all()
        assert db.get(Space, space.id).cover_image_url == before_url
        assert _stored_file_exists(before_url), (
            "the working image was removed even though the commit "
            "that should have replaced it failed"
        )
