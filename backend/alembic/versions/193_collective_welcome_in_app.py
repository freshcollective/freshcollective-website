"""Turn the in-app channel on for the Collective welcome.

Revision ID: 193
Revises: 192
Create Date: 2026-12-20

Migration 165 created the ``collective_welcome`` category with three
channel defaults and left in-app switched **off**, with an explicit
note on the row::

    # In-app is DISABLED until it is supported. No in-app welcome
    # template exists and ``PROVIDER_MAP`` registers email only for
    # this category, so an enabled default would advertise a channel
    # that delivers nothing ... Flip this to True in the same change
    # that adds the template and the provider entry, not before.

This is that change. The template
(``collective.membership.welcome.in_app``) and the
``(collective_welcome, in_app)`` provider entry land with it, so the
switch no longer promises a notification that cannot arrive.

Why a welcome was missing in-app at all
---------------------------------------

Every admission pathway already emits the same
``collective.membership.welcome`` event — joining, accepting an
invitation, an approved access request, a creator manually adding a
member, and the paid activation webhooks. The event was never the
problem. It had one template, for email, so email is all that was ever
produced.

A *paid* joiner appeared to behave differently only because a second,
unrelated event fires on that path:
``collective.membership.purchased`` (category ``purchases``) has both
an email and an in-app template. So a paid member saw an in-app
notification about their **purchase**, and a free member saw nothing —
not because the welcome treated them differently, but because the
purchase notification does not exist for a free admission.

What this does NOT do
---------------------

Nothing retrospective, on exactly the terms migration 165 set out.
Routing is invoked at emit time and nowhere else — there is no
scanner, no cron and no replay endpoint — so welcome events already
written stay inert. No existing member receives a notification for a
Collective they joined before this deploys.

Member overrides are untouched. A member who has already set their own
``(collective_welcome, in_app)`` preference keeps it: this moves the
*default* only, and ``get_effective_preference`` prefers a stored row
over the default in both directions.

Email is untouched. ``(collective_welcome, email_transactional)``
keeps ``default_enabled = true``, unlocked, exactly as 165 left it.
"""

from alembic import op
import sqlalchemy as sa

revision = "193"
down_revision = "192"
branch_labels = None
depends_on = None


#: The deterministic id scheme migration 097 established for this
#: table, and the id 165 inserted this row under.
_ROW_ID = "ccd_collective_welcome_in_app"


def upgrade() -> None:
    result = op.get_bind().execute(
        sa.text(
            "UPDATE communication_channel_defaults "
            "SET default_enabled = true "
            "WHERE category_key = 'collective_welcome' "
            "AND channel = 'in_app'"
        )
    )
    if result.rowcount:
        return

    # The row 165 seeded is missing. An UPDATE alone would report
    # success and change nothing, and the first welcome after deploy
    # would then fail routing rather than go quiet:
    # ``get_effective_preference`` raises ``UnsupportedChannelError``
    # for a (category, channel) pair with no default row, and in_app
    # is now in ``PROVIDER_MAP`` so it is attempted on every join.
    # Seeding it here makes the migration idempotent and the outcome
    # the same either way.
    op.execute(
        sa.text(
            "INSERT INTO communication_channel_defaults "
            "(id, category_key, channel, default_enabled, is_locked) "
            "VALUES (:id, 'collective_welcome', 'in_app', true, false)"
        ).bindparams(id=_ROW_ID)
    )


def downgrade() -> None:
    # Returns the default to what 165 seeded. Member overrides are
    # deliberately left alone: someone who switched the in-app welcome
    # off while it was live has made a choice, and a downgrade is an
    # operational step rather than a reason to forget it.
    op.execute(
        sa.text(
            "UPDATE communication_channel_defaults "
            "SET default_enabled = false "
            "WHERE category_key = 'collective_welcome' "
            "AND channel = 'in_app'"
        )
    )
