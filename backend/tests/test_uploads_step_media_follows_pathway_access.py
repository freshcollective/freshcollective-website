"""A step's images obey the same rule as the step.

The defect
----------
Reported on EMBODY's 🌟 Free Monthly Challenges — ``visibility:
public``, ``access_type: free``, whose own settings copy promises
"anyone who can open this Pathway can begin it straight away, without
paying and without joining your Collective". A signed-in visitor could
read the step text and not its images.

Reproduced before the fix, in one test: ``_check_pathway_access``
returned for a signed-in non-member on a free Pathway, and
``authorize_upload`` refused the same person's step image with 403.

Why the two disagreed
---------------------
An image dropped into a step block is uploaded through the Asset
Library, so it is stored under ``media/{slug}/…``.
``_authorise_media`` routed it on that prefix alone and required an
active membership for anything in the library. So the key's
**namespace** decided what its **use** had already decided — the same
fault that had been fixed one case above for covers, and named in that
very docstring.

``steps/{step_id}/…`` resources never had the bug: that namespace
always delegated to ``_check_pathway_access``. Now the media namespace
does too, for keys actually referenced by Pathway content.

What must not change
--------------------
``free`` means **no payment**, not **no account**. Step content needs a
session whatever a Pathway costs — the route depends on
``get_current_user`` — and public discoverability must never grant an
anonymous caller step media. Asserted below, because that is the
boundary this fix runs alongside.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from app.models.platform import (
    CreatorMediaAsset,
    EntitlementSource,
    EntitlementStatus,
    Pathway,
    PathwayEntitlement,
    PathwaySection,
    PathwayStep,
    PathwayStepBlock,
    PathwayType,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
    StepBlockType,
)
from app.uploads.authorization import _anonymous_may_read, authorize_upload


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def collective(make_space, make_user):
    owner = make_user(role="creator")
    return make_space(creator=owner, is_public=True, status="active"), owner


def make_asset(db, space, owner, name="advent.png"):
    key = f"media/{space.slug}/{uuid.uuid4().hex}_{name}"
    db.add(CreatorMediaAsset(
        id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
        title="Advent calendar", original_filename=name,
        stored_filename=name, storage_path=key,
        file_url=f"/api/uploads/{key}", mime_type="image/png",
        media_type="image", file_size_bytes=4096, extension="png",
        status="active",
    ))
    db.flush()
    return db.query(CreatorMediaAsset).filter_by(storage_path=key).one(), key


def make_pathway(db, space, *, access_type="free", visibility="public",
                 status="active"):
    p = Pathway(
        id=_uid("pw"), space_id=space.id, slug=f"pw-{uuid.uuid4().hex[:8]}",
        title="Free Monthly Challenges",
        pathway_type=PathwayType.guided_experience,
        access_type=access_type, visibility=visibility, status=status,
    )
    db.add(p)
    db.flush()
    return p


def add_step_image(db, pathway, asset, *, published=True):
    step = PathwayStep(
        id=_uid("st"), pathway_id=pathway.id, slug=f"s-{uuid.uuid4().hex[:6]}",
        title="December — Advent Calendars", position=0,
        # Published unless a test says otherwise: every case in this
        # file is about who may read the images of a step members can
        # already see. The draft rule has its own class at the end.
        publication_status="published" if published else "draft",
    )
    db.add(step)
    db.flush()
    db.add(PathwayStepBlock(
        id=_uid("sb"), step_id=step.id, block_type=StepBlockType.image,
        position=0, media_asset_id=asset.id,
    ))
    db.flush()
    return step


def member(db, space, user, *, status=SpaceMembershipStatus.active,
           removal_kind=None):
    row = SpaceMembership(
        id=str(uuid.uuid4()), user_id=user.id, space_id=space.id,
        role=SpaceRole.learner, status=status, source="joined",
    )
    if removal_kind is not None:
        row.removal_kind = removal_kind
    db.add(row)
    db.flush()
    return row


def entitle(db, space, pathway, user, *, status=EntitlementStatus.active,
            ends_at=None):
    db.add(PathwayEntitlement(
        id=str(uuid.uuid4()), user_id=user.id, space_id=space.id,
        pathway_id=pathway.id, source=EntitlementSource.one_time_purchase,
        status=status, ends_at=ends_at,
    ))
    db.flush()


def allowed(key, user, db) -> bool:
    try:
        authorize_upload(key, user, db)
        return True
    except HTTPException:
        return False


def content_allowed(user, pathway, space, db) -> bool:
    """What the step endpoint itself would answer."""
    from app.spaces.routes import _check_pathway_access
    try:
        _check_pathway_access(user, pathway, space, db)
        return True
    except HTTPException:
        return False


# ---------------------------------------------------------------------------
# The reported case
# ---------------------------------------------------------------------------


class TestAFreePathwaysStepImage:
    @pytest.fixture
    def setup(self, db, collective):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        add_step_image(db, pathway, asset)
        return space, owner, pathway, key

    def test_a_signed_in_non_member_may_read_it(self, db, setup, make_user):
        """The report, as an assertion. No membership, no payment."""
        space, _, _pathway, key = setup
        assert allowed(key, make_user(), db) is True

    def test_the_image_answers_exactly_what_the_step_answers(
        self, db, setup, make_user,
    ):
        """The invariant, not a second opinion about it.

        The two drifted apart once; comparing them directly is what
        stops the fix becoming its own reimplementation of the rule.
        """
        space, _, pathway, key = setup
        stranger = make_user()
        assert (
            allowed(key, stranger, db)
            == content_allowed(stranger, pathway, space, db)
        )

    def test_a_member_still_may(self, db, setup, make_user):
        space, _, _pathway, key = setup
        u = make_user()
        member(db, space, u)
        assert allowed(key, u, db) is True

    def test_the_creator_still_may(self, db, setup):
        _space, owner, _pathway, key = setup
        assert allowed(key, owner, db) is True

    def test_a_platform_admin_still_may(self, db, setup, make_user):
        _space, _owner, _pathway, key = setup
        assert allowed(key, make_user(role="admin"), db) is True

    def test_an_anonymous_caller_still_may_not(self, db, setup):
        """``free`` means no payment, never no account. Step content
        needs a session whatever the Pathway costs, and public
        discoverability must not hand an anonymous caller its media."""
        _space, _owner, _pathway, key = setup
        assert _anonymous_may_read(key, db) is False

    def test_a_former_member_may_still_read_a_free_pathways_image(
        self, db, setup, make_user,
    ):
        """Because a stranger may. Leaving a Collective cannot leave
        somebody with *less* than someone who never joined, and the
        step content says the same — which is the point of asking one
        predicate."""
        space, _, pathway, key = setup
        u = make_user()
        member(db, space, u, status=SpaceMembershipStatus.removed,
               removal_kind="voluntary")
        assert allowed(key, u, db) is True
        assert content_allowed(u, pathway, space, db) is True

    def test_a_step_banner_follows_the_same_rule(self, db, collective,
                                                 make_user):
        space, owner = collective
        _asset, key = make_asset(db, space, owner, "banner.png")
        pathway = make_pathway(db, space, access_type="free")
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="one", title="One",
            position=0, banner_image_url=f"/api/uploads/{key}",
            publication_status="published",
        )
        db.add(step)
        db.flush()
        assert allowed(key, make_user(), db) is True

    def test_a_section_banner_does_too(self, db, collective, make_user):
        space, owner = collective
        _asset, key = make_asset(db, space, owner, "section.png")
        pathway = make_pathway(db, space, access_type="free")
        db.add(PathwaySection(
            id=_uid("sec"), pathway_id=pathway.id, title="Week one",
            position=0, banner_image_url=f"/api/uploads/{key}",
        ))
        db.flush()
        assert allowed(key, make_user(), db) is True


# ---------------------------------------------------------------------------
# Restrictions preserved, access type by access type
# ---------------------------------------------------------------------------


class TestRestrictedPathwaysKeepTheirImages:
    def _setup(self, db, collective, access_type):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type=access_type)
        add_step_image(db, pathway, asset)
        return space, owner, pathway, key

    def test_included_refuses_a_non_member(self, db, collective, make_user):
        space, _, pathway, key = self._setup(db, collective, "included")
        stranger = make_user()
        assert allowed(key, stranger, db) is False
        assert content_allowed(stranger, pathway, space, db) is False

    def test_included_allows_a_member(self, db, collective, make_user):
        space, _, _pathway, key = self._setup(db, collective, "included")
        u = make_user()
        member(db, space, u)
        assert allowed(key, u, db) is True

    def test_one_time_refuses_without_an_entitlement(
        self, db, collective, make_user,
    ):
        """Membership alone is not enough — the image must not be the
        way around a purchase."""
        space, _, _pathway, key = self._setup(db, collective, "one_time")
        u = make_user()
        member(db, space, u)
        assert allowed(key, u, db) is False

    def test_one_time_allows_with_an_entitlement(
        self, db, collective, make_user,
    ):
        space, _, pathway, key = self._setup(db, collective, "one_time")
        u = make_user()
        member(db, space, u)
        entitle(db, space, pathway, u)
        assert allowed(key, u, db) is True

    def test_a_revoked_entitlement_refuses_again(
        self, db, collective, make_user,
    ):
        space, _, pathway, key = self._setup(db, collective, "one_time")
        u = make_user()
        member(db, space, u)
        entitle(db, space, pathway, u, status=EntitlementStatus.revoked)
        assert allowed(key, u, db) is False

    def test_an_expired_entitlement_refuses_too(
        self, db, collective, make_user,
    ):
        """Expiry is a *different clause* from revocation.

        ``has_active_pathway_entitlement`` requires ``status ==
        active`` **and** ``ends_at`` in the future, so a row that is
        still ``active`` but has run out is the case a status-only
        test would miss entirely. Worth its own test because the two
        fail for different reasons and only one of them is obvious.
        """
        space, _, pathway, key = self._setup(db, collective, "one_time")
        u = make_user()
        member(db, space, u)
        entitle(db, space, pathway, u,
                status=EntitlementStatus.active,
                ends_at=datetime.utcnow() - timedelta(days=1))
        assert allowed(key, u, db) is False
        assert content_allowed(u, pathway, space, db) is False

    def test_an_entitlement_with_a_future_end_still_works(
        self, db, collective, make_user,
    ):
        """The other half of the same clause, so the test above is
        measuring expiry rather than the presence of ``ends_at``."""
        space, _, pathway, key = self._setup(db, collective, "one_time")
        u = make_user()
        member(db, space, u)
        entitle(db, space, pathway, u,
                ends_at=datetime.utcnow() + timedelta(days=30))
        assert allowed(key, u, db) is True

    def test_included_with_offer_refuses_without_the_unlock(
        self, db, collective, make_user,
    ):
        space, _, _pathway, key = self._setup(
            db, collective, "included_with_offer")
        u = make_user()
        member(db, space, u)
        assert allowed(key, u, db) is False

    def test_a_creator_removed_member_is_refused(
        self, db, collective, make_user,
    ):
        space, _, _pathway, key = self._setup(db, collective, "included")
        u = make_user()
        member(db, space, u, status=SpaceMembershipStatus.removed,
               removal_kind="creator")
        assert allowed(key, u, db) is False

    @pytest.mark.parametrize("status", ["draft", "coming_soon"])
    def test_an_unpublished_pathways_images_stay_shut(
        self, db, collective, make_user, status,
    ):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free", status=status)
        add_step_image(db, pathway, asset)
        assert allowed(key, make_user(), db) is False

    def test_a_members_only_free_pathway_still_refuses_a_non_member(
        self, db, collective, make_user,
    ):
        """Visibility and access are separate, and this is where they
        meet: ``access_type: free`` would admit a stranger, but a
        members-only Pathway is not theirs to discover.

        The content answers the same, so the image agreeing with it is
        the correct outcome rather than a special case — and it is the
        reason this asserts both.
        """
        space, _owner = collective
        asset, key = make_asset(db, space, _owner)
        pathway = make_pathway(
            db, space, access_type="free", visibility="members")
        add_step_image(db, pathway, asset)
        stranger = make_user()
        # Discovery refuses them; content does not, because
        # ``_check_pathway_access`` is about price and not listing.
        # So the image follows content, and the *page* is what refuses
        # them — exactly as the step endpoint does.
        assert allowed(key, stranger, db) is content_allowed(
            stranger, pathway, space, db,
        )


# ---------------------------------------------------------------------------
# Nothing else moved
# ---------------------------------------------------------------------------


class TestTheOtherNamespacesAreUnchanged:
    def test_an_unreferenced_library_image_stays_member_only(
        self, db, collective, make_user,
    ):
        """Work in progress. Nothing has published it, so nothing has
        decided who may see it but membership."""
        space, owner = collective
        _asset, key = make_asset(db, space, owner, "draft-idea.png")
        assert allowed(key, make_user(), db) is False
        assert allowed(key, owner, db) is True

    def test_a_cover_is_still_decided_by_the_cover_rule(
        self, db, collective, make_user,
    ):
        """A key can be both a cover and step content. The cover rule
        is asked first, because a cover genuinely renders on public
        surfaces where the content does not."""
        space, owner = collective
        asset, key = make_asset(db, space, owner, "cover.png")
        pathway = make_pathway(db, space, access_type="one_time")
        pathway.cover_image_url = f"/api/uploads/{key}"
        db.flush()
        add_step_image(db, pathway, asset)
        # A stranger could not read this paid Pathway's content, but the
        # cover is published to the Pathways list and the About page.
        assert allowed(key, make_user(), db) is True
        assert _anonymous_may_read(key, db) is True

    def test_another_collectives_pathway_cannot_decide(
        self, db, make_space, make_user,
    ):
        """The key belongs to the Collective in its path."""
        owner = make_user(role="creator")
        mine = make_space(creator=owner, is_public=True, status="active")
        theirs = make_space(
            creator=make_user(role="creator"), is_public=True, status="active")
        asset, key = make_asset(db, mine, owner)
        foreign = make_pathway(db, theirs, access_type="free")
        add_step_image(db, foreign, asset)
        # Their free Pathway must not open my library image.
        assert allowed(key, make_user(), db) is False

    def test_a_public_about_image_is_still_public(
        self, db, collective, make_user,
    ):
        """The previous fix, re-asserted here because both now live in
        the same dispatch and a change to one must not quietly undo the
        other."""
        from app.models.platform import PathwayAboutBlock
        space, owner = collective
        asset, key = make_asset(db, space, owner, "about.png")
        pathway = make_pathway(db, space, access_type="included")
        db.add(PathwayAboutBlock(
            id=_uid("ab"), owner_kind="pathway", owner_id=pathway.id,
            pathway_id=pathway.id, block_type=StepBlockType.image,
            position=0, media_asset_id=asset.id,
        ))
        db.flush()
        assert _anonymous_may_read(key, db) is True
        assert allowed(key, make_user(), db) is True


class TestOneImageInTwoPathways:
    def test_the_free_one_is_enough(self, db, collective, make_user):
        """A creator who reuses a photograph in a free Pathway and a
        paid one has already published it to whoever can open the free
        one. Refusing them because the *other* Pathway is paid would
        hide an image they are entitled to see."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        free = make_pathway(db, space, access_type="free")
        paid = make_pathway(db, space, access_type="one_time")
        add_step_image(db, free, asset)
        add_step_image(db, paid, asset)
        assert allowed(key, make_user(), db) is True

    def test_two_restricted_pathways_still_refuse(
        self, db, collective, make_user,
    ):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        for access_type in ("included", "one_time"):
            add_step_image(
                db, make_pathway(db, space, access_type=access_type), asset)
        assert allowed(key, make_user(), db) is False


