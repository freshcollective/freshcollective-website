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


def downgrade() -> None:
    op.drop_column("pathway_steps", "publication_status")
