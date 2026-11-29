"""An image on a public Pathway About page must load for the public.

The defect
----------
The Pathway visibility split made an About page genuinely public for a
``visibility='public'`` Pathway — that was the agreed meaning of
"publicly discoverable". Its *images* stayed member-only, because
``_media_key_is_public_cover`` only ever asked about **cover** fields:
``Space.cover_image_url``, ``Space.logo_url``,
``Pathway.cover_image_url``, ``EventSeries.cover_image_url``. An
``image`` About block points at its asset through
``PathwayAboutBlock.media_asset_id``, which is none of those.

So Life in Full Colour's 🍋 Know Yourself served its About **page** to
anyone and its About **image** to nobody. Verified against production
before the fix: the page answered 200 while
``GET /api/uploads/media/life-in-full-colour/…LIFC_Youtube_thumbnail.png``
answered 401 — and the Pathway *cover* under the identical ``media/``
prefix answered 200 with 3 MB of PNG, which is what proved the delivery
path was fine and the authoriser was the whole story.

The line this must not cross
----------------------------
Step content. ``PathwayStepBlock`` images stay behind
``_check_pathway_access``, entitlement and all. Widening discovery must
never widen access: an About page is the sales pitch, not the thing
being sold. The last class here asserts that in both directions.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import get_current_user, get_optional_user
from app.core.database import get_db
from app.main import app
from app.models.platform import (
    CreatorMediaAsset,
    PathwayAboutBlock,
    Pathway,
    PathwayStep,
    PathwayStepBlock,
    PathwayType,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
    StepBlockType,
)
from app.uploads.authorization import _anonymous_may_read


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_optional_user] = lambda: None
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def as_user(user):
    for dep in (get_current_user, get_optional_user):
        app.dependency_overrides[dep] = lambda u=user: u


def anonymous():
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides[get_optional_user] = lambda: None


@pytest.fixture
def collective(make_space, make_user):
    owner = make_user(role="creator")
    return make_space(creator=owner, is_public=True, status="active"), owner


def make_asset(db, space, owner, *, name="about-image.png"):
    key = f"media/{space.slug}/{uuid.uuid4().hex}_{name}"
    asset = CreatorMediaAsset(
        id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
        title="An About image", original_filename=name,
        stored_filename=name, storage_path=key,
        file_url=f"/api/uploads/{key}", mime_type="image/png",
        media_type="image", file_size_bytes=2048, extension="png",
        status="active",
    )
    db.add(asset)
    db.flush()
    return asset, key


def make_pathway(db, space, *, visibility="public", status="active",
                 access_type="included"):
    p = Pathway(
        id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:8]}",
        title="Know Yourself", pathway_type=PathwayType.guided_experience,
        access_type=access_type, visibility=visibility, status=status,
    )
    db.add(p)
    db.flush()
    return p


def attach_about_image(db, pathway, asset):
    block = PathwayAboutBlock(
        id=_uid("ab"), owner_kind="pathway", owner_id=pathway.id,
        pathway_id=pathway.id, block_type=StepBlockType.image,
        position=0, media_asset_id=asset.id,
    )
    db.add(block)
    db.flush()
    return block


def member(db, space, user, *, status=SpaceMembershipStatus.active):
    row = SpaceMembership(
        id=str(uuid.uuid4()), user_id=user.id, space_id=space.id,
        role=SpaceRole.learner, status=status, source="joined",
    )
    db.add(row)
    db.flush()
    return row


# ---------------------------------------------------------------------------
# The grant
# ---------------------------------------------------------------------------


class TestAnAboutImageOnAPublicPathway:
    def test_a_stranger_may_read_it(self, db, collective):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, visibility="public")
        attach_about_image(db, pathway, asset)
        assert _anonymous_may_read(key, db) is True

    def test_before_the_block_exists_it_is_private(self, db, collective):
        """The grant follows the *reference*, not the prefix. An
        unreferenced Asset Library image is untouched, which is what
        keeps this narrow."""
        space, owner = collective
        _asset, key = make_asset(db, space, owner)
        make_pathway(db, space, visibility="public")
        assert _anonymous_may_read(key, db) is False

    @pytest.mark.parametrize("access_type", [
        "free", "included", "included_with_offer", "one_time", "subscription",
    ])
    def test_every_access_type_gets_its_public_about_image(
        self, db, collective, access_type,
    ):
        """Discovery, not price. A paid Pathway's public sales page needs
        its picture as much as a free one's."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(
            db, space, visibility="public", access_type=access_type)
        attach_about_image(db, pathway, asset)
        assert _anonymous_may_read(key, db) is True