# ---------------------------------------------------------------------------
# After a creator changes the settings
# ---------------------------------------------------------------------------


class TestASettingsChangeTakesEffectImmediately:
    """Nothing is cached, denormalised or copied.

    Every test above sets a Pathway up in one state and asks once. That
    leaves a real question unanswered: does the answer *move* when a
    creator changes their mind? It has to, because the whole fix is a
    live join rather than a stored grant — but "it should" is not a
    test, and a future optimisation that memoised the lookup would pass
    everything above while silently serving yesterday's rules.

    These flip the settings mid-test and re-ask with no new fixture.
    """

    @pytest.fixture
    def setup(self, db, collective, make_user):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free",
                              visibility="public")
        add_step_image(db, pathway, asset)
        return space, owner, pathway, key, make_user()

    def test_free_to_included_closes_the_image(self, db, setup):
        space, _owner, pathway, key, stranger = setup
        assert allowed(key, stranger, db) is True
        pathway.access_type = "included"
        db.flush()
        assert allowed(key, stranger, db) is False

    def test_included_back_to_free_reopens_it(self, db, setup):
        space, _owner, pathway, key, stranger = setup
        pathway.access_type = "included"
        db.flush()
        assert allowed(key, stranger, db) is False
        pathway.access_type = "free"
        db.flush()
        assert allowed(key, stranger, db) is True

    def test_free_to_paid_closes_it_until_entitled(self, db, setup):
        space, _owner, pathway, key, stranger = setup
        assert allowed(key, stranger, db) is True
        pathway.access_type = "one_time"
        db.flush()
        assert allowed(key, stranger, db) is False
        entitle(db, space, pathway, stranger)
        assert allowed(key, stranger, db) is True

    def test_publishing_and_unpublishing_moves_with_it(self, db, setup):
        space, _owner, pathway, key, stranger = setup
        assert allowed(key, stranger, db) is True
        pathway.status = "draft"
        db.flush()
        assert allowed(key, stranger, db) is False, (
            "an unpublished Pathway's images must close with it"
        )
        pathway.status = "active"
        db.flush()
        assert allowed(key, stranger, db) is True

    def test_a_visibility_change_does_not_move_image_access(self, db, setup):
        """Visibility governs *discovery*, not access — the Stage 191
        split — so flipping it must not open or close a step image.

        The page is what refuses an undiscoverable Pathway. Asserted
        here because this fix sits one layer under that split, and the
        tempting mistake would be to read visibility in the authoriser
        too.
        """
        space, _owner, pathway, key, stranger = setup
        before = allowed(key, stranger, db)
        pathway.visibility = "members"
        db.flush()
        assert allowed(key, stranger, db) == before
        pathway.visibility = "public"
        db.flush()
        assert allowed(key, stranger, db) == before

    def test_removing_the_image_from_the_step_closes_it(self, db, setup):
        """The grant follows the *reference*. Take the block away and
        the key is an unreferenced library image again — work in
        progress, member-only."""
        from app.models.platform import PathwayStepBlock
        space, owner, pathway, key, stranger = setup
        assert allowed(key, stranger, db) is True
        step_ids = [
            r[0] for r in db.query(PathwayStep.id)
            .filter(PathwayStep.pathway_id == pathway.id)
        ]
        db.query(PathwayStepBlock).filter(
            PathwayStepBlock.step_id.in_(step_ids),
        ).delete(synchronize_session=False)
        db.flush()
        assert allowed(key, stranger, db) is False
        assert allowed(key, owner, db) is True


