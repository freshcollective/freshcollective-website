"""Spend the historical invitations and approvals that have been used.

Revision ID: 194
Revises: 193
Create Date: 2026-12-20

The data half of revision 192, deliberately separated from it.

192 adds ``accepted_at`` and ``admitted_at`` and leaves every row
outstanding, which is behaviourally identical to the old schema for
code that does not read them. This revision creates the first spent
rows, and must therefore run **after** the code that understands them
is serving — otherwise an old instance would accept a spent invitation
and delete its history.

What it classifies, and on what evidence, is documented at length in
192's docstring. In short: approvals, because the deployed
``approve_access_request`` could not reach ``approved`` without
admitting somebody; invitations, where the person is demonstrably in,
or was in and left before the invitation could have been a genuine
re-invitation. Ambiguous legacy records resolve to **spent** — leaving
a Collective means following its usual joining requirements to return.

Idempotent: every statement is guarded on ``IS NULL``, so a re-run
changes nothing.

STAGING PLAN — this revision must ship in its OWN release
----------------------------------------------------------
Required by the blueprint's migration policy, which says a migration
whose ``upgrade()`` is not safe against the *currently-live* code must
ship as an explicit, staged multi-deploy plan documented in the
migration file. This is that documentation.

fc-api runs ``preDeployCommand: alembic upgrade head``, against the
newly-built image but **before any traffic is cut over** — so the old
version is still serving while it runs. ``head`` applies *every*
pending revision in one step. Shipping 192 and this backfill together
therefore
creates the first spent rows while the old code is still answering
requests, which is precisely what splitting them was meant to prevent:

* both token lookups in the old code filter on ``token`` alone, so it
  cannot recognise a spent invitation — it would accept one, admit
  somebody who should need fresh eligibility, and **delete the history
  row** on the way out;
* its "already been invited" pre-check is unfiltered, so a spent row
  would make it refuse a legitimate new invitation.

Splitting the revisions is necessary but **not sufficient**. The
sequence is:

1. Release A — 192 only. This revision must NOT be in the tree, or
   ``upgrade head`` will apply it too. 192 is behaviourally inert for
   old code: with no spent rows, the partial unique index enforces
   exactly what the dropped constraint did.
   **Shipped: commit a25452f, alembic head 192.**
2. Confirm the release is healthy and the new code is serving.
3. Release B — add this revision. Its backfill now lands with only
   new code running.

Revision 193 (the in-app Collective welcome) was numbered between the
two and carries no such constraint: it updates one configuration row
and is safe against old and new code alike. It is sequenced ahead of
this backfill only to keep the chain linear, and shipping it does not
start Release B.

Running both in one release is not a smaller version of this plan; it
is the thing the plan exists to avoid.
"""

from alembic import op


