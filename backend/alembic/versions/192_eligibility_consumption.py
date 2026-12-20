"""An invitation or an approval authorises one admission, not lifetime access.

Revision ID: 192
Revises: 191
Create Date: 2026-12-20

Two additive timestamp columns, one index swap, and two backfills that
classify every existing row from facts already in the database.

The rule this serves
--------------------
Eligibility is **consumed on successful admission** — not when somebody
opens a checkout, not when a payment starts. So somebody who joins a
restricted Collective, leaves of their own accord and wants to come
back needs fresh eligibility, while nothing changes for a Collective
anybody may join.

Until now the two records expressed this differently and neither
expressed it well:

* an invitation was **deleted** on acceptance, which consumed it and
  destroyed the record of it in the same stroke;
* an approved access request was left ``approved`` forever, which kept
  the record and never consumed anything — so one approval granted a
  standing right to rejoin indefinitely.

``accepted_at`` and ``admitted_at`` separate the two jobs: the row
survives as history, and a non-null timestamp is what makes it spent.

Why the unique index has to change with it
-------------------------------------------
``space_invitations`` is unique on ``(space_id, email)``, and deletion
is what used to free that pair for a future invitation. Keeping
accepted rows would make a re-invitation collide with the spent one. So
the constraint becomes **partial** — unique only among the outstanding
ones. "One live invitation per email per Collective" is preserved
exactly; what is newly allowed is a history behind it.

Deployed in two steps, and that is the point
---------------------------------------------
This revision adds the columns and swaps the index and **performs no
backfill**. Revision 193 does that, separately and afterwards.

The reason is behavioural, not schema-level. Old code reads neither
column and both token lookups filter on ``token`` alone, so an
instance still serving during a rollout cannot recognise a spent
invitation: it would accept one, admit somebody who should need fresh
eligibility, and delete the history row on the way out. Its
"already been invited" pre-check is unfiltered too, so a spent row
would make it refuse a legitimate new invitation.

None of that can happen while **no spent rows exist**. With the
backfill held back, this revision is behaviourally inert for old code
— the partial index enforces exactly what the total constraint did
when every row has ``accepted_at IS NULL`` — so the schema can land,
the new code can take over, and only then does 193 create the first
spent rows.

Backfill (revision 193): classified, not guessed
-------------------------------------------------
**Approved access requests → admitted.** In the deployed code,
``approve_access_request`` reaches ``req.status = "approved"`` only
after a membership exists: the plan-allowance guard raises before it,
and the membership insert sits above it in the same transaction. So an
``approved`` row has always meant an admission happened, and
``updated_at`` is the moment it did. This is a structural fact about
the code path rather than an inference from the data — which is why it
can be backfilled without ambiguity.

The paid behaviour where approval *stops short* of admission is not
deployed, so no row can have been written under it.

**Invitations → spent unless demonstrably still outstanding.**
An invitation whose email matches a **current** member has already done
its job — that person was admitted by some other door, usually a manual
add. An invitation belonging to somebody who has since been **removed**
is spent too, because the rule is that leaving means following the
Collective's usual joining requirements to return; we do not attempt to
reconstruct whose invitation originally let them in.

The one thing preserved against that is a **genuine re-invitation**: an
invitation created after ``removed_at`` is a creator asking somebody
back and stays live. Where ``removed_at`` is NULL the order cannot be
established, and an ambiguous legacy record resolves to **spent** — the
accepted cost being that the person asks again or is re-invited.

Invitations to people with no membership here at all are untouched and
stay live.

Reversible: the downgrade drops both columns and restores the total
unique constraint. It cannot restore invitations deleted before this
revision, because those rows are already gone.
"""

from alembic import op
import sqlalchemy as sa


revision = "192"
down_revision = "191"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "space_invitations",
        sa.Column("accepted_at", sa.DateTime(timezone=False), nullable=True),
    )
    op.add_column(
        "space_access_requests",
        sa.Column("admitted_at", sa.DateTime(timezone=False), nullable=True),
    )

    # One *live* invitation per email per Collective; spent ones may
    # accumulate behind it as history.
    op.drop_constraint(
        "space_invitations_space_email_unique",
        "space_invitations",
        type_="unique",
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_space_invitations_live_email "
        "ON space_invitations (space_id, email) "
        "WHERE accepted_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_space_invitations_live_email")
    # Restoring the total constraint requires the spent duplicates to be
    # gone first; a downgrade on a database that has accumulated history
    # must remove it, because the old shape cannot represent it.
    op.execute(
        "DELETE FROM space_invitations WHERE accepted_at IS NOT NULL"
    )
    op.create_unique_constraint(
        "space_invitations_space_email_unique",
        "space_invitations",
        ["space_id", "email"],
    )
    op.drop_column("space_access_requests", "admitted_at")
    op.drop_column("space_invitations", "accepted_at")