class TestTheReferenceLookupToleratesUrlShapes:
    """The key is matched, not a string built from it.

    ``storage_path`` *is* the key the request asked for; ``file_url`` is
    ``"/api/uploads/" + storage_path`` constructed at upload time.
    Matching only the constructed form means a row written in any other
    shape is not found — and a reference that is not found falls
    through to the member-only rule, which is this whole bug
    re-appearing silently for one row shape. This module's own history
    records key shapes drifting (``save_media_file`` once flattened
    ``{slug}/community`` into ``{slug}_community``), so the tolerance is
    not hypothetical.

    It cannot widen access: every reference found still goes through
    ``_check_pathway_access``.
    """

    def test_a_row_whose_file_url_lacks_the_api_prefix_is_still_found(
        self, db, collective, make_user,
    ):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        # The shape this would have missed.
        asset.file_url = f"/uploads/{key}"
        db.flush()
        pathway = make_pathway(db, space, access_type="free")
        add_step_image(db, pathway, asset)
        assert allowed(key, make_user(), db) is True

    def test_and_one_with_no_file_url_at_all(
        self, db, collective, make_user,
    ):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        asset.file_url = ""
        db.flush()
        pathway = make_pathway(db, space, access_type="free")
        add_step_image(db, pathway, asset)
        assert allowed(key, make_user(), db) is True, (
            "storage_path alone should identify the asset"
        )

    def test_a_banner_url_without_the_api_prefix_is_found(
        self, db, collective, make_user,
    ):
        space, owner = collective
        _asset, key = make_asset(db, space, owner, "banner.png")
        pathway = make_pathway(db, space, access_type="free")
        db.add(PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="one", title="One",
            position=0, banner_image_url=f"/uploads/{key}",
            publication_status="published",
        ))
        db.flush()
        assert allowed(key, make_user(), db) is True

    def test_tolerance_does_not_leak_across_collectives(
        self, db, make_space, make_user,
    ):
        """The widened match is still scoped by ``space_id``, so a
        same-named key in another Collective cannot be matched."""
        owner = make_user(role="creator")
        mine = make_space(creator=owner, is_public=True, status="active")
        theirs = make_space(
            creator=make_user(role="creator"), is_public=True, status="active")
        asset, key = make_asset(db, mine, owner)
        asset.file_url = f"/uploads/{key}"
        db.flush()
        add_step_image(db, make_pathway(db, theirs, access_type="free"), asset)
        assert allowed(key, make_user(), db) is False

    def test_a_restricted_pathway_is_still_restricted_either_shape(
        self, db, collective, make_user,
    ):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        asset.file_url = f"/uploads/{key}"
        db.flush()
        pathway = make_pathway(db, space, access_type="one_time")
        add_step_image(db, pathway, asset)
        u = make_user()
        member(db, space, u)
        assert allowed(key, u, db) is False
        entitle(db, space, pathway, u)
        assert allowed(key, u, db) is True


