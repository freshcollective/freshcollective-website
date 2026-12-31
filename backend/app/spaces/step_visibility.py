"""Which Pathway Steps a viewer may see — one answer, every caller.

A Pathway already answers three independent questions, kept apart on
purpose and documented in ``pathway_visibility``: **status** (has the
creator published it), **visibility** (may this viewer discover it) and
**access** (may this viewer open a step). This module adds the fourth,
one level down: **is this particular step ready to be seen at all?**

It is deliberately the narrowest of the four. A step's publication
status decides only whether members are shown the step; it never
decides whether an open step unlocks for a given member — that is the
drip-release engine — and it never widens anything. A published step
inside a draft Pathway stays unreachable, a published step in a paid
Pathway still needs an entitlement, and a published step with a
``manual`` release rule still waits for its facilitator. Publishing a
step cannot override a single decision made above it.

Why a step needed its own answer
--------------------------------
Adding a step to a Pathway that members were already walking published
it instantly — usually a title with no body yet — and, on a live
Pathway, announced it to every member of the Collective. The creator's
only way to prepare the next week's work privately was to leave the
whole Pathway unpublished, which takes it away from everyone already
inside it. The Pathway's status is the wrong granularity for that
question, so the step now carries its own.

Who sees a draft
----------------
Caretakers, through ``viewer_sees_unpublished_steps`` — which delegates
to the same ``is_caretaker`` that ``pathway_visibility`` uses for draft
Pathways, so Creator Studio's preview, the Collective's owner and
platform admin oversight all keep working without a second rule to
maintain. Preview is the member-facing route viewed by a manager (see
``creator-studio/pathways/[pathwaySlug]/preview``), so there is nothing
to build for it: it reads the same endpoints and is handed the drafts
because of who is asking.

Everyone else sees nothing of a draft step — not the step, not its
blocks, resources or comments, not its contribution to a step count,
and not a place in the navigation. Enforced in the queries and in
``_get_step_or_404``, never by hiding a rendered element.

Reading an unrecognised value: closed, not open
-----------------------------------------------
``resolve_visibility`` in ``pathway_visibility`` deliberately fails
*open* — a bad byte there costs at most an unwanted listing of work the
creator had published. This module does the opposite and treats
anything that is not exactly ``'published'`` as a draft.

The asymmetry is the point. The harm being prevented here is showing
members content whose author does not consider it finished, so the safe
reading of a value we do not understand is "not finished". The cost of
being wrong in this direction is visible and recoverable: the creator
sees the step missing from their own preview, with its status plainly
on screen in the builder, and presses Publish. The cost of being wrong
in the other direction is unfinished work in front of members, which is
the thing that cannot be taken back.

The SQL filter and :func:`is_published` are written to agree on that —
one is the query and the other is how a loaded row is read, and the two
disagreeing is how this kind of rule rots.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover — typing only
    from sqlalchemy.orm import Session

    from app.models.platform import PathwayStep, Space
    from app.models.user import User

#: Visible and editable by caretakers, invisible to members.
DRAFT: str = "draft"

#: Shown to members, subject to every rule above and around it.
PUBLISHED: str = "published"

PUBLICATION_STATUSES: tuple[str, ...] = (DRAFT, PUBLISHED)


class StepPublicationError(ValueError):
    """An unrecognised publication status was supplied."""


def validate_publication_status(value: object) -> str:
    """Normalise a creator-supplied status, or raise.

    Strict on write, as ``validate_visibility`` and ``join_policy``
    are: publishing a step because a client sent a typo is the wrong
    failure direction, and so is refusing to show one.
    """
    if not isinstance(value, str):
        raise StepPublicationError("Publication status must be a string.")
    cleaned = value.strip()
    if cleaned not in PUBLICATION_STATUSES:
        raise StepPublicationError(
            "Publication status must be one of: "
            f"{', '.join(PUBLICATION_STATUSES)}."
        )
    return cleaned


def resolve_publication_status(stored: object) -> str:
    """The effective status of a stored value — anything unrecognised
    is a draft. See the module docstring for why this fails closed
    where Pathway visibility fails open."""
    if isinstance(stored, str) and stored.strip() == PUBLISHED:
        return PUBLISHED
    return DRAFT


def is_published(step: "PathwayStep") -> bool:
    """Whether one already-loaded step is published.

    For the callers holding ORM rows rather than building a query — a
    serialiser deciding what to mark, or a route that has already
    fetched the step.
    """
    return resolve_publication_status(
        getattr(step, "publication_status", None)
    ) == PUBLISHED


def viewer_sees_unpublished_steps(
    user: "User | None", space: "Space", db: "Session",
) -> bool:
    """Whether this viewer sees draft steps as well as published ones.

    The same ``is_caretaker`` predicate ``viewer_sees_all_pathways``
    uses — admin, the Collective's owner, or an active
    creator/moderator membership. Named for what it decides rather than
    for who the viewer is, because every caller cares about the former.
    """
    from app.spaces import pathway_visibility

    return pathway_visibility.viewer_sees_all_pathways(user, space, db)


def published_step_filter(include_unpublished: bool):
    """A SQLAlchemy criterion for a step query, or ``None``.

    ``None`` when the viewer sees everything, so a caller can write::

        q = db.query(PathwayStep).filter(PathwayStep.pathway_id == p.id)
        crit = published_step_filter(sees_drafts)
        if crit is not None:
            q = q.filter(crit)

    Returning ``None`` rather than a true-criterion keeps the emitted
    SQL identical to what these queries produced before this column
    existed — the convention :func:`listed_pathway_filter` established,
    and for the same reason.
    """
    if include_unpublished:
        return None
    from app.models.platform import PathwayStep

    # ``== 'published'`` rather than ``!= 'draft'``, so a row holding an
    # unrecognised value is hidden rather than shown. Matches
    # :func:`resolve_publication_status`, and the direction is argued in
    # the module docstring.
    return PathwayStep.publication_status == PUBLISHED


__all__ = [
    "DRAFT",
    "PUBLICATION_STATUSES",
    "PUBLISHED",
    "StepPublicationError",
    "is_published",
    "published_step_filter",
    "resolve_publication_status",
    "validate_publication_status",
    "viewer_sees_unpublished_steps",
]
