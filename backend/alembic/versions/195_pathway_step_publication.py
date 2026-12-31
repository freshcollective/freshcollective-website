"""A Pathway Step can be prepared before anybody is shown it.

Revision ID: 195
Revises: 194
Create Date: 2026-12-31

One additive column: ``pathway_steps.publication_status``, holding
``'draft'`` or ``'published'``.

A creator adding a step to a Pathway that is already open had no way to
work on it privately — the step appeared to members the moment it was
created, usually with a title and nothing else, and (on a live Pathway)
announced itself to the whole Collective. This column is the missing
half of the publication model: the Pathway says whether the journey is
open, and each step now says whether *it* is ready to be walked.

It grants nothing. A published step inside a draft Pathway is still
unreachable, and a published step in an open Pathway still answers to
access, entitlement and the drip-release rules exactly as before. The
only question this column decides is whether members are shown the step
at all. See ``app/spaces/step_visibility.py``, which documents the
three-axis split the Pathway columns already follow.

Why existing rows are published and new ones are drafts
--------------------------------------------------------
Those are two different defaults, and the migration deliberately sets
both.

Every step that exists today is visible to members today. Backfilling
them as ``'published'`` is therefore the no-op: no Collective loses
content, no member loses a step mid-Pathway, and no completion record
changes meaning. Defaulting them to ``'draft'`` would empty every live
Pathway on deploy, which is the one outcome this release must not have.

New steps are the opposite case — unfinished until their author says
otherwise — so after the backfill the column's default is altered to
``'draft'``. The ORM carries the same default, so the two agree
whichever way a row is written; the database default is what protects a
row inserted by a script or a future code path that has not been taught
about the column.

The order matters: ``server_default='published'`` on ``add_column`` is
what fills the existing rows in a single statement, and the
``alter_column`` afterwards changes only what *subsequent* inserts
receive. Reversing the two would publish every future step.

A plain ``String`` rather than a native enum, matching
``community_posts.publication_status`` (the closest precedent, same
vocabulary, same job) and ``event_series.status``. A two-value column
the application validates on write does not need a type that has to be
migrated to extend.

No index. Every query that reads this column is already bounded by
``pathway_id``, which ``ix_pathway_steps_pathway_position`` covers, and
a step list is tens of rows rather than thousands.
"""

import sqlalchemy as sa
from alembic import op

revision = "195"
down_revision = "194"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Step one: add the column and backfill every existing row as
    # published, in one statement, because that is what members can see
    # right now.
    op.add_column(
        "pathway_steps",
        sa.Column(
            "publication_status",
            sa.String(length=16),
            nullable=False,
            server_default="published",
        ),
    )
    # Step two: and from here on, a new step arrives as a draft.
    op.alter_column(
        "pathway_steps",
        "publication_status",
        server_default="draft",
        existing_type=sa.String(length=16),
        existing_nullable=False,
    )


#: Set to ``1`` to allow :func:`downgrade` to run even when drafts
#: exist. Named rather than implied so that publishing somebody's
#: unfinished work is something an operator has to *say*, in a command
#: whose history records that they said it.
_OVERRIDE_ENV = "FC_ALLOW_STEP_PUBLICATION_DOWNGRADE"


def downgrade() -> None:
    """Drop the column — and refuse to, once it is holding decisions.

    This downgrade is for a mistake caught before anybody used the
    feature. After that it is not a rollback at all: dropping the
    column destroys every creator's draft/published decision with no
    way to reconstruct it, and simultaneously shows every unfinished
    step to members, because the code that reads the column goes with
    it. Reverting a restriction is itself the incident.

    So it stops, and says what to do instead. The check is on the data
    rather than on a date or a flag: a database with no drafts in it
    has nothing to lose, which is exactly the pre-release case this
    downgrade was written for, and the round-trip test relies on it.

    ``FC_ALLOW_STEP_PUBLICATION_DOWNGRADE=1`` proceeds anyway, for the
    operator who has read the count, decided those steps may be
    published, and wants that decision on the record.
    """
    import os

    bind = op.get_bind()
    drafts = bind.execute(
        sa.text(
            "SELECT count(*) FROM pathway_steps "
            "WHERE publication_status <> 'published'"
        )
    ).scalar_one()

    if drafts and os.getenv(_OVERRIDE_ENV) != "1":
        raise RuntimeError(
            f"Refusing to drop pathway_steps.publication_status: {drafts} "
            "step(s) are drafts, and dropping the column would publish "
            "them to members and destroy the record of which they were. "
            "Roll the application forward instead, or revert fc-web only "
            "— the restriction is enforced in fc-api, so an older "
            "frontend still cannot show a draft step. If you have read "
            "that count and intend to publish those steps, re-run with "
            f"{_OVERRIDE_ENV}=1."
        )

    op.drop_column("pathway_steps", "publication_status")