revision = "194"
down_revision = "193"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Every approved request still carrying no ``admitted_at`` has
    # been reviewed and is historical. All six were enumerated in
    # production and agreed spent, so they are stamped.
    #
    # Two earlier attempts at being clever are deliberately gone:
    #
    #   * requiring a membership row whose removal postdates the
    #     approval — a legacy removal records no ``removed_at``, so
    #     two of the six would have been missed;
    #   * ``m.joined_at >= r.updated_at``, on the assumption that an
    #     approval which let somebody in must predate their arrival.
    #     It is the wrong way round: the deployed code created the
    #     membership and *then* stamped the request, so the real rows
    #     read joined_at=…:13.18036, updated_at=…:13.192191 — twelve
    #     milliseconds the wrong side. Both Beach Life rows would have
    #     been missed. Sub-second ordering between two writes in one
    #     transaction is not a fact to reason from.
    #
    # The rule this enforces is the established one: a former member
    # needs fresh eligibility, and an old approval is not a standing
    # right to return.
    #
    # **Precondition.** This is only correct because nothing *should*
    # be outstanding by the time it runs:
    #
    #   * the recording defect is fixed first — ``join_space``'s
    #     rejoin branch reactivated a membership without spending the
    #     eligibility behind it, which is how an approved request
    #     survived a successful readmission with ``admitted_at`` NULL.
    #     That fix ships before this migration, not with it;
    #   * ``PAID_COLLECTIVE_MEMBERSHIP_ENABLED`` is false, so no
    #     approval is legitimately waiting on a payment. With the flag
    #     on, an approved-and-unpaid request would be a genuinely
    #     outstanding row and this clause would wrongly retire it.
    #
    # Re-enumerate the outstanding rows immediately before shipping.
    # If any postdate the recording fix, stop: that is a live
    # recording problem, and stamping it here would hide it rather
    # than fix it.
    op.execute(
        "UPDATE space_access_requests "
        "SET admitted_at = updated_at "
        "WHERE status = 'approved' AND admitted_at IS NULL"
    )

    # An invitation to somebody who is demonstrably already in has been
    # spent. Going forward every admission consumes it, whichever door
    # was used; this is the catch-up for rows written before that.
    op.execute(
        """
        UPDATE space_invitations AS i
        SET accepted_at = timezone('UTC', NOW())
        WHERE i.accepted_at IS NULL
          AND EXISTS (
              SELECT 1
              FROM space_memberships AS m
              JOIN users AS u ON u.id = m.user_id
              WHERE m.space_id = i.space_id
                AND lower(u.email) = lower(i.email)
                AND m.status <> 'removed'
          )
        """
    )

    # And one for somebody who was in and has since been removed.
    #
    # The rule, decided 20 December: **somebody who has left follows
    # the Collective's usual joining requirements to return.** We do
    # not try to reconstruct whose invitation originally admitted them.
    # So a removed member's invitation is spent unless it is
    # *demonstrably* a new one issued after they left.
    #
    # "Demonstrably" is doing real work. An invitation created after
    # ``removed_at`` is a creator asking somebody back, and
    # invalidating that would be the one failure to avoid — it stays
    # live. Everything else goes:
    #
    # * created at or before ``removed_at`` — spent by the membership
    #   it preceded;
    # * ``removed_at IS NULL`` (rows predating migration 166) — the
    #   order **cannot** be established, and an ambiguous legacy record
    #   resolves to spent rather than to ongoing eligibility. The cost
    #   is bounded and visible: that person asks again, or the creator
    #   re-invites them. The alternative cost is an invitation nobody
    #   remembers issuing working for ever.
    #
    # Either way the row survives with its ``accepted_at`` stamp, so
    # the Collective keeps the record of who was invited and when.
    #
    # Note there can be at most one invitation per ``(space_id, email)``
    # in legacy data — that was the old unique constraint — so this
    # cannot spend an old invitation while a newer one for the same
    # person sits beside it.
    op.execute(
        """
        UPDATE space_invitations AS i
        SET accepted_at = timezone('UTC', NOW())
        WHERE i.accepted_at IS NULL
          AND EXISTS (
              SELECT 1
              FROM space_memberships AS m
              JOIN users AS u ON u.id = m.user_id
              WHERE m.space_id = i.space_id
                AND lower(u.email) = lower(i.email)
                AND m.status = 'removed'
                AND (
                    m.removed_at IS NULL
                    OR i.created_at <= m.removed_at
                )
          )
        """
    )


def downgrade() -> None:
    """Deliberately a no-op, and not from laziness.

    Un-spending these rows would mean knowing which of them this
    revision marked, and the stamp records when a row was spent rather
    than by what. Clearing them all would re-grant standing eligibility
    to everybody who has ever left a restricted Collective — the exact
    thing the revision exists to remove — on top of wiping genuine
    acceptances recorded since.

    The schema rollback lives in 192. This is data, and the forward fix
    for a wrongly spent row is to issue a fresh invitation, which is a
    creator action taking seconds.
    """
