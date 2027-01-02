"""Central, Collective-level Payment Options creator routes.

Appended to ``creator.routes.router`` (same ``/api/creator`` prefix
as every other creator route).

Rationale
---------
Legacy Payment Option authoring lives on the Pathway editor
(``/spaces/{slug}/pathways/{pathway_slug}/payment-options``) and the
Gathering Series editor
(``/spaces/{slug}/gathering-series/{series_slug}/payment-options``).
Both treat the option as owned by the pathway / series it happens to
attach to. That model breaks for options that grant multiple
experiences — the whole reason ``PaymentOptionGrant`` exists (B1–B4).

This module exposes a **Collective-scoped, grants-first** surface for
the Creator Studio "Commerce → Payment Options" UI. The legacy
nested routes remain in place for backwards compatibility; new
Creator-authored options should be written here.

Wire contract
-------------
Base prefix: ``/api/creator/spaces/{slug}/commerce/payment-options``

    GET     ""                          — list all (any status)
    POST    ""                          — create (grants-first;
                                          legacy attaches_to_* seeded
                                          with a ``'space'`` sentinel
                                          so DB NOT NULLs stay
                                          satisfied without polluting
                                          any real Pathway / Series).
    GET     "/{option_id}"              — one option with grants +
                                          schedules embedded.
    PATCH   "/{option_id}"              — update basics (name / desc /
                                          status / notes / currency;
                                          NOT legacy grant fields —
                                          those are read-only from
                                          this surface).
    DELETE  "/{option_id}"              — lifecycle-aware:
                                            draft + never purchased
                                              → hard delete
                                            otherwise
                                              → soft archive

    POST    "/{option_id}/grants"       — add a grant
    PATCH   "/{option_id}/grants/{gid}" — edit a grant
    DELETE  "/{option_id}/grants/{gid}" — remove a grant

    POST    "/{option_id}/schedules"    — mirrors legacy pathway
    PATCH   "/{option_id}/schedules/{sid}"    schedule endpoints but
    DELETE  "/{option_id}/schedules/{sid}"    scoped by space, not
                                              pathway (parity of
                                              behaviour; deliberately
                                              tiny wrappers so the UI
                                              only ever has to know
                                              one URL family).

Reverse lookups
---------------
Pathway / Series editors need "This is included in …" reference
blocks. Those are:

    GET  /spaces/{slug}/pathways/{pathway_slug}/payment-option-references
    GET  /spaces/{slug}/gathering-series/{series_slug}/payment-option-references

Response is a list of ``PaymentOptionReferenceOut`` rows: minimal
identity + the grant fields relevant to the reference context
(``sessions_per_week`` / ``total_sessions`` for Series references).

Grants-first author path — legacy fields
----------------------------------------
This surface never writes ``pathway_id`` / ``grants_pathway_id`` /
``attaches_to_kind`` / ``attaches_to_id`` from creator input. Those
columns remain in the schema for legacy readers and the
``resolve_intent_from_legacy`` fallback, but for options authored
here they are seeded with sentinels (``attaches_to_kind='space'``,
``attaches_to_id=space.id``) and never surfaced back through the
Creator UI. All commercial meaning lives on the grants + schedules
underneath.
"""

from __future__ import annotations

import logging
from datetime import datetime
from uuid import uuid4

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.services import pathway_direct_offer as _direct_offer
from app.core.database import get_db
from app.models.access_pass import AccessPass, AccessPassStatus
from app.creator.routes import (
    _get_managed_space,
    _option_to_dict,
    _schedule_to_dict,
    get_creator_user,
    router,
)
from app.creator.schemas import (
    PaymentOptionCreateRequest,
    PaymentOptionGrantCreate,
    PaymentOptionGrantResponse,
    PaymentOptionResponse,
    PaymentOptionScheduleCreateRequest,
    PaymentOptionScheduleResponse,
    PaymentOptionScheduleUpdateRequest,
    PaymentOptionUpdateRequest,
    ReorderRequest,
)
from app.models.payment import (
    PaymentFulfilmentStatus,
    PaymentProvider,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentTransactionType,
    PayoutStatus,
)
from app.models.payment_option import PaymentOption
from app.models.payment_option_grant import PaymentOptionGrant
from app.models.payment_option_schedule import PaymentOptionSchedule
from app.models.platform import (
    Event,
    EventSeries,
    Pathway,
    Space,
    SpaceMembership,
)
from app.models.user import User
from app.services.schedule_validation import (
    apply_recurring_derivations,
    apply_recurring_update_derivations,
    reject_unsupported_upfront_amount,
    validate_recurring_installments_payload,
)
from app.services.checkout_orchestration import (
    NoActiveCreatorPlanError,
    check_option_fulfillable_or_raise,
    check_same_option_not_active,
    resolve_fee_context,
)
from app.services.purchase_fulfilment import (
    apply_intent,
    resolve_intent_for_option,
    validate_intent,
)
#: Aliased so the list filter below reads as a reference to the module
#: that owns the fact, rather than a string literal that could drift
#: from it.
from app.services import offering_commerce as _offering_commerce
from app.services import business_events


# ---------------------------------------------------------------------------
# Response shapes not covered by the shared schemas module
# ---------------------------------------------------------------------------


from pydantic import BaseModel

logger = logging.getLogger(__name__)


class _GrantRefTarget(BaseModel):
    id: str
    title: str
    slug: str | None = None


class PaymentOptionGrantWithTarget(PaymentOptionGrantResponse):
    """Grant row + a small target snapshot so the UI can render
    "EMBODY Term 3 2026" / "The EMBODY Practice" without a follow-up
    fetch per row."""

    target: _GrantRefTarget | None = None


class SpacePaymentOptionRead(PaymentOptionResponse):
    """List/read shape for the central Creator UI. Embeds grants +
    schedules so the index page renders in one round-trip."""

    grants: list[PaymentOptionGrantWithTarget] = []
    schedules: list[PaymentOptionScheduleResponse] = []
    # Purchasability signal — derived, not stored. See
    # ``_derive_purchasability`` for the exact rule.
    purchasability: str = "unknown"
    purchasability_notes: list[str] = []
    # Stage 3 — whether a standalone Gathering inclusion can be sold
    # yet. Mirrored so the editor's own copy beside a Gathering grant
    # agrees with the purchasability state above, which is derived
    # from the same shared rule.
    standalone_gathering_payment_options_enabled: bool = False


class PaymentOptionReferenceOut(BaseModel):
    """Reverse-lookup row: which Payment Options include a given
    Pathway / Series. Used by the Pathway and Series editor
    reference blocks."""

    payment_option_id: str
    payment_option_name: str
    payment_option_status: str
    grant_kind: str
    sessions_per_week: int | None = None
    total_sessions: int | None = None


# ---------------------------------------------------------------------------
# Grants-first sentinel — see module docstring
# ---------------------------------------------------------------------------

# Legacy ``attaches_to_kind`` is NOT NULL. Grants-first options do
# not attach to a single Pathway/Series (they may grant many). Rather
# than lie by pointing at "the first" grant target, we tag them with
# a distinct sentinel so downstream readers can recognise them if
# needed.
#
# Nothing in the CHECKOUT pipeline reads ``attaches_to_kind`` for
# options that have grants (the dispatcher routes grants-first → grant
# resolver). The sentinel is not inert everywhere, though: the comms
# layer does read it. ``services.member_links`` lists ``space`` among
# the kinds with no specific member destination, so a lifecycle email
# for a grants-first purchase links to ``/dashboard`` — which is the
# right answer when the option grants many things, and is a recorded
# decision there rather than a side effect here.
_GRANTS_FIRST_ATTACH_KIND = "space"


# ---------------------------------------------------------------------------
# Purchasability derivation
# ---------------------------------------------------------------------------


