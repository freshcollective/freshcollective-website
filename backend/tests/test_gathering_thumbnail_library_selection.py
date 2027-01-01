"""Reusing an existing image as a Gathering's header, instead of
uploading a copy per session.

The problem: a 25-session Series meant 25 uploads of the same cover.
``upload_event_thumbnail`` (the endpoint FC-API-12 hardened) only ever
receives bytes — it has no way to say "the one I already have". This
adds the other half: ``PATCH .../thumbnail`` points the column at an
already-existing URL — a Media Library asset, or a pasted one — with
no file read, no storage write, and no new row. The frontend wires
this in through ``ImagePickerField``, the same component Pathway and
Series covers already use.

Four things this file exists to prove, beyond "it works":

* **No duplicate file.** Picking a Library asset for a Gathering
  performs no storage write at all — the same asset id, reused across
  every Gathering in a Series, is one file on disk/R2 the whole time.
* **Cross-Collective selection is refused**, not merely hidden by the
  UI — a scripted request naming another Collective's asset is 403'd
  server-side.
* **Replacing or removing a Library-backed header never deletes the
  asset** — the FC-API-12 guard (``_is_media_library_asset``) now also
  covers the endpoint that *clears* the field, which the incident fix
  itself did not touch.
* **A failed write leaves the previous image exactly as it was** —
  same property ``_replace_stored_image`` already gives the upload
  path, now given to the reference-only path too.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_gathering_thumbnail_library_selection.py
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

import app.models.community_care  # noqa: F401
from app.auth.dependencies import (
    get_creator_user,
    get_current_user,
    get_verified_creator_user,
)
from app.core.database import get_db
from app.main import app as real_app
from app.models.platform import (
    CreatorMediaAsset,
    Event,
    EventSeries,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)
from app.models.user import User


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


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
def library_asset(db, space, owner):
    """A Media Library asset belonging to ``space`` — no file is ever
    written to disk for these tests; the row is enough for every
    authorisation and reference check under test."""
    def _make(name: str = "cover.png") -> CreatorMediaAsset:
        key = f"media/{space.slug}/{uuid.uuid4().hex}_{name}"
        asset = CreatorMediaAsset(
            id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
            title="Series cover", original_filename=name,
            stored_filename=name, storage_path=key,
            file_url=f"/api/uploads/{key}", mime_type="image/png",
            media_type="image", file_size_bytes=4096, extension="png",
            status="active",
        )
        db.add(asset)
        db.flush()
        return asset
    return _make


def thumb_url(space, event) -> str:
    return f"/api/creator/spaces/{space.slug}/events/{event.id}/thumbnail"


def set_thumbnail(client, space, event, url: str | None):
    return client.patch(thumb_url(space, event), json={"thumbnail_url": url})


# ---------------------------------------------------------------------------
# Selecting an existing Library image
# ---------------------------------------------------------------------------

class TestSelectingFromTheLibrary:
    def test_a_library_asset_becomes_the_header(
        self, client, db, space, make_event, library_asset,
    ):
        event = make_event(space=space)
        asset = library_asset()

        res = set_thumbnail(client, space, event, asset.file_url)

        assert res.status_code == 200, res.text
        assert res.json()["thumbnail_url"] == asset.file_url
        db.expire_all()
        assert db.get(Event, event.id).thumbnail_url == asset.file_url

    def test_no_storage_write_happens(
        self, client, db, space, make_event, library_asset, monkeypatch,
    ):
        """The headline promise: selecting performs no upload at all."""
        from app.creator import routes

        called = {"save": 0, "r2": 0}
        monkeypatch.setattr(
            routes, "save_file_streaming",
            lambda *a, **kw: called.__setitem__("save", called["save"] + 1),
        )
        from app.core import storage
        monkeypatch.setattr(
            storage, "upload_stream",
            lambda *a, **kw: called.__setitem__("r2", called["r2"] + 1),
        )

        event = make_event(space=space)
        asset = library_asset()
        res = set_thumbnail(client, space, event, asset.file_url)

        assert res.status_code == 200, res.text
        assert called == {"save": 0, "r2": 0}

    def test_the_same_asset_reused_across_many_gatherings(
        self, client, db, space, make_event, library_asset,
    ):
        """The 25-session Series case, at a representative scale."""
        asset = library_asset()
        events = [make_event(space=space, title=f"Session {i}") for i in range(5)]

        for ev in events:
            res = set_thumbnail(client, space, ev, asset.file_url)
            assert res.status_code == 200, res.text

        db.expire_all()
        for ev in events:
            assert db.get(Event, ev.id).thumbnail_url == asset.file_url
        # One row throughout — nothing duplicated it.
        assert db.query(CreatorMediaAsset).filter(
            CreatorMediaAsset.space_id == space.id,
        ).count() == 1

    def test_works_for_a_standalone_gathering(
        self, client, db, space, make_event, library_asset,
    ):
        event = make_event(space=space, series_id=None)
        asset = library_asset()
        res = set_thumbnail(client, space, event, asset.file_url)
        assert res.status_code == 200, res.text

    def test_works_for_a_gathering_inside_a_series(
        self, client, db, space, make_event, library_asset,
    ):
        series = EventSeries(
            id=_uid("es"), space_id=space.id, slug=f"es-{uuid.uuid4().hex[:8]}",
            title="A Series", starts_at=make_event(space=space).starts_at,
        )
        db.add(series)
        db.flush()
        event = make_event(space=space, series_id=series.id)
        asset = library_asset()

        res = set_thumbnail(client, space, event, asset.file_url)

        assert res.status_code == 200, res.text
        db.expire_all()
        assert db.get(Event, event.id).series_id == series.id
        assert db.get(Event, event.id).thumbnail_url == asset.file_url

    def test_picking_the_same_image_again_is_a_no_op(
        self, client, db, space, make_event, library_asset, monkeypatch,
    ):
        """No write, no deletion consideration, when nothing changed."""
        from app.creator import routes

        event = make_event(space=space)
        asset = library_asset()
        set_thumbnail(client, space, event, asset.file_url)

        deletes: list[str] = []
        monkeypatch.setattr(
            routes, "delete_file", lambda rel: deletes.append(rel),
        )
        res = set_thumbnail(client, space, event, asset.file_url)

        assert res.status_code == 200, res.text
        assert deletes == []


# ---------------------------------------------------------------------------
# Ownership and authorisation
# ---------------------------------------------------------------------------

class TestMediaOwnershipAndAuthorisation:
    def test_an_asset_from_another_collective_is_refused(
        self, client, db, space, make_event, make_space, make_user,
    ):
        other_owner = make_user(role="creator")
        other_space = make_space(creator=other_owner)
        foreign = CreatorMediaAsset(
            id=_uid("ma"), space_id=other_space.id,
            uploaded_by_user_id=other_owner.id, title="Not yours",
            original_filename="x.png", stored_filename="x.png",
            storage_path=f"media/{other_space.slug}/x.png",
            file_url=f"/api/uploads/media/{other_space.slug}/x.png",
            mime_type="image/png", media_type="image",
            file_size_bytes=10, extension="png", status="active",
        )
        db.add(foreign)
        db.flush()

        event = make_event(space=space)
        res = set_thumbnail(client, space, event, foreign.file_url)

        assert res.status_code == 403, res.text
        db.expire_all()
        assert db.get(Event, event.id).thumbnail_url is None

    def test_a_media_key_naming_this_collective_but_no_row_is_404(
        self, client, db, space, make_event,
    ):
        """Not merely "belongs to someone else" — a key that matches
        this Collective's own slug but corresponds to no asset at all
        must not be silently accepted either."""
        event = make_event(space=space)
        fabricated = f"/api/uploads/media/{space.slug}/{uuid.uuid4().hex}_ghost.png"

        res = set_thumbnail(client, space, event, fabricated)

        assert res.status_code == 404, res.text

    def test_an_external_url_is_accepted_unchanged(
        self, client, db, space, make_event,
    ):
        """The Library ownership check is specific to ``media/…`` keys
        — an external URL, the same latitude Pathway and Series covers
        already have, is not a Library claim to verify."""
        event = make_event(space=space)
        res = set_thumbnail(client, space, event, "https://example.com/cover.jpg")
        assert res.status_code == 200, res.text

    def test_a_non_member_cannot_set_it(
        self, db, space, make_event, library_asset, make_user,
    ):
        stranger = make_user()
        real_app.dependency_overrides[get_db] = lambda: db
        real_app.dependency_overrides[get_current_user] = lambda: stranger
        real_app.dependency_overrides[get_creator_user] = lambda: stranger
        real_app.dependency_overrides[get_verified_creator_user] = lambda: stranger
        try:
            c = TestClient(real_app)
            event = make_event(space=space)
            asset = library_asset()
            res = set_thumbnail(c, space, event, asset.file_url)
            assert res.status_code == 403
        finally:
            real_app.dependency_overrides.clear()

    def test_a_creator_of_another_collective_cannot_set_it(
        self, db, space, make_event, library_asset, make_user, make_space,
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
            event = make_event(space=space)
            asset = library_asset()
            res = set_thumbnail(c, space, event, asset.file_url)
            assert res.status_code in (403, 404)
        finally:
            real_app.dependency_overrides.clear()

    def test_a_member_reads_the_library_backed_header(
        self, client, db, space, make_event, library_asset, make_user,
    ):
        """What a creator picks is what an eligible member actually
        sees — the read-side authorisation a Gathering header always
        had (``_authorise_event_thumbnail`` / its ``media/`` mirror)
        still grants it, under the exact same membership rule.

        ``authorize_upload`` raises on refusal and returns plainly on
        success, so the absence of an exception *is* the grant — that
        is the property under test, not its (irrelevant here)
        public-cacheability return value.
        """
        from app.uploads.authorization import authorize_upload

        event = make_event(space=space)
        asset = library_asset()
        set_thumbnail(client, space, event, asset.file_url)

        member = make_user()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()

        authorize_upload(asset.storage_path, member, db)  # must not raise

    def test_a_non_member_is_refused_reading_it(
        self, db, space, make_event, library_asset, make_user,
    ):
        from fastapi import HTTPException
        from app.uploads.authorization import authorize_upload

        event = make_event(space=space)
        asset = library_asset()
        event.thumbnail_url = asset.file_url
        db.flush()

        stranger = make_user()
        with pytest.raises(HTTPException) as exc:
            authorize_upload(asset.storage_path, stranger, db)
        assert exc.value.status_code == 403


# ---------------------------------------------------------------------------
# Draft Step media authorisation — unaffected, and correctly widened
# ---------------------------------------------------------------------------

class TestDraftStepAuthorisationStaysCorrect:
    def test_an_asset_used_only_by_a_draft_step_is_still_refused(
        self, db, space, make_user,
    ):
        """The FC-API-12 guard itself, unaffected by anything here — a
        Gathering never enters the picture for an asset no Gathering
        references."""
        from fastapi import HTTPException
        from app.models.platform import (
            Pathway, PathwayStep, PathwayStepBlock, PathwayType,
            StepBlockType,
        )
        from app.uploads.authorization import authorize_upload

        owner_user = db.query(User).filter(User.id == space.creator_id).one()
        asset = CreatorMediaAsset(
            id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner_user.id,
            title="Draft-only", original_filename="d.png",
            stored_filename="d.png", storage_path=f"media/{space.slug}/d.png",
            file_url=f"/api/uploads/media/{space.slug}/d.png",
            mime_type="image/png", media_type="image",
            file_size_bytes=10, extension="png", status="active",
        )
        db.add(asset)
        pathway = Pathway(
            id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:6]}",
            title="P", pathway_type=PathwayType.guided_experience,
            access_type="free", status="active",
        )
        db.add(pathway)
        db.flush()
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="s", title="S",
            position=0, publication_status="draft",
        )
        db.add(step)
        db.flush()
        db.add(PathwayStepBlock(
            id=_uid("blk"), step_id=step.id, block_type=StepBlockType.image,
            position=0, media_asset_id=asset.id,
        ))
        db.flush()

        with pytest.raises(HTTPException) as exc:
            authorize_upload(asset.storage_path, None, db)  # anonymous
        assert exc.value.status_code in (401, 404)

    def test_a_draft_step_reference_does_not_block_a_published_gathering_reference(
        self, db, space, make_event, make_user,
    ):
        """The gap found on review: an asset used by a draft step
        *and* a published Gathering header must be reachable through
        the Gathering reference, not refused because the step
        reference happens to be unfinished."""
        from app.models.platform import (
            Pathway, PathwayStep, PathwayStepBlock, PathwayType,
            StepBlockType,
        )
        from app.uploads.authorization import authorize_upload

        owner_user = db.query(User).filter(User.id == space.creator_id).one()
        asset = CreatorMediaAsset(
            id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner_user.id,
            title="Shared", original_filename="shared.png",
            stored_filename="shared.png",
            storage_path=f"media/{space.slug}/shared.png",
            file_url=f"/api/uploads/media/{space.slug}/shared.png",
            mime_type="image/png", media_type="image",
            file_size_bytes=10, extension="png", status="active",
        )
        db.add(asset)
        pathway = Pathway(
            id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:6]}",
            title="P", pathway_type=PathwayType.guided_experience,
            access_type="free", status="active",
        )
        db.add(pathway)
        db.flush()
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="s", title="S",
            position=0, publication_status="draft",
        )
        db.add(step)
        db.flush()
        db.add(PathwayStepBlock(
            id=_uid("blk"), step_id=step.id, block_type=StepBlockType.image,
            position=0, media_asset_id=asset.id,
        ))
        event = make_event(space=space)
        event.thumbnail_url = asset.file_url
        db.flush()

        member = make_user()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()

        # Must NOT raise — the draft-step-only refusal must not apply
        # once a published Gathering also claims this key.
        authorize_upload(asset.storage_path, member, db)


# ---------------------------------------------------------------------------
# Storage integrity — replace, remove, failure
# ---------------------------------------------------------------------------

class TestStorageIntegrity:
    def test_replacing_a_library_header_with_an_upload_does_not_delete_the_asset(
        self, client, db, space, make_event, library_asset,
    ):
        from app.core.storage import UPLOAD_DIR
        import io as _io

        event = make_event(space=space)
        asset = library_asset()
        (UPLOAD_DIR / "media" / space.slug).mkdir(parents=True, exist_ok=True)
        (UPLOAD_DIR / asset.storage_path).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        set_thumbnail(client, space, event, asset.file_url)

        res = client.post(
            thumb_url(space, event),
            files={"file": ("new.png", _io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64), "image/png")},
        )
        assert res.status_code == 200, res.text

        assert (UPLOAD_DIR / asset.storage_path).exists(), (
            "the Media Library asset was deleted by an unrelated "
            "Gathering thumbnail replacement"
        )
        db.expire_all()
        assert db.get(CreatorMediaAsset, asset.id) is not None

    def test_replacing_an_upload_with_a_library_image_removes_the_old_upload(
        self, client, db, space, make_event, library_asset,
    ):
        """The opposite direction: a dedicated per-Gathering file,
        once superseded, is cleaned up — it was never shared."""
        import io as _io
        from app.core.storage import UPLOAD_DIR

        event = make_event(space=space)
        up = client.post(
            thumb_url(space, event),
            files={"file": ("orig.png", _io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64), "image/png")},
        )
        assert up.status_code == 200, up.text
        original_url = up.json()["thumbnail_url"]
        original_rel = original_url.removeprefix("/api/uploads/")
        assert (UPLOAD_DIR / original_rel).exists()

        asset = library_asset()
        res = set_thumbnail(client, space, event, asset.file_url)
        assert res.status_code == 200, res.text

        assert not (UPLOAD_DIR / original_rel).exists(), (
            "the superseded direct-upload file was left orphaned"
        )

    def test_removing_a_library_header_does_not_delete_the_asset(
        self, client, db, space, make_event, library_asset,
    ):
        from app.core.storage import UPLOAD_DIR

        event = make_event(space=space)
        asset = library_asset()
        (UPLOAD_DIR / "media" / space.slug).mkdir(parents=True, exist_ok=True)
        (UPLOAD_DIR / asset.storage_path).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        set_thumbnail(client, space, event, asset.file_url)

        res = client.delete(thumb_url(space, event))
        assert res.status_code == 204, res.text

        assert (UPLOAD_DIR / asset.storage_path).exists(), (
            "Remove deleted a Media Library asset's file"
        )
        db.expire_all()
        assert db.get(Event, event.id).thumbnail_url is None
        assert db.get(CreatorMediaAsset, asset.id) is not None

    def test_removing_a_directly_uploaded_header_still_deletes_it(
        self, client, db, space, make_event,
    ):
        """The pre-existing case — a per-Gathering file with no other
        claim on it — still gets cleaned up on Remove."""
        import io as _io
        from app.core.storage import UPLOAD_DIR

        event = make_event(space=space)
        up = client.post(
            thumb_url(space, event),
            files={"file": ("x.png", _io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64), "image/png")},
        )
        rel = up.json()["thumbnail_url"].removeprefix("/api/uploads/")
        assert (UPLOAD_DIR / rel).exists()

        res = client.delete(thumb_url(space, event))
        assert res.status_code == 204

        assert not (UPLOAD_DIR / rel).exists()

    def test_a_failed_write_preserves_the_previous_image(
        self, client, db, space, make_event, library_asset, monkeypatch,
    ):
        event = make_event(space=space)
        first = library_asset("first.png")
        set_thumbnail(client, space, event, first.file_url)

        real_commit = db.commit
        monkeypatch.setattr(
            db, "commit",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        second = library_asset("second.png")
        with pytest.raises(RuntimeError):
            set_thumbnail(client, space, event, second.file_url)

        monkeypatch.setattr(db, "commit", real_commit)
        db.expire_all()
        assert db.get(Event, event.id).thumbnail_url == first.file_url

    def test_existing_direct_uploads_are_unaffected_by_this_feature(
        self, client, db, space, make_event,
    ):
        """The plain upload-a-file path — the one FC-API-12 hardened —
        is untouched by adding the reference-only endpoint beside it."""
        import io as _io

        event = make_event(space=space)
        res = client.post(
            thumb_url(space, event),
            files={"file": ("plain.png", _io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64), "image/png")},
        )
        assert res.status_code == 200, res.text
        assert res.json()["thumbnail_url"].startswith("/api/uploads/event-thumbnails/")


# ---------------------------------------------------------------------------
# Review round 2 — the precise boundary of "a Gathering reference makes
# a shared asset visible"
# ---------------------------------------------------------------------------

class TestGatheringReferenceMustItselfBePublished:
    """The draft-step override only ever excuses a refusal when the
    *other* reference is itself something a member could actually
    reach. An unpublished Gathering makes nothing visible on anyone's
    behalf — it is still being prepared, exactly as invisible through
    its image as it is through ``list_events``, which applies
    ``is_published`` unconditionally before anything else narrows what
    a viewer sees.
    """

    def _shared_draft_asset(self, db, space, owner):
        from app.models.platform import (
            Pathway, PathwayStep, PathwayStepBlock, PathwayType,
            StepBlockType,
        )

        asset = CreatorMediaAsset(
            id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
            title="Shared", original_filename="shared.png",
            stored_filename="shared.png",
            storage_path=f"media/{space.slug}/shared.png",
            file_url=f"/api/uploads/media/{space.slug}/shared.png",
            mime_type="image/png", media_type="image",
            file_size_bytes=10, extension="png", status="active",
        )
        db.add(asset)
        pathway = Pathway(
            id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:6]}",
            title="P", pathway_type=PathwayType.guided_experience,
            access_type="free", status="active",
        )
        db.add(pathway)
        db.flush()
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="s", title="S",
            position=0, publication_status="draft",
        )
        db.add(step)
        db.flush()
        db.add(PathwayStepBlock(
            id=_uid("blk"), step_id=step.id, block_type=StepBlockType.image,
            position=0, media_asset_id=asset.id,
        ))
        db.flush()
        return asset

    def test_an_unpublished_gathering_reference_does_not_excuse_the_draft_step_refusal(
        self, db, space, make_event, make_user, owner,
    ):
        """The scenario raised directly on review: an asset used only
        by a draft step and an *unpublished* Gathering must stay
        refused to an ordinary member — exactly as it would if the
        Gathering reference did not exist at all."""
        from app.uploads.authorization import authorize_upload

        asset = self._shared_draft_asset(db, space, owner)
        event = make_event(space=space, is_published=False)
        event.thumbnail_url = asset.file_url
        db.flush()

        member = make_user()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()

        with pytest.raises(Exception) as exc:
            authorize_upload(asset.storage_path, member, db)
        assert getattr(exc.value, "status_code", None) == 404

    def test_the_same_asset_is_visible_once_the_gathering_is_published(
        self, db, space, make_event, make_user, owner,
    ):
        """The positive case, same fixture: publishing the Gathering
        is what changes the answer — not membership, which was already
        present in the refused case above."""
        from app.uploads.authorization import authorize_upload

        asset = self._shared_draft_asset(db, space, owner)
        event = make_event(space=space, is_published=True)
        event.thumbnail_url = asset.file_url
        db.flush()

        member = make_user()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()

        authorize_upload(asset.storage_path, member, db)  # must not raise

    def test_a_caretaker_still_sees_it_regardless_of_publication(
        self, client, db, space, make_event, owner,
    ):
        """A caretaker's own latitude — seeing their drafts — is
        unaffected by any of this: the Pathway-step branch's
        ``include_draft_steps`` already grants it before the Gathering
        question is ever asked."""
        from app.uploads.authorization import authorize_upload

        asset = self._shared_draft_asset(db, space, owner)
        event = make_event(space=space, is_published=False)
        event.thumbnail_url = asset.file_url
        db.flush()

        authorize_upload(asset.storage_path, owner, db)  # must not raise


class TestAGatheringReferenceSurvivesARefusedPathwayReference:
    """The second gap found on review: when the *same* key is
    referenced by a Pathway the viewer cannot open (paid and unbought,
    most commonly) ``_require_access_to_any_pathway`` raises — and
    used to do so immediately, before the function ever looked at
    whether a Gathering also legitimises the same key. Two independent
    grants must stay independent: a Pathway refusing it is not a
    Gathering refusing it.
    """

    def test_a_published_gathering_reference_is_still_honoured_when_every_pathway_refuses(
        self, db, space, make_event, make_user, owner,
    ):
        from app.models.platform import (
            Pathway, PathwayStep, PathwayStepBlock, PathwayType,
            StepBlockType,
        )
        from app.uploads.authorization import authorize_upload

        asset = CreatorMediaAsset(
            id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
            title="Shared with a paid Pathway", original_filename="p.png",
            stored_filename="p.png",
            storage_path=f"media/{space.slug}/p.png",
            file_url=f"/api/uploads/media/{space.slug}/p.png",
            mime_type="image/png", media_type="image",
            file_size_bytes=10, extension="png", status="active",
        )
        db.add(asset)
        paid_pathway = Pathway(
            id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:6]}",
            title="Paid", pathway_type=PathwayType.guided_experience,
            access_type="one_time", status="active", price_cents=5000,
        )
        db.add(paid_pathway)
        db.flush()
        step = PathwayStep(
            id=_uid("st"), pathway_id=paid_pathway.id, slug="s", title="S",
            position=0, publication_status="published",
        )
        db.add(step)
        db.flush()
        db.add(PathwayStepBlock(
            id=_uid("blk"), step_id=step.id, block_type=StepBlockType.image,
            position=0, media_asset_id=asset.id,
        ))
        event = make_event(space=space, is_published=True)
        event.thumbnail_url = asset.file_url
        db.flush()

        member = make_user()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()

        # The member has not bought the Pathway, so its own reference
        # refuses them — but the Gathering's reference must not be
        # refused along with it.
        authorize_upload(asset.storage_path, member, db)  # must not raise

    def test_is_refused_when_the_gathering_reference_is_also_absent_or_unpublished(
        self, db, space, make_event, make_user, owner,
    ):
        """The control: without a published Gathering to fall back on,
        a refused Pathway reference still refuses — nothing here has
        made the general rule more permissive."""
        from app.models.platform import (
            Pathway, PathwayStep, PathwayStepBlock, PathwayType,
            StepBlockType,
        )
        from app.uploads.authorization import authorize_upload

        asset = CreatorMediaAsset(
            id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
            title="Paid Pathway only", original_filename="q.png",
            stored_filename="q.png",
            storage_path=f"media/{space.slug}/q.png",
            file_url=f"/api/uploads/media/{space.slug}/q.png",
            mime_type="image/png", media_type="image",
            file_size_bytes=10, extension="png", status="active",
        )
        db.add(asset)
        paid_pathway = Pathway(
            id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:6]}",
            title="Paid", pathway_type=PathwayType.guided_experience,
            access_type="one_time", status="active", price_cents=5000,
        )
        db.add(paid_pathway)
        db.flush()
        step = PathwayStep(
            id=_uid("st"), pathway_id=paid_pathway.id, slug="s", title="S",
            position=0, publication_status="published",
        )
        db.add(step)
        db.flush()
        db.add(PathwayStepBlock(
            id=_uid("blk"), step_id=step.id, block_type=StepBlockType.image,
            position=0, media_asset_id=asset.id,
        ))
        db.flush()

        member = make_user()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()

        with pytest.raises(Exception) as exc:
            authorize_upload(asset.storage_path, member, db)
        assert getattr(exc.value, "status_code", None) == 403


class TestCrossCollectiveIsolationForTheEventReference:
    def test_a_gathering_in_another_collective_cannot_vouch_for_this_one(
        self, db, space, make_event, make_user, make_space, owner,
    ):
        """The Event-reference check is scoped by ``space_id`` exactly
        like every other lookup in this module — a same-named key in a
        different Collective's ``media/`` namespace cannot collide
        with this one, and a Gathering in *that* Collective cannot
        vouch for an asset here even if it somehow shared a
        ``thumbnail_url`` string."""
        from app.models.platform import (
            Pathway, PathwayStep, PathwayStepBlock, PathwayType,
            StepBlockType,
        )
        from app.uploads.authorization import authorize_upload

        asset = CreatorMediaAsset(
            id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
            title="Mine", original_filename="r.png",
            stored_filename="r.png",
            storage_path=f"media/{space.slug}/r.png",
            file_url=f"/api/uploads/media/{space.slug}/r.png",
            mime_type="image/png", media_type="image",
            file_size_bytes=10, extension="png", status="active",
        )
        db.add(asset)
        pathway = Pathway(
            id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:6]}",
            title="P", pathway_type=PathwayType.guided_experience,
            access_type="one_time", status="active", price_cents=5000,
        )
        db.add(pathway)
        db.flush()
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="s", title="S",
            position=0, publication_status="published",
        )
        db.add(step)
        db.flush()
        db.add(PathwayStepBlock(
            id=_uid("blk"), step_id=step.id, block_type=StepBlockType.image,
            position=0, media_asset_id=asset.id,
        ))

        # A Gathering in a DIFFERENT Collective, somehow carrying the
        # exact same URL string — the cross-Collective case the check
        # must not honour.
        other_owner = make_user(role="creator")
        other_space = make_space(creator=other_owner)
        foreign_event = make_event(space=other_space, is_published=True)
        foreign_event.thumbnail_url = asset.file_url
        db.flush()

        member = make_user()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()

        # The member has not bought the Pathway, and the only
        # Gathering reference belongs to a different Collective, so
        # this must still refuse.
        with pytest.raises(Exception) as exc:
            authorize_upload(asset.storage_path, member, db)
        assert getattr(exc.value, "status_code", None) == 403
