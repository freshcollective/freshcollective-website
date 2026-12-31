"""The diagnostic has to work the first time it is run.

It exists to be pasted into the fc-api Render Shell when a creator
reports a blank image, and it is the only way to tell an unrecognised
upload apart from a CSP-blocked external URL without an authenticated
browser session. A diagnostic that crashes there is worse than none at
all, and the empty case is the only branch a smoke run reaches — so the
interesting ones are seeded and asserted here.

Asserting on printed output rather than a return value is deliberate:
the output *is* the product. If a line stops appearing, the operator
reading it loses the answer.
"""

from __future__ import annotations

import uuid

import pytest

from app.models.platform import (
    CreatorMediaAsset,
    Pathway,
    PathwayStep,
    PathwayStepBlock,
    PathwayType,
    StepBlockType,
)
from scripts.diagnose_pathway_step_images import csp_verdict, report


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def scenario(db, make_space, make_user):
    """One Pathway, one step, and every block shape that matters."""
    owner = make_user(role="creator")
    space = make_space(creator=owner, is_public=True, status="active")
    pathway = Pathway(
        id=_uid("pw"), space_id=space.id, slug="free-monthly-challenges",
        title="Free Monthly Challenges",
        pathway_type=PathwayType.guided_experience,
        access_type="free", visibility="public", status="active",
    )
    db.add(pathway)
    db.flush()
    step = PathwayStep(
        id=_uid("st"), pathway_id=pathway.id,
        slug="december-advent-calendars",
        title="December – Advent Calendars", position=0,
        # The diagnostic is read about live content, so its fixture is
        # a published step. A draft one is refused to members by
        # design, and the report says so in its own words.
        publication_status="published",
    )
    db.add(step)
    db.flush()

    key = f"media/{space.slug}/{uuid.uuid4().hex}_advent.png"
    asset = CreatorMediaAsset(
        id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
        title="Advent", original_filename="advent.png",
        stored_filename="advent.png", storage_path=key,
        file_url=f"/api/uploads/{key}", mime_type="image/png",
        media_type="image", file_size_bytes=10, extension="png",
        status="active",
    )
    db.add(asset)
    db.flush()

    db.add_all([
        # Recognised upload.
        PathwayStepBlock(
            id=_uid("sb"), step_id=step.id, block_type=StepBlockType.image,
            position=0, media_asset_id=asset.id,
            label="Image only (PDF and links above)",
        ),
        # External URL on a host the CSP does not allow.
        PathwayStepBlock(
            id=_uid("sb"), step_id=step.id, block_type=StepBlockType.image,
            position=1, embed_url="https://images.example.net/advent.png",
        ),
        # No source at all.
        PathwayStepBlock(
            id=_uid("sb"), step_id=step.id, block_type=StepBlockType.image,
            position=2,
        ),
    ])
    db.flush()
    return space, pathway, key


class TestTheCspVerdict:
    @pytest.mark.parametrize("url", [
        "/api/uploads/media/embody/x.png",
        "data:image/png;base64,AAAA",
        "blob:https://freshcollective.au/abc",
        "https://freshcollective.au/x.png",
        "https://abc.r2.cloudflarestorage.com/x.png",
        "https://pub-1.r2.dev/x.png",
    ])
    def test_allowed_sources_read_as_allowed(self, url):
        assert "BLOCKED" not in csp_verdict(url)

    @pytest.mark.parametrize("url", [
        "https://images.example.net/x.png",
        "https://i.imgur.com/x.png",
        "http://dropbox.com/x.png",
        # The trap a naive substring check would fall for: a host that
        # merely *contains* an allowed name.
        "https://r2.dev.evil.example/x.png",
        "https://notfreshcollective.au/x.png",
    ])
    def test_other_hosts_read_as_blocked(self, url):
        assert "BLOCKED BY CSP" in csp_verdict(url), url

    def test_an_unparseable_url_is_named_rather_than_crashing(self):
        assert csp_verdict("::::") == "UNPARSEABLE"