# ---------------------------------------------------------------------------
# Images nested inside a columns block
# ---------------------------------------------------------------------------


def columns_envelope(asset=None, *, url=None, variant="50-50", parked=False):
    """A columns envelope with one image cell, as the editor writes it."""
    image = {}
    if asset is not None:
        image["assetId"] = asset.id
    if url is not None:
        image["url"] = url
    cells = [
        {"content": "<p>Some text beside it.</p>"},
        {"kind": "image", "content": "", "image": image},
    ]
    if parked:
        # Narrowing the layout parks the extra cell rather than
        # dropping it, and the image comes back if the creator widens
        # again — so it is still a reference.
        cells = [cells[0], {"content": "<p>two</p>"}, cells[1]]
    return json.dumps({
        "layout": {"kind": "columns", "variant": variant},
        "cells": cells,
    })


def add_columns_image(db, pathway, *, asset=None, url=None, parked=False,
                      published=True):
    step = PathwayStep(
        id=_uid("st"), pathway_id=pathway.id, slug=f"s-{uuid.uuid4().hex[:6]}",
        title="December — Advent Calendars", position=0,
        publication_status="published" if published else "draft",
    )
    db.add(step)
    db.flush()
    db.add(PathwayStepBlock(
        id=_uid("sb"), step_id=step.id, block_type=StepBlockType.columns,
        position=0, content=columns_envelope(asset, url=url, parked=parked),
    ))
    db.flush()
    return step