def _derive_purchasability(opt: PaymentOption) -> tuple[str, list[str]]:
    """Return ``(state, notes)`` describing why an option is (not)
    ready for member purchase through the unified endpoint.

    States
    ------
    ready
        Any published schedule the unified checkout will actually
        run today: pay_in_full (always), OR recurring_installments
        when the platform-level
        ``settings.finite_plan_member_checkout_enabled`` gate is on
        AND the option's grant bundle is fulfillable by the finite
        pipeline. In both cases at least one grant must also exist.
    unsupported_inclusion
        The option includes an experience the fulfilment layer
        cannot grant yet — today that means an individual Gathering.
        Distinct from ``configured_not_yet_checkoutable``, where the
        author's work is done and a platform gate is the only thing
        missing: here the *inclusion* is the blocker, no payment
        method can make it purchasable, and the creator needs
        different advice. Reported for draft options too, so the
        warning arrives before anybody publishes.
    configured_not_yet_checkoutable
        The option has published schedules, but none of them is
        currently checkoutable — typically because every published
        schedule is a recurring_installments plan while the
        platform gate is still off. The author's work is done; the
        member surface will light up automatically the moment the
        gate flips on.
    needs_attention
        Missing prerequisites — no grants, or no published schedule
        at all. Options in this state must not look "publishable"
        in the UI even if their own status is ``published``.
    archived
        Status is archived.
    draft
        Status is draft AND doesn't otherwise land in
        ``needs_attention``.

    Feature-gate awareness (FIP4C)
    ------------------------------
    The rollout copy previously said "checkout coming later" for
    every recurring_installments schedule — accurate before FIP4A
    landed, misleading now that FIP4A/FIP4B are complete and the
    only remaining gate is a platform setting that defaults OFF.
    This helper now consults the SAME authoritative predicate
    (:func:`app.spaces.routes._schedule_is_member_checkoutable`)
    the member-facing endpoints use, so the state + note it
    returns stays truthful in both gate positions.
    """
    if opt.status == "archived" or (
        hasattr(opt.status, "value") and opt.status.value == "archived"
    ):
        return "archived", []

    notes: list[str] = []

    # An unsupported inclusion outranks every other state, including
    # draft. It is the one problem no amount of further authoring can
    # fix, and the creator should hear about it the moment they add
    # the Gathering rather than after they publish and wonder why
    # nobody can buy.
    #
    # The same rule the till reads — see
    # ``checkout_orchestration.unfulfillable_grant_reason`` — so this
    # cannot claim an option is sellable that checkout would refuse,
    # or warn about one it would accept.
    from app.services.checkout_orchestration import unfulfillable_grant_reason

    if unfulfillable_grant_reason(opt) is not None:
        return "unsupported_inclusion", [
            "This option includes an individual Gathering. Payments for "
            "individual Gatherings through Payment Options are coming "
            "soon \u2014 members cannot purchase this arrangement yet. "
            "To sell a single Gathering now, set a ticket price in the "
            "Gathering editor instead.",
        ]

    has_grants = len(opt.grants) > 0
    if not has_grants:
        notes.append("No experiences included yet.")

    published_scheds = [
        s for s in _schedules_of(opt) if _schedule_status(s) == "published"
    ]
    if not published_scheds:
        notes.append("No published payment method.")

    if not has_grants or not published_scheds:
        if opt.status == "draft" or (
            hasattr(opt.status, "value") and opt.status.value == "draft"
        ):
            return "draft", notes
        return "needs_attention", notes

    # Consult the same helper the member surface uses so this stays
    # in lock-step with checkout behaviour. Recurring_installments
    # schedules only report checkoutable when the platform gate is
    # ON AND the grant bundle is fulfillable — both facts are
    # already encoded there.
    from app.spaces.routes import _schedule_is_member_checkoutable
    for s in published_scheds:
        if _schedule_is_member_checkoutable(s, opt):
            return "ready", []

    # Nothing published is checkoutable right now. Distinguish "the
    # feature is gated off" (the common case now that FIP4A/FIP4B
    # are done) from other non-checkoutable states so the UI copy
    # stays honest about *why* it isn't live.
    only_recurring = all(
        s.schedule_type == "recurring_installments" for s in published_scheds
    )
    if only_recurring:
        notes.append(
            "Payment plan checkout is not currently enabled for members "
            "at the platform level. This option will become purchasable "
            "the moment payment-plan checkout is switched on."
        )
    else:
        notes.append(
            "The published payment methods on this option are not yet "
            "supported by the member checkout."
        )
    return "configured_not_yet_checkoutable", notes


def _schedules_of(opt: PaymentOption) -> list[PaymentOptionSchedule]:
    """Read the option's schedules from the relationship-backed
    session. The relationship is lazy-loaded on access."""
    return list(getattr(opt, "_schedules_cache", []) or [])


def _schedule_status(s: PaymentOptionSchedule) -> str:
    return s.status.value if hasattr(s.status, "value") else str(s.status)


def _fetch_schedules(db: Session, option_id: str) -> list[PaymentOptionSchedule]:
    return (
        db.query(PaymentOptionSchedule)
        .filter(PaymentOptionSchedule.payment_option_id == option_id)
        .order_by(PaymentOptionSchedule.position, PaymentOptionSchedule.created_at)
        .all()
    )


# ---------------------------------------------------------------------------
# Grant target enrichment
# ---------------------------------------------------------------------------


def _enrich_grants(
    db: Session, space: Space, grants: list[PaymentOptionGrant],
) -> list[dict]:
    """Turn a list of ``PaymentOptionGrant`` rows into API
    dictionaries, each enriched with a minimal ``target`` snapshot
    (id + title + slug). Batched by kind so each list produces at
    most 3 SELECTs."""
    pathway_ids = {g.pathway_id for g in grants if g.pathway_id}
    series_ids = {g.series_id for g in grants if g.series_id}
    event_ids = {g.event_id for g in grants if g.event_id}

    pathways = (
        {p.id: p for p in db.query(Pathway).filter(Pathway.id.in_(pathway_ids)).all()}
        if pathway_ids else {}
    )
    seriess = (
        {s.id: s for s in db.query(EventSeries).filter(EventSeries.id.in_(series_ids)).all()}
        if series_ids else {}
    )
    events = (
        {e.id: e for e in db.query(Event).filter(Event.id.in_(event_ids)).all()}
        if event_ids else {}
    )

    out: list[dict] = []
    for g in grants:
        target: dict | None = None
        if g.grant_kind == "pathway" and g.pathway_id and g.pathway_id in pathways:
            p = pathways[g.pathway_id]
            target = {"id": p.id, "title": p.title, "slug": p.slug}
        elif g.grant_kind == "event_series" and g.series_id and g.series_id in seriess:
            s = seriess[g.series_id]
            target = {"id": s.id, "title": s.title, "slug": s.slug}
        elif g.grant_kind == "gathering" and g.event_id and g.event_id in events:
            e = events[g.event_id]
            target = {"id": e.id, "title": e.title, "slug": None}
        out.append({
            "id": g.id,
            "payment_option_id": g.payment_option_id,
            "grant_kind": g.grant_kind,
            "pathway_id": g.pathway_id,
            "series_id": g.series_id,
            "event_id": g.event_id,
            "sessions_per_week": g.sessions_per_week,
            "total_sessions": g.total_sessions,
            "valid_from_override": g.valid_from_override,
            "valid_until_override": g.valid_until_override,
            "position": g.position,
            "created_at": g.created_at,
            "updated_at": g.updated_at,
            "target": target,
        })
    return out


def _serialise_option(db: Session, space: Space, opt: PaymentOption) -> dict:
    """Full read-shape for the central UI — option + grants +
    schedules + derived purchasability."""
    schedules = _fetch_schedules(db, opt.id)
    # Attach so ``_derive_purchasability`` reads without another
    # DB round-trip. Not persisted anywhere.
    opt._schedules_cache = schedules  # type: ignore[attr-defined]

    base = _option_to_dict(opt)
    grants_payload = _enrich_grants(db, space, list(opt.grants))
    schedules_payload = [_schedule_to_dict(s, opt) for s in schedules]
    state, notes = _derive_purchasability(opt)
    return {
        **base,
        "grants": grants_payload,
        "schedules": schedules_payload,
        "purchasability": state,
        "purchasability_notes": notes,
        "standalone_gathering_payment_options_enabled": (
            settings.standalone_gathering_payment_options_enabled
        ),
    }


PRICING_MODE_LEGACY = "legacy"
PRICING_MODE_PAYMENT_OPTIONS = "payment_options"


def _option_status(opt: PaymentOption) -> str:
    return opt.status.value if hasattr(opt.status, "value") else str(opt.status)


