"""A preference category of its own for managing a Collective.

Revision ID: 196
Revises: 195
Create Date: 2027-01-02

Why
---
Topic ``collective_updates`` mapped to category ``community``, which
also carries topic ``conversations``. One preference therefore governed
two unrelated things:

* **conversations** — a post in a channel I follow. I receive this as a
  *member*, of every Collective I belong to.
* **collective_updates** — somebody joined, somebody asked to join.
  I receive this as the person who *runs* a Collective.

A creator who silenced community email to stop conversation traffic
also silenced every arrival notification, and a creator who wanted
arrivals had to accept every post. The two are not the same kind of
message and a member who is not a creator never receives the second at
all.

The alternative was a role dimension on the preference model — a
``(user, category, channel, role)`` key. That is a redesign of
preferences to express something a category already expresses, so: a
category.

This follows the precedent migration 165 set for
``collective_welcome`` — a narrow category so one class of message can
be controlled on its own.

What moves
----------
Topic ``collective_updates`` is remapped from ``community`` to
``collective_management`` in ``app/comms/categories.py``. It carries
exactly four events, all creator-facing membership activity::

    collective.membership.joined          (immediate)
    collective.access_request.received    (immediate)
    collective.membership.left            (silent)
    collective.membership.role_changed    (silent)

Nothing financial and nothing account-related moves with it.
``collective.purchase.received`` is on topic ``purchases`` and stays
there — an essential money message does not belong in an optional
category. Topic ``conversations`` keeps ``community`` unchanged, so
every member's conversation preference means exactly what it meant
yesterday.

Preserving explicit choices
---------------------------
This is the part that needed care. A creator who explicitly set
``community / email_transactional = silent`` holds an override row on
**community**. After the remap, arrival notifications resolve against
**collective_management**, where that creator has no row — so they
would inherit the new category's default (enabled) and start receiving
email they had explicitly switched off.

So the upgrade copies every existing explicit ``community`` override to
``collective_management``, per channel. Nobody's effective experience
changes at the moment of migration:

* explicit ``silent`` on community  → explicit ``silent`` on both;
* explicit ``immediate``            → explicit ``immediate`` on both;
* no row at all                     → no row, inherits each default.

The copy is INSERT-only. No existing row is updated or deleted, and a
``collective_management`` row that somehow already exists is left
alone, so re-running is harmless.

The consequence worth stating plainly: after this migration the two
preferences are **independent**. A creator who later changes one does
not change the other — which is the whole point, and means the copied
value is a starting position rather than a permanent link.

What this does NOT do
---------------------
Nothing retrospective and nothing delivered. Configuration rows and a
copy of existing choices; routing is invoked at emit time and nowhere
else, so no notification is produced by this migration. No existing
category, default, consent rule or lock is altered.
"""

from alembic import op
import sqlalchemy as sa

revision = "196"
down_revision = "195"
branch_labels = None
depends_on = None


_CATEGORY = "collective_management"
_SOURCE_CATEGORY = "community"

#: Sort order 78 — after Collective Welcome (75) and before Creator
#: Updates (80). The member-facing settings list orders by this, and
#: these belong with the other Collective-shaped preferences rather
#: than appended after platform announcements.
_SORT_ORDER = 78

_LABEL = "Managing your Collectives"
_DESCRIPTION = (
    "Stay informed about new members, access requests and other "
    "activity relating to the Collectives you manage."
)

_CHANNEL_DEFAULTS = [
    # (channel, default_enabled, is_locked)
    #
    # Both delivering channels enabled and unlocked: a creator should
    # hear about an arrival without asking, and should be able to stop
    # hearing about it. Unlike ``collective_welcome`` at migration 165,
    # in-app is enabled from the start because the templates and the
    # ``PROVIDER_MAP`` entry land in the same change — there is no
    # window in which the switch promises a notification that does not
    # exist.
    ("email_transactional", True, False),
    ("in_app", True, False),
    # Push is off everywhere and stays off here.
    ("push", False, False),
]


def upgrade() -> None:
    op.execute(
        sa.text(
            "INSERT INTO communication_categories "
            "(key, label, description, sort_order, is_critical) "
            "VALUES (:key, :label, :description, :sort_order, false)"
        ).bindparams(
            key=_CATEGORY, label=_LABEL, description=_DESCRIPTION,
            sort_order=_SORT_ORDER,
        )
    )
    for channel, enabled, locked in _CHANNEL_DEFAULTS:
        op.execute(
            sa.text(
                "INSERT INTO communication_channel_defaults "
                "(id, category_key, channel, default_enabled, is_locked) "
                "VALUES (:id, :cat, :chan, :enabled, :locked)"
            ).bindparams(
                # ``ccd_{category}_{channel}`` — the deterministic id
                # scheme migration 097 established for this table.
                id=f"ccd_{_CATEGORY}_{channel}",
                cat=_CATEGORY, chan=channel,
                enabled=enabled, locked=locked,
            )
        )

    # Carry every explicit ``community`` choice across, so the remap
    # cannot turn somebody's switched-off email back on. See the module
    # docstring; INSERT-only, and ``NOT EXISTS`` makes it re-runnable.
    #
    # The id is derived rather than random so a re-run produces the
    # same rows, and so an operator reading the table can see at a
    # glance which rows this migration wrote.
    op.execute(
        sa.text(
            "INSERT INTO communication_preferences "
            "(id, user_id, category_key, channel, priority, updated_at) "
            "SELECT "
            "  'cpref_m196_' || substr(md5(p.user_id || p.channel), 1, 20), "
            "  p.user_id, :new_cat, p.channel, p.priority, NOW() "
            "FROM communication_preferences p "
            "WHERE p.category_key = :old_cat "
            "  AND NOT EXISTS ("
            "    SELECT 1 FROM communication_preferences q "
            "    WHERE q.user_id = p.user_id "
            "      AND q.category_key = :new_cat "
            "      AND q.channel = p.channel"
            "  )"
        ).bindparams(new_cat=_CATEGORY, old_cat=_SOURCE_CATEGORY)
    )


def downgrade() -> None:
    # Member overrides first — ``communication_preferences`` references
    # the category, and this includes both the rows copied above and
    # any a creator has since set themselves. Reverting puts these
    # events back under ``community``, where each creator's community
    # preference governs them again, which is the state before the
    # upgrade.
    op.execute(
        sa.text(
            "DELETE FROM communication_preferences WHERE category_key = :k"
        ).bindparams(k=_CATEGORY)
    )
    op.execute(
        sa.text(
            "DELETE FROM communication_channel_defaults "
            "WHERE category_key = :k"
        ).bindparams(k=_CATEGORY)
    )
    op.execute(
        sa.text(
            "DELETE FROM communication_categories WHERE key = :k"
        ).bindparams(k=_CATEGORY)
    )
