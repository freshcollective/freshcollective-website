"""Per-namespace authorization for ``GET /api/uploads/{file_path}``.

Every private-media key belongs to a specific model row (Space,
Pathway, Step, Event, CommunityPost, CreatorMediaAsset, avatar). This
module holds the auth helpers that decide, for each key namespace,
whether the caller is entitled to fetch it. The rules mirror the same
membership / entitlement predicates the read APIs use for the same
data (``_user_manages_space``, ``_check_pathway_access``), so a user
cannot fetch a private image if they wouldn't be allowed to see it
rendered on the page that references it.

Offerings are the one exception to the sentence above, and it is
deliberate. Every other namespace here grants on *membership* — if you
could see the page, you can fetch its image. A purchased Offering file
grants on *entitlement*: the member who bought it keeps it when they
leave the Collective, when the Collective closes, and when the product
is retired. Membership is neither necessary nor sufficient. See
``_authorise_offering_file``.

Anonymous callers are a separate, much smaller matrix. See
``_anonymous_may_read``: a logged-out visitor may fetch the covers and
logos that render on Explore and on the public About pages, and
nothing else. It is a separate function rather than a ``User | None``
threaded through the authorisers below, because the failure mode of
getting one of eleven membership predicates wrong for ``None`` is
silent over-granting, and because the whole anonymous surface should
be readable in one screen.

Not in this module:
  * Path traversal — enforced upstream in ``uploads/routes.py``.
  * R2 presigning / filesystem serving — the route handler still owns
    those; this module only decides allow / deny, and whether the
    answer may be cached publicly.
  * The public ``/api/uploads/platform-artwork/*`` route — it has its
    own handler that intentionally does not check auth.

Design:
  * Default-deny for any unknown prefix. New private namespaces must
    add an explicit branch.
  * 403 for known-owner-but-not-allowed, 404 for keys that don't
    resolve to any DB row (defence against enumeration). For an
    *anonymous* caller every refusal is a flat 401 instead — see
    ``_authorise_anonymous`` for why the distinction is withheld.
  * Reverse-lookup resolvers query on the exact URL string
    (``/api/uploads/{file_path}``), the same value the write path
    persisted — so any key not present in the DB is a 404 regardless
    of whether the R2 object exists.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.platform import (
    CommunityPost,
    CreatorMediaAsset,
    Event,
    EventSeries,
    Pathway,
    PathwayStep,
    PostComment,
    Space,
    SpaceMembership,
)
from app.models.guide import Guide, GuideSettings
from app.models.offering import (
    Offering,
    OfferingEntitlement,
    OfferingEntitlementStatus,
    OfferingFile,
    OfferingFileValidationStatus,
)
from app.models.user import User


_DENIED_DETAIL = "Access denied."
_NOT_FOUND_DETAIL = "File not found."


# ---------------------------------------------------------------------------
# Shared membership predicates
# ---------------------------------------------------------------------------


def _is_admin(user: User) -> bool:
    return user.role == "admin"


def _is_space_owner(user: User, space: Space) -> bool:
    return space.creator_id is not None and space.creator_id == user.id


def _is_active_member(user: User, space: Space, db: Session) -> bool:
    """True when the user has an active membership of any role
    (learner / moderator / creator) on this Space. Mirrors the check
    used by ``_get_member_space`` in ``app/spaces/routes.py``."""
    return (
        db.query(SpaceMembership.id)
        .filter(
            SpaceMembership.user_id == user.id,
            SpaceMembership.space_id == space.id,
            SpaceMembership.status == "active",
        )
        .first()
    ) is not None


def _user_can_view_space_media(user: User, space: Space, db: Session) -> bool:
    """Full "may this user see media that belongs to this Space" check:
    admin, owner, or active member of any role. Explicitly does NOT
    trust ``user.role == 'creator'`` alone — per SEC-005-E platform
    creators must have an actual relationship to the Space."""
    return (
        _is_admin(user)
        or _is_space_owner(user, space)
        or _is_active_member(user, space, db)
    )


def _space_is_publicly_visible(space: Space) -> bool:
    """The public-visibility gate matches the Explore Collectives
    filter in ``spaces/routes.py:_public_space_query`` — status active
    AND is_public — but omits the ``auto_grant_role IS NULL`` bit
    because operational Spaces (World Builders) still render a public
    cover / logo image on their in-app surfaces to members / admins.
    A media request for such a Space's cover from an authenticated
    non-member still falls back to the member/admin branch below."""
    return bool(space.is_public) and str(space.status).endswith("active")


def _allow_if_publicly_visible_else_member(
    user: User, space: Space, db: Session,
) -> None:
    """Public + active Space → any authenticated user. Otherwise fall
    back to admin / owner / active member. Raises 403 on failure."""
    if _space_is_publicly_visible(space):
        return
    if _user_can_view_space_media(user, space, db):
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_DENIED_DETAIL)


def _media_key_is_public_cover(
    space: Space, full_url: str, db: Session,
) -> bool:
    """Is this Media Library image in use as a cover a non-member sees?

    The Media Library is member-only because it holds everything a
    creator has ever uploaded, including work in progress. But a
    creator who picks a library image as a Pathway cover has published
    that one image to a surface non-members can reach, and the
    authoriser has to agree with the page — otherwise the cover is a
    broken image for exactly the audience the page was written for.

    So the question is not "is this in the library" but "is this
    *referenced* by a field that renders publicly". An unreferenced
    library image is unaffected, which is what keeps the fix narrow.

    Every lookup is scoped to this Collective. A reference from another
    Collective's Pathway must not unlock an image under
    ``media/{this-slug}/…`` — the key belongs to the Collective in its
    path, and only that Collective's own surfaces can publish it.

    The fields here are the ones whose images render on Explore or on
    a public About page:

      * ``Space.cover_image_url`` / ``Space.logo_url`` — the Explore
        card and the Collective About header.
      * ``Pathway.cover_image_url`` — the Pathways list and the
        Pathway About page. This is the one that was reported broken.
      * ``EventSeries.cover_image_url`` — the Gathering Series cover.

    Deliberately absent, and each for a reason rather than an
    oversight:

      * ``Event.thumbnail_url`` — ``_authorise_event_thumbnail`` holds
        that Gathering thumbnails render on member surfaces and not on
        public Explore pages. Granting them here would contradict the
        dedicated namespace next door rather than match it.
      * ``PathwaySection.banner_image_url`` and
        ``PathwayStep.banner_image_url`` — inside Pathway content,
        which is entitlement-gated by ``_check_pathway_access``.
      * Collective Home tile images — ``/spaces/{slug}`` sends a
        non-member to the About page, so the tiles never render to
        one.

    Returning ``True`` grants nothing on its own: the caller still
    applies ``_allow_if_publicly_visible_else_member``, so a cover in
    a private or inactive Collective stays member-only.
    """
    # Free: the Space row is already loaded.
    if space.cover_image_url == full_url or space.logo_url == full_url:
        return True
    pathway_ref = (
        db.query(Pathway.id)
        .filter(
            Pathway.space_id == space.id,
            Pathway.cover_image_url == full_url,
        )
        .first()
    )
    if pathway_ref is not None:
        return True
    series_ref = (
        db.query(EventSeries.id)
        .filter(
            EventSeries.space_id == space.id,
            EventSeries.cover_image_url == full_url,
        )
        .first()
    )
    if series_ref is not None:
        return True
    return _is_public_pathway_about_image(space, full_url, db)


def _is_public_pathway_about_image(
    space: Space, full_url: str, db: Session,
) -> bool:
    """Is this image part of a Pathway About page a non-member reads?

    The About page is creator-written introduction copy, and since the
    Pathway visibility split it is genuinely public for a
    ``visibility='public'`` Pathway — that is what "publicly
    discoverable" was agreed to mean. Its *images* were still
    member-only, because this predicate only ever asked about cover
    fields, so Life in Full Colour's 🍋 Know Yourself served its
    About page to anyone and its About image to nobody: a 401 behind
    every picture, for exactly the audience the page exists for.

    Scoped as tightly as the page itself, and every clause earns its
    place:

    * the block must belong to a Pathway **in this Collective** — the
      key lives under ``media/{this-slug}/…`` and only this
      Collective's surfaces may publish it;
    * that Pathway must be **publicly discoverable** — a members-only
      Pathway's About page 404s a non-member, so its images must not
      be the one part of it that answers;
    * and **listed** — a draft or archived Pathway has no public page,
      so neither do its images.

    What this deliberately does **not** reach is step content.
    ``PathwayStepBlock`` images stay where they were: behind
    ``_check_pathway_access``, entitlement and all. Widening discovery
    must never widen access, and an About page is the sales pitch
    rather than the thing being sold.

    Returning ``True`` grants nothing on its own — the caller still
    applies ``_allow_if_publicly_visible_else_member``, so this does
    nothing at all in a private or inactive Collective.
    """
    from app.models.platform import PathwayAboutBlock
    from app.spaces import pathway_visibility

    return db.query(
        db.query(PathwayAboutBlock.id)
        .join(Pathway, Pathway.id == PathwayAboutBlock.pathway_id)
        .join(
            CreatorMediaAsset,
            CreatorMediaAsset.id == PathwayAboutBlock.media_asset_id,
        )
        .filter(
            CreatorMediaAsset.file_url == full_url,
            Pathway.space_id == space.id,
            Pathway.status.in_(pathway_visibility.LISTED_STATUSES),
            Pathway.visibility != pathway_visibility.VISIBILITY_MEMBERS,
        )
        .exists()
    ).scalar() is True


def _require_member_or_manager(
    user: User, space: Space, db: Session,
) -> None:
    """Membership-only rule (no public exception) — admin, owner, or
    active member of any role. Used for surfaces that never render to
    non-members (event thumbnails, community images, Media Library)."""
    if _user_can_view_space_media(user, space, db):
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_DENIED_DETAIL)


# ---------------------------------------------------------------------------
# Per-namespace authorisers
# ---------------------------------------------------------------------------


def _authorise_avatar(user: User, file_path: str, db: Session) -> None:
    """avatars/{uuid}_{name} — any authenticated user. Avatars appear
    on member-profile surfaces that are visible to any signed-in
    caller; no per-owner check is needed here."""
    return  # get_current_user already ran; nothing more to check.


def _authorise_space_cover(user: User, file_path: str, db: Session) -> None:
    """covers/{uuid}_{name} — reverse-lookup Space.cover_image_url."""
    full_url = f"/api/uploads/{file_path}"
    space = (
        db.query(Space)
        .filter(Space.cover_image_url == full_url)
        .first()
    )
    if space is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    _allow_if_publicly_visible_else_member(user, space, db)


def _authorise_space_by_slug_prefix(
    user: User, file_path: str, db: Session,
) -> None:
    """logos/{slug}/{name} and island-artwork/{slug}/{name} — slug is
    the second path segment. Look up the Space by slug directly."""
    parts = file_path.split("/", 2)
    # parts[0] = 'logos' or 'island-artwork'; parts[1] = slug;
    # parts[2] = the stored filename.
    if len(parts) < 3 or not parts[1]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    slug = parts[1]
    space = db.query(Space).filter(Space.slug == slug).first()
    if space is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    _allow_if_publicly_visible_else_member(user, space, db)


def _authorise_pathway_cover(user: User, file_path: str, db: Session) -> None:
    """pathway-covers/{uuid}_{name} — reverse-lookup Pathway then its
    Space. Same public/private rule as Space covers, since pathway
    covers surface on the same Explore + About pages the cover does."""
    full_url = f"/api/uploads/{file_path}"
    pathway = (
        db.query(Pathway)
        .filter(Pathway.cover_image_url == full_url)
        .first()
    )
    if pathway is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    space = db.query(Space).filter(Space.id == pathway.space_id).first()
    if space is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    _allow_if_publicly_visible_else_member(user, space, db)


def _authorise_event_thumbnail(user: User, file_path: str, db: Session) -> None:
    """event-thumbnails/{uuid}_{name} — reverse-lookup Event → Space.
    Member-only (event thumbnails render on member gatherings surfaces,
    not on public Explore pages)."""
    full_url = f"/api/uploads/{file_path}"
    event = (
        db.query(Event)
        .filter(Event.thumbnail_url == full_url)
        .first()
    )
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    space = db.query(Space).filter(Space.id == event.space_id).first()
    if space is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    _require_member_or_manager(user, space, db)


def _authorise_step_resource(user: User, file_path: str, db: Session) -> None:
    """steps/{step_id}/{uuid}_{name} — the second path segment is the
    step's DB id. Resolve Step → Pathway → Space and delegate to the
    canonical ``_check_pathway_access`` so paid / included / free /
    draft access matches the pathway surface exactly."""
    parts = file_path.split("/", 2)
    if len(parts) < 3 or not parts[1]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    step_id = parts[1]
    step = db.query(PathwayStep).filter(PathwayStep.id == step_id).first()
    if step is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    pathway = db.query(Pathway).filter(Pathway.id == step.pathway_id).first()
    if pathway is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    space = db.query(Space).filter(Space.id == pathway.space_id).first()
    if space is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    # ``_check_pathway_access`` raises HTTPException(403) on failure
    # and returns None on success. Lazy import so this module doesn't
    # pull ``app.spaces.routes`` at import time.
    from app.spaces.routes import _check_pathway_access
    _check_pathway_access(user, pathway, space, db)

    # And the step's own publication, which the Pathway's access cannot
    # answer. A draft step inside an open Pathway passes every check
    # above — the Pathway is open — so without this a file attached to
    # unfinished work is readable by anyone holding its path. Reaching
    # it means guessing a step id that appears in no member-facing
    # payload, which is why this is a door rather than a leak; it is
    # still a door, and the brief asks for them to be shut server-side.
    #
    # Caretakers pass, exactly as they do everywhere else, so a creator
    # previewing their own draft still sees its attachments.
    from app.spaces import step_visibility

    if not step_visibility.is_published(step) and not (
        step_visibility.viewer_sees_unpublished_steps(user, space, db)
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL,
        )


def _authorise_media(user: User, file_path: str, db: Session) -> None:
    """media/… namespace — five sub-cases:

      * ``media/world-guide/…`` — editorial help content, any
        authenticated user.
      * ``media/{slug}/community/…`` — community post / comment images;
        require active membership in that Space.
      * ``media/{slug}/…`` **in use as a cover** a non-member sees —
        the public rule, which still requires membership when the
        Collective is private or inactive. See
        ``_media_key_is_public_cover``.
      * ``media/{slug}/…`` **in use inside a Pathway** — the
        Pathway's own access rule, through the same
        ``_check_pathway_access`` the step endpoint calls. See
        ``_pathways_using_media_in_content``.
      * ``media/{slug}/…`` otherwise (Media Library) — active
        membership in that Space.

    The Pathway sub-case is why the "deferred asset-reference
    analysis" note that used to sit here is gone: it is done.

    What it fixed, reported on EMBODY's 🌟 Free Monthly Challenges: a
    signed-in visitor could read a **free** Pathway's step text and not
    its images. ``_check_pathway_access`` returns for
    ``access_type == "free"`` without asking about membership, while
    this function required an active membership for anything under
    ``media/{slug}/…`` — so the key's *namespace* was deciding what its
    *use* had already decided, exactly as it had been for covers one
    case above. Both now ask the surface that publishes the image.

    The Collective is identified by a whole path segment and nothing
    else. There used to be a fallback that read a *trailing* substring:
    ``save_media_file`` once flattened "{slug}/community" into
    "{slug}_community", so historical Conversation images sat at
    ``media/{slug}_community/{file}``, and the authoriser learned to
    strip the suffix and retry when the segment matched no Collective.

    It is gone, because that shape no longer exists in production — the
    objects were migrated to the nested key and the database holds zero
    references to the old one — and because the fallback is what made a
    slug collision reachable at all: register a Collective named exactly
    ``{target}_community`` and the plain lookup matches it first, so its
    members could read the target's legacy Conversation images. With a
    whole segment and no suffix arithmetic, no Collective's *name* can
    be made to resolve to another Collective's media.

    Do not reintroduce a fallback here. ``media/{slug}_community/…`` is
    now simply a Media Library key belonging to a Collective whose slug
    happens to end that way, and a 404 if no such Collective exists.

    **Covers are the exception to member-only, because the page is.**
    ``ImagePickerField`` uploads through
    ``POST /api/creator/spaces/{slug}/media``, so a cover chosen from
    the library is stored as a ``media/{slug}/…`` key rather than
    under ``pathway-covers/``. Routed on its prefix alone it landed in
    the member-only branch, and a signed-in non-member browsing a
    public Collective's Pathways list got 403s where the covers should
    be. The dedicated ``pathway-covers`` namespace has always used the
    public rule for the same images; this makes the key's *namespace*
    stop deciding what its *use* already decided.
    """
    parts = file_path.split("/", 3)
    # parts[0] = 'media'; parts[1] = slug (or 'world-guide'); parts[2]
    # = filename or 'community'; parts[3] present only for the
    # community sub-branch.
    if len(parts) < 3 or not parts[1]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    slug = parts[1]
    if slug == "world-guide":
        return  # any authenticated user allowed.

    # One lookup, on the whole segment. There is deliberately no
    # fallback here — see the note in the docstring above.
    space = db.query(Space).filter(Space.slug == slug).first()
    if space is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)

    # In use as a cover on a surface a non-member can reach? Then the
    # same rule the dedicated cover namespaces use, which still
    # requires membership when the Collective is private or inactive.
    if _media_key_is_public_cover(space, f"/api/uploads/{file_path}", db):
        _allow_if_publicly_visible_else_member(user, space, db)
        return

    # In use *inside* a Pathway? Then the Pathway's own access rule,
    # which is the authority on who may read its content.
    #
    # Asked after the cover check because a key can be both, and a
    # cover genuinely renders on public surfaces where the content
    # does not.
    #
    # A caretaker sees draft steps' references too, so previewing an
    # unpublished step shows its pictures; for everybody else a draft
    # step publishes nothing.
    from app.spaces import step_visibility

    use = _pathways_using_media_in_content(
        space, file_path, db,
        include_draft_steps=step_visibility.viewer_sees_unpublished_steps(
            user, space, db,
        ),
    )

    # Is a *published* Gathering in this Collective also using this
    # key as its header? Computed once, used as the one other source
    # of legitimacy a Pathway reference does not already cover.
    #
    # "Published" — ``Event.is_published`` — deliberately, not merely
    # "some Event row has this URL". That is the one filter
    # ``list_events`` applies unconditionally, to members and
    # strangers alike, before anything else narrows what they see;
    # reusing it here is what keeps a Gathering still being prepared
    # exactly as invisible through its image as it is through its own
    # listing. Ticket price, capacity and booking type are
    # deliberately not consulted — a Gathering's promotional image has
    # never required having bought a ticket, in the dedicated
    # ``event-thumbnails/`` namespace or here.
    event_published = _is_a_published_event_thumbnail(space, file_path, db)

    if use.pathways:
        try:
            _require_access_to_any_pathway(user, use.pathways, space, db)
            return
        except HTTPException:
            # Every Pathway reference refused this viewer — a paid
            # Pathway they have not bought, most often. That is not
            # the last word if the *same* key is also a published
            # Gathering's header: the two references are independent
            # grants, and refusing one must not refuse the other. Only
            # if neither grants it does this propagate.
            if event_published:
                _require_member_or_manager(user, space, db)
                return
            raise

    # Referenced, but only by work its author has not published —
    # *inside a Pathway*. That qualifier matters: ``use`` only ever
    # looked at Pathway content, and a Gathering header has nothing to
    # do with Step publication. An asset used by a draft step and
    # *also* used as a published Gathering's header is legitimately
    # visible via the second reference, and must not be refused
    # because the first one happens to be unfinished — while an asset
    # whose *only* other reference is a Gathering still being prepared
    # gets no more latitude than the draft step itself did.
    if use.draft_only and not event_published:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL,
        )

    # Nothing published it — inside a Pathway, and (if this point is
    # reached with no Pathway reference at all) whether or not it also
    # happens to be a Gathering's header makes no difference: an
    # unreferenced Asset Library image and a Gathering-referenced one
    # are both member-only here, via the same call.
    _require_member_or_manager(user, space, db)


def _is_a_published_event_thumbnail(
    space: Space, file_path: str, db: Session,
) -> bool:
    """Does some *published* Gathering in this Collective use this key
    as its header image?

    Matched the same way ``_authorise_event_thumbnail`` matches a
    reference — on the constructed ``/api/uploads/{file_path}`` form,
    since that is what ``Event.thumbnail_url`` stores whichever
    endpoint wrote it — but narrower than that function's own check:
    this additionally requires ``is_published``, because here the
    question is not "may a member read *this* Gathering's own
    thumbnail" (which ``_authorise_event_thumbnail`` has always
    answered without asking) but "does this reference make a *shared*
    asset visible on behalf of the Gathering" — and an unpublished
    Gathering makes nothing visible on anyone's behalf, any more than
    a draft Pathway step does.

    Scoped to this Collective, like every other lookup in this module:
    the key's slug segment already identifies the Space, and a
    Gathering in a *different* Collective reusing the same Library
    asset name is not this Collective's to vouch for.
    """
    full_url = f"/api/uploads/{file_path}"
    return db.query(Event.id).filter(
        Event.space_id == space.id,
        Event.thumbnail_url == full_url,
        Event.is_published.is_(True),
    ).first() is not None


@dataclass(frozen=True)
class _PathwayMediaUse:
    """Which Pathways publish this image to this viewer, and whether
    anything *unpublished* refers to it.

    Two answers rather than one because they lead to opposite
    refusals. ``pathways`` is the set whose access rules may grant the
    image. ``draft_only`` says every reference there is came from a
    draft step — nobody has published this image yet, so it is not the
    Pathway's to grant and not an unreferenced library asset either.
    """

    pathways: list[Pathway]
    draft_only: bool


def _pathways_using_media_in_content(
    space: Space, file_path: str, db: Session, *,
    include_draft_steps: bool,
) -> _PathwayMediaUse:
    """Pathways whose *step content* renders this media key.

    Four references count, and they are the four places a creator can
    put an image inside a Pathway:

      * ``PathwayStepBlock.media_asset_id`` — an image, audio or file
        block in a step;
      * ``PathwayStep.banner_image_url`` — a step's banner;
      * ``PathwaySection.banner_image_url`` — a section's banner;
      * **nested inside a ``columns`` block** — stored in that block's
        ``content`` JSON envelope and therefore invisible to a query on
        ``media_asset_id``. This one was missed on the first pass, and
        it is what kept EMBODY's free Pathway images members-only:
        steps readable by any signed-in visitor, images inside their
        columns readable only by members.

    Deliberately **not** ``PathwayAboutBlock``: the About page is the
    public introduction and the cover check above already covers its
    images, on its own narrower terms. About and content are different
    surfaces with different audiences, which is the whole reason this
    function exists.

    Scoped to this Collective, like every other lookup here. The key
    belongs to the Collective in its path, and a reference from
    somebody else's Pathway must not decide who may read it.

    **A draft step does not publish an image.** Three of the four
    references are to a step, and a step now says whether members may
    see it. A reference from a draft one is collected separately
    rather than dropped, because "no reference at all" and "only an
    unpublished reference" are different situations with different
    answers — see ``_authorise_media``. ``include_draft_steps`` folds
    them back in for a caretaker, so a creator previewing their own
    draft still sees its pictures.

    A **section** banner carries no such question: sections have no
    publication status, and a section banner renders on the Pathway
    overview that members already read. It stays a published
    reference.
    """
    from app.models.platform import (
        CreatorMediaAsset, PathwaySection, PathwayStepBlock,
    )
    from app.spaces import step_visibility

    full_url = f"/api/uploads/{file_path}"

    # Matched on ``storage_path`` **or** ``file_url``, not only the
    # latter.
    #
    # ``storage_path`` *is* the key the request asked for;
    # ``file_url`` is ``"/api/uploads/" + storage_path`` constructed at
    # upload time. Comparing against the constructed form means a row
    # whose URL was written in any other shape is simply not found —
    # and this module's own history records exactly that happening
    # (``save_media_file`` once flattened ``{slug}/community`` into
    # ``{slug}_community``). A reference that is not found falls through
    # to the member-only rule, which is the bug this function exists to
    # fix, re-appearing silently for one row shape.
    #
    # Widening the match cannot widen access: every reference found
    # here still goes through ``_check_pathway_access``.
    asset_ids = [
        row[0] for row in db.query(CreatorMediaAsset.id).filter(
            CreatorMediaAsset.space_id == space.id,
            or_(
                CreatorMediaAsset.storage_path == file_path,
                CreatorMediaAsset.file_url == full_url,
            ),
        )
    ]

    pathway_ids: set[str] = set()
    #: Pathways reachable only through a step whose author has not
    #: published it. Kept apart from ``pathway_ids`` so the caller can
    #: tell "nothing refers to this" from "nothing published refers to
    #: this".
    draft_pathway_ids: set[str] = set()

    def _note(pathway_id: str, publication_status: object) -> None:
        if include_draft_steps or publication_status == step_visibility.PUBLISHED:
            pathway_ids.add(pathway_id)
        else:
            draft_pathway_ids.add(pathway_id)

    if asset_ids:
        for row in (
            db.query(PathwayStep.pathway_id, PathwayStep.publication_status)
            .join(PathwayStepBlock, PathwayStepBlock.step_id == PathwayStep.id)
            .filter(PathwayStepBlock.media_asset_id.in_(asset_ids))
            .distinct()
        ):
            _note(row[0], row[1])
    # Banners store a serving URL rather than a key, so both shapes are
    # accepted for the same reason as above.
    banner_forms = (full_url, f"/uploads/{file_path}")
    for row in (
        db.query(PathwayStep.pathway_id, PathwayStep.publication_status)
        .filter(PathwayStep.banner_image_url.in_(banner_forms))
        .distinct()
    ):
        _note(row[0], row[1])
    # Section banners are not step content — see the docstring.
    for row in (
        db.query(PathwaySection.pathway_id)
        .filter(PathwaySection.banner_image_url.in_(banner_forms))
        .distinct()
    ):
        pathway_ids.add(row[0])

    published_cols, draft_cols = _pathway_ids_from_columns_blocks(
        space, file_path, full_url, asset_ids, db,
        include_draft_steps=include_draft_steps,
    )
    pathway_ids |= published_cols
    draft_pathway_ids |= draft_cols

    if not pathway_ids:
        return _PathwayMediaUse(
            pathways=[], draft_only=bool(draft_pathway_ids),
        )
    return _PathwayMediaUse(
        pathways=(
            db.query(Pathway)
            .filter(Pathway.id.in_(pathway_ids), Pathway.space_id == space.id)
            .all()
        ),
        draft_only=False,
    )


def _pathway_ids_from_columns_blocks(
    space: Space, file_path: str, full_url: str,
    asset_ids: list[str], db: Session, *,
    include_draft_steps: bool,
) -> tuple[set[str], set[str]]:
    """Pathways whose ``columns`` blocks nest this image.

    A columns block keeps its cells in a JSON envelope inside
    ``pathway_step_blocks.content``, so a nested image has no
    ``media_asset_id`` to query. ``creator._columns_media`` already knew
    how to read that envelope for the media-usage endpoint; this asks it
    the same question for authorisation, rather than growing a second
    parser that could disagree with the first.

    **SQL narrows, the parser decides.** The ``LIKE`` below is only a
    pre-filter so this does not read every columns block in the
    Collective — a substring hit is not treated as a reference, because
    a creator who types an asset id into a paragraph must not thereby
    publish that image. ``columns_image_references`` is the authority,
    and its docstring records why.

    Scoped to this Collective's Pathways like every other lookup here.

    Returns ``(published, draft_only)`` — the same split
    :func:`_pathways_using_media_in_content` makes for the other
    references, and for the same reason: an image nested in a draft
    step's columns is no more published than one sitting in its image
    block.
    """
    from app.creator._columns_media import columns_image_references
    from app.models.platform import PathwayStepBlock, StepBlockType
    from app.spaces import step_visibility

    needles = {file_path, full_url, f"/uploads/{file_path}", *asset_ids}
    candidates = (
        db.query(
            PathwayStep.pathway_id,
            PathwayStepBlock.content,
            PathwayStep.publication_status,
        )
        .join(PathwayStepBlock, PathwayStepBlock.step_id == PathwayStep.id)
        .join(Pathway, Pathway.id == PathwayStep.pathway_id)
        .filter(
            Pathway.space_id == space.id,
            PathwayStepBlock.block_type == StepBlockType.columns,
            PathwayStepBlock.content.isnot(None),
            or_(*[
                PathwayStepBlock.content.like(f"%{n}%") for n in sorted(needles)
            ]),
        )
        .distinct()
    )

    found: set[str] = set()
    draft: set[str] = set()
    for pathway_id, content, publication_status in candidates:
        refs = columns_image_references(content)
        if not (refs & needles):
            continue
        if include_draft_steps or publication_status == step_visibility.PUBLISHED:
            found.add(pathway_id)
        else:
            draft.add(pathway_id)
    return found, draft


def _require_access_to_any_pathway(
    user: User, pathways: list[Pathway], space: Space, db: Session,
) -> None:
    """Allow if the viewer may read **any** Pathway using this image.

    One image can appear in several Pathways, and a creator who reuses
    a photograph in a free Pathway and a paid one has already published
    it to whoever can open the free one. Refusing them because the
    *other* Pathway is paid would hide an image they are entitled to
    see, so the rule is permissive across the set and strict within
    each member of it.

    Every answer comes from ``_check_pathway_access`` — the same
    function the step endpoint itself calls — so free, included,
    ``included_with_offer``, one-time, subscription, draft, archived
    and the creator/owner/admin short-circuits all behave here exactly
    as they do on the page. That identity is the point: this fix exists
    because the two had drifted apart, and reimplementing the rule is
    how they would drift again.
    """
    from app.spaces.routes import _check_pathway_access

    for pathway in pathways:
        try:
            _check_pathway_access(user, pathway, space, db)
            return
        except HTTPException:
            continue
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail=_DENIED_DETAIL,
    )


# ---------------------------------------------------------------------------
# Offerings
# ---------------------------------------------------------------------------


def _offering_manager(user: User, offering: Offering, db: Session) -> bool:
    """May this user manage the Offering's Collective?

    Admin, or the Collective's owner. Deliberately **not**
    ``_user_can_view_space_media`` — that accepts any active member,
    and a member of a Collective has no business reading a paid file
    they did not buy.
    """
    if _is_admin(user):
        return True
    space = db.query(Space).filter(Space.id == offering.space_id).first()
    return space is not None and _is_space_owner(user, space)


def _has_active_entitlement(user: User, offering_id: str, db: Session) -> bool:
    """Does this user own this Offering right now?

    One question, one row. No membership join, no Offering-status
    check, no look at whether the payment was later refunded — those
    are all deliberately absent, and their absence is what implements
    the approved ownership decisions.
    """
    return (
        db.query(OfferingEntitlement.id)
        .filter(
            OfferingEntitlement.user_id == user.id,
            OfferingEntitlement.offering_id == offering_id,
            OfferingEntitlement.status == OfferingEntitlementStatus.active.value,
        )
        .first()
    ) is not None


def _authorise_offering_file(user: User, file_path: str, db: Session) -> None:
    """``offering-files/{offering_id}/{uuid}_{name}`` — paid downloads.

    Four things must hold, and the order matters because no earlier
    answer may leak information the caller has not earned:

      1. The key's shape resolves an Offering that exists. A key that
         does not is **404**, matching every other resolver here, so
         the route cannot be used to probe which ids are real.
      2. The caller is entitled, or manages the Collective, or is an
         admin. Anyone else is 403.
      3. The file has **passed validation**. This applies to
         *everyone*, managers included — see below.
      4. The file belongs to *this* Offering and, for a purchaser, is
         the current version.

    Step 1/4 is why the Offering id is a whole path segment: an
    entitled buyer of Offering A must not be able to read Offering B's
    file by pasting its key, and that is checked here rather than
    assumed from the fact that the caller is entitled to something.

    No feature flag here, deliberately
    ----------------------------------

    Phase A gated this on ``settings.offerings_enabled`` and flagged it
    for revisiting. It is revisited now, because the gate was wrong in
    a way that only becomes dangerous once files are owned: a release
    switch must never be able to take away a file somebody paid for.

    The required separation, stated so it is not re-litigated:

      * **Feature availability** — whether Offerings can be browsed,
        created or acquired — is the flag's job. It gates the
        creator surfaces, the member surfaces and (later) acquisition.
        It also still gates ``offering-covers``, which are
        presentation rather than property.
      * **Existing download entitlements** are the entitlement row's
        job, and nothing else's. Turning Offerings off stops new
        activity; it does not reach back into what members already own.

    So this resolver asks "do you own it, and has it passed?" and
    never "is the feature switched on?".

    Unvalidated files are not downloadable by anyone
    -----------------------------------------------

    Managers may read a *superseded* file — Phase A's recovery and
    audit access, preserved — but they may **not** read one that is
    ``pending``, ``rejected``, ``error`` or ``quarantined`` through
    this route. The reason is narrow and worth stating: this route
    mints a pre-signed URL that behaves exactly like an approved
    download and can be pasted anywhere. Letting a manager obtain one
    for an unchecked file would be precisely the bypass that
    distributes unvalidated content as though it were approved.

    A creator previewing their own pending upload is a legitimate need
    and belongs in a controlled Creator Studio surface that is clearly
    labelled and does not hand out a durable URL. That is Phase B
    editor work, not a relaxation here.
    """
    # 1. Resolve the Offering from the key's own structure.
    from app.services.offering_files import offering_id_from_storage_key
    offering_id = offering_id_from_storage_key(file_path)
    if offering_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL,
        )
    offering = db.query(Offering).filter(Offering.id == offering_id).first()
    if offering is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL,
        )

    # 2. Who is asking.
    is_manager = _offering_manager(user, offering, db)
    if not is_manager and not _has_active_entitlement(user, offering.id, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=_DENIED_DETAIL,
        )

    # 3/4. Which file. Matched on the key, scoped to this Offering, so
    #      a key belonging to another Offering is a 404 even for a
    #      caller legitimately entitled to this one.
    row = (
        db.query(OfferingFile)
        .filter(
            OfferingFile.storage_key == file_path,
            OfferingFile.offering_id == offering.id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL,
        )

    # Validation gate — applies to everyone, including managers.
    #
    # One line, in the single place that already decides what may be
    # fetched, so there is no second gate to keep in step. A file that
    # has not passed is not downloadable: not for a purchaser, not for
    # the creator who uploaded it, not for an admin.
    if row.validation_status != OfferingFileValidationStatus.passed.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=_DENIED_DETAIL,
        )

    if row.superseded_at is not None and not is_manager:
        # Owned, but not this version. 403 rather than 404: the file
        # genuinely exists and the caller may legitimately know of it,
        # having downloaded it before it was replaced.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=_DENIED_DETAIL,
        )


def _authorise_offering_cover(user: User, file_path: str, db: Session) -> None:
    """``offering-covers/{offering_id}/{uuid}_{name}`` — cover artwork.

    A separate namespace from the files, and a separate rule: a cover
    is part of how an Offering is presented, so it follows the
    Collective's ordinary visibility — public Collective, or member /
    owner / admin — exactly as a Pathway cover does.

    It is emphatically **not** a download grant. Keeping covers in
    their own namespace is what guarantees that a future change making
    covers cheaper to serve cannot widen access to the paid assets.

    This resolver **does** check the feature flag, where
    ``_authorise_offering_file`` deliberately does not. A cover is
    presentation — part of whether the feature is available — while a
    purchased file is property. Turning Offerings off should hide the
    shopfront and must not reach into what members already own.
    """
    from app.core.config import settings
    if not settings.offerings_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=_DENIED_DETAIL,
        )

    parts = file_path.split("/", 2)
    if len(parts) < 3 or not parts[1]:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL,
        )
    offering = db.query(Offering).filter(Offering.id == parts[1]).first()
    if offering is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL,
        )
    space = db.query(Space).filter(Space.id == offering.space_id).first()
    if space is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL,
        )
    _allow_if_publicly_visible_else_member(user, space, db)


# ---------------------------------------------------------------------------
# Guide images — their own namespace, served by their own public route
# ---------------------------------------------------------------------------


def guide_image_is_public(key: str, db: Session) -> bool:
    """Is this image published somewhere a stranger can already see?

    Lives here with the other read rules even though the
    ``guide-images`` route answers for itself and never reaches
    ``authorize_upload`` — "who may read which key" is this module's
    job, and splitting one namespace's rule into the route handler is
    how the matrix stops being readable in one place.

    Three places, and all of them count:

      * a published Guide's ``hero_image_url`` — an exact column
        match;
      * a published Guide's body, where an inline image is an
        ``<img src>`` inside sanitised HTML, so the test is substring
        containment;
      * the Guides index header image in ``guide_settings``, which
        belongs to no Guide at all. It is the one reference that is
        not a Guide, and leaving it out is how the header image would
        have rendered for administrators and 404'd for everybody the
        page is written for.

    ``strpos`` rather than ``LIKE``: stored filenames are
    ``{uuid}_{name}`` and ``_`` is a ``LIKE`` single-character
    wildcard, so a ``LIKE`` pattern built from a real URL would match
    keys it was never meant to. Exact substring has no such edge.

    Unreferenced images are not public — uploading one and never
    using it publishes nothing. Neither is a draft's artwork, until
    the Guide is published.
    """
    url = f"/api/uploads/{key}"
    guide_row = (
        db.query(Guide.id)
        .filter(
            Guide.status == "published",
            or_(
                Guide.hero_image_url == url,
                func.strpos(Guide.body, url) > 0,
            ),
        )
        .first()
    )
    if guide_row is not None:
        return True
    settings_row = (
        db.query(GuideSettings.id)
        .filter(
            GuideSettings.id == GuideSettings.SINGLETON_ID,
            GuideSettings.header_image_url == url,
        )
        .first()
    )
    return settings_row is not None


# ---------------------------------------------------------------------------
# Anonymous callers
# ---------------------------------------------------------------------------


_UNAUTHENTICATED_DETAIL = "Not authenticated."


def _anonymous_may_read(file_path: str, db: Session) -> bool:
    """May a logged-out visitor fetch this key?

    The whole anonymous surface, in one function. It exists because
    three pages are reachable without an account and render images
    from this route — Explore, a Collective's About page, and a
    Pathway's About page — and until now every one of those images
    answered 401, so they were broken for exactly the audience the
    pages are written for.

    Four things, and only when the Collective they belong to is
    public *and* active:

      * ``covers/…``          the Collective's own cover
      * ``logos/{slug}/…``    its logo
      * ``pathway-covers/…``  a Pathway cover
      * ``media/{slug}/…``    the same four, when the creator chose
                              them from the Asset Library instead of
                              uploading directly — see
                              ``_media_key_is_public_cover``

    Everything else is False: avatars, island artwork, Gathering
    thumbnails, step resources, Offering files and covers, community
    images, World Guide help content, and any Asset Library image not
    in use as one of those covers. ``island-artwork`` is worth naming
    because it shares a resolver with ``logos`` in the signed-in
    dispatch and does *not* share this grant: no public payload
    exposes it.

    Returns a bool and never raises, which is deliberate — the caller
    turns every False into one uniform 401, so this function cannot
    accidentally become the thing that tells an anonymous caller
    which keys exist.
    """
    if not file_path:
        return False
    parts = file_path.split("/", 3)
    prefix = parts[0]
    full_url = f"/api/uploads/{file_path}"

    def _public(space: Space | None) -> bool:
        return space is not None and _space_is_publicly_visible(space)

    if prefix == "covers":
        return _public(
            db.query(Space).filter(Space.cover_image_url == full_url).first(),
        )

    if prefix == "logos":
        # Deliberately not ``island-artwork``, which the signed-in
        # dispatch routes through the same resolver.
        if len(parts) < 3 or not parts[1]:
            return False
        return _public(db.query(Space).filter(Space.slug == parts[1]).first())

    if prefix == "pathway-covers":
        pathway = (
            db.query(Pathway)
            .filter(Pathway.cover_image_url == full_url)
            .first()
        )
        if pathway is None:
            return False
        return _public(
            db.query(Space).filter(Space.id == pathway.space_id).first(),
        )

    if prefix == "media":
        if len(parts) < 3 or not parts[1]:
            return False
        # ``media/world-guide/…`` is help content for signed-in people,
        # not a cover. It is allowed to any authenticated user and to
        # no anonymous one.
        if parts[1] == "world-guide":
            return False
        space = db.query(Space).filter(Space.slug == parts[1]).first()
        if not _public(space):
            return False
        assert space is not None  # narrowed by _public
        return _media_key_is_public_cover(space, full_url, db)

    return False


def _authorise_anonymous(file_path: str, db: Session) -> None:
    """Allow an anonymous caller, or refuse with a uniform 401.

    **Every refusal is the same 401, including a key that resolves to
    nothing.** The signed-in matrix distinguishes 403 (exists, not
    yours) from 404 (resolves to no row), which is useful to a caller
    who has already proved who they are. Handing that distinction to
    an anonymous caller would create an enumeration oracle that does
    not exist today: before this change every anonymous request to
    this route was a flat 401 and told them nothing at all. Collapsing
    all of it back to 401 keeps that property exactly.
    """
    if _anonymous_may_read(file_path, db):
        return
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_UNAUTHENTICATED_DETAIL,
    )


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


# Prefix → resolver. Order doesn't matter — we match on the exact first
# path segment. Anything not in this table is default-deny.
#
# Three namespaces are deliberately absent because they never reach
# this function: ``platform-artwork``, ``place-artwork`` and
# ``guide-images`` are matched by their own public routes in
# ``app/uploads/routes.py``, declared ahead of the catch-all. Adding
# any of them here would have no effect; removing their routes would
# silently default-deny them, which is the bug that made Place artwork
# unrenderable before those routes existed — and the one that made
# every Guide image 404 while they lived under ``media/guides/``.
_DISPATCH = {
    "avatars":          _authorise_avatar,
    "covers":           _authorise_space_cover,
    "logos":            _authorise_space_by_slug_prefix,
    "island-artwork":   _authorise_space_by_slug_prefix,
    "pathway-covers":   _authorise_pathway_cover,
    "event-thumbnails": _authorise_event_thumbnail,
    "steps":            _authorise_step_resource,
    "media":            _authorise_media,
    # Offerings. Two namespaces on purpose — see the resolvers above.
    "offering-files":   _authorise_offering_file,
    "offering-covers":  _authorise_offering_cover,
}


def authorize_upload(file_path: str, user: User | None, db: Session) -> bool:
    """Route entry point. Raises on refusal; returns on success.

    ``user`` is ``None`` for a logged-out visitor — ``serve_upload``
    depends on ``get_optional_user``, so anonymous requests reach
    here rather than being refused by the dependency. They are
    answered by ``_authorise_anonymous`` and its much smaller matrix.

    **Returns whether the response may be cached publicly.** True
    only for an anonymous public-cover grant: that answer is the same
    for everyone, for as long as the Collective stays public, so a
    browser may keep it and a repeat visit need not mint a fresh
    pre-signed URL. Every signed-in answer returns False — those
    depend on who is asking, and a shared cache must not reuse them.
    """
    if user is None:
        _authorise_anonymous(file_path, db)
        return True

    if not file_path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)
    prefix = file_path.split("/", 1)[0]
    resolver = _DISPATCH.get(prefix)
    if resolver is None:
        # Default-deny for any private namespace we don't recognise.
        # New namespaces must add an explicit branch above.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_DENIED_DETAIL)
    resolver(user, file_path, db)
    return False


__all__ = ["authorize_upload", "guide_image_is_public"]
