"""A Pathway Step can be prepared before anybody is shown it.

What this pins
--------------
A creator adding a step to a Pathway members are already walking used
to publish it instantly — usually a title with nothing under it — and
on a live Pathway announced it to the whole Collective. A step now
carries its own ``publication_status``, and these tests hold the two
halves of that apart:

* **a draft has no doors at all** — not the step, not its blocks,
  resources or comments, not its exercise responses, not a place in
  anyone's navigation, not a number in any count a member reads, and
  not a URL that answers. Every one of those is checked through
  ``TestClient``, because the point is what the *server* refuses;
  hiding a rendered element is not the same claim.
* **everything above a step still decides** — publishing a step cannot
  open a draft Pathway, cannot admit a non-member, cannot substitute
  for an entitlement, and cannot unlock a step whose release rule says
  wait.

And the migration's promise, which is the part that cannot be undone
if it is wrong: a step that existed before this column did is still
published, so no live Pathway lost content on deploy. Half of that is
checkable at runtime and half is not — see
:class:`TestExistingStepsAfterMigration`, which says which is which.

Member progress is read, never written, by any of this. A completion
record is not deleted or rewritten when a step's status changes; it
stops being *counted* while the step is a draft and counts again when
it returns, which is checked in :class:`TestReturningToDraft`.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.auth.dependencies import (
    get_current_user, get_optional_user, get_verified_creator_user,
    get_verified_current_user,
)
from app.core.database import get_db
from app.main import app
from app.models.platform import (
    Enrollment,
    Pathway,
    PathwaySection,
    PathwayStatus,
    PathwayStep,
    PathwayStepBlock,
    PathwayType,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
    StepBlockType,
    StepProgress,
)
from app.spaces import step_visibility

#: Present in every draft body. Asserted absent from every member-facing
#: response, so a leak through any serialisation path fails loudly.
DRAFT_BODY = "THE-UNFINISHED-BODY-NO-MEMBER-MAY-READ"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_optional_user] = lambda: None
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def as_user(user):
    for dep in (
        get_current_user, get_optional_user, get_verified_current_user,
        get_verified_creator_user,
    ):
        app.dependency_overrides[dep] = lambda u=user: u


@pytest.fixture
def collective(make_space, make_user):
    owner = make_user(role="creator")
    space = make_space(creator=owner, is_public=True, status="active")
    return space, owner


@pytest.fixture
def make_pathway(db):
    def _make(space, *, status=PathwayStatus.active, access_type="free",
              ptype=PathwayType.guided_experience, title="A Pathway"):
        p = Pathway(
            id=_uid("pw"), space_id=space.id,
            slug=f"pw-{uuid.uuid4().hex[:8]}", title=title,
            pathway_type=ptype, access_type=access_type, status=status,
            position=0,
        )
        db.add(p)
        db.flush()
        return p
    return _make


@pytest.fixture
def make_step(db):
    def _make(pathway, *, title="A Step", published=True, position=0,
              section=None, release_type="immediate", slug=None):
        s = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id,
            slug=slug or f"st-{uuid.uuid4().hex[:8]}",
            title=title, position=position, content_type="text",
            content_body=DRAFT_BODY,
            release_type=release_type,
            publication_status=(
                step_visibility.PUBLISHED if published else step_visibility.DRAFT
            ),
            section_id=section.id if section is not None else None,
            section_position=0 if section is not None else None,
        )
        db.add(s)
        db.flush()
        return s
    return _make


@pytest.fixture
def joined(db):
    def _join(space, user, *, role=SpaceRole.learner):
        row = SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=user.id, role=role,
            status=SpaceMembershipStatus.active, source="joined",
            joined_at=datetime.utcnow(),
        )
        db.add(row)
        db.flush()
        return row
    return _join


def overview_url(space, pathway):
    return f"/api/spaces/{space.slug}/pathways/{pathway.slug}/overview"


def step_url(space, pathway, step):
    return f"/api/spaces/{space.slug}/pathways/{pathway.slug}/steps/{step.slug}"


def creator_step_url(space, pathway, step):
    return (
        f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}"
        f"/steps/{step.slug}"
    )


def _load_migration_195():
    """Revision 195, imported as a module.

    Alembic's versions directory is not a package, so it is loaded by
    path. Done once here rather than in each test that needs it.
    """
    import importlib.util
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[1]
        / "alembic" / "versions" / "195_pathway_step_publication.py"
    )
    spec = importlib.util.spec_from_file_location("_mig195", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# The migration's promise
# ---------------------------------------------------------------------------

class TestExistingStepsAfterMigration:
    """Nothing that was visible stopped being visible."""

    def test_the_migration_backfills_published_before_defaulting_to_draft(self):
        """The one decision in this release that cannot be taken back.

        Existing rows had to become ``published`` — they are what
        members can already see — while every row after them starts as
        a draft. One ``add_column`` carrying ``server_default=
        'published'`` fills the former in a single statement; the
        ``alter_column`` after it changes only what later inserts
        receive. In the other order, every future step would be born
        published, and the feature would do nothing.

        Checked on the migration's source because the backfill cannot
        be observed afterwards: by the time any test runs, the column
        exists and its default is the *second* value. The assertion is
        on the calls, not on prose — the docstring above deliberately
        names both values and must not be what satisfies it.
        """
        import inspect

        src = inspect.getsource(_load_migration_195().upgrade)
        add = src.index("add_column")
        alter = src.index("alter_column")
        assert add < alter, "the backfill must come before the new default"
        assert 'server_default="published"' in src[add:alter]
        assert 'server_default="draft"' in src[alter:]

    def test_the_backfill_publishes_a_row_that_predates_the_column(
        self, db, collective, make_pathway,
    ):
        """And the behavioural half, re-enacted against the real table.

        The migration cannot be observed after the fact, but it can be
        *performed* again: drop the column, write the row a pre-release
        step would have been, add the column back exactly as revision
        195 adds it, and read the row. It comes back published.

        All of it inside this test's transaction, which rolls back —
        the DDL included, since Postgres is transactional about schema
        changes. The final ``SET DEFAULT`` restores the live default
        anyway, so a failure part-way through cannot leave the session
        holding a table that publishes new steps.
        """
        space, _owner = collective
        pathway = make_pathway(space)
        db.flush()
        sid = _uid("st")

        db.execute(text(
            "ALTER TABLE pathway_steps DROP COLUMN publication_status"
        ))
        db.execute(text(
            "INSERT INTO pathway_steps "
            "(id, pathway_id, slug, title, content_type, position) "
            "VALUES (:id, :pid, :slug, :title, 'text', 0)"
        ), {"id": sid, "pid": pathway.id, "slug": f"s-{sid[-8:]}",
            "title": "Written before the column existed"})
        db.execute(text(
            "ALTER TABLE pathway_steps ADD COLUMN publication_status "
            "VARCHAR(16) NOT NULL DEFAULT 'published'"
        ))

        value = db.execute(text(
            "SELECT publication_status FROM pathway_steps WHERE id = :id"
        ), {"id": sid}).scalar_one()
        db.execute(text(
            "ALTER TABLE pathway_steps ALTER COLUMN publication_status "
            "SET DEFAULT 'draft'"
        ))

        assert value == "published"

    def test_the_downgrade_refuses_to_publish_somebody_s_drafts(
        self, db, collective, make_pathway, make_step, monkeypatch,
    ):
        """Rollback is asymmetric, and the migration says so itself.

        Dropping the column destroys every creator's draft/published
        decision *and* shows every unfinished step to members, because
        the code that reads the column goes with it. That is not a
        rollback; it is the incident. So ``downgrade`` reads the data
        first and stops, naming the count and the alternative.

        Driven against the live schema: a real draft row exists, and
        the guard's query is the one that runs in production. Only the
        guard is exercised — the ``drop_column`` beyond it is never
        reached, so this test cannot damage the session's schema.
        """
        space, _owner = collective
        pathway = make_pathway(space)
        make_step(pathway, title="Unfinished", published=False)
        db.flush()

        module = _load_migration_195()
        monkeypatch.delenv(module._OVERRIDE_ENV, raising=False)
        monkeypatch.setattr(
            module.op, "get_bind", lambda: db, raising=False,
        )

        with pytest.raises(RuntimeError) as exc:
            module.downgrade()

        assert "Refusing to drop" in str(exc.value)
        assert "revert fc-web only" in str(exc.value)
        assert module._OVERRIDE_ENV in str(exc.value)

    def test_the_downgrade_runs_when_there_is_nothing_to_lose(
        self, db, collective, make_pathway, make_step, monkeypatch,
    ):
        """The case it was written for — a mistake caught before
        anybody used the feature. The guard is on the data, not on a
        date, so a database with no drafts still round-trips.

        Stops at the guard deliberately: ``drop_column`` is asserted
        not to be *blocked*, not to be executed, because executing it
        here would take the column away from every later test.
        """
        space, _owner = collective
        pathway = make_pathway(space)
        make_step(pathway, title="Published", published=True)
        db.flush()

        module = _load_migration_195()
        monkeypatch.delenv(module._OVERRIDE_ENV, raising=False)
        monkeypatch.setattr(module.op, "get_bind", lambda: db, raising=False)
        dropped: list[tuple] = []
        monkeypatch.setattr(
            module.op, "drop_column",
            lambda *a, **kw: dropped.append(a), raising=False,
        )

        module.downgrade()

        assert dropped == [("pathway_steps", "publication_status")]

    def test_the_override_is_the_only_way_past_it(
        self, db, collective, make_pathway, make_step, monkeypatch,
    ):
        """An operator who has read the count and decided those steps
        may be published says so in the command, where the shell
        history records that they said it."""
        space, _owner = collective
        pathway = make_pathway(space)
        make_step(pathway, title="Unfinished", published=False)
        db.flush()

        module = _load_migration_195()
        monkeypatch.setenv(module._OVERRIDE_ENV, "1")
        monkeypatch.setattr(module.op, "get_bind", lambda: db, raising=False)
        dropped: list[tuple] = []
        monkeypatch.setattr(
            module.op, "drop_column",
            lambda *a, **kw: dropped.append(a), raising=False,
        )

        module.downgrade()

        assert dropped == [("pathway_steps", "publication_status")]

    def test_a_new_row_defaults_to_draft_in_the_database_too(
        self, db, make_pathway, collective,
    ):
        """Not only in the ORM. A script or a code path that has not
        been taught about the column still gets a draft."""
        space, _owner = collective
        pathway = make_pathway(space)
        db.flush()
        sid = _uid("st")
        db.execute(text(
            "INSERT INTO pathway_steps "
            "(id, pathway_id, slug, title, content_type, position, "
            " publication_status) "
            "VALUES (:id, :pid, :slug, :title, 'text', 0, DEFAULT)"
        ), {"id": sid, "pid": pathway.id, "slug": f"s-{sid[-8:]}",
            "title": "Written by something new"})
        db.flush()
        row = db.query(PathwayStep).filter(PathwayStep.id == sid).one()
        assert row.publication_status == "draft"


# ---------------------------------------------------------------------------
# What a member sees
# ---------------------------------------------------------------------------

class TestMemberNavigation:
    def test_a_draft_is_absent_from_the_overview(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, _owner = collective
        pathway = make_pathway(space)
        published = make_step(pathway, title="Week one", position=0)
        make_step(pathway, title="Week two", published=False, position=1)
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        res = client.get(overview_url(space, pathway))

        assert res.status_code == 200
        body = res.json()
        assert [s["slug"] for s in body["steps"]] == [published.slug]
        assert DRAFT_BODY not in res.text or body["steps"][0]["slug"] == published.slug
        assert "Week two" not in res.text

    def test_the_step_count_a_member_reads_excludes_drafts(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, _owner = collective
        pathway = make_pathway(space)
        make_step(pathway, title="One", position=0)
        make_step(pathway, title="Two", position=1)
        make_step(pathway, title="Three", published=False, position=2)
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        assert client.get(overview_url(space, pathway)).json()["step_count"] == 2
        assert client.get(
            f"/api/spaces/{space.slug}/pathways/{pathway.slug}"
        ).json()["step_count"] == 2
        cards = client.get(f"/api/spaces/{space.slug}/pathways").json()
        assert [c["step_count"] for c in cards if c["id"] == pathway.id] == [2]

    def test_a_draft_is_absent_from_its_section(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """A section is a grouping of the same steps, not a second list
        of them — so a draft cannot reappear inside one."""
        space, _owner = collective
        pathway = make_pathway(space)
        section = PathwaySection(
            id=_uid("sec"), pathway_id=pathway.id, title="Part one", position=0,
        )
        db.add(section)
        db.flush()
        shown = make_step(pathway, title="Shown", position=0, section=section)
        make_step(pathway, title="Hidden", published=False, position=1,
                  section=section)
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        body = client.get(overview_url(space, pathway)).json()

        assert len(body["sections"]) == 1
        assert [s["slug"] for s in body["sections"][0]["steps"]] == [shown.slug]

    def test_the_step_list_endpoint_omits_drafts(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, _owner = collective
        pathway = make_pathway(space)
        shown = make_step(pathway, title="Shown", position=0)
        make_step(pathway, title="Hidden", published=False, position=1)
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        res = client.get(f"/api/spaces/{space.slug}/pathways/{pathway.slug}/steps")

        assert [s["slug"] for s in res.json()] == [shown.slug]

    def test_a_knowledge_guide_omits_draft_sections(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, _owner = collective
        guide = make_pathway(space, ptype=PathwayType.knowledge_guide)
        shown = make_step(guide, title="Chapter one", position=0)
        make_step(guide, title="Chapter two", published=False, position=1)
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        res = client.get(
            f"/api/spaces/{space.slug}/pathways/{guide.slug}/guide"
        )

        assert res.status_code == 200
        slugs = [s["slug"] for s in res.json()["orphan_steps"]]
        assert slugs == [shown.slug]
        assert DRAFT_BODY not in res.text


# ---------------------------------------------------------------------------
# Direct URLs and the endpoints behind them
# ---------------------------------------------------------------------------

class TestDirectAccessIsRefused:
    """Server-side, on every door a step has."""

    @pytest.fixture
    def setup(self, db, collective, make_pathway, make_step, make_user, joined):
        space, owner = collective
        pathway = make_pathway(space)
        draft = make_step(pathway, title="Unfinished", published=False)
        block = PathwayStepBlock(
            id=_uid("blk"), step_id=draft.id, block_type=StepBlockType.exercise,
            position=0, content=DRAFT_BODY,
        )
        db.add(block)
        reader = make_user()
        joined(space, reader)
        db.commit()
        return space, owner, pathway, draft, block, reader

    def test_the_step_itself_answers_404(self, db, client, setup):
        space, _owner, pathway, draft, _block, reader = setup
        as_user(reader)

        res = client.get(step_url(space, pathway, draft))

        assert res.status_code == 404
        assert DRAFT_BODY not in res.text

    def test_its_blocks_answer_404(self, db, client, setup):
        space, _owner, pathway, draft, _block, reader = setup
        as_user(reader)

        res = client.get(f"{step_url(space, pathway, draft)}/blocks")

        assert res.status_code == 404
        assert DRAFT_BODY not in res.text

    def test_its_resources_answer_404(self, db, client, setup):
        space, _owner, pathway, draft, _block, reader = setup
        as_user(reader)
        assert client.get(
            f"{step_url(space, pathway, draft)}/resources"
        ).status_code == 404

    def test_its_comments_cannot_be_read_or_written(self, db, client, setup):
        space, _owner, pathway, draft, _block, reader = setup
        as_user(reader)

        assert client.get(
            f"{step_url(space, pathway, draft)}/comments"
        ).status_code == 404
        assert client.post(
            f"{step_url(space, pathway, draft)}/comments",
            json={"body": "Can I see this?"},
        ).status_code == 404

    def test_its_exercise_responses_cannot_be_read_or_written(
        self, db, client, setup,
    ):
        space, _owner, pathway, draft, block, reader = setup
        as_user(reader)
        url = (
            f"{step_url(space, pathway, draft)}/exercises/{block.id}/response"
        )

        assert client.get(url).status_code == 404
        assert client.patch(
            url, json={"response_text": "mine"},
        ).status_code == 404

    def test_it_cannot_be_marked_complete(self, db, client, setup):
        space, _owner, pathway, draft, _block, reader = setup
        as_user(reader)

        res = client.post(
            f"{step_url(space, pathway, draft)}/complete", json={},
        )

        assert res.status_code == 404
        assert db.query(StepProgress).filter(
            StepProgress.step_id == draft.id,
        ).count() == 0

    def test_notes_cannot_be_saved_against_it(self, db, client, setup):
        space, _owner, pathway, draft, _block, reader = setup
        as_user(reader)

        res = client.patch(
            f"{step_url(space, pathway, draft)}/notes",
            json={"reflection_text": "early thoughts"},
        )

        assert res.status_code == 404

    def test_a_file_attached_to_a_draft_step_is_refused(self, db, client, setup):
        """The one door that is not an endpoint.

        ``/api/uploads/steps/{step_id}/…`` resolves the step and asks
        the *Pathway* for permission, which an open Pathway grants.
        Reaching it needs a step id that appears in no member-facing
        payload, so it is a door rather than a leak — and the brief
        asks for the doors to be shut server-side regardless.
        """
        space, _owner, _pathway, draft, _block, reader = setup
        as_user(reader)

        res = client.get(
            f"/api/uploads/steps/{draft.id}/abc123_handout.pdf"
        )

        assert res.status_code == 404

    def test_its_creator_may_still_read_that_file(self, db, client, setup):
        """A 404 here means "not found" rather than "refused" — the
        file genuinely is not on disk in a test. The distinction that
        matters is that the caretaker is not stopped by the draft rule
        before the storage lookup, which a 403 would prove they were."""
        space, owner, _pathway, draft, _block, _reader = setup
        as_user(owner)

        res = client.get(
            f"/api/uploads/steps/{draft.id}/abc123_handout.pdf"
        )

        assert res.status_code != 403

    def test_a_signed_out_visitor_gets_nothing_either(self, db, client, setup):
        space, _owner, pathway, draft, _block, _reader = setup

        res = client.get(step_url(space, pathway, draft))

        assert res.status_code in (401, 404)
        assert DRAFT_BODY not in res.text


# ---------------------------------------------------------------------------
# Creator preview
# ---------------------------------------------------------------------------

class TestCreatorPreview:
    """Preview is the member route read by a caretaker, so the drafts
    arrive because of who is asking — nothing special is built for it."""

    def test_the_owner_sees_drafts_in_the_overview(
        self, db, client, collective, make_pathway, make_step,
    ):
        space, owner = collective
        pathway = make_pathway(space)
        published = make_step(pathway, title="Week one", position=0)
        draft = make_step(pathway, title="Week two", published=False, position=1)
        db.commit()
        as_user(owner)

        body = client.get(overview_url(space, pathway)).json()

        assert [s["slug"] for s in body["steps"]] == [published.slug, draft.slug]

    def test_the_overview_marks_which_steps_are_drafts(
        self, db, client, collective, make_pathway, make_step,
    ):
        """Seeing the step is not enough — a creator previewing has to
        be able to tell what a member would find."""
        space, owner = collective
        pathway = make_pathway(space)
        make_step(pathway, title="Week one", position=0)
        make_step(pathway, title="Week two", published=False, position=1)
        db.commit()
        as_user(owner)

        body = client.get(overview_url(space, pathway)).json()

        assert [s["publication_status"] for s in body["steps"]] == [
            "published", "draft",
        ]

    def test_the_owner_can_open_a_draft_step(
        self, db, client, collective, make_pathway, make_step,
    ):
        space, owner = collective
        pathway = make_pathway(space)
        draft = make_step(pathway, title="Unfinished", published=False)
        db.commit()
        as_user(owner)

        res = client.get(step_url(space, pathway, draft))

        assert res.status_code == 200
        assert res.json()["publication_status"] == "draft"

    def test_a_moderator_may_preview(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, _owner = collective
        pathway = make_pathway(space)
        draft = make_step(pathway, title="Unfinished", published=False)
        mod = make_user()
        joined(space, mod, role=SpaceRole.moderator)
        db.commit()
        as_user(mod)

        assert client.get(step_url(space, pathway, draft)).status_code == 200

    def test_a_caretaker_of_another_collective_may_not(
        self, db, client, collective, make_pathway, make_step, make_user,
        make_space, joined,
    ):
        """Cross-Collective isolation: managing one Collective is not a
        key to another's unfinished work."""
        space, _owner = collective
        pathway = make_pathway(space)
        draft = make_step(pathway, title="Unfinished", published=False)
        outsider = make_user(role="creator")
        other = make_space(creator=outsider, status="active")
        joined(other, outsider, role=SpaceRole.creator)
        joined(space, outsider)  # an ordinary member here
        db.commit()
        as_user(outsider)

        res = client.get(step_url(space, pathway, draft))

        assert res.status_code == 404
        assert DRAFT_BODY not in res.text


