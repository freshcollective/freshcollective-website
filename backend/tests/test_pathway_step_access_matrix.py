"""Who may read a Pathway step, and what a refusal looks like.

Why this file exists
--------------------
Two reports arrived together, and only one of them was a defect.

**Reported as a content exposure.** A creator browsing EMBODY while
apparently logged out saw Home Practice's full step content with
"Access granted" in the page and "Log in" in the navigation. It was
stale browser session state: the page's data fetches carried a valid
session cookie while the header's own ``/api/auth/me`` call did not
resolve a user, so authorised content rendered under signed-out
chrome. The gate was never open — but nothing in the suite *proved*
that from the outside, which is why the anonymous cases below exist.

**The real defect.** A free Pathway's first step answered 404 to a
signed-out visitor. Two helpers that the code claims are "kept in
lockstep" disagreed about the anonymous case:

* ``services.pathway_access.compute_pathway_access`` answers
  ``access_type == "free"`` for ``user is None`` — so the overview
  endpoint reported ``user_has_access: true`` to a stranger, and the
  Pathway page redirected them straight to step one;
* ``spaces.routes.get_step`` depends on ``get_current_user``, so it
  401s a stranger whatever the access type.

The frontend then collapsed every non-OK status to ``null`` and
rendered "404 — Page not found", so "you need to sign in" and "this
does not exist" were indistinguishable.

The fix deliberately does **not** widen the gate. ``free`` still means
*no payment*, not *no account*; opening free Pathways to the
unauthenticated web is a product decision, not an incident fix. What
changed is that the refusal is now accurate and the journey no longer
walks a stranger into it.

These tests go through ``TestClient`` rather than calling the handlers,
because the 401 comes from the dependency ladder — a direct call with a
hand-made user cannot produce it, and that is precisely the layer the
reports were about.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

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

#: Every step body in this file. Asserted absent from each refusal, so
#: a leak through any serialisation path fails loudly rather than
#: quietly.
SECRET = "THE-PROTECTED-BODY-NOBODY-UNENTITLED-MAY-READ"


@pytest.fixture
def client(db):
    """Anonymous by default — no user override, so the real auth
    dependency runs and a stranger genuinely gets 401."""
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


def make_pathway(db, space, *, access_type, title="A Pathway", status="active"):
    p = Pathway(
        id=f"pw_{uuid.uuid4().hex[:12]}",
        space_id=space.id,
        slug=f"pw-{uuid.uuid4().hex[:8]}",
        title=title,
        pathway_type=PathwayType.guided_experience,
        access_type=access_type,
        status=status,
    )
    db.add(p)
    db.flush()
    return p


def make_step(db, pathway, *, title, slug, position=0):
    s = PathwayStep(
        publication_status="published",
        id=str(uuid.uuid4()),
        pathway_id=pathway.id,
        slug=slug,
        title=title,
        position=position,
        content_type="text",
        content_body=SECRET,
    )
    db.add(s)
    db.flush()
    return s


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


def entitle(db, space, pathway, user, *, status=EntitlementStatus.active,
            ends_at=None):
    e = PathwayEntitlement(
        id=str(uuid.uuid4()), user_id=user.id, space_id=space.id,
        pathway_id=pathway.id, source=EntitlementSource.one_time_purchase,
        status=status, starts_at=datetime.utcnow() - timedelta(days=1),
        ends_at=ends_at,
    )
    db.add(e)
    db.flush()
    return e


@pytest.fixture
def collective(make_space, make_user):
    owner = make_user(role="creator")
    return make_space(creator=owner, is_public=True, status="active"), owner


def step_url(space, pathway, step):
    return f"/api/spaces/{space.slug}/pathways/{pathway.slug}/steps/{step.slug}"


def assert_refused(res, *, allowed=(401, 403, 404)):
    assert res.status_code in allowed, (
        f"expected a refusal, got {res.status_code}: {res.text[:200]}"
    )
    assert SECRET not in res.text, "PROTECTED BODY LEAKED IN A REFUSAL"


# ---------------------------------------------------------------------------
# The exposure that was reported. It must stay impossible.
# ---------------------------------------------------------------------------


class TestAnonymousCannotReadProtectedContent:
    """No access type, and no knowledge of the URL, is enough."""

    @pytest.mark.parametrize("access_type", [
        "included", "included_with_offer", "one_time", "subscription",
    ])
    def test_a_stranger_is_refused_every_restricted_access_type(
        self, db, client, collective, access_type,
    ):
        space, _ = collective
        pw = make_pathway(db, space, access_type=access_type)
        st = make_step(db, pw, title="Five-minute reset", slug="five-minute-reset")
        anonymous()
        assert_refused(client.get(step_url(space, pw, st)))

    def test_a_stranger_is_refused_the_step_list(self, db, client, collective):
        space, _ = collective
        pw = make_pathway(db, space, access_type="included")
        make_step(db, pw, title="One", slug="one")
        anonymous()
        assert_refused(
            client.get(f"/api/spaces/{space.slug}/pathways/{pw.slug}/steps"))

    def test_the_overview_previews_without_disclosing_bodies(
        self, db, client, collective,
    ):
        """The table of contents is the intended public preview. Titles
        and counts, never content — this is what the About page and the
        Explore card are built from."""
        space, _ = collective
        pw = make_pathway(db, space, access_type="included_with_offer")
        make_step(db, pw, title="Five-minute reset", slug="five-minute-reset")
        anonymous()
        res = client.get(
            f"/api/spaces/{space.slug}/pathways/{pw.slug}/overview")
        assert res.status_code == 200
        assert SECRET not in res.text, "PROTECTED BODY LEAKED VIA OVERVIEW"
        body = res.json()
        assert body["user_has_access"] is False
        assert [s["title"] for s in body["steps"]] == ["Five-minute reset"]

    def test_a_stranger_cannot_write(self, db, client, collective):
        """Not only reads. Completion and comments are refused before any
        handler runs, so nothing is recorded against a protected step."""
        space, _ = collective
        pw = make_pathway(db, space, access_type="included")
        st = make_step(db, pw, title="One", slug="one")
        anonymous()
        base = step_url(space, pw, st)
        assert_refused(client.post(f"{base}/complete"))
        assert_refused(client.post(f"{base}/comments", json={"body": "hi"}))
        assert_refused(client.get(f"{base}/comments"))
        assert_refused(client.get(f"{base}/resources"))
        assert_refused(client.get(f"{base}/blocks"))

    def test_a_forged_session_is_not_a_session(self, db, client, collective):
        """The reported symptom was signed-out chrome over authorised
        content, so the question worth pinning is whether merely
        *presenting* a cookie counts. It does not."""
        space, _ = collective
        pw = make_pathway(db, space, access_type="included")
        st = make_step(db, pw, title="One", slug="one")
        anonymous()
        res = client.get(step_url(space, pw, st),
                         cookies={"fc_session": "not-a-real-session"})
        assert_refused(res)


# ---------------------------------------------------------------------------
# The access matrix, per access type
# ---------------------------------------------------------------------------


class TestIncludedPathwayMatrix:
    """``included`` — free to members of the Collective."""

    @pytest.fixture
    def setup(self, db, collective):
        space, owner = collective
        pw = make_pathway(db, space, access_type="included")
        st = make_step(db, pw, title="One", slug="one")
        return space, owner, pw, st

    def test_anonymous_refused(self, db, client, setup):
        space, _, pw, st = setup
        anonymous()
        assert_refused(client.get(step_url(space, pw, st)))

    def test_signed_in_non_member_refused(self, db, client, setup, make_user):
        space, _, pw, st = setup
        as_user(make_user())
        assert_refused(client.get(step_url(space, pw, st)), allowed=(403,))

    def test_active_member_allowed(self, db, client, setup, make_user):
        space, _, pw, st = setup
        u = make_user()
        member(db, space, u)
        as_user(u)
        res = client.get(step_url(space, pw, st))
        assert res.status_code == 200
        assert res.json()["content_body"] == SECRET

    def test_member_who_left_voluntarily_refused(
        self, db, client, setup, make_user,
    ):
        space, _, pw, st = setup
        u = make_user()
        member(db, space, u, status=SpaceMembershipStatus.removed,
               removal_kind="voluntary")
        as_user(u)
        assert_refused(client.get(step_url(space, pw, st)), allowed=(403,))

    def test_member_removed_by_the_creator_refused(
        self, db, client, setup, make_user,
    ):
        space, _, pw, st = setup
        u = make_user()
        member(db, space, u, status=SpaceMembershipStatus.removed,
               removal_kind="creator")
        as_user(u)
        assert_refused(client.get(step_url(space, pw, st)), allowed=(403,))

    def test_the_owner_allowed(self, db, client, setup):
        space, owner, pw, st = setup
        as_user(owner)
        assert client.get(step_url(space, pw, st)).status_code == 200


class TestPaidPathwayMatrix:
    """``one_time`` — requires a live entitlement, membership alone is
    not enough."""

    @pytest.fixture
    def setup(self, db, collective):
        space, owner = collective
        pw = make_pathway(db, space, access_type="one_time")
        st = make_step(db, pw, title="One", slug="one")
        return space, owner, pw, st

    def test_member_without_entitlement_refused(
        self, db, client, setup, make_user,
    ):
        space, _, pw, st = setup
        u = make_user()
        member(db, space, u)
        as_user(u)
        assert_refused(client.get(step_url(space, pw, st)), allowed=(403,))

    def test_member_with_entitlement_allowed(
        self, db, client, setup, make_user,
    ):
        space, _, pw, st = setup
        u = make_user()
        member(db, space, u)
        entitle(db, space, pw, u)
        as_user(u)
        res = client.get(step_url(space, pw, st))
        assert res.status_code == 200
        assert res.json()["content_body"] == SECRET

    def test_expired_entitlement_refused(self, db, client, setup, make_user):
        space, _, pw, st = setup
        u = make_user()
        member(db, space, u)
        entitle(db, space, pw, u,
                ends_at=datetime.utcnow() - timedelta(days=1))
        as_user(u)
        assert_refused(client.get(step_url(space, pw, st)), allowed=(403,))

    def test_revoked_entitlement_refused(self, db, client, setup, make_user):
        space, _, pw, st = setup
        u = make_user()
        member(db, space, u)
        entitle(db, space, pw, u, status=EntitlementStatus.revoked)
        as_user(u)
        assert_refused(client.get(step_url(space, pw, st)), allowed=(403,))


# ---------------------------------------------------------------------------
# The defect: a free Pathway's first step
# ---------------------------------------------------------------------------


class TestFreePathwayFirstStep:
    """EMBODY's 🌟 Free Monthly Challenges.

    ``free`` means no payment. It has never meant no account, and this
    fix does not change that — it makes the refusal accurate instead of
    pretending the step does not exist.
    """

    @pytest.fixture
    def setup(self, db, collective):
        space, owner = collective
        pw = make_pathway(db, space, access_type="free",
                          title="🌟 Free Monthly Challenges")
        first = make_step(db, pw, title="Start here 👋",
                          slug="start-here", position=0)
        second = make_step(db, pw, title="December – Advent Calendars 🎄",
                           slug="december-advent-calendars", position=1)
        return space, owner, pw, first, second

    def test_an_emoji_title_still_resolves_by_slug(self, db, client, setup,
                                                   make_user):
        """The slug is stored, not derived at request time, so an emoji
        or an en dash in the title cannot break the lookup. Pinned
        because 'the slug must be wrong' was the first theory and it
        was not."""
        space, _, pw, first, second = setup
        as_user(make_user())
        for st in (first, second):
            res = client.get(step_url(space, pw, st))
            assert res.status_code == 200, f"{st.slug} did not resolve"
            assert res.json()["title"] == st.title

    def test_any_signed_in_visitor_may_read_it(self, db, client, setup,
                                               make_user):
        """Free is free: no membership and no entitlement required."""
        space, _, pw, first, _ = setup
        as_user(make_user())
        res = client.get(step_url(space, pw, first))
        assert res.status_code == 200
        assert res.json()["content_body"] == SECRET

    def test_a_member_may_read_it(self, db, client, setup, make_user):
        """The success criterion: an eligible member opens step one."""
        space, _, pw, first, _ = setup
        u = make_user()
        member(db, space, u)
        as_user(u)
        assert client.get(step_url(space, pw, first)).status_code == 200

    def test_both_steps_are_reachable_in_order(self, db, client, setup,
                                               make_user):
        space, _, pw, first, second = setup
        u = make_user()
        member(db, space, u)
        as_user(u)
        res = client.get(f"/api/spaces/{space.slug}/pathways/{pw.slug}/steps")
        assert res.status_code == 200
        assert [s["slug"] for s in res.json()] == [first.slug, second.slug]

    def test_a_stranger_is_refused_with_401_not_404(self, db, client, setup):
        """The heart of the defect.

        401 and 404 mean different things and the surface has to be able
        to tell them apart: one is "sign in", the other is "this is not
        here". The frontend collapsed both to a 404 page, so a visitor
        who followed a Begin button was told the Pathway did not exist.

        **401, deliberately, not 200.** Widening ``free`` to the
        unauthenticated web is a product decision and not this fix.
        """
        space, _, pw, first, _ = setup
        anonymous()
        res = client.get(step_url(space, pw, first))
        assert res.status_code == 401, (
            "a free Pathway still needs an account; if this becomes 200 "
            "that is a deliberate policy change, not a bug fix"
        )
        assert SECRET not in res.text

    def test_the_overview_tells_a_stranger_it_is_free(self, db, client, setup):
        """And this is why the journey broke: the overview says access is
        granted, so the Pathway page sent the stranger to step one. The
        answer is about *price*. The surface now reads it that way."""
        space, _, pw, _, _ = setup
        anonymous()
        res = client.get(
            f"/api/spaces/{space.slug}/pathways/{pw.slug}/overview")
        assert res.status_code == 200
        assert res.json()["user_has_access"] is True
        assert SECRET not in res.text


class TestDraftAndArchivedStayShut:
    """Unchanged rules, pinned so the free-Pathway fix cannot widen
    them by accident."""

    @pytest.mark.parametrize("status", ["draft", "coming_soon"])
    def test_a_free_but_unpublished_pathway_is_refused(
        self, db, client, collective, make_user, status,
    ):
        space, _ = collective
        pw = make_pathway(db, space, access_type="free", status=status)
        st = make_step(db, pw, title="One", slug="one")
        as_user(make_user())
        assert_refused(client.get(step_url(space, pw, st)))

    def test_an_archived_free_pathway_is_refused_to_a_stranger(
        self, db, client, collective,
    ):
        space, _ = collective
        pw = make_pathway(db, space, access_type="free", status="archived")
        st = make_step(db, pw, title="One", slug="one")
        anonymous()
        assert_refused(client.get(step_url(space, pw, st)))