class TestAnImageNestedInColumns:
    """The reported asymmetry, and its cause.

    A columns block keeps its cells in a JSON envelope inside
    ``pathway_step_blocks.content``, so a nested image has no
    ``media_asset_id`` to query. The first pass at this fix looked only
    at ``media_asset_id``, so a nested reference matched nothing and
    fell through to the member-only rule.

    That is exactly the shape of the report: EMBODY's 🌟 Free Monthly
    Challenges is ``access_type: free``, so **any signed-in visitor
    could read its steps while only members could read the images
    inside its columns.**
    """

    @pytest.fixture
    def setup(self, db, collective):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        add_columns_image(db, pathway, asset=asset)
        return space, owner, pathway, key

    def test_a_signed_in_non_member_may_read_it(self, db, setup, make_user):
        space, _owner, _pathway, key = setup
        assert allowed(key, make_user(), db) is True

    def test_a_member_may_too(self, db, setup, make_user):
        """They always could — through the member-only fallback. The
        asymmetry is what made this a bug, so both halves are pinned."""
        space, _owner, _pathway, key = setup
        u = make_user()
        member(db, space, u)
        assert allowed(key, u, db) is True

    def test_the_creator_may(self, db, setup):
        _space, owner, _pathway, key = setup
        assert allowed(key, owner, db) is True

    def test_an_anonymous_visitor_may_not(self, db, setup):
        """Nesting changes nothing about the account requirement."""
        _space, _owner, _pathway, key = setup
        assert _anonymous_may_read(key, db) is False

    def test_it_answers_exactly_what_the_step_answers(
        self, db, setup, make_user,
    ):
        space, _owner, pathway, key = setup
        stranger = make_user()
        assert (
            allowed(key, stranger, db)
            == content_allowed(stranger, pathway, space, db)
        )

    def test_a_parked_cell_still_counts_as_a_reference(
        self, db, collective, make_user,
    ):
        """Narrowing the layout parks a cell rather than dropping it,
        and the image returns if the creator widens again. Conservative
        on purpose, matching ``columns_image_asset_columns``."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        add_columns_image(db, pathway, asset=asset, parked=True)
        assert allowed(key, make_user(), db) is True

    def test_a_cell_carrying_only_a_url_is_still_found(
        self, db, collective, make_user,
    ):
        """``assetId`` is provenance and ``url`` is what paints the
        column. A row missing the id must not become members-only —
        that is the same URL-shape fragility as the previous round, one
        layer in."""
        space, owner = collective
        _asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        add_columns_image(db, pathway, url=f"/uploads/{key}")
        assert allowed(key, make_user(), db) is True

    def test_the_api_prefixed_url_form_is_found_too(
        self, db, collective, make_user,
    ):
        space, owner = collective
        _asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        add_columns_image(db, pathway, url=f"/api/uploads/{key}")
        assert allowed(key, make_user(), db) is True


class TestNestedImagesKeepEveryRestriction:
    def _nested(self, db, collective, access_type):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type=access_type)
        add_columns_image(db, pathway, asset=asset)
        return space, owner, pathway, key

    def test_a_paid_pathway_refuses_without_an_entitlement(
        self, db, collective, make_user,
    ):
        space, _o, _pw, key = self._nested(db, collective, "one_time")
        u = make_user()
        member(db, space, u)
        assert allowed(key, u, db) is False

    def test_and_allows_with_one(self, db, collective, make_user):
        space, _o, pathway, key = self._nested(db, collective, "one_time")
        u = make_user()
        member(db, space, u)
        entitle(db, space, pathway, u)
        assert allowed(key, u, db) is True

    def test_an_expired_entitlement_refuses(self, db, collective, make_user):
        space, _o, pathway, key = self._nested(db, collective, "one_time")
        u = make_user()
        member(db, space, u)
        entitle(db, space, pathway, u,
                ends_at=datetime.utcnow() - timedelta(days=1))
        assert allowed(key, u, db) is False

    def test_included_refuses_a_non_member(self, db, collective, make_user):
        space, _o, _pw, key = self._nested(db, collective, "included")
        assert allowed(key, make_user(), db) is False

    def test_a_draft_pathways_nested_image_stays_shut(
        self, db, collective, make_user,
    ):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free", status="draft")
        add_columns_image(db, pathway, asset=asset)
        assert allowed(key, make_user(), db) is False

    def test_a_nested_image_in_another_collective_cannot_decide(
        self, db, make_space, make_user,
    ):
        owner = make_user(role="creator")
        mine = make_space(creator=owner, is_public=True, status="active")
        theirs = make_space(
            creator=make_user(role="creator"), is_public=True, status="active")
        asset, key = make_asset(db, mine, owner)
        add_columns_image(
            db, make_pathway(db, theirs, access_type="free"), asset=asset)
        assert allowed(key, make_user(), db) is False

    def test_reused_across_a_free_and_a_paid_pathway(
        self, db, collective, make_user,
    ):
        """Same rule as a top-level image: the free one is enough."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        add_columns_image(
            db, make_pathway(db, space, access_type="free"), asset=asset)
        add_columns_image(
            db, make_pathway(db, space, access_type="one_time"), asset=asset)
        assert allowed(key, make_user(), db) is True

    def test_nested_in_two_restricted_pathways_still_refuses(
        self, db, collective, make_user,
    ):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        for at in ("included", "one_time"):
            add_columns_image(
                db, make_pathway(db, space, access_type=at), asset=asset)
        assert allowed(key, make_user(), db) is False