class TestAMembersOnlyPathwayKeepsItsImagesPrivate:
    def test_a_stranger_may_not_read_it(self, db, collective):
        """Its About page 404s a non-member, so its images must not be
        the one part of it that answers."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, visibility="members")
        attach_about_image(db, pathway, asset)
        assert _anonymous_may_read(key, db) is False

    @pytest.mark.parametrize("status", ["draft", "archived"])
    def test_an_unlisted_pathway_keeps_them_private_too(
        self, db, collective, status,
    ):
        """A draft or archived Pathway has no public page, so neither do
        its images."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, visibility="public", status=status)
        attach_about_image(db, pathway, asset)
        assert _anonymous_may_read(key, db) is False

    def test_a_private_collective_keeps_them_private(
        self, db, make_space, make_user,
    ):
        space = make_space(
            creator=make_user(role="creator"), is_public=False, status="active")
        owner = make_user(role="creator")
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, visibility="public")
        attach_about_image(db, pathway, asset)
        assert _anonymous_may_read(key, db) is False

    def test_another_collectives_reference_cannot_unlock_it(
        self, db, make_space, make_user,
    ):
        """The key belongs to the Collective in its path, and only that
        Collective's own surfaces may publish it."""
        owner = make_user(role="creator")
        mine = make_space(creator=owner, is_public=True, status="active")
        theirs = make_space(
            creator=make_user(role="creator"), is_public=True, status="active")
        asset, key = make_asset(db, mine, owner)
        # A Pathway in the *other* Collective references my image.
        foreign = make_pathway(db, theirs, visibility="public")
        attach_about_image(db, foreign, asset)
        assert _anonymous_may_read(key, db) is False


# ---------------------------------------------------------------------------
# The line: discovery is not access
# ---------------------------------------------------------------------------


class TestStepContentIsUntouched:
    def test_a_step_image_is_never_publicly_readable(self, db, collective):
        """Even on a free, publicly discoverable Pathway. Step content is
        entitlement-gated and an About image grant must not reach it."""
        space, owner = collective
        asset, key = make_asset(db, space, owner, name="inside.png")
        pathway = make_pathway(db, space, visibility="public",
                               access_type="free")
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="one", title="One",
            position=0,
        )
        db.add(step)
        db.flush()
        db.add(PathwayStepBlock(
            id=_uid("sb"), step_id=step.id, block_type=StepBlockType.image,
            position=0, media_asset_id=asset.id,
        ))
        db.flush()
        assert _anonymous_may_read(key, db) is False

    def test_an_about_image_grant_does_not_unlock_the_steps(
        self, db, client, collective,
    ):
        """The whole point, end to end: the picture on the sales page is
        public and the content behind it is not."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, visibility="public",
                               access_type="included")
        attach_about_image(db, pathway, asset)
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="one", title="One",
            position=0, content_type="text", content_body="PROTECTED",
        )
        db.add(step)
        db.flush()
        anonymous()
        assert _anonymous_may_read(key, db) is True
        res = client.get(
            f"/api/spaces/{space.slug}/pathways/{pathway.slug}/steps/one")
        assert res.status_code in (401, 403)
        assert "PROTECTED" not in res.text


class TestMembersAreUnaffected:
    def test_a_member_reads_a_members_only_about_image(
        self, db, collective, make_user,
    ):
        """The member-only path is unchanged — this fix only adds an
        anonymous grant, and must not have narrowed anything."""
        from app.uploads.authorization import authorize_upload
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, visibility="members")
        attach_about_image(db, pathway, asset)
        u = make_user()
        member(db, space, u)
        authorize_upload(key, u, db)   # raises if refused

    def test_the_owner_reads_their_own(self, db, collective):
        from app.uploads.authorization import authorize_upload
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, visibility="members")
        attach_about_image(db, pathway, asset)
        authorize_upload(key, owner, db)
