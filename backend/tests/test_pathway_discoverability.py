"""Who may *discover* a Pathway, asked separately from what it costs.

The decision
------------
``access_type`` was carrying two jobs, and the two had drifted apart in
opposite directions. Its Creator Studio label for ``included`` read
"Members only — only signed-in members of this Collective can **see** or
begin this Pathway", while in production every About page answered 200
to anyone; its label for ``free`` read "Public", conflating costs-nothing
with visible-to-strangers. One column could not honour both readings, so
migration 191 split them: ``Pathway.visibility`` is ``public`` or
``members`` and decides discovery; ``access_type`` plus membership plus
entitlements still decide access, untouched.

The invariant these tests exist to protect
------------------------------------------
**Visibility grants nothing.** Every widening of discovery must leave
access exactly where it was. A ``public`` paid Pathway is still refused
to a non-purchaser, and a ``members`` Pathway shown to a member still
needs their entitlement before a step opens. The class at the bottom
asserts that in both directions, because it is the one way this feature
could do real harm.

Defaults
--------
``public``, for every existing row. Every published Pathway was
discoverable before this column existed — the listing filter read
``status`` alone — so the default is the no-op. Defaulting to ``members``
to match the old ``included`` label would have silently removed public
reach from live Collectives, which is a product decision and not a
migration's to make.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import (
    get_current_user, get_optional_user, get_verified_current_user,
)
from app.core.database import get_db
from app.main import app
from app.models.platform import (
    EntitlementSource,
    EntitlementStatus,
    Pathway,
    PathwayEntitlement,
    PathwayStep,
    PathwayType,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)
from app.spaces import pathway_visibility as pv

SECRET = "STEP-BODY-THAT-DISCOVERY-MUST-NEVER-UNLOCK"


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_optional_user] = lambda: None
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def as_user(user):
    for dep in (get_current_user, get_optional_user, get_verified_current_user):
        app.dependency_overrides[dep] = lambda u=user: u


def anonymous():
    for dep in (get_current_user, get_verified_current_user):
        app.dependency_overrides.pop(dep, None)
    app.dependency_overrides[get_optional_user] = lambda: None


def make_pathway(db, space, *, access_type="free", visibility="public",
                 status="active", title="A Pathway"):
    p = Pathway(
        id=f"pw_{uuid.uuid4().hex[:12]}", space_id=space.id,
        slug=f"pw-{uuid.uuid4().hex[:8]}", title=title,
        pathway_type=PathwayType.guided_experience,
        access_type=access_type, visibility=visibility, status=status,
    )
    db.add(p)
    db.flush()
    db.add(PathwayStep(
        publication_status="published",
        id=str(uuid.uuid4()), pathway_id=p.id, slug="one", title="One",
        position=0, content_type="text", content_body=SECRET,
    ))
    db.flush()
    return p


def member(db, space, user, *, status=SpaceMembershipStatus.active,
           role=SpaceRole.learner, removal_kind=None):
    row = SpaceMembership(
        id=str(uuid.uuid4()), user_id=user.id, space_id=space.id,
        role=role, status=status, source="joined",
    )
    if removal_kind is not None:
        row.removal_kind = removal_kind
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def collective(make_space, make_user):
    owner = make_user(role="creator")
    return make_space(creator=owner, is_public=True, status="active"), owner


def slugs(res):
    assert res.status_code == 200, res.text
    return {p["slug"] for p in res.json()}


# ---------------------------------------------------------------------------
# The vocabulary and its defaults
# ---------------------------------------------------------------------------


class TestTheVocabulary:
    def test_the_two_visibilities(self):
        assert pv.VISIBILITIES == ("public", "members")

    @pytest.mark.parametrize("bad", ["", "PUBLIC ", "private", "free", None, 3])
    def test_unknown_values_are_refused_on_write(self, bad):
        with pytest.raises(pv.PathwayVisibilityError):
            pv.validate_visibility(bad)

    def test_valid_values_round_trip(self):
        assert pv.validate_visibility(" public ") == "public"
        assert pv.validate_visibility("members") == "members"

    @pytest.mark.parametrize("stored", [None, "", "nonsense", 7])
    def test_an_unreadable_stored_value_stays_discoverable(self, stored):
        """Fails *open* on discovery, deliberately — the opposite
        direction from an access check. A bad byte here costs an
        unwanted listing; a bad byte in an access check would cost
        content, which is why that one raises instead."""
        assert pv.resolve_visibility(stored) == "public"

    def test_a_new_pathway_defaults_to_public(self, db, collective):
        space, _ = collective
        p = Pathway(
            id=f"pw_{uuid.uuid4().hex[:12]}", space_id=space.id,
            slug=f"pw-{uuid.uuid4().hex[:8]}", title="Defaulted",
            pathway_type=PathwayType.guided_experience, access_type="free",
            status="active",
        )
        db.add(p)
        db.flush()
        db.refresh(p)
        assert p.visibility == "public", (
            "the column default is what preserves every existing Pathway's "
            "discoverability"
        )


# ---------------------------------------------------------------------------
# Public listings
# ---------------------------------------------------------------------------


class TestPublicListings:
    def test_a_public_pathway_is_listed_to_a_stranger(
        self, db, client, collective,
    ):
        space, _ = collective
        p = make_pathway(db, space, visibility="public")
        anonymous()
        assert p.slug in slugs(client.get(f"/api/spaces/{space.slug}/pathways"))

    def test_a_members_only_pathway_is_not(self, db, client, collective):
        space, _ = collective
        shown = make_pathway(db, space, visibility="public")
        hidden = make_pathway(db, space, visibility="members")
        anonymous()
        got = slugs(client.get(f"/api/spaces/{space.slug}/pathways"))
        assert shown.slug in got
        assert hidden.slug not in got

    def test_nor_to_a_signed_in_non_member(
        self, db, client, collective, make_user,
    ):
        """An account is not a relationship. This is the case a
        frontend-only filter would have missed."""
        space, _ = collective
        hidden = make_pathway(db, space, visibility="members")
        as_user(make_user())
        assert hidden.slug not in slugs(
            client.get(f"/api/spaces/{space.slug}/pathways"))

    def test_an_active_member_sees_it(self, db, client, collective, make_user):
        space, _ = collective
        hidden = make_pathway(db, space, visibility="members")
        u = make_user()
        member(db, space, u)
        as_user(u)
        assert hidden.slug in slugs(
            client.get(f"/api/spaces/{space.slug}/pathways"))

    @pytest.mark.parametrize("removal_kind", ["voluntary", "creator"])
    def test_a_former_member_stops_seeing_it(
        self, db, client, collective, make_user, removal_kind,
    ):
        space, _ = collective
        hidden = make_pathway(db, space, visibility="members")
        u = make_user()
        member(db, space, u, status=SpaceMembershipStatus.removed,
               removal_kind=removal_kind)
        as_user(u)
        assert hidden.slug not in slugs(
            client.get(f"/api/spaces/{space.slug}/pathways"))

    def test_a_paused_member_stops_seeing_it(
        self, db, client, collective, make_user,
    ):
        space, _ = collective
        hidden = make_pathway(db, space, visibility="members")
        u = make_user()
        member(db, space, u, status=SpaceMembershipStatus.paused)
        as_user(u)
        assert hidden.slug not in slugs(
            client.get(f"/api/spaces/{space.slug}/pathways"))

    def test_the_owner_sees_it(self, db, client, collective):
        """Creator preview and management, unchanged."""
        space, owner = collective
        hidden = make_pathway(db, space, visibility="members")
        as_user(owner)
        assert hidden.slug in slugs(
            client.get(f"/api/spaces/{space.slug}/pathways"))

    def test_a_platform_admin_sees_it(
        self, db, client, collective, make_user,
    ):
        space, _ = collective
        hidden = make_pathway(db, space, visibility="members")
        as_user(make_user(role="admin"))
        assert hidden.slug in slugs(
            client.get(f"/api/spaces/{space.slug}/pathways"))

    def test_the_anonymous_explore_count_excludes_it(
        self, db, client, collective,
    ):
        """Counting it would advertise its existence on Explore — the
        same fault the draft count had, in a new column."""
        space, _ = collective
        make_pathway(db, space, visibility="public")
        make_pathway(db, space, visibility="members")
        anonymous()
        cards = client.get("/api/public/spaces")
        assert cards.status_code == 200
        card = next((c for c in cards.json() if c["slug"] == space.slug), None)
        assert card is not None, "the Collective should be publicly listed"
        assert card["pathway_count"] == 1


# ---------------------------------------------------------------------------
# About pages and direct URLs
# ---------------------------------------------------------------------------


class TestAboutPagesAndDirectUrls:
    """The slug is not a credential."""

    def _urls(self, space, p):
        base = f"/api/spaces/{space.slug}/pathways/{p.slug}"
        return [base, f"{base}/overview", f"{base}/about-blocks"]

    def test_a_public_pathway_is_readable_by_a_stranger(
        self, db, client, collective,
    ):
        """Including a paid one — a public sales page is the point."""
        space, _ = collective
        p = make_pathway(db, space, access_type="one_time", visibility="public")
        anonymous()
        res = client.get(f"/api/spaces/{space.slug}/pathways/{p.slug}/overview")
        assert res.status_code == 200
        assert res.json()["title"] == p.title
        assert SECRET not in res.text, "a preview must never carry step bodies"

    def test_a_members_only_pathway_404s_to_a_stranger(
        self, db, client, collective,
    ):
        space, _ = collective
        p = make_pathway(db, space, visibility="members")
        anonymous()
        for url in self._urls(space, p):
            res = client.get(url)
            assert res.status_code in (401, 404), f"{url} → {res.status_code}"
            assert SECRET not in res.text

    def test_and_to_a_signed_in_non_member(
        self, db, client, collective, make_user,
    ):
        space, _ = collective
        p = make_pathway(db, space, visibility="members")
        as_user(make_user())
        for url in self._urls(space, p):
            res = client.get(url)
            assert res.status_code == 404, f"{url} → {res.status_code}"
            assert SECRET not in res.text

    def test_404_not_403_so_existence_is_not_confirmed(
        self, db, client, collective, make_user,
    ):
        """Matching ``_get_space_visible_to``: a 403 would tell a
        stranger the slug names something real."""
        space, _ = collective
        p = make_pathway(db, space, visibility="members")
        as_user(make_user())
        res = client.get(f"/api/spaces/{space.slug}/pathways/{p.slug}/overview")
        assert res.status_code == 404

    def test_a_member_may_read_it(self, db, client, collective, make_user):
        space, _ = collective
        p = make_pathway(db, space, visibility="members")
        u = make_user()
        member(db, space, u)
        as_user(u)
        res = client.get(f"/api/spaces/{space.slug}/pathways/{p.slug}/overview")
        assert res.status_code == 200
        assert res.json()["title"] == p.title

    def test_the_collective_payload_omits_it_for_a_non_member(
        self, db, client, collective, make_user,
    ):
        """``SpaceResponse`` serialises the ``Space.pathways``
        relationship wholesale, which is how draft Pathways once
        travelled to anonymous callers. Same path, new column."""
        space, _ = collective
        shown = make_pathway(db, space, visibility="public")
        hidden = make_pathway(db, space, visibility="members")
        as_user(make_user())
        res = client.get(f"/api/spaces/{space.slug}")
        assert res.status_code == 200
        got = {p["slug"] for p in res.json().get("pathways", [])}
        assert shown.slug in got
        assert hidden.slug not in got


# ---------------------------------------------------------------------------
# The invariant: discovery is not entitlement
# ---------------------------------------------------------------------------


class TestVisibilityGrantsNothing:
    """Both directions. This is the one way the feature could do harm."""

    def test_making_a_paid_pathway_public_does_not_unlock_it(
        self, db, client, collective, make_user,
    ):
        space, _ = collective
        p = make_pathway(db, space, access_type="one_time", visibility="public")
        u = make_user()
        member(db, space, u)
        as_user(u)
        res = client.get(
            f"/api/spaces/{space.slug}/pathways/{p.slug}/steps/one")
        assert res.status_code == 403
        assert SECRET not in res.text

    def test_a_public_members_pathway_still_needs_membership(
        self, db, client, collective, make_user,
    ):
        """``visibility='public'`` on an ``included`` Pathway means a
        stranger may read the About page. It does not make them a
        member."""
        space, _ = collective
        p = make_pathway(db, space, access_type="included", visibility="public")
        as_user(make_user())
        res = client.get(
            f"/api/spaces/{space.slug}/pathways/{p.slug}/steps/one")
        assert res.status_code == 403
        assert SECRET not in res.text

    def test_making_a_free_pathway_members_only_does_not_revoke_entitlement(
        self, db, client, collective, make_user,
    ):
        """Narrowing discovery hides the card. It must not take content
        away from somebody who already holds it."""
        space, _ = collective
        p = make_pathway(db, space, access_type="one_time",
                         visibility="members")
        u = make_user()
        member(db, space, u)
        db.add(PathwayEntitlement(
            id=str(uuid.uuid4()), user_id=u.id, space_id=space.id,
            pathway_id=p.id, source=EntitlementSource.one_time_purchase,
            status=EntitlementStatus.active,
        ))
        db.flush()
        as_user(u)
        res = client.get(
            f"/api/spaces/{space.slug}/pathways/{p.slug}/steps/one")
        assert res.status_code == 200
        assert res.json()["content_body"] == SECRET

    def test_an_entitled_non_member_keeps_their_content(
        self, db, client, collective, make_user,
    ):
        """The sharpest form: discovery says no, entitlement says yes.
        Entitlement wins on content, and discovery wins on listing —
        which is exactly the separation the column exists to make."""
        space, _ = collective
        p = make_pathway(db, space, access_type="one_time",
                         visibility="members")
        u = make_user()
        db.add(PathwayEntitlement(
            id=str(uuid.uuid4()), user_id=u.id, space_id=space.id,
            pathway_id=p.id, source=EntitlementSource.one_time_purchase,
            status=EntitlementStatus.active,
        ))
        db.flush()
        as_user(u)
        step = client.get(
            f"/api/spaces/{space.slug}/pathways/{p.slug}/steps/one")
        assert step.status_code == 200, "a purchase must not be undone by a listing rule"
        assert p.slug not in slugs(
            client.get(f"/api/spaces/{space.slug}/pathways"))

    def test_discovery_does_not_bypass_draft_status(
        self, db, client, collective,
    ):
        """Three axes, and status is still one of them."""
        space, _ = collective
        p = make_pathway(db, space, visibility="public", status="draft")
        anonymous()
        res = client.get(f"/api/spaces/{space.slug}/pathways/{p.slug}/overview")
        assert res.status_code in (401, 404)


# ---------------------------------------------------------------------------
# The creator's control
# ---------------------------------------------------------------------------


class TestTheCreatorControl:
    def _patch(self, db, space, owner, p, payload):
        from app.creator.routes import update_pathway
        from app.creator.schemas import PathwayUpdateRequest
        return update_pathway(
            slug=space.slug, pathway_slug=p.slug,
            body=PathwayUpdateRequest(**payload), background_tasks=None,
            db=db, current_user=owner,
        )

    def test_a_creator_may_set_members_only(self, db, collective):
        space, owner = collective
        p = make_pathway(db, space, visibility="public")
        out = self._patch(db, space, owner, p, {"visibility": "members"})
        assert out["visibility"] == "members"
        db.refresh(p)
        assert p.visibility == "members"

    def test_and_may_set_it_back(self, db, collective):
        space, owner = collective
        p = make_pathway(db, space, visibility="members")
        out = self._patch(db, space, owner, p, {"visibility": "public"})
        assert out["visibility"] == "public"

    def test_an_unknown_value_is_refused(self, db, collective):
        space, owner = collective
        p = make_pathway(db, space)
        with pytest.raises(Exception):
            self._patch(db, space, owner, p, {"visibility": "private"})
        db.refresh(p)
        assert p.visibility == "public"

    def test_changing_visibility_leaves_access_alone(self, db, collective):
        """The whole point of two columns."""
        space, owner = collective
        p = make_pathway(db, space, access_type="one_time", visibility="public")
        self._patch(db, space, owner, p, {"visibility": "members"})
        db.refresh(p)
        assert p.access_type == "one_time", "access must not move"
        assert p.visibility == "members"

    def test_changing_access_leaves_visibility_alone(self, db, collective):
        space, owner = collective
        p = make_pathway(db, space, access_type="free", visibility="members")
        self._patch(db, space, owner, p, {"access_type": "included"})
        db.refresh(p)
        assert p.visibility == "members", "discovery must not move"
        assert p.access_type == "included"

    def test_a_save_that_does_not_mention_visibility_preserves_it(
        self, db, collective,
    ):
        """The editor sends only changed fields; a title edit must not
        quietly republish a members-only Pathway to the world."""
        space, owner = collective
        p = make_pathway(db, space, visibility="members")
        self._patch(db, space, owner, p, {"title": "Renamed"})
        db.refresh(p)
        assert p.visibility == "members"

    def test_the_creator_read_reports_it(self, db, collective):
        space, owner = collective
        p = make_pathway(db, space, visibility="members")
        from app.creator.routes import get_pathway
        out = get_pathway(
            slug=space.slug, pathway_slug=p.slug, db=db, current_user=owner,
        )
        assert out["visibility"] == "members"


# ---------------------------------------------------------------------------
# The field is populated, not merely declared
# ---------------------------------------------------------------------------


class TestTheFieldIsReallyPopulated:
    """A schema default that is never populated looks exactly like a real
    value.

    ``PathwaySummary.visibility`` is what ``get_space``'s relationship
    filter reads, so if it silently answered its default the
    members-only Pathway would stay in the payload and every test above
    that uses the *query* path would still pass. Both serialisation
    paths are asserted to carry the stored value, in both states, so
    neither can quietly fall back.
    """

    def test_the_listing_reports_the_stored_value(
        self, db, client, collective, make_user,
    ):
        space, owner = collective
        pub = make_pathway(db, space, visibility="public")
        mem = make_pathway(db, space, visibility="members")
        as_user(owner)      # a caretaker sees both, so both can be read back
        res = client.get(f"/api/spaces/{space.slug}/pathways")
        assert res.status_code == 200
        got = {p["slug"]: p["visibility"] for p in res.json()}
        assert got[pub.slug] == "public"
        assert got[mem.slug] == "members", (
            "the listing answered a default instead of the column"
        )

    def test_the_collective_payload_reports_the_stored_value(
        self, db, client, collective, make_user,
    ):
        space, owner = collective
        mem = make_pathway(db, space, visibility="members")
        as_user(owner)
        res = client.get(f"/api/spaces/{space.slug}")
        assert res.status_code == 200
        row = next(
            (p for p in res.json()["pathways"] if p["slug"] == mem.slug), None)
        assert row is not None, "a caretaker should see their own Pathway"
        assert row["visibility"] == "members", (
            "the relationship serialisation answered a default instead of "
            "the column — the exact fault that let a members-only Pathway "
            "stay in this payload"
        )
