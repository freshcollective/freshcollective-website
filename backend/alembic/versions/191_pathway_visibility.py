"""Who may discover a Pathway, asked separately from what it costs.

Revision ID: 191
Revises: 190
Create Date: 2026-11-29

One additive column, defaulting to today's behaviour.

``pathways.visibility`` — ``'public'`` (anyone may see the card and read
the About page) or ``'members'`` (only active members of the Collective
may). It governs **discovery only**. What a person may actually open is
still ``access_type`` plus membership plus entitlements, unchanged, and
nothing here grants or removes access to a single step.

Why a column rather than more meaning on ``access_type``
--------------------------------------------------------
``access_type`` was already carrying both jobs, and the two had drifted
apart in opposite directions:

* its Creator Studio label for ``included`` reads "Members only — only
  signed-in members of this Collective can **see** or begin this
  Pathway", while every About page has in fact been readable by anyone;
* its label for ``free`` reads "Public", which conflates "costs
  nothing" with "visible to strangers" — two things a creator may
  reasonably want to set differently.

So the promise and the behaviour could not both be honoured while one
column answered both questions. Splitting them is what lets a creator
have a paid Pathway with a public sales page *and* a free Pathway that
only members can find.

Why the default is ``public``
----------------------------
Every existing published Pathway is discoverable today — the listing
filter reads ``status`` alone (see ``spaces/pathway_visibility.py``,
which documents "status, not access" as deliberate). Defaulting to
``'public'`` is therefore the no-op: this migration changes what no
creator sees and hides no creator's work. The alternative — defaulting
to ``members`` to match the old ``included`` label — would silently
remove public reach from live Collectives, which is a product decision
and not a migration's to make.

A plain ``String`` rather than a native enum, matching
``spaces.join_policy`` (migration 136) and for the same reasons: a
small closed vocabulary that is queried, and a value the application
validates on write and tolerates on read.
"""

from alembic import op
import sqlalchemy as sa

revision = "191"
down_revision = "190"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "pathways",
        sa.Column(
            "visibility",
            sa.String(length=20),
            nullable=False,
            server_default="public",
        ),
    )
    # The listing query filters on it for every signed-out visitor and
    # every signed-in non-member, alongside ``status``. Partial on the
    # restricted value so the index stays small — the overwhelming
    # majority of Pathways are public, which is also the default.
    op.create_index(
        "ix_pathways_members_only",
        "pathways",
        ["space_id"],
        unique=False,
        postgresql_where=sa.text("visibility = 'members'"),
    )


def downgrade() -> None:
    op.drop_index("ix_pathways_members_only", table_name="pathways")
    op.drop_column("pathways", "visibility")
