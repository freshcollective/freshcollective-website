"""Who hears about something that happened in a Collective.

One place for recipient selection, because the same question was being
answered three different ways and two of them were wrong:

* ``CollectivePurchaseReceivedResolver`` resolved owner **plus active
  creator/moderator membership** — and sent a purchase amount to all of
  them. Moderators are explicitly excluded from financial visibility by
  ``docs/permissions-matrix.md`` and by
  ``creator.routes._resolve_owned_space_ids``, which exists for exactly
  this and says so.
* ``notification_service.trigger_event_booking_creator`` resolved
  membership rows **only**, never ``Space.creator_id`` — so for a
  Collective whose owner holds no membership row it notified nobody at
  all. The purchase resolver's own docstring had already flagged this.
  Its recipients are otherwise unchanged — see
  :func:`collective_caretakers`.

Three audiences, three rules
----------------------------
The distinction is not cosmetic. It is the difference between "help me
run this community", "help me run this Gathering" and "show me its
money".

:func:`collective_leaders` — **community awareness.** The owner plus
anyone holding an active ``creator`` role. A new member, an access
request: things a co-creator is expected to act on.

:func:`collective_caretakers` — **operational.** The owner plus active
``creator`` *and* ``moderator`` roles. This is the existing "leader"
rule the codebase already uses for management access
(``creator.routes._get_managed_space``, ``SpaceViewer.is_leader``), and
it is what a Gathering booking notification uses.

:func:`collective_financial_recipients` — **money.** The owner alone.
This mirrors ``_resolve_owned_space_ids`` exactly, which is the
authoritative rule for every Creator Studio financial surface: a person
who owns Collective A and moderates Collective B sees A's payments and
not B's.

Where moderators sit, and why it differs by audience
----------------------------------------------------
A moderator helps manage content and welcome members
(``permissions-matrix.md:142``); they do not own the Collective and do
not inherit its privileges.

**Money — never.** Handing somebody an amount on the basis of a
moderation role is the defect this module was written to fix.

**Operational — yes, and already.** A moderator receives Gathering
booking notifications today and has since that trigger was written.
Fixing the owner defect must not take that away: widening a broken
recipient rule is a correction, narrowing a working one is a product
decision, and the second is not this module's to make as a side
effect.

**Community awareness — deliberately not, for now.** The new-member and
access-request notifications start with creators only. An unsolicited
notification is a small obligation, and the narrow rule is the one that
can widen later; the wide one cannot be taken back. Whether moderators
should hear about arrivals is a real question and is recorded as one
rather than settled here.

Why platform administrators are absent
--------------------------------------
Platform-wide administrative access is not membership of a Collective.
``creator.routes._get_managed_space`` already takes this position in so
many words — *"Platform admins do not get automatic creator rights over
other creators' collectives here"* — and the admin portal is where
cross-Collective oversight lives. An admin who genuinely runs a
Collective holds its ``creator_id`` or an active creator role and is
picked up by that, not by their platform role.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy.orm import Session


def _space(db: Session, space_id: str):
    from app.models.platform import Space

    return db.query(Space).filter(Space.id == space_id).first()


def collective_leaders(
    db: Session,
    space_id: str,
    *,
    exclude_user_id: str | Iterable[str] | None = None,
) -> list[str]:
    """Owner + active creator-role members, for community awareness.

    Ordered with the owner first so a single-recipient caller gets the
    person who runs the Collective rather than whichever membership row
    the database returned first. Deduplicated, and ``exclude_user_id``
    is dropped — the person who caused the event does not need telling
    they caused it.

    ``exclude_user_id`` takes one id or several. Several is not a
    convenience: a join has two people who should not be told about it
    — whoever performed the admission, and the member it concerns —
    and those are the same person at a self-serve door but different
    people at a creator-approved one.

    Returns ``[]`` for an unknown Space rather than raising: a
    notification is never worth failing the action it describes.
    """
    from app.models.platform import SpaceRole

    return _owner_plus_roles(
        db, space_id, (SpaceRole.creator,), exclude_user_id,
    )


def collective_caretakers(
    db: Session,
    space_id: str,
    *,
    exclude_user_id: str | Iterable[str] | None = None,
) -> list[str]:
    """Owner + active creator **and moderator** members.

    The operational audience: people the codebase already treats as
    able to manage the Collective — the same predicate as
    ``creator.routes._get_managed_space`` and ``SpaceViewer.is_leader``
    (owner, or an active ``creator``/``moderator`` membership).

    Used by the Gathering booking notification, whose recipients this
    preserves exactly while adding the owner it was missing. See the
    module docstring on why moderators belong here and not in
    :func:`collective_leaders`.

    Owner first and deduplicated, as above. Returns ``[]`` for an
    unknown Space.
    """
    from app.models.platform import SpaceRole

    return _owner_plus_roles(
        db, space_id, (SpaceRole.creator, SpaceRole.moderator),
        exclude_user_id,
    )


def _owner_plus_roles(
    db: Session,
    space_id: str,
    roles: "tuple",
    exclude_user_id: str | Iterable[str] | None,
) -> list[str]:
    """Shared body: ``Space.creator_id`` first, then active ``roles``.

    One implementation so the owner can never again be missing from one
    audience and present in another — which is the whole defect.
    """
    from app.models.platform import SpaceMembership, SpaceMembershipStatus

    space = _space(db, space_id)
    if space is None:
        return []

    out: list[str] = []
    seen: set[str] = set()

    excluded = (
        {exclude_user_id} if isinstance(exclude_user_id, str)
        else set(exclude_user_id or ())
    )

    def _add(user_id: str | None) -> None:
        if not user_id or user_id in excluded or user_id in seen:
            return
        seen.add(user_id)
        out.append(user_id)

    # The owner first, and from ``Space.creator_id`` rather than from a
    # membership row. A Collective whose owner never joined their own
    # Collective is the legacy case ``space_viewer`` documents, and
    # reading membership alone is how the booking trigger came to
    # notify nobody.
    _add(space.creator_id)

    for (user_id,) in (
        db.query(SpaceMembership.user_id)
        .filter(
            SpaceMembership.space_id == space_id,
            SpaceMembership.status == SpaceMembershipStatus.active,
            SpaceMembership.role.in_(roles),
        )
        .all()
    ):
        _add(user_id)

    return out


def collective_financial_recipients(
    db: Session,
    space_id: str,
    *,
    exclude_user_id: str | None = None,
) -> list[str]:
    """The owner alone, for anything carrying money.

    Deliberately narrower than :func:`collective_leaders`, and
    deliberately identical to ``_resolve_owned_space_ids``: if a person
    cannot open Payments received for this Collective, they should not
    learn its figures from an email either. An additional creator is
    included in community awareness and excluded here for that reason —
    the existing financial surfaces key on ``Space.creator_id``, not on
    the creator role.

    Returns at most one id.
    """
    space = _space(db, space_id)
    if space is None:
        return []
    owner = space.creator_id
    if not owner or owner == exclude_user_id:
        return []
    return [owner]


def people_url_for(space: "Space") -> str:
    """The People surface, for *this* Collective.

    Creator Studio pages have no ``[slug]`` segment — they resolve
    their Collective from the active-collective cookie, which is right
    when somebody navigates from the sidebar and wrong when they
    arrive from a link about a particular Collective. A creator who
    runs two and has the other selected would land on the wrong
    People list and read it as "nobody joined".

    So the link names the Collective, and the proxy syncs the cookie
    from it exactly as it already does from a path slug — see
    ``proxyRouting.extractActiveSpaceSlug``. Reusing that mechanism
    rather than adding a second one is deliberate: there is one answer
    to "which Collective is this request about", and it belongs in one
    place.

    This widens no permission. The cookie is resolved against the
    caller's own Collectives and falls back to their first when the
    slug is not among them, and every surface behind it still guards
    with ``_get_managed_space``. A link is a destination, never a
    grant.

    Falls back to the bare path for a Collective with no slug, which
    is the pre-existing behaviour and still reaches a real page.
    """
    from urllib.parse import urlencode

    from app.core.public_url import public_app_url

    slug = (getattr(space, "slug", None) or "").strip()
    path = "/creator-studio/people"
    if slug:
        path = f"{path}?{urlencode({'collective': slug})}"
    return public_app_url(path)


__all__ = [
    "collective_caretakers",
    "collective_financial_recipients",
    "collective_leaders",
    "people_url_for",
]