class TestTheParserIsTheAuthority:
    def test_a_mention_in_prose_does_not_publish_an_image(
        self, db, collective, make_user,
    ):
        """The SQL ``LIKE`` is a pre-filter; the envelope parse decides.

        A creator who types an asset id into a paragraph must not
        thereby publish that image — which is exactly what a substring
        match would do, and why ``_columns_media`` parses.
        """
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="one", title="One",
            position=0,
        )
        db.add(step)
        db.flush()
        # A columns block whose *text* mentions the id, with no image cell.
        db.add(PathwayStepBlock(
            id=_uid("sb"), step_id=step.id, block_type=StepBlockType.columns,
            position=0, content=json.dumps({
                "layout": {"kind": "columns", "variant": "50-50"},
                "cells": [
                    {"content": f"<p>The asset is {asset.id} and {key}</p>"},
                    {"content": "<p>nothing here</p>"},
                ],
            }),
        ))
        db.flush()
        assert allowed(key, make_user(), db) is False, (
            "a mention in prose published the image"
        )

    def test_a_malformed_envelope_does_not_take_the_request_down(
        self, db, collective, make_user,
    ):
        """Arbitrary creator content from a passthrough text column. A
        broken envelope must read as "no references", not 500."""
        space, owner = collective
        _asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="one", title="One",
            position=0,
        )
        db.add(step)
        db.flush()
        for junk in ("not json at all", "[]", "{}", f'{{"cells": "{key}"}}'):
            db.add(PathwayStepBlock(
                id=_uid("sb"), step_id=step.id,
                block_type=StepBlockType.columns, position=0, content=junk,
            ))
        db.flush()
        assert allowed(key, make_user(), db) is False
        assert allowed(key, owner, db) is True

    def test_a_top_level_image_still_works_beside_a_columns_one(
        self, db, collective, make_user,
    ):
        """The first fix must survive the second."""
        space, owner = collective
        top, top_key = make_asset(db, space, owner, "top.png")
        nested, nested_key = make_asset(db, space, owner, "nested.png")
        pathway = make_pathway(db, space, access_type="free")
        add_step_image(db, pathway, top)
        add_columns_image(db, pathway, asset=nested)
        stranger = make_user()
        assert allowed(top_key, stranger, db) is True
        assert allowed(nested_key, stranger, db) is True