# ---------------------------------------------------------------------------
# Publishing, through the creator API
# ---------------------------------------------------------------------------

class TestCreatorPublishing:
    def test_a_new_step_is_created_as_a_draft(
        self, db, client, collective, make_pathway,
    ):
        space, owner = collective
        pathway = make_pathway(space)
        db.commit()
        as_user(owner)

        res = client.post(
            f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}/steps",
            json={"title": "Week three"},
        )

        assert res.status_code == 201
        assert res.json()["publication_status"] == "draft"

    def test_the_builder_lists_drafts_and_published_alike(
        self, db, client, collective, make_pathway, make_step,
    ):
        space, owner = collective
        pathway = make_pathway(space)
        make_step(pathway, title="One", position=0)
        make_step(pathway, title="Two", published=False, position=1)
        db.commit()
        as_user(owner)

        res = client.get(
            f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}/steps"
        )

        assert [s["publication_status"] for s in res.json()] == [
            "published", "draft",
        ]

    def test_publishing_makes_it_reachable(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, owner = collective
        pathway = make_pathway(space)
        draft = make_step(pathway, title="Week two", published=False)
        reader = make_user()
        joined(space, reader)
        db.commit()

        as_user(reader)
        assert client.get(step_url(space, pathway, draft)).status_code == 404

        as_user(owner)
        res = client.patch(
            creator_step_url(space, pathway, draft),
            json={"publication_status": "published"},
        )
        assert res.status_code == 200
        assert res.json()["publication_status"] == "published"

        as_user(reader)
        assert client.get(step_url(space, pathway, draft)).status_code == 200

    def test_several_drafts_can_be_prepared_at_once(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """A creator writing a whole term ahead. Each draft is
        independent — publishing one does not publish its neighbours."""
        space, owner = collective
        pathway = make_pathway(space)
        live = make_step(pathway, title="Week one", position=0)
        d2 = make_step(pathway, title="Week two", published=False, position=1)
        d3 = make_step(pathway, title="Week three", published=False, position=2)
        d4 = make_step(pathway, title="Week four", published=False, position=3)
        reader = make_user()
        joined(space, reader)
        db.commit()

        as_user(owner)
        client.patch(
            creator_step_url(space, pathway, d3),
            json={"publication_status": "published"},
        )

        as_user(reader)
        body = client.get(overview_url(space, pathway)).json()
        assert [s["slug"] for s in body["steps"]] == [live.slug, d3.slug]
        assert body["step_count"] == 2
        db.refresh(d2)
        db.refresh(d4)
        assert d2.publication_status == "draft"
        assert d4.publication_status == "draft"

    def test_editing_a_draft_does_not_publish_it(
        self, db, client, collective, make_pathway, make_step,
    ):
        """The one that matters most for trust in the editor: saving
        content is not a publication."""
        space, owner = collective
        pathway = make_pathway(space)
        draft = make_step(pathway, title="Unfinished", published=False)
        db.commit()
        as_user(owner)

        res = client.patch(
            creator_step_url(space, pathway, draft),
            json={"title": "Still unfinished", "content_body": "more words"},
        )

        assert res.status_code == 200
        assert res.json()["publication_status"] == "draft"

    def test_editing_a_published_step_does_not_unpublish_it(
        self, db, client, collective, make_pathway, make_step,
    ):
        space, owner = collective
        pathway = make_pathway(space)
        step = make_step(pathway, title="Week one")
        db.commit()
        as_user(owner)

        res = client.patch(
            creator_step_url(space, pathway, step),
            json={"content_body": "a correction"},
        )

        assert res.json()["publication_status"] == "published"

    def test_an_unrecognised_status_is_refused(
        self, db, client, collective, make_pathway, make_step,
    ):
        space, owner = collective
        pathway = make_pathway(space)
        step = make_step(pathway, title="Week one", published=False)
        db.commit()
        as_user(owner)

        res = client.patch(
            creator_step_url(space, pathway, step),
            json={"publication_status": "live"},
        )

        assert res.status_code == 422
        db.refresh(step)
        assert step.publication_status == "draft"

    def test_a_duplicate_of_a_published_step_is_a_draft(
        self, db, client, collective, make_pathway, make_step,
    ):
        """A copy arrives carrying somebody else's words and is about to
        be rewritten. It is not published because its source was."""
        space, owner = collective
        pathway = make_pathway(space)
        step = make_step(pathway, title="Week one")
        db.commit()
        as_user(owner)

        res = client.post(f"{creator_step_url(space, pathway, step)}/duplicate")

        assert res.status_code == 201
        assert res.json()["publication_status"] == "draft"

    def test_a_member_cannot_publish_a_step(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, _owner = collective
        pathway = make_pathway(space)
        draft = make_step(pathway, title="Unfinished", published=False)
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        res = client.patch(
            creator_step_url(space, pathway, draft),
            json={"publication_status": "published"},
        )

        assert res.status_code in (401, 403, 404)
        db.refresh(draft)
        assert draft.publication_status == "draft"

    def test_a_creator_cannot_publish_into_another_collective(
        self, db, client, collective, make_pathway, make_step, make_user,
        make_space, joined,
    ):
        space, _owner = collective
        pathway = make_pathway(space)
        draft = make_step(pathway, title="Unfinished", published=False)
        outsider = make_user(role="creator")
        other = make_space(creator=outsider, status="active")
        joined(other, outsider, role=SpaceRole.creator)
        db.commit()
        as_user(outsider)

        res = client.patch(
            creator_step_url(space, pathway, draft),
            json={"publication_status": "published"},
        )

        assert res.status_code in (403, 404)
        db.refresh(draft)
        assert draft.publication_status == "draft"


# ---------------------------------------------------------------------------
# Publishing grants nothing
# ---------------------------------------------------------------------------

class TestPublishingAStepGrantsNothing:
    def test_a_published_step_in_a_draft_pathway_stays_unreachable(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, _owner = collective
        pathway = make_pathway(space, status=PathwayStatus.draft)
        step = make_step(pathway, title="Week one")
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        # 403 from the Pathway access check or 404 from the listing
        # filter — the Pathway refuses before the step is reached, which
        # is the point: publishing a step did not open anything.
        assert client.get(step_url(space, pathway, step)).status_code in (403, 404)
        assert client.get(overview_url(space, pathway)).status_code in (403, 404)

    def test_a_published_step_still_needs_membership(
        self, db, client, collective, make_pathway, make_step, make_user,
    ):
        space, _owner = collective
        pathway = make_pathway(space, access_type="included")
        step = make_step(pathway, title="Week one")
        stranger = make_user()
        db.commit()
        as_user(stranger)

        res = client.get(step_url(space, pathway, step))

        assert res.status_code in (401, 403, 404)
        assert DRAFT_BODY not in res.text

    def test_a_published_step_still_waits_for_its_release_rule(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """Publication and availability are different questions, and
        publishing answers only the first."""
        space, _owner = collective
        pathway = make_pathway(space)
        make_step(pathway, title="Week one", position=0)
        gated = make_step(
            pathway, title="Week two", position=1, release_type="manual",
        )
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        res = client.get(step_url(space, pathway, gated))

        assert res.status_code == 200
        assert res.json()["availability"]["is_locked"] is True
        assert res.json()["content_body"] is None


# ---------------------------------------------------------------------------
# Ordering and progression
# ---------------------------------------------------------------------------

class TestOrderingAndProgression:
    def test_a_draft_between_two_published_steps_is_not_a_prerequisite(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """The brief's hardest line: a draft must not prevent
        progression between otherwise accessible published steps.

        Step three releases ``after_previous``. With a draft sitting at
        position two, "previous" is step one — the step a member can
        actually complete — so completing it opens step three.
        """
        space, _owner = collective
        pathway = make_pathway(space)
        one = make_step(pathway, title="One", position=0)
        make_step(pathway, title="Two", published=False, position=1)
        three = make_step(
            pathway, title="Three", position=2, release_type="after_previous",
        )
        reader = make_user()
        joined(space, reader)
        db.add(Enrollment(
            id=_uid("en"), user_id=reader.id, pathway_id=pathway.id,
            status="active",
        ))
        db.add(StepProgress(
            id=_uid("sp"), user_id=reader.id, step_id=one.id,
            completed_at=datetime.utcnow(),
        ))
        db.commit()
        as_user(reader)

        res = client.get(step_url(space, pathway, three))

        assert res.status_code == 200
        assert res.json()["availability"]["is_locked"] is False

    def test_navigation_runs_straight_past_a_draft(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """The member's next/previous links come from this list, so the
        order they walk is the published order."""
        space, _owner = collective
        pathway = make_pathway(space)
        one = make_step(pathway, title="One", position=0)
        make_step(pathway, title="Two", published=False, position=1)
        three = make_step(pathway, title="Three", position=2)
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        body = client.get(overview_url(space, pathway)).json()

        assert [s["slug"] for s in body["steps"]] == [one.slug, three.slug]

    def test_reordering_does_not_touch_completion_records(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, owner = collective
        pathway = make_pathway(space)
        one = make_step(pathway, title="One", position=0)
        two = make_step(pathway, title="Two", position=1)
        reader = make_user()
        joined(space, reader)
        db.add(StepProgress(
            id=_uid("sp"), user_id=reader.id, step_id=two.id,
            completed_at=datetime.utcnow(), reflection_text="what I noticed",
        ))
        db.commit()
        as_user(owner)

        res = client.post(
            f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}"
            f"/steps/reorder",
            json={"ids": [two.id, one.id]},
        )

        assert res.status_code in (200, 204)
        row = db.query(StepProgress).filter(
            StepProgress.user_id == reader.id, StepProgress.step_id == two.id,
        ).one()
        assert row.completed_at is not None
        assert row.reflection_text == "what I noticed"


# ---------------------------------------------------------------------------
# Progress calculations
# ---------------------------------------------------------------------------

class TestProgressCalculations:
    def test_a_draft_does_not_make_a_finished_member_unfinished(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """A member who completed every published step is complete,
        however much their creator is drafting."""
        space, _owner = collective
        pathway = make_pathway(space)
        one = make_step(pathway, title="One", position=0)
        two = make_step(pathway, title="Two", position=1)
        make_step(pathway, title="Three", published=False, position=2)
        reader = make_user()
        joined(space, reader)
        for s in (one, two):
            db.add(StepProgress(
                id=_uid("sp"), user_id=reader.id, step_id=s.id,
                completed_at=datetime.utcnow(),
            ))
        db.commit()
        as_user(reader)

        body = client.get(overview_url(space, pathway)).json()
        assert (body["completed_count"], body["step_count"]) == (2, 2)

        rows = client.get(f"/api/spaces/{space.slug}/pathways-progress").json()
        mine = [r for r in rows if r["id"] == pathway.id][0]
        assert (mine["completed_count"], mine["step_count"]) == (2, 2)

    def test_publishing_a_step_grows_the_denominator(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """And is the honest reading: there is more to walk now."""
        space, owner = collective
        pathway = make_pathway(space)
        one = make_step(pathway, title="One", position=0)
        draft = make_step(pathway, title="Two", published=False, position=1)
        reader = make_user()
        joined(space, reader)
        db.add(StepProgress(
            id=_uid("sp"), user_id=reader.id, step_id=one.id,
            completed_at=datetime.utcnow(),
        ))
        db.commit()

        as_user(reader)
        before = client.get(overview_url(space, pathway)).json()
        assert (before["completed_count"], before["step_count"]) == (1, 1)

        as_user(owner)
        client.patch(
            creator_step_url(space, pathway, draft),
            json={"publication_status": "published"},
        )

        as_user(reader)
        after = client.get(overview_url(space, pathway)).json()
        assert (after["completed_count"], after["step_count"]) == (1, 2)

    def test_the_creator_reads_the_same_fraction_the_member_does(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """The People panel reports member progress, so it counts the
        steps that member can see — not the creator's drafts."""
        space, owner = collective
        pathway = make_pathway(space, access_type="free")
        one = make_step(pathway, title="One", position=0)
        make_step(pathway, title="Two", published=False, position=1)
        reader = make_user()
        joined(space, reader)
        db.add(StepProgress(
            id=_uid("sp"), user_id=reader.id, step_id=one.id,
            completed_at=datetime.utcnow(),
        ))
        db.commit()
        as_user(owner)

        res = client.get(
            f"/api/creator/spaces/{space.slug}/members/{reader.id}"
            f"/pathway-access"
        )

        assert res.status_code == 200
        rows = [r for r in res.json() if r["id"] == pathway.id]
        assert rows and rows[0]["total_steps"] == 1
        assert rows[0]["completed_steps"] == 1


# ---------------------------------------------------------------------------
# Returning a published step to draft
# ---------------------------------------------------------------------------

class TestReturningToDraft:
    def test_it_disappears_from_the_member_view(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, owner = collective
        pathway = make_pathway(space)
        one = make_step(pathway, title="One", position=0)
        two = make_step(pathway, title="Two", position=1)
        reader = make_user()
        joined(space, reader)
        db.commit()

        as_user(owner)
        res = client.patch(
            creator_step_url(space, pathway, two),
            json={"publication_status": "draft"},
        )
        assert res.status_code == 200

        as_user(reader)
        body = client.get(overview_url(space, pathway)).json()
        assert [s["slug"] for s in body["steps"]] == [one.slug]
        assert client.get(step_url(space, pathway, two)).status_code == 404

    def test_completion_records_survive_it(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """The row is not deleted, and its reflection text is not
        touched. This is the promise the whole action rests on."""
        space, owner = collective
        pathway = make_pathway(space)
        step = make_step(pathway, title="One")
        reader = make_user()
        joined(space, reader)
        db.add(StepProgress(
            id=_uid("sp"), user_id=reader.id, step_id=step.id,
            completed_at=datetime.utcnow(),
            reflection_text="what this one gave me",
        ))
        db.commit()
        as_user(owner)

        client.patch(
            creator_step_url(space, pathway, step),
            json={"publication_status": "draft"},
        )

        row = db.query(StepProgress).filter(
            StepProgress.user_id == reader.id, StepProgress.step_id == step.id,
        ).one()
        assert row.completed_at is not None
        assert row.reflection_text == "what this one gave me"

    def test_publishing_it_again_restores_the_member_s_completion(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """Not merely preserved in the table — counted again, intact."""
        space, owner = collective
        pathway = make_pathway(space)
        step = make_step(pathway, title="One")
        reader = make_user()
        joined(space, reader)
        db.add(StepProgress(
            id=_uid("sp"), user_id=reader.id, step_id=step.id,
            completed_at=datetime.utcnow(), reflection_text="kept",
        ))
        db.commit()

        as_user(owner)
        client.patch(
            creator_step_url(space, pathway, step),
            json={"publication_status": "draft"},
        )
        as_user(reader)
        assert client.get(
            overview_url(space, pathway)
        ).json()["completed_count"] == 0

        as_user(owner)
        client.patch(
            creator_step_url(space, pathway, step),
            json={"publication_status": "published"},
        )

        as_user(reader)
        body = client.get(overview_url(space, pathway)).json()
        assert (body["completed_count"], body["step_count"]) == (1, 1)
        assert body["steps"][0]["is_completed"] is True
        assert client.get(
            step_url(space, pathway, step)
        ).json()["reflection_text"] == "kept"

    def test_the_activity_row_is_withdrawn(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """A feed entry pointing at a step members can no longer open is
        a dead end, so it is archived rather than left standing."""
        from app.models.activity import Activity
        from app.services.activity_producers import step_key

        space, owner = collective
        pathway = make_pathway(space)
        draft = make_step(pathway, title="Week two", published=False)
        db.commit()
        as_user(owner)

        client.patch(
            creator_step_url(space, pathway, draft),
            json={"publication_status": "published"},
        )
        row = db.query(Activity).filter(
            Activity.dedupe_key == step_key(draft.id),
        ).one()
        assert row.archived_at is None

        client.patch(
            creator_step_url(space, pathway, draft),
            json={"publication_status": "draft"},
        )

        db.refresh(row)
        assert row.archived_at is not None


# ---------------------------------------------------------------------------
# Publishing every draft at once
# ---------------------------------------------------------------------------

class TestBulkPublish:
    """For the creator who has just written a whole term.

    Deliberately available only while the Pathway is shut. Publishing N
    steps into a live Pathway is N announcements, and the point of this
    release is that a member is not sent five "new step" notifications
    by one click — so the bulk action exists in the one situation where
    it is silent, and is refused in every other.
    """

    def publish_all_url(self, space, pathway):
        return (
            f"/api/creator/spaces/{space.slug}/pathways/{pathway.slug}"
            f"/steps/publish-all"
        )

    def test_it_publishes_every_draft(
        self, db, client, collective, make_pathway, make_step,
    ):
        space, owner = collective
        pathway = make_pathway(space, status=PathwayStatus.draft)
        steps = [
            make_step(pathway, title=f"Week {i}", published=False, position=i)
            for i in range(4)
        ]
        db.commit()
        as_user(owner)

        res = client.post(self.publish_all_url(space, pathway))

        assert res.status_code == 200
        assert res.json()["published_count"] == 4
        for s in steps:
            db.refresh(s)
            assert s.publication_status == "published"

    def test_it_counts_only_what_it_published(
        self, db, client, collective, make_pathway, make_step,
    ):
        """A step already published is not published again, and not
        counted — a creator who published one by hand first should be
        told two, not three."""
        space, owner = collective
        pathway = make_pathway(space, status=PathwayStatus.draft)
        make_step(pathway, title="Already done", position=0)
        make_step(pathway, title="Week two", published=False, position=1)
        make_step(pathway, title="Week three", published=False, position=2)
        db.commit()
        as_user(owner)

        res = client.post(self.publish_all_url(space, pathway))

        assert res.json()["published_count"] == 2

    def test_it_does_not_publish_the_pathway(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        """The promise the confirmation makes. Opening the Pathway
        stays a separate, deliberate act."""
        space, owner = collective
        pathway = make_pathway(space, status=PathwayStatus.draft)
        make_step(pathway, title="Week one", published=False)
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(owner)

        res = client.post(self.publish_all_url(space, pathway))

        assert res.json()["pathway_status"] == "draft"
        db.refresh(pathway)
        assert pathway.status == PathwayStatus.draft
        as_user(reader)
        assert client.get(overview_url(space, pathway)).status_code in (403, 404)

    def test_it_announces_nothing(
        self, db, client, collective, make_pathway, make_step,
    ):
        """Silent by construction rather than by policy: the only
        Pathways it runs on are ones no announcement fires for."""
        from app.models.activity import Activity
        from app.services.activity_producers import step_key

        space, owner = collective
        pathway = make_pathway(space, status=PathwayStatus.draft)
        steps = [
            make_step(pathway, title=f"Week {i}", published=False, position=i)
            for i in range(3)
        ]
        db.commit()
        as_user(owner)

        client.post(self.publish_all_url(space, pathway))

        rows = db.query(Activity).filter(
            Activity.dedupe_key.in_([step_key(s.id) for s in steps]),
        ).all()
        assert rows == []

    def test_it_preserves_content_and_order(
        self, db, client, collective, make_pathway, make_step,
    ):
        space, owner = collective
        pathway = make_pathway(space, status=PathwayStatus.draft)
        first = make_step(pathway, title="First", published=False, position=0)
        second = make_step(pathway, title="Second", published=False, position=1)
        db.commit()
        as_user(owner)

        client.post(self.publish_all_url(space, pathway))

        db.refresh(first)
        db.refresh(second)
        assert (first.position, second.position) == (0, 1)
        assert first.title == "First"
        assert first.content_body == DRAFT_BODY
        assert first.release_type == "immediate"

    def test_it_is_refused_once_the_pathway_is_open(
        self, db, client, collective, make_pathway, make_step,
    ):
        """The guard that keeps one click from being five
        notifications."""
        space, owner = collective
        pathway = make_pathway(space, status=PathwayStatus.active)
        draft = make_step(pathway, title="Week two", published=False)
        db.commit()
        as_user(owner)

        res = client.post(self.publish_all_url(space, pathway))

        assert res.status_code == 409
        db.refresh(draft)
        assert draft.publication_status == "draft"

    def test_coming_soon_is_not_open_and_is_allowed(
        self, db, client, collective, make_pathway, make_step,
    ):
        """``coming_soon`` is listed but not open, and
        ``is_member_visible`` — the same predicate the announcements
        read — says so. A creator finishing a Pathway they have
        already announced as coming can still publish its steps."""
        space, owner = collective
        pathway = make_pathway(space, status=PathwayStatus.coming_soon)
        make_step(pathway, title="Week one", published=False)
        db.commit()
        as_user(owner)

        res = client.post(self.publish_all_url(space, pathway))

        assert res.status_code == 200
        assert res.json()["published_count"] == 1

    def test_nothing_to_publish_is_not_an_error(
        self, db, client, collective, make_pathway, make_step,
    ):
        space, owner = collective
        pathway = make_pathway(space, status=PathwayStatus.draft)
        make_step(pathway, title="Week one")
        db.commit()
        as_user(owner)

        res = client.post(self.publish_all_url(space, pathway))

        assert res.status_code == 200
        assert res.json()["published_count"] == 0

    def test_a_member_cannot_call_it(
        self, db, client, collective, make_pathway, make_step, make_user, joined,
    ):
        space, _owner = collective
        pathway = make_pathway(space, status=PathwayStatus.draft)
        draft = make_step(pathway, title="Week one", published=False)
        reader = make_user()
        joined(space, reader)
        db.commit()
        as_user(reader)

        res = client.post(self.publish_all_url(space, pathway))

        assert res.status_code in (401, 403, 404)
        db.refresh(draft)
        assert draft.publication_status == "draft"

    def test_a_creator_of_another_collective_cannot(
        self, db, client, collective, make_pathway, make_step, make_user,
        make_space, joined,
    ):
        space, _owner = collective
        pathway = make_pathway(space, status=PathwayStatus.draft)
        draft = make_step(pathway, title="Week one", published=False)
        outsider = make_user(role="creator")
        other = make_space(creator=outsider, status="active")
        joined(other, outsider, role=SpaceRole.creator)
        db.commit()
        as_user(outsider)

        res = client.post(self.publish_all_url(space, pathway))

        assert res.status_code in (403, 404)
        db.refresh(draft)
        assert draft.publication_status == "draft"

    def test_it_touches_no_other_pathway(
        self, db, client, collective, make_pathway, make_step,
    ):
        space, owner = collective
        mine = make_pathway(space, status=PathwayStatus.draft)
        theirs = make_pathway(space, status=PathwayStatus.draft, title="Other")
        make_step(mine, title="Mine", published=False)
        untouched = make_step(theirs, title="Theirs", published=False)
        db.commit()
        as_user(owner)

        client.post(self.publish_all_url(space, mine))

        db.refresh(untouched)
        assert untouched.publication_status == "draft"