def _adopt_payment_options_pricing(
    db: Session,
    opt: PaymentOption,
    *,
    pathway_ids: list[str] | None = None,
) -> list[str]:
    """Move every Pathway this Option sells into payment-options pricing.

    The rule
    --------
    **A Pathway is in ``payment_options`` pricing as soon as a published
    Option grants it.** Forward only: this function never writes
    ``legacy`` back (see "Removing the last Option" below).

    Why this exists
    ---------------
    Creating a grant used to write a ``payment_option_grants`` row and
    nothing else, so the Pathway kept ``pricing_mode='legacy'`` — and
    every consumer still reads that column, not the grants. A Pathway
    with a $2 Option linked therefore sold at its legacy
    ``price_cents``: the Option was configured, displayed, and ignored
    at the till.

    Published, not merely granted
    -----------------------------
    Gated on the Option being ``published``, because grants are added
    while an Option is still a draft — that is the authoring order the
    Payment Options editor encourages, and ``_derive_purchasability``
    treats a grant-less Option as incomplete. Flipping on the draft's
    grant would take a live legacy Pathway off sale for the whole time
    the creator is still building the Option: ``pricing_mode`` would say
    "choose an Option" while no Option is published to choose. So the
    flip happens at whichever of the two deliberate acts completes the
    pair — linking a Pathway to an already-published Option, or
    publishing an Option that already links one.

    Archived Options are not published, so a historical grant left
    behind by an archived Option never moves anything.

    Removing the last Option — deliberately NOT handled here
    ---------------------------------------------------------
    Deleting the final grant, or archiving the last published Option,
    leaves the Pathway in ``payment_options`` with nothing to buy. That
    is intentional, and the intended rule is: **pricing mode is a
    deliberate setting, and only a deliberate act changes it back.**
    Auto-reverting would silently re-expose a stale ``price_cents`` that
    the creator stopped intending to charge years ago — reviving a price
    is worse than showing none. The creator reverts it explicitly from
    Pathway settings, where choosing any Access option already writes
    ``pricing_mode='legacy'``.

    Stage 2B
    --------
    Once ``pathway_multiple_purchase_options_enabled`` is on, this
    function stops doing anything at all. Its whole purpose was to make
    one price win when two existed, and §11 reverses that: *"A Payment
    Option granting access to a Pathway must not automatically disable
    the Pathway's direct purchase offer."* A creator building a bundle
    should not have to notice that doing so quietly took their
    individual price off sale.

    Nothing is lost by stopping. The reason this existed — that the
    till read ``pricing_mode`` and so ignored the Option — does not
    apply to the direct door under the gate, which reads
    ``direct_purchase_enabled`` instead; and the Option door never read
    ``pricing_mode`` at all, so an Option has always been sellable
    regardless of the mode. Each door prices itself from its own rows.

    ``pricing_mode`` is deliberately left exactly as it is rather than
    migrated or reset: with the gate open nothing reads it for the
    direct door, and with the gate shut it must still be correct. That
    is what makes the gate reversible.

    Returns the ids of the Pathways actually changed, for logging.
    """
    if settings.pathway_multiple_purchase_options_enabled:
        return []

    if _option_status(opt) != "published":
        return []

    if pathway_ids is None:
        # Queried rather than read off ``opt.grants``: the collection may
        # already be loaded and a grant added since would not appear in
        # it, which is exactly the publish-after-linking case below.
        targets = {
            row[0] for row in db.query(PaymentOptionGrant.pathway_id).filter(
                PaymentOptionGrant.payment_option_id == opt.id,
                PaymentOptionGrant.grant_kind == "pathway",
                PaymentOptionGrant.pathway_id.isnot(None),
            ).all()
        }
    else:
        targets = {pid for pid in pathway_ids if pid}
    if not targets:
        return []

    rows = (
        db.query(Pathway)
        .filter(
            Pathway.id.in_(targets),
            Pathway.pricing_mode != PRICING_MODE_PAYMENT_OPTIONS,
        )
        .all()
    )
    for pathway in rows:
        pathway.pricing_mode = PRICING_MODE_PAYMENT_OPTIONS
        # The mode just moved, so the mirror moves with it — otherwise
        # a Pathway taken off direct sale here would still read as
        # "sold individually" the day the Stage 2B gate opened, putting
        # a price back on sale that this very function retired.
        _direct_offer.sync_direct_offer_flag(pathway)
    if rows:
        logger.info(
            "payment-options: pathways %s now priced by Option %s",
            [p.id for p in rows], opt.id,
        )
    return [p.id for p in rows]


def _validate_grant_target(
    db: Session, space: Space, body: PaymentOptionGrantCreate,
) -> None:
    """Confirm the grant's target row exists in this Collective.
    Runs at request boundary so the exact-one-target rule already
    enforced by the pydantic validator remains authoritative for
    shape."""
    if body.grant_kind == "pathway":
        found = db.query(Pathway.id).filter(
            Pathway.id == body.pathway_id, Pathway.space_id == space.id,
        ).first()
        if not found:
            raise HTTPException(status_code=400, detail="Pathway not found in this Collective.")
    elif body.grant_kind == "event_series":
        found = db.query(EventSeries.id).filter(
            EventSeries.id == body.series_id, EventSeries.space_id == space.id,
        ).first()
        if not found:
            raise HTTPException(status_code=400, detail="Gathering Series not found in this Collective.")
    elif body.grant_kind == "gathering":
        found = db.query(Event.id).filter(
            Event.id == body.event_id, Event.space_id == space.id,
        ).first()
        if not found:
            raise HTTPException(status_code=400, detail="Gathering not found in this Collective.")


def _get_space_option(db: Session, space: Space, option_id: str) -> PaymentOption:
    opt = (
        db.query(PaymentOption)
        .filter(PaymentOption.id == option_id, PaymentOption.space_id == space.id)
        .first()
    )
    if not opt:
        raise HTTPException(status_code=404, detail="Payment option not found.")
    return opt


# ---------------------------------------------------------------------------
# Payment Options — list + create + read + update + delete
# ---------------------------------------------------------------------------