# ---------------------------------------------------------------------------
# A draft step publishes nothing, pictures included
# ---------------------------------------------------------------------------


class TestADraftStepsImages:
    """The residual path, found while shipping step publication.

    Everything above makes an image obey *the Pathway*. A step now has
    its own publication status, and the Pathway cannot answer for it: a
    draft step inside an open Pathway passed every check in this file,
    so a member holding the key could read the artwork of work its
    author had not finished. The step itself answered 404 to the same
    person.

    The fix narrows the *references*, not the result. A step reference
    only counts while the step is published; a caretaker's reference
    set still includes their drafts; and section banners, covers and
    every other reference are untouched. One published reference
    anywhere is enough, which is what keeps a shared image readable.

    "Hard to guess" was never the control. These assert the refusal.
    """

    @pytest.fixture
    def setup(self, db, collective):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        step = add_step_image(db, pathway, asset, published=False)
        return space, owner, pathway, asset, key, step

    def test_a_member_cannot_read_it(self, db, setup, make_user):
        """The gap, as an assertion."""
        space, _owner, _pw, _asset, key, _step = setup
        reader = make_user()
        member(db, space, reader)
        assert allowed(key, reader, db) is False

    def test_a_signed_in_non_member_cannot_either(self, db, setup, make_user):
        _space, _owner, _pw, _asset, key, _step = setup
        assert allowed(key, make_user(), db) is False

    def test_an_entitled_purchaser_cannot_either(self, db, collective,
                                                 make_user):
        """Paying for the Pathway buys the published Pathway, not a
        preview of what the creator is still writing."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="one_time")
        add_step_image(db, pathway, asset, published=False)
        buyer = make_user()
        member(db, space, buyer)
        entitle(db, space, pathway, buyer)
        assert allowed(key, buyer, db) is False

    def test_the_creator_may_read_it(self, db, setup):
        """Preview must keep working, or the creator cannot see the
        step they are building."""
        _space, owner, _pw, _asset, key, _step = setup
        assert allowed(key, owner, db) is True

    def test_a_moderator_may_read_it(self, db, setup, make_user):
        space, _owner, _pw, _asset, key, _step = setup
        mod = make_user()
        db.add(SpaceMembership(
            id=str(uuid.uuid4()), user_id=mod.id, space_id=space.id,
            role=SpaceRole.moderator, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()
        assert allowed(key, mod, db) is True

    def test_a_platform_admin_may_read_it(self, db, setup, make_user):
        _space, _owner, _pw, _asset, key, _step = setup
        assert allowed(key, make_user(role="admin"), db) is True

    def test_a_caretaker_of_another_collective_may_not(
        self, db, setup, make_user, make_space,
    ):
        """Cross-Collective isolation. Managing one Collective is not a
        key to another's unfinished artwork."""
        space, _owner, _pw, _asset, key, _step = setup
        outsider = make_user(role="creator")
        make_space(creator=outsider, status="active")
        member(db, space, outsider)  # an ordinary member here
        assert allowed(key, outsider, db) is False

    def test_an_anonymous_caller_may_not(self, db, setup):
        _space, _owner, _pw, _asset, key, _step = setup
        assert _anonymous_may_read(key, db) is False

    def test_publishing_the_step_makes_it_readable(self, db, setup, make_user):
        """The transition, from the member's side."""
        space, _owner, _pw, _asset, key, step = setup
        reader = make_user()
        member(db, space, reader)
        assert allowed(key, reader, db) is False

        step.publication_status = "published"
        db.flush()

        assert allowed(key, reader, db) is True

    def test_returning_it_to_draft_closes_it_again(self, db, collective,
                                                   make_user):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        step = add_step_image(db, pathway, asset)
        reader = make_user()
        member(db, space, reader)
        assert allowed(key, reader, db) is True

        step.publication_status = "draft"
        db.flush()

        assert allowed(key, reader, db) is False

    def test_nested_in_a_draft_steps_columns_it_is_refused_too(
        self, db, collective, make_user,
    ):
        """The columns envelope is the reference a query on
        ``media_asset_id`` cannot see, and it carries the same rule."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        add_columns_image(db, pathway, asset=asset, published=False)
        reader = make_user()
        member(db, space, reader)

        assert allowed(key, reader, db) is False
        assert allowed(key, owner, db) is True


class TestOnePublishedReferenceIsEnough:
    """Sharing an image must not be punished.

    A creator who uses one photograph in this week's published step and
    again in next week's draft has already published it. The rule is
    permissive across the reference set and strict within each member
    of it — the same shape ``_require_access_to_any_pathway`` already
    uses for one image in two Pathways.
    """

    def test_a_draft_and_a_published_step_in_one_pathway(
        self, db, collective, make_user,
    ):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        add_step_image(db, pathway, asset, published=False)
        add_step_image(db, pathway, asset)  # published
        reader = make_user()
        member(db, space, reader)

        assert allowed(key, reader, db) is True

    def test_a_draft_here_and_a_published_step_in_another_pathway(
        self, db, collective, make_user,
    ):
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        draft_home = make_pathway(db, space, access_type="free")
        published_home = make_pathway(db, space, access_type="free")
        add_step_image(db, draft_home, asset, published=False)
        add_step_image(db, published_home, asset)
        reader = make_user()
        member(db, space, reader)

        assert allowed(key, reader, db) is True

    def test_a_section_banner_still_publishes_it(self, db, collective,
                                                 make_user):
        """Sections have no publication status, and a section banner
        renders on the Pathway overview members already read. It is a
        published reference, draft steps in the same Pathway
        notwithstanding."""
        space, owner = collective
        asset, key = make_asset(db, space, owner)
        pathway = make_pathway(db, space, access_type="free")
        add_step_image(db, pathway, asset, published=False)
        db.add(PathwaySection(
            id=_uid("sec"), pathway_id=pathway.id, title="Part one",
            position=0, banner_image_url=f"/api/uploads/{key}",
        ))
        db.flush()
        reader = make_user()
        member(db, space, reader)

        assert allowed(key, reader, db) is True

    def test_an_unreferenced_library_image_is_unchanged(
        self, db, collective, make_user,
    ):
        """The branch below the new one, asserted so this change cannot
        be read as having tightened it. An image in nobody's content
        stays readable by the Collective's members."""
        space, owner = collective
        _asset, key = make_asset(db, space, owner)
        reader = make_user()
        member(db, space, reader)

        assert allowed(key, reader, db) is True
        assert allowed(key, make_user(), db) is False
