"""Which Pathways a viewer may see listed — one answer, three callers.

The Pathways tab has always had this right: a non-caretaker sees
Pathways whose ``status`` is ``active`` or ``coming_soon``, and nobody
else sees draft or archived ones. Two other surfaces counted them their
own way and disagreed with it:

* the public Explore card counted ``status != 'archived'``, so a
  Collective with one draft Pathway advertised "1 pathway";
* ``SpaceResponse`` serialises the ``Space.pathways`` ORM relationship
  wholesale, which is unfiltered — so the Collective's own page counted
  drafts AND archived, and the draft rows travelled in the payload to
  anonymous callers.

So the rule lives here now and all three read it from one place.

Status, not access
------------------

This filters on **status only**, and that is deliberate rather than an
omission. Access — ``free`` / ``included`` / ``one_time`` /
``subscription`` — does not decide whether a Pathway is *listed*; it
decides whether it is *unlocked*. ``list_pathways`` computes
``has_access`` per row and returns it as a field, so a paid or
members-only published Pathway appears in the list and renders locked,
with a route to buy it.

That matters for the counts: making them hide paid Pathways would make
them disagree with the tab in the opposite direction, and would hide a
Collective's paid offering from the very visitors it is meant to
attract. "Discoverable" here means listed, which is what the tab shows
and therefore what a count should agree with.

Unpublishing and access changes
-------------------------------

Both follow from reading status at query time rather than storing a
count. A Pathway moved back to ``draft`` leaves every public count on
the next request; one promoted to ``active`` enters them. An access
change moves nothing, because access was never part of the predicate —
it only changes whether the listed Pathway is locked.

Visibility, added later, and why it is not the same thing
---------------------------------------------------------

Everything above stands: **access never decides listing**. What
migration 191 adds is a third question, deliberately separate from
both. ``Pathway.visibility`` is ``'public'`` or ``'members'``, and it
decides whether a viewer may *discover* the Pathway at all — the card,
the count, the About page.

So there are now three independent axes, and conflating any two of them
is the mistake this module exists to prevent:

* **status** — has the creator published it? (``draft`` / ``active`` /
  ``coming_soon`` / ``archived``)
* **visibility** — may this viewer discover it? (``public`` /
  ``members``)
* **access** — may this viewer open a step? (``access_type`` plus
  membership plus entitlements, decided in ``pathway_access`` and
  ``routes._check_pathway_access``, not here)

``access_type`` used to carry visibility as a side effect, and the two
had drifted apart in opposite directions — its ``included`` label
promised "only members can see this" while every About page was in fact
public, and its ``free`` label said "Public", conflating costs-nothing
with visible-to-strangers. One column could not honour both readings,
which is why there are two now.

**Visibility grants nothing.** A ``public`` Pathway that costs money is
still refused to a non-purchaser; a ``members`` Pathway shown to a
member still needs their entitlement before a step opens. Widening
discovery must never widen access, and the split is what makes that
checkable rather than hopeful.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover — typing only
    from sqlalchemy.orm import Session

    from app.models.platform import Pathway, Space
    from app.models.user import User

#: The statuses a Pathway must hold to be listed to a non-caretaker.
#:
#: ``coming_soon`` is included because it is a published state a creator
#: chooses deliberately — "ready and waiting for release" — and the
#: Pathways tab has always shown it. ``draft`` and ``archived`` are
#: caretaker-only.
LISTED_STATUSES: tuple[str, ...] = ("active", "coming_soon")

#: Anyone may discover it — the card, the count, the About page. The
#: default, and what every Pathway was before migration 191.
VISIBILITY_PUBLIC: str = "public"

#: Only active members of the Collective may discover it. Caretakers
#: too, which is what keeps Creator Studio and admin oversight working.
VISIBILITY_MEMBERS: str = "members"

VISIBILITIES: tuple[str, ...] = (VISIBILITY_PUBLIC, VISIBILITY_MEMBERS)


class PathwayVisibilityError(ValueError):
    """An unrecognised visibility value was supplied."""


def validate_visibility(value: object) -> str:
    """Normalise a creator-supplied visibility, or raise.

    Strict on write, exactly as ``join_policy.validate`` is and for the
    same reason: silently widening a Pathway's discoverability because a
    client sent a typo is the wrong failure direction.
    """
    if not isinstance(value, str):
        raise PathwayVisibilityError("Visibility must be a string.")
    cleaned = value.strip()
    if cleaned not in VISIBILITIES:
        raise PathwayVisibilityError(
            f"Visibility must be one of: {', '.join(VISIBILITIES)}."
        )
    return cleaned


def resolve_visibility(stored: object) -> str:
    """The effective visibility of a stored value.

    An unreadable or unrecognised value resolves to ``public`` — what
    every Pathway was before the column existed, and what the column
    defaults to. Read-time is the wrong place to start hiding a
    creator's published work over a bad byte; write-time validation is
    where that is caught.

    Note the direction differs from an access check, deliberately. A bad
    byte here fails *open* on discovery, which costs at most an unwanted
    listing; a bad byte in an access check must fail *closed*, which is
    why ``_check_pathway_access`` raises rather than defaulting.
    Discovery is not entitlement, and a Pathway surfaced by accident
    still cannot be opened without the access its type requires.
    """
    if isinstance(stored, str) and stored.strip() in VISIBILITIES:
        return stored.strip()
    return VISIBILITY_PUBLIC


def is_publicly_discoverable(pathway: "Pathway") -> bool:
    return resolve_visibility(getattr(pathway, "visibility", None)) == (
        VISIBILITY_PUBLIC
    )


def viewer_sees_all_pathways(
    user: "User | None", space: "Space", db: "Session",
) -> bool:
    """Whether this viewer sees draft and archived Pathways too.

    Delegates to ``is_caretaker`` — admin, the Collective's owner, or an
    active creator/moderator membership — so Creator Studio keeps its
    view of drafts and anonymous callers never gain one. Named for what
    it decides rather than for who the viewer is, because the callers
    care about the former.
    """
    from app.services import channel_permissions as channel_perms

    return channel_perms.is_caretaker(user, space, db)


def viewer_sees_members_only_pathways(
    user: "User | None", space: "Space", db: "Session",
) -> bool:
    """Whether this viewer may discover ``visibility='members'`` Pathways.

    An **active** membership of this Collective, or caretaker standing.
    Three things it deliberately is not:

    * *any* membership — a ``removed`` or ``paused`` row is not an
      active one, so a former member stops discovering members-only
      Pathways on the same request their membership ends. Read from the
      membership row rather than from a cached claim, for that reason;
    * *an account* — a signed-in stranger is still a stranger here,
      which is the whole point of the setting;
    * *entitlement* — a member discovers the Pathway and still has to
      satisfy its access type before a step opens.

    Caretaker standing comes from the same ``is_caretaker`` that
    ``viewer_sees_all_pathways`` uses, so Creator Studio preview, the
    Collective's owner and platform admin oversight all keep working
    without a second rule to maintain.
    """
    if user is None:
        return False
    if viewer_sees_all_pathways(user, space, db):
        return True
    from app.models.platform import SpaceMembership, SpaceMembershipStatus

    return db.query(
        db.query(SpaceMembership.id)
        .filter(
            SpaceMembership.user_id == user.id,
            SpaceMembership.space_id == space.id,
            SpaceMembership.status == SpaceMembershipStatus.active,
        )
        .exists()
    ).scalar() is True


def visible_pathway_filter(include_members_only: bool):
    """A criterion restricting a query to discoverable Pathways, or ``None``.

    ``None`` when the viewer may discover everything, so the emitted SQL
    is byte-identical to what it was before this column existed — the
    same convention :func:`listed_pathway_filter` uses, and for the same
    reason.
    """
    if include_members_only:
        return None
    from app.models.platform import Pathway

    # ``!= 'members'`` rather than ``== 'public'`` so a row holding an
    # unrecognised value is still listed, matching
    # :func:`resolve_visibility`. The column is NOT NULL with a default,
    # so this is belt-and-braces rather than a live case — but the two
    # must not disagree, because one is the query and the other is how
    # the row is read back.
    return Pathway.visibility != VISIBILITY_MEMBERS


def listed_pathway_filter(include_unpublished: bool):
    """A SQLAlchemy criterion for a Pathway query, or ``None``.

    ``None`` when the viewer sees everything, so a caller can write::

        q = db.query(Pathway).filter(Pathway.space_id == space.id)
        crit = listed_pathway_filter(sees_all)
        if crit is not None:
            q = q.filter(crit)

    Returning ``None`` rather than a true-criterion keeps the emitted
    SQL identical to what these queries produced before this module
    existed.
    """
    if include_unpublished:
        return None
    from app.models.platform import Pathway

    return Pathway.status.in_(LISTED_STATUSES)


def is_listed(pathway: "Pathway", *, include_members_only: bool = True) -> bool:
    """Whether one already-loaded Pathway is listed to this viewer.

    For the places holding ORM rows rather than building a query — the
    ``Space.pathways`` relationship in particular, which is serialised
    whole and cannot be filtered in SQL without changing the
    relationship for every other reader of it.

    ``include_members_only`` answers the visibility half, and **defaults
    to True** so every pre-existing caller keeps its exact behaviour and
    the new restriction is applied only where a caller has been taught
    to ask. Pass
    :func:`viewer_sees_members_only_pathways` for a viewer-aware answer.
    """
    status = getattr(pathway, "status", None)
    # ``status`` is an enum column; compare on its value so a plain
    # string and an enum member both work.
    raw = getattr(status, "value", status)
    if raw not in LISTED_STATUSES:
        return False
    if include_members_only:
        return True
    return is_publicly_discoverable(pathway)


__all__ = [
    "LISTED_STATUSES",
    "VISIBILITIES",
    "VISIBILITY_MEMBERS",
    "VISIBILITY_PUBLIC",
    "PathwayVisibilityError",
    "is_listed",
    "is_publicly_discoverable",
    "listed_pathway_filter",
    "resolve_visibility",
    "validate_visibility",
    "viewer_sees_all_pathways",
    "viewer_sees_members_only_pathways",
    "visible_pathway_filter",
]