class TestTheReport:
    def test_it_names_each_block_shape(self, db, scenario, capsys):
        space, pathway, _key = scenario
        report(db, space.slug, pathway.slug)
        out = capsys.readouterr().out

        # The recognised upload.
        assert "source       : uploaded asset" in out
        assert "reference RECOGNISED" in out
        assert "free-monthly-challenges" in out
        # The creator's own label, which is how an operator matches a
        # row to what they saw on screen.
        assert "Image only (PDF and links above)" in out
        # The external URL, and the verdict that settles it.
        assert "source       : EXTERNAL embed_url" in out
        assert "BLOCKED BY CSP" in out
        # The empty block.
        assert "NO SOURCE" in out
        # And the anonymous expectation, stated so a reader can check it.
        assert "anonymous may read: False" in out

    def test_it_reports_an_unrecognised_upload_as_such(
        self, db, scenario, capsys, make_space, make_user,
    ):
        """The outcome the whole script exists to distinguish.

        Reached by moving the asset to a *real* other Collective, which
        is a genuine way a reference goes unmatched — the authoriser
        scopes every lookup by ``space_id``. Inventing an id instead
        fails the foreign key, which is the database being right.
        """
        space, pathway, key = scenario
        other = make_space(
            creator=make_user(role="creator"), is_public=True, status="active")
        asset = db.query(CreatorMediaAsset).filter_by(storage_path=key).one()
        asset.space_id = other.id
        db.flush()
        report(db, space.slug, pathway.slug)
        out = capsys.readouterr().out
        assert "NOT RECOGNISED" in out
        assert "CROSS-COLLECTIVE" in out

    def test_a_dangling_reference_cannot_occur(self, db, scenario):
        """``pathway_step_blocks.media_asset_id`` carries a foreign key,
        so the script's DANGLING branch is unreachable in a healthy
        database.

        Asserted rather than simulated, because trying to simulate it is
        what proved the point. The branch stays in the script as cheap
        defence — it would be the only thing standing between an
        operator and a ``NoneType`` traceback if that constraint were
        ever dropped — and this test records why it looks dead.
        """
        import pytest as _pytest
        from sqlalchemy.exc import IntegrityError
        _space, _pathway, _key = scenario
        block = db.query(PathwayStepBlock).order_by(
            PathwayStepBlock.position).first()
        block.media_asset_id = _uid("ma")
        with _pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    def test_a_missing_pathway_says_so_without_raising(self, db, capsys):
        report(db, "no-such-collective", "no-such-pathway")
        assert "No Pathway" in capsys.readouterr().out

    def test_it_prints_the_pathway_settings_a_reader_needs(
        self, db, scenario, capsys,
    ):
        space, pathway, _key = scenario
        report(db, space.slug, pathway.slug)
        out = capsys.readouterr().out
        for field in ("access_type", "visibility", "status", "is_public"):
            assert field in out, f"{field} missing from the header"


class TestItLooksInsideColumns:
    """The shape that prompted the whole hunt.

    A nested image has no ``media_asset_id``, so a diagnostic that only
    read that column would report "no media" for the very step somebody
    is standing in front of — the most expensive kind of wrong answer.
    """

    @pytest.fixture
    def nested(self, db, make_space, make_user):
        import json
        owner = make_user(role="creator")
        space = make_space(creator=owner, is_public=True, status="active")
        pathway = Pathway(
            id=_uid("pw"), space_id=space.id, slug="fmc",
            title="Free Monthly Challenges",
            pathway_type=PathwayType.guided_experience,
            access_type="free", visibility="public", status="active",
        )
        db.add(pathway)
        db.flush()
        step = PathwayStep(
            id=_uid("st"), pathway_id=pathway.id, slug="december",
            title="December", position=0,
            publication_status="published",
        )
        db.add(step)
        db.flush()
        key = f"media/{space.slug}/{uuid.uuid4().hex}_advent.png"
        asset = CreatorMediaAsset(
            id=_uid("ma"), space_id=space.id, uploaded_by_user_id=owner.id,
            title="Advent", original_filename="a.png",
            stored_filename="a.png", storage_path=key,
            file_url=f"/api/uploads/{key}", mime_type="image/png",
            media_type="image", file_size_bytes=10, extension="png",
            status="active",
        )
        db.add(asset)
        db.flush()
        db.add(PathwayStepBlock(
            id=_uid("sb"), step_id=step.id, block_type=StepBlockType.columns,
            position=0, content=json.dumps({
                "layout": {"kind": "columns", "variant": "50-50"},
                "cells": [
                    {"content": "<p>text</p>"},
                    {"kind": "image", "content": "",
                     "image": {"assetId": asset.id,
                               "url": f"/uploads/{key}"}},
                ],
            }),
        ))
        # And an external one nested beside it, since a columns block
        # can carry either.
        db.add(PathwayStepBlock(
            id=_uid("sb"), step_id=step.id, block_type=StepBlockType.columns,
            position=1, content=json.dumps({
                "layout": {"kind": "columns", "variant": "50-50"},
                "cells": [
                    {"kind": "image", "content": "",
                     "image": {"url": "https://images.example.net/x.png"}},
                ],
            }),
        ))
        db.flush()
        return space, pathway, key, asset

    def test_it_reports_the_nested_reference_and_its_verdict(
        self, db, nested, capsys,
    ):
        space, pathway, key, asset = nested
        report(db, space.slug, pathway.slug)
        out = capsys.readouterr().out
        assert "nested image refs" in out
        assert asset.id in out
        assert "storage_path=" in out
        assert "authoriser recognises it in" in out
        assert "fmc" in out, "the Pathway should be recognised after the fix"

    def test_it_gives_a_csp_verdict_for_a_nested_external_url(
        self, db, nested, capsys,
    ):
        space, pathway, _key, _asset = nested
        report(db, space.slug, pathway.slug)
        assert "BLOCKED BY CSP" in capsys.readouterr().out

    def test_a_columns_block_with_no_images_says_so(
        self, db, nested, capsys,
    ):
        import json
        space, pathway, _key, _asset = nested
        step = db.query(PathwayStep).filter(
            PathwayStep.pathway_id == pathway.id).one()
        db.add(PathwayStepBlock(
            id=_uid("sb"), step_id=step.id, block_type=StepBlockType.columns,
            position=2, content=json.dumps({
                "layout": {"kind": "columns", "variant": "50-50"},
                "cells": [{"content": "<p>just words</p>"}],
            }),
        ))
        db.flush()
        report(db, space.slug, pathway.slug)
        assert "no image cells" in capsys.readouterr().out