@router.get(
    "/spaces/{slug}/commerce/payment-options",
    response_model=list[SpacePaymentOptionRead],
)
def list_commerce_payment_options(
    slug: str,
    include_archived: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    """List every Payment Option in this Collective, with grants +
    schedules embedded. ``include_archived`` opts into archived
    rows (default excludes them)."""
    space = _get_managed_space(slug, current_user, db)
    q = db.query(PaymentOption).filter(PaymentOption.space_id == space.id)
    # Offering options are derived, not authored. ``offering_commerce``
    # provisions one per paid Offering so that the Offering can go
    # through the shared checkout; the creator manages its price on the
    # Offering's own Pricing tab and never needs to see it here.
    #
    # Hidden rather than merely read-only because the panel offers
    # Archive, and archiving one of these would stop a published
    # Offering selling with nothing on screen to explain why.
    q = q.filter(
        PaymentOption.attaches_to_kind != _offering_commerce.OFFERING_ATTACHES_KIND
    )
    if not include_archived:
        q = q.filter(PaymentOption.status != "archived")
    opts = q.order_by(
        PaymentOption.status,          # draft before published etc — arbitrary but stable
        PaymentOption.position,
        PaymentOption.created_at,
    ).all()
    return [_serialise_option(db, space, o) for o in opts]


@router.post(
    "/spaces/{slug}/commerce/payment-options/reorder",
    status_code=204,
)
def reorder_commerce_payment_options(
    slug: str,
    body: ReorderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> None:
    """Set the display order of Payment Options in this Collective.

    The client sends the FULL desired ordering — every non-archived
    Payment Option belonging to the Space (archived rows retain their
    prior ``position`` untouched). Server enforces:

    * caller manages the Space (owner / moderator; a platform admin
      may also reorder any Space's options — used for cross-
      Collective admin overrides);
    * no duplicate IDs in the payload;
    * every submitted ID belongs to this Space — a foreign ID (option
      from another Collective) rejects the entire payload with 400 so
      we never silently move another creator's option;
    * the set of submitted IDs matches the Space's non-archived
      options exactly, so a stale UI can't leave the ordering
      partially applied.

    Ordering is committed atomically. Archived options keep whatever
    ``position`` they were carrying, so unarchiving does not reshuffle
    the visible order.
    """
    if current_user.role == "admin":
        space = db.query(Space).filter(Space.slug == slug).first()
        if space is None:
            raise HTTPException(status_code=404, detail="Space not found.")
    else:
        space = _get_managed_space(slug, current_user, db)

    ids = list(body.ids)
    if len(ids) != len(set(ids)):
        raise HTTPException(
            status_code=400,
            detail="Duplicate Payment Option ID in reorder payload.",
        )

    live_options = (
        db.query(PaymentOption)
        .filter(
            PaymentOption.space_id == space.id,
            PaymentOption.status != "archived",
        )
        .all()
    )
    live_ids = {o.id for o in live_options}

    submitted = set(ids)
    foreign = submitted - live_ids
    if foreign:
        # Refuse the whole payload rather than silently ignore — a
        # foreign ID means either a stale UI, or an attempt to touch
        # another Collective's Payment Option. Either way, don't
        # partially apply the change.
        raise HTTPException(
            status_code=400,
            detail="One or more Payment Option IDs do not belong to this Collective.",
        )
    missing = live_ids - submitted
    if missing:
        raise HTTPException(
            status_code=400,
            detail=(
                "Reorder payload must include every non-archived Payment Option "
                "in this Collective."
            ),
        )

    for i, opt_id in enumerate(ids):
        db.query(PaymentOption).filter(
            PaymentOption.id == opt_id,
            PaymentOption.space_id == space.id,
        ).update({"position": i})
    db.commit()


@router.post(
    "/spaces/{slug}/commerce/payment-options",
    response_model=SpacePaymentOptionRead,
    status_code=201,
)
def create_commerce_payment_option(
    slug: str,
    body: PaymentOptionCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    """Create a new grants-first Payment Option in this Collective.

    Legacy attach columns are seeded with the ``'space'`` sentinel
    described in the module docstring — the DB requires them to be
    non-null but this surface never writes real target refs there.
    ``grants_pathway_id`` is intentionally ignored on this surface;
    Creator selects included Pathways via grants instead.
    """
    space = _get_managed_space(slug, current_user, db)

    max_pos = (
        db.query(PaymentOption.position)
        .filter(PaymentOption.space_id == space.id)
        .order_by(PaymentOption.position.desc())
        .first()
    )
    position = (max_pos[0] + 1) if max_pos else 0

    now = datetime.utcnow()
    opt = PaymentOption(
        id=str(uuid4()),
        space_id=space.id,
        pathway_id=None,
        attaches_to_kind=_GRANTS_FIRST_ATTACH_KIND,
        attaches_to_id=space.id,
        grants_pathway_id=None,
        name=body.name.strip(),
        description=body.description,
        payment_type=body.payment_type,
        status=body.status,
        term_start_date=None,
        term_end_date=None,
        sessions_per_week=None,
        total_sessions=None,
        price_per_session_cents=None,
        calculated_total_cents=body.calculated_total_cents,
        override_total_cents=body.override_total_cents,
        currency=(body.currency or "AUD").upper(),
        buyer_note=body.buyer_note,
        internal_note=body.internal_note,
        position=position,
        created_at=now,
        updated_at=now,
    )
    db.add(opt)
    db.commit()
    db.refresh(opt)
    return _serialise_option(db, space, opt)


@router.get(
    "/spaces/{slug}/commerce/payment-options/{option_id}",
    response_model=SpacePaymentOptionRead,
)
def get_commerce_payment_option(
    slug: str,
    option_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    opt = _get_space_option(db, space, option_id)
    return _serialise_option(db, space, opt)


@router.patch(
    "/spaces/{slug}/commerce/payment-options/{option_id}",
    response_model=SpacePaymentOptionRead,
)
def update_commerce_payment_option(
    slug: str,
    option_id: str,
    body: PaymentOptionUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    """Update basics only. Legacy commercial fields
    (``term_start_date``, ``term_end_date``, ``sessions_per_week``,
    ``total_sessions``, ``price_per_session_cents``,
    ``grants_pathway_id``) are ignored — grants are the source of
    truth from this surface."""
    space = _get_managed_space(slug, current_user, db)
    opt = _get_space_option(db, space, option_id)

    updates = body.model_dump(exclude_unset=True)
    editable = {
        "name", "description", "payment_type", "status", "currency",
        "buyer_note", "internal_note",
        "calculated_total_cents", "override_total_cents",
        # Whether this Option is offered as a way into a
        # purchase-required Collective. Omitting it from this set
        # meant every nomination was silently discarded: the PATCH
        # returned 200, the checkbox ticked, and nothing was written.
        "is_joining_option",
    }
    for field, val in updates.items():
        if field not in editable:
            continue
        if field == "name" and val is not None:
            setattr(opt, field, val.strip())
        elif field == "currency" and val is not None:
            opt.currency = val.upper()
        else:
            setattr(opt, field, val)

    opt.updated_at = datetime.utcnow()
    # Publishing an Option that already links Pathways is the other act
    # that puts them into payment-options pricing. Harmless on every
    # other PATCH: the helper no-ops unless the Option is published.
    _adopt_payment_options_pricing(db, opt)
    db.commit()
    db.refresh(opt)
    return _serialise_option(db, space, opt)


@router.delete(
    "/spaces/{slug}/commerce/payment-options/{option_id}",
    status_code=204,
)
def delete_commerce_payment_option(
    slug: str,
    option_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> None:
    """Lifecycle-aware delete:

    * draft option with no purchases → hard delete (grants +
      schedules cascade).
    * anything else                  → soft-archive.
    """
    space = _get_managed_space(slug, current_user, db)
    opt = _get_space_option(db, space, option_id)

    is_draft = opt.status == "draft" or (
        hasattr(opt.status, "value") and opt.status.value == "draft"
    )
    has_purchases = (
        db.query(PaymentTransaction.id)
        .filter(
            PaymentTransaction.payment_option_id == opt.id,
            PaymentTransaction.status.in_([
                PaymentTransactionStatus.pending,
                PaymentTransactionStatus.succeeded,
                PaymentTransactionStatus.refunded,
                PaymentTransactionStatus.partially_refunded,
                PaymentTransactionStatus.disputed,
            ]),
        )
        .first()
        is not None
    )

    if is_draft and not has_purchases:
        db.delete(opt)
    else:
        opt.status = "archived"
        opt.updated_at = datetime.utcnow()
    db.commit()


# ---------------------------------------------------------------------------
# Grants — CRUD
# ---------------------------------------------------------------------------


@router.post(
    "/spaces/{slug}/commerce/payment-options/{option_id}/grants",
    response_model=PaymentOptionGrantResponse,
    status_code=201,
)
def add_commerce_payment_option_grant(
    slug: str,
    option_id: str,
    body: PaymentOptionGrantCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    opt = _get_space_option(db, space, option_id)
    _validate_grant_target(db, space, body)

    max_pos = (
        db.query(PaymentOptionGrant.position)
        .filter(PaymentOptionGrant.payment_option_id == opt.id)
        .order_by(PaymentOptionGrant.position.desc())
        .first()
    )
    position = (max_pos[0] + 1) if max_pos else 0

    now = datetime.utcnow()
    grant = PaymentOptionGrant(
        id=str(uuid4()),
        payment_option_id=opt.id,
        grant_kind=body.grant_kind,
        pathway_id=body.pathway_id,
        series_id=body.series_id,
        event_id=body.event_id,
        sessions_per_week=body.sessions_per_week,
        total_sessions=body.total_sessions,
        valid_from_override=body.valid_from_override,
        valid_until_override=body.valid_until_override,
        position=position,
        created_at=now,
        updated_at=now,
    )
    db.add(grant)
    opt.updated_at = now
    # Linking a Pathway to a published Option is one of the two acts that
    # put it into payment-options pricing. The new row is not visible on
    # ``opt.grants`` until flush, so the target is passed explicitly.
    if body.grant_kind == "pathway" and body.pathway_id:
        _adopt_payment_options_pricing(db, opt, pathway_ids=[body.pathway_id])
    db.commit()
    db.refresh(grant)
    return {
        "id": grant.id,
        "payment_option_id": grant.payment_option_id,
        "grant_kind": grant.grant_kind,
        "pathway_id": grant.pathway_id,
        "series_id": grant.series_id,
        "event_id": grant.event_id,
        "sessions_per_week": grant.sessions_per_week,
        "total_sessions": grant.total_sessions,
        "valid_from_override": grant.valid_from_override,
        "valid_until_override": grant.valid_until_override,
        "position": grant.position,
        "created_at": grant.created_at,
        "updated_at": grant.updated_at,
    }


class _GrantEditRequest(BaseModel):
    sessions_per_week: int | None = None
    total_sessions: int | None = None
    valid_from_override: datetime | None = None
    valid_until_override: datetime | None = None
    position: int | None = None


@router.patch(
    "/spaces/{slug}/commerce/payment-options/{option_id}/grants/{grant_id}",
    response_model=PaymentOptionGrantResponse,
)
def edit_commerce_payment_option_grant(
    slug: str,
    option_id: str,
    grant_id: str,
    body: _GrantEditRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    """Editable fields: allowance (series only) + windows + position.
    Target refs (pathway_id / series_id / event_id / grant_kind) are
    immutable — remove and re-add to change what a grant references."""
    space = _get_managed_space(slug, current_user, db)
    opt = _get_space_option(db, space, option_id)
    grant = (
        db.query(PaymentOptionGrant)
        .filter(
            PaymentOptionGrant.id == grant_id,
            PaymentOptionGrant.payment_option_id == opt.id,
        )
        .first()
    )
    if not grant:
        raise HTTPException(status_code=404, detail="Grant not found.")

    updates = body.model_dump(exclude_unset=True)
    # Guard: session credits are event_series-only. Silently ignore
    # for other kinds rather than 400 — the UI shouldn't ever send
    # them for a non-Series grant anyway.
    if grant.grant_kind != "event_series":
        updates.pop("sessions_per_week", None)
        updates.pop("total_sessions", None)
    for field, val in updates.items():
        setattr(grant, field, val)
    grant.updated_at = datetime.utcnow()
    opt.updated_at = grant.updated_at
    db.commit()
    db.refresh(grant)
    return {
        "id": grant.id,
        "payment_option_id": grant.payment_option_id,
        "grant_kind": grant.grant_kind,
        "pathway_id": grant.pathway_id,
        "series_id": grant.series_id,
        "event_id": grant.event_id,
        "sessions_per_week": grant.sessions_per_week,
        "total_sessions": grant.total_sessions,
        "valid_from_override": grant.valid_from_override,
        "valid_until_override": grant.valid_until_override,
        "position": grant.position,
        "created_at": grant.created_at,
        "updated_at": grant.updated_at,
    }


@router.delete(
    "/spaces/{slug}/commerce/payment-options/{option_id}/grants/{grant_id}",
    status_code=204,
)
def remove_commerce_payment_option_grant(
    slug: str,
    option_id: str,
    grant_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    opt = _get_space_option(db, space, option_id)
    grant = (
        db.query(PaymentOptionGrant)
        .filter(
            PaymentOptionGrant.id == grant_id,
            PaymentOptionGrant.payment_option_id == opt.id,
        )
        .first()
    )
    if not grant:
        raise HTTPException(status_code=404, detail="Grant not found.")
    db.delete(grant)
    opt.updated_at = datetime.utcnow()
    db.commit()


# ---------------------------------------------------------------------------
# Schedules — CRUD (mirrors the legacy pathway-scoped endpoints)
# ---------------------------------------------------------------------------


@router.post(
    "/spaces/{slug}/commerce/payment-options/{option_id}/schedules",
    response_model=PaymentOptionScheduleResponse,
    status_code=201,
)
def create_commerce_payment_option_schedule(
    slug: str,
    option_id: str,
    body: PaymentOptionScheduleCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    opt = _get_space_option(db, space, option_id)

    # F6 — unconditional: every schedule type, every status.
    reject_unsupported_upfront_amount(body.upfront_amount_cents)

    # FIP2 — derive Stripe cadence + total_amount_cents from the
    # Creator's semantic payload (interval='week'/'fortnight'/'month'
    # plus per-payment amount × count). Keeps the two source-of-truth
    # cadence columns consistent and lets the strict-equality total
    # check in the validator find a total to compare.
    apply_recurring_derivations(body)

    # FIP1 — validate finite payment plans on create when they are
    # being published. Draft rows may be incomplete so a Creator can
    # save-in-progress. Members can't purchase either way while the
    # 503 guard in checkout_orchestration remains active.
    if body.status == "published":
        validate_recurring_installments_payload(body)

    max_pos = (
        db.query(PaymentOptionSchedule.position)
        .filter(PaymentOptionSchedule.payment_option_id == opt.id)
        .order_by(PaymentOptionSchedule.position.desc())
        .first()
    )
    position = (max_pos[0] + 1) if max_pos else 0

    now = datetime.utcnow()
    sched = PaymentOptionSchedule(
        id=str(uuid4()),
        payment_option_id=opt.id,
        name=body.name,
        description=body.description,
        schedule_type=body.schedule_type,
        status=body.status,
        total_amount_cents=body.total_amount_cents,
        upfront_amount_cents=body.upfront_amount_cents,
        installment_amount_cents=body.installment_amount_cents,
        installment_count=body.installment_count,
        interval=body.interval,
        stripe_interval=body.stripe_interval,
        stripe_interval_count=body.stripe_interval_count,
        currency=(body.currency or "AUD").upper(),
        buyer_note=body.buyer_note,
        internal_note=body.internal_note,
        position=position,
        created_at=now,
        updated_at=now,
    )
    db.add(sched)
    opt.updated_at = now
    db.commit()
    db.refresh(sched)
    return _schedule_to_dict(sched)


@router.patch(
    "/spaces/{slug}/commerce/payment-options/{option_id}/schedules/{schedule_id}",
    response_model=PaymentOptionScheduleResponse,
)
def update_commerce_payment_option_schedule(
    slug: str,
    option_id: str,
    schedule_id: str,
    body: PaymentOptionScheduleUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    opt = _get_space_option(db, space, option_id)
    sched = (
        db.query(PaymentOptionSchedule)
        .filter(
            PaymentOptionSchedule.id == schedule_id,
            PaymentOptionSchedule.payment_option_id == opt.id,
        )
        .first()
    )
    if not sched:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    updates = body.model_dump(exclude_unset=True)

    # F6 — validated only when THIS request actually sets the field.
    # A legacy row that already carries a non-zero value must stay
    # editable for unrelated fields without being forced through a
    # correction it was not asked for.
    if "upfront_amount_cents" in updates:
        reject_unsupported_upfront_amount(updates["upfront_amount_cents"])

    for field, val in updates.items():
        if field == "currency" and val is not None:
            sched.currency = val.upper()
        else:
            setattr(sched, field, val)

    # FIP2 — derive Stripe cadence + total from the merged row so
    # a Creator patch that only changes ``interval`` (or only bumps
    # the per-payment amount) still keeps the two Stripe-facing
    # columns and the stored total in sync. ``updates`` tells the
    # helper which fields the Creator actually sent, so a stale
    # stored total is recomputed rather than preserved.
    apply_recurring_update_derivations(sched, supplied_fields=updates.keys())

    # FIP1 — validate the merged post-update state when the row is
    # (now) recurring_installments AND (now) published. Editing an
    # existing draft with incomplete fields is still permitted.
    merged_status = updates.get("status", sched.status)
    if merged_status == "published":
        validate_recurring_installments_payload(sched)

    sched.updated_at = datetime.utcnow()
    opt.updated_at = sched.updated_at
    db.commit()
    db.refresh(sched)
    return _schedule_to_dict(sched)


@router.delete(
    "/spaces/{slug}/commerce/payment-options/{option_id}/schedules/{schedule_id}",
    status_code=204,
)
def delete_commerce_payment_option_schedule(
    slug: str,
    option_id: str,
    schedule_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> None:
    """Hard-delete for draft schedules with no purchases; soft-
    archive otherwise (mirrors the option lifecycle rule)."""
    space = _get_managed_space(slug, current_user, db)
    opt = _get_space_option(db, space, option_id)
    sched = (
        db.query(PaymentOptionSchedule)
        .filter(
            PaymentOptionSchedule.id == schedule_id,
            PaymentOptionSchedule.payment_option_id == opt.id,
        )
        .first()
    )
    if not sched:
        raise HTTPException(status_code=404, detail="Schedule not found.")

    is_draft = sched.status == "draft" or (
        hasattr(sched.status, "value") and sched.status.value == "draft"
    )
    has_purchases = (
        db.query(PaymentTransaction.id)
        .filter(PaymentTransaction.payment_option_schedule_id == sched.id)
        .first()
        is not None
    )
    if is_draft and not has_purchases:
        db.delete(sched)
    else:
        sched.status = "archived"
        sched.updated_at = datetime.utcnow()
    opt.updated_at = datetime.utcnow()
    db.commit()


# ---------------------------------------------------------------------------
# Reverse-lookup — "this pathway / series is included in …"
# ---------------------------------------------------------------------------


def _reference_row(opt: PaymentOption, grant: PaymentOptionGrant) -> dict:
    return {
        "payment_option_id": opt.id,
        "payment_option_name": opt.name,
        "payment_option_status": (
            opt.status.value if hasattr(opt.status, "value") else str(opt.status)
        ),
        "grant_kind": grant.grant_kind,
        "sessions_per_week": grant.sessions_per_week,
        "total_sessions": grant.total_sessions,
    }


@router.get(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-option-references",
    response_model=list[PaymentOptionReferenceOut],
)
def pathway_payment_option_references(
    slug: str,
    pathway_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    """Which Payment Options include this Pathway via a grant?
    Archived options are omitted."""
    space = _get_managed_space(slug, current_user, db)
    pathway = (
        db.query(Pathway)
        .filter(Pathway.space_id == space.id, Pathway.slug == pathway_slug)
        .first()
    )
    if not pathway:
        raise HTTPException(status_code=404, detail="Pathway not found.")

    rows = (
        db.query(PaymentOption, PaymentOptionGrant)
        .join(
            PaymentOptionGrant,
            PaymentOptionGrant.payment_option_id == PaymentOption.id,
        )
        .filter(
            PaymentOption.space_id == space.id,
            PaymentOption.status != "archived",
            PaymentOptionGrant.grant_kind == "pathway",
            PaymentOptionGrant.pathway_id == pathway.id,
        )
        .order_by(PaymentOption.status, PaymentOption.position, PaymentOption.created_at)
        .all()
    )
    return [_reference_row(opt, grant) for opt, grant in rows]


@router.get(
    "/spaces/{slug}/gathering-series/{series_slug}/payment-option-references",
    response_model=list[PaymentOptionReferenceOut],
)
def series_payment_option_references(
    slug: str,
    series_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    """Which Payment Options include this Gathering Series via a
    grant? Archived options are omitted."""
    space = _get_managed_space(slug, current_user, db)
    series = (
        db.query(EventSeries)
        .filter(EventSeries.space_id == space.id, EventSeries.slug == series_slug)
        .first()
    )
    if not series:
        raise HTTPException(status_code=404, detail="Gathering Series not found.")

    rows = (
        db.query(PaymentOption, PaymentOptionGrant)
        .join(
            PaymentOptionGrant,
            PaymentOptionGrant.payment_option_id == PaymentOption.id,
        )
        .filter(
            PaymentOption.space_id == space.id,
            PaymentOption.status != "archived",
            PaymentOptionGrant.grant_kind == "event_series",
            PaymentOptionGrant.series_id == series.id,
        )
        .order_by(PaymentOption.status, PaymentOption.position, PaymentOption.created_at)
        .all()
    )
    return [_reference_row(opt, grant) for opt, grant in rows]


# ---------------------------------------------------------------------------
# Options selectable as grant targets — for the editor's "include an
# experience" picker.
# ---------------------------------------------------------------------------


class _GrantTargetSummary(BaseModel):
    id: str
    title: str
    slug: str | None = None
    kind: str    # "pathway" | "event_series" | "gathering"
    status: str
    # Human-readable disambiguator (e.g. Gathering start date). Optional.
    subtitle: str | None = None


@router.get(
    "/spaces/{slug}/commerce/grantable-experiences",
    response_model=list[_GrantTargetSummary],
)
def list_grantable_experiences(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    """Every Pathway / Series / Gathering in this Collective that
    the Creator could add as a grant target on a Payment Option.
    Editor picker uses this to populate its dropdowns.

    Visibility rule — mirror Creator Studio's own lifecycle
    predicate: hide ``archived`` rows across all three kinds.
    Archived rows are hidden from the Pathways management surface
    (``frontend/src/app/creator-studio/pathways/PathwaysClient.tsx``
    line ``visiblePathways = pathways.filter(p.status !== 'archived')``)
    and must not be selectable as new grant targets — otherwise a
    Creator can bundle a Pathway that no longer exists in their own
    admin view, and a would-be member purchase silently promises
    access to something they can't open.

    Draft + Coming Soon + Active remain selectable — a Creator
    legitimately wants to pre-bundle a Coming Soon Pathway into a
    Payment Option that pre-sells access.
    """
    space = _get_managed_space(slug, current_user, db)

    pathways = (
        db.query(Pathway.id, Pathway.title, Pathway.slug, Pathway.status)
        .filter(Pathway.space_id == space.id, Pathway.status != "archived")
        .order_by(Pathway.title)
        .all()
    )
    seriess = (
        db.query(EventSeries.id, EventSeries.title, EventSeries.slug, EventSeries.status)
        .filter(EventSeries.space_id == space.id, EventSeries.status != "archived")
        .order_by(EventSeries.title)
        .all()
    )
    # Gatherings: only genuinely standalone ones (not children of any
    # Gathering Series). A Series-child Gathering is represented by
    # its Series grant, so listing it here would let a Creator author
    # an overlapping/contradictory grant and would clutter the picker
    # for Collectives with many Series-attached Gatherings (e.g.
    # EMBODY has ~50 Series children). Also skip cancelled Events —
    # they're the Event-lifecycle equivalent of archived.
    events = (
        db.query(Event.id, Event.title, Event.status, Event.starts_at)
        .filter(
            Event.space_id == space.id,
            Event.series_id.is_(None),
            Event.status != "cancelled",
        )
        .order_by(Event.starts_at, Event.title)
        .all()
    )

    out: list[dict] = []
    for row in pathways:
        out.append({
            "id": row.id, "title": row.title, "slug": row.slug,
            "kind": "pathway",
            "status": row.status.value if hasattr(row.status, "value") else str(row.status),
            "subtitle": None,
        })
    for row in seriess:
        out.append({
            "id": row.id, "title": row.title, "slug": row.slug,
            "kind": "event_series",
            "status": row.status.value if hasattr(row.status, "value") else str(row.status),
            "subtitle": None,
        })
    for row in events:
        # A short date suffix helps the Creator disambiguate multiple
        # standalone Gatherings with similar titles.
        subtitle: str | None = None
        if row.starts_at is not None:
            subtitle = row.starts_at.strftime("%-d %b %Y")
        out.append({
            "id": row.id, "title": row.title, "slug": None,
            "kind": "gathering",
            "status": row.status.value if hasattr(row.status, "value") else str(row.status),
            "subtitle": subtitle,
        })
    return out


# ---------------------------------------------------------------------------
# Manual "Grant access" — reuses the same PaymentOption fulfilment
# architecture that unified checkout uses, so a manually-granted
# Payment Option produces the exact same PathwayEntitlement +
# AccessPass rows a Stripe purchase would.
#
# Design decisions
# ----------------
# * Source of truth for "what gets granted" = the PaymentOption's
#   grants. The Creator never picks a Pathway or Series separately.
# * Complimentary → gross=0, provider=manual. Bank transfer / cash
#   record the paid amount so the Payments ledger reflects what
#   actually moved. Admin grant is a system-level record with the
#   Payment Option's calculated total (or an override), same
#   provider.
# * Payment Option Schedule selection is optional but recommended
#   for "bank_transfer" / "cash" so the amount defaults to a
#   schedule's total. Complimentary / admin-grant defaults to 0.
# * Duplicate guard: reuses ``check_same_option_not_active`` so the
#   member's currently-active same-option access can't be
#   double-granted (silently OK to re-grant after expiry).
# * Gathering-grant safety: reuses
#   ``check_option_fulfillable_or_raise`` — options with
#   Gathering grants are refused (unified checkout also refuses;
#   consistent behaviour).
# * Fulfilment: ``resolve_intent_for_option`` → ``validate_intent``
#   → ``apply_intent`` on the shared purchase-fulfilment service.
#   Atomic — all promised grants apply, or none do.
# ---------------------------------------------------------------------------


# Sources the Creator UI still offers on a *new* Grant Access flow.
# Off-platform payment methods (bank_transfer / cash) were removed in
# the final U1 refinement — Creator Studio no longer normalises taking
# payments outside Fresh Collective.
_NEW_GRANT_SOURCES = {"complimentary", "manual"}

# Sources the correction endpoint will still accept on *existing*
# rows. Includes the legacy off-platform labels so a Creator can
# still re-label a historical row correctly. ``admin_grant`` is the
# older internal spelling of what the UI now calls "Manual access";
# it stays here so legacy audit rows keep matching.
_MANUAL_GRANT_SOURCES = _NEW_GRANT_SOURCES | {
    "bank_transfer",
    "cash",
    "admin_grant",
}


class ManualGrantRequest(BaseModel):
    """Grant a Payment Option's full bundle to a member.

    Access-only operation. Off-platform payment recording
    (bank transfer / cash) is deliberately not supported here —
    Creator Studio does not encourage taking payments outside
    Fresh Collective. If a Creator did receive money outside
    Fresh Collective, they select "Manual access" and the ledger
    records that as an audit row with no money attached.

    Fields:
      * ``user_id`` — member receiving access. Must be in the Collective.
      * ``payment_option_id`` — Payment Option to grant. Must belong
        to the Collective and not be archived. Its grants are the
        source of truth for what the member receives.
      * ``source`` — creator-facing reason:
          ``complimentary`` — intentionally provided at no charge.
          ``manual``        — administrative / exceptional access
                              arranged manually.
      * ``notes`` — optional operator note, stored on the ledger row.

    Any transaction row created here is a $0 audit-only anchor
    (needed for fulfilment idempotency + reversal traceability);
    it is intentionally excluded from the Creator-facing Payments
    received ledger.
    """

    user_id: str
    payment_option_id: str
    source: str
    notes: str | None = None


class ManualGrantResponse(BaseModel):
    transaction_id: str
    access_pass_ids: list[str] = []
    entitlement_ids: list[str] = []
    message: str


@router.post(
    "/spaces/{slug}/commerce/manual-grant",
    response_model=ManualGrantResponse,
    status_code=201,
)
def manual_grant_payment_option(
    slug: str,
    body: ManualGrantRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> ManualGrantResponse:
    space = _get_managed_space(slug, current_user, db)

    # ── Source validation ────────────────────────────────────────
    # New grants only accept the narrow, on-platform-friendly set.
    if body.source not in _NEW_GRANT_SOURCES:
        raise HTTPException(
            status_code=400,
            detail=(
                "Unsupported reason. Choose one of: "
                + ", ".join(sorted(_NEW_GRANT_SOURCES))
            ),
        )

    # ── Member validation — must be in this Collective ───────────
    payer = db.query(User).filter(User.id == body.user_id).first()
    if not payer:
        raise HTTPException(status_code=404, detail="Member not found.")
    membership = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.user_id == body.user_id,
        )
        .first()
    )
    if not membership:
        raise HTTPException(
            status_code=404,
            detail="Member is not part of this Collective.",
        )

    # ── Payment Option validation ─────────────────────────────────
    opt = _get_space_option(db, space, body.payment_option_id)
    opt_status = (
        opt.status.value if hasattr(opt.status, "value") else str(opt.status)
    )
    if opt_status == "archived":
        raise HTTPException(
            status_code=400,
            detail="This Payment Option is archived and cannot be granted.",
        )

    # Refuse Gathering-grant options — same rule as unified checkout.
    check_option_fulfillable_or_raise(opt)

    # ── Duplicate guard ──────────────────────────────────────────
    now = datetime.utcnow()
    check_same_option_not_active(
        db, user=payer, payment_option=opt, now=now,
    )

    # ── Amount ──────────────────────────────────────────────────
    # Grant Access is an access operation — never a payment
    # workflow. Every ledger row created here is a $0 audit anchor
    # regardless of the option's price, so the row exists for
    # fulfilment idempotency + cancel-and-revoke traceability but
    # never surfaces as "money received" on the Payments received
    # ledger (see ``list_creator_payments`` provider filter).
    schedule: PaymentOptionSchedule | None = None
    gross_amount = 0
    currency = (opt.currency or "AUD").upper()

    # ── Fulfilment intent (grant-first when ready) ───────────────
    resolution = resolve_intent_for_option(
        db,
        payment_option=opt,
        metadata_pathway_id=None,
        now=now,
    )
    if resolution.fatal_error:
        raise HTTPException(
            status_code=400,
            detail=(
                "This Payment Option cannot be granted as-is: "
                f"{resolution.fatal_error}"
            ),
        )
    validation = validate_intent(db, resolution.intent)
    if not validation.ok:
        raise HTTPException(
            status_code=400,
            detail=(
                "This Payment Option references items that no longer exist: "
                + "; ".join(validation.errors)
            ),
        )

    # ── Ledger row + fulfilment (single transaction) ─────────────
    try:
        fee_context = resolve_fee_context(space, db)
    except NoActiveCreatorPlanError as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                "Fresh Collective commercial terms have not been "
                "configured for this Collective's creator. Assign a "
                "Creator Plan before recording manual grants — the "
                "resulting audit anchor needs a plan attribution."
            ),
        ) from exc
    txn_id = str(uuid4())
    notes_prefix = f"Manual grant — {body.source}"
    if body.notes:
        notes = f"{notes_prefix}: {body.notes}"
    else:
        notes = notes_prefix

    txn = PaymentTransaction(
        id=txn_id,
        transaction_type=PaymentTransactionType.member_payment_option_purchase,
        status=PaymentTransactionStatus.succeeded,
        payment_provider=PaymentProvider.manual,
        payer_user_id=payer.id,
        creator_user_id=fee_context.creator_id,
        space_id=space.id,
        pathway_id=None,
        creator_plan_id=fee_context.creator_plan_id,
        creator_subscription_id=fee_context.creator_subscription_id,
        currency=currency,
        gross_amount_cents=gross_amount,
        # Complimentary + admin grants + out-of-Stripe payments do
        # not attract a platform fee — the money didn't flow through
        # Fresh Collective's Stripe account, so a fee split would
        # misrepresent the ledger.
        platform_fee_basis_points=0,
        platform_fee_cents=0,
        net_creator_amount_cents=gross_amount,
        net_platform_amount_cents=0,
        payment_option_id=opt.id,
        payment_option_schedule_id=schedule.id if schedule else None,
        payout_status=PayoutStatus.not_applicable,
        fulfilment_status=PaymentFulfilmentStatus.pending,
        notes=notes,
        # F5 — was the literal ``"test"``, regardless of the running
        # environment. A live-mode grant was filed as a test-mode
        # transaction, which made it invisible to live-mode
        # reporting and audit — not a financial misstatement (the row
        # is always A$0 either way), but the wrong environment for an
        # audit trail to claim it happened in.
        #
        # ``settings.stripe_mode`` is what every other transaction
        # site in this codebase already stamps — derived from the key
        # actually in use, never a literal.
        stripe_mode=settings.stripe_mode,
        created_at=now,
        updated_at=now,
    )
    db.add(txn)
    # BI-1 — an offline payment a creator recorded by hand. Settled when
    # it was entered, which is the only date available. ``stripe_mode``
    # now reflects the real running environment (F5), which is what
    # keeps a live-environment grant discoverable in live-mode
    # reporting rather than filed as a test artefact.
    business_events.mark_settled(
        db, txn, occurred_at=now, settlement_path="manual_payment_option",
    )
    db.flush()

    try:
        result = apply_intent(
            db,
            intent=resolution.intent,
            txn=txn,
            payer_user_id=payer.id,
            space_id=space.id,
            payment_option_id=opt.id,
            payment_option_schedule_id=schedule.id if schedule else None,
            session_id=None,
            payment_intent_id=None,
            now=now,
        )
        txn.fulfilment_status = PaymentFulfilmentStatus.applied
        db.commit()
    except Exception:
        db.rollback()
        raise

    return ManualGrantResponse(
        transaction_id=txn.id,
        access_pass_ids=[ap.id for ap in result.access_passes],
        entitlement_ids=[e.id for e in result.entitlements],
        message="Access granted.",
    )


# ---------------------------------------------------------------------------
# Correcting a manual grant — safe operations only
#
# Corrections deliberately split into two operations rather than a
# single "replace" endpoint that fakes atomicity it can't guarantee:
#
#   PATCH  /commerce/manual-grant/{txn_id}
#     Safe metadata correction. Editable fields:
#       * ``source``   — the payment provenance label (bank_transfer
#                        / cash / complimentary / admin_grant). Rewrites
#                        the transaction's notes prefix so the derived
#                        Access ``access_source`` re-reads correctly.
#       * ``amount_cents`` — the recorded amount. Updates gross +
#                        net_creator_amount together. Cannot change
#                        currency (which is a downstream reporting
#                        concern).
#       * ``notes`` — the operator note appended after the prefix.
#     Does NOT touch AccessPass / PathwayEntitlement rows.
#
#   DELETE /commerce/manual-grant/{txn_id}
#     Cancel + revoke. Marks the transaction ``cancelled``, cancels
#     every linked AccessPass, and revokes the linked PathwayEntitlement
#     if the txn's singular pointer is populated AND that entitlement
#     was created as a manual grant. After cancelling the Creator can
#     re-issue via the normal Grant Access modal.
#
# What's deliberately NOT implemented
# -----------------------------------
# * "Replace Payment Option in-place" — the shared applier
#   (``_apply_entitlement``) reactivates existing PathwayEntitlement
#   rows rather than creating new ones, so a manual grant's PE row
#   may pre-date the grant. We cannot safely tell "did we create this
#   entitlement, or was it already active from another source?" for
#   every case. Cancel + re-grant preserves that safety.
# * Reversal of non-manual transactions — Stripe purchases can only be
#   corrected through Stripe's own refund flow, not here.
# * Multi-entitlement bundle reversal on the PE side — ``entitlement_id``
#   is only set when the intent produced exactly one entitlement. For
#   multi-Pathway options we cancel the AccessPasses but leave the
#   PathwayEntitlements alone; the Creator can then re-issue with the
#   corrected option. Reported to the caller in the cancel response.
# ---------------------------------------------------------------------------


_MANUAL_GRANT_SOURCE_PREFIX = "Manual grant"


class ManualGrantMetadataPatch(BaseModel):
    source: str | None = None
    amount_cents: int | None = None
    notes: str | None = None


def _rewrite_manual_grant_notes(new_source: str, new_notes: str | None) -> str:
    """Produce the ``notes`` string in the same shape the create
    endpoint writes. Keeps ``access_source`` derivation on the Access
    page consistent."""
    prefix = f"{_MANUAL_GRANT_SOURCE_PREFIX} \u2014 {new_source}"
    if new_notes:
        return f"{prefix}: {new_notes}"
    return prefix


def _get_manual_grant_txn(
    db: Session, space: Space, txn_id: str,
) -> PaymentTransaction:
    txn = (
        db.query(PaymentTransaction)
        .filter(
            PaymentTransaction.id == txn_id,
            PaymentTransaction.space_id == space.id,
        )
        .first()
    )
    if not txn:
        raise HTTPException(status_code=404, detail="Transaction not found.")
    provider = (
        txn.payment_provider.value
        if hasattr(txn.payment_provider, "value")
        else str(txn.payment_provider)
    )
    if provider != PaymentProvider.manual.value:
        raise HTTPException(
            status_code=400,
            detail="This transaction wasn't created as a manual grant, so it can't be edited here.",
        )
    return txn


@router.patch(
    "/spaces/{slug}/commerce/manual-grant/{txn_id}",
    response_model=ManualGrantResponse,
)
def edit_manual_grant_metadata(
    slug: str,
    txn_id: str,
    body: ManualGrantMetadataPatch,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> ManualGrantResponse:
    """Safe metadata correction on a manual-grant transaction.
    Does NOT touch downstream Access rows — that would risk revoking
    legitimate access from a different source. Use DELETE for the
    "wrong Payment Option" case instead."""
    space = _get_managed_space(slug, current_user, db)
    txn = _get_manual_grant_txn(db, space, txn_id)

    updates = body.model_dump(exclude_unset=True)

    if "source" in updates and updates["source"] is not None:
        if updates["source"] not in _MANUAL_GRANT_SOURCES:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Unsupported source. Choose one of: "
                    + ", ".join(sorted(_MANUAL_GRANT_SOURCES))
                ),
            )
    if "amount_cents" in updates and updates["amount_cents"] is not None:
        if updates["amount_cents"] < 0:
            raise HTTPException(status_code=400, detail="Amount cannot be negative.")

    # Complimentary is always $0 regardless of what the caller sent —
    # keep that invariant here too, so the ledger stays coherent.
    new_source = updates.get("source", _parse_source_from_notes(txn.notes))
    if "amount_cents" in updates:
        gross = 0 if new_source == "complimentary" else int(updates["amount_cents"] or 0)
    else:
        gross = 0 if new_source == "complimentary" else txn.gross_amount_cents

    # Notes rewrite happens whenever source or notes change so the
    # derived ``access_source`` stays in sync.
    new_notes_text = updates.get("notes") if "notes" in updates else _parse_notes_body(txn.notes)
    txn.notes = _rewrite_manual_grant_notes(new_source, new_notes_text)

    txn.gross_amount_cents = gross
    txn.net_creator_amount_cents = gross
    txn.updated_at = datetime.utcnow()
    db.commit()

    # Return the same shape as the create endpoint so the frontend
    # doesn't need a second lookup.
    access_pass_ids = [
        row[0]
        for row in db.query(AccessPass.id)
        .filter(AccessPass.payment_transaction_id == txn.id)
        .all()
    ]
    return ManualGrantResponse(
        transaction_id=txn.id,
        access_pass_ids=access_pass_ids,
        entitlement_ids=[txn.entitlement_id] if txn.entitlement_id else [],
        message="Correction saved.",
    )


class ManualGrantCancelResponse(BaseModel):
    transaction_id: str
    revoked_access_passes: int
    revoked_entitlement_id: str | None = None
    entitlement_left_intact_reason: str | None = None


@router.delete(
    "/spaces/{slug}/commerce/manual-grant/{txn_id}",
    response_model=ManualGrantCancelResponse,
)
def cancel_manual_grant(
    slug: str,
    txn_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> ManualGrantCancelResponse:
    """Cancel a manual grant.

    * The transaction is marked ``cancelled`` (not deleted) so the
      Payments ledger keeps a record of the correction.
    * Every AccessPass linked to this transaction is cancelled
      (status → ``cancelled``, revoked_at + revoked_by set) —
      unambiguously ours by ``payment_transaction_id`` FK.
    * The linked PathwayEntitlement is revoked ONLY when the
      transaction's singular ``entitlement_id`` pointer is set AND
      the entitlement's ``source`` is ``manual_grant``. This avoids
      revoking a Pathway a member also holds from a different
      source (e.g. a real Stripe purchase or a legacy manual grant
      with different provenance).
    * When we deliberately leave an entitlement in place, the
      response's ``entitlement_left_intact_reason`` says why — the
      Creator can then handle it explicitly if needed.
    """
    from app.models.platform import EntitlementStatus, EntitlementSource, PathwayEntitlement

    space = _get_managed_space(slug, current_user, db)
    txn = _get_manual_grant_txn(db, space, txn_id)

    now = datetime.utcnow()
    passes = (
        db.query(AccessPass)
        .filter(AccessPass.payment_transaction_id == txn.id)
        .all()
    )
    for ap in passes:
        ap.status = AccessPassStatus.cancelled
        ap.revoked_at = now
        ap.revoked_by_user_id = current_user.id
        ap.updated_at = now

    revoked_ent_id: str | None = None
    left_intact: str | None = None
    if txn.entitlement_id:
        ent = (
            db.query(PathwayEntitlement)
            .filter(PathwayEntitlement.id == txn.entitlement_id)
            .first()
        )
        if ent is None:
            left_intact = "Linked entitlement no longer exists."
        else:
            src = (
                ent.source.value if hasattr(ent.source, "value") else str(ent.source)
            )
            if src == EntitlementSource.manual_grant.value or src == "one_time_purchase":
                # Manual-grant entitlements + one_time_purchase entitlements
                # produced by this manual grant are safe to revoke — the
                # applier writes ``source=one_time_purchase`` when it
                # creates the row, and the txn.entitlement_id pointer is
                # authoritative for "this grant's" entitlement.
                ent.status = EntitlementStatus.revoked
                ent.revoked_at = now
                ent.revoked_by_user_id = current_user.id
                ent.updated_at = now
                revoked_ent_id = ent.id
            else:
                left_intact = (
                    f"Linked entitlement source is {src!r} — not revoked "
                    "so pre-existing member access from a different source "
                    "is preserved."
                )
    else:
        # Bundle with >1 entitlement: applier never sets txn.entitlement_id.
        # We cannot reliably identify "just this grant's" entitlements without
        # additional linkage. Report so the Creator can act if needed.
        # (Note: single-Series options don't produce a PathwayEntitlement at
        # all, so this branch is silent for those — nothing to revoke.)
        left_intact = (
            "Bundle produced more than one Pathway entitlement or none — "
            "any remaining PathwayEntitlement rows were left in place. "
            "If a Pathway should be revoked, do it manually from People."
        )

    txn.status = PaymentTransactionStatus.cancelled
    existing_notes = txn.notes or ""
    if "cancelled" not in existing_notes.lower():
        txn.notes = f"{existing_notes} \u00b7 cancelled by correction".strip(" \u00b7")
    txn.updated_at = now
    db.commit()

    return ManualGrantCancelResponse(
        transaction_id=txn.id,
        revoked_access_passes=len(passes),
        revoked_entitlement_id=revoked_ent_id,
        entitlement_left_intact_reason=left_intact,
    )


def _parse_source_from_notes(notes: str | None) -> str:
    """Extract the source label from a ``Manual grant \u2014 {source}[: note]``
    notes string. Falls back to ``manual`` for legacy shapes."""
    if not notes:
        return "manual"
    lower = notes.lower()
    for kind in ("complimentary", "bank_transfer", "cash", "admin_grant"):
        if kind in lower:
            return kind
    return "manual"


def _parse_notes_body(notes: str | None) -> str | None:
    """Return the operator-supplied note (after the ``: `` separator),
    or None if the notes are just the prefix."""
    if not notes:
        return None
    _, sep, tail = notes.partition(":")
    if not sep:
        return None
    tail = tail.strip()
    # Strip trailing " · cancelled by correction" marker so a
    # re-edit doesn't accumulate it.
    tail = tail.split(" \u00b7 cancelled by correction")[0].strip()
    return tail or None


# ---------------------------------------------------------------------------
# Purchase preview — Stage 1B.1
# ---------------------------------------------------------------------------
#
# "How can members buy this?", answered for one experience from the
# Stage 1A resolver. Read-only, creator-only, and not a checkout path:
# the response carries no arrangement identifier, so nothing a member
# could act on round-trips through it.
#
# One endpoint for both kinds rather than one per kind. The ownership
# check, the cross-Collective refusal and the kind validation are the
# security-relevant parts, and having a single implementation of them
# means a single set of tests covers every kind rather than a set per
# kind that can drift apart.
#
# Deliberately NOT folded into ``GET .../pathways/{slug}`` or
# ``GET .../events/{id}``: those responses are read by list pages and
# several other callers, and a preview costs an Option/grant/schedule
# query that those callers would then pay for on every row.


class PurchasePreviewIncludedOut(BaseModel):
    """One experience an arrangement grants.

    ``kind`` is the grant vocabulary and is mapped to a label by the
    client — a creator never reads ``event_series``.
    """

    kind: str
    title: str | None = None


class PurchasePreviewArrangementOut(BaseModel):
    """One way to buy one experience.

    Price field names deliberately match the shared frontend schedule
    formatters (``frontend/src/lib/paymentPlan.ts``) so creator copy
    and member copy stay one implementation.
    """

    source: str
    name: str
    schedule_name: str | None = None
    schedule_type: str
    currency: str
    total_amount_cents: int | None = None
    upfront_amount_cents: int | None = None
    #: A deposit configured on the schedule that no billing code
    #: collects. Present so the preview can warn; never presented as
    #: the first charge.
    unsupported_upfront_amount_cents: int | None = None
    installment_amount_cents: int | None = None
    installment_count: int | None = None
    interval: str | None = None
    is_bundle: bool = False
    is_free: bool = False
    included: list[PurchasePreviewIncludedOut] = []
    #: Present so the preview can link to the Option editor; absent on
    #: a direct price, which has no Option behind it.
    payment_option_id: str | None = None
    #: After the live-platform overlay. What a member could complete.
    available_for_new_purchase: bool = False
    unavailable_reason: str | None = None
    #: Before the overlay. Whether the creator's own configuration is
    #: complete. The two differ for a configured arrangement the
    #: platform is not selling yet, and the client words that case
    #: differently — see ``creator_purchase_preview``.
    configured_available: bool = False
    blocked_by_platform: bool = False
    is_historical_source: bool = False


class PurchasePreviewOut(BaseModel):
    experience_kind: str
    experience_id: str
    title: str | None = None
    access_type: str | None = None
    has_purchasable_arrangement: bool = False
    arrangements: list[PurchasePreviewArrangementOut] = []


#: The kinds this endpoint serves. Gathering Series is omitted on
#: purpose: its editor already presents its Payment Options and
#: schedules clearly, and a second presentation there would be the
#: duplication Stage 1B.1 was told to avoid. Offerings are omitted
#: because their price is an auto-provisioned Option already shown on
#: their Pricing tab.
PURCHASE_PREVIEW_KINDS: dict[str, type] = {
    "pathway": Pathway,
    "gathering": Event,
}


@router.get(
    "/spaces/{slug}/purchase-preview/{kind}/{experience_id}",
    response_model=PurchasePreviewOut,
)
def purchase_preview(
    slug: str,
    kind: str,
    experience_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    """How members can currently buy one experience.

    Creator-only, and scoped twice: ``_get_managed_space`` proves the
    caller may manage this Collective, then the row must belong to that
    Collective. An id belonging to somebody else's Collective is a 404
    — the same answer as an id that does not exist, so the endpoint
    cannot be used to discover which ids are real.
    """
    space = _get_managed_space(slug, current_user, db)

    model = PURCHASE_PREVIEW_KINDS.get(kind)
    if model is None:
        raise HTTPException(
            status_code=404,
            detail="No purchase preview is available for that kind.",
        )

    row = (
        db.query(model)
        .filter(model.id == experience_id, model.space_id == space.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Not found.")

    from app.services.creator_purchase_preview import build_preview

    return build_preview(
        db, kind=kind, experience_row=row, space=space,
    ).as_dict()
