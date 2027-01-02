"""
/api/creator/* — routes for creator/admin users to manage their Spaces.

Permission model:
- All endpoints require role in ('creator', 'admin') via get_creator_user.
- Space-specific endpoints additionally verify the caller owns the space
  OR has a creator/moderator membership in that space.
"""

import json
import logging
import pathlib
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi.responses import StreamingResponse
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import false as sa_false, func, or_, text
from sqlalchemy.orm import Session, selectinload

from app.auth.dependencies import get_creator_user, get_verified_creator_user
from app.community.sanitize import sanitize_post_body
from app.community_care.shared import (
    has_active_creator_restriction,
    is_space_closed,
    is_space_frozen,
)
from app.core.config import settings
from app.core.public_url import public_app_url
from app.core.database import get_db
from app.services import finite_plan_lifecycle
from app.services import membership_removal
from app.services import membership_grant
from app.services import collective_membership_access
from app.spaces import membership_pricing
from app.spaces import pathway_visibility
from app.spaces import step_visibility
from app.services.creator_eligibility import is_eligible_creator
from app.services.streaming_upload import (
    EmptyUpload,
    UploadTooLarge,
    stream_to_temp,
)
from app.core.storage import (
    MAX_UPLOAD_BYTES,
    MEDIA_EXTENSION_MAP,
    StorageDeleteError,
    delete_file,
    delete_keys,
    save_file_streaming,
    save_media_file,
    save_media_file_streaming,
)
from app.creator._columns_media import columns_image_asset_columns
from app.creator.plan_config import (
    ALL_PLANS,
    ORGANISATION,
    PlanCapability,
    get_plan_capability,
)
from app.services.creator_paid_content import derived_has_paid_content
from app.services import space_invitation_create as _invite_create
from app.services.collective_welcome_emit import (
    emit_collective_welcome as _emit_collective_welcome,
    schedule_welcome as _schedule_welcome,
)
from app.services.collective_member_joined_emit import (
    emit_member_joined as _emit_member_joined,
    schedule_member_joined as _schedule_member_joined,
)
from app.creator.plan_guards import (
    CURRENT_SUBSCRIPTION_STATUSES,
    current_subscription_order,
    guard_active_collective_limit,
    guard_location_allowed,
    guard_member_allowance,
    guard_paid_offers_enabled,
    is_platform_owner as _is_platform_owner,
)
from app.creator.schemas import (
    RETIRED_PRICING_TYPES,
    MemberImportPreview,
    MemberImportResult,
    AboutBlockCreateRequest,
    AccessRequestOut,
    AddMemberRequest,
    RejoinPolicyResponse,
    RejoinPolicyRequest,
    RemovedMemberItem,
    RemoveMemberResponse,
    RemoveMemberRequest,
    AddMemberResponse,
    AttendanceUpdateRequest,
    CreatorBillingPortalResponse,
    CreatorBillingResponse,
    CreatorInvoiceOut,
    CreatorInvoicesResponse,
    CreatorPlanChangeRequest,
    CreatorSubscribeRequest,
    CreatorSubscribeResponse,
    SpaceBillingContextResponse,
    CreatorMemberItem,
    CreatorPaymentSetup,
    CreatorPaymentSummary,
    CreatorPaymentPlansAttentionCount,
    CreatorPaymentTransactionOut,
    TransactionConnectDetail,
    CreatorPlanOut,
    CreatorPurchasePlanSummary,
    CreatorSubscriptionOut,
    CreatorUsage,
    EntitlementOut,
    GrantEntitlementRequest,
    GrantPassRequest,
    GrantPassResponse,
    RevokeEntitlementRequest,
    AboutBlockReorderRequest,
    AboutBlockResponse,
    AboutBlockUpdateRequest,
    MemberBookingItem,
    MemberPathwayAccessItem,
    BookedMemberItem,
    BulkEventCreateResponse,
    EventCreateRequest,
    EventResponse,
    EventThumbnailReferenceRequest,
    EventUpdateRequest,
    ManualBookingRequest,
    MemberActivePassOut,
    RecurringBookingRequest,
    RecurringBookingResponse,
    RecurringBookingItem,
    PassSummary,
    InvitationCreateRequest,
    InvitationResponse,
    BlockMediaInfo,
    LibraryFolderCreateRequest,
    LibraryFolderResponse,
    LibraryFolderUpdateRequest,
    LibraryItem,
    LibraryFileInfo,
    LibraryLinkInfo,
    LibraryListResponse,
    MediaAssetResponse,
    MediaAssetUpdateRequest,
    PathwayCreateRequest,
    PathwayResponse,
    PathwayUpdateRequest,
    GatheringSeriesCreateRequest,
    GatheringSeriesResponse,
    GatheringSeriesSummary,
    GatheringSeriesUpdateRequest,
    GenerateSchedulesRequest,
    PaymentOptionCreateRequest,
    PaymentOptionResponse,
    PaymentOptionScheduleCreateRequest,
    PaymentOptionScheduleResponse,
    PaymentOptionScheduleUpdateRequest,
    PaymentOptionUpdateRequest,
    SeriesPaymentOptionCreateRequest,
    SeriesPaymentOptionUpdateRequest,
    ResourceCreateRequest,
    ResourcePathwayInfo,
    ResourceResponse,
    ResourceUpdateRequest,
    ResourceUsageReference,
    ResourceUsageResponse,
    MediaUsageReference,
    MediaUsageResponse,
    PostCreateRequest,
    PostManageResponse,
    PostUpdateRequest,
    ReorderRequest,
    SectionCreateRequest,
    SectionResponse,
    SectionUpdateRequest,
    SpaceCreateRequest,
    SpaceDetail,
    SpaceUpdateRequest,
    StepBlockCreateRequest,
    StepBlockReorderRequest,
    StepBlockResponse,
    StepBlockUpdateRequest,
    StepCreateRequest,
    StepResourceCreateRequest,
    StepResourceResponse,
    StepResourceUpdateRequest,
    StepResponse,
    PublishAllStepsResponse,
    StepUpdateRequest,
    slugify,
    AccessPassAdminOut,
)
from app.models.access_pass import AccessPass, AccessPassStatus
from app.models.offering import Offering
from app.models.creator_billing import (
    CreatorPlan,
    CreatorSubscription,
    CreatorSubscriptionStatus,
)
from app.models.payment import PaymentTransaction, PaymentTransactionStatus, PaymentTransactionType, PayoutStatus
from app.models.payment_option import PaymentOption
from app.models.payment_option_schedule import PaymentOptionSchedule
from app.models.platform import (
    BookingStatus,
    EntitlementSource,
    EntitlementStatus,
    PathwayEntitlement,
    CommunityPost,
    PostComment,
    CreatorMediaAsset,
    Enrollment,
    Event,
    EventBooking,
    EventSeries,
    LibraryFolder,
    ManualMember,
    ManualMemberStatus,
    ManualMemberPathwayAccess,
    Pathway,
    PathwayAboutBlock,
    PathwaySection,
    PathwayStep,
    PathwayStepBlock,
    PathwayStepManualRelease,
    Space,
    SpaceAccessRequest,
    SpaceInvitation,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceResource,
    space_resource_pathways,
    SpaceRole,
    SpaceStatus,
    StepBlockType,
    StepProgress,
    StepResource,
)
from app.models.purchase_plan import PurchasePlan
from app.models.user import User
from app.spaces import home_config as home_config_module
from app.services.banner_image_validator import (
    BannerImageValidationError,
    validate_banner_image_url,
)
from app.services.button_validator import (
    ButtonValidationError,
    normalise_button_style,
    normalise_new_tab,
    validate_button_text,
    validate_button_url,
)
from app.services.content_url import (
    ContentUrlError,
    validate_media_url,
    validate_nav_url,
)
from app.services.embed_validator import EmbedValidationError, extract_and_validate_embed_url
from app.services.gathering_fields import shared_event_fields
from app.services.gathering_types import normalise_access_type
from app.comms.rollout import schedule_routing_if_needed
from app.services.notification_service import trigger_new_step
from app.services.pathway_announcement import (
    ANNOUNCEMENT_EVENT as PATHWAY_ANNOUNCEMENT_EVENT,
    announce_if_newly_available,
    is_member_visible,
)
from app.services import activity_producers
from app.services import pathway_direct_offer as _direct_offer
from app.services.schedule_validation import (
    apply_recurring_derivations,
    apply_recurring_update_derivations,
    reject_unsupported_upfront_amount,
    validate_recurring_installments_payload,
)
from app.spaces.schemas import SpaceSummary

from app.services import collective_membership_emit as _cmem_emit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/creator", tags=["creator"])


def _to_utc_aware(dt: datetime) -> datetime:
    """Normalise a datetime to UTC-aware.

    Naive values are treated as UTC — matches the app-wide storage
    convention (``DateTime(timezone=False)`` columns hold UTC values
    with the tzinfo stripped). Used by any code path that mixes
    incoming Pydantic-parsed datetimes (which may or may not carry a
    ``Z`` suffix) with timezone arithmetic.
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Permission helpers
# ---------------------------------------------------------------------------

def _space_detail_response(
    space: Space, db: Session, *, viewer: User | None = None,
) -> dict:
    """Build a SpaceDetail-compatible dict with derived_has_paid_internal_content
    injected. Also hydrates the Atlas v1.2 identity fields (Location + Colour
    Palette + atmosphere/identity/welcome) so the frontend can drive the
    Collective Home panel and the palette-based theme without a second call.

    Discovery pillar: also hydrates ``primary_place`` from the linked
    SpacePlace row so the Place & Feel tab can render the current
    Geographic Location.
    """
    from app.models.platform import Location, ColourStory
    from app.models.place import Place, SpacePlace
    data = SpaceDetail.model_validate(space).model_dump()
    # Resolved rather than raw: the panel must show the policy actually
    # in force, which for an unconfigured Collective is the platform
    # default, not an empty object. ``area_policy_options`` tells the
    # panel which areas to offer and with which choices, so the
    # vocabulary lives in one place instead of being retyped in TSX.
    from app.spaces import area_policies as _area_policies
    data["area_policies"] = _area_policies.resolve_policies(space.area_policies)
    data["area_policy_options"] = {
        area: list(_area_policies.AREA_ALLOWED[area])
        for area in _area_policies.CONFIGURABLE_AREAS
    }
    # Whether this creator may use Offerings in *this* Collective —
    # the master switch AND the pilot allow-list, answered by the same
    # ``offering_pilot.offerings_available_for`` predicate that
    # ``area_access.resolve_area_access`` already uses to drop the
    # member-side Offerings area. One authority, two surfaces.
    #
    # Derived rather than stored, and per-Collective rather than
    # global: Creator Studio asks this for the Collective the creator
    # currently has selected, so switching Collectives re-answers it.
    # The sidebar hides its Offerings entry when this is false, which
    # is what stops a non-pilot creator entering a workflow whose
    # every write would 404. The 404s themselves are unchanged — this
    # field only lets the UI stop offering a door that was already
    # locked.
    from app.services import offering_pilot as _offering_pilot
    data["offerings_available"] = _offering_pilot.offerings_available_for(space)
    data['derived_has_paid_internal_content'] = _derived_has_paid_content(space.id, db)
    # The transition, as the creator needs to read it: the day they
    # chose in their Collective's own timezone, and how many people
    # that day would currently affect.
    #
    # The count is skipped entirely unless membership is paid. A free
    # Collective has no transition to describe, and this response is
    # built on every Creator Studio space fetch — so the common case
    # pays nothing for a field it would always read as zero.
    data['paid_membership_effective_on'] = (
        membership_pricing.transition_date_in_timezone(
            space.paid_membership_effective_at, space.timezone,
        )
    )
    data['members_needing_subscription'] = (
        len(collective_membership_access.members_without_agreement(
            db, space=space,
        ))
        if membership_pricing.is_paid_membership(space.pricing_type)
        else 0
    )
    data['location_id'] = space.location_id
    data['atmosphere_keys'] = list(space.atmosphere_keys or [])
    data['identity_statement'] = space.identity_statement
    data['welcome_message'] = space.welcome_message
    data['colour_palette_key'] = space.colour_story_key
    # Hydrate Location
    if space.location_id:
        loc = db.query(Location).filter(Location.id == space.location_id).first()
        if loc:
            data['location'] = {
                "id": loc.id,
                "key": loc.key,
                "name": loc.name,
                "description": loc.description,
                "hero_artwork_url": loc.hero_artwork_url,
                # Carried because the shared header-image rule reads
                # it. ``CollectiveArtworkHeader`` has always listed it
                # in its fallback chain, and it was never in this
                # payload — so that step of the chain could not fire
                # in Creator Studio.
                "thumbnail_artwork_url": loc.thumbnail_artwork_url,
                # Long-form Atlas Entry, sourced from World Management.
                # Read-only in Creator Studio — the Atlas Entry helps a
                # Creator understand the feeling and story of their
                # chosen island, but never becomes something they
                # manage. Editing lives in /admin/atlas.
                "atlas_entry": loc.atlas_entry,
            }
    # The one image rule, answered server-side.
    #
    # Every surface asked this question itself, nine different ways,
    # which is how a creator's banner came to appear nowhere. Resolved
    # here from the Location just hydrated above so Creator Studio and
    # the member pages read the same answer. Location artwork is read,
    # never written — World Artwork is untouched.
    from app.services.collective_header_image import (
        header_image_for_space,
        normalise_preference,
    )

    data["header_image_preference"] = normalise_preference(
        space.header_image_preference,
    )
    _loc_for_image = data.get("location") or {}
    data["header_image_url"] = header_image_for_space(
        space,
        type("_Loc", (), {
            "hero_artwork_url": _loc_for_image.get("hero_artwork_url"),
            "thumbnail_artwork_url": _loc_for_image.get("thumbnail_artwork_url"),
        })(),
    )

    # Hydrate Colour Palette
    if space.colour_story_key:
        cs = db.query(ColourStory).filter(ColourStory.key == space.colour_story_key).first()
        if cs:
            data['colour_palette'] = {"key": cs.key, "name": cs.name, "palette": cs.palette}
    # Hydrate Place & Feel — Geographic Location (nullable; only set
    # once a Creator has picked one).
    data['connection_style'] = space.connection_style
    link = db.query(SpacePlace).filter(SpacePlace.space_id == space.id).first()
    if link is not None:
        place = db.query(Place).filter(Place.id == link.place_id).first()
        if place is not None:
            data['primary_place'] = {
                "id": place.id,
                "slug": place.slug,
                "name": place.name,
                "region": place.region,
                "country_code": place.country_code,
            }
    # Ownership, for the surfaces where owner and moderator must be
    # told apart. Defaults to False when no viewer is passed, which is
    # the safe direction: a caller that forgets gets the lesser
    # capability, never the greater one.
    data["is_owner"] = bool(
        viewer is not None and space.creator_id == viewer.id
    )
    return data


# ``_derived_has_paid_content`` now lives in
# ``app.services.creator_paid_content`` so the complimentary-grant
# expiry reconciler can ask the same question through the same
# primitive. Re-exported under its original private name: this module's
# callers, and the 33 tests in ``test_creator_derived_paid_content.py``,
# import it from here.
_derived_has_paid_content = derived_has_paid_content


def _ensure_creator_write_allowed(user: User, space: Space, db: Session) -> None:
    """Refuse a creator-side write when Community Care has restricted
    the creator, frozen the collective, or closed it.

    Admins bypass restriction/freeze so caretaker triage and reversal
    can proceed; closure is terminal and blocks even admin writes on
    the collective's ordinary content (closure is not "reversed" —
    that would need a new case with its own resolution).
    """
    if is_space_closed(space):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This collective has been closed.",
        )
    if user.role == "admin":
        return
    if is_space_frozen(space):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This collective is temporarily paused by Fresh Collective.",
        )
    if has_active_creator_restriction(db, user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your creator functions are temporarily restricted by Fresh Collective.",
        )


def _get_managed_space(slug: str, user: User, db: Session) -> Space:
    """Return the Space if the user owns it or is a creator/moderator.

    Platform admins do not get automatic creator rights over other creators'
    collectives here — for cross-collective oversight, use the admin portal
    (`/admin/...`). Creator Studio treats admins like any other creator.
    """
    space = db.query(Space).filter(Space.slug == slug).first()
    if not space:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Space not found.")

    is_owner = space.creator_id == user.id
    if not is_owner:
        mem = (
            db.query(SpaceMembership)
            .filter(
                SpaceMembership.space_id == space.id,
                SpaceMembership.user_id == user.id,
                SpaceMembership.role.in_(["creator", "moderator"]),
                SpaceMembership.status == "active",
            )
            .first()
        )
        if not mem:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to manage this Space.",
            )
    return space


def _get_pathway(space: Space, pathway_slug: str, db: Session) -> Pathway:
    pathway = (
        db.query(Pathway)
        .filter(Pathway.space_id == space.id, Pathway.slug == pathway_slug)
        .first()
    )
    if not pathway:
        raise HTTPException(status_code=404, detail="Pathway not found.")
    return pathway


def _get_gathering_series(space: Space, series_slug: str, db: Session) -> EventSeries:
    series = (
        db.query(EventSeries)
        .filter(EventSeries.space_id == space.id, EventSeries.slug == series_slug)
        .first()
    )
    if not series:
        raise HTTPException(status_code=404, detail="Gathering Series not found.")
    return series


def _validate_series_id_for_space(
    series_id: str | None, space: Space, db: Session,
) -> str | None:
    """Resolve an incoming Gathering Series id against the given
    Space. Returns the id verbatim when it matches a series in this
    space; returns None when the caller passed None; raises 400 when
    the id references a series in a different space or doesn't exist.

    Reused by event create + bulk create + update so the same
    ownership rule applies wherever an Event can be attached to a
    Series.
    """
    if series_id is None:
        return None
    series = (
        db.query(EventSeries)
        .filter(EventSeries.id == series_id, EventSeries.space_id == space.id)
        .first()
    )
    if not series:
        raise HTTPException(
            status_code=400,
            detail="Gathering Series not found in this Collective.",
        )
    return series.id


def _enforce_series_pass_invariant(
    resulting_access_type: str | None,
    resulting_series_id: str | None,
) -> None:
    """Reject any Event state where ``booking_access_type`` is
    ``'included_with_series'`` but ``series_id`` is null.

    Called after resolving the FINAL post-update values so a caller
    can, in a single PATCH, change the access type away from Series
    pass AND clear the series id — that combination is fine because
    the resulting access type is no longer ``included_with_series``.
    The invariant only rejects the invalid pairing itself.
    """
    from app.services.gathering_types import normalise_access_type as _norm
    if _norm(resulting_access_type) == "included_with_series" and not resulting_series_id:
        raise HTTPException(
            status_code=400,
            detail=(
                "\"Included with a Series pass\" requires the Gathering to "
                "belong to a Gathering Series. Either attach it to a Series "
                "or change the access type."
            ),
        )


def _unique_slug(base: str, existing: list[str]) -> str:
    slug = base
    counter = 2
    while slug in existing:
        slug = f"{base}-{counter}"
        counter += 1
    return slug


def _pathway_slug(space: Space, title: str, exclude_id: str | None, db: Session) -> str:
    existing = [
        p.slug for p in db.query(Pathway.slug)
        .filter(Pathway.space_id == space.id, Pathway.id != exclude_id)
        .all()
    ]
    return _unique_slug(slugify(title), existing)


def _step_slug(pathway: Pathway, title: str, exclude_id: str | None, db: Session) -> str:
    existing = [
        s.slug for s in db.query(PathwayStep.slug)
        .filter(PathwayStep.pathway_id == pathway.id, PathwayStep.id != exclude_id)
        .all()
    ]
    return _unique_slug(slugify(title), existing)


def _get_step(pathway: Pathway, step_slug: str, db: Session) -> PathwayStep:
    step = db.query(PathwayStep).filter(
        PathwayStep.pathway_id == pathway.id,
        PathwayStep.slug == step_slug,
    ).first()
    if not step:
        raise HTTPException(status_code=404, detail="Step not found.")
    return step


def _get_resource(step: PathwayStep, resource_id: str, db: Session) -> StepResource:
    resource = db.query(StepResource).filter(
        StepResource.id == resource_id,
        StepResource.step_id == step.id,
    ).first()
    if not resource:
        raise HTTPException(status_code=404, detail="Resource not found.")
    return resource


def _normalise_banner_image(raw: str | None) -> str | None:
    """Validate a banner_image_url field; raise HTTPException(400) on rejection."""
    try:
        return validate_banner_image_url(raw)
    except BannerImageValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _normalise_button_fields(patch: dict) -> dict:
    """
    Validate and normalise the fields used by `button` blocks.

    Required fields (`embed_url`, `label`) are only validated when the
    creator has actually entered values — empty/null is accepted so that
    a stub button block can be created from the Add-block menu and
    configured later in the edit form. Style and new-tab markers are
    always normalised because they have safe defaults.
    """
    try:
        if patch.get("embed_url"):
            patch["embed_url"] = validate_button_url(patch["embed_url"])
        if patch.get("label"):
            patch["label"] = validate_button_text(patch["label"])
        if "caption" in patch:
            patch["caption"] = normalise_button_style(patch["caption"])
        if "content" in patch:
            patch["content"] = normalise_new_tab(patch["content"])
    except ButtonValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return patch


# ---------------------------------------------------------------------------
# Billing
# ---------------------------------------------------------------------------

def _creator_plan_out(plan: CreatorPlan | None, capability: PlanCapability | None) -> CreatorPlanOut:
    """Merge a DB `CreatorPlan` row and the capability record from
    `plan_config` into the API shape. Either side may be missing:

      - `plan=None, capability=Organisation` — Organisation is not stored in
        the DB; the response synthesises the card from capability alone.
      - `plan=<row>, capability=None` — the DB has a plan slug this codebase
        doesn't know about. Legacy row — fall back to DB values and empty
        capability defaults.

    Never invent numeric values. Missing → None; `to be defined` is the
    frontend's responsibility to display."""
    if plan is not None:
        plan_id = plan.id
        name = plan.name
        slug = plan.slug
        description = plan.description
        monthly_price_cents = plan.monthly_price_cents
        currency = plan.currency
        transaction_fee_basis_points = plan.transaction_fee_basis_points
        collective_limit = plan.collective_limit
        pathway_limit = plan.pathway_limit
        media_storage_limit_mb = plan.media_storage_limit_mb
        creator_admin_seat_limit = plan.creator_admin_seat_limit
    elif capability is not None:
        plan_id = f"synthetic-{capability.slug}"
        name = capability.display_name
        slug = capability.slug
        description = capability.positioning
        monthly_price_cents = capability.monthly_price_cents
        currency = capability.currency
        transaction_fee_basis_points = capability.transaction_fee_basis_points
        collective_limit = capability.active_collective_limit
        pathway_limit = None
        media_storage_limit_mb = capability.storage_allowance_mb
        creator_admin_seat_limit = capability.caretaker_limit_per_collective
    else:
        raise ValueError("Both plan and capability were None.")

    cap = capability
    return CreatorPlanOut(
        id=plan_id,
        name=name,
        slug=slug,
        description=description,
        monthly_price_cents=monthly_price_cents,
        currency=currency,
        transaction_fee_basis_points=transaction_fee_basis_points,
        collective_limit=collective_limit,
        pathway_limit=pathway_limit,
        media_storage_limit_mb=media_storage_limit_mb,
        creator_admin_seat_limit=creator_admin_seat_limit,
        tagline=cap.tagline if cap else "",
        positioning=cap.positioning if cap else "",
        active_collective_limit=cap.active_collective_limit if cap else collective_limit,
        member_allowance_per_collective=cap.member_allowance_per_collective if cap else None,
        pooled_member_allowance=cap.pooled_member_allowance if cap else None,
        caretaker_limit_per_collective=cap.caretaker_limit_per_collective if cap else None,
        storage_allowance_mb=cap.storage_allowance_mb if cap else media_storage_limit_mb,
        location_scope=cap.location_scope if cap else "atlas_full",
        analytics_level=cap.analytics_level if cap else "basic",
        paid_offers_enabled=cap.paid_offers_enabled if cap else False,
        pathways_enabled=cap.pathways_enabled if cap else False,
        gatherings_enabled=cap.gatherings_enabled if cap else False,
        resources_enabled=cap.resources_enabled if cap else False,
        automations_enabled=cap.automations_enabled if cap else False,
        commercial_use=cap.commercial_use if cap else False,
        approval_required=cap.approval_required if cap else False,
        is_self_service=cap.is_self_service if cap else True,
        is_purchasable=cap.is_purchasable if cap else True,
        card_headline=cap.card_headline if cap else "",
        card_features=list(cap.card_features) if cap else [],
    )


# Canonical display order: Community → Creator → Pro → Organisation.
_PLAN_ORDER = {p.slug: i for i, p in enumerate(ALL_PLANS)}


@router.get("/billing", response_model=CreatorBillingResponse)
def get_creator_billing(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> CreatorBillingResponse:
    """
    Return billing state for the authenticated user.

    Two account types are supported:

    - Platform Owner (`role='admin'`): NOT on any creator subscription plan.
      `current_plan`, `subscription`, and `available_plans` are omitted
      (None / empty). Usage counts are returned but there is no limit to
      compare them against. Transaction fees do not apply. This is the
      canonical architecture — Platform Owner is a distinct account type
      that sits alongside the Creator plans (Free / Plus / Pro), not on top
      of them.

    - Creator (`role='creator'`): on a creator subscription plan (Free by
      default). `current_plan`, `subscription`, `available_plans` populated.
    """

    is_platform_owner = current_user.role == "admin"

    # Usage: count all non-archived spaces this user manages (owns directly
    # OR holds creator/moderator membership in). This matches what the
    # Creator Studio sidebar lists so both show the same number. Archived
    # spaces do not count toward any creator plan limit. Draft collectives
    # do count toward creator plan limits because they still occupy
    # creator capacity. For platform owners, this number is displayed but
    # never compared against a limit.
    _owned_ids: set[str] = {
        row[0]
        for row in db.query(Space.id)
        .filter(
            Space.creator_id == current_user.id,
            Space.status.notin_(["archived"]),
        )
        .all()
    }
    _member_ids: set[str] = {
        row[0]
        for row in db.query(SpaceMembership.space_id)
        .join(Space, Space.id == SpaceMembership.space_id)
        .filter(
            SpaceMembership.user_id == current_user.id,
            SpaceMembership.role.in_(["creator", "moderator"]),
            SpaceMembership.status == "active",
            Space.status.notin_(["archived"]),
        )
        .all()
    }
    managed_space_ids = _owned_ids | _member_ids
    collectives_used = len(managed_space_ids)

    creator_space_ids = list(managed_space_ids)
    pathways_used = (
        db.query(func.count(Pathway.id))
        .filter(Pathway.space_id.in_(creator_space_ids))
        .scalar()
    ) if creator_space_ids else 0

    usage = CreatorUsage(
        collectives_used=collectives_used,
        pathways_used=pathways_used,
        media_storage_used_mb=None,  # TODO: sum media asset file sizes when tracked
    )

    # Look up any active/trialing subscription BEFORE branching on
    # role. An admin who has been granted a Creator Plan (e.g. Fresh
    # Collective's founder on Founding Creator) must see that plan
    # reflected truthfully — not the historical "Platform Owner —
    # no plan attached" copy, which contradicts the DB.
    subscription = (
        db.query(CreatorSubscription)
        .filter(
            CreatorSubscription.user_id == current_user.id,
            # ``past_due`` is included so the Billing page can render
            # the creator's plan card + the grace-warning banner
            # during the 7-day Fresh Collective grace window. Without
            # this, past_due creators saw a misleading "your plan is
            # not configured" empty state and the banner code was
            # unreachable. The grace-expiry cron flips
            # ``past_due → unpaid``; ``unpaid`` remains excluded so
            # the Billing page correctly falls back to the empty-
            # state card at that boundary. See the 2026-09-17
            # grace-lifecycle audit.
            CreatorSubscription.status.in_(CURRENT_SUBSCRIPTION_STATUSES),
        )
        # Same precedence the guards use, so Billing never describes a
        # different plan from the one being enforced.
        .order_by(*current_subscription_order())
        .first()
    )

    # ``creator_billing_connected`` reflects real state — an active
    # Stripe-paid subscription is "connected". Manual grants
    # (Founding Creator, admin-comped Community) have nothing to
    # bill, so the frontend renders "Not required" for those via a
    # separate branch on the plan itself. Post-2026-09-16 fix
    # (previously hardcoded False, misrepresenting live paid subs).
    creator_billing_connected = bool(
        subscription is not None
        and subscription.source == "stripe_paid"
        and subscription.stripe_subscription_id
    )
    payment_setup = CreatorPaymentSetup(
        creator_billing_connected=creator_billing_connected,
        member_payments_connected=settings.stripe_enabled,
        stripe_connect_connected=False,
        stripe_test_mode=bool(
            settings.stripe_secret_key
            and settings.stripe_secret_key.startswith("sk_test_")
        ),
    )

    # Platform Owner branch — same as before for admins WITHOUT an
    # active sub. Admins WITH an active sub fall through and are
    # handled by the creator branch below (with is_platform_owner
    # still True on the response, so the frontend can surface the
    # inherent platform-owner privileges separately from the plan).
    if is_platform_owner and subscription is None:
        return CreatorBillingResponse(
            current_plan=None,
            subscription=None,
            usage=usage,
            available_plans=[],
            payment_setup=payment_setup,
            is_platform_owner=True,
            has_active_plan=True,           # platform owner always transacts
            plan_permits_paid_offers=True,  # platform owner always permitted
        )

    # Creator branch (also covers admin-with-active-sub — the
    # subscription is authoritative for plan display, and
    # ``is_platform_owner`` on the response reflects the caller's
    # role independently).
    db_plans = (
        db.query(CreatorPlan)
        .filter(CreatorPlan.is_active.is_(True))
        .all()
    )
    # With no active subscription, which plan is the creator actually on?
    #
    # The guards answer this already: ``plan_guards.resolve_creator_plan``
    # falls back to the cheapest active plan — Community — so a creator
    # with no subscription row is enforced as a Community creator. This
    # display used to disagree, reporting has_active_plan=False and
    # rendering an orange "your plan has not been configured yet /
    # contact Fresh Collective" warning. For two now-ordinary states
    # that is simply wrong: a self-serve Community creator who never had
    # a subscription row, and a creator whose finite complimentary grant
    # expired and returned them to Community.
    #
    # The one case that genuinely *is* unconfigured is a payment
    # problem: a Stripe subscription that lapsed to ``unpaid`` after its
    # grace window. That keeps the warning, because paid checkout really
    # is blocked and an admin really does need to act.
    #
    # This only changes what the page *says*. Paid checkout is gated by
    # ``_resolve_fee_bps_for_creator`` / ``NoActiveCreatorPlanError``,
    # which runs its own subscription query and never consults
    # ``has_active_plan``.
    current_plan_row = subscription.plan if subscription else None
    if current_plan_row is None:
        lapsed_unpaid = (
            db.query(CreatorSubscription.id)
            .filter(
                CreatorSubscription.user_id == current_user.id,
                CreatorSubscription.status == CreatorSubscriptionStatus.unpaid,
            )
            .first()
        )
        if lapsed_unpaid is None:
            current_plan_row = next(
                (p for p in db_plans if p.slug == "community"), None,
            )
    current_capability = (
        get_plan_capability(current_plan_row.slug) if current_plan_row else None
    )

    if subscription:
        pending_plan_slug: str | None = None
        if subscription.pending_downgrade_plan_id:
            pending_plan = (
                db.query(CreatorPlan)
                .filter(CreatorPlan.id == subscription.pending_downgrade_plan_id)
                .first()
            )
            pending_plan_slug = pending_plan.slug if pending_plan else None
        sub_out = CreatorSubscriptionOut(
            id=subscription.id,
            status=subscription.status.value if hasattr(subscription.status, "value") else str(subscription.status),
            starts_at=subscription.starts_at,
            ends_at=subscription.ends_at,
            stripe_connected=bool(subscription.stripe_subscription_id),
            source=subscription.source,
            grant_reason=subscription.grant_reason,
            current_period_end=subscription.current_period_end,
            cancel_at_period_end=subscription.cancel_at_period_end,
            grace_expires_at=subscription.grace_expires_at,
            pending_downgrade_plan_slug=pending_plan_slug,
            pending_downgrade_effective_at=subscription.pending_downgrade_effective_at,
        )
    else:
        sub_out = None

    # Merge DB rows with capability records. Community/Creator/Pro come
    # from DB (real plans users can subscribe to). Organisation is added as
    # a synthetic entry so the pricing UI can render its "Talk to us" card
    # without inserting a fake subscribable plan into the database.
    # Non-purchasable plans (Founding Creator, Organisation) are still
    # returned here so the current-plan lookup can find them if the
    # caller happens to be on one — the frontend filters is_purchasable
    # before rendering the self-service plan-picker cards.
    db_out = [
        _creator_plan_out(row, get_plan_capability(row.slug))
        for row in db_plans
    ]
    org_out = _creator_plan_out(None, ORGANISATION)
    available_out = sorted(
        [*db_out, org_out],
        key=lambda p: _PLAN_ORDER.get(p.slug, 999),
    )

    return CreatorBillingResponse(
        current_plan=(
            _creator_plan_out(current_plan_row, current_capability)
            if current_plan_row else None
        ),
        subscription=sub_out,
        usage=usage,
        available_plans=available_out,
        payment_setup=payment_setup,
        # Faithful to the caller's role. An admin with an active
        # Creator Plan is BOTH a platform owner AND on that plan;
        # the response reports both so the frontend can render the
        # real plan card while still signalling admin privileges
        # separately if it wishes.
        is_platform_owner=is_platform_owner,
        # Admin always transacts (fee=0 on any Space they own by
        # virtue of platform-owned bypass, and any plan they're
        # assigned resolves normally). ``has_active_plan`` reflects
        # whether the subscription is truthy — admins without a sub
        # already took the early-return branch above and get True
        # there, so this branch only sees admins WITH a sub.
        has_active_plan=(current_plan_row is not None) or is_platform_owner,
        plan_permits_paid_offers=(
            current_capability.paid_offers_enabled if current_capability
            else is_platform_owner
        ),
    )


# ---------------------------------------------------------------------------
# Creator subscription checkout / portal / lifecycle
# ---------------------------------------------------------------------------


def _resolve_active_creator_subscription(
    user: User, db: Session,
) -> CreatorSubscription:
    """Return the creator's active/trialing/past_due Stripe-backed
    subscription or raise 409. Used by every lifecycle endpoint below
    that requires an existing Stripe sub to act on."""
    sub = (
        db.query(CreatorSubscription)
        .filter(
            CreatorSubscription.user_id == user.id,
            CreatorSubscription.source == "stripe_paid",
            CreatorSubscription.stripe_subscription_id.is_not(None),
            CreatorSubscription.status.in_([
                CreatorSubscriptionStatus.active,
                CreatorSubscriptionStatus.trialing,
                CreatorSubscriptionStatus.past_due,
            ]),
        )
        .first()
    )
    if sub is None:
        raise HTTPException(
            status_code=409,
            detail="No active Stripe subscription — start one via /billing/subscribe first.",
        )
    return sub


def _public_app_url() -> str:
    """Public origin for Stripe redirect URLs. Thin alias for the
    canonical helper, kept because several call sites below read
    better with it."""
    return public_app_url()



def _store_media_upload(
    file: UploadFile, original_name: str, mime_type: str, space_slug: str,
) -> tuple[str, str, str, str, int]:
    """Receive a Media Library upload on disk and store it, streaming.

    Shared by the Media Library and Collective-resource handlers, which
    had identical bodies. The per-type ceiling is read from
    ``MEDIA_EXTENSION_MAP`` **before** the copy starts, so an oversized
    video is abandoned part-way instead of being written out in full and
    measured afterwards.

    An unknown extension gets the limit check it would have had anyway
    from ``save_media_file_streaming``; passing the global maximum here
    just means the refusal comes from the one place that owns the
    allow-list message.
    """
    ext = pathlib.Path(original_name).suffix.lower()
    _kind, max_bytes = MEDIA_EXTENSION_MAP.get(ext, ("other", MAX_UPLOAD_BYTES))
    try:
        with stream_to_temp(file, max_bytes=max_bytes) as spooled:
            return save_media_file_streaming(
                spooled.path, original_name, mime_type, space_slug,
            )
    except UploadTooLarge:
        mb = max_bytes // (1024 * 1024)
        raise ValueError(f"File exceeds the {mb} MB limit.")
    except EmptyUpload:
        raise ValueError("That file is empty.")


@router.post(
    "/billing/subscribe",
    response_model=CreatorSubscribeResponse,
)
def start_creator_subscription(
    body: CreatorSubscribeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> CreatorSubscribeResponse:
    """Begin a Stripe subscription checkout for the caller.

    Refuses when:
      * ``settings.stripe_secret_key`` is unset (503);
      * the target plan is not purchasable (Community, Founding
        Creator, Organisation — 403);
      * the required Stripe Price env var is missing (503);
      * caller already has an active/past_due Stripe subscription on
        the SAME plan (409).

    Returns a one-shot Stripe Checkout Session URL. Activation of the
    resulting CreatorSubscription happens only on ``invoice.paid``
    — see ``webhooks/creator_billing_handlers.py``.
    """
    if not settings.stripe_enabled:
        raise HTTPException(
            status_code=503,
            detail="Stripe payments are not configured on this server.",
        )

    from app.services import stripe_creator_billing as _scb
    plan = (
        db.query(CreatorPlan)
        .filter(CreatorPlan.slug == body.plan_slug, CreatorPlan.is_active.is_(True))
        .first()
    )
    if plan is None:
        raise HTTPException(status_code=404, detail=f"Plan '{body.plan_slug}' not found.")
    capability = get_plan_capability(plan.slug)
    if capability is None or not capability.is_purchasable:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Plan '{body.plan_slug}' is not available for self-service "
                "subscription. Contact Fresh Collective for assignment."
            ),
        )

    # Reject "start" against a plan the caller is already on. Upgrade
    # / downgrade / cancellation each have their own endpoint.
    existing = (
        db.query(CreatorSubscription)
        .filter(
            CreatorSubscription.user_id == current_user.id,
            CreatorSubscription.source == "stripe_paid",
            CreatorSubscription.creator_plan_id == plan.id,
            CreatorSubscription.status.in_([
                CreatorSubscriptionStatus.active,
                CreatorSubscriptionStatus.trialing,
                CreatorSubscriptionStatus.past_due,
            ]),
        )
        .first()
    )
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"You are already subscribed to the {plan.name} plan. "
                "Use Manage billing to update your card or cancel."
            ),
        )

    # Keep the rest of a complimentary term. If this creator holds a
    # finite complimentary grant that has not yet ended, the paid
    # subscription starts with a trial running to that date, so the
    # first charge lands when the free period genuinely finishes rather
    # than the moment they elect. ``resolve_deferred_trial_end`` returns
    # None when there is nothing to defer — no grant, or the term has
    # already passed into grace, where immediate billing is the agreed
    # behaviour.
    comp_grant = (
        db.query(CreatorSubscription)
        .filter(
            CreatorSubscription.user_id == current_user.id,
            CreatorSubscription.source == "manual_grant",
            CreatorSubscription.status.in_([
                CreatorSubscriptionStatus.active,
                CreatorSubscriptionStatus.trialing,
            ]),
            CreatorSubscription.ends_at.is_not(None),
        )
        .order_by(CreatorSubscription.ends_at.desc())
        .first()
    )
    trial_end = _scb.resolve_deferred_trial_end(
        comp_grant.ends_at if comp_grant else None,
    )

    try:
        session = _scb.create_checkout_session(
            user=current_user,
            plan=plan,
            success_url=f"{_public_app_url()}/creator-studio/billing?activated=1",
            cancel_url=f"{_public_app_url()}/creator-studio/billing?cancelled=1",
            db=db,
            trial_end=trial_end,
        )
    except _scb.StripeCreatorBillingConfigError as exc:
        # Missing env-var Price ID. Fail-safe 503 — never proceed
        # against a placeholder ID.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except _scb.PlanNotSubscribableError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # Disclose the real first billing date: it can be later than the
    # creator's complimentary end date when Stripe's 48-hour floor
    # pushes it out, and the UI must never promise a date we are not
    # using.
    return CreatorSubscribeResponse(
        checkout_url=session["url"],
        first_billing_at=trial_end,
    )


@router.post(
    "/billing/portal-session",
    response_model=CreatorBillingPortalResponse,
)
def create_billing_portal_session(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> CreatorBillingPortalResponse:
    """Return a one-shot Stripe Customer Portal URL for the caller to
    update card / view invoices / cancel."""
    if not settings.stripe_enabled:
        raise HTTPException(
            status_code=503,
            detail="Stripe payments are not configured on this server.",
        )
    sub = _resolve_active_creator_subscription(current_user, db)
    if not sub.stripe_customer_id:
        raise HTTPException(
            status_code=409,
            detail="Your subscription has no Stripe Customer id yet — retry after your first successful payment.",
        )
    from app.services import stripe_creator_billing as _scb
    portal = _scb.create_portal_session(
        customer_id=sub.stripe_customer_id,
        return_url=f"{_public_app_url()}/creator-studio/billing",
    )
    return CreatorBillingPortalResponse(portal_url=portal["url"])


@router.get(
    "/billing/invoices",
    response_model=CreatorInvoicesResponse,
)
def list_creator_billing_invoices(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> CreatorInvoicesResponse:
    """List Stripe-issued invoices for the caller's Creator
    subscription. Empty list + ``billed_via_stripe=False`` when the
    caller has no live Stripe subscription (Founding Creator,
    Community, no plan) — the frontend uses that flag to render a
    truthful "not applicable" state.

    Deliberately filtered by the caller's own ``stripe_subscription_id``
    so member finite-plan invoices (which live on different Stripe
    subscriptions on the same Stripe Customer, if any) cannot leak
    into Creator Studio Billing History.

    Read-only — no DB mutation. Returns 503 if Stripe is not
    configured; the caller renders "unavailable" and offers Manage
    Billing (Portal) as a fallback surface.
    """
    if not settings.stripe_enabled:
        raise HTTPException(
            status_code=503,
            detail="Stripe payments are not configured on this server.",
        )
    sub = (
        db.query(CreatorSubscription)
        .filter(
            CreatorSubscription.user_id == current_user.id,
            CreatorSubscription.source == "stripe_paid",
            CreatorSubscription.stripe_customer_id.is_not(None),
            CreatorSubscription.stripe_subscription_id.is_not(None),
        )
        .order_by(CreatorSubscription.created_at.desc())
        .first()
    )
    if sub is None:
        # Not billed via Stripe (Founding Creator, Community, no
        # plan). Not an error — just an empty list.
        return CreatorInvoicesResponse(invoices=[], billed_via_stripe=False)

    from app.services import stripe_creator_billing as _scb
    import stripe as _stripe
    import logging as _logging
    _log = _logging.getLogger(__name__)
    try:
        rows = _scb.list_creator_invoices(
            customer_id=sub.stripe_customer_id,
            subscription_id=sub.stripe_subscription_id,
        )
    except _stripe.error.StripeError as exc:  # pragma: no cover
        _log.exception(
            "list_creator_billing_invoices: Stripe API failure user=%s",
            current_user.id,
        )
        raise HTTPException(
            status_code=502,
            detail="Could not load invoices from Stripe.",
        ) from exc
    return CreatorInvoicesResponse(
        invoices=[
            CreatorInvoiceOut(
                id=r.id,
                number=r.number,
                created_at=r.created_at,
                period_start=r.period_start,
                period_end=r.period_end,
                amount_paid_cents=r.amount_paid_cents,
                amount_due_cents=r.amount_due_cents,
                currency=r.currency,
                status=r.status,
                hosted_invoice_url=r.hosted_invoice_url,
                invoice_pdf=r.invoice_pdf,
                description=r.description,
            )
            for r in rows
        ],
        billed_via_stripe=True,
    )


@router.post("/billing/upgrade", status_code=202)
def upgrade_creator_subscription(
    body: CreatorPlanChangeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Immediate prorated upgrade to a higher-tier plan.

    Uses ``payment_behavior='pending_if_incomplete'`` so the local
    plan_id only flips after Stripe confirms the prorated invoice
    resolved paid (via ``customer.subscription.updated``). If the
    prorated payment fails, the creator stays on the current tier
    with the current fee. See workstream amendment C.
    """
    if not settings.stripe_enabled:
        raise HTTPException(status_code=503, detail="Stripe payments are not configured.")
    sub = _resolve_active_creator_subscription(current_user, db)
    target = (
        db.query(CreatorPlan)
        .filter(CreatorPlan.slug == body.plan_slug, CreatorPlan.is_active.is_(True))
        .first()
    )
    if target is None:
        raise HTTPException(status_code=404, detail="Plan not found.")
    if target.id == sub.creator_plan_id:
        raise HTTPException(status_code=409, detail="Already on that plan.")
    # Only true upgrades — same-tier or downgrade must use the
    # downgrade endpoint (which uses a Schedule).
    if (target.monthly_price_cents or 0) <= (sub.plan.monthly_price_cents or 0):
        raise HTTPException(
            status_code=409,
            detail="Use /billing/downgrade to move to a lower-priced plan.",
        )
    capability = get_plan_capability(target.slug)
    if capability is None or not capability.is_purchasable:
        raise HTTPException(status_code=403, detail="Target plan not subscribable.")
    from app.services import stripe_creator_billing as _scb
    try:
        _scb.upgrade_subscription(
            subscription_id=sub.stripe_subscription_id,
            target_plan_slug=target.slug,
        )
    except _scb.StripeCreatorBillingConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"queued": True}


@router.post("/billing/downgrade", status_code=202)
def downgrade_creator_subscription(
    body: CreatorPlanChangeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Schedule a downgrade at ``current_period_end`` via Stripe
    Subscription Schedule. Refuses if current usage exceeds the
    destination plan's active-Collective limit."""
    if not settings.stripe_enabled:
        raise HTTPException(status_code=503, detail="Stripe payments are not configured.")
    sub = _resolve_active_creator_subscription(current_user, db)
    target = (
        db.query(CreatorPlan)
        .filter(CreatorPlan.slug == body.plan_slug, CreatorPlan.is_active.is_(True))
        .first()
    )
    if target is None:
        raise HTTPException(status_code=404, detail="Plan not found.")
    if target.id == sub.creator_plan_id:
        raise HTTPException(status_code=409, detail="Already on that plan.")
    if (target.monthly_price_cents or 0) >= (sub.plan.monthly_price_cents or 0):
        raise HTTPException(
            status_code=409,
            detail="Use /billing/upgrade to move to a higher-priced plan.",
        )
    capability = get_plan_capability(target.slug)
    if capability is None or not capability.is_purchasable:
        raise HTTPException(status_code=403, detail="Target plan not subscribable.")

    # Downgrade over-limit refusal — same pattern as the atomic Change
    # Plan admin endpoint.
    if capability.active_collective_limit is not None:
        current_active_collectives = (
            db.query(func.count(Space.id))
            .filter(
                Space.creator_id == current_user.id,
                Space.status != "archived",
            )
            .scalar() or 0
        )
        if current_active_collectives > capability.active_collective_limit:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot downgrade to '{target.slug}': it allows "
                    f"{capability.active_collective_limit} active "
                    f"Collective(s); you currently have "
                    f"{current_active_collectives}. Archive the surplus "
                    "before downgrading."
                ),
            )

    from app.services import stripe_creator_billing as _scb
    try:
        schedule = _scb.schedule_downgrade(
            subscription_id=sub.stripe_subscription_id,
            target_plan_slug=target.slug,
        )
    except _scb.StripeCreatorBillingConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    # Persist enough state to render "Downgrade to Creator scheduled
    # for {date}". Actual plan-id flip happens when the schedule
    # transitions and Stripe fires ``customer.subscription.updated``.
    sub.stripe_subscription_schedule_id = schedule["id"]
    sub.pending_downgrade_plan_id = target.id
    sub.pending_downgrade_effective_at = sub.current_period_end
    db.commit()
    return {"queued": True, "effective_at": sub.pending_downgrade_effective_at}


@router.post("/billing/cancel", status_code=202)
def cancel_creator_subscription(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Flip ``cancel_at_period_end=True`` on the Stripe subscription.
    Creator retains commercial capability through
    ``current_period_end``; final cancellation is applied on
    ``customer.subscription.deleted``."""
    if not settings.stripe_enabled:
        raise HTTPException(status_code=503, detail="Stripe payments are not configured.")
    sub = _resolve_active_creator_subscription(current_user, db)
    from app.services import stripe_creator_billing as _scb
    _scb.cancel_at_period_end(sub.stripe_subscription_id)
    sub.cancel_at_period_end = True
    db.commit()
    return {"queued": True}


@router.post("/billing/reactivate", status_code=202)
def reactivate_creator_subscription(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Undo a pending cancellation before it takes effect."""
    if not settings.stripe_enabled:
        raise HTTPException(status_code=503, detail="Stripe payments are not configured.")
    sub = _resolve_active_creator_subscription(current_user, db)
    from app.services import stripe_creator_billing as _scb
    _scb.reactivate(sub.stripe_subscription_id)
    sub.cancel_at_period_end = False
    db.commit()
    return {"queued": True}


@router.get(
    "/spaces/{slug}/billing-context",
    response_model=SpaceBillingContextResponse,
)
def get_space_billing_context(
    slug: str,
    current_user: User = Depends(get_creator_user),
    db: Session = Depends(get_db),
) -> SpaceBillingContextResponse:
    """Per-Space billing context — separates viewer role from selected-
    Space ownership so Creator Studio can render truthful copy.

    Authorization mirrors the other space-scoped endpoints:
    * unknown slug → 404;
    * normal creator on another creator's Space → 404 (existence not leaked);
    * admin may resolve any Space.

    Effective transaction fee comes from THIS Space's creator's active
    CreatorPlan (via ``resolve_fee_context``), NOT from the viewer's
    own billing identity. An admin viewing another creator's Space
    sees that creator's fee.
    """
    from app.services.checkout_orchestration import try_resolve_fee_context

    # ``_resolve_space_by_slug_or_404`` isn't defined until further
    # down the file; use its exact contract here without a forward
    # import (it lives in the same module).
    space = _resolve_space_by_slug_or_404(slug, current_user, db)
    # Display-safe variant: returns None when a creator-owned Space's
    # creator has no active/trialing subscription AND the guard flag
    # is on. Creator Studio then renders a "not configured" state
    # instead of 500-ing.
    fee_context = try_resolve_fee_context(space, db)
    has_active_plan = fee_context is not None and (
        fee_context.is_platform_owned or fee_context.creator_plan_id is not None
    )
    plan_permits_paid_offers = (
        fee_context.permits_paid_offers if fee_context is not None else False
    )

    return SpaceBillingContextResponse(
        space_id=space.id,
        space_slug=space.slug,
        space_name=space.name,
        space_creator_user_id=space.creator_id,
        selected_space_is_platform_owned=(space.creator_id is None),
        effective_transaction_fee_basis_points=(
            fee_context.fee_bps if fee_context is not None else None
        ),
        # Currency comes from the fee-resolution layer once creator
        # plans carry per-space currency overrides; for MVP the
        # platform currency (AUD) is the correct answer for both
        # platform-owned and creator-owned Spaces.
        effective_currency="AUD",
        viewer_is_platform_admin=(current_user.role == "admin"),
        viewer_is_space_owner=(space.creator_id == current_user.id),
        has_active_plan=has_active_plan,
        plan_permits_paid_offers=plan_permits_paid_offers,
    )


# ---------------------------------------------------------------------------
# Spaces
# ---------------------------------------------------------------------------

@router.get("/spaces", response_model=list[SpaceSummary])
def list_my_spaces(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[Space]:
    owned = db.query(Space).filter(Space.creator_id == current_user.id).all()
    membered = (
        db.query(Space)
        .join(SpaceMembership, SpaceMembership.space_id == Space.id)
        .filter(
            SpaceMembership.user_id == current_user.id,
            SpaceMembership.role.in_(["creator", "moderator"]),
            SpaceMembership.status == "active",
        )
        .all()
    )
    seen = {s.id for s in owned}
    return owned + [s for s in membered if s.id not in seen]


@router.post("/spaces", response_model=SpaceDetail, status_code=201)
def create_space(
    body: SpaceCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> Space:
    # Enforce the plan's active_collective_limit before creating a new
    # collective. Platform Owner is bypassed inside the guard.
    guard_active_collective_limit(current_user, db)

    existing_slugs = [slug for (slug,) in db.query(Space.slug).all()]
    slug = _unique_slug(slugify(body.name), existing_slugs)
    space = Space(
        id=str(uuid4()),
        slug=slug,
        name=body.name.strip(),
        tagline=body.tagline.strip() if body.tagline else None,
        description=body.description.strip() if body.description else None,
        about_content=body.about_content.strip() if body.about_content else None,
        creator_id=current_user.id,
        is_public=body.is_public,
        themes=body.themes,
        status="draft",
    )
    db.add(space)
    db.flush()  # assign space.id before creating membership

    # Auto-create creator membership so the owner appears as a member
    _bi_membership = SpaceMembership(
        id=str(uuid4()),
        user_id=current_user.id,
        space_id=space.id,
        role=SpaceRole.creator,
        status=SpaceMembershipStatus.active,
        source="creator_owner",
    )
    db.add(_bi_membership)
    business_events.membership_started(
        db, _bi_membership, occurred_at=datetime.utcnow(),
        actor_user_id=current_user.id, creator_user_id=space.creator_id,
    )

    # Provision the two permanent system Channels so every new
    # collective is born with 🌱 Start Here and 🏡 Common Room.
    from app.community.channels import ensure_system_channels
    ensure_system_channels(space.id, db, created_by=current_user.id)

    db.commit()
    db.refresh(space)
    return space


def _refuse_retired_pricing_change(*, incoming: str, stored: str | None) -> None:
    """Allow a retired pricing type to be kept, never to be adopted.

    The creator settings form sends ``pricing_type`` on every save,
    initialised from the Collective's own stored value, so a blanket
    refusal would stop a creator holding ``coming_soon`` from saving any
    setting at all — including the pricing change that would move them
    off it. Refusing only a *change* to a retired value keeps the door
    open in the one direction that matters.

    See ``creator.schemas.RETIRED_PRICING_TYPES`` for why the schema
    still accepts the value.
    """
    if incoming not in RETIRED_PRICING_TYPES:
        return
    if incoming == (stored or ""):
        return
    raise HTTPException(
        status_code=422,
        detail=(
            "That pricing type is no longer available. Choose Free, "
            "Invite only, or a paid membership type."
        ),
    )


#: Returned when a save would leave a paid membership price on a
#: Collective whose joining policy makes it unpayable. A stable code so
#: the settings form can point at the one control that has to change.
UNSELLABLE_MEMBERSHIP_PRICE_CODE = "membership_price_unsellable"


def _refuse_unsellable_membership_price(
    *, space: Space, pricing_before: str | None, policy_before: str | None,
) -> None:
    """Refuse a save that would price membership and leave it unpayable.

    ``pricing_type`` and ``join_policy`` are independent columns and this
    endpoint wrote them independently, so one combination was saveable
    that no member can satisfy: a paid price on a purchase-required
    Collective. ``membership_pricing.membership_fee_is_unsellable``
    explains why that pair has no door. This is the only place it can be
    caught, because this is the only place both are written.

    Why the resulting pair and not the incoming fields: a creator may
    send either column alone, so checking what arrives would miss the
    half-change that creates the contradiction — flipping the policy on
    a Collective that already carries a price, or the reverse.

    Allowed to *persist*, never to be adopted — the same rule, and the
    same reason, as :func:`_refuse_retired_pricing_change`. A Collective
    already storing the pair (it was saveable before this guard existed)
    must still be able to save its other settings, and must be able to
    save its way out. Refusing only the move *into* the pair keeps the
    door open in the one direction that matters.
    """
    from app.spaces import membership_pricing as _mp

    if not _mp.membership_fee_is_unsellable(
        space.pricing_type, space.join_policy,
    ):
        return
    if _mp.membership_fee_is_unsellable(pricing_before, policy_before):
        return
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "code": UNSELLABLE_MEMBERSHIP_PRICE_CODE,
            "message": (
                "A collective whose membership comes with a purchase "
                "cannot also charge a membership price — there would be "
                "no way to pay it. Choose one arrangement."
            ),
        },
    )


#: Returned when an immediate transition would pause people and the
#: creator has not said they mean it. A stable code so the form can
#: raise its confirmation rather than parsing prose.
TRANSITION_NEEDS_ACK_CODE = "membership_transition_needs_acknowledgement"

#: Returned when a date is asked for on pricing that offers no
#: subscription to hold — ``paid_one_time`` today. See
#: ``membership_pricing.transition_supported``.
TRANSITION_UNSUPPORTED_CODE = "membership_transition_unsupported_pricing"

#: Returned when a Collective with members to convert is made paid
#: without naming the day they must have subscribed by.
TRANSITION_DATE_REQUIRED_CODE = "membership_transition_date_required"


def _apply_membership_transition_date(
    db: Session, *, space: Space, body: SpaceUpdateRequest, now: datetime,
    pricing_before: str | None,
) -> None:
    """Store when membership starts having to be paid for.

    Called **after** ``pricing_type`` has been applied, because every
    rule here depends on what the Collective will be when the save
    finishes, not on what it was when the request arrived. A creator
    switching to Paid and naming a date does both in one PATCH.

    Three rules, and the reasoning for each:

    **A date only means something on a paid Collective.** If the save
    leaves pricing anywhere else, any stored date is cleared — not
    refused. Refused would be the trap ``coming_soon`` already taught
    us: the form sends every pricing field on every save, so a creator
    moving back to Free would send last month's date alongside it and
    be unable to save anything at all. Clearing is also a correctness
    requirement rather than tidiness — the sweep keys off the date, so
    a free Collective carrying a past one would have its members
    paused out of something they cannot buy their way back into. The
    sweep now refuses that combination too; this is the near half of
    the same guard.

    **A date that has already passed takes effect at once.** That is
    allowed — a creator may legitimately mean "from today" — but only
    said out loud. Where members would actually be paused by it, an
    unacknowledged request is refused, because changing a dropdown
    must never be the same gesture as removing a hundred people's
    access. Where nobody would be paused there is nothing to warn
    about and nothing to acknowledge.

    **A future date is always safe to set or move.** Nothing has
    happened yet, and the sweep ignores it until it is due.

    **Becoming paid with members to convert requires a date.** Added
    in 5A.3b, and it reverses 5A.3a's default rather than refining it.
    Leaving the date empty used to mean "existing members carry on",
    which read as permanent free membership and was not the product
    decision: when a Collective starts charging, the people already in
    it have to subscribe too, and the creator chooses when. Omission
    is no longer a way to grant an indefinite exemption by accident.

    It fires **only on the save that makes a Collective paid**, and
    only when somebody would actually have to convert. Not on later
    edits to an already-paid Collective — a creator fixing a typo in
    their pricing note must not be made to re-decide a transition —
    and not when there is nobody to convert. That narrowness is the
    whole design: the demand lands once, at the moment it is a real
    decision.
    """
    sent = body.model_fields_set

    if not membership_pricing.transition_supported(space.pricing_type):
        if space.paid_membership_effective_at is not None:
            logger.info(
                "membership transition: clearing date on space=%s — "
                "pricing_type=%s offers no subscription to hold",
                space.slug, space.pricing_type,
            )
        space.paid_membership_effective_at = None
        # Clearing is silent; *asking* for one is refused, so a
        # creator is told why rather than watching their date vanish.
        if body.paid_membership_effective_on is not None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": TRANSITION_UNSUPPORTED_CODE,
                    "message": (
                        "A transition date needs a membership people can "
                        "subscribe to. Choose monthly or annual membership, "
                        "or leave the date empty."
                    ),
                },
            )
        return

    if "paid_membership_effective_on" in sent:
        chosen = body.paid_membership_effective_on
        if chosen is None:
            space.paid_membership_effective_at = None
        else:
            instant = membership_pricing.transition_instant(
                chosen, space.timezone,
            )
            if instant is not None and instant <= now:
                pending = len(
                    collective_membership_access.members_without_agreement(
                        db, space=space,
                    )
                )
                if pending and not body.paid_membership_transition_ack:
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "code": TRANSITION_NEEDS_ACK_CODE,
                            "members_needing_subscription": pending,
                            "message": (
                                f"This date has already passed, so {pending} "
                                f"current member(s) who have not subscribed "
                                f"would lose access as soon as it takes "
                                f"effect. Confirm that you mean to start "
                                f"now, or choose a future date."
                            ),
                        },
                    )
            space.paid_membership_effective_at = instant

    # The Collective is becoming paid on *this* save, and nobody has
    # said when the people already in it must have subscribed by.
    #
    # Asked here rather than at the schema because only here are both
    # the before and the after visible, and the difference between
    # "turning this on" and "editing something else on a Collective
    # that was already paid" is the entire rule. An existing paid
    # Collective is never re-asked.
    if (
        not membership_pricing.transition_supported(pricing_before)
        and space.paid_membership_effective_at is None
    ):
        pending = len(
            collective_membership_access.members_without_agreement(
                db, space=space,
            )
        )
        if pending:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": TRANSITION_DATE_REQUIRED_CODE,
                    "members_needing_subscription": pending,
                    "message": (
                        f"Choose the date your existing members must "
                        f"subscribe by. {pending} member(s) are in this "
                        f"collective already, and they need a paid "
                        f"membership to keep their access \u2014 leaving "
                        f"the date empty would not make them free, it "
                        f"would leave them without one."
                    ),
                },
            )


@router.get("/spaces/{slug}", response_model=SpaceDetail)
def get_space(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    return _space_detail_response(space, db, viewer=current_user)


@router.patch("/spaces/{slug}", response_model=SpaceDetail)
def update_space(
    slug: str,
    body: SpaceUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> Space:
    space = _get_managed_space(slug, current_user, db)
    _ensure_creator_write_allowed(current_user, space, db)
    # Read before anything is applied: one transition rule turns on
    # what the Collective *was*, not what it is becoming.
    _pricing_type_before = space.pricing_type
    # Captured for the same reason, and read by the one guard that has
    # to know whether this save *created* the contradiction or merely
    # inherited it.
    _join_policy_before = space.join_policy
    # Auto-managed collectives (World Builders): editable fields like
    # identity, about content, timezone and themes are allowed; access
    # and pricing fields are frozen because Fresh Collective owns them.
    # The frontend hides these fields entirely; this guard is the
    # safety net for a hand-crafted request.
    if space.auto_grant_role is not None:
        _AUTO_MANAGED_LOCKED_FIELDS = (
            "is_public",
            "status",
            "pricing_type",
            "pricing_amount_cents",
            "pricing_currency",
            "pricing_note",
            "has_paid_internal_content",
            "included_access_summary",
            "paid_content_summary",
            # Not a Space column — the stored field is
            # ``paid_membership_effective_at``. Listed by its request
            # name on purpose: this loop compares what was *sent*
            # against the Collective, and a date sent here can never
            # match, which is the refusal we want. An auto-managed
            # Collective is locked to free pricing anyway, so the
            # transition logic below would clear it regardless; this
            # is the explicit 403 rather than the silent no-op.
            "paid_membership_effective_on",
        )
        for _field in _AUTO_MANAGED_LOCKED_FIELDS:
            _incoming = getattr(body, _field, None)
            if _incoming is None:
                continue
            if getattr(space, _field, None) != _incoming:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "This collective is managed automatically by Fresh Collective. "
                        f"'{_field}' cannot be changed here."
                    ),
                )
    if body.name is not None:
        space.name = body.name.strip()
    if body.slug is not None and body.slug != space.slug:
        conflict = (
            db.query(Space)
            .filter(Space.slug == body.slug, Space.id != space.id)
            .first()
        )
        if conflict:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This URL is already in use by another collective.",
            )
        space.slug = body.slug
    if body.tagline is not None:
        space.tagline = body.tagline.strip() or None
    if body.description is not None:
        space.description = body.description.strip() or None
    if body.about_content is not None:
        space.about_content = body.about_content.strip() or None
    if body.header_image_preference is not None:
        # Switching to the banner is refused when there is no banner to
        # switch to, rather than stored as a preference pointing at
        # nothing. The schema validates the vocabulary; this validates
        # that the choice is available.
        if (body.header_image_preference == "banner"
                and not space.cover_image_url):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Upload a banner image before choosing it as your "
                    "Collective header."
                ),
            )
        space.header_image_preference = body.header_image_preference
    if body.is_public is not None:
        space.is_public = body.is_public
    if body.status is not None:
        # BI-1 — ``status`` is mutable with nothing else recording the
        # transition, so publication and archival dates exist only if
        # they are captured here.
        _bi_from_status = getattr(space.status, "value", space.status)
        space.status = body.status
        _bi_to_status = getattr(body.status, "value", body.status)
        if _bi_to_status != _bi_from_status:
            _bi_now = datetime.utcnow()
            business_events.collective_status_changed(
                db, space, occurred_at=_bi_now,
                from_status=_bi_from_status, to_status=_bi_to_status,
                actor_user_id=current_user.id,
            )
            # Write-once: the FIRST publication, which is the one a
            # funnel measures. A later unarchive must not overwrite it.
            if _bi_to_status == "active" and space.first_published_at is None:
                space.first_published_at = _bi_now
    if body.timezone is not None:
        space.timezone = body.timezone
    if body.themes is not None:
        # BI-1 — recorded before the overwrite, so a Collective
        # recategorised later does not retroactively change what it was
        # categorised as at the time.
        business_events.collective_themes_changed(
            db, space, occurred_at=datetime.utcnow(),
            from_themes=list(space.themes or []), to_themes=list(body.themes),
            actor_user_id=current_user.id,
        )
        space.themes = body.themes
    if body.pricing_type is not None:
        # Stage 5A.0 — a retired pricing type may be kept, never newly
        # chosen. Checked here rather than at the schema because only
        # here is the Collective's *current* value visible, and the
        # difference between "resaving what you already have" and
        # "choosing this" is the whole rule.
        _refuse_retired_pricing_change(
            incoming=body.pricing_type, stored=space.pricing_type,
        )
        # Plan enforcement on the UPDATE path, not only on create. Without
        # this, a non-commercial plan could create a free Collective (which
        # the create-path guard allows) and then PATCH it to a paid pricing
        # type, bypassing `paid_offers_enabled` entirely.
        guard_paid_offers_enabled(current_user, db, body.pricing_type)
        space.pricing_type = body.pricing_type
        if body.pricing_type == "free":
            space.pricing_amount_cents = None
    if body.pricing_amount_cents is not None:
        space.pricing_amount_cents = body.pricing_amount_cents
    if body.pricing_currency is not None:
        space.pricing_currency = body.pricing_currency
    if body.pricing_note is not None:
        space.pricing_note = body.pricing_note.strip() or None
    # Joining, beside pricing rather than paragraphs below it, because
    # the two are now judged together — and before the transition date,
    # so an incoherent pair is refused before anything is asked *about*
    # that pair. Otherwise a Collective with members got "choose the
    # date your members must subscribe by" for an arrangement that can
    # hold no subscription at all.
    if body.join_policy is not None:
        from app.spaces import join_policy as _join_policy
        try:
            space.join_policy = _join_policy.validate(body.join_policy)
        except _join_policy.JoinPolicyError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc),
            ) from exc
    # Both columns are settled, so the pair can be judged. Nothing has
    # been committed yet, and an HTTPException here discards the whole
    # transaction.
    _refuse_unsellable_membership_price(
        space=space,
        pricing_before=_pricing_type_before,
        policy_before=_join_policy_before,
    )

    # After pricing, never before: every rule in here reads the
    # pricing type the save is leaving behind, not the one it found.
    _apply_membership_transition_date(
        db, space=space, body=body, now=datetime.utcnow(),
        pricing_before=_pricing_type_before,
    )
    if body.has_paid_internal_content is not None:
        space.has_paid_internal_content = body.has_paid_internal_content
    if body.included_access_summary is not None:
        space.included_access_summary = body.included_access_summary.strip() or None
    if body.paid_content_summary is not None:
        space.paid_content_summary = body.paid_content_summary.strip() or None
    if body.guidance_start_title is not None:
        space.guidance_start_title = body.guidance_start_title.strip() or None
    if body.guidance_start_body is not None:
        space.guidance_start_body = body.guidance_start_body.strip() or None
    if body.guidance_focus_title is not None:
        space.guidance_focus_title = body.guidance_focus_title.strip() or None
    if body.guidance_focus_body is not None:
        space.guidance_focus_body = body.guidance_focus_body.strip() or None
    if body.guidance_links_title is not None:
        space.guidance_links_title = body.guidance_links_title.strip() or None
    if body.guidance_links_body is not None:
        space.guidance_links_body = body.guidance_links_body.strip() or None
    if body.area_policies is not None:
        from app.spaces import area_policies as _area_policies
        try:
            space.area_policies = _area_policies.validate(body.area_policies)
        except _area_policies.AreaPolicyError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc),
            ) from exc
    if body.show_member_directory is not None:
        # Privacy, so it is written here and nowhere else. The Home
        # configuration deliberately cannot reach this field — see
        # app/spaces/home_config.resolve, which drops the Members tile
        # whatever the stored configuration says.
        space.show_member_directory = body.show_member_directory

    # ---- Place & Feel — Discovery pillar ------------------------------
    # Resolve and link the Geographic Location on save (drafts
    # included). Publishing controls discoverability, not whether the
    # relationship exists.
    _apply_place_and_feel(space, body, db)

    db.commit()
    db.refresh(space)
    return _space_detail_response(space, db)


def _apply_place_and_feel(space: Space, body: SpaceUpdateRequest, db: Session) -> None:
    """Update connection_style + Geographic Location link consistently.

    Rules (per docs/foundations/discovery-connection-belonging-location-model.md):

      * If connection_style is 'online' → clear any SpacePlace link.
      * If 'in_person' or 'both' and primary_place_id is provided →
        replace the current link (a Collective has at most one
        Primary Location today).
      * If 'in_person' or 'both' is set for the first time and no
        primary_place_id is provided → leave the link as-is (Creator
        may be flipping the toggle before picking; the UI enforces
        the required-choice, this is a graceful backend behaviour).
      * primary_place_id="" explicitly clears the link even when
        connection_style is 'in_person' or 'both' (Creator has
        cleared the picker).
    """
    from app.models.place import Place, SpacePlace

    style_changed = body.connection_style is not None
    place_id_provided = body.primary_place_id is not None

    if style_changed:
        space.connection_style = body.connection_style  # type: ignore[assignment]

    # Online → clear any existing link and stop.
    if space.connection_style == "online":
        db.query(SpacePlace).filter(SpacePlace.space_id == space.id).delete()
        return

    # in_person / both → apply the requested primary_place_id if the
    # client sent one.
    if place_id_provided:
        raw_id = (body.primary_place_id or "").strip()
        if raw_id == "":
            # Explicit clear.
            db.query(SpacePlace).filter(SpacePlace.space_id == space.id).delete()
            return
        target = db.query(Place).filter(Place.id == raw_id).first()
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "That Geographic Location isn't recognised. "
                    "Please pick it again from the search."
                ),
            )
        # Replace any existing link with the new primary.
        db.query(SpacePlace).filter(SpacePlace.space_id == space.id).delete()
        db.add(SpacePlace(space_id=space.id, place_id=target.id))


# ---------------------------------------------------------------------------
# Draft-Collective delete
# ---------------------------------------------------------------------------


def _collect_space_r2_keys(space: Space, db: Session) -> list[str]:
    """Enumerate every R2 key this Space is the source of truth for.

    Pure DB queries — never prefix-lists R2 — so this can only
    return keys that a DB row explicitly names. Impossible to touch
    a different Collective's keys by accident, because each key is
    read from a row scoped to ``space.id`` (directly or transitively
    via a child FK). If the DB were ever inconsistent (a URL row
    pointing at another Space's key) the R2 delete would still be
    limited to what the DB says belongs to us.

    Keys come from URL fields by stripping the ``/api/uploads/``
    prefix. External URLs (``https://…`` in an ``embed_url`` that
    the creator pasted, an external link resource, etc.) and empty
    values are filtered out. Deduped at the end so the bulk delete
    doesn't repeat keys unnecessarily.
    """
    def _key_from_url(url: str | None) -> str | None:
        if not url:
            return None
        prefix = "/api/uploads/"
        if url.startswith(prefix):
            return url[len(prefix):]
        return None

    collected: list[str] = []

    # 1. Space's own art
    for value in (space.cover_image_url, space.logo_url):
        key = _key_from_url(value)
        if key:
            collected.append(key)

    # 2. Pathway hierarchy — covers, section/step banners, step blocks
    #    (block ``embed_url`` may be an uploaded image or an external
    #    URL; only the former yields a key), step resources.
    pathway_ids = [
        pid for (pid,) in db.query(Pathway.id)
        .filter(Pathway.space_id == space.id)
        .all()
    ]
    if pathway_ids:
        for (cover_url,) in db.query(Pathway.cover_image_url).filter(
            Pathway.id.in_(pathway_ids)
        ).all():
            key = _key_from_url(cover_url)
            if key:
                collected.append(key)

        for (banner_url,) in db.query(PathwaySection.banner_image_url).filter(
            PathwaySection.pathway_id.in_(pathway_ids)
        ).all():
            key = _key_from_url(banner_url)
            if key:
                collected.append(key)

        step_ids = [
            sid for (sid,) in db.query(PathwayStep.id).filter(
                PathwayStep.pathway_id.in_(pathway_ids)
            ).all()
        ]
        if step_ids:
            for (banner_url,) in db.query(PathwayStep.banner_image_url).filter(
                PathwayStep.id.in_(step_ids)
            ).all():
                key = _key_from_url(banner_url)
                if key:
                    collected.append(key)

            for (embed_url,) in db.query(PathwayStepBlock.embed_url).filter(
                PathwayStepBlock.step_id.in_(step_ids)
            ).all():
                key = _key_from_url(embed_url)
                if key:
                    collected.append(key)

            for (res_url,) in db.query(StepResource.url).filter(
                StepResource.step_id.in_(step_ids)
            ).all():
                key = _key_from_url(res_url)
                if key:
                    collected.append(key)

        # About blocks scoped to a pathway (the polymorphic table's
        # event / event_series rows are not owned by the Space).
        for (embed_url,) in db.query(PathwayAboutBlock.embed_url).filter(
            PathwayAboutBlock.pathway_id.in_(pathway_ids)
        ).all():
            key = _key_from_url(embed_url)
            if key:
                collected.append(key)

    # 3. Gathering (Event) thumbnails — ``thumbnail_url`` accepts
    #    either an uploaded ``/api/uploads/`` path or a pasted https
    #    URL; only the former yields a key.
    for (thumb_url,) in db.query(Event.thumbnail_url).filter(
        Event.space_id == space.id
    ).all():
        key = _key_from_url(thumb_url)
        if key:
            collected.append(key)

    # 4. Media Library — ``storage_path`` is guaranteed to be a raw R2
    #    key by ``save_media_file`` (no ``/api/uploads/`` prefix).
    for (storage_path,) in db.query(CreatorMediaAsset.storage_path).filter(
        CreatorMediaAsset.space_id == space.id
    ).all():
        if storage_path:
            collected.append(storage_path)

    # 5. Space Resources — ``url`` is a ``/api/uploads/…`` path for
    #    uploaded files, an external URL for link-type resources.
    for (res_url,) in db.query(SpaceResource.url).filter(
        SpaceResource.space_id == space.id
    ).all():
        key = _key_from_url(res_url)
        if key:
            collected.append(key)

    # 6. Community post + comment images
    post_ids = [
        pid for (pid,) in db.query(CommunityPost.id).filter(
            CommunityPost.space_id == space.id
        ).all()
    ]
    if post_ids:
        for (img_url,) in db.query(CommunityPost.image_url).filter(
            CommunityPost.id.in_(post_ids)
        ).all():
            key = _key_from_url(img_url)
            if key:
                collected.append(key)
        for (img_url,) in db.query(PostComment.image_url).filter(
            PostComment.post_id.in_(post_ids)
        ).all():
            key = _key_from_url(img_url)
            if key:
                collected.append(key)

    # Dedup — the same key appearing twice in the DB (e.g., an asset
    # referenced from both a Media Library row and a step block) is
    # rare but shouldn't cause repeat delete calls.
    return sorted(set(collected))


@router.delete("/spaces/{slug}", status_code=204)
def delete_space(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Permanently delete a draft Collective.

    Deliberately tight scope for launch: ONLY the founder can delete,
    and ONLY when the Collective is a pristine draft with no
    commerce / entitlement / membership footprint. Any other state
    (active, archived, or a draft that somehow accumulated real
    records) refuses with 409 — those need archive semantics
    which are intentionally a separate future feature.

    Flow:
      1. Ownership check — ``creator_id`` match only; moderators
         cannot delete. Platform admins do not get automatic delete
         through the creator route; cross-Collective admin lives at
         ``/admin/*``.
      2. Status must be ``draft``.
      3. Six commerce/membership counts must all be zero:
         other members, PaymentOption, PaymentTransaction,
         PathwayEntitlement, AccessPass, PurchasePlan. Every counter
         listed in the eligibility gate is recomputed server-side;
         the frontend cannot bypass this by claiming eligibility.
      4. Collect R2 keys via DB queries only.
      5. R2 delete FIRST, DB delete SECOND. If R2 fails, abort with
         500 — DB untouched, retry works.
      6. ``db.delete(space); db.commit()`` — CASCADE cleans up the
         16 direct-FK child tables plus their transitive cascades.

    R2 failure semantics — one deliberate choice: **abort on R2
    error, do not proceed to DB delete**. Rationale: for a draft
    Collective the key set is tiny (usually 0-5 objects), the
    failure window is essentially zero, and cross-system consistency
    (no orphan R2 objects naming a deleted DB row) is worth more
    than never-fail deletion for a rarely-used destructive action.
    Contract with the caller: on 500 they may retry; on 204 both
    stores are consistent.
    """
    space = db.query(Space).filter(Space.slug == slug).first()
    if not space:
        raise HTTPException(status_code=404, detail="Collective not found.")

    # Owner-only. ``_get_managed_space`` would accept moderators;
    # delete is more destructive than any other creator-studio
    # action and must be the founder's decision alone.
    if space.creator_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Only the Collective's owner can delete it.",
        )

    if space.status != SpaceStatus.draft:
        # SpaceStatus is ``str, Enum`` so ``space.status`` may come back
        # as either the enum member or the raw string depending on
        # how the row was created — ``str()`` handles both without
        # tripping ``.value`` on a plain string.
        current = str(space.status).rsplit(".", 1)[-1]
        raise HTTPException(
            status_code=409,
            detail=(
                "This Collective can no longer be permanently deleted "
                f"because its status is '{current}'. "
                "Only draft Collectives are eligible."
            ),
        )

    # Belt-and-braces eligibility: a draft SHOULD be empty of all of
    # these by construction (no publishing, no checkout, no member
    # invites completed) but this catches drafts that somehow
    # accumulated real records — e.g., a creator who added a
    # PaymentOption before ever publishing.
    blockers: list[str] = []

    other_member_count = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.user_id != current_user.id,
        )
        .count()
    )
    if other_member_count:
        blockers.append(f"{other_member_count} other member(s)")

    payment_option_count = (
        db.query(PaymentOption).filter(PaymentOption.space_id == space.id).count()
    )
    if payment_option_count:
        blockers.append(f"{payment_option_count} payment option(s)")

    payment_transaction_count = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.space_id == space.id)
        .count()
    )
    if payment_transaction_count:
        blockers.append(
            f"{payment_transaction_count} payment transaction(s)"
        )

    entitlement_count = (
        db.query(PathwayEntitlement)
        .filter(PathwayEntitlement.space_id == space.id)
        .count()
    )
    if entitlement_count:
        blockers.append(f"{entitlement_count} pathway entitlement(s)")

    access_pass_count = (
        db.query(AccessPass).filter(AccessPass.space_id == space.id).count()
    )
    if access_pass_count:
        blockers.append(f"{access_pass_count} access pass(es)")

    purchase_plan_count = (
        db.query(PurchasePlan).filter(PurchasePlan.space_id == space.id).count()
    )
    if purchase_plan_count:
        blockers.append(f"{purchase_plan_count} subscription plan(s)")

    # Offerings. The database already refuses this deletion —
    # ``offerings.space_id`` is ON DELETE RESTRICT, deliberately unlike
    # the cascading child tables, because an Offering can be somebody's
    # paid property. Counting it here turns what would be a 500 from a
    # foreign-key violation into the same 409 every other blocker
    # produces, with a sentence the creator can act on.
    #
    # Deleting the Offerings first is NOT offered. A draft Collective
    # with an Offering in it is a creator who has started building
    # something, and silently discarding it to permit a delete is the
    # kind of helpfulness nobody asks for twice. If that is wanted
    # later it belongs with archive semantics, alongside the R2 cleanup
    # that ``_collect_space_r2_keys`` would then need to learn about.
    offering_count = (
        db.query(Offering).filter(Offering.space_id == space.id).count()
    )
    if offering_count:
        blockers.append(f"{offering_count} offering(s)")

    if blockers:
        raise HTTPException(
            status_code=409,
            detail=(
                "This Collective cannot be permanently deleted because "
                "it has records that must not be silently discarded: "
                + ", ".join(blockers)
                + "."
            ),
        )

    # Collect every R2 key BEFORE the CASCADE deletes the rows that
    # name them. DB-driven enumeration — cannot touch keys not owned
    # by this Space.
    keys_to_delete = _collect_space_r2_keys(space, db)

    # R2 first, abort on failure. See docstring above for rationale.
    try:
        delete_keys(keys_to_delete)
    except StorageDeleteError as e:
        raise HTTPException(
            status_code=500,
            detail=(
                "Storage cleanup failed; Collective NOT deleted. "
                "Please retry in a moment. "
                f"Details: {e}"
            ),
        ) from e

    db.delete(space)
    db.commit()


# ---------------------------------------------------------------------------
# Collective Home configuration
# ---------------------------------------------------------------------------


class HomeTileConfigIn(BaseModel):
    """One tile as the editor sends it. Every field optional so a
    client can save a partial change without restating the rest."""

    key: str
    visible: bool = True
    image_url: str | None = None
    description: str | None = None


class HomeConfigIn(BaseModel):
    tiles: list[HomeTileConfigIn] | None = None


class HomeConfigOut(BaseModel):
    """Everything the editor needs, from one request.

    ``available_keys`` is the tile vocabulary the platform permits for
    this Collective — Members drops out when the member directory is
    switched off. It is sent rather than inferred because the editor
    must not offer a control that cannot take effect, and the client
    should not have to re-derive a privacy rule the server owns.

    ``home_tiles`` is what the member Home will actually render, so a
    creator can see the result of a setting they cannot change here.
    """

    home_config: dict | None
    home_tiles: list[dict]
    available_keys: list[str]


def _available_tile_keys(space: Space) -> list[str]:
    """The tile vocabulary this Collective may actually configure.

    Two platform switches narrow it, and neither is the creator's to
    override:

    * ``show_member_directory`` — the Members tile is a privacy
      setting, and the editor must not offer a control that
      ``home_config.resolve`` will then drop.
    * **Offerings availability** — the feature flag and the pilot
      scope, asked of ``offering_pilot.offerings_available_for``, which
      is the same function ``area_access`` consults. A Collective
      outside the pilot has no Offerings tab, no catalogue route and no
      Offerings tile on its Home, so offering the control here would
      be a setting with nowhere to take effect.

    Deliberately asked of the pilot module rather than reimplemented:
    one answer to "is Offerings on for this Collective", and the
    editor, the member Home and the catalogue all read it.
    """
    from app.services.offering_pilot import offerings_available_for

    offerings_on = offerings_available_for(space)
    return [
        key for key in home_config_module.TILE_KEYS
        if (key != "members" or space.show_member_directory)
        and (key != "offerings" or offerings_on)
    ]


def _home_config_out(space: Space) -> HomeConfigOut:
    return HomeConfigOut(
        home_config=space.home_config,
        # The preview of what members will see, so it is filtered by
        # the same availability the member Home applies. Without this
        # the panel promised an Offerings tile to a Collective whose
        # Home would not render one.
        home_tiles=home_config_module.resolve(
            space.home_config,
            show_member_directory=space.show_member_directory,
            reachable_areas=frozenset(_available_tile_keys(space)),
        ),
        available_keys=_available_tile_keys(space),
    )


@router.get("/spaces/{slug}/home-config", response_model=HomeConfigOut)
def get_home_config(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> HomeConfigOut:
    space = _get_managed_space(slug, current_user, db)
    return _home_config_out(space)


@router.put("/spaces/{slug}/home-config", response_model=HomeConfigOut)
def update_home_config(
    slug: str,
    body: HomeConfigIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> HomeConfigOut:
    """Replace this Collective's Home configuration.

    A whole-document PUT rather than a patch: the configuration is one
    ordered list, and merging a partial order into a stored one has no
    unambiguous meaning.

    ``_get_managed_space`` is the authorisation — the owner or a
    creator/moderator of this Collective. A member cannot reach it, and
    a platform administrator gets no automatic rights over someone
    else's Collective here, which is the standing Creator Studio rule.
    """
    space = _get_managed_space(slug, current_user, db)
    try:
        cleaned = home_config_module.validate(body.model_dump())
    except home_config_module.HomeConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Reattach tiles the editor could not show this creator.
    #
    # A whole-document PUT means the request *is* the new document, and
    # the editor only renders rows for ``_available_tile_keys``. So
    # without this, a creator who had set up a tile, lost access to the
    # feature behind it, and then changed something unrelated had that
    # tile's description, image, visibility and position silently
    # deleted — and regaining the feature handed them a default tile at
    # the end of the list rather than the one they had built.
    #
    # Nothing from the request is trusted here: the merge re-stores only
    # what was already in the column. See ``merge_unavailable``.
    cleaned = home_config_module.merge_unavailable(
        space.home_config, cleaned,
        available_keys=_available_tile_keys(space),
    )

    space.home_config = cleaned
    db.commit()
    db.refresh(space)
    return _home_config_out(space)


# ---------------------------------------------------------------------------
# Replacing a single stored image — shared by cover / logo / pathway
# cover / Gathering thumbnail.
# ---------------------------------------------------------------------------
#
# FC-API-12 (31 Dec 2026): a burst of QueuePool timeouts traced to these
# four handlers. Two faults, addressed together because fixing one
# without the other leaves the real exposure standing.
#
# 1. Event-loop blocking. Each handler was ``async def`` calling
#    ``save_file``/``delete_file`` directly — a synchronous, blocking
#    R2 network call made *on the event loop*. The established fix for
#    exactly this (``f6d3bac``, 20 Oct 2026) is already live for the
#    Media Library, step resources and Collective resources: declare
#    the handler ``def`` so FastAPI dispatches it to its threadpool,
#    and stream the body through ``stream_to_temp`` /
#    ``save_file_streaming`` rather than ``await file.read()`` — a
#    plain ``def`` cannot ``await``, and by the time a sync handler
#    runs, Starlette has already received the full multipart body onto
#    ``UploadFile.file``, which is exactly what ``stream_to_temp`` reads
#    from. These four now follow that same, pre-existing pattern rather
#    than a new one.
#
# 2. Connection lifecycle. Declaring ``def`` stops one slow upload from
#    blocking *every* request in the process, but the DB connection
#    opened by the authorisation lookup was still held, idle, for the
#    whole transfer. ``_replace_stored_image`` ends that transaction
#    with a commit (a no-op — nothing has been written yet) before the
#    slow part, so the connection returns to the pool for the duration
#    of the upload, and re-authorises and re-fetches the record
#    afterwards rather than trusting a decision made against
#    now-possibly-stale state.
#
# Image-replacement integrity, the same question asked once rather than
# four times: the new file is saved and committed *before* the old one
# is removed, so a failed upload leaves the working image standing and
# a failed write never points at a file that was never written. If the
# record disappears while the upload is in flight — deleted, or the
# creator's access revoked — the newly-written file is an orphan with
# nothing to attach to, so it is deleted rather than left stranded.
def _replace_stored_image(
    db: Session,
    *,
    refetch,
    get_url,
    set_url,
    file: UploadFile,
    allowed_extensions: tuple[str, ...],
    bad_extension_detail: str,
    default_filename: str,
    default_content_type: str,
    storage_subdir: str,
):
    """Safely replace the one stored image ``refetch`` resolves to.

    ``refetch()`` re-runs the caller's authorisation and lookup from
    scratch (e.g. ``_get_managed_space`` + a row query) and raises the
    same ``HTTPException`` an unauthorised or missing-record request
    would always raise. Calling it twice — before the upload and again
    after — is what makes the second half of this function a decision
    about current state rather than a replay of a moment-old one.

    ``get_url`` / ``set_url`` read and write the one column that holds
    this image's URL on whatever row ``refetch`` returns. Everything
    else about the row (and the response built from it) is the
    caller's business once this returns the freshly-committed record.
    """
    record = refetch()
    filename = file.filename or default_filename
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in allowed_extensions:
        raise HTTPException(status_code=400, detail=bad_extension_detail)

    # Nothing has been written yet, so this commit is purely about
    # ending the transaction: it returns the connection ``refetch()``
    # checked out back to the pool before the slow network call below,
    # rather than holding it — idle — for the whole transfer.
    db.commit()

    try:
        with stream_to_temp(file, max_bytes=MAX_UPLOAD_BYTES) as spooled:
            rel_path, _, _ = save_file_streaming(
                spooled.path,
                original_name=filename,
                mime_type=file.content_type or default_content_type,
                subdir=storage_subdir,
            )
    except UploadTooLarge:
        raise HTTPException(
            status_code=400, detail="File exceeds the 200 MB size limit.",
        )
    except EmptyUpload:
        raise HTTPException(status_code=400, detail="That file is empty.")
    except ValueError as exc:
        # ``save_file_streaming`` raises for an extension it does not
        # permit — unreachable today since ``allowed_extensions`` above
        # is always a subset of its own list, but a future caller
        # loosening that list without updating storage should get a
        # clear 400, not a 500.
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Re-authorise and re-fetch. The upload just spent real time off
    # the event loop and off this connection; what it returns to is
    # asked fresh rather than assumed unchanged.
    try:
        record = refetch()
    except HTTPException:
        # The record (or the creator's access to it) is gone. The file
        # that was just written has nothing to attach to — it is an
        # orphan the moment it lands, so it is removed rather than
        # left behind for nobody to ever reference or clean up.
        delete_file(rel_path)
        raise

    previous = get_url(record)
    set_url(record, f"/api/uploads/{rel_path}")
    db.commit()
    db.refresh(record)
    # Only now, with the replacement safely committed, is the previous
    # file considered for removal — best-effort, exactly as every
    # other caller of ``delete_file`` treats it. A storage hiccup here
    # leaves one orphaned object in R2, never a Collective, Pathway or
    # Gathering pointing at bytes that do not exist.
    #
    # Unless the previous file is a Media Library asset. Three of
    # these four columns can be pointed at one: the general Pathway
    # field-update handler accepts ``cover_image_url`` as a plain
    # string, which is exactly how "choose an existing image" writes
    # it — a ``media/{slug}/…`` key a ``CreatorMediaAsset`` row also
    # owns, reusable across covers, step images and anywhere else a
    # creator has put it. This handler only ever knows about *this*
    # column's previous value, not every other place that key might
    # still be in use, so it must never be the thing that deletes a
    # Library asset's bytes out from under the rest of the Collective.
    # A file this endpoint itself wrote — the normal case, under its
    # own dedicated, UUID-prefixed namespace — has no such row and is
    # removed exactly as before.
    if previous and not _is_media_library_asset(db, previous):
        delete_file(previous.removeprefix("/api/uploads/"))
    return record


def _is_media_library_asset(db: Session, url: str) -> bool:
    """Does a stored ``/api/uploads/...`` URL belong to a Media Library
    asset — something a creator can reuse elsewhere — rather than a
    file this upload endpoint wrote for its own exclusive use?

    Matched the same way ``_pathways_using_media_in_content`` matches a
    reference: on ``storage_path`` (the key itself) or ``file_url``
    (the constructed form), since a row can be written in either shape.
    A match here means *some* ``CreatorMediaAsset`` still claims this
    key — not that any particular content currently uses it — which is
    the right, conservative question: a Library asset a creator has
    stopped using anywhere is still theirs to keep, not this
    function's to decide is now safe to delete.
    """
    from app.models.platform import CreatorMediaAsset

    rel_path = url.removeprefix("/api/uploads/")
    return db.query(CreatorMediaAsset.id).filter(
        or_(
            CreatorMediaAsset.storage_path == rel_path,
            CreatorMediaAsset.file_url == url,
        )
    ).first() is not None


def _set_image_reference(
    db: Session,
    *,
    refetch,
    get_url,
    set_url,
    new_url: str | None,
):
    """Point a stored-image column at an already-existing URL — a
    Media Library asset, or a pasted external one — with no upload
    involved.

    Companion to ``_replace_stored_image`` for the case that helper
    does not cover: ``ImagePickerField``'s "Assets" and "External URL"
    tabs each hand back a URL string with nothing left to upload, and
    its "Remove" button hands back ``None``. The safety shape is the
    same, minus the slow part there is no longer anything to wait on:
    read current state, write, commit, and only then consider deleting
    the file the column used to hold — never a Media Library asset,
    same guard as ``_replace_stored_image``. A single read-then-write
    is the same concurrency shape every other field update in this
    file already has; there is no slow operation in between for
    another request's state to go stale against.
    """
    record = refetch()
    previous = get_url(record)
    if new_url == previous:
        # Nothing changed — no write, and nothing to reconsider
        # deleting. Reached when a creator picks the image their
        # Gathering already shows.
        return record
    set_url(record, new_url)
    db.commit()
    db.refresh(record)
    if previous and not _is_media_library_asset(db, previous):
        delete_file(previous.removeprefix("/api/uploads/"))
    return record


def _validate_gathering_thumbnail_url(
    db: Session, space: Space, url: str | None,
) -> None:
    """Refuse a Media Library key that does not belong to this
    Collective.

    ``ImagePickerField`` only ever offers a creator their own
    Collective's library (it fetches ``/spaces/{slug}/media``, scoped
    the same way), so this is defence in depth against a scripted
    request rather than something the normal UI can trigger — the same
    posture as every other server-side re-check in this codebase: the
    client is never the authority on its own honesty.

    Everything else — an external ``https://`` URL, one of this
    endpoint's own ``event-thumbnails/…`` keys from a direct upload —
    is accepted unchanged, matching the latitude Pathway and Series
    covers already have through their own plain field updates. Only
    the Library case is tightened here, because it is the only case
    that names a specific, checkable owner.
    """
    if url is None:
        return
    rel = url.removeprefix("/api/uploads/")
    if not rel.startswith("media/"):
        return
    parts = rel.split("/", 2)
    if len(parts) < 2 or parts[1] != space.slug:
        raise HTTPException(
            status_code=403,
            detail="That image does not belong to this Collective.",
        )
    exists = db.query(CreatorMediaAsset.id).filter(
        CreatorMediaAsset.space_id == space.id,
        or_(
            CreatorMediaAsset.storage_path == rel,
            CreatorMediaAsset.file_url == url,
        ),
    ).first() is not None
    if not exists:
        raise HTTPException(
            status_code=404,
            detail="That Media Library image could not be found.",
        )


@router.post("/spaces/{slug}/cover", response_model=SpaceDetail)
def upload_cover_image(
    slug: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> Space:
    """Namespaced per Collective, like logos. ``covers/`` was flat and
    shared; the uuid prefix made collisions impossible, but a path that
    says which Collective owns a file is the arrangement the rest of
    the uploads already use. Existing URLs are stored absolute and
    keep resolving — nothing is moved.

    Uploading a banner selects it as the header preference — see
    ``preference_after_upload`` below — applied on the same commit
    that writes the new URL, never on its own.
    """
    from app.services.collective_header_image import preference_after_upload

    def _refetch() -> Space:
        return _get_managed_space(slug, current_user, db)

    def _get_url(sp: Space) -> str | None:
        return sp.cover_image_url

    def _set_url(sp: Space, url: str) -> None:
        sp.cover_image_url = url
        sp.header_image_preference = preference_after_upload()

    space = _replace_stored_image(
        db,
        refetch=_refetch,
        get_url=_get_url,
        set_url=_set_url,
        file=file,
        allowed_extensions=("jpg", "jpeg", "png"),
        bad_extension_detail="Only JPG and PNG images are allowed.",
        default_filename="cover.jpg",
        default_content_type="image/jpeg",
        storage_subdir=f"covers/{slug}",
    )
    return _space_detail_response(space, db)


@router.delete("/spaces/{slug}/cover", response_model=SpaceDetail)
def clear_cover_image(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> Space:
    """Remove the creator's uploaded banner.

    The Collective returns to its Location artwork, which is the only
    thing left to show — so the preference goes with the file rather
    than being left pointing at nothing.

    The Location itself is untouched: this clears ``cover_image_url``
    and nothing else. World Artwork and the Atlas Location assignment
    are not read here.

    The row is committed before the file is deleted, and the deletion
    is best-effort, so a storage problem leaves an orphaned file rather
    than a Collective whose column points at bytes that are gone — the
    same ordering the upload uses.
    """
    from app.services.collective_header_image import preference_after_removal

    space = _get_managed_space(slug, current_user, db)
    previous = space.cover_image_url
    if previous or space.header_image_preference != preference_after_removal():
        space.cover_image_url = None
        space.header_image_preference = preference_after_removal()
        db.commit()
        db.refresh(space)
    if previous:
        delete_file(previous.removeprefix("/api/uploads/"))
    return _space_detail_response(space, db)


@router.post("/spaces/{slug}/logo", response_model=SpaceDetail)
def upload_logo(
    slug: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> Space:
    """Upload an optional Collective Logo — the "hosted by" mark shown
    subtly beside the collective name. Location artwork remains the
    primary visual identity."""
    def _refetch() -> Space:
        return _get_managed_space(slug, current_user, db)

    space = _replace_stored_image(
        db,
        refetch=_refetch,
        get_url=lambda sp: sp.logo_url,
        set_url=lambda sp, url: setattr(sp, "logo_url", url),
        file=file,
        allowed_extensions=("jpg", "jpeg", "png", "webp"),
        bad_extension_detail="Only JPG, PNG, and WebP images are allowed.",
        default_filename="logo.png",
        default_content_type="image/png",
        storage_subdir=f"logos/{slug}",
    )
    return _space_detail_response(space, db)


@router.delete("/spaces/{slug}/logo", response_model=SpaceDetail)
def clear_logo(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> Space:
    space = _get_managed_space(slug, current_user, db)
    if space.logo_url:
        try:
            delete_file(space.logo_url.removeprefix("/api/uploads/"))
        except Exception:  # noqa: BLE001
            pass
        space.logo_url = None
        db.commit()
        db.refresh(space)
    return _space_detail_response(space, db)


# ---------------------------------------------------------------------------
# People / member pathway access  (entitlement-based)
# ---------------------------------------------------------------------------

def _pathway_progress_maps(
    user_id: str,
    pathway_ids: list[str],
    db: Session,
) -> tuple[dict[str, int], dict[str, int], dict[str, datetime], set[str]]:
    """
    Return (step_count_map, completed_count_map, last_activity_map,
            pathways_with_any_progress) for the given user and pathway ids.
    """
    # Published steps only — on both sides of the fraction.
    #
    # This answers "how far has this member got", and a member cannot
    # get anywhere in a step they are not shown. Counting a creator's
    # drafts here would report every member as behind the moment their
    # creator started drafting next week's work, and the member's own
    # Pathway page would disagree with the creator's reading of it.
    _published = step_visibility.published_step_filter(False)

    step_count_rows = (
        db.query(PathwayStep.pathway_id, func.count(PathwayStep.id).label("cnt"))
        .filter(PathwayStep.pathway_id.in_(pathway_ids), _published)
        .group_by(PathwayStep.pathway_id)
        .all()
    )
    step_count_map = {r.pathway_id: r.cnt for r in step_count_rows}

    step_rows = (
        db.query(PathwayStep.id, PathwayStep.pathway_id)
        .filter(PathwayStep.pathway_id.in_(pathway_ids), _published)
        .all()
    )
    step_to_pathway: dict[str, str] = {r.id: r.pathway_id for r in step_rows}
    all_step_ids = list(step_to_pathway.keys())

    completed_count_map: dict[str, int] = {}
    last_activity_map: dict[str, datetime] = {}
    pathways_with_any_progress: set[str] = set()

    if all_step_ids:
        completed_records = (
            db.query(StepProgress)
            .filter(
                StepProgress.user_id == user_id,
                StepProgress.step_id.in_(all_step_ids),
                StepProgress.completed_at.isnot(None),
            )
            .all()
        )
        for rec in completed_records:
            pid = step_to_pathway.get(rec.step_id)
            if not pid:
                continue
            completed_count_map[pid] = completed_count_map.get(pid, 0) + 1
            if rec.completed_at and (
                pid not in last_activity_map or rec.completed_at > last_activity_map[pid]
            ):
                last_activity_map[pid] = rec.completed_at

        any_progress = (
            db.query(StepProgress.step_id)
            .filter(
                StepProgress.user_id == user_id,
                StepProgress.step_id.in_(all_step_ids),
            )
            .all()
        )
        pathways_with_any_progress = {
            step_to_pathway[r.step_id] for r in any_progress if r.step_id in step_to_pathway
        }

    return step_count_map, completed_count_map, last_activity_map, pathways_with_any_progress


@router.get(
    "/spaces/{slug}/members/{user_id}/pathway-access",
    response_model=list[MemberPathwayAccessItem],
)
def get_member_pathway_access(
    slug: str,
    user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[MemberPathwayAccessItem]:
    """
    Return pathways in the space that this member has a meaningful relationship with,
    using pathway_entitlements as the source of truth for paid access.
    """
    space = _get_managed_space(slug, current_user, db)

    membership = (
        db.query(SpaceMembership)
        .filter(SpaceMembership.space_id == space.id, SpaceMembership.user_id == user_id)
        .first()
    )
    if not membership:
        raise HTTPException(status_code=404, detail="Member not found in this space.")

    pathways = (
        db.query(Pathway)
        .filter(Pathway.space_id == space.id)
        .order_by(Pathway.position)
        .all()
    )
    if not pathways:
        return []

    pathway_ids = [p.id for p in pathways]

    # Active entitlements for this user in this space
    entitlements = (
        db.query(PathwayEntitlement)
        .filter(
            PathwayEntitlement.user_id == user_id,
            PathwayEntitlement.pathway_id.in_(pathway_ids),
        )
        .order_by(PathwayEntitlement.created_at.desc())
        .all()
    )
    # Keep the most recent entitlement per pathway (any status) for display
    entitlement_map: dict[str, PathwayEntitlement] = {}
    for ent in entitlements:
        if ent.pathway_id not in entitlement_map:
            entitlement_map[ent.pathway_id] = ent

    # Currently-valid set for access labelling.
    #
    # "Currently valid" is the same test the member-facing
    # ``services.pathway_access.has_active_pathway_entitlement`` applies:
    # ``status == 'active'`` AND ``ends_at`` NULL-or-future, for this
    # member and this Pathway. Status alone is not enough — an active row
    # whose ``ends_at`` has passed grants no access, and reporting it as
    # "Purchased" told Creators the member could get in when they could
    # not. The rows themselves are untouched, so the history below still
    # shows what was bought and when.
    _now = datetime.utcnow()
    active_entitlement_pathway_ids = {
        ent.pathway_id
        for ent in entitlements
        if (ent.status.value if hasattr(ent.status, "value") else str(ent.status)) == "active"
        and (ent.ends_at is None or ent.ends_at > _now)
    }
    # Active status but past its end date — a lapsed purchase. Kept
    # separate so it reads as expired rather than silently "Locked",
    # which would hide that this member ever paid.
    lapsed_entitlement_pathway_ids = {
        ent.pathway_id
        for ent in entitlements
        if (ent.status.value if hasattr(ent.status, "value") else str(ent.status)) == "active"
        and ent.ends_at is not None and ent.ends_at <= _now
    }

    step_count_map, completed_count_map, last_activity_map, pathways_with_any_progress = (
        _pathway_progress_maps(user_id, pathway_ids, db)
    )

    result: list[MemberPathwayAccessItem] = []
    for pathway in pathways:
        p_status = pathway.status.value if hasattr(pathway.status, "value") else str(pathway.status)
        access_type = pathway.access_type.value if hasattr(pathway.access_type, "value") else str(pathway.access_type or "free")
        entitlement = entitlement_map.get(pathway.id)
        ent_status = None
        ent_source = None
        if entitlement:
            ent_status = entitlement.status.value if hasattr(entitlement.status, "value") else str(entitlement.status)
            ent_source = entitlement.source.value if hasattr(entitlement.source, "value") else str(entitlement.source)

        total_steps = step_count_map.get(pathway.id, 0)
        completed_steps = completed_count_map.get(pathway.id, 0)
        progress_pct = round((completed_steps / total_steps) * 100) if total_steps > 0 else 0
        last_activity_at = last_activity_map.get(pathway.id)
        has_any_progress = pathway.id in pathways_with_any_progress
        has_active_entitlement = pathway.id in active_entitlement_pathway_ids

        # Skip draft/archived/coming_soon — not shown in People panel
        if p_status in ("coming_soon", "draft", "archived"):
            continue

        # Access state and label
        if access_type == "free":
            access_state = "accessible"
            access_label = "Free"
            access_source = "free"
        elif access_type == "included":
            access_state = "accessible"
            access_label = "Included"
            access_source = "included"
        elif has_active_entitlement:
            access_state = "accessible"
            if ent_source == "manual_grant":
                access_label = "Manual grant"
            elif ent_source == "one_time_purchase":
                access_label = "Purchased"
            elif ent_source == "subscription":
                access_label = "Subscribed"
            elif ent_source == "admin":
                access_label = "Admin"
            else:
                access_label = "Granted"
            access_source = ent_source
        elif ent_status == "revoked":
            access_state = "revoked"
            access_label = "Revoked"
            access_source = ent_source
        elif ent_status in ("expired", "cancelled"):
            access_state = ent_status
            access_label = ent_status.capitalize()
            access_source = ent_source
        elif pathway.id in lapsed_entitlement_pathway_ids:
            # Row still says ``active`` but its window has closed. The
            # member cannot get in, so this must not read as current
            # access; the source is preserved so the purchase history
            # stays visible.
            access_state = "expired"
            access_label = "Expired"
            access_source = ent_source
        else:
            access_state = "locked"
            access_label = "Locked"
            access_source = None

        # Filtering: only show if there is a meaningful relationship
        if access_type in ("free", "included") and not has_any_progress and not entitlement:
            continue
        if access_type in ("one_time", "subscription") and not entitlement:
            continue

        result.append(
            MemberPathwayAccessItem(
                id=pathway.id,
                slug=pathway.slug,
                title=pathway.title,
                pathway_status=p_status,
                access_type=access_type,
                price_cents=pathway.price_cents,
                currency=pathway.currency or "AUD",
                billing_interval=pathway.billing_interval,
                access_state=access_state,
                access_label=access_label,
                access_source=access_source,
                total_steps=total_steps,
                completed_steps=completed_steps,
                progress_pct=progress_pct,
                last_activity_at=last_activity_at,
                enrollment_status=ent_status,
            )
        )

    return result


@router.post(
    "/spaces/{slug}/members/{user_id}/pathway-access/grant",
    response_model=EntitlementOut,
    status_code=201,
)
def grant_pathway_access(
    slug: str,
    user_id: str,
    body: GrantEntitlementRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> EntitlementOut:
    """Manually grant a member access to a paid pathway."""
    space = _get_managed_space(slug, current_user, db)

    membership = (
        db.query(SpaceMembership)
        .filter(SpaceMembership.space_id == space.id, SpaceMembership.user_id == user_id)
        .first()
    )
    if not membership:
        raise HTTPException(status_code=404, detail="Member not found in this space.")

    pathway = (
        db.query(Pathway)
        .filter(Pathway.id == body.pathway_id, Pathway.space_id == space.id)
        .first()
    )
    if not pathway:
        raise HTTPException(status_code=404, detail="Pathway not found in this space.")

    access_type = pathway.access_type.value if hasattr(pathway.access_type, "value") else str(pathway.access_type or "free")
    if access_type in ("free", "included"):
        raise HTTPException(
            status_code=400,
            detail=f"This pathway is '{access_type}' — all eligible members already have access. Manual grants are only needed for paid pathways.",
        )

    # Check for an existing active entitlement
    existing = (
        db.query(PathwayEntitlement)
        .filter(
            PathwayEntitlement.user_id == user_id,
            PathwayEntitlement.pathway_id == pathway.id,
            PathwayEntitlement.status == EntitlementStatus.active,
        )
        .first()
    )
    if existing:
        raise HTTPException(status_code=409, detail="Member already has active access to this pathway.")

    # Check for a revoked entitlement to reactivate
    revoked = (
        db.query(PathwayEntitlement)
        .filter(
            PathwayEntitlement.user_id == user_id,
            PathwayEntitlement.pathway_id == pathway.id,
            PathwayEntitlement.status == EntitlementStatus.revoked,
        )
        .order_by(PathwayEntitlement.revoked_at.desc())
        .first()
    )
    if revoked:
        revoked.status = EntitlementStatus.active
        revoked.revoked_at = None
        revoked.revoked_by_user_id = None
        revoked.granted_by_user_id = current_user.id
        revoked.notes = body.notes
        revoked.source = EntitlementSource.manual_grant
        revoked.starts_at = datetime.utcnow()
        db.commit()
        db.refresh(revoked)
        ent = revoked
    else:
        ent = PathwayEntitlement(
            id=str(uuid4()),
            user_id=user_id,
            space_id=space.id,
            pathway_id=pathway.id,
            source=EntitlementSource.manual_grant,
            status=EntitlementStatus.active,
            starts_at=datetime.utcnow(),
            granted_by_user_id=current_user.id,
            notes=body.notes,
        )
        db.add(ent)
        db.commit()
        db.refresh(ent)

    granter = db.query(User).filter(User.id == ent.granted_by_user_id).first() if ent.granted_by_user_id else None
    return EntitlementOut(
        id=ent.id,
        pathway_id=pathway.id,
        pathway_slug=pathway.slug,
        pathway_title=pathway.title,
        pathway_status=pathway.status.value if hasattr(pathway.status, "value") else str(pathway.status),
        access_type=access_type,
        source=ent.source.value if hasattr(ent.source, "value") else str(ent.source),
        status=ent.status.value if hasattr(ent.status, "value") else str(ent.status),
        starts_at=ent.starts_at,
        ends_at=ent.ends_at,
        granted_by_name=granter.name if granter else None,
        revoked_by_name=None,
        revoked_at=None,
        notes=ent.notes,
        total_steps=db.query(func.count(PathwayStep.id)).filter(PathwayStep.pathway_id == pathway.id).scalar() or 0,
        completed_steps=0,
        progress_pct=0,
        last_activity_at=None,
    )


@router.post(
    "/spaces/{slug}/members/{user_id}/pathway-access/revoke",
    response_model=EntitlementOut,
)
def revoke_pathway_access(
    slug: str,
    user_id: str,
    body: RevokeEntitlementRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> EntitlementOut:
    """Revoke a member's access to a paid pathway."""
    space = _get_managed_space(slug, current_user, db)

    pathway = (
        db.query(Pathway)
        .filter(Pathway.id == body.pathway_id, Pathway.space_id == space.id)
        .first()
    )
    if not pathway:
        raise HTTPException(status_code=404, detail="Pathway not found in this space.")

    access_type = pathway.access_type.value if hasattr(pathway.access_type, "value") else str(pathway.access_type or "free")
    if access_type in ("free", "included"):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot revoke access to a '{access_type}' pathway — access is automatic. To restrict access, change the pathway's access type.",
        )

    entitlement = (
        db.query(PathwayEntitlement)
        .filter(
            PathwayEntitlement.user_id == user_id,
            PathwayEntitlement.pathway_id == pathway.id,
            PathwayEntitlement.status == EntitlementStatus.active,
        )
        .first()
    )
    if not entitlement:
        raise HTTPException(status_code=404, detail="No active entitlement found for this member and pathway.")

    entitlement.status = EntitlementStatus.revoked
    entitlement.revoked_by_user_id = current_user.id
    entitlement.revoked_at = datetime.utcnow()
    if body.notes:
        entitlement.notes = body.notes
    db.commit()
    db.refresh(entitlement)

    revoker = db.query(User).filter(User.id == current_user.id).first()
    granter = db.query(User).filter(User.id == entitlement.granted_by_user_id).first() if entitlement.granted_by_user_id else None
    return EntitlementOut(
        id=entitlement.id,
        pathway_id=pathway.id,
        pathway_slug=pathway.slug,
        pathway_title=pathway.title,
        pathway_status=pathway.status.value if hasattr(pathway.status, "value") else str(pathway.status),
        access_type=access_type,
        source=entitlement.source.value if hasattr(entitlement.source, "value") else str(entitlement.source),
        status=entitlement.status.value if hasattr(entitlement.status, "value") else str(entitlement.status),
        starts_at=entitlement.starts_at,
        ends_at=entitlement.ends_at,
        granted_by_name=granter.name if granter else None,
        revoked_by_name=revoker.name if revoker else None,
        revoked_at=entitlement.revoked_at,
        notes=entitlement.notes,
        total_steps=db.query(func.count(PathwayStep.id)).filter(PathwayStep.pathway_id == pathway.id).scalar() or 0,
        completed_steps=0,
        progress_pct=0,
        last_activity_at=None,
    )


# ---------------------------------------------------------------------------
# Invitations
# ---------------------------------------------------------------------------

def _invitation_response(inv: "SpaceInvitation", db: Session) -> InvitationResponse:
    # ``PaymentOption`` is imported at module level (see the imports at
    # the top of this file). A function-level ``from
    # app.models.platform import PaymentOption`` used to sit here and
    # was wrong twice over: that module has never exported the name, and
    # the correct one was already in scope. It raised ImportError on
    # every call — above the guard below, so an invitation with no
    # payment option failed identically (Sentry FC-API-A).
    data = InvitationResponse.model_validate(inv)
    if inv.payment_option_id:
        opt = db.query(PaymentOption).filter_by(id=inv.payment_option_id).first()
        data.payment_option_name = opt.name if opt else None
    return data


@router.get("/spaces/{slug}/invitations", response_model=list[InvitationResponse])
def list_invitations(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[InvitationResponse]:
    space = _get_managed_space(slug, current_user, db)
    invitations = (
        db.query(SpaceInvitation)
        .filter(SpaceInvitation.space_id == space.id, _invite_create.IS_LIVE)
        .order_by(SpaceInvitation.created_at.desc())
        .all()
    )
    return [_invitation_response(inv, db) for inv in invitations]


@router.post("/spaces/{slug}/invitations", response_model=InvitationResponse, status_code=201)
def create_invitation(
    slug: str,
    body: InvitationCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> InvitationResponse:
    space = _get_managed_space(slug, current_user, db)

    # Reject if email already belongs to an active member of this space
    existing_member = _invite_create.membership_for_email(
        db, space_id=space.id, email=body.email,
    )
    if _invite_create.is_active(existing_member):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This person is already a member of this collective.",
        )

    # Reject a duplicate *live* invitation. A spent one is history and
    # must not block a fresh invitation — see ``live_invitation_for``.
    if _invite_create.live_invitation_for(
        db, space_id=space.id, email=body.email,
    ) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This person has already been invited to this collective.",
        )

    invitation = _invite_create.create_draft_invitation(
        db,
        space=space,
        email=body.email,
        name=body.name,
        role=body.role,
        note=body.note,
        invited_by_id=current_user.id,
        payment_option_id=body.payment_option_id,
        payment_status=body.payment_status,
    )
    db.commit()
    db.refresh(invitation)
    return _invitation_response(invitation, db)


@router.delete("/spaces/{slug}/invitations/{invitation_id}", status_code=204)
def delete_invitation(
    slug: str,
    invitation_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    invitation = (
        db.query(SpaceInvitation)
        .filter(
            SpaceInvitation.space_id == space.id,
            SpaceInvitation.id == invitation_id,
            # A spent invitation is history and is not cancellable.
            # Filtering here does double duty: it stops a stale tab
            # cancelling something already used, and it stops the row
            # that records an admission being deleted.
            _invite_create.IS_LIVE,
        )
        .first()
    )
    if not invitation:
        raise HTTPException(status_code=404, detail="Invitation not found.")
    db.delete(invitation)
    db.commit()


@router.post("/spaces/{slug}/invitations/{invitation_id}/send", response_model=InvitationResponse)
def send_invitation(
    slug: str,
    invitation_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> InvitationResponse:
    """Mark a draft invitation as sent and dispatch the invitation email.

    R2A: delivery now flows through the Communications Layer
    (event → resolver → template → intent → provider). Delivery is
    still best-effort — ``sent_at`` records the operator's intent
    and is set even if the transactional email step logs an error,
    so an operator can always re-send from the same UI once delivery
    is fixed.
    """
    from app.core.config import settings as _settings

    space = _get_managed_space(slug, current_user, db)
    invitation = (
        db.query(SpaceInvitation)
        .filter(
            SpaceInvitation.space_id == space.id,
            SpaceInvitation.id == invitation_id,
            # Not merely defensive: "Copy link" can be used on a draft,
            # so an invitation can be accepted while ``sent_at`` is
            # still NULL. Without this the sent-check below would pass
            # and a creator would email a link that cannot work.
            _invite_create.IS_LIVE,
        )
        .first()
    )
    if not invitation:
        raise HTTPException(status_code=404, detail="Invitation not found.")
    if invitation.sent_at is not None:
        raise HTTPException(status_code=409, detail="Invitation has already been sent.")

    accept_url = public_app_url(f"/invites/{invitation.token}")
    inviter_name = current_user.name or current_user.email

    # Communications Layer emit — the Resend send happens inside
    # `_route_event_bg`'s inline dispatch (see rollout.py). Delivery
    # failure is captured on the intent's delivery row and never
    # rolls back the invitation's ``sent_at`` update below.
    from app.comms import Source, emit as comms_emit
    from app.comms.rollout import schedule_routing_if_needed

    ev = comms_emit(
        db,
        event_type="collective.invitation.sent",
        source_type=Source.CREATOR,
        source_id=current_user.id,
        actor_user_id=current_user.id,
        subject_type="invitation",
        subject_id=invitation.id,
        context={"space_id": space.id, "collective_name": space.name},
        payload={
            "recipient_email": invitation.email,
            "inviter_name":    inviter_name,
            "collective_name": space.name,
            "accept_url":      accept_url,
        },
    )
    invitation.sent_at = datetime.utcnow()
    db.commit()
    schedule_routing_if_needed(background_tasks, ev, "collective.invitation.sent")

    db.refresh(invitation)
    return _invitation_response(invitation, db)


# ---------------------------------------------------------------------------
# Members: CSV out, invitations in
#
# Both halves lean on what already exists. The export borrows the CSV
# conventions proved by the attendance export — UTF-8 BOM so Excel opens
# it, OWASP formula-prefix escaping, no-store — and the import creates
# ordinary ``SpaceInvitation`` rows through the same rules
# ``create_invitation`` applies one at a time, so an imported invitation
# is indistinguishable from a typed one: same pending list, same cancel
# button, same accept flow, same email.
#
# Nothing here enrols anybody. An import produces invitations and
# nothing else; a person becomes a member by accepting one.
# ---------------------------------------------------------------------------

_MEMBER_CSV_FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")


def _member_csv_safe(value) -> str:
    """Neutralise a leading character a spreadsheet would run.

    Same rule as the attendance export; repeated rather than imported
    because that module is about one Gathering and this one is about a
    Collective, and a shared helper between them would be a dependency
    neither wants.
    """
    if value is None:
        return ""
    s = str(value)
    if s and s[0] in _MEMBER_CSV_FORMULA_PREFIX:
        s = "'" + s
    return s


@router.get("/spaces/{slug}/members/export.csv")
def export_members_csv(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    """This Collective's people, as a spreadsheet.

    Members and pending invitations in one file, told apart by the
    Status column rather than blended — an invitee who has not accepted
    is not a member, and a list that said otherwise would be wrong in
    the direction that matters.

    Five columns and no more: the name, how to reach them, what they
    are, and when. Nothing about payment, nothing about the account.
    """
    import csv as _csv
    import io as _io
    from datetime import datetime as _dt

    space = _get_managed_space(slug, current_user, db)

    members = (
        db.query(SpaceMembership, User)
        .join(User, User.id == SpaceMembership.user_id)
        .filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.status == "active",
        )
        .order_by(SpaceMembership.joined_at.asc())
        .all()
    )
    invitations = (
        # Outstanding ones only. A spent invitation belongs to somebody
        # who became a member, so they are already in the rows above —
        # listing it again would report one person twice, the second
        # time as still "Invited".
        db.query(SpaceInvitation)
        .filter(SpaceInvitation.space_id == space.id, _invite_create.IS_LIVE)
        .order_by(SpaceInvitation.created_at.asc())
        .all()
    )

    buf = _io.StringIO()
    # UTF-8 BOM so Excel opens it correctly.
    buf.write("﻿")
    w = _csv.writer(buf)
    w.writerow([
        _member_csv_safe("Name"),
        _member_csv_safe("Email"),
        _member_csv_safe("Role"),
        _member_csv_safe("Status"),
        _member_csv_safe("Joined or invited (UTC)"),
    ])
    for membership, user in members:
        w.writerow([
            _member_csv_safe(user.name or ""),
            _member_csv_safe(user.email),
            _member_csv_safe(getattr(membership.role, "value", membership.role)),
            _member_csv_safe("Member"),
            _member_csv_safe(
                membership.joined_at.isoformat() if membership.joined_at else ""
            ),
        ])
    for inv in invitations:
        w.writerow([
            _member_csv_safe(inv.name or ""),
            _member_csv_safe(inv.email),
            _member_csv_safe(getattr(inv.role, "value", inv.role)),
            # Two states, kept apart: an invitation the creator has not
            # sent yet is not waiting on the invitee.
            _member_csv_safe("Invited" if inv.sent_at else "Invitation not sent"),
            _member_csv_safe(
                (inv.sent_at or inv.created_at).isoformat()
                if (inv.sent_at or inv.created_at) else ""
            ),
        ])

    slug_part = "".join(
        c for c in space.slug.lower() if c.isalnum() or c in ("-", "_")
    )[:60] or "collective"
    filename = f"{slug_part}-members-{_dt.utcnow().date().isoformat()}.csv"

    csv_bytes = buf.getvalue().encode("utf-8")

    def _iter():
        yield csv_bytes

    return StreamingResponse(
        _iter(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, max-age=0, no-store",
        },
    )


@router.get("/spaces/{slug}/members/import-template.csv")
def member_import_template(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    """A two-column file to start from."""
    from app.services.member_csv import SAMPLE_CSV

    _get_managed_space(slug, current_user, db)

    def _iter():
        yield ("﻿" + SAMPLE_CSV).encode("utf-8")

    return StreamingResponse(
        _iter(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="fresh-collective-invite-template.csv"',
            "Cache-Control": "private, max-age=0, no-store",
        },
    )


def _classify_import(
    db: Session, space: Space, parsed,
) -> tuple[list, dict[str, list[str]]]:
    """Sort parsed rows into what can be invited and what cannot.

    Returns the invitable rows and, beside them, the addresses in each
    other category. The preview and the import both call this, so what
    a creator is shown is what actually happens.
    """
    emails = [r.email for r in parsed.rows]
    already_member: set[str] = set()
    already_invited: set[str] = set()
    if emails:
        already_member = {
            e.lower() for (e,) in db.query(User.email)
            .join(SpaceMembership, SpaceMembership.user_id == User.id)
            .filter(
                SpaceMembership.space_id == space.id,
                SpaceMembership.status == "active",
                func.lower(User.email).in_(emails),
            ).all()
        }
        already_invited = {
            e.lower() for (e,) in db.query(SpaceInvitation.email)
            .filter(
                SpaceInvitation.space_id == space.id,
                func.lower(SpaceInvitation.email).in_(emails),
                # Same rule the single-invite path follows: a spent
                # invitation must not classify somebody as already
                # invited and silently skip them.
                _invite_create.IS_LIVE,
            ).all()
        }

    invitable = [
        r for r in parsed.rows
        if r.email not in already_member and r.email not in already_invited
    ]
    return invitable, {
        "already_member": sorted(already_member),
        "already_invited": sorted(already_invited),
    }


@router.post(
    "/spaces/{slug}/members/import/preview",
    response_model=MemberImportPreview,
)
async def preview_member_import(
    slug: str,
    file: UploadFile = File(...),
    email_column: str | None = Form(None),
    name_column: str | None = Form(None),
    # Not an empty ``name_column``: FastAPI reads an empty form field as
    # absent, so "this file has no name column" needs to be said out
    # loud or it is indistinguishable from "you choose".
    ignore_name_column: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> MemberImportPreview:
    """What would happen, without anything happening.

    A file arriving is not consent to email anybody, so this endpoint
    writes nothing at all. The creator sees the counts and decides.

    An unrecognisable email column is answered with the file's headings
    and an empty preview rather than an error: the request succeeded,
    and the only thing missing is which column to read. The creator
    picks one and previews again.
    """
    from app.services.member_csv import (
        CsvFormatError,
        MissingEmailColumn,
        parse_member_csv,
    )

    space = _get_managed_space(slug, current_user, db)
    data = await file.read()
    try:
        parsed = parse_member_csv(
            data,
            email_column=email_column,
            name_column="" if ignore_name_column else name_column,
        )
    except MissingEmailColumn as exc:
        return MemberImportPreview(
            headings=exc.headings,
            email_column=None,
            name_column=None,
            rows_read=0, valid=0, invalid=0, duplicates=0,
            already_member=0, already_invited=0, invitable=0,
            needs_email_column=True,
            message=str(exc),
            collective_name=space.name,
        )
    except CsvFormatError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    invitable, buckets = _classify_import(db, space, parsed)
    return MemberImportPreview(
        headings=parsed.headings,
        email_column=parsed.email_column,
        name_column=parsed.name_column,
        rows_read=len(parsed.rows) + len(parsed.invalid_lines) + len(parsed.duplicate_lines),
        valid=len(parsed.rows),
        invalid=len(parsed.invalid_lines),
        duplicates=len(parsed.duplicate_lines),
        already_member=len(buckets["already_member"]),
        already_invited=len(buckets["already_invited"]),
        invitable=len(invitable),
        invalid_lines=parsed.invalid_lines[:50],
        duplicate_lines=parsed.duplicate_lines[:50],
        truncated=parsed.truncated,
        collective_name=space.name,
    )


@router.post(
    "/spaces/{slug}/members/import",
    response_model=MemberImportResult,
    status_code=201,
)
async def import_members(
    slug: str,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    email_column: str | None = Form(None),
    name_column: str | None = Form(None),
    # Not an empty ``name_column``: FastAPI reads an empty form field as
    # absent, so "this file has no name column" needs to be said out
    # loud or it is indistinguishable from "you choose".
    ignore_name_column: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> MemberImportResult:
    """Invite everybody in the file who can be invited.

    One ``SpaceInvitation`` each, by the same rules the single-invite
    endpoint applies — already a member, or already invited, and the row
    is skipped rather than duplicated. Importing the same file twice
    therefore invites nobody twice, which is the behaviour a creator who
    is not sure whether the first attempt worked will rely on.

    Emails go out through ``collective.invitation.sent``, the same event
    a hand-typed invitation raises, so every delivery safeguard,
    preference and suppression that applies to one applies to all of
    these. The sends are background tasks, so a large file does not hold
    the request open.
    """
    from app.services.member_csv import CsvFormatError, parse_member_csv

    space = _get_managed_space(slug, current_user, db)
    data = await file.read()
    try:
        parsed = parse_member_csv(
            data,
            email_column=email_column,
            name_column="" if ignore_name_column else name_column,
        )
    except CsvFormatError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    invitable, buckets = _classify_import(db, space, parsed)

    created: list[SpaceInvitation] = []
    now = datetime.utcnow()
    for row in invitable:
        inv = SpaceInvitation(
            id=str(uuid4()),
            space_id=space.id,
            email=row.email,
            name=row.name,
            role=SpaceRole.learner,
            note=None,
            invited_by_id=current_user.id,
            token=str(uuid4()),
            payment_status="unpaid",
            sent_at=now,
        )
        db.add(inv)
        created.append(inv)

    # All of them or none.
    #
    # The only way a write fails here is the (space_id, email) unique
    # constraint, reached by two imports of overlapping lists racing —
    # or one creator pressing the button twice. Saving the rest and
    # reporting a partial result would need a savepoint per row, and
    # then the creator has to reason about which half of their file
    # landed. Failing whole is kinder, because the retry is safe:
    # ``_classify_import`` sees whatever the other request created and
    # counts those addresses as already invited rather than inviting
    # them twice.
    space_id = space.id          # read before a rollback expires it
    try:
        db.commit()
    except Exception:
        db.rollback()
        # No address in the message and none in the log: an imported
        # contact list must not end up in either.
        logger.exception("member import failed for space %s", space_id)
        raise HTTPException(
            status_code=409,
            detail=(
                "Those invitations couldn't be saved, so nothing was changed. "
                "This usually means someone else was inviting the same people "
                "at the same time — try the import again."
            ),
        )

    # Emails after the rows are safely committed, so a delivery problem
    # can never cost an invitation the creator can see in the list.
    from app.comms import Source, emit as comms_emit
    from app.comms.rollout import schedule_routing_if_needed

    inviter_name = current_user.name or current_user.email
    for inv in created:
        ev = comms_emit(
            db,
            event_type="collective.invitation.sent",
            source_type=Source.CREATOR,
            source_id=current_user.id,
            actor_user_id=current_user.id,
            subject_type="invitation",
            subject_id=inv.id,
            context={"space_id": space.id, "collective_name": space.name},
            payload={
                "recipient_email": inv.email,
                "inviter_name": inviter_name,
                "collective_name": space.name,
                "accept_url": public_app_url(f"/invites/{inv.token}"),
            },
        )
        db.commit()
        schedule_routing_if_needed(background_tasks, ev, "collective.invitation.sent")

    return MemberImportResult(
        invited=len(created),
        already_member=len(buckets["already_member"]),
        already_invited=len(buckets["already_invited"]),
        invalid=len(parsed.invalid_lines),
        duplicates=len(parsed.duplicate_lines),
        truncated=parsed.truncated,
        collective_name=space.name,
    )


# ---------------------------------------------------------------------------
# Access Requests
# ---------------------------------------------------------------------------

@router.get("/spaces/{slug}/access-requests", response_model=list[AccessRequestOut])
def list_access_requests(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[AccessRequestOut]:
    """Return access requests the creator still has something to see.

    Pending ones, and — Stage 5A.4d — those approved on a paid
    Collective where the fee has not been paid yet.

    The second group exists because approval stopped being admission.
    On a paid Collective ``approve_access_request`` records the decision
    and creates no membership, so an approved person appears in neither
    the pending queue nor the Members list: the creator pressed Approve
    and watched the row disappear into nothing. Showing them as
    awaiting payment is the other half of that change.

    Each approved row is filtered on **live** facts rather than on its
    own status alone: the Collective must still charge, and the person
    must not have taken a place since. So the list empties itself when
    they pay, when they are added by hand, or when the creator makes
    membership free — without a sweep, and without a stored flag that
    would be wrong in all three cases.

    Historical approvals on free Collectives are therefore invisible
    here, exactly as before.
    """
    space = _get_managed_space(slug, current_user, db)
    _fee_applies = membership_pricing.free_join_blocked_by_payment(
        space.pricing_type
    )
    requests = (
        db.query(SpaceAccessRequest)
        .filter(
            SpaceAccessRequest.space_id == space.id,
            SpaceAccessRequest.status.in_(["pending", "approved"]),
        )
        .order_by(SpaceAccessRequest.created_at.desc())
        .all()
    )

    from app.services import collective_membership_eligibility as _elig

    _users_by_id = {
        u.id: u
        for u in db.query(User)
        .filter(User.id.in_([r.user_id for r in requests]))
        .all()
    }

    def _still_outstanding(r: SpaceAccessRequest) -> bool:
        """Is there anything left for the creator to see here?

        Pending always. Approved only while **unadmitted** — which
        ``admitted_at`` now answers directly, where before it had to be
        guessed from whether the Collective charged. That guess is what
        made an approved person vanish from this list the moment a
        creator made membership free: the fee was the only signal, and
        turning it off looked identical to the approval being spent.

        Migration 192 backfilled every historical approval as admitted,
        so an unadmitted one genuinely is somebody still waiting rather
        than a years-old record of somebody who joined and left.
        """
        if r.status != "approved":
            return True
        if r.admitted_at is not None:
            return False
        _u = _users_by_id.get(r.user_id)
        if _u is None:
            return False
        # Belt and braces against a membership created by a door that
        # did not record consumption: somebody holding a place is in,
        # whatever this row says.
        return not _elig.occupies_a_place(db, user=_u, space=space)

    requests = [r for r in requests if _still_outstanding(r)]
    if not requests:
        return []

    user_ids = [r.user_id for r in requests]
    users = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()}

    from app.models.platform import CreatorProfile
    profiles = {
        cp.user_id: cp
        for cp in db.query(CreatorProfile).filter(CreatorProfile.user_id.in_(user_ids)).all()
    }

    def display_name(u: User) -> str:
        cp = profiles.get(u.id)
        if cp and cp.display_name:
            return cp.display_name
        return u.name or u.email.split("@")[0]

    return [
        AccessRequestOut(
            id=r.id,
            space_id=r.space_id,
            user_id=r.user_id,
            user_display_name=display_name(users[r.user_id]) if r.user_id in users else "Unknown",
            user_email=users[r.user_id].email if r.user_id in users else "",
            status=r.status,
            message=r.message,
            created_at=r.created_at,
            awaiting_admission=(r.status == "approved"),
            awaiting_payment=(_fee_applies and r.status == "approved"),
        )
        for r in requests
    ]


@router.post("/spaces/{slug}/access-requests/{request_id}/approve", status_code=200)
def approve_access_request(
    slug: str,
    request_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
    # Routing dispatches to the email provider inline, so the
    # welcome is handed to FastAPI to run after the response
    # rather than made part of it. Defaulted for the tests that
    # call this function directly with no request context.
    background_tasks: BackgroundTasks = None,
) -> dict:
    """Approve a pending access request — creates membership with learner role."""
    space = _get_managed_space(slug, current_user, db)
    # Community Care — the established creator-side guard: closure
    # refuses everybody, and a restricted creator cannot act.
    #
    # Before anything is recorded, so a refusal leaves the request
    # pending and approvable once the freeze lifts.
    _ensure_creator_write_allowed(current_user, space, db)

    # And the freeze again, without the caretaker exception.
    #
    # ``_ensure_creator_write_allowed`` returns early for an admin so
    # triage and reversal can proceed during a freeze — which is right
    # for editing a collective's content and wrong here. Admission is
    # not caretaker work: the member-side rule is that a frozen
    # collective cannot accept new members, and it has never had an
    # exception for anybody. Relying on the shared guard alone would
    # have quietly given admins one.
    if is_space_frozen(space):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This collective is temporarily paused by Fresh Collective.",
        )
    req = (
        db.query(SpaceAccessRequest)
        .filter(SpaceAccessRequest.id == request_id, SpaceAccessRequest.space_id == space.id)
        .first()
    )
    if not req:
        raise HTTPException(status_code=404, detail="Access request not found.")
    if req.status != "pending":
        raise HTTPException(status_code=409, detail=f"Request is already {req.status}.")

    existing = (
        db.query(SpaceMembership)
        .filter(SpaceMembership.space_id == space.id, SpaceMembership.user_id == req.user_id)
        .first()
    )
    _welcome = None
    _joined = None
    _admitted_now = False
    _approved_user = None

    # Stage 5A.4c — approval grants eligibility to join, not a
    # complimentary membership.
    #
    # On a paid Collective the approval is recorded and nothing else
    # happens: no membership row, no welcome. ``req.status`` persists,
    # and ``collective_membership_eligibility.was_admitted_but_has_not_paid``
    # reads it, so the approved person can reach checkout on a
    # Collective that refuses strangers. Welcoming them here would
    # announce a belonging they have not got yet.
    #
    # Inert while ``paid_collective_membership_enabled`` is off, so
    # free Collectives — and every Collective today — are unchanged.
    _fee_applies = membership_pricing.free_join_blocked_by_payment(
        space.pricing_type
    )

    # A ``removed`` row is not a membership. Treating any row as one
    # meant an approved former member was never readmitted: no
    # membership, no welcome, nothing spent, and the request left
    # reading "Approved — they haven't joined yet" forever, with no
    # action that would finish it. Jenson hit this on Moonlit Circle.
    #
    # The rejoining safeguard was never involved — this path has never
    # consulted it. It is consulted now, because readmitting somebody
    # is exactly what this branch does.
    _existing_removed = (
        existing is not None
        and (
            existing.status.value if hasattr(existing.status, "value")
            else str(existing.status)
        ) == SpaceMembershipStatus.removed.value
    )

    if _existing_removed and not membership_grant.may_rejoin_by_creator_decision(
        existing
    ):
        # Refused before the approval is recorded, exactly as the
        # invitation door refuses, and for the same reason: approving
        # somebody who cannot be readmitted would tell the creator the
        # matter is settled and tell the person they may come back,
        # when neither is true. A block, an admin removal and an
        # auto-role restriction all land here.
        raise HTTPException(
            status_code=409,
            detail=(
                "This person cannot rejoin this collective. Review the "
                "restriction in Removed People before approving their "
                "request."
            ),
        )

    #: Nobody is a member yet and a fee stands between them and
    #: membership — a newcomer or a returning member alike.
    _awaiting_payment = existing is None or _existing_removed

    if _awaiting_payment and not _fee_applies:
        # Approving an access request admits a learner, so the plan's
        # member allowance applies — to a returning member too, who
        # takes a place again. The creator is the caller here, so the
        # refusal names their plan and limit.
        guard_member_allowance(space, db, for_creator=True)
        if _existing_removed:
            # In place, so ``joined_at``, ``source`` and the record of
            # their first arrival survive. Restores membership only —
            # no cancelled pass, revoked entitlement or cancelled
            # booking comes back; see ``membership_grant.reactivate``.
            membership_grant.reactivate(
                db, existing, now=datetime.utcnow(),
            )
            existing.role = SpaceRole.learner
            _bi_membership = existing
        else:
            _bi_membership = SpaceMembership(
                id=str(uuid4()),
                user_id=req.user_id,
                space_id=space.id,
                role=SpaceRole.learner,
                status=SpaceMembershipStatus.active,
                source="joined",
            )
            db.add(_bi_membership)
            business_events.membership_started(
                db, _bi_membership, occurred_at=datetime.utcnow(),
                actor_user_id=current_user.id, creator_user_id=space.creator_id,
            )
        # Approval is the moment the person becomes a member; the
        # pending request before it is not, and welcomes nobody. Only
        # reached when somebody was actually admitted, so re-approving
        # an active member cannot produce a second welcome — and a
        # returning member gets none either, because the welcome is
        # exactly-once per (Collective, member) at the emitter.
        _approved_user = (
            db.query(User).filter(User.id == req.user_id).first()
        )
        if _approved_user is not None:
            _welcome = _emit_collective_welcome(
                db, space=space, member=_approved_user, join_source="joined",
            )
            # The approving creator is excluded by the emitter, because
            # they are this request's actor and already know. Any other
            # leader does not — an approval by one of several leaders
            # is exactly the case where the rest learn nothing.
            _joined = _emit_member_joined(
                db, space=space, member=_approved_user,
                join_source="joined", actor_user_id=current_user.id,
            )
            # Admission happened. The eligibility is spent below,
            # after ``req.status`` is set — ``consume_eligibility``
            # looks for an *approved* request, and this row is still
            # ``pending`` at this point, so consuming here silently
            # matched nothing.
            _admitted_now = True

    req.status = "approved"
    from datetime import datetime as _dt
    req.updated_at = _dt.utcnow()
    # Flushed before ``consume_eligibility`` reads it back, and this
    # line is the whole correction.
    #
    # Consumption was deliberately placed after this assignment,
    # because it looks for an *approved* request and the row is still
    # ``pending`` above. What that reasoning assumed was autoflush:
    # ``SessionLocal`` is built with ``autoflush=False``, so the
    # pending status change never reached the database before the
    # SELECT, the filter matched nothing, and ``admitted_at`` was left
    # NULL on a request that had just admitted somebody. The commit
    # afterwards then wrote ``approved`` — hence a live membership and
    # an unspent approval.
    #
    # It passed every test because the suite's sessionmaker does not
    # pass ``autoflush=False`` and therefore defaults to True, which
    # flushed the change on the suite's behalf. The regression test
    # for this turns autoflush off so it reads production's semantics.
    db.flush()

    # Spend the eligibility now the request reads ``approved``, and
    # only where somebody was actually admitted. On a paid Collective
    # nothing is admitted here, so nothing is spent: the approval has
    # to stay live for the checkout that follows.
    if _admitted_now and _approved_user is not None:
        from app.services import (
            collective_membership_eligibility as _consume_elig,
        )

        _consume_elig.consume_eligibility(
            db, user=_approved_user, space=space, now=_dt.utcnow(),
        )

    # Stage 5A.4d — tell them, because nothing else will.
    #
    # On a paid Collective this approval creates no membership and
    # sends no welcome, so without this the person who asked to join
    # is never told they were approved: they wait on a creator who has
    # already acted. The message names the fee and links to the About
    # page, where the purchase button is.
    #
    # Emitted before the commit and routed after it, which is the rule
    # this whole family follows — ``_queue_for_routing`` holds the
    # decision until the transaction that produced the event has
    # landed, because routing opens its own session and cannot see an
    # event that is merely flushed.
    #
    # The same condition that withheld the membership, so the notice
    # and the withholding cannot disagree — a returning member owes
    # the fee just as a newcomer does, and must be told so. A
    # re-approval of somebody already an active member emits nothing.
    if _fee_applies and _awaiting_payment:
        _approved_for_payment = (
            db.query(User).filter(User.id == req.user_id).first()
        )
        if _approved_for_payment is not None:
            from app.services import collective_membership_emit as _cmem_emit

            _cmem_emit.emit_join_approved_awaiting_payment(
                db, space=space, user=_approved_for_payment,
                # What makes this approval distinct from the last one.
                # A creator may now revoke an unused approval, so the
                # same person can legitimately be approved twice — and
                # keyed on the pair alone the second would have been
                # deduped into silence.
                occasion=f"{req.id}:{req.updated_at.isoformat()}",
            )

    db.commit()
    _schedule_welcome(_welcome, background_tasks)
    _schedule_member_joined(_joined, background_tasks)
    if _fee_applies and _awaiting_payment:
        from app.services import collective_membership_emit as _cmem_emit

        _cmem_emit.route_pending(db)
    # ``awaiting_payment`` tells the creator what their approval did:
    # the person may now join, and will once they have paid. Without it
    # the response is indistinguishable from an ordinary approval and
    # the creator would reasonably expect a new member to appear.
    return {"approved": True, "awaiting_payment": bool(
        _fee_applies and _awaiting_payment
    )}


@router.post("/spaces/{slug}/access-requests/{request_id}/decline", status_code=200)
def decline_access_request(
    slug: str,
    request_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Decline a pending access request."""
    space = _get_managed_space(slug, current_user, db)
    req = (
        db.query(SpaceAccessRequest)
        .filter(SpaceAccessRequest.id == request_id, SpaceAccessRequest.space_id == space.id)
        .first()
    )
    if not req:
        raise HTTPException(status_code=404, detail="Access request not found.")

    # Stage 5A.4e — an approval that has not been used is revocable.
    #
    # Approval stopped being admission in 5A.4c, which left it standing
    # as durable, unrevocable permission to buy: ``decline`` refused
    # any non-pending row, and nothing else could withdraw it. A
    # creator who approved the wrong person had no way back.
    #
    # Only while it is **unused**. Somebody who already holds a place
    # here is a member, and taking a membership away is removal — a
    # different decision, with its own rules, its own record and its
    # own notifications. Declining them through this door would revoke
    # the eligibility and leave the membership behind it untouched,
    # which is the worst of both.
    if req.status == "approved":
        from app.services import collective_membership_eligibility as _elig

        _subject = db.query(User).filter(User.id == req.user_id).first()
        if _subject is not None and _elig.occupies_a_place(
            db, user=_subject, space=space,
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "This person is already a member. Remove them from "
                    "the collective instead."
                ),
            )
    elif req.status != "pending":
        raise HTTPException(status_code=409, detail=f"Request is already {req.status}.")

    req.status = "declined"
    from datetime import datetime as _dt
    req.updated_at = _dt.utcnow()
    db.commit()
    return {"declined": True}


# ---------------------------------------------------------------------------
# Pathways
# ---------------------------------------------------------------------------

@router.get("/spaces/{slug}/pathways", response_model=list[PathwayResponse])
def list_pathways(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    space = _get_managed_space(slug, current_user, db)
    pathways = (
        db.query(Pathway)
        .filter(Pathway.space_id == space.id)
        .order_by(Pathway.position)
        .all()
    )
    result = []
    for p in pathways:
        step_count = db.query(PathwayStep).filter(PathwayStep.pathway_id == p.id).count()
        result.append({
            "id": p.id,
            "slug": p.slug,
            "title": p.title,
            "description": p.description,
            "practice_body": p.practice_body,
            "cover_image_url": p.cover_image_url,
            "status": p.status.value if hasattr(p.status, "value") else str(p.status),
            "access_type": p.access_type,
            "visibility": pathway_visibility.resolve_visibility(p.visibility),
            "pricing_mode": getattr(p, "pricing_mode", "legacy") or "legacy",
            "price_cents": p.price_cents,
            "currency": p.currency,
            "billing_interval": p.billing_interval,
            "is_sequential": p.is_sequential,
            "pathway_type": (
                p.pathway_type.value if hasattr(p.pathway_type, "value")
                else str(p.pathway_type)
            ),
            "position": p.position,
            "step_count": step_count,
            "updated_at": p.updated_at,
            "created_at": p.created_at,
        })
    return result


@router.get("/spaces/{slug}/pathways/{pathway_slug}", response_model=PathwayResponse)
def get_pathway(
    slug: str,
    pathway_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step_count = db.query(PathwayStep).filter(PathwayStep.pathway_id == pathway.id).count()
    return {
        "id": pathway.id,
        "slug": pathway.slug,
        "title": pathway.title,
        "description": pathway.description,
        "practice_body": pathway.practice_body,
        "cover_image_url": pathway.cover_image_url,
        "status": pathway.status.value if hasattr(pathway.status, "value") else str(pathway.status),
        "access_type": pathway.access_type,
        # Discovery, beside access and deliberately not folded into it.
        "visibility": pathway_visibility.resolve_visibility(pathway.visibility),
        "pricing_mode": getattr(pathway, "pricing_mode", "legacy") or "legacy",
        "price_cents": pathway.price_cents,
        "direct_purchase_enabled": bool(
            getattr(pathway, "direct_purchase_enabled", False)
        ),
        "multiple_purchase_options_enabled": (
            settings.pathway_multiple_purchase_options_enabled
        ),
        "currency": pathway.currency,
        "billing_interval": pathway.billing_interval,
        "is_sequential": pathway.is_sequential,
        "pathway_type": (
            pathway.pathway_type.value if hasattr(pathway.pathway_type, "value")
            else str(pathway.pathway_type)
        ),
        "position": pathway.position,
        "step_count": step_count,
        "updated_at": pathway.updated_at,
        "created_at": pathway.created_at,
    }


@router.post("/spaces/{slug}/pathways", response_model=PathwayResponse, status_code=201)
def create_pathway(
    slug: str,
    body: PathwayCreateRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    _ensure_creator_write_allowed(current_user, space, db)

    # Enforce plan-level Pathway cap (currently: Community = 5, others uncapped).
    from app.creator.plan_guards import guard_pathway_limit
    guard_pathway_limit(current_user, space, db)

    pslug = body.slug or _pathway_slug(space, body.title, None, db)
    existing = db.query(Pathway).filter(Pathway.space_id == space.id, Pathway.slug == pslug).first()
    if existing:
        pslug = _pathway_slug(space, body.title, None, db)

    max_pos = db.query(Pathway.position).filter(Pathway.space_id == space.id).order_by(Pathway.position.desc()).first()
    position = (max_pos[0] + 1) if max_pos else 0

    pathway = Pathway(
        id=str(uuid4()),
        space_id=space.id,
        slug=pslug,
        title=body.title.strip(),
        description=body.description,
        practice_body=body.practice_body,
        status=body.status,
        is_sequential=body.is_sequential,
        position=position,
        access_type=body.access_type,
        price_cents=body.price_cents,
        currency=body.currency,
        billing_interval=body.billing_interval,
    )
    db.add(pathway)
    db.flush()

    # Channels are no longer created from here. Conversations are
    # managed in one place — Creator Studio → Conversations → Channels
    # — because a channel created alongside a Pathway could never
    # afterwards be renamed, re-scoped, or linked to a second Pathway.
    # ``body.create_channel`` is still accepted so an older client does
    # not 422, and deliberately ignored. Existing channels are
    # untouched; nothing is deleted or unlinked by this.

    # A Pathway created straight into ``active`` is available to members
    # from birth, so this is its first-availability moment. Created as a
    # draft — the normal case — announces nothing, and the publish that
    # follows later is what announces.
    announcement = announce_if_newly_available(
        db, pathway, actor_user_id=current_user.id,
    )
    # Collective activity is recorded whether or not anyone is told:
    # the indicator is a quiet signal, the announcement is a message.
    activity_producers.record_pathway_published(
        db, pathway, actor_user_id=current_user.id,
    )

    # Stage 2B — keep ``direct_purchase_enabled`` a true mirror of what
    # the direct door sells while the gate is shut, so opening the gate
    # changes no Pathway's behaviour. No-op once it is open: the
    # creator's own control owns the column from then on.
    _direct_offer.sync_direct_offer_flag(pathway)

    db.commit()
    db.refresh(pathway)
    if announcement is not None:
        schedule_routing_if_needed(
            background_tasks, announcement, PATHWAY_ANNOUNCEMENT_EVENT,
        )
    return {
        **{c: getattr(pathway, c) for c in ["id", "slug", "title", "description", "practice_body",
                                             "cover_image_url", "access_type", "pricing_mode", "price_cents",
                                             "currency", "billing_interval", "is_sequential", "position",
                                             "updated_at", "created_at"]},
        "status": pathway.status.value if hasattr(pathway.status, "value") else str(pathway.status),
        "step_count": 0,
    }


@router.patch("/spaces/{slug}/pathways/{pathway_slug}", response_model=PathwayResponse)
def update_pathway(
    slug: str,
    pathway_slug: str,
    body: PathwayUpdateRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    _ensure_creator_write_allowed(current_user, space, db)
    pathway = _get_pathway(space, pathway_slug, db)

    updates = body.model_dump(exclude_unset=True)
    # Captured before the loop, because the currency guard below must
    # ask "did this Pathway have a price *before* this request" rather
    # than "does it have one by the time I reach the currency field".
    # Those differ: ``model_dump`` yields fields in schema-declaration
    # order, so ``price_cents`` is applied first, and a request that
    # legitimately sets a price and a currency together would have been
    # refused by its own other half.
    _had_price_before_update = pathway.price_cents is not None
    for field, val in updates.items():
        if field == "title" and val is not None:
            pathway.title = val.strip()
        elif field in ("description", "practice_body"):
            setattr(pathway, field, (val.strip() or None) if val else None)
        elif field == "status" and val is not None:
            pathway.status = val
        elif field == "is_sequential" and val is not None:
            pathway.is_sequential = val
        elif field == "access_type" and val is not None:
            pathway.access_type = val
        elif field == "pricing_mode" and val is not None:
            pathway.pricing_mode = val
        elif field in ("price_cents", "billing_interval"):
            setattr(pathway, field, val)
        elif field == "direct_purchase_enabled" and val is not None:
            # Stage 2B — the creator's own say over whether their saved
            # price is on sale. Separate from ``price_cents`` because
            # Stage 2A made a preserved price the default: storing an
            # amount and offering it are different acts.
            #
            # Refused while the gate is shut rather than ignored. With
            # the gate shut this column is a maintained mirror (see
            # ``sync_direct_offer_flag``, which runs a few lines below
            # and would overwrite anything written here), so accepting
            # the field would tell a creator their choice was saved
            # when it was about to be discarded. ``pricing_mode`` is
            # the control that works today.
            if not settings.pathway_multiple_purchase_options_enabled:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Individual purchase alongside Payment Options is "
                        "not enabled yet."
                    ),
                )
            pathway.direct_purchase_enabled = bool(val)
        elif field == "currency" and val is not None:
            # Stage 2A — currency is fixed once set.
            #
            # A creator may edit the price within the currency they
            # chose; they may not re-denominate a Pathway that has
            # already sold. Existing PaymentTransactions are recorded
            # in the original currency, and silently changing the
            # column would make a creator's own earnings unreadable
            # without converting anything.
            #
            # Enforced here rather than only in the form, because the
            # form was the thing getting it wrong: Pathway Settings
            # sent ``currency: 'AUD'`` on every save where the Pathway
            # was not a legacy paid one, which silently reset a stored
            # USD Pathway to AUD.
            #
            # Keyed on whether a price exists, not merely on the
            # column being populated. ``pathways.currency`` is NOT NULL
            # with a server default of ``'AUD'``, so *every* row has a
            # currency from the moment it is created — including a free
            # Pathway whose creator never chose one. Refusing on the
            # column alone would trap a free Pathway in AUD forever and
            # make it unsellable in any other currency, which protects
            # nothing: with no price, there is no amount denominated in
            # it and no transaction recorded against it.
            #
            # Once an amount exists, the currency is the creator's
            # decision and is fixed. That is the case the requirement
            # is about — "creators may edit the price within the
            # established currency".
            incoming = val.upper()
            existing = (pathway.currency or "").upper()
            if existing and _had_price_before_update and incoming != existing:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"This Pathway's price is set in {existing} and "
                        f"its currency cannot be changed. Edit the "
                        f"amount instead, or create a new Pathway to "
                        f"sell in a different currency."
                    ),
                )
            pathway.currency = incoming
        elif field == "cover_image_url":
            pathway.cover_image_url = _normalise_banner_image(val)
        elif field == "pathway_type" and val is not None:
            # Type is a hot-switch: no data is migrated or dropped. The
            # frontend surfaces a confirmation when the pathway has
            # enrolments; we don't hard-block here so an operator can
            # correct a mistake even on an active pathway.
            pathway.pathway_type = val
        elif field == "visibility" and val is not None:
            # Discovery only. Narrowing it hides the card and the About
            # page from strangers; it revokes nothing, because no
            # entitlement and no membership is read from this column.
            # Already normalised by the schema validator, which shares
            # ``pathway_visibility``'s vocabulary.
            pathway.visibility = val

    # First availability, if this update is what caused it. Emitted
    # before the commit so the announcement and the publication share
    # one transaction; idempotent on (pathway, Collective), so
    # republishing after a return to draft announces nothing.
    announcement = announce_if_newly_available(
        db, pathway, actor_user_id=current_user.id,
    )
    # Collective activity is recorded whether or not anyone is told:
    # the indicator is a quiet signal, the announcement is a message.
    activity_producers.record_pathway_published(
        db, pathway, actor_user_id=current_user.id,
    )

    # Stage 2B — keep ``direct_purchase_enabled`` a true mirror of what
    # the direct door sells while the gate is shut, so opening the gate
    # changes no Pathway's behaviour. No-op once it is open: the
    # creator's own control owns the column from then on.
    _direct_offer.sync_direct_offer_flag(pathway)

    db.commit()
    db.refresh(pathway)
    if announcement is not None:
        schedule_routing_if_needed(
            background_tasks, announcement, PATHWAY_ANNOUNCEMENT_EVENT,
        )
    step_count = db.query(PathwayStep).filter(PathwayStep.pathway_id == pathway.id).count()
    return {
        **{c: getattr(pathway, c) for c in ["id", "slug", "title", "description", "practice_body",
                                             "cover_image_url", "access_type", "pricing_mode", "price_cents",
                                             "currency", "billing_interval", "is_sequential", "position",
                                             "updated_at", "created_at"]},
        "status": pathway.status.value if hasattr(pathway.status, "value") else str(pathway.status),
        # Read back through the resolver, so the editor is shown the
        # effective value rather than whatever bytes the column holds.
        "visibility": pathway_visibility.resolve_visibility(pathway.visibility),
        "pathway_type": (
            pathway.pathway_type.value if hasattr(pathway.pathway_type, "value")
            else str(pathway.pathway_type)
        ),
        "step_count": step_count,
    }


@router.delete(
    "/spaces/{slug}/pathways/{pathway_slug}",
    status_code=204,
    summary=(
        "Permanently delete a draft pathway that was never published "
        "and that nobody has acquired, enrolled in or worked through"
    ),
)
def delete_pathway(
    slug: str,
    pathway_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Delete, and only where there is nothing to preserve.

    This endpoint used to be ``db.delete(pathway); db.commit()`` with no
    checks at all, which is Sentry FC-API-D. Twenty foreign keys point
    at ``pathways``; one carries ``RESTRICT``, so the database refused
    some deletes as an unhandled 500 and permitted the rest — including
    deletes that cascaded away members' entitlements, enrolments,
    progress and written reflections, and left their payments pointing
    at nothing. ``services.pathway_deletion`` holds the full dependency
    census and the reasoning; see its module docstring.

    The shape is ``delete_offering``'s, deliberately:

    1. **Lock the row.** The eligibility checks are otherwise a read
       followed by a write with a gap, and a concurrent publish lands in
       that gap — ``update_pathway`` would set ``status='active'`` and
       announce it while this request was still deciding on checks that
       were true a moment ago.
    2. **Refuse with 409**, naming the reason, when anything must
       outlive the delete.
    3. **Remove what this pathway owns** — its own never-sold draft
       Payment Option and its own empty conversation Channel. Those
       exist only to serve this pathway and nobody else can reach them,
       so they are part of what gets deleted rather than blockers. That
       distinction is the whole reason FC-API-D was a dead end: the
       pathway could not be deleted because of its own Payment Option,
       and then the Collective could not be deleted because of the same
       option.
    4. **Catch ``IntegrityError`` and answer 409.** A reference that
       exists is a refusal, and a refusal is not a 500. This is the
       backstop for any future foreign key nobody updated the census
       for.
    """
    from sqlalchemy.exc import IntegrityError

    from app.services import pathway_commerce, pathway_deletion

    space = _get_managed_space(slug, current_user, db)
    _ensure_creator_write_allowed(current_user, space, db)
    pathway = _get_pathway(space, pathway_slug, db)

    db.query(Pathway).filter(Pathway.id == pathway.id).with_for_update().one()
    db.refresh(pathway)

    blocked = pathway_deletion.blocking_reference(db, pathway)
    if blocked:
        raise HTTPException(status_code=409, detail=blocked)

    pathway_id = pathway.id
    try:
        pathway_commerce.delete_owned_commerce_rows(db, pathway)
        pathway_deletion.delete_owned_conversation_channels(db, pathway)
        db.delete(pathway)
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.warning(
            "pathway delete refused by a foreign key: id=%s space=%s",
            pathway_id, space.id,
        )
        raise HTTPException(
            status_code=409,
            detail=(
                "Something else in this Collective still refers to this "
                "pathway, so it cannot be permanently deleted. Nothing "
                "has been changed."
            ),
        ) from None

    logger.info(
        "pathway deleted: id=%s space=%s by=%s",
        pathway_id, space.id, current_user.id,
    )


@router.post("/spaces/{slug}/pathways/{pathway_slug}/cover", response_model=PathwayResponse)
def upload_pathway_cover(
    slug: str,
    pathway_slug: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """The replacement is stored, and committed, before the old one is
    removed — see ``_replace_stored_image``. It used to be the other
    way round: the old cover was deleted first, so a ``save_file`` that
    failed after that point left the Pathway with no cover file and a
    column still pointing at the one just deleted, with no error
    handling to catch it. FC-API-12 (31 Dec 2026)."""
    def _refetch() -> Pathway:
        space = _get_managed_space(slug, current_user, db)
        return _get_pathway(space, pathway_slug, db)

    pathway = _replace_stored_image(
        db,
        refetch=_refetch,
        get_url=lambda pw: pw.cover_image_url,
        set_url=lambda pw, url: setattr(pw, "cover_image_url", url),
        file=file,
        allowed_extensions=("jpg", "jpeg", "png"),
        bad_extension_detail="Only JPG and PNG images are allowed.",
        default_filename="cover.jpg",
        default_content_type="image/jpeg",
        storage_subdir="pathway-covers",
    )
    step_count = db.query(PathwayStep).filter(PathwayStep.pathway_id == pathway.id).count()
    return {
        **{c: getattr(pathway, c) for c in ["id", "slug", "title", "description", "practice_body",
                                             "cover_image_url", "access_type", "pricing_mode", "price_cents",
                                             "currency", "billing_interval", "is_sequential", "position",
                                             "updated_at", "created_at"]},
        "status": pathway.status.value if hasattr(pathway.status, "value") else str(pathway.status),
        "step_count": step_count,
    }


@router.post("/spaces/{slug}/pathways/reorder", status_code=204)
def reorder_pathways(
    slug: str,
    body: ReorderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    for i, pid in enumerate(body.ids):
        db.query(Pathway).filter(Pathway.id == pid, Pathway.space_id == space.id).update({"position": i})
    db.commit()


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

@router.get("/spaces/{slug}/pathways/{pathway_slug}/sections", response_model=list[SectionResponse])
def list_sections(
    slug: str,
    pathway_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[PathwaySection]:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    return (
        db.query(PathwaySection)
        .filter(PathwaySection.pathway_id == pathway.id)
        .order_by(PathwaySection.position)
        .all()
    )


@router.post("/spaces/{slug}/pathways/{pathway_slug}/sections", response_model=SectionResponse, status_code=201)
def create_section(
    slug: str,
    pathway_slug: str,
    body: SectionCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PathwaySection:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    max_pos = (
        db.query(PathwaySection.position)
        .filter(PathwaySection.pathway_id == pathway.id)
        .order_by(PathwaySection.position.desc())
        .first()
    )
    position = (max_pos[0] + 1) if max_pos else 0
    section = PathwaySection(
        id=str(uuid4()),
        pathway_id=pathway.id,
        title=body.title,
        position=position,
        banner_image_url=_normalise_banner_image(body.banner_image_url),
    )
    db.add(section)
    db.commit()
    db.refresh(section)
    return section


@router.patch("/spaces/{slug}/pathways/{pathway_slug}/sections/{section_id}", response_model=SectionResponse)
def update_section(
    slug: str,
    pathway_slug: str,
    section_id: str,
    body: SectionUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PathwaySection:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    section = db.query(PathwaySection).filter(
        PathwaySection.id == section_id, PathwaySection.pathway_id == pathway.id
    ).first()
    if not section:
        raise HTTPException(status_code=404, detail="Section not found.")
    if body.title is not None:
        section.title = body.title
    # banner_image_url: distinguish "not provided" from "explicitly cleared (null)"
    update = body.model_dump(exclude_unset=True)
    if "banner_image_url" in update:
        section.banner_image_url = _normalise_banner_image(update["banner_image_url"])
    db.commit()
    db.refresh(section)
    return section


@router.delete("/spaces/{slug}/pathways/{pathway_slug}/sections/{section_id}", status_code=204)
def delete_section(
    slug: str,
    pathway_slug: str,
    section_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    section = db.query(PathwaySection).filter(
        PathwaySection.id == section_id, PathwaySection.pathway_id == pathway.id
    ).first()
    if not section:
        raise HTTPException(status_code=404, detail="Section not found.")
    # Unlink steps from this section before deleting
    db.query(PathwayStep).filter(PathwayStep.section_id == section_id).update({"section_id": None})
    db.delete(section)
    db.commit()


@router.post("/spaces/{slug}/pathways/{pathway_slug}/sections/reorder", status_code=204)
def reorder_sections(
    slug: str,
    pathway_slug: str,
    body: ReorderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    for i, sid in enumerate(body.ids):
        db.query(PathwaySection).filter(
            PathwaySection.id == sid, PathwaySection.pathway_id == pathway.id
        ).update({"position": i})
    db.commit()


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

@router.get("/spaces/{slug}/pathways/{pathway_slug}/steps", response_model=list[StepResponse])
def list_steps(
    slug: str,
    pathway_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[PathwayStep]:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    return (
        db.query(PathwayStep)
        .filter(PathwayStep.pathway_id == pathway.id)
        .order_by(PathwayStep.position)
        .all()
    )


@router.get("/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}", response_model=StepResponse)
def get_step(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> PathwayStep:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = db.query(PathwayStep).filter(
        PathwayStep.pathway_id == pathway.id,
        PathwayStep.slug == step_slug,
    ).first()
    if not step:
        raise HTTPException(status_code=404, detail="Step not found.")
    return step


@router.post("/spaces/{slug}/pathways/{pathway_slug}/steps", response_model=StepResponse, status_code=201)
def create_step(
    slug: str,
    pathway_slug: str,
    body: StepCreateRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PathwayStep:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)

    sslug = body.slug or _step_slug(pathway, body.title, None, db)
    max_pos = db.query(PathwayStep.position).filter(PathwayStep.pathway_id == pathway.id).order_by(PathwayStep.position.desc()).first()
    position = (max_pos[0] + 1) if max_pos else 0

    section_position: int | None = None
    if body.section_id:
        max_sec_pos = (
            db.query(PathwayStep.section_position)
            .filter(PathwayStep.section_id == body.section_id, PathwayStep.section_position.isnot(None))
            .order_by(PathwayStep.section_position.desc())
            .first()
        )
        section_position = (max_sec_pos[0] + 1) if max_sec_pos else 0

    step = PathwayStep(
        id=str(uuid4()),
        pathway_id=pathway.id,
        slug=sslug,
        title=body.title.strip(),
        content_type=body.content_type,
        content_body=body.content_body,
        content_url=body.content_url,
        estimated_minutes=body.estimated_minutes,
        is_required=body.is_required,
        position=position,
        section_id=body.section_id,
        section_position=section_position,
        reflection_enabled=body.reflection_enabled,
        discussion_enabled=body.discussion_enabled,
        banner_image_url=_normalise_banner_image(body.banner_image_url),
    )
    db.add(step)
    db.commit()
    db.refresh(step)

    # Nothing is announced here, and the step is a draft, which are the
    # same fact said twice.
    #
    # Creating a step used to be the moment it became public: on a live
    # Pathway it notified every active member and recorded shared
    # activity, both pointing at a step that was usually a title and
    # nothing else. The announcement now belongs to the moment the
    # creator publishes it — see ``update_step`` — because that is the
    # first moment there is something to announce. ``background_tasks``
    # stays on the signature: the publish transition arrives through
    # ``update_step``, and removing a parameter from a route's contract
    # is not this change's business.
    return step


def _archive_step_activity(db: Session, step: PathwayStep) -> None:
    """Withdraw the shared activity row announcing this step.

    Called when a published step returns to draft: members can no
    longer open it, so a feed entry linking to it would be a dead end.
    ``archived_at`` is the column the shared feed and its unread count
    already filter on, so one timestamp removes the row from both.

    Swallows its own failure for the same reason the producers do —
    losing an activity row is a smaller harm than refusing a creator
    the action they asked for.
    """
    from app.models.activity import Activity
    from app.services.activity_producers import step_key

    try:
        (
            db.query(Activity)
            .filter(
                Activity.dedupe_key == step_key(step.id),
                Activity.archived_at.is_(None),
            )
            .update(
                {Activity.archived_at: datetime.utcnow()},
                synchronize_session=False,
            )
        )
    except Exception:
        logger.exception(
            "activity: could not archive the row for step %s", step.id,
        )


@router.patch("/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}", response_model=StepResponse)
def update_step(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    body: StepUpdateRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PathwayStep:
    """Edit a step, and — when asked explicitly — publish it or return
    it to draft.

    The publication transition lives here rather than in a route of its
    own because that is the pattern the rest of Creator Studio already
    uses: a Payment Option and a Payment Plan are published by PATCHing
    ``status``, and a creator pressing Publish on a step should not
    meet a differently-shaped API. ``exclude_unset`` is what keeps it
    safe — the step editor never sends ``publication_status``, so
    saving content cannot publish anything.

    Publishing is the moment a step becomes news. The announcement and
    the shared activity row that used to fire on *creation* fire here,
    on the draft → published transition, and still only when the
    Pathway itself is open to members: publishing the steps of a draft
    Pathway tells nobody anything, which is what makes building a new
    Pathway quiet.
    """
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = db.query(PathwayStep).filter(
        PathwayStep.pathway_id == pathway.id, PathwayStep.slug == step_slug
    ).first()
    if not step:
        raise HTTPException(status_code=404, detail="Step not found.")

    # Use model_fields_set so null values in JSON explicitly clear the field
    update = body.model_dump(exclude_unset=True)
    if "title" in update and update["title"] is not None:
        step.title = update["title"].strip()
    if "content_type" in update and update["content_type"] is not None:
        step.content_type = update["content_type"]
    if "content_body" in update:
        step.content_body = update["content_body"] or None
    if "content_url" in update:
        step.content_url = update["content_url"] or None
    if "estimated_minutes" in update:
        step.estimated_minutes = update["estimated_minutes"]
    if "is_required" in update and update["is_required"] is not None:
        step.is_required = update["is_required"]
    if "reflection_enabled" in update and update["reflection_enabled"] is not None:
        step.reflection_enabled = update["reflection_enabled"]
    if "discussion_enabled" in update and update["discussion_enabled"] is not None:
        step.discussion_enabled = update["discussion_enabled"]
    if "banner_image_url" in update:
        step.banner_image_url = _normalise_banner_image(update["banner_image_url"])
    if "section_id" in update:
        new_section_id = update["section_id"]
        if new_section_id != step.section_id:
            step.section_id = new_section_id
            if new_section_id:
                # Place at end of the new section
                max_sec_pos = (
                    db.query(PathwayStep.section_position)
                    .filter(
                        PathwayStep.section_id == new_section_id,
                        PathwayStep.id != step.id,
                        PathwayStep.section_position.isnot(None),
                    )
                    .order_by(PathwayStep.section_position.desc())
                    .first()
                )
                step.section_position = (max_sec_pos[0] + 1) if max_sec_pos else 0
            else:
                step.section_position = None

    # Drip scheduling — accept the discriminator and only the columns
    # relevant to it. This keeps the schema tolerant of clients that
    # send stale fields when they switch release types.
    if "release_type" in update and update["release_type"] is not None:
        step.release_type = update["release_type"]
    if "release_offset_days" in update:
        step.release_offset_days = update["release_offset_days"]
    if "release_at" in update:
        v = update["release_at"]
        if v is not None and getattr(v, "tzinfo", None) is not None:
            v = v.astimezone(tz=None).replace(tzinfo=None)
        step.release_at = v
    if "release_timezone" in update:
        step.release_timezone = update["release_timezone"] or None
    if "release_previous_state" in update and update["release_previous_state"] is not None:
        step.release_previous_state = update["release_previous_state"]

    # ── Publication ───────────────────────────────────────────────
    #
    # Read the before-state from the row as it stands, so "it was a
    # draft and now it is not" is a fact about this request rather than
    # an assumption about what the client believed.
    was_published = step_visibility.is_published(step)
    newly_published = False
    returned_to_draft = False
    if update.get("publication_status") is not None:
        step.publication_status = update["publication_status"]
        now_published = step.publication_status == step_visibility.PUBLISHED
        newly_published = now_published and not was_published
        returned_to_draft = was_published and not now_published

    db.commit()
    db.refresh(step)

    if newly_published:
        # Both guarded by ``is_member_visible`` exactly as they were at
        # creation: a step published into a Pathway members cannot open
        # announces nothing, and announces it again for free when the
        # Pathway opens, because the Pathway's own announcement covers
        # the whole journey.
        if is_member_visible(db, pathway):
            background_tasks.add_task(trigger_new_step, step.id, current_user.id)
        # Silent for a drip step — that opens at a different moment for
        # each member, so a shared row cannot describe it. See
        # ``activity_producers``.
        activity_producers.record_step_published(
            db, step, actor_user_id=current_user.id,
        )
        db.commit()
    elif returned_to_draft:
        # The step is no longer reachable, so its activity row must not
        # keep pointing members at it. Archiving is the mechanism the
        # feed already filters on, and it is the honest one: the row
        # records something that did happen, and is withdrawn rather
        # than deleted.
        #
        # Republishing does not bring it back. One announcement per
        # step, ever — the same rule the dedupe key has always enforced
        # for a Pathway republished after a return to draft.
        _archive_step_activity(db, step)
        db.commit()

    return step


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/duplicate",
    response_model=StepResponse,
    status_code=201,
)
def duplicate_pathway_step(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PathwayStep:
    """Copy a step's content into a new step immediately after it.

    For a creator whose steps share a shape — introduction, content,
    reflection, exercise, resources — so the scaffolding is built once.
    What is copied, what is not, and why member activity cannot follow
    are all in ``services/pathway_step_duplication``.

    **Nothing is announced.** ``create_step`` queues ``trigger_new_step``
    and records shared activity, because adding a step to a Pathway
    members can open is news. A duplicate is not: it arrives carrying
    somebody else's words and is about to be rewritten. Telling members
    twice about one piece of content — once for the copy, once for
    whatever it becomes — would be worse than telling them late, and the
    step-added email is deliberately off anyway.

    **Same Pathway only.** The duplicate keeps ``pathway_id``, and
    copying into another Pathway is not this operation.

    Concurrency: the Pathway row is locked for the duration, so two
    duplications in the same Pathway serialise rather than computing
    the same insert position and shifting each other's rows.
    """
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)

    # Serialise duplications within this Pathway. The shift below is
    # ``position + 1 WHERE position > source``; two of those running
    # against overlapping rows without a lock can both read the same
    # source position and both insert at it.
    db.query(Pathway).filter(Pathway.id == pathway.id).with_for_update().first()

    source = _get_step(pathway, step_slug, db)

    from app.services.pathway_step_duplication import (
        copied_title,
        duplicate_step,
    )

    new_slug = _step_slug(pathway, copied_title(source.title), None, db)
    duplicate = duplicate_step(db, source, slug=new_slug)
    db.commit()
    db.refresh(duplicate)
    return duplicate


@router.delete("/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}", status_code=204)
def delete_step(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = db.query(PathwayStep).filter(
        PathwayStep.pathway_id == pathway.id, PathwayStep.slug == step_slug
    ).first()
    if not step:
        raise HTTPException(status_code=404, detail="Step not found.")
    db.delete(step)
    db.commit()


# ---------------------------------------------------------------------------
# Manual step releases — the "waiting members" caretaker workflow
# ---------------------------------------------------------------------------


class WaitingMember(BaseModel):
    user_id: str
    display_name: str
    email: str | None = None


class ManualStepEntry(BaseModel):
    step_id: str
    step_slug: str
    step_title: str
    pathway_slug: str
    pathway_title: str
    waiting: list[WaitingMember]


@router.get(
    "/spaces/{slug}/pathways/{pathway_slug}/manual-releases",
    response_model=list[ManualStepEntry],
)
def list_manual_release_state(
    slug: str,
    pathway_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[ManualStepEntry]:
    """List manual-release steps in this pathway and, for each, the
    enrolled members who have not yet been released. The list stays
    small on purpose — no enrolment metrics, no time-since-enrolled
    scoreboard, just the caretaker's queue of decisions."""
    from app.models.user import User as UserModel
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    steps = (
        db.query(PathwayStep)
        .filter(
            PathwayStep.pathway_id == pathway.id,
            PathwayStep.release_type == "manual",
        )
        .order_by(PathwayStep.position)
        .all()
    )
    if not steps:
        return []

    enrolled_user_ids = {
        row.user_id
        for row in db.query(Enrollment.user_id)
        .filter(Enrollment.pathway_id == pathway.id, Enrollment.status == "active")
        .all()
    }
    if not enrolled_user_ids:
        return [
            ManualStepEntry(
                step_id=s.id, step_slug=s.slug, step_title=s.title,
                pathway_slug=pathway.slug, pathway_title=pathway.title,
                waiting=[],
            )
            for s in steps
        ]

    users_by_id = {
        u.id: u
        for u in db.query(UserModel).filter(UserModel.id.in_(enrolled_user_ids)).all()
    }

    released_by_step: dict[str, set[str]] = {s.id: set() for s in steps}
    for row in db.query(
        PathwayStepManualRelease.step_id, PathwayStepManualRelease.user_id,
    ).filter(PathwayStepManualRelease.step_id.in_({s.id for s in steps})).all():
        released_by_step.setdefault(row.step_id, set()).add(row.user_id)

    entries: list[ManualStepEntry] = []
    for s in steps:
        waiting_ids = enrolled_user_ids - released_by_step[s.id]
        waiting = sorted(
            (
                WaitingMember(
                    user_id=uid,
                    display_name=users_by_id[uid].name or users_by_id[uid].email.split("@")[0],
                    email=users_by_id[uid].email,
                )
                for uid in waiting_ids if uid in users_by_id
            ),
            key=lambda m: (m.display_name or "").lower(),
        )
        entries.append(ManualStepEntry(
            step_id=s.id, step_slug=s.slug, step_title=s.title,
            pathway_slug=pathway.slug, pathway_title=pathway.title,
            waiting=waiting,
        ))
    return entries


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/release-for/{user_id}",
    status_code=204,
)
def release_step_for_member(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Idempotent — releasing a step for the same member twice is a
    no-op (the unique constraint absorbs the duplicate)."""
    import uuid as _uuid
    from sqlalchemy.exc import IntegrityError as _IntegrityError

    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = db.query(PathwayStep).filter(
        PathwayStep.pathway_id == pathway.id, PathwayStep.slug == step_slug
    ).first()
    if not step:
        raise HTTPException(status_code=404, detail="Step not found.")

    row = PathwayStepManualRelease(
        id=str(_uuid.uuid4()),
        step_id=step.id,
        user_id=user_id,
        released_by=current_user.id,
    )
    db.add(row)
    try:
        db.commit()
    except _IntegrityError:
        db.rollback()  # already released → treat as success


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/publish-all",
    response_model=PublishAllStepsResponse,
)
def publish_all_draft_steps(
    slug: str,
    pathway_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PublishAllStepsResponse:
    """Publish every draft step in a Pathway that is not itself open.

    For the creator building a new Pathway, who would otherwise press
    Publish once per step for a twenty-week term before pressing it
    once more for the Pathway. Nothing else about the Pathway changes:
    the steps keep their content, their order and their release rules,
    and **the Pathway stays exactly as unpublished as it was**. Opening
    it is still a separate, deliberate act.

    **Refused (409) once the Pathway is open to members.** Not a
    technical limit — publishing N steps into a live Pathway is N
    announcements, and sending a member five "new step" notifications
    in one click is the thing the whole release exists to avoid. A
    creator adding steps to a live Pathway publishes them one at a
    time, on purpose, which is also the only way they can judge each
    one as news. The guard reads ``is_member_visible``, the same
    predicate the announcements read, so the two cannot disagree about
    what "open" means.

    Silent by construction, therefore: the only Pathways this runs on
    are ones no announcement would fire for. It is not a second
    publishing mechanism with its own notification policy — it is the
    individual action applied to the steps that are already waiting.
    """
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)

    if is_member_visible(db, pathway):
        raise HTTPException(
            status_code=409,
            detail=(
                "This Pathway is open to members, so each step is "
                "published on its own — publishing several at once "
                "would announce each of them separately."
            ),
        )

    drafts = (
        db.query(PathwayStep)
        .filter(
            PathwayStep.pathway_id == pathway.id,
            PathwayStep.publication_status != step_visibility.PUBLISHED,
        )
        .order_by(PathwayStep.position)
        .all()
    )
    for step in drafts:
        step.publication_status = step_visibility.PUBLISHED
    db.commit()

    return PublishAllStepsResponse(
        published_count=len(drafts),
        pathway_status=(
            pathway.status.value if hasattr(pathway.status, "value")
            else str(pathway.status)
        ),
    )


@router.post("/spaces/{slug}/pathways/{pathway_slug}/steps/reorder", status_code=204)
def reorder_steps(
    slug: str,
    pathway_slug: str,
    body: ReorderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Reorder all steps in a flat (no-sections) pathway by global position."""
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    for i, sid in enumerate(body.ids):
        db.query(PathwayStep).filter(
            PathwayStep.id == sid, PathwayStep.pathway_id == pathway.id
        ).update({"position": i})
    db.commit()


@router.post("/spaces/{slug}/pathways/{pathway_slug}/steps/unsectioned/reorder", status_code=204)
def reorder_unsectioned_steps(
    slug: str,
    pathway_slug: str,
    body: ReorderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Reorder unsectioned steps by global position."""
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    for i, sid in enumerate(body.ids):
        db.query(PathwayStep).filter(
            PathwayStep.id == sid,
            PathwayStep.pathway_id == pathway.id,
            PathwayStep.section_id.is_(None),
        ).update({"position": i})
    db.commit()


@router.post("/spaces/{slug}/pathways/{pathway_slug}/sections/{section_id}/steps/reorder", status_code=204)
def reorder_section_steps(
    slug: str,
    pathway_slug: str,
    section_id: str,
    body: ReorderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Reorder steps within a section by section_position."""
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    section = db.query(PathwaySection).filter(
        PathwaySection.id == section_id, PathwaySection.pathway_id == pathway.id
    ).first()
    if not section:
        raise HTTPException(status_code=404, detail="Section not found.")
    for i, sid in enumerate(body.ids):
        db.query(PathwayStep).filter(
            PathwayStep.id == sid,
            PathwayStep.section_id == section_id,
        ).update({"section_position": i})
    db.commit()


# ---------------------------------------------------------------------------
# Step Resources
# ---------------------------------------------------------------------------

@router.get(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/resources",
    response_model=list[StepResourceResponse],
)
def list_step_resources(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[StepResource]:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)
    return (
        db.query(StepResource)
        .filter(StepResource.step_id == step.id)
        .order_by(StepResource.position)
        .all()
    )


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/resources",
    response_model=StepResourceResponse,
    status_code=201,
)
def create_step_resource(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    body: StepResourceCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> StepResource:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)

    max_pos = (
        db.query(StepResource.position)
        .filter(StepResource.step_id == step.id)
        .order_by(StepResource.position.desc())
        .first()
    )
    position = (max_pos[0] + 1) if max_pos else 0

    resource = StepResource(
        id=str(uuid4()),
        step_id=step.id,
        title=body.title,
        description=body.description,
        resource_type=body.resource_type,
        url=body.url,
        file_name=None,
        file_size=None,
        mime_type=None,
        position=position,
        is_downloadable=False,
    )
    db.add(resource)
    db.commit()
    db.refresh(resource)
    return resource


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/resources/upload",
    response_model=StepResourceResponse,
    status_code=201,
)
def upload_step_resource(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    title: str = Form(...),
    description: str | None = Form(None),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> StepResource:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)

    try:
        # Streamed — ``save_file`` accepts up to 200 MB and this handler
        # used to hold all of it in memory. Same reasoning as
        # ``upload_media``.
        with stream_to_temp(file, max_bytes=MAX_UPLOAD_BYTES) as spooled:
            rel_path, resource_type, size = save_file_streaming(
                spooled.path,
                original_name=file.filename or "upload",
                mime_type=file.content_type or "application/octet-stream",
                subdir=f"steps/{step.id}",
            )
    except UploadTooLarge:
        raise HTTPException(
            status_code=413, detail="File exceeds the 200 MB size limit.",
        )
    except EmptyUpload:
        raise HTTPException(status_code=422, detail="That file is empty.")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    max_pos = (
        db.query(StepResource.position)
        .filter(StepResource.step_id == step.id)
        .order_by(StepResource.position.desc())
        .first()
    )
    position = (max_pos[0] + 1) if max_pos else 0

    resource = StepResource(
        id=str(uuid4()),
        step_id=step.id,
        title=title.strip(),
        description=description.strip() if description else None,
        resource_type=resource_type,
        url=rel_path,
        file_name=file.filename,
        file_size=size,
        mime_type=file.content_type,
        position=position,
        is_downloadable=True,
    )
    db.add(resource)
    db.commit()
    db.refresh(resource)
    return resource


@router.patch(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/resources/{resource_id}",
    response_model=StepResourceResponse,
)
def update_step_resource(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    resource_id: str,
    body: StepResourceUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> StepResource:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)
    resource = _get_resource(step, resource_id, db)

    update = body.model_dump(exclude_unset=True)
    if "title" in update and update["title"] is not None:
        resource.title = update["title"].strip()
    if "description" in update:
        resource.description = (update["description"] or "").strip() or None
    if "url" in update and update["url"] is not None and resource.file_name is None:
        # Only allow URL edits on link-type resources (not uploaded files)
        resource.url = update["url"].strip() or None

    db.commit()
    db.refresh(resource)
    return resource


@router.delete(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/resources/{resource_id}",
    status_code=204,
)
def delete_step_resource(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    resource_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)
    resource = _get_resource(step, resource_id, db)

    # Clean up uploaded file if present
    if resource.url and resource.file_name:
        delete_file(resource.url)

    db.delete(resource)
    db.commit()


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

@router.get("/spaces/{slug}/events", response_model=list[EventResponse])
def list_events(
    slug: str,
    scope: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    """List Gatherings for a Collective (caretaker view).

    Optional `scope` query param mirrors the member endpoint:
      - 'upcoming' — current + live-in-progress, active only
      - 'archive'  — past (end < now), any status
    Omitting `scope` preserves the historical behaviour of returning
    every Gathering newest-first — used by pages that still show a
    combined list.
    """
    from datetime import datetime as _dt
    space = _get_managed_space(slug, current_user, db)

    query = db.query(Event).filter(Event.space_id == space.id)

    if scope in ("upcoming", "archive"):
        from sqlalchemy import or_
        end_marker = func.coalesce(
            Event.ends_at,
            Event.starts_at + text("INTERVAL '1 hour'"),
        )
        now = _dt.utcnow()
        if scope == "upcoming":
            # A dateless draft is on the current schedule.
            #
            # ``end_marker`` is NULL without a start, so every
            # comparison against it is NULL — which is not true, so a
            # duplicated Gathering awaiting its date passed neither
            # this filter nor the archive's and could not be found at
            # all. It belongs here: it is work in progress, not
            # history. ``ORDER BY starts_at ASC`` puts NULLs last in
            # Postgres, so it sits at the end of the schedule rather
            # than above today.
            query = query.filter(
                Event.status == "active",
                or_(end_marker > now, Event.starts_at.is_(None)),
            )
            query = query.order_by(Event.starts_at.asc())
        else:
            # Archive — everything that no longer belongs on the current
            # schedule: past by end-time, or cancelled, or archived, at
            # any time. ``archived`` was missing, so a Gathering archived
            # while still in the future fell out of BOTH scopes and became
            # unreachable in Creator Studio: ``upcoming`` excludes
            # non-active rows and ``archive`` only took past-or-cancelled.
            #
            # Widened on the creator side only. The member archive keeps
            # its existing shape deliberately: archiving is how a Creator
            # takes something off the member-facing schedule, so a future
            # archived Gathering surfacing in a member's archive would be
            # new exposure rather than a repair.
            query = query.filter(
                or_(
                    end_marker <= now,
                    Event.status.in_(["cancelled", "archived"]),
                )
            )
            query = query.order_by(Event.starts_at.desc())
    else:
        query = query.order_by(Event.starts_at.desc())

    events = query.all()
    event_ids = [e.id for e in events]
    booked_counts: dict[str, int] = {}
    attended_counts: dict[str, int] = {}
    no_show_counts: dict[str, int] = {}
    if event_ids:
        booked_counts = dict(
            db.query(EventBooking.event_id, func.count(EventBooking.id))
            .filter(EventBooking.event_id.in_(event_ids), EventBooking.status == "confirmed")
            .group_by(EventBooking.event_id)
            .all()
        )
        attended_counts = dict(
            db.query(EventBooking.event_id, func.count(EventBooking.id))
            .filter(EventBooking.event_id.in_(event_ids), EventBooking.attendance_status == "attended")
            .group_by(EventBooking.event_id)
            .all()
        )
        no_show_counts = dict(
            db.query(EventBooking.event_id, func.count(EventBooking.id))
            .filter(EventBooking.event_id.in_(event_ids), EventBooking.attendance_status == "no_show")
            .group_by(EventBooking.event_id)
            .all()
        )
    # Stage 3: bulk ticket-sales aggregates for paid Gatherings (no-op
    # cost when no paid events are in the list).
    from app.services.ticket_summary import bulk_ticket_summaries
    summaries = bulk_ticket_summaries(db, [e for e in events if e.booking_access_type == "paid_separately"])
    return [
        _event_to_dict(
            e,
            booked_counts.get(e.id, 0),
            attended_counts.get(e.id, 0),
            no_show_counts.get(e.id, 0),
            ticket_sales=(summaries[e.id].as_dict() if e.id in summaries else None),
        )
        for e in events
    ]


@router.get("/spaces/{slug}/events/{event_id}", response_model=EventResponse)
def get_event(
    slug: str,
    event_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    event = db.query(Event).filter(Event.id == event_id, Event.space_id == space.id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    booked_count = (
        db.query(func.count(EventBooking.id))
        .filter(EventBooking.event_id == event.id, EventBooking.status == "confirmed")
        .scalar()
    ) or 0
    ticket_sales_dict = None
    if event.booking_access_type == "paid_separately":
        from app.services.ticket_summary import ticket_summary_for
        ticket_sales_dict = ticket_summary_for(db, event).as_dict()
    return _event_to_dict(event, booked_count, ticket_sales=ticket_sales_dict)


def _event_to_dict(
    event: Event,
    booked_count: int = 0,
    attended_count: int = 0,
    no_show_count: int = 0,
    *,
    ticket_sales: dict | None = None,
) -> dict:
    access_type = normalise_access_type(getattr(event, 'booking_access_type', None))
    return {
        "id": event.id,
        "title": event.title,
        "description": event.description,
        "starts_at": event.starts_at,
        "ends_at": event.ends_at,
        "location_type": event.location_type.value if hasattr(event.location_type, "value") else str(event.location_type),
        "location_url": event.location_url,
        "recording_url": event.recording_url,
        "is_published": event.is_published,
        "is_public": event.is_public,
        "requires_booking": event.requires_booking,
        "capacity": event.capacity,
        # Creator-side, so never withheld — the editor reads its toggle
        # state from here, and a field that writes without reading back
        # shows the creator their setting silently reverting.
        "show_remaining_publicly": event.show_remaining_publicly,
        "booking_closes_at": event.booking_closes_at,
        "booking_note": event.booking_note,
        "booked_count": booked_count,
        "attended_count": attended_count,
        "no_show_count": no_show_count,
        "thumbnail_url": event.thumbnail_url,
        "status": event.status if event.status else "active",
        "recurrence_series_id": event.recurrence_series_id,
        "recurrence_label": event.recurrence_label,
        "recurrence_index": event.recurrence_index,
        "recurrence_total": event.recurrence_total,
        "series_id": getattr(event, "series_id", None),
        "created_at": event.created_at,
        # Gatherings 2.0 vocabulary (see services/gathering_types.py).
        # `booking_access_type` is normalised on the way out so legacy
        # rows still speak the current vocabulary.
        "gathering_type": getattr(event, 'gathering_type', 'other') or 'other',
        "attendance_format": getattr(event, 'attendance_format', 'online') or 'online',
        "venue_name": getattr(event, 'venue_name', None),
        # Public location. Creator-side, so never withheld — and
        # omitting it here is what made a creator's edit look like it
        # would not save: the editor fills its box from this payload,
        # so the box loaded blank however much the row held, and a save
        # that left it alone sent null. Same failure as the one the
        # ``show_remaining_publicly`` note above describes, one field
        # over: a field that writes without reading back shows the
        # creator their own value reverting.
        "venue_locality": getattr(event, 'venue_locality', None),
        "venue_address": getattr(event, 'venue_address', None),
        "access_instructions": getattr(event, 'access_instructions', None),
        "booking_access_type": access_type,
        "booking_required_pathway_id": getattr(event, 'booking_required_pathway_id', None),
        # Stage 3: standalone paid Gathering fields. Both are nullable on
        # non-paid events; the CHECK constraint guarantees published-paid
        # rows are never null.
        "ticket_price_cents": getattr(event, 'ticket_price_cents', None),
        "ticket_currency": getattr(event, 'ticket_currency', None),
        # Aggregate ticket-sales snapshot; only populated for paid events.
        "ticket_sales": ticket_sales if access_type == "paid_separately" else None,
    }


def _validate_ticket_config_or_400(
    access_type: str,
    is_published: bool,
    price_cents: int | None,
    currency: str | None,
) -> tuple[int | None, str | None]:
    """
    Validate ticket_price/currency according to Stage 3 rules:
      - Non-paid access types: force both fields to NULL (defensive —
        prevents stale ticket data leaking onto a free event).
      - Paid draft: allow NULL price/currency (creator saves WIP).
      - Paid + published: require price > 0 and supported currency.

    Raises HTTPException(400) with per-field detail on failure. Returns
    the (possibly cleaned) values to store.
    """
    if access_type != "paid_separately":
        return None, None
    if not is_published:
        # Draft-safe: normalise but don't require values yet.
        if currency is not None:
            try:
                from app.services.ticket_pricing import normalise_currency
                currency = normalise_currency(currency)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=400, detail={
                    "code": "invalid_ticket_currency",
                    "field": "ticket_currency",
                    "message": str(exc),
                })
        return price_cents, currency
    # Publish path: both required and must validate.
    from app.services.ticket_pricing import (
        TicketPricingError,
        validate_paid_gathering_price,
    )
    try:
        price, cur = validate_paid_gathering_price(price_cents, currency)
    except TicketPricingError as exc:
        # Attach a field name for the frontend to surface inline
        field = "ticket_price_cents" if price_cents in (None, 0) else "ticket_currency"
        raise HTTPException(status_code=400, detail={
            "code": "invalid_ticket_config",
            "field": field,
            "message": str(exc),
        })
    return price, cur


@router.post("/spaces/{slug}/events", response_model=EventResponse, status_code=201)
def create_event(
    slug: str,
    body: EventCreateRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    _ensure_creator_write_allowed(current_user, space, db)
    ticket_price, ticket_currency = _validate_ticket_config_or_400(
        body.booking_access_type, body.is_published,
        body.ticket_price_cents, body.ticket_currency,
    )
    # Validate optional Series membership — must belong to the same
    # Space. Rejects an id that references someone else's series or
    # a mistyped id early rather than persisting a dangling FK.
    resolved_series_id = _validate_series_id_for_space(body.series_id, space, db)
    # Series-pass invariant: an event with access_type='included_with_series'
    # must belong to a Series. Enforced here so the DB never carries an
    # unresolvable Series-pass gate.
    _enforce_series_pass_invariant(body.booking_access_type, resolved_series_id)

    # Settings come from the one shared mapping; this handler adds only
    # the columns a single Gathering owns. See
    # ``services/gathering_fields`` for why the list is not written out
    # twice any more.
    event = Event(
        id=str(uuid4()),
        space_id=space.id,
        created_by_id=current_user.id,
        starts_at=body.starts_at,
        ends_at=body.ends_at,
        series_id=resolved_series_id,
        **shared_event_fields(
            body,
            ticket_price_cents=ticket_price,
            ticket_currency=ticket_currency,
        ),
    )
    db.add(event)
    db.flush()

    # As with Pathways: no channel is created here any more. See the
    # note in the Pathway create handler. A creator publishes the
    # Gathering, then links it to a channel in Conversations — which is
    # also what lets three monthly circles share one.

    # Silent for a Series occurrence — the Series is the offering, and
    # counting both would make one term look like twenty Gatherings.
    activity_producers.record_gathering_published(
        db, event, actor_user_id=current_user.id,
    )

    # A Gathering created straight into published announces here; one
    # created as a draft announces when it is published, from the
    # update handler. Which announcement it is — a single Gathering, a
    # recurring schedule, or none because a Series will speak for it —
    # is decided in the service, not here.
    from app.services.publication_announcement import (
        announce_if_newly_published,
    )
    _announcement = announce_if_newly_published(
        db, event, actor_user_id=current_user.id,
    )

    db.commit()
    if _announcement is not None:
        schedule_routing_if_needed(
            background_tasks, _announcement.event, _announcement.event_type,
        )
    db.refresh(event)
    return _event_to_dict(event, 0)


@router.post(
    "/spaces/{slug}/events/{event_id}/duplicate",
    response_model=EventResponse,
    status_code=201,
)
def duplicate_event(
    slug: str,
    event_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Copy a standalone Gathering's configuration into a new draft.

    For running the same session again at a different time. Everything
    that describes *what the Gathering is* is carried over; everything
    that records *what happened at this one* is not.

    **The dates are deliberately not copied.** That is the point of
    the action — a duplicate with the original's time is just a
    conflicting double booking — so the new row is dateless and
    ``publish`` refuses it until a creator sets both. Migration 175
    made ``starts_at`` nullable for exactly this.

    **Nothing instance-specific comes with it.** No bookings, no
    AccessPasses, no payments or grants, no conversation channel or
    its membership, no attendance marks, no notifications. They are
    not filtered out of a copy — they are simply never read: this
    builds a new ``Event`` field by field rather than cloning a row,
    so a column added later is absent until somebody decides it
    should be carried, which is the safe direction for that mistake.

    **A Series occurrence cannot be duplicated**, and the refusal is
    here rather than only in the interface. An occurrence takes its
    meaning from the series — its label, its index, the pass that
    admits a member to all of them — and a copy would either carry a
    membership it has no claim to or be a stray with a series name.
    Changing a series is a series-level operation.
    """
    space = _get_managed_space(slug, current_user, db)
    _ensure_creator_write_allowed(current_user, space, db)

    original = (
        db.query(Event)
        .filter(Event.id == event_id, Event.space_id == space.id)
        .first()
    )
    if not original:
        raise HTTPException(status_code=404, detail="Gathering not found.")

    # Both kinds of series membership refuse. ``series_id`` is semantic
    # membership of an EventSeries; ``recurrence_series_id`` tags rows
    # created together by a bulk recurrence. Either makes this
    # occurrence part of something larger.
    if original.series_id or original.recurrence_series_id:
        raise HTTPException(
            status_code=400,
            detail=(
                "This Gathering belongs to a series, so it cannot be "
                "duplicated on its own. Add a session to the series "
                "instead."
            ),
        )

    duplicate = Event(
        id=str(uuid4()),
        space_id=space.id,
        # The creator doing the duplicating owns the new draft, which
        # may not be whoever created the original.
        created_by_id=current_user.id,
        title=original.title,
        description=original.description,
        # Dateless by design. ``ends_at`` and ``booking_closes_at`` go
        # with them: a closing time relative to dates that no longer
        # exist is worse than none.
        starts_at=None,
        ends_at=None,
        booking_closes_at=None,
        location_type=original.location_type,
        location_url=original.location_url,
        # Not copied: a recording belongs to the session that was
        # recorded, not to the next one.
        recording_url=None,
        # A new draft is never live, whatever the original was.
        is_published=False,
        # Draft-ness is ``is_published=False`` and nothing else. This
        # said ``status="draft"``, which no other Event path produces —
        # the column's values are active / cancelled / archived — and
        # Creator Studio's ``upcoming`` scope filters on
        # ``status == "active"``, so every duplicate fell straight out
        # of the list it was supposed to appear in. Together with the
        # dateless row (see below) it was in neither scope and
        # unreachable, the same way a future archived Gathering once
        # was.
        status="active",
        is_public=original.is_public,
        requires_booking=original.requires_booking,
        capacity=original.capacity,
        show_remaining_publicly=original.show_remaining_publicly,
        booking_note=original.booking_note,
        thumbnail_url=original.thumbnail_url,
        gathering_type=original.gathering_type,
        attendance_format=original.attendance_format,
        venue_name=original.venue_name,
        venue_address=original.venue_address,
        venue_locality=original.venue_locality,
        access_instructions=original.access_instructions,
        booking_access_type=original.booking_access_type,
        booking_required_pathway_id=original.booking_required_pathway_id,
        ticket_price_cents=original.ticket_price_cents,
        ticket_currency=original.ticket_currency,
        # Standalone, and stays standalone. Guarded above, restated
        # here so the row is right even if that guard is ever relaxed.
        series_id=None,
        recurrence_series_id=None,
        recurrence_label=None,
        recurrence_index=None,
        recurrence_total=None,
        # Attendance belongs to the session that happened.
        attendance_completed_at=None,
        attendance_completed_by=None,
    )
    db.add(duplicate)
    db.flush()

    # No ``record_gathering_published`` and no channel. A draft has
    # been published to nobody, and a conversation channel is created
    # when the creator chooses one for the new Gathering.

    db.commit()
    db.refresh(duplicate)
    return _event_to_dict(duplicate, 0)


@router.post("/spaces/{slug}/events/bulk", response_model=BulkEventCreateResponse, status_code=201)
def bulk_create_events(
    slug: str,
    body: EventCreateRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> BulkEventCreateResponse:
    """Create a recurring run of individual Gathering records.

    One announcement for the schedule when it is published with the
    creator's consent — never one per occurrence. See
    ``services/publication_announcement``.
    """
    from datetime import timedelta

    if not body.recurrence:
        raise HTTPException(status_code=400, detail="recurrence is required for bulk creation.")

    space = _get_managed_space(slug, current_user, db)
    # Same write gate as ``create_event``. Its absence here was not a
    # deliberate exemption: a restricted creator, a frozen Collective
    # or a closed one could still generate a run of Gatherings through
    # this route while a single one was refused.
    _ensure_creator_write_allowed(current_user, space, db)
    # Ticket configuration is validated BEFORE any date is enumerated,
    # so an invalid paid configuration is one field-scoped 400 rather
    # than N rows that violate ``ck_events_ticket_price_valid_when_
    # published`` and surface as a 500.
    ticket_price, ticket_currency = _validate_ticket_config_or_400(
        body.booking_access_type, body.is_published,
        body.ticket_price_cents, body.ticket_currency,
    )
    rec = body.recurrence
    # Recurrence tag — unique per bulk-create, marks "these rows
    # were generated together". Distinct from the semantic
    # ``series_id`` (below) which links to a first-class Series row.
    recurrence_tag = str(uuid4())
    series_label = rec.series_label
    days_set = set(rec.days_of_week)
    resolved_series_id = _validate_series_id_for_space(body.series_id, space, db)
    # Same invariant as create_event — a bulk-created batch cannot
    # land as ``included_with_series`` without a Series to check
    # passes against. Fail loudly before any rows are generated.
    _enforce_series_pass_invariant(body.booking_access_type, resolved_series_id)

    # Recurrence generation runs in the COLLECTIVE'S LOCAL TIMEZONE.
    # The anchor arrives as UTC-aware (from the frontend's
    # ``new Date(startsAt).toISOString()``). We convert it to the space
    # timezone, then enumerate weekdays and preserve the local wall-
    # clock time on every occurrence. Each generated datetime is
    # converted back to UTC-naive before storage so the ``DateTime
    # (timezone=False)`` column retains its "naive = UTC" convention.
    #
    # Why local: Python's ``datetime.weekday()`` on the anchor's UTC
    # date can differ from the anchor's local weekday (e.g. Sat 9 am
    # AEDT is Fri 22:00 UTC — weekday() = Friday). Enumerating in
    # local time is the only way to keep "Every Saturday morning" a
    # Saturday. It also keeps 6-7 pm at 6-7 pm through Australia's
    # DST transitions, because the wall-clock time is re-anchored to
    # the local timezone on each occurrence.
    try:
        tz = ZoneInfo(space.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        # Defensive: an unknown timezone string on the Space should
        # never happen (the column has a NOT NULL default of
        # Australia/Melbourne), but if it did, fall back to that
        # default rather than 500-ing.
        tz = ZoneInfo("Australia/Melbourne")

    anchor_start_utc = _to_utc_aware(body.starts_at)
    anchor_end_utc = _to_utc_aware(body.ends_at) if body.ends_at else None
    anchor_start_local = anchor_start_utc.astimezone(tz)
    anchor_end_local = anchor_end_utc.astimezone(tz) if anchor_end_utc else None

    start_hour = anchor_start_local.hour
    start_minute = anchor_start_local.minute
    start_second = anchor_start_local.second
    end_wall_clock = (
        (anchor_end_local.hour, anchor_end_local.minute, anchor_end_local.second)
        if anchor_end_local else None
    )

    # ``repeat_until`` is a datetime for API-shape reasons but is
    # semantically an inclusive local date the creator picked on the
    # form. Convert to a local date so the comparison respects the
    # collective's timezone rather than UTC.
    repeat_until_local_date = None
    if rec.repeat_until:
        repeat_until_local_date = _to_utc_aware(rec.repeat_until).astimezone(tz).date()

    dates: list[tuple[datetime, datetime | None]] = []
    candidate = anchor_start_local.date()
    max_search = 365 * 3

    for _ in range(max_search):
        if candidate.weekday() in days_set:
            # Wall-clock start on this candidate day, in the space's
            # local timezone. Applying ``tzinfo=tz`` (not ``.replace()``)
            # via constructor localises correctly around DST — the
            # zone's transition rules decide whether the resulting
            # instant is +10 or +11 hours from UTC.
            local_start = datetime(
                candidate.year, candidate.month, candidate.day,
                start_hour, start_minute, start_second, tzinfo=tz,
            )
            if repeat_until_local_date and candidate > repeat_until_local_date:
                break
            utc_start = local_start.astimezone(timezone.utc).replace(tzinfo=None)

            utc_end: datetime | None = None
            if end_wall_clock is not None:
                eh, em, es = end_wall_clock
                local_end = datetime(
                    candidate.year, candidate.month, candidate.day,
                    eh, em, es, tzinfo=tz,
                )
                # If the wall-clock end is earlier than the start it
                # means the gathering rolls past midnight (e.g. 11 pm
                # to 1 am). Push the end day forward by one.
                if local_end <= local_start:
                    local_end += timedelta(days=1)
                utc_end = local_end.astimezone(timezone.utc).replace(tzinfo=None)

            dates.append((utc_start, utc_end))
            if rec.end_after_n and len(dates) >= rec.end_after_n:
                break

        candidate += timedelta(days=1)

    if not dates:
        raise HTTPException(status_code=400, detail="No valid dates generated from recurrence settings.")

    total = len(dates)
    # Built once, outside the loop: every occurrence in a batch carries
    # the same settings by definition, and resolving them per row would
    # be the same work N times.
    shared = shared_event_fields(
        body,
        ticket_price_cents=ticket_price,
        ticket_currency=ticket_currency,
    )
    for idx, (new_start, new_end) in enumerate(dates, start=1):
        event = Event(
            id=str(uuid4()),
            space_id=space.id,
            created_by_id=current_user.id,
            # The dates are what a recurrence varies; everything else
            # comes from ``shared``.
            starts_at=new_start,
            ends_at=new_end,
            recurrence_series_id=recurrence_tag,
            recurrence_label=series_label,
            recurrence_index=idx,
            recurrence_total=total,
            series_id=resolved_series_id,
            **shared,
        )
        db.add(event)

    # The schedule announces itself, once, if the creator asked for it.
    #
    # Inside this transaction and before the commit, like every other
    # publication announcement: a rollback takes the announcement with
    # it, so there is never an email about Gatherings that do not
    # exist. ``flush`` first because the service aggregates the rows it
    # is announcing rather than trusting what this handler thinks it
    # created.
    #
    # Refused when the batch belongs to a formal Series — that Series
    # announces when it is published — and when the creator turned the
    # notification off. Both decisions live in the service.
    from app.services.publication_announcement import (
        RECURRENCE_EVENT,
        announce_recurrence_if_newly_published,
    )

    _announcement = None
    if body.is_published and not resolved_series_id:
        db.flush()
        _announcement = announce_recurrence_if_newly_published(
            db,
            space_id=space.id,
            recurrence_series_id=recurrence_tag,
            actor_user_id=current_user.id,
            notify_members=body.notify_members,
        )

    db.commit()
    if _announcement is not None:
        schedule_routing_if_needed(
            background_tasks, _announcement, RECURRENCE_EVENT,
        )
    # Both names on the response point at the same value — the
    # low-level recurrence UUID stamped on every generated row.
    # ``recurrence_series_id`` is the canonical name; ``series_id``
    # is the deprecated legacy alias kept for wire compat. See
    # BulkEventCreateResponse docstring for the deprecation plan.
    return BulkEventCreateResponse(
        created_count=total,
        recurrence_series_id=recurrence_tag,
        series_id=recurrence_tag,
    )


@router.patch("/spaces/{slug}/events/{event_id}", response_model=EventResponse)
def update_event(
    slug: str,
    event_id: str,
    body: EventUpdateRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    _ensure_creator_write_allowed(current_user, space, db)
    event = db.query(Event).filter(Event.id == event_id, Event.space_id == space.id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")

    # -----------------------------------------------------------------
    # Stage 3: access-type edit lock.
    #
    # If a paid Gathering has any completed ticket sale, `booking_access_type`
    # cannot be changed away from 'paid_separately' — existing ticket
    # holders must keep their access. Similarly, an active payment hold
    # blocks the change temporarily so we don't invalidate an in-flight
    # Stripe Checkout Session.
    # -----------------------------------------------------------------
    new_access = body.booking_access_type
    if (
        new_access is not None
        and new_access != event.booking_access_type
        and event.booking_access_type == "paid_separately"
    ):
        from app.services.ticket_summary import ticket_summary_for
        summary = ticket_summary_for(db, event)
        if summary.has_completed_ticket_sales:
            raise HTTPException(status_code=409, detail={
                "code": "access_type_locked_by_sales",
                "field": "booking_access_type",
                "message": (
                    "The access type can’t be changed because tickets have "
                    "already been sold. Existing ticket holders must keep "
                    "their access."
                ),
            })
        if summary.has_active_payment_holds:
            raise HTTPException(status_code=409, detail={
                "code": "access_type_locked_by_holds",
                "field": "booking_access_type",
                "message": (
                    "The access type can’t be changed while a purchase is "
                    "in progress. Try again after any pending checkouts "
                    "have expired or been cancelled."
                ),
            })

    for field in ("title", "description", "starts_at", "ends_at", "location_type", "location_url",
                  "recording_url", "is_published", "is_public", "requires_booking", "capacity",
                  "show_remaining_publicly", "notify_members",
                  "booking_closes_at", "booking_note", "thumbnail_url",
                  "gathering_type", "attendance_format",
                  "venue_name", "venue_address", "access_instructions",
                  "booking_access_type", "booking_required_pathway_id",
                  "ticket_price_cents", "ticket_currency"):
        val = getattr(body, field)
        if val is not None:
            setattr(event, field, val)

    # ``venue_locality`` uses ``model_fields_set``, like ``series_id``
    # below, so an explicit ``null`` empties the Public location while
    # omission leaves it untouched.
    #
    # It is out of the loop above because the loop cannot tell those
    # two apart. That is the right default for most fields — a partial
    # PATCH must not blank a title — but it made this one a one-way
    # door: a creator who cleared the box got the old value back, and
    # for as long as the editor was never shown the stored value, every
    # save of an untouched box sent null and was silently discarded.
    if "venue_locality" in body.model_fields_set:
        value = (body.venue_locality or "").strip()
        event.venue_locality = value or None

    # ``series_id`` uses ``model_fields_set`` so an explicit ``null``
    # detaches the Event from its Series, while omission leaves the
    # attachment untouched. Any non-null value is validated as a
    # Series in this Space before assignment.
    if "series_id" in body.model_fields_set:
        if body.series_id is None:
            event.series_id = None
        else:
            event.series_id = _validate_series_id_for_space(body.series_id, space, db)

    # Series-pass invariant on the RESULTING state. Both fields may
    # have moved in this PATCH — checking the composed result lets a
    # caller change the access type away from Series pass AND clear
    # the series id in the same call. It rejects any combination
    # that would leave the row with an unresolvable Series-pass gate.
    _enforce_series_pass_invariant(event.booking_access_type, event.series_id)

    # A dateless draft — the state a duplicate starts in — may be
    # edited freely but never published. Checked on the resulting
    # state so a single PATCH that sets the dates *and* publishes is
    # allowed, which is what a creator finishing a duplicate does.
    #
    # This is the second of two independent guards. The first is that
    # every member-facing query either compares ``starts_at`` against
    # a time, which is never true for NULL, or filters
    # ``is_published``. A NULL reaches a member only if both fail.
    if event.is_published and event.starts_at is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "Set a start date and time before publishing this "
                "Gathering."
            ),
        )

    # After applying updates, validate the ticket configuration against
    # the RESULTING state (post-update). This is what the CHECK constraint
    # will do anyway; catching it here gives a clean field-scoped error.
    ticket_price, ticket_currency = _validate_ticket_config_or_400(
        event.booking_access_type,
        event.is_published,
        event.ticket_price_cents,
        event.ticket_currency,
    )
    event.ticket_price_cents = ticket_price
    event.ticket_currency = ticket_currency

    # First publication is announced here, after every validation above
    # has passed and before the commit — so a refusal takes the
    # announcement with it and a failed publish announces nothing.
    # Returning to draft and publishing again is a no-op: the dedupe
    # key already exists.
    #
    # This is also where a *draft recurring schedule* announces. There
    # is no batch-level publish action, so a creator publishes a draft
    # batch one occurrence at a time; the first one to become
    # member-visible announces the schedule, and the eleven that follow
    # find the dedupe key already there.
    from app.services.publication_announcement import (
        announce_if_newly_published,
    )
    _announcement = announce_if_newly_published(
        db, event, actor_user_id=current_user.id,
    )

    db.commit()
    if _announcement is not None:
        schedule_routing_if_needed(
            background_tasks, _announcement.event, _announcement.event_type,
        )
    db.refresh(event)
    booked_count = (
        db.query(func.count(EventBooking.id))
        .filter(EventBooking.event_id == event.id, EventBooking.status == "confirmed")
        .scalar()
    ) or 0
    ticket_sales_dict = None
    if event.booking_access_type == "paid_separately":
        from app.services.ticket_summary import ticket_summary_for
        ticket_sales_dict = ticket_summary_for(db, event).as_dict()
    return _event_to_dict(event, booked_count, ticket_sales=ticket_sales_dict)


@router.delete("/spaces/{slug}/events/{event_id}", status_code=204)
def delete_event(
    slug: str,
    event_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    event = db.query(Event).filter(Event.id == event_id, Event.space_id == space.id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    db.delete(event)
    db.commit()


@router.get("/spaces/{slug}/events/{event_id}/bookings", response_model=list[BookedMemberItem])
def list_event_bookings(
    slug: str,
    event_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    space = _get_managed_space(slug, current_user, db)
    event = db.query(Event).filter(Event.id == event_id, Event.space_id == space.id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    bookings = (
        db.query(EventBooking)
        .filter(EventBooking.event_id == event.id)
        .order_by(EventBooking.booked_at.asc())
        .all()
    )
    user_ids = [b.user_id for b in bookings]
    users_by_id: dict[str, User] = {}
    if user_ids:
        users_by_id = {
            u.id: u
            for u in db.query(User).filter(User.id.in_(user_ids)).all()
        }
    # Stage 3: bulk resolve payment/label metadata so we get one grouped
    # PaymentTransaction lookup regardless of attendee count.
    from app.services.ticket_summary import bulk_attendee_payment_info
    payment_info = bulk_attendee_payment_info(db, list(bookings))
    return [
        {
            "booking_id": b.id,
            "user_id": b.user_id,
            "name": users_by_id[b.user_id].name if b.user_id in users_by_id else None,
            "email": users_by_id[b.user_id].email if b.user_id in users_by_id else "",
            "booked_at": b.booked_at,
            "status": b.status.value if hasattr(b.status, "value") else b.status,
            "source": b.source,
            "note": b.note,
            "attendance_status": b.attendance_status,
            "attendance_marked_at": b.attendance_marked_at,
            **payment_info.get(b.id, {
                "access_source": "Complimentary",
                "amount_paid_cents": None,
                "currency": None,
                "purchased_at": None,
            }),
        }
        for b in bookings
    ]


@router.post("/spaces/{slug}/events/{event_id}/thumbnail", response_model=EventResponse)
def upload_event_thumbnail(
    slug: str,
    event_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Upload or replace the thumbnail image for a single event.

    FC-API-12 (31 Dec 2026): this was the endpoint at the centre of the
    incident — ``async def`` calling a blocking R2 upload directly, and
    (independently) deleting the existing thumbnail *before* the
    replacement was saved, with no error handling around the save. A
    burst of uploads for EMBODY Term 1 blocked the event loop long
    enough to exhaust the connection pool; had any one of those
    replacements failed, it would also have deleted a working thumbnail
    and left the Gathering pointing at nothing. See
    ``_replace_stored_image``, which fixes both at once.
    """
    def _refetch() -> Event:
        space = _get_managed_space(slug, current_user, db)
        event = (
            db.query(Event)
            .filter(Event.id == event_id, Event.space_id == space.id)
            .first()
        )
        if not event:
            raise HTTPException(status_code=404, detail="Event not found.")
        return event

    event = _replace_stored_image(
        db,
        refetch=_refetch,
        get_url=lambda ev: ev.thumbnail_url,
        set_url=lambda ev, url: setattr(ev, "thumbnail_url", url),
        file=file,
        allowed_extensions=("jpg", "jpeg", "png", "webp"),
        bad_extension_detail="Only JPG, PNG, and WebP images are allowed.",
        default_filename="thumbnail.jpg",
        default_content_type="image/jpeg",
        storage_subdir="event-thumbnails",
    )
    booked_count = (
        db.query(func.count(EventBooking.id))
        .filter(EventBooking.event_id == event.id, EventBooking.status == "confirmed")
        .scalar()
    ) or 0
    return _event_to_dict(event, booked_count)


@router.patch(
    "/spaces/{slug}/events/{event_id}/thumbnail",
    response_model=EventResponse,
)
def set_event_thumbnail_reference(
    slug: str,
    event_id: str,
    body: EventThumbnailReferenceRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Point a Gathering's header at an already-existing image — a
    Media Library asset a creator picked, or a URL pasted through
    ``ImagePickerField``'s External URL tab — with no upload and no
    storage write at all.

    Companion to ``upload_event_thumbnail``: that endpoint receives
    bytes and writes them to storage; this one only ever changes which
    URL the Gathering points at. A cover reused across every session
    of a 25-Gathering Series costs one write per Gathering, whichever
    endpoint sets it — never a second copy of the file.
    """
    space = _get_managed_space(slug, current_user, db)
    _validate_gathering_thumbnail_url(db, space, body.thumbnail_url)

    def _refetch() -> Event:
        sp = _get_managed_space(slug, current_user, db)
        ev = (
            db.query(Event)
            .filter(Event.id == event_id, Event.space_id == sp.id)
            .first()
        )
        if not ev:
            raise HTTPException(status_code=404, detail="Event not found.")
        return ev

    event = _set_image_reference(
        db,
        refetch=_refetch,
        get_url=lambda ev: ev.thumbnail_url,
        set_url=lambda ev, url: setattr(ev, "thumbnail_url", url),
        new_url=body.thumbnail_url,
    )
    booked_count = (
        db.query(func.count(EventBooking.id))
        .filter(EventBooking.event_id == event.id, EventBooking.status == "confirmed")
        .scalar()
    ) or 0
    return _event_to_dict(event, booked_count)


@router.delete("/spaces/{slug}/events/{event_id}/thumbnail", status_code=204)
def remove_event_thumbnail(
    slug: str,
    event_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Remove the thumbnail image from an event.

    The working file is only considered for deletion *after* the
    column is cleared, and never when it is a Media Library asset —
    the same two guarantees ``_replace_stored_image`` and
    ``_set_image_reference`` give the endpoints that set this column,
    now given to the one that clears it. Before this, a Gathering
    header chosen from the Library would have had its shared file
    deleted on Remove, exactly the FC-API-12 defect class this mirrors.
    """
    space = _get_managed_space(slug, current_user, db)
    event = db.query(Event).filter(Event.id == event_id, Event.space_id == space.id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    previous = event.thumbnail_url
    event.thumbnail_url = None
    db.commit()
    if previous and not _is_media_library_asset(db, previous):
        delete_file(previous.removeprefix("/api/uploads/"))


@router.post("/spaces/{slug}/events/{event_id}/cancel", response_model=EventResponse)
def cancel_event(
    slug: str,
    event_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Cancel a single event occurrence. Does not affect other events in the series.
    Notifies every confirmed attendee via the notification service.
    TODO: Add cancel entire series endpoint later.
    """
    from app.models.access_pass import AccessPass as _AccessPass
    space = _get_managed_space(slug, current_user, db)
    event = db.query(Event).filter(Event.id == event_id, Event.space_id == space.id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    if event.status == "cancelled":
        raise HTTPException(status_code=400, detail="Event is already cancelled.")

    # Restore credits for all confirmed bookings — creator cancellation always restores
    confirmed_bookings = (
        db.query(EventBooking)
        .filter(EventBooking.event_id == event.id, EventBooking.status == BookingStatus.confirmed)
        .all()
    )
    had_confirmed_bookings = len(confirmed_bookings) > 0
    now_ts = datetime.utcnow()
    for bk in confirmed_bookings:
        bk.status = BookingStatus.cancelled
        bk.cancelled_at = now_ts
        if bk.access_pass_id and bk.credits_used > 0:
            ap = db.query(_AccessPass).filter(_AccessPass.id == bk.access_pass_id).first()
            if ap:
                ap.used_credits = max(0, ap.used_credits - bk.credits_used)

    event.status = "cancelled"
    db.commit()
    db.refresh(event)

    # Fire attendee-cancellation notifications AFTER the commit so
    # background workers see the flipped statuses. The notifier reads
    # `EventBooking.status='confirmed'` but we intentionally pass the
    # captured recipient list via a nested trigger that re-queries by
    # event_id — those rows are now 'cancelled', so we build the
    # recipient list here from the memoised confirmed bookings.
    if had_confirmed_bookings:
        recipient_ids = [bk.user_id for bk in confirmed_bookings]
        background_tasks.add_task(
            _notify_gathering_cancelled_recipients,
            event_id=event.id,
            recipient_ids=recipient_ids,
            cancelled_by_id=current_user.id,
        )
        # Comms — the member-facing cancellation email. The in-app
        # notification above is unchanged; this adds the email the
        # Phase 2 audit found missing. Recipients are captured here
        # because the booking rows are already ``cancelled`` by now and
        # cannot be re-queried by the resolver.
        _emit_gathering_cancelled(
            db,
            event=event,
            space=space,
            recipient_ids=[
                uid for uid in recipient_ids if uid != current_user.id
            ],
            was_ticketed=any(
                (bk.access_pass_id is not None or bk.credits_used > 0)
                for bk in confirmed_bookings
            ),
            background_tasks=background_tasks,
        )

    booked_count = 0  # all bookings are now cancelled
    return _event_to_dict(event, booked_count)


from app.services.gathering_booking_emit import (  # noqa: E402
    emit_booking_confirmed,
    emit_multi_booking_confirmed,
)


def _emit_gathering_cancelled(
    db,
    *,
    event,
    space,
    recipient_ids: list[str],
    was_ticketed: bool,
    background_tasks=None,
) -> None:
    """Emit ``gathering.cancelled`` for the released attendees.

    Never raises — a comms failure must not roll back a cancellation
    the creator has already been told succeeded.
    """
    if not recipient_ids:
        return
    try:
        from app.comms import Source, emit as comms_emit
        from app.comms.rollout import schedule_routing_if_needed

        starts_at = ""
        if getattr(event, "starts_at", None) is not None:
            starts_at = _format_event_start_for_space(event, space)

        ev = comms_emit(
            db,
            event_type="gathering.cancelled",
            source_type=Source.COLLECTIVE,
            source_id=space.id,
            actor_user_id=None,
            subject_type="event",
            subject_id=event.id,
            context={"space_id": space.id, "collective_name": space.name},
            payload={
                "gathering_title":     event.title,
                "gathering_starts_at": starts_at,
                "collective_name":     space.name,
                "recipient_user_ids":  recipient_ids,
                "was_ticketed":        was_ticketed,
            },
            # A gathering is cancelled once.
            dedupe_key=f"gathering_cancelled:{event.id}",
        )
        db.commit()
        schedule_routing_if_needed(background_tasks, ev, "gathering.cancelled")
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "gathering.cancelled emit failed for event %s", event.id,
        )


def _format_event_start_for_space(event, space) -> str:
    """Gathering start time in the Collective's own timezone.

    ``Event.starts_at`` is naive UTC; ``Space.timezone`` is the
    Collective's display zone. Falls back to a bare UTC rendering if
    the zone is missing or unknown — never raises.
    """
    from datetime import timezone as _timezone
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(space.timezone) if getattr(space, "timezone", None) else None
    except Exception:
        tz = None
    dt = event.starts_at
    if tz is not None:
        dt = dt.replace(tzinfo=_timezone.utc).astimezone(tz)
    return dt.strftime("%-d %B %Y at %-I:%M%p").replace("AM", "am").replace("PM", "pm")


def _notify_gathering_cancelled_recipients(
    event_id: str, recipient_ids: list[str], cancelled_by_id: str,
) -> None:
    """Background helper — creates one notification per recipient.
    Kept small so the create_notification interaction stays predictable
    and per-recipient failures don't stall the batch.
    """
    from app.core.database import SessionLocal
    from app.services.notification_service import create_notification
    db = SessionLocal()
    try:
        event = db.query(Event).filter(Event.id == event_id).first()
        if not event:
            return
        title = "Gathering cancelled"
        message = f"\"{event.title}\" has been cancelled by the caretaker."
        for uid in recipient_ids:
            if uid == cancelled_by_id:
                continue
            try:
                create_notification(
                    db=db,
                    recipient_id=uid,
                    notification_type="gathering_cancelled",
                    title=title,
                    message=message,
                    url=None,
                )
            except Exception:
                import logging
                logging.getLogger(__name__).exception(
                    "gathering_cancelled notification failed for user %s", uid
                )
    finally:
        db.close()


@router.post("/spaces/{slug}/events/{event_id}/bookings/manual", response_model=BookedMemberItem)
def manual_book_member(
    slug: str,
    event_id: str,
    body: ManualBookingRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Manually add a collective member to an event booking.
    TODO: Add manual booking across remaining series sessions later.
    TODO: Send email notification to booked member later.
    """
    space = _get_managed_space(slug, current_user, db)
    event = db.query(Event).filter(Event.id == event_id, Event.space_id == space.id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    if event.status == "cancelled":
        raise HTTPException(status_code=400, detail="Cannot book a cancelled event.")

    now = datetime.utcnow()

    # Target user must be an active space member
    membership = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.user_id == body.user_id,
            SpaceMembership.space_id == space.id,
            SpaceMembership.status == "active",
        )
        .first()
    )
    if not membership:
        raise HTTPException(
            status_code=400,
            detail="User is not an active member of this collective. Invite them as a member first.",
        )

    target_user = db.query(User).filter(User.id == body.user_id).first()
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found.")

    # Check capacity
    if event.capacity is not None:
        confirmed = (
            db.query(func.count(EventBooking.id))
            .filter(EventBooking.event_id == event.id, EventBooking.status == "confirmed")
            .scalar()
        ) or 0
        if confirmed >= event.capacity:
            raise HTTPException(status_code=400, detail="Event is at full capacity.")

    # Resolve pass to charge (if use_pass mode)
    access_pass_to_charge: AccessPass | None = None
    if body.use_pass:
        if body.access_pass_id:
            # Specific pass requested — verify it belongs to this member + space
            ap = db.query(AccessPass).filter(
                AccessPass.id == body.access_pass_id,
                AccessPass.user_id == body.user_id,
                AccessPass.space_id == space.id,
                AccessPass.status == AccessPassStatus.active,
            ).first()
            if not ap:
                raise HTTPException(status_code=404, detail="Specified pass not found or not active for this member.")
        else:
            # Auto-detect: most recent active pass for this space
            ap = db.query(AccessPass).filter(
                AccessPass.user_id == body.user_id,
                AccessPass.space_id == space.id,
                AccessPass.status == AccessPassStatus.active,
            ).order_by(AccessPass.created_at.desc()).first()
            if not ap:
                raise HTTPException(status_code=409, detail="This member has no active pass for this space.")

        # Check total credits
        if ap.total_credits is not None and ap.used_credits >= ap.total_credits:
            raise HTTPException(status_code=409, detail="This member has no remaining sessions on their pass.")

        # Check weekly cap (uses event's starts_at week, same logic as member book_event)
        if ap.credits_per_week is not None:
            event_weekday = event.starts_at.weekday()  # 0=Mon … 6=Sun
            event_week_start = (event.starts_at - timedelta(days=event_weekday)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            event_week_end = event_week_start + timedelta(days=7)
            weekly_used = (
                db.query(func.count(EventBooking.id))
                .join(Event, EventBooking.event_id == Event.id)
                .filter(
                    EventBooking.access_pass_id == ap.id,
                    EventBooking.status == BookingStatus.confirmed,
                    Event.starts_at >= event_week_start,
                    Event.starts_at < event_week_end,
                )
                .scalar()
            ) or 0
            if weekly_used >= ap.credits_per_week:
                raise HTTPException(
                    status_code=409,
                    detail=f"This member has reached their weekly limit of {ap.credits_per_week} session(s) for this week.",
                )

        access_pass_to_charge = ap

    # Reactivate cancelled booking or create new
    existing = (
        db.query(EventBooking)
        .filter(EventBooking.event_id == event.id, EventBooking.user_id == body.user_id)
        .first()
    )
    if existing:
        if existing.status == "confirmed":
            raise HTTPException(status_code=400, detail="This member is already booked into this event.")
        existing.status = BookingStatus.confirmed
        existing.booked_at = now
        existing.cancelled_at = None
        existing.source = "creator_pass" if body.use_pass else "creator_manual"
        existing.note = body.note
        existing.access_pass_id = access_pass_to_charge.id if access_pass_to_charge else None
        existing.credits_used = 1 if access_pass_to_charge else 0
        if access_pass_to_charge:
            access_pass_to_charge.used_credits += 1
        db.commit()
        db.refresh(existing)
        booking = existing
    else:
        booking = EventBooking(
            id=str(uuid4()),
            event_id=event.id,
            user_id=body.user_id,
            status=BookingStatus.confirmed,
            booked_at=now,
            source="creator_pass" if body.use_pass else "creator_manual",
            note=body.note,
            access_pass_id=access_pass_to_charge.id if access_pass_to_charge else None,
            credits_used=1 if access_pass_to_charge else 0,
        )
        db.add(booking)
        if access_pass_to_charge:
            access_pass_to_charge.used_credits += 1
        db.commit()
        db.refresh(booking)

    # Comms — the member did not click Reserve; a caretaker added them.
    # Reuses the single-gathering confirmation with
    # ``added_by_creator`` so the copy says so rather than implying
    # they booked it themselves.
    emit_booking_confirmed(db, booking=booking, added_by_creator=True)

    return {
        "booking_id": booking.id,
        "user_id": body.user_id,
        "name": target_user.name,
        "email": target_user.email,
        "booked_at": booking.booked_at,
        "status": "confirmed",
        "source": booking.source,
        "note": body.note,
        "attendance_status": booking.attendance_status,
        "attendance_marked_at": booking.attendance_marked_at,
        "credits_used": booking.credits_used,
        "access_pass_id": booking.access_pass_id,
    }


@router.post("/spaces/{slug}/events/{event_id}/bookings/{booking_id}/cancel", status_code=200)
def cancel_member_booking(
    slug: str,
    event_id: str,
    booking_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Creator cancels a member's booking. Record is retained for history.
    TODO: Send cancellation notification to member later.
    """
    from datetime import datetime as _dt

    space = _get_managed_space(slug, current_user, db)
    event = db.query(Event).filter(Event.id == event_id, Event.space_id == space.id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found.")
    booking = db.query(EventBooking).filter(
        EventBooking.id == booking_id,
        EventBooking.event_id == event.id,
    ).first()
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found.")
    if booking.status == "cancelled":
        raise HTTPException(status_code=400, detail="Booking is already cancelled.")
    now = _dt.utcnow()
    booking.status = BookingStatus.cancelled
    booking.cancelled_at = now

    # Creator cancellation always restores credits — no 24h cutoff applies
    if booking.access_pass_id and booking.credits_used > 0:
        from app.models.access_pass import AccessPass as _AP2
        ap = db.query(_AP2).filter(_AP2.id == booking.access_pass_id).first()
        if ap:
            ap.used_credits = max(0, ap.used_credits - booking.credits_used)

    db.commit()
    return {"booking_id": booking_id, "status": "cancelled"}


@router.patch("/spaces/{slug}/events/{event_id}/bookings/{booking_id}/attendance", status_code=200)
def update_booking_attendance(
    slug: str,
    event_id: str,
    booking_id: str,
    body: AttendanceUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Mark a booking as attended, absent (no_show), or reset to booked
    (pending).

    Delegates to ``app.creator.attendance.apply_attendance_mutation``
    so this legacy endpoint and the dashboard-native PATCH cannot
    drift on permission, locking, or state-transition semantics —
    every guarantee (auth chain, event-and-booking row locking,
    completion-gate 409, cancelled-booking 400, payment column
    isolation) lives in exactly one place and is exercised via both
    routes' tests.

    Wire vocabulary: accepts both the legacy set (``attended |
    no_show | pending``) used by the pre-existing callers
    ``EventManagePanel`` and ``CreatorStudioLiteMobile``, and the
    dashboard vocabulary (``attended | absent | booked``). Response
    shape (``booking_id`` + DB-valued ``attendance_status``) is
    unchanged for backwards compatibility."""
    from app.creator.attendance import apply_attendance_mutation
    _event, booking, _new_db_status = apply_attendance_mutation(
        slug=slug, event_id=event_id, booking_id=booking_id,
        api_status=body.status, user=current_user, db=db,
    )
    db.commit()
    return {"booking_id": booking_id, "attendance_status": booking.attendance_status}


# ---------------------------------------------------------------------------
# Creator member management
# ---------------------------------------------------------------------------

@router.get("/spaces/{slug}/members", response_model=list[CreatorMemberItem])
def list_creator_members(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[CreatorMemberItem]:
    """Return active space members with email (creator-only)."""
    from app.models.platform import CreatorProfile
    from sqlalchemy import and_

    space = _get_managed_space(slug, current_user, db)
    rows = (
        db.query(SpaceMembership, User, CreatorProfile)
        .join(User, User.id == SpaceMembership.user_id)
        .outerjoin(
            CreatorProfile,
            and_(CreatorProfile.user_id == User.id, CreatorProfile.is_public.is_(True)),
        )
        .filter(SpaceMembership.space_id == space.id, SpaceMembership.status == "active")
        .all()
    )
    result = []
    for membership, user, cp in rows:
        role = membership.role.value if hasattr(membership.role, "value") else str(membership.role)
        display_name = (cp.display_name if cp and cp.display_name else None) or user.name or user.email.split("@")[0]
        result.append(CreatorMemberItem(
            id=user.id,
            display_name=display_name,
            email=user.email,
            space_role=role,
            joined_at=membership.joined_at,
            # The platform-role question, not "does this person have a
            # profile row" — which every member with a photo now does.
            is_creator=is_eligible_creator(user),
        ))
    result.sort(key=lambda m: {"creator": 0, "moderator": 1, "learner": 2}.get(m.space_role, 9))
    return result


def _resolve_removable_membership(
    slug: str, user_id: str, current_user: User, db: Session,
) -> tuple[Space, SpaceMembership]:
    """The member a caretaker may remove, with the usual refusals.

    Shared by the removal endpoint and the rejoin-policy endpoint so
    "who may be acted on" has one answer.
    """
    space = _get_managed_space(slug, current_user, db)

    if user_id == current_user.id:
        raise HTTPException(
            status_code=400,
            detail="You cannot remove yourself from a collective.",
        )
    if getattr(space, "creator_id", None) and user_id == space.creator_id:
        raise HTTPException(
            status_code=400, detail="Cannot remove the collective owner.",
        )

    membership = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.user_id == user_id,
        )
        .first()
    )
    if not membership:
        raise HTTPException(
            status_code=404, detail="Member not found in this collective.",
        )
    return space, membership


def _require_space_owner(space: Space, current_user: User) -> None:
    """Only the Collective's owner may impose or lift a ban.

    ``_get_managed_space`` admits moderators, and they keep ordinary
    removal — but barring somebody from ever returning, and from buying
    anything here again, is the founder's decision. Mirrors the
    owner-only gate on deleting a Collective.
    """
    if space.creator_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail=(
                "Only the Collective's owner can block or unblock future "
                "membership."
            ),
        )


@router.post(
    "/spaces/{slug}/members/{user_id}/remove",
    response_model=RemoveMemberResponse,
    status_code=200,
)
def remove_member_with_reason(
    slug: str,
    user_id: str,
    body: RemoveMemberRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> RemoveMemberResponse:
    """Remove a member, recording why and whether they may return.

    POST rather than DELETE because the decision is the point. A
    removal now carries a reason, an optional explanation, and a
    separate answer to "may this person come back?" — and a DELETE
    whose meaning depends on a request body is a DELETE whose meaning
    can be lost by any client or proxy that drops one. The old
    ``DELETE`` endpoint remains for compatibility and is restricted to
    the one decision it can express; see below.

    The reason never implies the block
    ----------------------------------

    ``reason`` and ``rejoin_blocked`` are independent, in both
    directions: "Inappropriate behaviour" does not bar somebody, and
    "Member requested removal" does not stop a creator barring them. A
    block additionally requires a written explanation, and only the
    Collective's owner may impose one.

    Active instalment plans
    -----------------------

    An ordinary removal is **refused** (409) while Stripe is still
    collecting: revoking access while a card keeps being charged is the
    outcome nobody chose, and an administrative tidy-up is never worth
    it. An urgent behaviour removal may proceed, because a creator must
    be able to act on behaviour immediately — but only with
    ``acknowledge_active_payment_plan``, and it stamps
    ``payment_action_required`` so the exposure is visible rather than
    silent. No Stripe call is made either way.
    """
    space, membership = _resolve_removable_membership(
        slug, user_id, current_user, db,
    )

    if membership.status == SpaceMembershipStatus.removed:
        raise HTTPException(
            status_code=400, detail="Member has already been removed.",
        )

    if body.rejoin_blocked:
        _require_space_owner(space, current_user)

    try:
        decision = membership_removal.RemovalDecision(
            kind=membership_removal.REMOVAL_BY_CREATOR,
            reason=body.reason,
            note=body.note,
            rejoin_blocked=body.rejoin_blocked,
        )
    except membership_removal.RemovalDecisionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # F1 — the creator is consenting to a cancellation, not being
    # warned about a defect.
    #
    # Until this changed, removal was *refused* outright unless the
    # reason was an urgent behaviour case, and the acknowledgement said
    # Stripe would keep collecting. Both existed because it was true:
    # nothing stopped the instalments. Now ``end_membership`` cancels
    # them, so the refusal has lost its reason to exist — an ordinary
    # tidy-up no longer leaves anybody paying for access they lost —
    # and the old wording would be a false statement about money.
    #
    # The acknowledgement stays, because what replaced the defect is
    # still a financial decision the creator is making on somebody
    # else's behalf: instalments stop, and money already taken is not
    # refunded automatically. Telling them that is not ceremony.
    #
    # The count is of **affected** plans only, from the same function
    # the cancellation itself uses. A plan buying only Offerings keeps
    # delivering through a removal and is not cancelled, so warning
    # about it would ask the creator to consent to something that will
    # not happen — and the number they approve has to be the number
    # that stops.
    _affected, _unaffected, _unknown = (
        finite_plan_lifecycle.affected_live_plans_for_member(
            db, user_id=user_id, space_id=space.id,
        )
    )
    live_plans = len(_affected)
    payment_action_required = False
    if live_plans:
        if not body.acknowledge_active_payment_plan:
            _plural = live_plans > 1
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "acknowledgement_required",
                    "message": (
                        "This member has "
                        + (
                            f"{live_plans} outstanding payment plans."
                            if _plural else
                            "an outstanding payment plan."
                        )
                        + " Removing them will cancel the remaining "
                        "payments for "
                        + ("the plans" if _plural else "the plan")
                        + " associated with access being withdrawn. "
                        "Payments already made will not be automatically "
                        "refunded."
                    ),
                    "acknowledgement": (
                        "I understand that removing this member will "
                        "cancel the remaining payments for the affected "
                        + ("plans." if _plural else "plan.")
                    ),
                    "live_payment_plans": live_plans,
                },
            )
        # Audit, and unchanged in meaning: a removal was taken while
        # money was outstanding. It stays true afterwards whether the
        # cancellation succeeded or not.
        payment_action_required = True

    now = datetime.utcnow()

    # F1 — stop the money BEFORE ending the membership, so that a
    # provider failure can still stop the removal.
    #
    # This runs here rather than inside ``end_membership`` for one
    # reason: the approved policy is that a routine removal does not
    # complete while a cancellation is outstanding, and "does not
    # complete" is a 409 — a decision only the route can take.
    # ``end_membership`` writes without committing by design, so it
    # cannot both commit the cancellations it achieved and refuse.
    #
    # The ordering is deliberate and its consequence is accepted: the
    # successful cancellations are committed before the removal is
    # judged. If the removal is then refused, those plans really are
    # cancelled — locally and at Stripe, in agreement — and the member
    # keeps their membership. That is a partial outcome, and it is the
    # right one: the alternative is rolling back a local ``cancelled``
    # for a schedule Stripe has already terminated, which would leave
    # the row lying about the provider. Retrying the removal finishes
    # the job, because a cancelled plan is no longer live and is not
    # enumerated a second time.
    _sweep = None
    if _affected or _unknown:
        _sweep = finite_plan_lifecycle.cancel_affected_plans_for_member(
            db,
            user_id=user_id,
            space_id=space.id,
            actor_user_id=current_user.id,
            reason=f"membership_ended:{decision.kind}",
            now=now,
        )
        # Durable before anything else happens. Whatever the next line
        # decides, what Stripe accepted is recorded.
        db.commit()

        if _sweep.needs_attention:
            payment_action_required = True
            if not decision.proceeds_despite_provider_failure:
                # Routine removal waits. Not a refusal of the removal
                # itself — the creator may retry and it will complete
                # once the outstanding plans are dealt with.
                _failed = _sweep.failed
                _unsure = _sweep.unknown
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "payment_cancellation_outstanding",
                        # Three facts, in the order the creator needs
                        # them: what did NOT happen, what DID happen to
                        # their money, and what to do. The cancelled
                        # count is stated in prose as well as in the
                        # field below — a creator who retries needs to
                        # know some plans are already stopped, or the
                        # second attempt looks like it did nothing.
                        "message": (
                            "This member has not been removed. "
                            + (
                                f"{_sweep.cancelled} of their payment "
                                "plans have already been cancelled and "
                                "stay cancelled. "
                                if _sweep.cancelled else ""
                            )
                            + (
                                f"{_failed} could not be cancelled just "
                                "now. "
                                if _failed else ""
                            )
                            + (
                                f"{_unsure} could not be checked, so we "
                                "have not touched them. "
                                if _unsure else ""
                            )
                            + "Please try again in a few minutes — a "
                            "retry only picks up what is left."
                        ),
                        "cancelled_payment_plans": _sweep.cancelled,
                        "failed_payment_plans": _failed,
                        "unverifiable_payment_plans": _unsure,
                        "retry_safe": True,
                    },
                )

    # Moderation removal, unchanged in effect — it revokes every active
    # entitlement, cancels every pass and cancels future bookings. The
    # body of it lives in ``services.membership_removal`` so that a
    # member leaving of their own accord ends their membership through
    # the same code, differing only in what it is allowed to destroy.
    # See that module's table.
    membership_removal.end_membership(
        db,
        membership=membership,
        space=space,
        actor_user_id=current_user.id,
        now=now,
        decision=decision,
        revoke_purchased_access=True,
        cancel_passes=True,
        cancel_future_bookings=True,
        note=f"Revoked on member removal by {current_user.email}",
        payment_action_required=payment_action_required,
    )
    db.commit()
    # Only after the commit: routing opens its own session
    # and looks the event up by id.
    _cmem_emit.route_pending(db)

    # F1 — a removal that went ahead with money outstanding says so.
    # Only reachable on a behavioural removal: a routine one is
    # refused above while this is non-zero.
    _outstanding = (
        (_sweep.failed + _sweep.unknown) if _sweep is not None else 0
    )
    _message = None
    if _outstanding:
        _p = "s" if _outstanding > 1 else ""
        _message = (
            f"Member removed — payment action required. The member has "
            f"been removed, but we were unable to cancel {_outstanding} "
            f"of their payment plan{_p}. Fresh Collective needs to "
            f"resolve the outstanding payment arrangement{_p}."
        )

    return RemoveMemberResponse(
        removed=True,
        rejoin_blocked=body.rejoin_blocked,
        payment_action_required=payment_action_required,
        payment_plans_not_cancelled=_outstanding,
        payment_action_message=_message,
    )


@router.delete("/spaces/{slug}/members/{user_id}", status_code=200)
def remove_member(
    slug: str,
    user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Deprecated — kept so an older client cannot break.

    Delegates to the endpoint above with the only decision a body-less
    call can honestly express: an administrative removal
    (``no_longer_required``), **no block**, and **no acknowledgement**
    of an active payment plan. So this route cannot ban anybody and
    cannot push past the instalment-plan refusal — the two things the
    new required fields exist to make deliberate.

    New callers should use ``POST .../members/{user_id}/remove``.
    """
    return remove_member_with_reason(
        slug,
        user_id,
        RemoveMemberRequest(
            reason=membership_removal.REASON_NO_LONGER_REQUIRED,
            rejoin_blocked=False,
            acknowledge_active_payment_plan=False,
        ),
        db=db,
        current_user=current_user,
    ).model_dump()


@router.get(
    "/spaces/{slug}/removed-members",
    response_model=list[RemovedMemberItem],
)
def list_removed_members(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> list[RemovedMemberItem]:
    """People removed from this Collective, and whether they may return.

    The creator's Removed People view. ``GET /members`` filters on
    ``status='active'``, so before this there was no surface showing who
    had been removed, why, or who was blocked — a creator could impose a
    restriction and then had no way to see or undo it.

    Caretaker-gated by ``_get_managed_space``. ``note`` is returned here
    and **nowhere else**: it is not on ``CreatorMemberItem``, not on the
    member-facing directory, and not on ``/me/memberships``.
    """
    space = _get_managed_space(slug, current_user, db)

    from sqlalchemy.orm import aliased

    from app.models.platform import CreatorProfile

    actor = aliased(User)
    rows = (
        db.query(SpaceMembership, User, CreatorProfile, actor)
        .join(User, User.id == SpaceMembership.user_id)
        .outerjoin(CreatorProfile, CreatorProfile.user_id == User.id)
        .outerjoin(actor, actor.id == SpaceMembership.removed_by_user_id)
        .filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.status == SpaceMembershipStatus.removed,
        )
        .order_by(SpaceMembership.removed_at.desc().nullslast())
        .all()
    )

    # One query for the whole page. The displayed warning is derived
    # from live plan state rather than read from
    # ``payment_action_required``, which is audit — see
    # ``membership_removal.live_plans_by_member`` for why a stored flag
    # is the wrong shape for this.
    live_plans = membership_removal.live_plans_by_member(
        db, space_id=space.id,
    )

    out: list[RemovedMemberItem] = []
    for membership, user, profile, remover in rows:
        live_plan_id = live_plans.get(user.id)
        out.append(RemovedMemberItem(
            user_id=user.id,
            display_name=(
                (profile.display_name if profile else None)
                or user.name
                or user.email
            ),
            email=user.email,
            removal_kind=membership.removal_kind,
            removal_reason=membership.removal_reason,
            note=membership.removal_note,
            rejoin_blocked=bool(membership.rejoin_blocked),
            payment_action_required=bool(membership.payment_action_required),
            payment_action_outstanding=live_plan_id is not None,
            live_payment_plan_id=live_plan_id,
            removed_at=membership.removed_at,
            removed_by_display_name=(
                (remover.name or remover.email) if remover else None
            ),
            may_rejoin=membership_grant.may_rejoin(membership),
        ))
    return out


@router.post(
    "/spaces/{slug}/members/{user_id}/rejoin-policy",
    response_model=RejoinPolicyResponse,
)
def set_rejoin_policy(
    slug: str,
    user_id: str,
    body: RejoinPolicyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> RejoinPolicyResponse:
    """Impose or lift a rejoin block on somebody already removed.

    Owner-only, both directions. Every change appends to
    ``membership_restriction_events``, so lifting a ban leaves a record
    of who lifted it rather than overwriting the record that it existed.

    **Lifting a block restores nothing.** Not membership — the person
    becomes free to rejoin or buy their way back, which is theirs to
    decide — and not any pass, entitlement or booking that was
    cancelled when they were removed. ``removal_kind`` and
    ``removal_reason`` are left as they are: the removal still happened
    for the reason recorded.
    """
    space, membership = _resolve_removable_membership(
        slug, user_id, current_user, db,
    )
    _require_space_owner(space, current_user)

    if membership.status != SpaceMembershipStatus.removed:
        # The DB CHECK says the same thing; refusing here gives the
        # creator a sentence instead of a constraint violation.
        raise HTTPException(
            status_code=409,
            detail=(
                "This person is not removed from the collective, so there "
                "is no rejoining restriction to change."
            ),
        )

    now = datetime.utcnow()
    if body.rejoin_blocked:
        if not membership.rejoin_blocked:
            membership.rejoin_blocked = True
            membership_removal.record_restriction_event(
                db,
                space_id=space.id,
                user_id=user_id,
                action=membership_removal.RESTRICTION_BLOCKED,
                actor_user_id=current_user.id,
                note=body.note,
                now=now,
            )
            # The explanation the block was imposed with becomes the
            # removal note when there was none — otherwise a block
            # added after the fact would have no reason attached to the
            # membership a reader sees first.
            if not (membership.removal_note or "").strip():
                membership.removal_note = body.note
    elif membership.rejoin_blocked:
        membership_removal.lift_restriction(
            db,
            membership=membership,
            actor_user_id=current_user.id,
            note=body.note,
            now=now,
        )

    db.commit()
    return RejoinPolicyResponse(rejoin_blocked=bool(membership.rejoin_blocked))


@router.post("/spaces/{slug}/members/add", response_model=AddMemberResponse, status_code=200)
def add_or_invite_member(
    slug: str,
    body: AddMemberRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
    # Routing dispatches to the email provider inline, so the
    # welcome is handed to FastAPI to run after the response
    # rather than made part of it. Defaulted for the tests that
    # call this function directly with no request context.
    background_tasks: BackgroundTasks = None,
) -> AddMemberResponse:
    """Invite somebody to become a member of this Collective.

    Always a draft invitation, whether or not the recipient already
    has a Fresh Collective account.

    This used to branch: an email that matched an existing account was
    made an active member on the spot, and only a stranger was sent an
    invitation. That treated "has an account" as consent to join a
    particular Collective, which it is not — an invitation is to join
    *this* Collective, and the person decides. The branch also meant
    the same button did two different things depending on a fact the
    creator could not see, and on a paid Collective it would have
    granted a fee-paying membership for nothing.

    Admission now happens in one place, ``accept_invite``, which
    already enforces everything that must hold at the moment somebody
    actually becomes a member: the member allowance, the rejoining
    rules, the payment requirement on a paid Collective (402, with the
    invitation deliberately left unspent so it still proves
    eligibility at checkout), consumption of the invitation, and the
    welcome. None of that is duplicated here, and none of it changed.

    Result codes:
    - pending_invite_created: draft invitation written (no email sent)
    - already_member: an active member already holds this email
    - invite_already_pending: an unspent invitation already exists
    """
    space = _get_managed_space(slug, current_user, db)
    email = body.email.strip().lower()

    # Build display name from first/last (fall back to name field or email)
    first = (body.first_name or "").strip()
    last = (body.last_name or "").strip()
    if first or last:
        display_name = f"{first} {last}".strip()
    else:
        display_name = body.name or email

    # Parse role — default to learner for unknown values
    role_map = {"learner": SpaceRole.learner, "moderator": SpaceRole.moderator, "creator": SpaceRole.creator}
    role_enum = role_map.get(body.role, SpaceRole.learner)

    membership = _invite_create.membership_for_email(
        db, space_id=space.id, email=email,
    )
    if _invite_create.is_active(membership):
        return AddMemberResponse(
            result="already_member",
            message="This person is already a member of this collective.",
        )

    # A live block is refused at the invitation door rather than left
    # for acceptance. ``accept_invite`` would refuse it anyway, via
    # ``membership_grant.may_rejoin`` — but refusing there means the
    # creator sends an invitation that cannot work and the invited
    # person meets the wall instead. Same rule, same authority,
    # surfaced to the person who can act on it.
    #
    # Lifting a block stays a deliberate, recorded act in Removed
    # People; it is still not a side effect of typing an email here.
    if membership is not None and membership.rejoin_blocked:
        raise HTTPException(
            status_code=409,
            detail=(
                "This person is blocked from rejoining this "
                "collective. Lift the restriction in Removed "
                "People before inviting them back."
            ),
        )

    if _invite_create.live_invitation_for(
        db, space_id=space.id, email=email,
    ) is not None:
        return AddMemberResponse(
            result="invite_already_pending",
            message="An invitation is already pending for this email address.",
        )

    # The plan's member allowance is checked here as well as at
    # acceptance. Acceptance is what actually enforces it — no
    # membership is created on this path, so the cap cannot be
    # exceeded by inviting — but a creator who is already at their
    # limit should learn that while they are looking at the invite
    # form, not by having the person they invited turned away. Same
    # guard, same exemption: caretaker roles are not members for
    # allowance purposes, so only learners count.
    if role_enum == SpaceRole.learner:
        guard_member_allowance(space, db, for_creator=True)

    _invite_create.create_draft_invitation(
        db,
        space=space,
        email=email,
        name=display_name,
        role=role_enum,
        note=body.note,
        invited_by_id=current_user.id,
        payment_option_id=body.payment_option_id,
        payment_status=body.payment_status,
    )
    db.commit()
    # No welcome here, and no membership. Both belong to acceptance.
    return AddMemberResponse(
        result="pending_invite_created",
        message=(
            f"Draft invitation created for {display_name}. "
            "Use 'Send invite' to email them."
        ),
    )


@router.get("/spaces/{slug}/members/{user_id}/bookings", response_model=list[MemberBookingItem])
def get_member_bookings(
    slug: str,
    user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[MemberBookingItem]:
    """Return a member's gathering booking history for this space."""
    space = _get_managed_space(slug, current_user, db)
    rows = (
        db.query(EventBooking, Event)
        .join(Event, Event.id == EventBooking.event_id)
        .filter(
            Event.space_id == space.id,
            EventBooking.user_id == user_id,
        )
        .order_by(Event.starts_at.desc())
        .all()
    )
    return [
        MemberBookingItem(
            booking_id=b.id,
            event_id=e.id,
            event_title=e.title,
            event_starts_at=e.starts_at,
            event_location_type=e.location_type.value if hasattr(e.location_type, "value") else str(e.location_type),
            booking_status=b.status.value if hasattr(b.status, "value") else str(b.status),
            attendance_status=b.attendance_status,
            booked_at=b.booked_at,
        )
        for b, e in rows
    ]


# ---------------------------------------------------------------------------
# Community management
# ---------------------------------------------------------------------------

@router.get("/spaces/{slug}/community", response_model=list[PostManageResponse])
def list_posts(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    space = _get_managed_space(slug, current_user, db)
    from app.models.user import User as UserModel
    rows = (
        db.query(CommunityPost, UserModel)
        .join(UserModel, UserModel.id == CommunityPost.author_id)
        .filter(CommunityPost.space_id == space.id)
        .order_by(CommunityPost.created_at.desc())
        .all()
    )
    return [
        {
            "id": post.id,
            "post_type": post.post_type.value if hasattr(post.post_type, "value") else str(post.post_type),
            "title": post.title,
            "body": post.body,
            "image_url": post.image_url,
            "is_pinned": post.is_pinned,
            "is_visible": post.is_visible,
            "created_at": post.created_at,
            "author_name": author.name or author.email.split("@")[0],
        }
        for post, author in rows
    ]


@router.post("/spaces/{slug}/community", response_model=PostManageResponse, status_code=201)
def create_post(
    slug: str,
    body: PostCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    post = CommunityPost(
        id=str(uuid4()),
        space_id=space.id,
        author_id=current_user.id,
        post_type=body.post_type,
        title=body.title,
        body=body.body,
        image_url=body.image_url or None,
        is_pinned=body.is_pinned,
        is_visible=True,
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    return {
        "id": post.id,
        "post_type": post.post_type.value if hasattr(post.post_type, "value") else str(post.post_type),
        "title": post.title,
        "body": post.body,
        "image_url": post.image_url,
        "is_pinned": post.is_pinned,
        "is_visible": post.is_visible,
        "created_at": post.created_at,
        "author_name": current_user.name or current_user.email.split("@")[0],
    }


@router.patch("/spaces/{slug}/community/{post_id}", response_model=PostManageResponse)
def update_post(
    slug: str,
    post_id: str,
    body: PostUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    _ensure_creator_write_allowed(current_user, space, db)
    post = db.query(CommunityPost).filter(
        CommunityPost.id == post_id, CommunityPost.space_id == space.id
    ).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found.")
    if body.post_type is not None:
        post.post_type = body.post_type
    if body.title is not None:
        post.title = body.title or None
    if body.body is not None:
        # SEC-001 — sanitise on edit for the same reason as create.
        post.body = sanitize_post_body(body.body)
    if body.is_pinned is not None:
        post.is_pinned = body.is_pinned
    if "image_url" in body.model_fields_set:
        post.image_url = body.image_url or None
    # Reschedule support — only meaningful while the post is still in
    # `scheduled` status. Once published, changing scheduled_for is a
    # no-op (we don't move history around).
    if "scheduled_for" in body.model_fields_set:
        if post.publication_status != "scheduled":
            raise HTTPException(400, detail="Only scheduled posts can be rescheduled.")
        new_time = body.scheduled_for
        if new_time is None:
            raise HTTPException(400, detail="scheduled_for cannot be cleared. Use publish-now instead.")
        if new_time.tzinfo is not None:
            new_time = new_time.astimezone(tz=None).replace(tzinfo=None)
        from datetime import datetime as _dt
        if new_time <= _dt.utcnow():
            raise HTTPException(400, detail="Scheduled time must be in the future.")
        post.scheduled_for = new_time
        if body.scheduling_timezone is not None:
            post.scheduling_timezone = body.scheduling_timezone or None
    db.commit()
    db.refresh(post)
    return _serialize_post_manage(post, db)


def _serialize_post_manage(post: CommunityPost, db: Session) -> dict:
    from app.models.user import User as UserModel
    from app.models.platform import ConversationChannel as _CC
    author = db.get(UserModel, post.author_id)
    channel_name: str | None = None
    channel_slug: str | None = None
    channel_archived = False
    if post.channel_id:
        c = db.get(_CC, post.channel_id)
        if c:
            channel_name = c.name
            channel_slug = c.slug
            channel_archived = c.is_archived
    return {
        "id": post.id,
        "post_type": post.post_type.value if hasattr(post.post_type, "value") else str(post.post_type),
        "title": post.title,
        "body": post.body,
        "image_url": post.image_url,
        "is_pinned": post.is_pinned,
        "is_visible": post.is_visible,
        "created_at": post.created_at,
        "author_name": author.name or author.email.split("@")[0] if author else "",
        "publication_status": post.publication_status,
        "scheduled_for": post.scheduled_for,
        "scheduling_timezone": post.scheduling_timezone,
        "published_at": post.published_at,
        "channel_id": post.channel_id,
        "channel_slug": channel_slug,
        "channel_name": channel_name,
        "channel_archived": channel_archived,
    }


@router.get("/spaces/{slug}/community/scheduled", response_model=list[PostManageResponse])
def list_scheduled_posts(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    """Return the current caretaker's scheduled posts for this collective,
    oldest scheduled first so the next-to-publish sits at the top."""
    space = _get_managed_space(slug, current_user, db)
    posts = (
        db.query(CommunityPost)
        .filter(
            CommunityPost.space_id == space.id,
            CommunityPost.publication_status == "scheduled",
            CommunityPost.is_visible.is_(True),
        )
        .order_by(CommunityPost.scheduled_for.asc().nulls_last())
        .all()
    )
    return [_serialize_post_manage(p, db) for p in posts]


@router.post("/spaces/{slug}/community/{post_id}/publish-now", response_model=PostManageResponse)
def publish_scheduled_post_now(
    slug: str,
    post_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    """Skip the schedule and publish immediately.

    Uses the same atomic UPDATE pattern as the background publisher so
    a concurrent scheduler tick can never publish + notify twice.
    """
    space = _get_managed_space(slug, current_user, db)
    post = db.query(CommunityPost).filter(
        CommunityPost.id == post_id, CommunityPost.space_id == space.id
    ).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found.")
    if post.publication_status == "published":
        # Already live — return current state without re-firing anything.
        return _serialize_post_manage(post, db)
    if post.publication_status != "scheduled":
        raise HTTPException(status_code=400, detail="Post is not in a schedulable state.")

    from datetime import datetime as _dt
    from sqlalchemy import text as _text
    now = _dt.utcnow()
    result = db.execute(
        _text(
            "UPDATE community_posts "
            "SET publication_status = 'published', "
            "    published_at = :now, "
            "    notifications_processed_at = :now "
            "WHERE id = :id "
            "  AND publication_status = 'scheduled' "
            "  AND notifications_processed_at IS NULL"
        ),
        {"id": post.id, "now": now},
    )
    db.commit()

    if result.rowcount == 1:
        # We won the race — fire notifications now. Using the shared
        # publisher helper keeps notification dispatch consistent between
        # the manual publish-now path and the background loop.
        from app.services.scheduled_publisher import _dispatch_notifications
        _dispatch_notifications(post.id, post.space_id, post.author_id)

    db.refresh(post)
    return _serialize_post_manage(post, db)


@router.patch("/spaces/{slug}/community/{post_id}/pin", status_code=204)
def toggle_pin(
    slug: str,
    post_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    _ensure_creator_write_allowed(current_user, space, db)
    post = db.query(CommunityPost).filter(
        CommunityPost.id == post_id, CommunityPost.space_id == space.id
    ).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found.")
    post.is_pinned = not post.is_pinned
    db.commit()


@router.patch("/spaces/{slug}/community/{post_id}/hide", status_code=204)
def hide_post(
    slug: str,
    post_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Soft-hide: removes from learner feed but keeps manageable in Creator Studio."""
    space = _get_managed_space(slug, current_user, db)
    post = db.query(CommunityPost).filter(
        CommunityPost.id == post_id, CommunityPost.space_id == space.id
    ).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found.")
    post.is_visible = False
    db.commit()


@router.patch("/spaces/{slug}/community/{post_id}/unhide", status_code=204)
def unhide_post(
    slug: str,
    post_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Restore a hidden post to the learner feed."""
    space = _get_managed_space(slug, current_user, db)
    post = db.query(CommunityPost).filter(
        CommunityPost.id == post_id, CommunityPost.space_id == space.id
    ).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found.")
    post.is_visible = True
    db.commit()


@router.delete("/spaces/{slug}/community/{post_id}", status_code=204)
def delete_post(
    slug: str,
    post_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Hard delete. Use hide/unhide for reversible moderation."""
    space = _get_managed_space(slug, current_user, db)
    post = db.query(CommunityPost).filter(
        CommunityPost.id == post_id, CommunityPost.space_id == space.id
    ).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found.")
    db.delete(post)
    db.commit()


# ---------------------------------------------------------------------------
# Media Library
# ---------------------------------------------------------------------------

def _media_usage_counts(db: Session, asset_ids: list[str]) -> dict[str, int]:
    """Single grouped query: count media-asset references across step + about blocks."""
    if not asset_ids:
        return {}
    step_rows = (
        db.query(PathwayStepBlock.media_asset_id, func.count(PathwayStepBlock.id))
        .filter(PathwayStepBlock.media_asset_id.in_(asset_ids))
        .group_by(PathwayStepBlock.media_asset_id)
        .all()
    )
    about_rows = (
        db.query(PathwayAboutBlock.media_asset_id, func.count(PathwayAboutBlock.id))
        .filter(PathwayAboutBlock.media_asset_id.in_(asset_ids))
        .group_by(PathwayAboutBlock.media_asset_id)
        .all()
    )
    counts: dict[str, int] = {}
    for aid, n in step_rows:
        counts[aid] = counts.get(aid, 0) + int(n)
    for aid, n in about_rows:
        counts[aid] = counts.get(aid, 0) + int(n)
    return counts


# ---------------------------------------------------------------------------
# Library — folders + unified list
# ---------------------------------------------------------------------------


def _folder_item_counts(db: Session, space_id: str) -> dict[str, int]:
    """Return ``{folder_id: item_count}`` for every folder in a Space,
    summed across both asset stores.

    Folders with zero items still get a 0 (the caller merges with the
    folder list to render the sidebar).
    """
    media_rows = (
        db.query(CreatorMediaAsset.folder_id, func.count(CreatorMediaAsset.id))
        .filter(
            CreatorMediaAsset.space_id == space_id,
            CreatorMediaAsset.status == "active",
            CreatorMediaAsset.folder_id.isnot(None),
        )
        .group_by(CreatorMediaAsset.folder_id)
        .all()
    )
    resource_rows = (
        db.query(SpaceResource.folder_id, func.count(SpaceResource.id))
        .filter(
            SpaceResource.space_id == space_id,
            SpaceResource.folder_id.isnot(None),
        )
        .group_by(SpaceResource.folder_id)
        .all()
    )
    counts: dict[str, int] = {}
    for fid, n in media_rows:
        counts[fid] = counts.get(fid, 0) + int(n)
    for fid, n in resource_rows:
        counts[fid] = counts.get(fid, 0) + int(n)
    return counts


def _serialise_folder(folder: LibraryFolder, item_count: int) -> dict:
    return {
        "id": folder.id,
        "name": folder.name,
        "position": folder.position,
        "item_count": item_count,
    }


@router.get(
    "/spaces/{slug}/library/folders",
    response_model=list[LibraryFolderResponse],
)
def list_library_folders(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    folders = (
        db.query(LibraryFolder)
        .filter(LibraryFolder.space_id == space.id)
        .order_by(LibraryFolder.position, LibraryFolder.created_at)
        .all()
    )
    counts = _folder_item_counts(db, space.id)
    return [_serialise_folder(f, counts.get(f.id, 0)) for f in folders]


@router.post(
    "/spaces/{slug}/library/folders",
    response_model=LibraryFolderResponse,
    status_code=201,
)
def create_library_folder(
    slug: str,
    body: LibraryFolderCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    # Default position — one past the current max, so new folders land
    # at the bottom of the sidebar rather than the top.
    if body.position is None:
        max_pos = (
            db.query(func.coalesce(func.max(LibraryFolder.position), -1))
            .filter(LibraryFolder.space_id == space.id)
            .scalar()
        )
        position = int(max_pos) + 1
    else:
        position = body.position
    folder = LibraryFolder(
        id=f"flr_{uuid4().hex[:12]}",
        space_id=space.id,
        name=body.name,
        position=position,
    )
    db.add(folder)
    db.commit()
    db.refresh(folder)
    return _serialise_folder(folder, 0)


@router.patch(
    "/spaces/{slug}/library/folders/{folder_id}",
    response_model=LibraryFolderResponse,
)
def update_library_folder(
    slug: str,
    folder_id: str,
    body: LibraryFolderUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    folder = db.query(LibraryFolder).filter(
        LibraryFolder.id == folder_id,
        LibraryFolder.space_id == space.id,
    ).first()
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found.")
    if body.name is not None:
        folder.name = body.name
    if body.position is not None:
        folder.position = body.position
    db.commit()
    db.refresh(folder)
    counts = _folder_item_counts(db, space.id)
    return _serialise_folder(folder, counts.get(folder.id, 0))


@router.delete(
    "/spaces/{slug}/library/folders/{folder_id}",
    status_code=204,
)
def delete_library_folder(
    slug: str,
    folder_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    folder = db.query(LibraryFolder).filter(
        LibraryFolder.id == folder_id,
        LibraryFolder.space_id == space.id,
    ).first()
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found.")
    # ON DELETE SET NULL on the child FKs. Contents fall back to
    # "All items" — never deleted with the folder.
    db.delete(folder)
    db.commit()


# ── Unified Library list ────────────────────────────────────────────

_MEDIA_TYPE_TO_LIBRARY: dict[str, str] = {
    "image": "image",
    "video": "video",
    "audio": "audio",
    "document": "document",
    "other": "document",
}

# Legacy SpaceResource resource_type values that predate this milestone.
# Anything not 'link' is surfaced as a file-kind item so historical
# content still appears in the Library even before the Phase 2 migration.
_LEGACY_RESOURCE_TYPE_TO_MEDIA: dict[str, str] = {
    "file": "document",
    "guide": "document",
    "template": "document",
    "replay": "video",
    "audio": "audio",
    "video": "video",
    "other": "document",
}


@router.get(
    "/spaces/{slug}/library",
    response_model=LibraryListResponse,
)
def list_library(
    slug: str,
    type: str = "any",           # image | video | audio | document | link | any
    folder: str = "all",         # <folder-id> | none | all
    q: str = "",
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    """Return the unified Library — every asset the creator can pick
    from, aggregated across the file store and the link store.

    Filters (all optional):
      * ``type`` — image | video | audio | document | link | any
      * ``folder`` — a folder id, ``none`` (uncategorised), or
        ``all`` (default; every folder + uncategorised)
      * ``q`` — substring match on title / description
      * ``limit`` / ``offset`` — pagination across the merged list
    """
    space = _get_managed_space(slug, current_user, db)

    include_files = type in ("any", "image", "video", "audio", "document")
    include_links = type in ("any", "link")

    q_norm = q.strip().lower()

    # ── Files (CreatorMediaAsset) ───────────────────────────────────
    media_rows: list[CreatorMediaAsset] = []
    if include_files:
        query = db.query(CreatorMediaAsset).filter(
            CreatorMediaAsset.space_id == space.id,
            CreatorMediaAsset.status == "active",
        )
        if type in ("image", "video", "audio", "document"):
            # 'document' filter accepts both stored media_type=document
            # AND media_type=other, since 'other' is where unfamiliar
            # file types land and the creator's mental model is "it's
            # a file, show it under Documents".
            if type == "document":
                query = query.filter(
                    CreatorMediaAsset.media_type.in_(["document", "other"]),
                )
            else:
                query = query.filter(CreatorMediaAsset.media_type == type)
        if folder == "none":
            query = query.filter(CreatorMediaAsset.folder_id.is_(None))
        elif folder != "all":
            query = query.filter(CreatorMediaAsset.folder_id == folder)
        if q_norm:
            query = query.filter(
                CreatorMediaAsset.title.ilike(f"%{q_norm}%")
                | CreatorMediaAsset.description.ilike(f"%{q_norm}%")
            )
        media_rows = query.all()

    # ── Links + legacy file rows (SpaceResource) ────────────────────
    # New items always have resource_type='link'. Legacy rows with
    # other resource_types are treated as files below.
    resource_rows: list[SpaceResource] = []
    if include_files or include_links:
        query = db.query(SpaceResource).filter(
            SpaceResource.space_id == space.id,
            SpaceResource.status != "archived",
        )
        if type == "link":
            query = query.filter(SpaceResource.resource_type == "link")
        elif type in ("image", "video", "audio", "document"):
            # Legacy file-type rows only.
            legacy_matching = [
                rt for rt, mt in _LEGACY_RESOURCE_TYPE_TO_MEDIA.items()
                if mt == type
            ]
            if not legacy_matching:
                query = query.filter(sa_false())
            else:
                query = query.filter(
                    SpaceResource.resource_type.in_(legacy_matching),
                )
        # type == 'any' → no resource_type filter (we surface both
        # links and legacy files together)
        if folder == "none":
            query = query.filter(SpaceResource.folder_id.is_(None))
        elif folder != "all":
            query = query.filter(SpaceResource.folder_id == folder)
        if q_norm:
            query = query.filter(
                SpaceResource.title.ilike(f"%{q_norm}%")
                | SpaceResource.description.ilike(f"%{q_norm}%")
            )
        resource_rows = query.all()

    # ── Usage counts (folded into the LibraryItem for the "used in N" chip) ──
    resource_ids = [r.id for r in resource_rows]
    resource_usage = _usage_counts_by_resource_id(db, resource_ids)
    media_ids = [a.id for a in media_rows]
    media_usage = _media_usage_counts(db, media_ids)

    # ── Merge + serialise ───────────────────────────────────────────
    items: list[dict] = []
    for a in media_rows:
        media_type_val = (
            a.media_type.value if hasattr(a.media_type, "value")
            else str(a.media_type)
        )
        items.append({
            "kind": "file",
            "id": a.id,
            "title": a.title,
            "description": a.description,
            "folder_id": a.folder_id,
            "used_in_count": media_usage.get(a.id, 0),
            "file": {
                "url": a.file_url,
                "mime_type": a.mime_type,
                "size_bytes": a.file_size_bytes,
                "original_filename": a.original_filename,
                "media_type": _MEDIA_TYPE_TO_LIBRARY.get(media_type_val, "document"),
                "extension": a.extension,
            },
            "link": None,
            "created_at": a.created_at,
            "updated_at": a.updated_at,
        })
    for r in resource_rows:
        rt = r.resource_type
        if rt == "link":
            items.append({
                "kind": "link",
                "id": r.id,
                "title": r.title,
                "description": r.description,
                "folder_id": r.folder_id,
                "used_in_count": resource_usage.get(r.id, 0),
                "file": None,
                "link": {
                    "url": r.url or "",
                    "resource_type": rt,
                },
                "created_at": r.created_at,
                "updated_at": r.updated_at,
            })
        else:
            # Legacy file-type SpaceResource. Presented as a file to
            # the creator so old and new uploads coexist smoothly.
            items.append({
                "kind": "file",
                "id": r.id,
                "title": r.title,
                "description": r.description,
                "folder_id": r.folder_id,
                "used_in_count": resource_usage.get(r.id, 0),
                "file": {
                    "url": r.url or "",
                    "mime_type": None,
                    "size_bytes": r.file_size,
                    "original_filename": r.file_name,
                    "media_type": _LEGACY_RESOURCE_TYPE_TO_MEDIA.get(rt, "document"),
                    "extension": None,
                },
                "link": None,
                "created_at": r.created_at,
                "updated_at": r.updated_at,
            })

    # Sort merged list by updated_at desc so the newest edits float up
    # regardless of which store they came from.
    items.sort(key=lambda x: x["updated_at"], reverse=True)
    total = len(items)
    items = items[offset : offset + limit]

    folders = (
        db.query(LibraryFolder)
        .filter(LibraryFolder.space_id == space.id)
        .order_by(LibraryFolder.position, LibraryFolder.created_at)
        .all()
    )
    folder_counts = _folder_item_counts(db, space.id)

    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "folders": [_serialise_folder(f, folder_counts.get(f.id, 0)) for f in folders],
    }


def _serialise_media(a: CreatorMediaAsset, usage_count: int) -> dict:
    return {
        "id": a.id,
        "space_id": a.space_id,
        "uploaded_by_user_id": a.uploaded_by_user_id,
        "title": a.title,
        "description": a.description,
        "alt_text": a.alt_text,
        "tags": a.tags,
        "original_filename": a.original_filename,
        "stored_filename": a.stored_filename,
        "storage_path": a.storage_path,
        "file_url": a.file_url,
        "mime_type": a.mime_type,
        "media_type": a.media_type.value if hasattr(a.media_type, "value") else str(a.media_type),
        "file_size_bytes": a.file_size_bytes,
        "extension": a.extension,
        "status": a.status.value if hasattr(a.status, "value") else str(a.status),
        "folder_id": a.folder_id,
        "usage_count": usage_count,
        "created_at": a.created_at,
        "updated_at": a.updated_at,
    }


@router.get("/spaces/{slug}/media", response_model=list[MediaAssetResponse])
def list_media(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    """Return active media assets for the given space, newest first."""
    space = _get_managed_space(slug, current_user, db)
    assets = (
        db.query(CreatorMediaAsset)
        .filter(
            CreatorMediaAsset.space_id == space.id,
            CreatorMediaAsset.status == "active",
        )
        .order_by(CreatorMediaAsset.created_at.desc())
        .all()
    )
    counts = _media_usage_counts(db, [a.id for a in assets])
    return [_serialise_media(a, counts.get(a.id, 0)) for a in assets]


# Synchronous on purpose, not an oversight.
#
# This handler now does blocking I/O — streaming the body to disk and
# transferring it to storage. In an ``async def`` that work runs ON the
# event loop, so a single 250 MB upload would stall every other request
# the process is serving. Declared ``def``, FastAPI runs it in its
# threadpool instead, which is where blocking work belongs. It awaits
# nothing, so there is nothing to give up.
@router.post("/spaces/{slug}/media", response_model=MediaAssetResponse, status_code=201)
def upload_media(
    slug: str,
    file: UploadFile = File(...),
    title: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> CreatorMediaAsset:
    """
    Upload a file to the media library for the given space.

    Files are organised under uploads/media/{space_slug}/.
    // TODO: Move video storage/streaming to Mux, Cloudflare Stream, S3, or similar before production-scale use.
    // TODO: protect private member resources behind authenticated access checks before production.
    """
    space = _get_managed_space(slug, current_user, db)
    original_name = file.filename or "upload"
    mime = file.content_type or "application/octet-stream"

    # Streamed to disk rather than read into memory. The Media Library
    # advertises 250 MB video, and ``await file.read()`` put all of it
    # in fc-api's heap on a 512 MB instance. That exposure was masked
    # until B6/B7 by Next truncating every proxied body at 10 MiB — so
    # the file never actually arrived. Fixing the truncation is what
    # makes streaming here necessary rather than merely tidy.
    try:
        storage_path, file_url, media_type, stored_filename, size = (
            _store_media_upload(file, original_name, mime, space.slug)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    ext = pathlib.Path(original_name).suffix.lower()
    used_title = title.strip() if title.strip() else pathlib.Path(original_name).stem

    asset = CreatorMediaAsset(
        id=str(uuid4()),
        space_id=space.id,
        uploaded_by_user_id=current_user.id,
        title=used_title,
        description=description.strip() if description.strip() else None,
        original_filename=original_name,
        stored_filename=stored_filename,
        storage_path=storage_path,
        file_url=file_url,
        mime_type=mime,
        media_type=media_type,
        file_size_bytes=size,
        extension=ext,
        status="active",
    )
    db.add(asset)
    db.commit()
    db.refresh(asset)
    return _serialise_media(asset, 0)


@router.patch("/spaces/{slug}/media/{media_id}", response_model=MediaAssetResponse)
def update_media(
    slug: str,
    media_id: str,
    body: MediaAssetUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    """Update title, description, alt text, or tags of a media asset.

    NEVER modifies the underlying file. NEVER creates a duplicate. Every
    reference to this asset elsewhere (step blocks, about blocks, covers,
    banners) continues to point at the same row and immediately reflects
    the updated metadata.
    """
    space = _get_managed_space(slug, current_user, db)
    asset = db.query(CreatorMediaAsset).filter(
        CreatorMediaAsset.id == media_id,
        CreatorMediaAsset.space_id == space.id,
    ).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Media asset not found.")
    if body.title is not None:
        asset.title = body.title
    if body.description is not None:
        asset.description = body.description or None
    if body.alt_text is not None:
        asset.alt_text = body.alt_text.strip() or None
    if body.tags is not None:
        # Normalise: strip whitespace around each tag, drop empties, dedupe
        cleaned = [t.strip() for t in body.tags.split(",")]
        deduped: list[str] = []
        for t in cleaned:
            if t and t.lower() not in [d.lower() for d in deduped]:
                deduped.append(t)
        asset.tags = ", ".join(deduped) if deduped else None
    # Folder move — distinguish "omitted" (leave alone) from "sent as
    # null" (move to All items). Explicitly-set folder ids are
    # validated against the space so a caller can't attach an asset
    # to a folder owned by another Collective.
    if "folder_id" in body.model_fields_set:
        if body.folder_id is None:
            asset.folder_id = None
        else:
            target = db.query(LibraryFolder).filter(
                LibraryFolder.id == body.folder_id,
                LibraryFolder.space_id == space.id,
            ).first()
            if not target:
                raise HTTPException(status_code=400, detail="Unknown folder.")
            asset.folder_id = target.id
    db.commit()
    db.refresh(asset)
    counts = _media_usage_counts(db, [asset.id])
    return _serialise_media(asset, counts.get(asset.id, 0))


@router.patch("/spaces/{slug}/media/{media_id}/archive", response_model=MediaAssetResponse)
def archive_media(
    slug: str,
    media_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    """Soft-archive a media asset. Hides from the active library."""
    space = _get_managed_space(slug, current_user, db)
    asset = db.query(CreatorMediaAsset).filter(
        CreatorMediaAsset.id == media_id,
        CreatorMediaAsset.space_id == space.id,
    ).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Media asset not found.")
    asset.status = "archived"
    db.commit()
    db.refresh(asset)
    return _serialise_media(asset, 0)


@router.get("/spaces/{slug}/media/{media_id}/usage", response_model=MediaUsageResponse)
def get_media_usage(
    slug: str,
    media_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    """Read-only: every place this media asset is referenced.

    Covers step blocks and about blocks that point at the asset through
    ``media_asset_id`` (image / audio / file_download), plus images
    placed inside columns blocks, which store their cells as JSON in
    ``content`` and so are invisible to a ``media_asset_id`` query.
    Pathway covers and step banners are referenced by URL (not
    media_asset_id) so they're not included here.
    """
    space = _get_managed_space(slug, current_user, db)
    asset = db.query(CreatorMediaAsset).filter(
        CreatorMediaAsset.id == media_id,
        CreatorMediaAsset.space_id == space.id,
    ).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Media asset not found.")

    refs: list[MediaUsageReference] = []

    step_rows = (
        db.query(PathwayStepBlock, PathwayStep, Pathway)
        .join(PathwayStep, PathwayStep.id == PathwayStepBlock.step_id)
        .join(Pathway, Pathway.id == PathwayStep.pathway_id)
        .filter(
            PathwayStepBlock.media_asset_id == media_id,
            Pathway.space_id == space.id,
        )
        .all()
    )
    for block, step, pathway in step_rows:
        bt = block.block_type.value if hasattr(block.block_type, "value") else str(block.block_type)
        refs.append(MediaUsageReference(
            kind=f"step_block_{bt}",
            pathway_id=pathway.id,
            pathway_title=pathway.title,
            pathway_slug=pathway.slug,
            step_id=step.id,
            step_title=step.title,
            step_slug=step.slug,
            label=f"{pathway.title} — {step.title} ({bt})",
        ))

    about_rows = (
        db.query(PathwayAboutBlock, Pathway)
        .join(Pathway, Pathway.id == PathwayAboutBlock.pathway_id)
        .filter(
            PathwayAboutBlock.media_asset_id == media_id,
            Pathway.space_id == space.id,
        )
        .all()
    )
    for block, pathway in about_rows:
        bt = block.block_type.value if hasattr(block.block_type, "value") else str(block.block_type)
        refs.append(MediaUsageReference(
            kind=f"about_block_{bt}",
            pathway_id=pathway.id,
            pathway_title=pathway.title,
            pathway_slug=pathway.slug,
            label=f"{pathway.title} (about page · {bt})",
        ))

    # Columns blocks keep their cells as JSON in ``content``, so an
    # image in a column has no ``media_asset_id`` to query. The LIKE is
    # only a prefilter to keep this off every columns block in the
    # collective; ``columns_image_asset_columns`` then parses the
    # envelope, so a creator who merely typed the id into a paragraph is
    # not reported as using the image.
    columns_step_rows = (
        db.query(PathwayStepBlock, PathwayStep, Pathway)
        .join(PathwayStep, PathwayStep.id == PathwayStepBlock.step_id)
        .join(Pathway, Pathway.id == PathwayStep.pathway_id)
        .filter(
            PathwayStepBlock.block_type == StepBlockType.columns,
            PathwayStepBlock.content.contains(media_id),
            Pathway.space_id == space.id,
        )
        .all()
    )
    for block, step, pathway in columns_step_rows:
        for column in columns_image_asset_columns(block.content, media_id):
            refs.append(MediaUsageReference(
                kind="step_block_columns",
                pathway_id=pathway.id,
                pathway_title=pathway.title,
                pathway_slug=pathway.slug,
                step_id=step.id,
                step_title=step.title,
                step_slug=step.slug,
                label=f"{pathway.title} — {step.title} (columns · column {column})",
            ))

    columns_about_rows = (
        db.query(PathwayAboutBlock, Pathway)
        .join(Pathway, Pathway.id == PathwayAboutBlock.pathway_id)
        .filter(
            PathwayAboutBlock.block_type == StepBlockType.columns,
            PathwayAboutBlock.content.contains(media_id),
            Pathway.space_id == space.id,
        )
        .all()
    )
    for block, pathway in columns_about_rows:
        for column in columns_image_asset_columns(block.content, media_id):
            refs.append(MediaUsageReference(
                kind="about_block_columns",
                pathway_id=pathway.id,
                pathway_title=pathway.title,
                pathway_slug=pathway.slug,
                label=f"{pathway.title} (about page · columns · column {column})",
            ))

    return MediaUsageResponse(media_id=media_id, references=refs)


# ---------------------------------------------------------------------------
# Step Blocks
# ---------------------------------------------------------------------------

@router.get(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/blocks",
    response_model=list[StepBlockResponse],
)
def list_step_blocks(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[PathwayStepBlock]:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)
    return (
        db.query(PathwayStepBlock)
        .options(
            selectinload(PathwayStepBlock.media_asset),
            selectinload(PathwayStepBlock.resource),
        )
        .filter(PathwayStepBlock.step_id == step.id)
        .order_by(PathwayStepBlock.position)
        .all()
    )


def _parse_inline_bold(raw: str) -> list[dict]:
    nodes: list[dict] = []
    parts = re.split(r"\*\*(.+?)\*\*", raw)
    for i, part in enumerate(parts):
        if not part:
            continue
        if i % 2 == 0:
            nodes.append({"type": "text", "text": part})
        else:
            nodes.append({"type": "text", "marks": [{"type": "bold"}], "text": part})
    return nodes or [{"type": "text", "text": ""}]


def _content_body_to_tiptap(content_body: str) -> str:
    chunks = [c.strip() for c in re.split(r"\n\n+", content_body.strip()) if c.strip()]
    nodes: list[dict] = []
    for chunk in chunks:
        if chunk == "---":
            nodes.append({"type": "horizontalRule"})
            continue
        lines = chunk.split("\n")
        if all(ln.startswith("- ") for ln in lines):
            nodes.append({"type": "bulletList", "content": [
                {"type": "listItem", "content": [
                    {"type": "paragraph", "content": _parse_inline_bold(ln[2:])}
                ]}
                for ln in lines
            ]})
            continue
        if len(lines) == 1 and re.match(r"^\*\*[^*]+\*\*$", chunk):
            nodes.append({"type": "heading", "attrs": {"level": 3},
                          "content": [{"type": "text", "text": chunk[2:-2]}]})
            continue
        para_text = " ".join(ln.strip() for ln in lines if ln.strip())
        nodes.append({"type": "paragraph", "content": _parse_inline_bold(para_text)})
    if not nodes:
        nodes = [{"type": "paragraph", "content": [{"type": "text", "text": ""}]}]
    return json.dumps({"type": "doc", "content": nodes}, ensure_ascii=False)


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/convert-legacy",
    response_model=list[StepBlockResponse],
    status_code=201,
)
def convert_legacy_content(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> list[PathwayStepBlock]:
    """Convert a step's legacy content_body into an editable text block.

    Only acts when content_body is non-empty and the step has no existing blocks.
    Safe to call multiple times — subsequent calls are no-ops.
    """
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)

    existing = (
        db.query(PathwayStepBlock)
        .filter(PathwayStepBlock.step_id == step.id)
        .order_by(PathwayStepBlock.position)
        .all()
    )
    if existing:
        return existing  # Already has blocks — nothing to do

    if not step.content_body or not step.content_body.strip():
        return []  # No legacy content to convert

    tiptap_json = _content_body_to_tiptap(step.content_body)
    block = PathwayStepBlock(
        id=str(uuid4()),
        step_id=step.id,
        block_type="text",  # type: ignore[arg-type]
        position=0,
        content=tiptap_json,
    )
    db.add(block)
    db.commit()
    db.refresh(block)
    return [block]


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/blocks",
    response_model=StepBlockResponse,
    status_code=201,
)
def create_step_block(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    body: StepBlockCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PathwayStepBlock:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)

    # Validate media_asset_id belongs to this space
    if body.media_asset_id:
        asset = db.query(CreatorMediaAsset).filter(
            CreatorMediaAsset.id == body.media_asset_id,
            CreatorMediaAsset.space_id == space.id,
        ).first()
        if not asset:
            raise HTTPException(status_code=404, detail="Media asset not found in this space.")

    # Validate resource_id belongs to this space (so creators can't link to
    # another collective's resources).
    if body.resource_id:
        linked = db.query(SpaceResource).filter(
            SpaceResource.id == body.resource_id,
            SpaceResource.space_id == space.id,
        ).first()
        if not linked:
            raise HTTPException(status_code=404, detail="Resource not found in this space.")

    # Embed blocks: extract iframe src if needed, validate against allowlist.
    # Empty URL is allowed on creation so creators can drop in a stub block
    # and configure it in the edit form.
    embed_url = body.embed_url
    content = body.content
    label = body.label
    caption = body.caption
    if body.block_type == "embed" and embed_url:
        try:
            embed_url = extract_and_validate_embed_url(embed_url)
        except EmbedValidationError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    elif body.block_type == "button":
        # Button validators are URL- and text-required, but only when those
        # fields are actually provided. An empty button block is a valid stub.
        normalised = _normalise_button_fields({
            "embed_url": embed_url,
            "label": label,
            "caption": caption,
            "content": content,
        })
        embed_url = normalised["embed_url"]
        label = normalised["label"]
        caption = normalised["caption"]
        content = normalised["content"]
    elif body.block_type in ("link", "video_embed") and embed_url:
        # SEC-016-1 — ``link`` renders ``<a href={embed_url}>`` directly.
        # ``video_embed`` renders an iframe when the URL matches a
        # provider pattern (``getEmbedUrl`` client-side) and falls back
        # to ``<a href={embed_url}>`` otherwise. Either way the URL can
        # reach a clickable navigation sink, so apply nav-URL validation.
        try:
            embed_url = validate_nav_url(embed_url)
        except ContentUrlError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    elif body.block_type == "image" and embed_url:
        # SEC-016-1 — ``image`` blocks with no linked asset fall back to
        # rendering ``<img src={embed_url}>``. Use media-URL validation
        # (no mailto).
        try:
            embed_url = validate_media_url(embed_url)
        except ContentUrlError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    # Determine position. When a caller passes an explicit position we
    # shift every existing block at or after that position up by one so
    # the new row lands cleanly in the middle of the sequence. This
    # supports the pathway editor's "insert between" affordance without
    # a follow-up reorder round-trip.
    if body.position is not None:
        position = body.position
        db.query(PathwayStepBlock).filter(
            PathwayStepBlock.step_id == step.id,
            PathwayStepBlock.position >= position,
        ).update(
            {PathwayStepBlock.position: PathwayStepBlock.position + 1},
            synchronize_session=False,
        )
    else:
        max_pos = (
            db.query(func.max(PathwayStepBlock.position))
            .filter(PathwayStepBlock.step_id == step.id)
            .scalar()
        )
        # ``max_pos is None`` rather than ``max_pos or -1``: the highest
        # existing position is legitimately **0**, and ``0 or -1`` is
        # ``-1``, so the second block landed on position 0 beside the
        # first — and so did every block after it. Order then fell back
        # to insertion order and only a manual reorder separated them.
        position = 0 if max_pos is None else max_pos + 1

    block = PathwayStepBlock(
        id=str(uuid4()),
        step_id=step.id,
        block_type=body.block_type,
        position=position,
        content=content,
        label=label,
        caption=caption,
        heading=body.heading,
        embed_url=embed_url,
        media_asset_id=body.media_asset_id,
        resource_id=body.resource_id,
        container_style=body.container_style,
    )
    db.add(block)
    db.commit()
    db.refresh(block)
    db.refresh(block, ["media_asset", "resource"])
    return block


# IMPORTANT: Register /blocks/reorder BEFORE /blocks/{block_id} to avoid route conflict
@router.patch(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/blocks/reorder",
    response_model=list[StepBlockResponse],
)
def reorder_step_blocks(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    body: StepBlockReorderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> list[PathwayStepBlock]:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)

    blocks = {
        b.id: b
        for b in db.query(PathwayStepBlock)
        .filter(PathwayStepBlock.step_id == step.id)
        .all()
    }
    for pos, block_id in enumerate(body.ids):
        if block_id in blocks:
            blocks[block_id].position = pos
    db.commit()

    return (
        db.query(PathwayStepBlock)
        .options(
            selectinload(PathwayStepBlock.media_asset),
            selectinload(PathwayStepBlock.resource),
        )
        .filter(PathwayStepBlock.step_id == step.id)
        .order_by(PathwayStepBlock.position)
        .all()
    )


@router.patch(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/blocks/{block_id}",
    response_model=StepBlockResponse,
)
def update_step_block(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    block_id: str,
    body: StepBlockUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PathwayStepBlock:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)

    block = db.query(PathwayStepBlock).filter(
        PathwayStepBlock.id == block_id,
        PathwayStepBlock.step_id == step.id,
    ).first()
    if not block:
        raise HTTPException(status_code=404, detail="Block not found.")

    if body.media_asset_id is not None:
        asset = db.query(CreatorMediaAsset).filter(
            CreatorMediaAsset.id == body.media_asset_id,
            CreatorMediaAsset.space_id == space.id,
        ).first()
        if not asset:
            raise HTTPException(status_code=404, detail="Media asset not found in this space.")

    if body.resource_id is not None:
        linked = db.query(SpaceResource).filter(
            SpaceResource.id == body.resource_id,
            SpaceResource.space_id == space.id,
        ).first()
        if not linked:
            raise HTTPException(status_code=404, detail="Resource not found in this space.")

    patch = body.model_dump(exclude_unset=True)

    # Embed blocks: only validate when the creator has actually entered a URL.
    # Clearing the URL (saving with empty/null) is allowed — the block just
    # won't render until they paste a real one.
    if block.block_type == StepBlockType.embed and patch.get("embed_url"):
        try:
            patch["embed_url"] = extract_and_validate_embed_url(patch["embed_url"])
        except EmbedValidationError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    # SEC-016-1 — mirror create_step_block: nav-URL policy for link and
    # video_embed (fallback <a href>), media-URL policy for image
    # fallback <img src>. Only validated when a URL is actually present;
    # clearing remains allowed.
    if (
        block.block_type in (StepBlockType.link, StepBlockType.video_embed)
        and patch.get("embed_url")
    ):
        try:
            patch["embed_url"] = validate_nav_url(patch["embed_url"])
        except ContentUrlError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    if block.block_type == StepBlockType.image and patch.get("embed_url"):
        try:
            patch["embed_url"] = validate_media_url(patch["embed_url"])
        except ContentUrlError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    # Button blocks: _normalise_button_fields skips empty URL/text so a stub
    # button can still be saved while editing in progress.
    if block.block_type == StepBlockType.button:
        _normalise_button_fields(patch)

    for field, value in patch.items():
        setattr(block, field, value)

    db.commit()
    db.refresh(block)
    db.refresh(block, ["media_asset", "resource"])
    return block


@router.delete(
    "/spaces/{slug}/pathways/{pathway_slug}/steps/{step_slug}/blocks/{block_id}",
    status_code=204,
)
def delete_step_block(
    slug: str,
    pathway_slug: str,
    step_slug: str,
    block_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    step = _get_step(pathway, step_slug, db)

    block = db.query(PathwayStepBlock).filter(
        PathwayStepBlock.id == block_id,
        PathwayStepBlock.step_id == step.id,
    ).first()
    if not block:
        raise HTTPException(status_code=404, detail="Block not found.")

    db.delete(block)
    db.commit()


# ---------------------------------------------------------------------------
# Pathway About Blocks — CRUD for the pathway-level about/sales page
# ---------------------------------------------------------------------------

@router.get(
    "/spaces/{slug}/pathways/{pathway_slug}/about-blocks",
    response_model=list[AboutBlockResponse],
)
def list_about_blocks(
    slug: str,
    pathway_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[PathwayAboutBlock]:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    return (
        db.query(PathwayAboutBlock)
        .options(
            selectinload(PathwayAboutBlock.media_asset),
            selectinload(PathwayAboutBlock.resource),
        )
        .filter(PathwayAboutBlock.pathway_id == pathway.id)
        .order_by(PathwayAboutBlock.position)
        .all()
    )


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/about-blocks",
    response_model=AboutBlockResponse,
    status_code=201,
)
def create_about_block(
    slug: str,
    pathway_slug: str,
    body: AboutBlockCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PathwayAboutBlock:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)

    if body.media_asset_id:
        asset = db.query(CreatorMediaAsset).filter(
            CreatorMediaAsset.id == body.media_asset_id,
            CreatorMediaAsset.space_id == space.id,
        ).first()
        if not asset:
            raise HTTPException(status_code=404, detail="Media asset not found in this space.")

    if body.resource_id:
        linked = db.query(SpaceResource).filter(
            SpaceResource.id == body.resource_id,
            SpaceResource.space_id == space.id,
        ).first()
        if not linked:
            raise HTTPException(status_code=404, detail="Resource not found in this space.")

    # Embed/Button blocks: only validate provided fields. Empty stubs allowed.
    embed_url = body.embed_url
    content = body.content
    label = body.label
    caption = body.caption
    if body.block_type == "embed" and embed_url:
        try:
            embed_url = extract_and_validate_embed_url(embed_url)
        except EmbedValidationError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    elif body.block_type == "button":
        normalised = _normalise_button_fields({
            "embed_url": embed_url,
            "label": label,
            "caption": caption,
            "content": content,
        })
        embed_url = normalised["embed_url"]
        label = normalised["label"]
        caption = normalised["caption"]
        content = normalised["content"]
    elif body.block_type in ("link", "video_embed") and embed_url:
        # SEC-016-1 — mirror create_step_block: about blocks render
        # through the same renderer family (AboutBlockRenderer), so the
        # link/video_embed fallback anchor is the same navigation sink.
        try:
            embed_url = validate_nav_url(embed_url)
        except ContentUrlError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    elif body.block_type == "image" and embed_url:
        # SEC-016-1 — image blocks without a linked media_asset fall back
        # to ``<img src={embed_url}>``. Media-URL policy (no mailto).
        try:
            embed_url = validate_media_url(embed_url)
        except ContentUrlError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    if body.position is not None:
        position = body.position
    else:
        max_pos = (
            db.query(func.max(PathwayAboutBlock.position))
            .filter(PathwayAboutBlock.pathway_id == pathway.id)
            .scalar()
        )
        # ``max_pos is None`` rather than ``max_pos or -1``: the highest
        # existing position is legitimately **0**, and ``0 or -1`` is
        # ``-1``, so the second block landed on position 0 beside the
        # first — and so did every block after it. Order then fell back
        # to insertion order and only a manual reorder separated them.
        position = 0 if max_pos is None else max_pos + 1

    block = PathwayAboutBlock(
        id=str(uuid4()),
        # Populate both the legacy pointer AND the polymorphic
        # owner fields (migration 113) so new rows stay coherent
        # regardless of which reader queries them.
        pathway_id=pathway.id,
        owner_kind="pathway",
        owner_id=pathway.id,
        block_type=body.block_type,
        position=position,
        content=content,
        label=label,
        caption=caption,
        heading=body.heading,
        embed_url=embed_url,
        media_asset_id=body.media_asset_id,
        resource_id=body.resource_id,
        container_style=body.container_style,
    )
    db.add(block)
    db.commit()
    db.refresh(block)
    db.refresh(block, ["media_asset", "resource"])
    return block


# IMPORTANT: /about-blocks/reorder must be registered BEFORE /about-blocks/{block_id}
@router.patch(
    "/spaces/{slug}/pathways/{pathway_slug}/about-blocks/reorder",
    response_model=list[AboutBlockResponse],
)
def reorder_about_blocks(
    slug: str,
    pathway_slug: str,
    body: AboutBlockReorderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> list[PathwayAboutBlock]:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)

    blocks = {
        b.id: b
        for b in db.query(PathwayAboutBlock)
        .filter(PathwayAboutBlock.pathway_id == pathway.id)
        .all()
    }
    for pos, block_id in enumerate(body.ids):
        if block_id in blocks:
            blocks[block_id].position = pos
    db.commit()

    return (
        db.query(PathwayAboutBlock)
        .options(
            selectinload(PathwayAboutBlock.media_asset),
            selectinload(PathwayAboutBlock.resource),
        )
        .filter(PathwayAboutBlock.pathway_id == pathway.id)
        .order_by(PathwayAboutBlock.position)
        .all()
    )


@router.patch(
    "/spaces/{slug}/pathways/{pathway_slug}/about-blocks/{block_id}",
    response_model=AboutBlockResponse,
)
def update_about_block(
    slug: str,
    pathway_slug: str,
    block_id: str,
    body: AboutBlockUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> PathwayAboutBlock:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)

    block = db.query(PathwayAboutBlock).filter(
        PathwayAboutBlock.id == block_id,
        PathwayAboutBlock.pathway_id == pathway.id,
    ).first()
    if not block:
        raise HTTPException(status_code=404, detail="About block not found.")

    if body.media_asset_id is not None:
        asset = db.query(CreatorMediaAsset).filter(
            CreatorMediaAsset.id == body.media_asset_id,
            CreatorMediaAsset.space_id == space.id,
        ).first()
        if not asset:
            raise HTTPException(status_code=404, detail="Media asset not found in this space.")

    if body.resource_id is not None:
        linked = db.query(SpaceResource).filter(
            SpaceResource.id == body.resource_id,
            SpaceResource.space_id == space.id,
        ).first()
        if not linked:
            raise HTTPException(status_code=404, detail="Resource not found in this space.")

    patch = body.model_dump(exclude_unset=True)

    # Embed/Button: only validate when the creator has actually entered values.
    if block.block_type == StepBlockType.embed and patch.get("embed_url"):
        try:
            patch["embed_url"] = extract_and_validate_embed_url(patch["embed_url"])
        except EmbedValidationError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    # SEC-016-1 — mirror create_about_block for the link/video_embed/image
    # navigation and media sinks. Empty/absent URL leaves the block alone.
    if (
        block.block_type in (StepBlockType.link, StepBlockType.video_embed)
        and patch.get("embed_url")
    ):
        try:
            patch["embed_url"] = validate_nav_url(patch["embed_url"])
        except ContentUrlError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    if block.block_type == StepBlockType.image and patch.get("embed_url"):
        try:
            patch["embed_url"] = validate_media_url(patch["embed_url"])
        except ContentUrlError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    if block.block_type == StepBlockType.button:
        _normalise_button_fields(patch)

    for field, value in patch.items():
        setattr(block, field, value)

    db.commit()
    db.refresh(block)
    db.refresh(block, ["media_asset", "resource"])
    return block


@router.delete(
    "/spaces/{slug}/pathways/{pathway_slug}/about-blocks/{block_id}",
    status_code=204,
)
def delete_about_block(
    slug: str,
    pathway_slug: str,
    block_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)

    block = db.query(PathwayAboutBlock).filter(
        PathwayAboutBlock.id == block_id,
        PathwayAboutBlock.pathway_id == pathway.id,
    ).first()
    if not block:
        raise HTTPException(status_code=404, detail="About block not found.")

    db.delete(block)
    db.commit()


# ---------------------------------------------------------------------------
# Space Resources (collective-level) — Resources v2 (many-to-many pathways)
# ---------------------------------------------------------------------------

def _validate_pathway_ids(space: Space, pathway_ids: list[str], db: Session) -> list[Pathway]:
    """Return Pathway rows for `pathway_ids`, validating they belong to `space`.

    Raises 400 if any id doesn't belong to the space (prevents creator from
    attaching a resource to a pathway in a different collective).
    """
    if not pathway_ids:
        return []
    # Strip duplicates & empties
    cleaned = [pid for pid in {pid for pid in pathway_ids if pid}]
    if not cleaned:
        return []
    rows = (
        db.query(Pathway)
        .filter(Pathway.space_id == space.id, Pathway.id.in_(cleaned))
        .all()
    )
    if len(rows) != len(cleaned):
        raise HTTPException(
            status_code=400,
            detail="One or more pathway_ids do not belong to this collective.",
        )
    return rows


def _resolve_library_folder(
    folder_id: str | None, space: Space, db: Session,
) -> str | None:
    """Validate an incoming folder id against the current Collective.

    Returns the folder id on hit, ``None`` when the caller sent null
    or omitted the field. Raises 400 for an unknown or cross-space
    id so a mis-scoped write can't cross Collective boundaries.
    """
    if not folder_id:
        return None
    folder = db.query(LibraryFolder).filter(
        LibraryFolder.id == folder_id,
        LibraryFolder.space_id == space.id,
    ).first()
    if not folder:
        raise HTTPException(status_code=400, detail="Unknown folder.")
    return folder.id


def _legacy_scope_for(pathways: list[Pathway]) -> tuple[str, str | None]:
    """Compute legacy (scope, pathway_id) tuple from the v2 pathway list.

    Kept for back-compat: those columns still get written on every save.
    See SpaceResource docstring.
    """
    if not pathways:
        return ("general", None)
    return ("pathway", pathways[0].id)


def _resolve_pathway_ids(body_pathway_ids: list[str] | None, legacy_scope: str | None, legacy_pathway_id: str | None) -> list[str] | None:
    """Translate a v1-style {scope, pathway_id} or v2-style pathway_ids into a list.

    Returns None if the caller didn't supply anything (no change desired).
    Empty list means "set to General" (clear all pathway attachments).
    """
    if body_pathway_ids is not None:
        return body_pathway_ids
    if legacy_scope is None and legacy_pathway_id is None:
        return None
    if legacy_scope == "general":
        return []
    if legacy_scope == "pathway" and legacy_pathway_id:
        return [legacy_pathway_id]
    return None


def _usage_counts_by_resource_id(db: Session, resource_ids: list[str]) -> dict[str, int]:
    """Single grouped query: count step + about block references per resource."""
    if not resource_ids:
        return {}
    step_rows = (
        db.query(PathwayStepBlock.resource_id, func.count(PathwayStepBlock.id))
        .filter(PathwayStepBlock.resource_id.in_(resource_ids))
        .group_by(PathwayStepBlock.resource_id)
        .all()
    )
    about_rows = (
        db.query(PathwayAboutBlock.resource_id, func.count(PathwayAboutBlock.id))
        .filter(PathwayAboutBlock.resource_id.in_(resource_ids))
        .group_by(PathwayAboutBlock.resource_id)
        .all()
    )
    counts: dict[str, int] = {}
    for rid, n in step_rows:
        counts[rid] = counts.get(rid, 0) + int(n)
    for rid, n in about_rows:
        counts[rid] = counts.get(rid, 0) + int(n)
    return counts


def _serialise_resource(r: SpaceResource, usage_count: int) -> dict:
    """Build a ResourceResponse dict (so we don't need to attach usage_count
    to the ORM object before from_attributes validation).
    """
    return {
        "id": r.id,
        "title": r.title,
        "description": r.description,
        "resource_type": r.resource_type,
        "url": r.url,
        "file_name": r.file_name,
        "file_size": r.file_size,
        "status": r.status,
        "sort_order": r.sort_order,
        "pathways": [
            {"id": p.id, "slug": p.slug, "title": p.title} for p in r.pathways
        ],
        "usage_count": usage_count,
        "scope": r.scope,
        "pathway_id": r.pathway_id,
        "folder_id": r.folder_id,
        "created_at": r.created_at,
        "updated_at": r.updated_at,
    }


@router.get("/spaces/{slug}/resources", response_model=list[ResourceResponse])
def list_space_resources(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    resources = (
        db.query(SpaceResource)
        .filter(SpaceResource.space_id == space.id)
        .order_by(SpaceResource.sort_order, SpaceResource.created_at)
        .all()
    )
    counts = _usage_counts_by_resource_id(db, [r.id for r in resources])
    return [_serialise_resource(r, counts.get(r.id, 0)) for r in resources]


@router.post("/spaces/{slug}/resources", response_model=ResourceResponse, status_code=201)
def create_space_resource(
    slug: str,
    body: ResourceCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    resolved_ids = _resolve_pathway_ids(body.pathway_ids, body.scope, body.pathway_id) or []
    attached = _validate_pathway_ids(space, resolved_ids, db)
    legacy_scope, legacy_pid = _legacy_scope_for(attached)
    folder_id = _resolve_library_folder(body.folder_id, space, db)
    resource = SpaceResource(
        id=uuid4().hex,
        space_id=space.id,
        created_by_id=current_user.id,
        title=body.title.strip(),
        description=body.description.strip() if body.description else None,
        resource_type=body.resource_type,
        url=body.url.strip() if body.url else None,
        status=body.status,
        sort_order=body.sort_order,
        folder_id=folder_id,
        scope=legacy_scope,
        pathway_id=legacy_pid,
        pathways=attached,
    )
    db.add(resource)
    db.commit()
    db.refresh(resource)
    return _serialise_resource(resource, 0)


# Synchronous on purpose, not an oversight.
#
# This handler now does blocking I/O — streaming the body to disk and
# transferring it to storage. In an ``async def`` that work runs ON the
# event loop, so a single 250 MB upload would stall every other request
# the process is serving. Declared ``def``, FastAPI runs it in its
# threadpool instead, which is where blocking work belongs. It awaits
# nothing, so there is nothing to give up.
@router.post("/spaces/{slug}/resources/upload", response_model=ResourceResponse, status_code=201)
def upload_space_resource_file(
    slug: str,
    title: str = Form(...),
    description: str | None = Form(None),
    resource_type: str = Form("file"),
    status: str = Form("draft"),
    scope: str = Form("general"),
    pathway_id: str | None = Form(None),
    pathway_ids: str | None = Form(None),  # JSON-encoded list[str] or comma-separated
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    filename = file.filename or "resource"
    try:
        # Streamed — same reasoning as ``upload_media`` above.
        storage_path, file_url, _, stored_filename, file_size = _store_media_upload(
            file, filename, file.content_type or "application/octet-stream", space.slug
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Parse pathway_ids form field (JSON list preferred, comma-fallback)
    parsed_ids: list[str] | None = None
    if pathway_ids:
        try:
            parsed = json.loads(pathway_ids)
            if isinstance(parsed, list):
                parsed_ids = [str(x) for x in parsed if x]
        except (ValueError, TypeError):
            parsed_ids = [p.strip() for p in pathway_ids.split(",") if p.strip()]

    resolved_ids = _resolve_pathway_ids(parsed_ids, scope, pathway_id) or []
    attached = _validate_pathway_ids(space, resolved_ids, db)
    legacy_scope, legacy_pid = _legacy_scope_for(attached)

    resource = SpaceResource(
        id=uuid4().hex,
        space_id=space.id,
        created_by_id=current_user.id,
        title=title.strip(),
        description=description.strip() if description else None,
        resource_type=resource_type if resource_type in ("link", "file", "replay", "guide", "template", "audio", "video", "other") else "file",
        url=file_url,
        file_name=filename,
        file_size=file_size,
        status=status if status in ("draft", "published", "archived") else "draft",
        sort_order=0,
        scope=legacy_scope,
        pathway_id=legacy_pid,
        pathways=attached,
    )
    db.add(resource)
    db.commit()
    db.refresh(resource)
    return _serialise_resource(resource, 0)


@router.patch("/spaces/{slug}/resources/{resource_id}", response_model=ResourceResponse)
def update_space_resource(
    slug: str,
    resource_id: str,
    body: ResourceUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    resource = db.query(SpaceResource).filter(
        SpaceResource.id == resource_id,
        SpaceResource.space_id == space.id,
    ).first()
    if not resource:
        raise HTTPException(status_code=404, detail="Resource not found.")
    if body.title is not None:
        resource.title = body.title
    if body.description is not None:
        resource.description = body.description.strip() or None
    if body.resource_type is not None:
        resource.resource_type = body.resource_type
    if body.url is not None:
        resource.url = body.url.strip() or None
    if body.status is not None:
        resource.status = body.status
    if body.sort_order is not None:
        resource.sort_order = body.sort_order

    # Folder move — distinguish "omitted" from "sent as null".
    if "folder_id" in body.model_fields_set:
        if body.folder_id is None:
            resource.folder_id = None
        else:
            resource.folder_id = _resolve_library_folder(body.folder_id, space, db)

    # Pathway assignment: accept v2 list OR legacy scope/pathway_id, then
    # rewrite the join rows + sync legacy columns.
    resolved_ids = _resolve_pathway_ids(body.pathway_ids, body.scope, body.pathway_id)
    if resolved_ids is not None:
        attached = _validate_pathway_ids(space, resolved_ids, db)
        resource.pathways = attached
        legacy_scope, legacy_pid = _legacy_scope_for(attached)
        resource.scope = legacy_scope
        resource.pathway_id = legacy_pid

    db.commit()
    db.refresh(resource)
    counts = _usage_counts_by_resource_id(db, [resource.id])
    return _serialise_resource(resource, counts.get(resource.id, 0))


@router.delete("/spaces/{slug}/resources/{resource_id}", status_code=204)
def delete_space_resource(
    slug: str,
    resource_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    space = _get_managed_space(slug, current_user, db)
    resource = db.query(SpaceResource).filter(
        SpaceResource.id == resource_id,
        SpaceResource.space_id == space.id,
    ).first()
    if not resource:
        raise HTTPException(status_code=404, detail="Resource not found.")
    # If it's an uploaded file, clean up from disk
    if resource.url and resource.url.startswith("/api/uploads/"):
        delete_file(resource.url.removeprefix("/api/uploads/"))
    db.delete(resource)
    db.commit()


@router.get(
    "/spaces/{slug}/resources/{resource_id}/usage",
    response_model=ResourceUsageResponse,
)
def get_resource_usage(
    slug: str,
    resource_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    """Read-only: every place this resource is referenced from a pathway block.

    Used by the Creator Studio "Used in N places ▼" expander.
    """
    space = _get_managed_space(slug, current_user, db)
    resource = db.query(SpaceResource).filter(
        SpaceResource.id == resource_id,
        SpaceResource.space_id == space.id,
    ).first()
    if not resource:
        raise HTTPException(status_code=404, detail="Resource not found.")

    refs: list[ResourceUsageReference] = []

    # Step blocks → step → pathway
    step_block_rows = (
        db.query(PathwayStepBlock, PathwayStep, Pathway)
        .join(PathwayStep, PathwayStep.id == PathwayStepBlock.step_id)
        .join(Pathway, Pathway.id == PathwayStep.pathway_id)
        .filter(
            PathwayStepBlock.resource_id == resource_id,
            Pathway.space_id == space.id,
        )
        .all()
    )
    for _block, step, pathway in step_block_rows:
        refs.append(ResourceUsageReference(
            kind="step_block",
            pathway_id=pathway.id,
            pathway_title=pathway.title,
            pathway_slug=pathway.slug,
            step_id=step.id,
            step_title=step.title,
            step_slug=step.slug,
            href=f"/creator-studio/pathways/{pathway.slug}/steps/{step.slug}",
        ))

    # About blocks → pathway
    about_block_rows = (
        db.query(PathwayAboutBlock, Pathway)
        .join(Pathway, Pathway.id == PathwayAboutBlock.pathway_id)
        .filter(
            PathwayAboutBlock.resource_id == resource_id,
            Pathway.space_id == space.id,
        )
        .all()
    )
    for _block, pathway in about_block_rows:
        refs.append(ResourceUsageReference(
            kind="about_block",
            pathway_id=pathway.id,
            pathway_title=pathway.title,
            pathway_slug=pathway.slug,
            href=f"/creator-studio/pathways/{pathway.slug}/about",
        ))

    return ResourceUsageResponse(resource_id=resource_id, references=refs)


# ---------------------------------------------------------------------------
# Creator Payments
# ---------------------------------------------------------------------------

@router.get("/payments/summary", response_model=CreatorPaymentSummary)
def get_creator_payment_summary(
    space_slug: str | None = None,
    current_user: User = Depends(get_creator_user),
    db: Session = Depends(get_db),
) -> CreatorPaymentSummary:
    """Earnings summary for the current creator, optionally scoped to
    a single Collective by ``space_slug``.

    Scope rules are identical to :func:`list_creator_payments` — the
    summary and row list MUST always be computed over the same scope
    so the numbers stay consistent within a page render.

    ``pending_payout_cents`` = retained creator amount for
    ``status IN (succeeded, partially_refunded, refunded)`` rows
    whose ``payout_status='pending'``.
    """
    from app.models.payment import PaymentProvider as _PP

    _MEMBER_TYPES = [
        PaymentTransactionType.member_pathway_purchase,
        PaymentTransactionType.member_collective_purchase,
        PaymentTransactionType.member_pathway_subscription,
        PaymentTransactionType.member_collective_subscription,
        # B4B unified checkout writes this type for every card
        # purchase of a Payment Option.
        PaymentTransactionType.member_payment_option_purchase,
        PaymentTransactionType.member_series_pass_purchase,
    ]
    scope_filter = _resolve_space_scope_or_creator_wide(
        space_slug=space_slug, current_user=current_user, db=db,
    )
    rows = (
        db.query(PaymentTransaction)
        .filter(
            scope_filter,
            PaymentTransaction.transaction_type.in_([t.value for t in _MEMBER_TYPES]),
            # Same rationale as ``list_creator_payments`` — Access-only
            # audit anchors (Grant Access, legacy manual records) must
            # not contribute to Gross Sales / Fees / Estimated Creator
            # Earnings on the Payments received page.
            PaymentTransaction.payment_provider == _PP.stripe,
        )
        .all()
    )
    # Aggregation base: every row whose payment historically
    # succeeded — including partially and fully refunded rows. Gross
    # Sales is the original before-refund amount (historical fact);
    # Refunds is the cumulative refunded amount; Total Revenue /
    # Net retained = Gross - Refunds. A fully-refunded row therefore
    # contributes its full gross to Gross Sales AND its full refunded
    # amount to Refunds, netting to zero — the correct product
    # semantic. ``failed`` / ``cancelled`` / ``pending`` rows are
    # excluded from every aggregate.
    in_scope = [
        r for r in rows if r.status in (
            PaymentTransactionStatus.succeeded,
            PaymentTransactionStatus.partially_refunded,
            PaymentTransactionStatus.refunded,
        )
    ]
    gross = sum(r.gross_amount_cents for r in in_scope)
    refunded = sum(r.refunded_amount_cents or 0 for r in in_scope)
    # Retained platform fee and retained creator net — subtract the
    # cumulative reversal columns (migration 127) so refunds properly
    # reduce both figures. Without this, a fully-refunded row would
    # still contribute its full original fee + creator amount to the
    # totals — silently overstating platform revenue and creator
    # earnings once creators run non-zero fees.
    platform_fee_original = sum(r.platform_fee_cents for r in in_scope)
    platform_fee_reversed = sum(
        (r.refunded_platform_fee_cents or 0) for r in in_scope
    )
    platform_fee = platform_fee_original - platform_fee_reversed
    creator_net_original = sum(r.net_creator_amount_cents or 0 for r in in_scope)
    creator_net_reversed = sum(
        (r.refunded_creator_amount_cents or 0) for r in in_scope
    )
    creator_net = creator_net_original - creator_net_reversed
    # Pending payout uses RETAINED creator amount (net - reversed).
    # A partially-refunded row contributes only its retained portion;
    # a fully-refunded row contributes zero.
    pending_payout = sum(
        (r.net_creator_amount_cents or 0)
        - (r.refunded_creator_amount_cents or 0)
        for r in in_scope
        if r.payout_status == PayoutStatus.pending
    )
    succeeded_count = sum(
        1 for r in rows if r.status == PaymentTransactionStatus.succeeded
    )
    refunded_count = sum(1 for r in rows if r.status in (
        PaymentTransactionStatus.refunded,
        PaymentTransactionStatus.partially_refunded,
    ))
    partially_refunded_count = sum(
        1 for r in rows
        if r.status == PaymentTransactionStatus.partially_refunded
    )
    return CreatorPaymentSummary(
        total_gross_amount_cents=gross,
        total_platform_fee_cents=platform_fee,
        total_creator_net_amount_cents=creator_net,
        pending_payout_cents=pending_payout,
        total_refunded_amount_cents=refunded,
        total_net_retained_amount_cents=gross - refunded,
        succeeded_count=succeeded_count,
        refunded_count=refunded_count,
        partially_refunded_count=partially_refunded_count,
        disputed_count=sum(1 for r in rows if r.status == PaymentTransactionStatus.disputed),
        pending_count=sum(1 for r in rows if r.status == PaymentTransactionStatus.pending),
    )



def _refund_eligibility(txn, viewer_is_admin: bool):
    """The refund gate's own answer, for a list row. See
    ``creator.refund_routes.refund_eligibility`` — one rule, used by
    the endpoint that enforces it and by the surface that offers it."""
    from app.creator.refund_routes import refund_eligibility

    return refund_eligibility(txn, actor_is_admin=viewer_is_admin)


def _refund_blocked_copy(txn, viewer_is_admin: bool) -> str | None:
    from app.creator.refund_routes import REFUND_BLOCKED_REASONS

    allowed, reason = _refund_eligibility(txn, viewer_is_admin)
    if allowed or reason is None:
        return None
    return REFUND_BLOCKED_REASONS.get(reason)


def resolve_discount_view(
    txn, plan_discounts: dict[str, dict],
) -> tuple[dict, str | None]:
    """The discount snapshot to display for one payment, and its scope.

    The transaction's own snapshot wins: a pay-in-full purchase's figures
    are about that charge. Falling back to the plan's is what gives an
    instalment row its code at all — but the figures there are the WHOLE
    commitment's, so the scope is returned alongside them and never left
    for a reader to assume. "Original A$306" beside a A$43.33 payment
    would be a different kind of wrong from showing nothing.

    Module-level rather than a closure so it can be tested directly. The
    rule it encodes is the whole of §17's change, and a closure would
    have made it reachable only through the full creator endpoint.

    Returns ``({}, None)`` when no code was involved — which is every
    transaction predating discount codes.
    """
    own = getattr(txn, "discount_snapshot_json", None) or {}
    if own:
        return own, "purchase"
    plan_id = getattr(txn, "purchase_plan_id", None)
    if plan_id:
        plan_snap = plan_discounts.get(plan_id)
        if plan_snap:
            return plan_snap, "payment_plan"
    return {}, None


def _payout_model_value(txn) -> str:
    """``payout_model`` as a plain string, enum or not.

    The column is a plain ``String`` on the model but arrives as an enum
    member from some construction paths, so both are normalised here
    rather than at each call site.
    """
    raw = txn.payout_model
    return raw.value if hasattr(raw, "value") else (raw or "manual")


def _connect_detail(txn) -> "TransactionConnectDetail | None":
    """The Connect economics of a sale, or ``None`` for a manual one.

    Built from ``connect_earnings.to_row`` rather than from the columns
    directly, so this surface inherits that module's rules whole: the
    creator amount is the transferred amount (Stripe's fee comes out of
    ``net_creator_amount_cents`` too), an unmeasured processing fee stays
    ``None`` rather than becoming zero, and an outstanding recovery is
    folded into "Needs attention" instead of being shown as a debt.
    """
    from dataclasses import asdict

    from app.models.payment import PayoutModel
    from app.services import connect_earnings

    if _payout_model_value(txn) != PayoutModel.connect.value:
        return None

    row = asdict(connect_earnings.to_row(txn))
    return TransactionConnectDetail(
        **{k: v for k, v in row.items() if k in TransactionConnectDetail.model_fields}
    )


@router.get("/payments", response_model=list[CreatorPaymentTransactionOut])
def list_creator_payments(
    space_slug: str | None = None,
    current_user: User = Depends(get_creator_user),
    db: Session = Depends(get_db),
) -> list[CreatorPaymentTransactionOut]:
    """Actual payments received by this creator, optionally scoped to
    a single Collective by ``space_slug``.

    Space scoping (per Creator Studio Payments received requirements):

    * When ``space_slug`` is provided:
      - resolve the Space by slug; unknown → 404;
      - **normal creator**: require ``Space.creator_id == current_user.id``;
        cross-Collective attempts return 404 (existence not leaked);
      - **platform admin** (``role == 'admin'``): may resolve any Space
        and see transactions for that Space regardless of the
        ``PaymentTransaction.creator_user_id`` snapshot;
      - query filters ``PaymentTransaction.space_id == space.id``.
    * When ``space_slug`` is omitted, preserves the historical
      creator-wide behaviour (``creator_user_id == current_user.id``)
      for backward compatibility with any legacy caller.

    Excluded from this ledger:
      * ``creator_subscription_payment`` — belongs on Billing.
      * ``payment_provider = 'manual'`` — Access-only audit anchors
        written by ``POST /commerce/manual-grant`` and by legacy
        bank-transfer / cash records. Grant Access is an access
        operation, not a payments workflow, so these must not
        surface as "money received". The rows stay in the DB for
        fulfilment idempotency + cancel-and-revoke traceability;
        they're just filtered here. Historical local test records
        (bank_transfer / cash) are covered by the same filter.
    """
    from app.models.payment import PaymentProvider as _PP

    scope_filter = _resolve_space_scope_or_creator_wide(
        space_slug=space_slug, current_user=current_user, db=db,
    )

    rows = (
        db.query(PaymentTransaction)
        .filter(
            scope_filter,
            PaymentTransaction.transaction_type
            != PaymentTransactionType.creator_subscription_payment,
            PaymentTransaction.payment_provider == _PP.stripe,
        )
        .order_by(PaymentTransaction.created_at.desc())
        .all()
    )

    # Batch-load related snapshots. Two-pass — collect ids first,
    # then a single SELECT per kind — so a page of hundreds of rows
    # stays at a bounded number of extra queries total.
    payer_ids = {r.payer_user_id for r in rows if r.payer_user_id}
    space_ids = {r.space_id for r in rows if r.space_id}
    option_ids = {r.payment_option_id for r in rows if r.payment_option_id}

    users: dict[str, User] = (
        {u.id: u for u in db.query(User).filter(User.id.in_(payer_ids)).all()}
        if payer_ids else {}
    )
    spaces: dict[str, Space] = (
        {s.id: s for s in db.query(Space).filter(Space.id.in_(space_ids)).all()}
        if space_ids else {}
    )
    options: dict[str, PaymentOption] = (
        {o.id: o for o in db.query(PaymentOption).filter(PaymentOption.id.in_(option_ids)).all()}
        if option_ids else {}
    )

    # Grant-state derivation. Universe per transaction = every
    # AccessPass linked by ``payment_transaction_id`` PLUS every
    # PathwayEntitlement reachable via those passes'
    # ``pathway_entitlement_id`` PLUS every OfferingEntitlement linked
    # by ``payment_transaction_id`` (Phase C/D, added below). Same
    # universe ``revoke_purchase`` touches for the first two, so counts
    # match by construction. A row is
    # "admin-revoked" iff ``revoked_by_user_id IS NOT NULL`` — this
    # distinguishes administrative revoke from natural pass expiry.
    from app.models.access_pass import AccessPass as _AccessPass
    from app.models.platform import PathwayEntitlement as _PathwayEnt

    txn_ids = [r.id for r in rows]
    # Per-txn accumulators: (total_grant_rows, admin_revoked_count,
    # earliest_admin_revoked_at)
    grant_totals: dict[str, int] = {}
    grant_revoked_counts: dict[str, int] = {}
    grant_revoked_at_by_txn: dict[str, datetime] = {}

    pass_rows: list[tuple[str, str, str | None, str | None, datetime | None]] = []
    if txn_ids:
        pass_rows = (
            db.query(
                _AccessPass.payment_transaction_id,
                _AccessPass.id,
                _AccessPass.pathway_entitlement_id,
                _AccessPass.revoked_by_user_id,
                _AccessPass.revoked_at,
            )
            .filter(_AccessPass.payment_transaction_id.in_(txn_ids))
            .all()
        )
    for txn_id, _pass_id, _ent_id, revoked_by, revoked_at in pass_rows:
        grant_totals[txn_id] = grant_totals.get(txn_id, 0) + 1
        if revoked_by is not None:
            grant_revoked_counts[txn_id] = grant_revoked_counts.get(txn_id, 0) + 1
            if revoked_at is not None:
                cur = grant_revoked_at_by_txn.get(txn_id)
                if cur is None or revoked_at < cur:
                    grant_revoked_at_by_txn[txn_id] = revoked_at

    ent_ids_by_txn: dict[str, set[str]] = {}
    for txn_id, _pass_id, ent_id, _rb, _ra in pass_rows:
        if ent_id:
            ent_ids_by_txn.setdefault(txn_id, set()).add(ent_id)
    all_ent_ids: set[str] = {e for s in ent_ids_by_txn.values() for e in s}
    ent_state: dict[str, tuple[str | None, datetime | None]] = {}
    if all_ent_ids:
        for eid, rb, ra in (
            db.query(
                _PathwayEnt.id,
                _PathwayEnt.revoked_by_user_id,
                _PathwayEnt.revoked_at,
            )
            .filter(_PathwayEnt.id.in_(all_ent_ids))
            .all()
        ):
            ent_state[eid] = (rb, ra)
    for txn_id, ent_ids in ent_ids_by_txn.items():
        for eid in ent_ids:
            rb, ra = ent_state.get(eid, (None, None))
            grant_totals[txn_id] = grant_totals.get(txn_id, 0) + 1
            if rb is not None:
                grant_revoked_counts[txn_id] = grant_revoked_counts.get(txn_id, 0) + 1
                if ra is not None:
                    cur = grant_revoked_at_by_txn.get(txn_id)
                    if cur is None or ra < cur:
                        grant_revoked_at_by_txn[txn_id] = ra

    # Offerings Phase C/D. An Offering purchase produces neither an
    # AccessPass nor a PathwayEntitlement, so without this the row read
    # ``no_grant_records`` — which in this list means "payment taken,
    # nothing granted", the signal an operator investigates. A sale
    # that worked perfectly must not look like that.
    #
    # Joined on ``payment_transaction_id``, the same key the two loops
    # above use, so the counts compose rather than being a parallel
    # tally. ``revoked_at IS NOT NULL`` is the revoked test here:
    # ``OfferingEntitlement`` has no ``revoked_by_user_id`` column,
    # because revoking one is always an explicit administrative act —
    # there is no natural expiry for it to be distinguished from.
    from app.models.offering import Offering as _Offering
    from app.models.offering import OfferingEntitlement as _OfferingEnt

    offering_by_txn: dict[str, tuple[str, str, str]] = {}
    if txn_ids:
        for (
            ot_txn_id, _oe_id, oe_revoked_at, o_id, o_title, o_slug,
        ) in (
            db.query(
                _OfferingEnt.payment_transaction_id,
                _OfferingEnt.id,
                _OfferingEnt.revoked_at,
                _Offering.id,
                _Offering.title,
                _Offering.slug,
            )
            .join(_Offering, _Offering.id == _OfferingEnt.offering_id)
            .filter(_OfferingEnt.payment_transaction_id.in_(txn_ids))
            .all()
        ):
            grant_totals[ot_txn_id] = grant_totals.get(ot_txn_id, 0) + 1
            if oe_revoked_at is not None:
                grant_revoked_counts[ot_txn_id] = (
                    grant_revoked_counts.get(ot_txn_id, 0) + 1
                )
                cur = grant_revoked_at_by_txn.get(ot_txn_id)
                if cur is None or oe_revoked_at < cur:
                    grant_revoked_at_by_txn[ot_txn_id] = oe_revoked_at
            # What was bought, for the row's own label. One Offering per
            # transaction today — the provisioned option carries exactly
            # one Offering grant — so the last write wins harmlessly.
            offering_by_txn[ot_txn_id] = (o_id, o_title, o_slug)

    def _grant_state_for(txn_id: str) -> str:
        total = grant_totals.get(txn_id, 0)
        if total == 0:
            return "no_grant_records"
        revoked = grant_revoked_counts.get(txn_id, 0)
        if revoked == 0:
            return "intact"
        if revoked == total:
            return "fully_revoked"
        return "partially_revoked"

    # The refund gate distinguishes an admin from a creator-owner for
    # the post-payout cases, so the row's answer has to know which this
    # viewer is — the same distinction ``_can_creator_act_on_space``
    # and the refund endpoint already make.
    viewer_is_admin = getattr(current_user, "role", None) == "admin"

    # Stage 3E.2 — future places each payment is holding, for the
    # refund dialog's guidance. One grouped query for the page rather
    # than one per row, and counted from the bookings themselves: a
    # transaction's type says nothing about whether a Gathering it
    # funded is still to come.
    from app.models.platform import BookingStatus as _BkStatus, Event as _Ev
    from app.models.platform import EventBooking as _Bk

    _txn_ids = [r.id for r in rows]
    future_bookings_by_txn: dict[str, int] = {}
    if _txn_ids:
        _now = datetime.utcnow()
        for _txn_id, _count in (
            db.query(_Bk.payment_transaction_id, func.count(_Bk.id))
            .join(_Ev, _Ev.id == _Bk.event_id)
            .filter(
                _Bk.payment_transaction_id.in_(_txn_ids),
                _Bk.status == _BkStatus.confirmed,
                _Ev.starts_at > _now,
            )
            .group_by(_Bk.payment_transaction_id)
            .all()
        ):
            future_bookings_by_txn[_txn_id] = int(_count)

    # Stage 4 — a discounted PLAN keeps its snapshot on the plan, not on
    # each instalment transaction. Without this, a creator looking at
    # instalment one of a half-price plan sees a A$43.33 payment and no
    # sign that a code was involved — the amount is right, but the page
    # cannot explain it. §17's "smallest change needed to avoid
    # misleading financial information".
    #
    # One grouped query for the page, like the bookings above.
    _plan_ids = {r.purchase_plan_id for r in rows if r.purchase_plan_id}
    plan_discounts: dict[str, dict] = {}
    if _plan_ids:
        from app.models.purchase_plan import PurchasePlan as _PP

        for _pid, _snap in (
            db.query(_PP.id, _PP.discount_snapshot_json)
            .filter(_PP.id.in_(_plan_ids), _PP.discount_snapshot_json.isnot(None))
            .all()
        ):
            if _snap:
                plan_discounts[_pid] = _snap

    out: list[CreatorPaymentTransactionOut] = []
    for r in rows:
        payer = users.get(r.payer_user_id) if r.payer_user_id else None
        space = spaces.get(r.space_id) if r.space_id else None
        option = options.get(r.payment_option_id) if r.payment_option_id else None
        _dv, _dv_scope = resolve_discount_view(r, plan_discounts)
        provider = (
            r.payment_provider.value
            if hasattr(r.payment_provider, "value")
            else str(r.payment_provider) if r.payment_provider else None
        )
        out.append(CreatorPaymentTransactionOut(
            id=r.id,
            transaction_type=(
                r.transaction_type.value
                if hasattr(r.transaction_type, "value")
                else str(r.transaction_type)
            ),
            status=(
                r.status.value if hasattr(r.status, "value") else str(r.status)
            ),
            payment_provider=provider,
            payer_user_id=r.payer_user_id,
            payer_name=(payer.name if payer else None),
            payer_email=(payer.email if payer else None),
            space_id=r.space_id,
            space_name=(space.name if space else None),
            pathway_id=r.pathway_id,
            payment_option_id=r.payment_option_id,
            payment_option_name=(option.name if option else None),
            payment_option_schedule_id=r.payment_option_schedule_id,
            offering_id=offering_by_txn.get(r.id, (None, None, None))[0],
            offering_title=offering_by_txn.get(r.id, (None, None, None))[1],
            offering_slug=offering_by_txn.get(r.id, (None, None, None))[2],
            currency=r.currency,
            gross_amount_cents=r.gross_amount_cents,
            platform_fee_basis_points=r.platform_fee_basis_points,
            platform_fee_cents=r.platform_fee_cents,
            net_creator_amount_cents=r.net_creator_amount_cents,
            payout_model=_payout_model_value(r),
            connect=_connect_detail(r),
            can_refund=_refund_eligibility(r, viewer_is_admin)[0],
            refund_blocked_reason=_refund_blocked_copy(r, viewer_is_admin),
            future_gathering_booking_count=future_bookings_by_txn.get(r.id, 0),
            # FIP4C — plan context. NULL on pay-in-full rows.
            purchase_plan_id=r.purchase_plan_id,
            installment_number=r.installment_number,
            grant_state=_grant_state_for(r.id),
            grant_revoked_at=grant_revoked_at_by_txn.get(r.id),
            refunded_amount_cents=r.refunded_amount_cents or 0,
            last_refunded_at=r.last_refunded_at,
            # Snapshot, not the live code. ``.get`` throughout because a
            # historical row has no snapshot at all and an older one may
            # predate a field.
            discount_code=_dv.get("code"),
            discount_original_amount_cents=_dv.get("original_amount_cents"),
            discount_amount_cents=_dv.get("discount_amount_cents"),
            discount_type=_dv.get("discount_type"),
            discount_percent_bps=_dv.get("percent_bps"),
            discount_applies_to=_dv_scope,
            refunded_platform_fee_cents=r.refunded_platform_fee_cents or 0,
            refunded_creator_amount_cents=r.refunded_creator_amount_cents or 0,
            payout_status=(
                r.payout_status.value
                if hasattr(r.payout_status, "value") else str(r.payout_status)
            ),
            notes=r.notes,
            created_at=r.created_at,
            updated_at=r.updated_at,
        ))
    return out


# ---------------------------------------------------------------------------
# FIP4C — Creator visibility of finite payment plans
# ---------------------------------------------------------------------------


def _resolve_managed_space_ids(current_user: User, db: Session) -> set[str]:
    """Set-union rule used by Creator Studio surfaces that ARE
    intentionally shared with moderators (community management,
    content authoring, member management). Owned Spaces ∪ Spaces
    where the caller has an active creator/moderator SpaceMembership.
    Archived Spaces are still included: a historical record on an
    archived Collective is legitimate.

    Financial / billing surfaces MUST NOT use this helper — see
    :func:`_resolve_owned_space_ids` and the permissions matrix
    (``docs/permissions-matrix.md``): moderators "do not inherit
    billing privileges".
    """
    owned_ids: set[str] = {
        row[0]
        for row in db.query(Space.id).filter(Space.creator_id == current_user.id).all()
    }
    member_ids: set[str] = {
        row[0]
        for row in db.query(SpaceMembership.space_id)
        .filter(
            SpaceMembership.user_id == current_user.id,
            SpaceMembership.role.in_(["creator", "moderator"]),
            SpaceMembership.status == "active",
        )
        .all()
    }
    return owned_ids | member_ids


def _resolve_space_by_slug_or_404(
    space_slug: str, current_user: User, db: Session,
) -> Space:
    """Look up a Space by ``slug``, enforce owner-or-admin authorization,
    and return the Space row. On any failure, raise 404 (do NOT 403 —
    existence must not be leaked to a caller who lacks access).

    * Space not found → 404.
    * Space found AND caller is admin → return.
    * Space found AND ``Space.creator_id == current_user.id`` → return.
    * Space found AND caller is a normal creator on a different
      creator's Space → 404 (not 403).

    Used by every Creator Studio financial endpoint that accepts a
    ``space_slug`` scoping query parameter. Uniform authz + response
    semantics across those endpoints.
    """
    space = db.query(Space).filter(Space.slug == space_slug).first()
    if space is None:
        raise HTTPException(status_code=404, detail="Space not found.")
    if current_user.role == "admin":
        return space
    if space.creator_id == current_user.id:
        return space
    # Cross-Collective attempt by a non-admin — 404, existence not leaked.
    raise HTTPException(status_code=404, detail="Space not found.")


def _resolve_space_scope_or_creator_wide(
    *, space_slug: str | None, current_user: User, db: Session,
):
    """Return the SQLAlchemy filter to use as the scope predicate on
    ``PaymentTransaction`` for the Creator Studio Payments/Payment-Plans
    endpoints.

    * When ``space_slug`` is provided, resolve+authorize the Space
      (see :func:`_resolve_space_by_slug_or_404`) and return
      ``PaymentTransaction.space_id == space.id``. For admin viewers
      of a Space owned by another creator, this MUST NOT retain the
      historical ``creator_user_id == current_user.id`` predicate —
      that would incorrectly exclude the actual creator's rows on the
      admin viewer's page.
    * When ``space_slug`` is omitted, preserve historical creator-wide
      behaviour: ``creator_user_id == current_user.id``. Keeps legacy
      API consumers unchanged while the Creator Studio pages always
      pass a slug.
    """
    if space_slug is not None:
        space = _resolve_space_by_slug_or_404(space_slug, current_user, db)
        return PaymentTransaction.space_id == space.id
    return PaymentTransaction.creator_user_id == current_user.id


def _resolve_owned_space_ids(current_user: User, db: Session) -> set[str]:
    """FIP4C — owner-only scope for Creator Studio financial surfaces.

    Returns the set of Space ids where the caller is the
    authoritative Collective owner (``Space.creator_id == user.id``).
    Deliberately EXCLUDES moderators: per
    ``docs/permissions-matrix.md`` moderators help manage the
    collective (moderating content, welcoming members) but "do not
    own the collective and do not inherit billing privileges".

    Every financial-visibility endpoint in Creator Studio should
    resolve its authorised scope through this helper so:

      * a user who owns Collective A and moderates Collective B
        sees Payment Plans / attention counts for A only;
      * a moderator with no ownership sees nothing;
      * the existing ``creator_user_id``-scoped Payments received
        pattern (see :func:`list_creator_payments`) and this helper
        express the same product rule two different ways — one on
        the ``PaymentTransaction`` row's creator column, one on the
        ``Space.creator_id`` column.

    Non-financial creator surfaces (community, offerings, member
    management) continue to use :func:`_resolve_managed_space_ids`;
    those endpoints are intentionally shared with moderators and are
    unchanged.
    """
    return {
        row[0]
        for row in db.query(Space.id).filter(Space.creator_id == current_user.id).all()
    }


@router.get(
    "/payment-plans/attention-count",
    response_model=CreatorPaymentPlansAttentionCount,
)
def get_creator_payment_plans_attention_count(
    current_user: User = Depends(get_creator_user),
    db: Session = Depends(get_db),
) -> CreatorPaymentPlansAttentionCount:
    """FIP4C — small aggregate for the Creator Studio sidebar badge.

    Scope: PurchasePlans in Collectives the caller **owns** (i.e.
    ``Space.creator_id == user.id``). Moderators are deliberately
    excluded per the permissions matrix — Payment Plans is a
    financial-visibility surface, and moderators "do not inherit
    billing privileges". A user who owns Collective A and
    moderates Collective B receives counts for A only.

    Returns just the ``payment_problem`` + ``suspended`` counts
    (the two attention-worthy states — the FIP4B1 recovery banner
    surfaces exactly these to members) so the sidebar can render
    a numeric badge without pulling any plan bodies. Never leaks
    counts across unauthorised Collectives; a caller with zero
    owned Spaces receives ``0`` for every count.
    """
    from app.models.purchase_plan import PurchasePlan, PurchasePlanStatus

    managed = _resolve_owned_space_ids(current_user, db)
    if not managed:
        return CreatorPaymentPlansAttentionCount(
            count=0, payment_problem_count=0, suspended_count=0,
        )

    rows = (
        db.query(PurchasePlan.status, func.count(PurchasePlan.id))
        .filter(
            PurchasePlan.space_id.in_(managed),
            PurchasePlan.status.in_((
                PurchasePlanStatus.payment_problem,
                PurchasePlanStatus.suspended,
            )),
        )
        .group_by(PurchasePlan.status)
        .all()
    )
    pp = 0
    sp = 0
    for status_val, count in rows:
        val = status_val.value if hasattr(status_val, "value") else str(status_val)
        if val == "payment_problem":
            pp = int(count)
        elif val == "suspended":
            sp = int(count)
    return CreatorPaymentPlansAttentionCount(
        count=pp + sp,
        payment_problem_count=pp,
        suspended_count=sp,
    )


@router.get("/payment-plans", response_model=list[CreatorPurchasePlanSummary])
def list_creator_payment_plans(
    status: list[str] | None = Query(default=None),
    payment_option_id: str | None = Query(default=None),
    member_search: str | None = Query(default=None),
    space_slug: str | None = None,
    current_user: User = Depends(get_creator_user),
    db: Session = Depends(get_db),
) -> list[CreatorPurchasePlanSummary]:
    """FIP4C — list the finite PurchasePlans the caller can see.

    Ownership: only plans belonging to Collectives the caller
    **owns** (i.e. ``Space.creator_id == user.id``). Moderators
    are deliberately excluded — per the permissions matrix
    (``docs/permissions-matrix.md``) moderators help manage the
    collective (moderation, community, content) but "do not
    inherit billing privileges". A user who owns Collective A and
    moderates Collective B sees plans for A only.

    Cross-Collective enumeration is impossible — a caller who
    passes ``payment_option_id`` for an option in a space they
    don't own still receives an empty list (the space-id filter
    runs BEFORE the option filter).

    Filters (spec §9 — lightweight):
      * ``status`` — repeated query param, e.g.
        ``?status=active&status=payment_problem``. If omitted, the
        default view hides transient (``pending_setup``) and
        terminal (``failed``, ``cancelled``) states so creators
        aren't drowned by first-payment-failure noise. All statuses
        remain reachable by explicit filter.
      * ``payment_option_id`` — narrow to one option.
      * ``member_search`` — case-insensitive contains match on the
        member's email or display name.

    Contractual accounting (spec §5):
      * ``total_amount_cents`` — from
        ``PurchasePlan.total_expected_cents`` (snapshotted at plan
        creation from ``installment_amount_cents * installments_expected``).
      * ``paid_amount_cents`` — SUM of ``gross_amount_cents`` from
        this plan's succeeded PaymentTransaction rows. Matches the
        FIP4A rule that ``gross_amount_cents`` is the CONTRACTUAL
        instalment amount even when Stripe customer-balance credit
        contributed to settlement.
      * ``remaining_amount_cents`` = ``total`` − ``paid``.
      * The UI labels this as "Paid to date", never "Cash received"
        — the contractual-vs-cash distinction is called out in the
        FIP4B1 accounting notes and remains truthful without
        expanding scope into a full cash-settlement model.

    No provider identifiers are ever included in the response —
    ``provider_customer_id``, ``provider_subscription_id``,
    ``provider_subscription_schedule_id``,
    ``provider_payment_method_id``, ``last_failed_invoice_id``, and
    every Stripe id are all deliberately behind the schema boundary.
    """
    from app.models.purchase_plan import PurchasePlan, PurchasePlanStatus

    # Space scoping — mirrors payments endpoints:
    # * ``space_slug`` provided → resolve+authorize the Space (admin
    #   any Space; normal creator must own it; cross-Collective 404),
    #   scope query to that Space.
    # * omitted → historical owner-only-across-all-owned-Spaces
    #   behaviour via ``_resolve_owned_space_ids``.
    space_id_predicate = None
    if space_slug is not None:
        space = _resolve_space_by_slug_or_404(space_slug, current_user, db)
        space_id_predicate = PurchasePlan.space_id == space.id
    else:
        managed_space_ids = _resolve_owned_space_ids(current_user, db)
        if not managed_space_ids:
            return []
        space_id_predicate = PurchasePlan.space_id.in_(managed_space_ids)

    # ── Status filter. Default hides pending_setup / failed /
    # ── cancelled — legitimate but rarely useful in the plan-level
    # ── view — while leaving them reachable via explicit filter.
    ALL_STATUSES = {s.value for s in PurchasePlanStatus}
    if status:
        # Silently drop unknown status strings rather than 400 — the
        # frontend controls the pill set and an unknown value is a
        # stale-page symptom, not a caller error.
        requested = {s for s in status if s in ALL_STATUSES}
        if not requested:
            return []
    else:
        requested = ALL_STATUSES - {"pending_setup", "failed", "cancelled"}

    q = (
        db.query(PurchasePlan)
        .filter(
            space_id_predicate,
            PurchasePlan.status.in_([PurchasePlanStatus(s) for s in requested]),
        )
    )
    if payment_option_id:
        q = q.filter(PurchasePlan.payment_option_id == payment_option_id)

    # Order: payment-troubled plans first (payment_problem / suspended
    # are the creator's actionable subset), then active, then the
    # rest — with newest-first within each bucket via created_at.
    _STATUS_RANK = {
        "suspended": 0,
        "payment_problem": 1,
        "active": 2,
        "completed": 3,
        "pending_setup": 4,
        "failed": 5,
        "cancelled": 6,
    }
    plans = q.all()
    plans.sort(key=lambda p: (
        _STATUS_RANK.get(p.status.value, 99),
        -(p.created_at.timestamp() if p.created_at else 0),
    ))

    if not plans:
        return []

    # Batch-load member / space / option snapshots — three extra
    # SELECTs regardless of page size. Same shape as list_creator_payments.
    member_id_set = {p.member_user_id for p in plans}
    space_id_set = {p.space_id for p in plans}
    option_id_set = {p.payment_option_id for p in plans}

    users: dict[str, User] = {
        u.id: u for u in db.query(User).filter(User.id.in_(member_id_set)).all()
    }
    spaces: dict[str, Space] = {
        s.id: s for s in db.query(Space).filter(Space.id.in_(space_id_set)).all()
    }
    options: dict[str, PaymentOption] = {
        o.id: o for o in db.query(PaymentOption).filter(PaymentOption.id.in_(option_id_set)).all()
    }

    # Paid-to-date per plan — one grouped query rather than N per plan.
    from app.models.payment import PaymentTransaction as _PT, PaymentTransactionStatus as _PTS
    plan_ids = [p.id for p in plans]
    paid_rows = (
        db.query(_PT.purchase_plan_id, func.coalesce(func.sum(_PT.gross_amount_cents), 0))
        .filter(
            _PT.purchase_plan_id.in_(plan_ids),
            _PT.status == _PTS.succeeded,
        )
        .group_by(_PT.purchase_plan_id)
        .all()
    )
    paid_by_plan: dict[str, int] = {row[0]: int(row[1]) for row in paid_rows}

    # Optional member_search — post-filter, after the batch-load, so
    # the sort order + member counts stay simple. Contains-match on
    # the joined User's name OR email, case-insensitive.
    if member_search:
        needle = member_search.strip().lower()
        if needle:
            def _match(plan: PurchasePlan) -> bool:
                u = users.get(plan.member_user_id)
                if u is None:
                    return False
                hay_name = (u.name or "").lower()
                hay_email = (u.email or "").lower()
                return needle in hay_name or needle in hay_email
            plans = [p for p in plans if _match(p)]

    out: list[CreatorPurchasePlanSummary] = []
    for p in plans:
        u = users.get(p.member_user_id)
        sp = spaces.get(p.space_id)
        opt = options.get(p.payment_option_id)
        paid = paid_by_plan.get(p.id, 0)
        total = int(p.total_expected_cents)
        remaining = max(total - paid, 0)
        out.append(CreatorPurchasePlanSummary(
            id=p.id,
            status=p.status.value,
            member_user_id=p.member_user_id,
            member_name=(u.name if u else None),
            member_email=(u.email if u else None),
            space_id=p.space_id,
            space_name=(sp.name if sp else None),
            payment_option_id=p.payment_option_id,
            payment_option_name=(opt.name if opt else None),
            payment_option_schedule_id=p.payment_option_schedule_id,
            installments_paid=p.installments_paid,
            installments_expected=p.installments_expected,
            currency=p.currency,
            total_amount_cents=total,
            paid_amount_cents=paid,
            remaining_amount_cents=remaining,
            created_at=p.created_at,
            activated_at=p.activated_at,
            payment_problem_started_at=p.payment_problem_started_at,
            grace_expires_at=p.grace_expires_at,
            suspended_at=p.suspended_at,
            reinstated_at=p.reinstated_at,
            completed_at=p.completed_at,
            cancelled_at=p.cancelled_at,
        ))
    return out


# ---------------------------------------------------------------------------
# Payment Options — CRUD per pathway
# ---------------------------------------------------------------------------

def _get_payment_option(option_id: str, pathway: Pathway, db: Session) -> PaymentOption:
    opt = (
        db.query(PaymentOption)
        .filter(PaymentOption.id == option_id, PaymentOption.pathway_id == pathway.id)
        .first()
    )
    if not opt:
        raise HTTPException(status_code=404, detail="Payment option not found.")
    return opt


def _option_to_dict(opt: PaymentOption) -> dict:
    return {
        "id": opt.id,
        "space_id": opt.space_id,
        "pathway_id": opt.pathway_id,
        # Polymorphic attachment introduced in migration 105. Frontend
        # reads these to distinguish pathway-attached vs series-attached
        # options; the pathway-scoped authoring UI just checks
        # ``attaches_to_kind == 'pathway'`` and hides the switch.
        "attaches_to_kind": opt.attaches_to_kind,
        "attaches_to_id": opt.attaches_to_id,
        "grants_pathway_id": opt.grants_pathway_id,
        # Without this the response schema's default (False) filled in
        # and Creator Studio could never show a nomination that was
        # actually stored — the checkbox unticked itself on reload.
        "is_joining_option": bool(opt.is_joining_option),
        "name": opt.name,
        "description": opt.description,
        "payment_type": opt.payment_type.value if hasattr(opt.payment_type, "value") else str(opt.payment_type),
        "status": opt.status.value if hasattr(opt.status, "value") else str(opt.status),
        "term_start_date": opt.term_start_date,
        "term_end_date": opt.term_end_date,
        "sessions_per_week": opt.sessions_per_week,
        "total_sessions": opt.total_sessions,
        "price_per_session_cents": opt.price_per_session_cents,
        "calculated_total_cents": opt.calculated_total_cents,
        "override_total_cents": opt.override_total_cents,
        "effective_price_cents": opt.effective_price_cents,
        "currency": opt.currency,
        "buyer_note": opt.buyer_note,
        "internal_note": opt.internal_note,
        "position": opt.position,
        "created_at": opt.created_at,
        "updated_at": opt.updated_at,
    }


@router.get(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-options",
    response_model=list[PaymentOptionResponse],
)
def list_payment_options(
    slug: str,
    pathway_slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    opts = (
        db.query(PaymentOption)
        .filter(PaymentOption.pathway_id == pathway.id)
        .order_by(PaymentOption.position, PaymentOption.created_at)
        .all()
    )
    return [_option_to_dict(o) for o in opts]


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-options",
    response_model=PaymentOptionResponse,
    status_code=201,
)
def create_payment_option(
    slug: str,
    pathway_slug: str,
    body: PaymentOptionCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)

    # Validate grants_pathway_id if supplied
    if body.grants_pathway_id:
        gp = db.query(Pathway).filter(Pathway.id == body.grants_pathway_id, Pathway.space_id == space.id).first()
        if not gp:
            raise HTTPException(status_code=400, detail="grants_pathway_id references a pathway not found in this space.")

    max_pos = (
        db.query(PaymentOption.position)
        .filter(PaymentOption.pathway_id == pathway.id)
        .order_by(PaymentOption.position.desc())
        .first()
    )
    position = (max_pos[0] + 1) if max_pos else 0

    # Auto-compute calculated_total_cents if not explicitly provided
    calculated_total = body.calculated_total_cents
    if calculated_total is None and body.total_sessions and body.price_per_session_cents:
        calculated_total = body.total_sessions * body.price_per_session_cents

    now = datetime.utcnow()
    opt = PaymentOption(
        id=str(uuid4()),
        space_id=space.id,
        pathway_id=pathway.id,
        # Every option carries an explicit polymorphic attachment
        # since migration 105. This creator surface only ever
        # attaches to a Pathway; series-attached options are
        # authored on a future surface.
        attaches_to_kind="pathway",
        attaches_to_id=pathway.id,
        grants_pathway_id=body.grants_pathway_id,
        name=body.name.strip(),
        description=body.description,
        payment_type=body.payment_type,
        status=body.status,
        term_start_date=body.term_start_date,
        term_end_date=body.term_end_date,
        sessions_per_week=body.sessions_per_week,
        total_sessions=body.total_sessions,
        price_per_session_cents=body.price_per_session_cents,
        calculated_total_cents=calculated_total,
        override_total_cents=body.override_total_cents,
        currency=body.currency.upper(),
        buyer_note=body.buyer_note,
        internal_note=body.internal_note,
        position=position,
        created_at=now,
        updated_at=now,
    )
    db.add(opt)
    db.commit()
    db.refresh(opt)
    return _option_to_dict(opt)


@router.patch(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-options/{option_id}",
    response_model=PaymentOptionResponse,
)
def update_payment_option(
    slug: str,
    pathway_slug: str,
    option_id: str,
    body: PaymentOptionUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    opt = _get_payment_option(option_id, pathway, db)

    updates = body.model_dump(exclude_unset=True)
    for field, val in updates.items():
        if field == "name" and val is not None:
            setattr(opt, field, val.strip())
        elif field == "currency" and val is not None:
            opt.currency = val.upper()
        elif field == "grants_pathway_id":
            if val:
                gp = db.query(Pathway).filter(Pathway.id == val, Pathway.space_id == space.id).first()
                if not gp:
                    raise HTTPException(status_code=400, detail="grants_pathway_id not found in this space.")
            opt.grants_pathway_id = val
        else:
            setattr(opt, field, val)

    # Recompute calculated_total_cents when session breakdown fields change
    # Only auto-compute if caller didn't explicitly send calculated_total_cents
    if "calculated_total_cents" not in updates:
        total_sess = opt.total_sessions
        price_sess = opt.price_per_session_cents
        if total_sess is not None and price_sess is not None:
            opt.calculated_total_cents = total_sess * price_sess

    opt.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(opt)
    return _option_to_dict(opt)


@router.delete(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-options/{option_id}",
    status_code=204,
)
def archive_payment_option(
    slug: str,
    pathway_slug: str,
    option_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Soft-delete: set status to archived. Content and IDs are preserved."""
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    opt = _get_payment_option(option_id, pathway, db)
    opt.status = "archived"
    opt.updated_at = datetime.utcnow()
    db.commit()


# ---------------------------------------------------------------------------
# Payment option schedules
# ---------------------------------------------------------------------------

def _get_payment_option_schedule(
    schedule_id: str,
    option: PaymentOption,
    db: Session,
) -> PaymentOptionSchedule:
    sched = (
        db.query(PaymentOptionSchedule)
        .filter(
            PaymentOptionSchedule.id == schedule_id,
            PaymentOptionSchedule.payment_option_id == option.id,
        )
        .first()
    )
    if not sched:
        raise HTTPException(status_code=404, detail="Payment schedule not found.")
    return sched


def _schedule_to_dict(s: PaymentOptionSchedule, option=None) -> dict:
    """Serialise a schedule for the Creator API.

    ``option`` — the parent PaymentOption. When the caller has it in
    scope (e.g. the Commerce Payment Options list serialiser),
    passing it saves a lookup. When omitted we fall back to the
    schedule's own SQLAlchemy session to re-fetch it — recurring
    plan checkoutability depends on the option's grant bundle, so a
    NULL option would fail-closed and the UI would show
    ``is_member_checkoutable=False`` even after the platform gate
    is enabled. Best-effort lookup keeps every schedule endpoint
    truthful without forcing every caller to remember to pass it.
    """
    from app.spaces.routes import _schedule_is_member_checkoutable
    if option is None:
        from sqlalchemy.orm.session import object_session
        db = object_session(s)
        if db is not None:
            option = (
                db.query(PaymentOption)
                .filter(PaymentOption.id == s.payment_option_id)
                .first()
            )
    return {
        "id": s.id,
        "payment_option_id": s.payment_option_id,
        "name": s.name,
        "description": s.description,
        "schedule_type": s.schedule_type,
        "status": s.status,
        "total_amount_cents": s.total_amount_cents,
        "upfront_amount_cents": s.upfront_amount_cents,
        "installment_amount_cents": s.installment_amount_cents,
        "installment_count": s.installment_count,
        "interval": s.interval,
        "stripe_interval": s.stripe_interval,
        "stripe_interval_count": s.stripe_interval_count,
        "currency": s.currency,
        "buyer_note": s.buyer_note,
        "internal_note": s.internal_note,
        "position": s.position,
        # FIP4C — see PaymentOptionScheduleResponse docstring.
        "is_member_checkoutable": _schedule_is_member_checkoutable(s, option),
        "created_at": s.created_at,
        "updated_at": s.updated_at,
    }


@router.get(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-options/{option_id}/schedules",
    response_model=list[PaymentOptionScheduleResponse],
)
def list_payment_option_schedules(
    slug: str,
    pathway_slug: str,
    option_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[dict]:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    _get_payment_option(option_id, pathway, db)  # validates ownership
    schedules = (
        db.query(PaymentOptionSchedule)
        .filter(PaymentOptionSchedule.payment_option_id == option_id)
        .order_by(PaymentOptionSchedule.position, PaymentOptionSchedule.created_at)
        .all()
    )
    return [_schedule_to_dict(s) for s in schedules]


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-options/{option_id}/schedules",
    response_model=PaymentOptionScheduleResponse,
    status_code=201,
)
def create_payment_option_schedule(
    slug: str,
    pathway_slug: str,
    option_id: str,
    body: PaymentOptionScheduleCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    _get_payment_option(option_id, pathway, db)  # validates ownership

    # F6 — unconditional: every schedule type, every status.
    reject_unsupported_upfront_amount(body.upfront_amount_cents)

    # FIP2 — derive Stripe cadence + total from Creator payload
    # (see services/schedule_validation.py::apply_recurring_derivations).
    apply_recurring_derivations(body)

    # FIP1 — validate finite payment plans on create when they are
    # being published. See _space_payment_options_routes for rationale.
    if body.status == "published":
        validate_recurring_installments_payload(body)

    max_pos = (
        db.query(PaymentOptionSchedule.position)
        .filter(PaymentOptionSchedule.payment_option_id == option_id)
        .order_by(PaymentOptionSchedule.position.desc())
        .first()
    )
    position = (max_pos[0] + 1) if max_pos else 0

    now = datetime.utcnow()
    sched = PaymentOptionSchedule(
        id=str(uuid4()),
        payment_option_id=option_id,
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
        currency=body.currency.upper(),
        buyer_note=body.buyer_note,
        internal_note=body.internal_note,
        position=position,
        created_at=now,
        updated_at=now,
    )
    db.add(sched)
    db.commit()
    db.refresh(sched)
    return _schedule_to_dict(sched)


@router.post(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-options/{option_id}/schedules/generate",
    response_model=list[PaymentOptionScheduleResponse],
    status_code=201,
)
def generate_payment_option_schedules(
    slug: str,
    pathway_slug: str,
    option_id: str,
    body: GenerateSchedulesRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> list[dict]:
    """
    Generate draft pay_in_full, weekly, and fortnightly schedules for this option.
    Skips any schedule_type that already exists (non-archived) for this option.
    """
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    opt = _get_payment_option(option_id, pathway, db)

    total = opt.effective_price_cents
    if not total or total <= 0:
        raise HTTPException(
            status_code=400,
            detail="Cannot generate schedules: payment option has no valid effective price.",
        )

    # Existing non-archived schedule types (avoid duplicating)
    existing_types = {
        r[0]
        for r in db.query(PaymentOptionSchedule.schedule_type)
        .filter(
            PaymentOptionSchedule.payment_option_id == option_id,
            PaymentOptionSchedule.status != "archived",
        )
        .all()
    }

    max_pos_row = (
        db.query(PaymentOptionSchedule.position)
        .filter(PaymentOptionSchedule.payment_option_id == option_id)
        .order_by(PaymentOptionSchedule.position.desc())
        .first()
    )
    next_pos = (max_pos_row[0] + 1) if max_pos_row else 0

    currency = opt.currency or "AUD"
    now = datetime.utcnow()
    created = []

    # --- Pay in full ---
    if "pay_in_full" not in existing_types:
        s = PaymentOptionSchedule(
            id=str(uuid4()),
            payment_option_id=option_id,
            name="Pay in full",
            schedule_type="pay_in_full",
            status="draft",
            total_amount_cents=total,
            currency=currency,
            position=next_pos,
            created_at=now,
            updated_at=now,
        )
        db.add(s)
        created.append(s)
        next_pos += 1

    # --- Weekly ---
    if "recurring_installments" not in existing_types and body.weekly_installment_count > 0:
        weekly_amount = round(total / body.weekly_installment_count)
        s = PaymentOptionSchedule(
            id=str(uuid4()),
            payment_option_id=option_id,
            name=f"Weekly — {body.weekly_installment_count} payments",
            schedule_type="recurring_installments",
            status="draft",
            total_amount_cents=total,
            installment_amount_cents=weekly_amount,
            installment_count=body.weekly_installment_count,
            interval="week",
            stripe_interval="week",
            stripe_interval_count=1,
            currency=currency,
            buyer_note=f"{body.weekly_installment_count} weekly payments of ${weekly_amount / 100:.0f} {currency}",
            position=next_pos,
            created_at=now,
            updated_at=now,
        )
        db.add(s)
        created.append(s)
        next_pos += 1

    # --- Fortnightly ---
    if "recurring_installments" not in existing_types and body.fortnightly_installment_count > 0:
        fort_amount = round(total / body.fortnightly_installment_count)
        s = PaymentOptionSchedule(
            id=str(uuid4()),
            payment_option_id=option_id,
            name=f"Fortnightly — {body.fortnightly_installment_count} payments",
            schedule_type="recurring_installments",
            status="draft",
            total_amount_cents=total,
            installment_amount_cents=fort_amount,
            installment_count=body.fortnightly_installment_count,
            interval="fortnight",
            stripe_interval="week",
            stripe_interval_count=2,
            currency=currency,
            buyer_note=f"{body.fortnightly_installment_count} fortnightly payments of ${fort_amount / 100:.0f} {currency}",
            position=next_pos,
            created_at=now,
            updated_at=now,
        )
        db.add(s)
        created.append(s)

    db.commit()
    for s in created:
        db.refresh(s)
    return [_schedule_to_dict(s) for s in created]


@router.patch(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-options/{option_id}/schedules/{schedule_id}",
    response_model=PaymentOptionScheduleResponse,
)
def update_payment_option_schedule(
    slug: str,
    pathway_slug: str,
    option_id: str,
    schedule_id: str,
    body: PaymentOptionScheduleUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> dict:
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    opt = _get_payment_option(option_id, pathway, db)
    sched = _get_payment_option_schedule(schedule_id, opt, db)

    updates = body.model_dump(exclude_unset=True)

    # F6 — validated only when THIS request actually sets the field.
    # A legacy row that already carries a non-zero value must stay
    # editable for unrelated fields without being forced through a
    # correction it was not asked for — the approved outcome is that
    # existing agreements are not silently disturbed.
    if "upfront_amount_cents" in updates:
        reject_unsupported_upfront_amount(updates["upfront_amount_cents"])

    for field, val in updates.items():
        if field == "name" and val is not None:
            setattr(sched, field, val.strip())
        elif field == "currency" and val is not None:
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
    # (now) published. Draft rows may remain incomplete so Creators
    # can save-in-progress.
    merged_status = updates.get("status", sched.status)
    if merged_status == "published":
        validate_recurring_installments_payload(sched)

    sched.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(sched)
    return _schedule_to_dict(sched)


@router.delete(
    "/spaces/{slug}/pathways/{pathway_slug}/payment-options/{option_id}/schedules/{schedule_id}",
    status_code=204,
)
def archive_payment_option_schedule(
    slug: str,
    pathway_slug: str,
    option_id: str,
    schedule_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    """Soft-delete: set status to archived."""
    space = _get_managed_space(slug, current_user, db)
    pathway = _get_pathway(space, pathway_slug, db)
    opt = _get_payment_option(option_id, pathway, db)
    sched = _get_payment_option_schedule(schedule_id, opt, db)
    sched.status = "archived"
    sched.updated_at = datetime.utcnow()
    db.commit()


# ---------------------------------------------------------------------------
# Member Passes (Phase B)
# ---------------------------------------------------------------------------

@router.get("/spaces/{slug}/passes", response_model=list[AccessPassAdminOut])
def list_space_passes(
    slug: str,
    status_filter: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list:
    """List all AccessPasses for a space. Creator/admin only.

    Enriched (U1) with:
      * ``payment_option_id`` + ``option_included_items`` — the human
        list of what the option grants, so the ledger can show
        "Awaken · EMBODY Term 3 2026 · The EMBODY Practice" without
        a per-row fetch.
      * ``access_source`` — how the access came into being
        (purchase, complimentary, bank_transfer, cash, admin_grant).
        Derived from the linking PaymentTransaction when present;
        falls back to the AccessPass ``source`` field for legacy
        rows with no linked transaction.
    """
    from app.models.payment_option import PaymentOption as _PO
    from app.models.payment_option_grant import PaymentOptionGrant as _POG
    from app.models.payment import (
        PaymentTransaction as _PT,
        PaymentProvider as _PP,
    )
    from app.models.platform import (
        EventSeries as _ES,
        Pathway as _Pathway,
    )
    from app.models.user import User as _User

    space = _get_managed_space(slug, current_user, db)

    query = db.query(AccessPass).filter(AccessPass.space_id == space.id)
    if status_filter:
        query = query.filter(AccessPass.status == status_filter)
    else:
        # Default: active passes only
        query = query.filter(AccessPass.status == AccessPassStatus.active)

    passes = query.order_by(AccessPass.created_at.desc()).all()

    # Bulk-fetch related records to avoid N+1
    user_ids = {ap.user_id for ap in passes}
    option_ids = {ap.payment_option_id for ap in passes if ap.payment_option_id}
    pathway_ids = {ap.eligible_pathway_id for ap in passes if ap.eligible_pathway_id}
    txn_ids = {ap.payment_transaction_id for ap in passes if ap.payment_transaction_id}

    users = {u.id: u for u in db.query(_User).filter(_User.id.in_(user_ids)).all()} if user_ids else {}
    options = {o.id: o for o in db.query(_PO).filter(_PO.id.in_(option_ids)).all()} if option_ids else {}
    pathways = {p.id: p for p in db.query(_Pathway).filter(_Pathway.id.in_(pathway_ids)).all()} if pathway_ids else {}
    txns = {t.id: t for t in db.query(_PT).filter(_PT.id.in_(txn_ids)).all()} if txn_ids else {}

    # Included-items per Payment Option — batch-loaded so a page of
    # dozens of passes only issues three extra SELECTs.
    grants_by_option: dict[str, list[_POG]] = {}
    if option_ids:
        for g in db.query(_POG).filter(_POG.payment_option_id.in_(option_ids)).order_by(_POG.position, _POG.created_at).all():
            grants_by_option.setdefault(g.payment_option_id, []).append(g)
    grant_pathway_ids = {g.pathway_id for gs in grants_by_option.values() for g in gs if g.pathway_id}
    grant_series_ids = {g.series_id for gs in grants_by_option.values() for g in gs if g.series_id}
    grant_pathway_titles = (
        {p.id: p.title for p in db.query(_Pathway.id, _Pathway.title).filter(_Pathway.id.in_(grant_pathway_ids)).all()}
        if grant_pathway_ids else {}
    )
    grant_series_titles = (
        {s.id: s.title for s in db.query(_ES.id, _ES.title).filter(_ES.id.in_(grant_series_ids)).all()}
        if grant_series_ids else {}
    )

    def _included_items(option_id: str | None) -> list[str]:
        if not option_id:
            return []
        items: list[str] = []
        for g in grants_by_option.get(option_id, []):
            if g.pathway_id:
                items.append(grant_pathway_titles.get(g.pathway_id, "Pathway"))
            elif g.series_id:
                items.append(grant_series_titles.get(g.series_id, "Gathering Series"))
        return items

    def _access_source(ap: AccessPass) -> str:
        # Prefer the linked PaymentTransaction: notes carry
        # ``Manual grant — bank_transfer`` / ``complimentary`` etc
        # for manual grants, otherwise stripe → "purchase".
        txn = txns.get(ap.payment_transaction_id) if ap.payment_transaction_id else None
        if txn is not None:
            provider = (
                txn.payment_provider.value
                if hasattr(txn.payment_provider, "value") else str(txn.payment_provider)
            )
            if provider == _PP.stripe.value:
                return "purchase"
            # Manual-provider — read the notes prefix set by the
            # manual-grant endpoint. Any old / unmarked manual
            # transaction falls back to ``manual``.
            note = (txn.notes or "").lower()
            for kind in ("complimentary", "bank_transfer", "cash", "admin_grant"):
                if kind in note:
                    return kind
            return "manual"
        # Fallback: legacy grant with no linked transaction.
        src = ap.source.value if hasattr(ap.source, "value") else str(ap.source or "")
        return src or "manual"

    # Booking counts per pass
    from sqlalchemy import case, and_
    booking_counts = (
        db.query(
            EventBooking.access_pass_id,
            func.count(EventBooking.id).label("total_bookings"),
        )
        .filter(
            EventBooking.access_pass_id.in_([ap.id for ap in passes]),
            EventBooking.status == BookingStatus.confirmed,
        )
        .group_by(EventBooking.access_pass_id)
        .all()
    )
    total_bookings_map = {r.access_pass_id: r.total_bookings for r in booking_counts}

    thirty_days_ago = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    from datetime import timedelta as _td
    thirty_days_ago = thirty_days_ago - _td(days=30)
    recent_booking_counts = (
        db.query(
            EventBooking.access_pass_id,
            func.count(EventBooking.id).label("recent_bookings"),
        )
        .filter(
            EventBooking.access_pass_id.in_([ap.id for ap in passes]),
            EventBooking.status == BookingStatus.confirmed,
            EventBooking.booked_at >= thirty_days_ago,
        )
        .group_by(EventBooking.access_pass_id)
        .all()
    )
    recent_bookings_map = {r.access_pass_id: r.recent_bookings for r in recent_booking_counts}

    results = []
    for ap in passes:
        user = users.get(ap.user_id)
        opt = options.get(ap.payment_option_id) if ap.payment_option_id else None
        pathway = pathways.get(ap.eligible_pathway_id) if ap.eligible_pathway_id else None
        results.append(AccessPassAdminOut(
            id=ap.id,
            pass_type=ap.pass_type.value if hasattr(ap.pass_type, "value") else str(ap.pass_type),
            status=ap.status.value if hasattr(ap.status, "value") else str(ap.status),
            valid_from=ap.valid_from,
            valid_until=ap.valid_until,
            total_credits=ap.total_credits,
            used_credits=ap.used_credits,
            remaining_credits=ap.remaining_credits,
            credits_per_week=ap.credits_per_week,
            eligible_pathway_id=ap.eligible_pathway_id,
            eligible_series_id=ap.eligible_series_id,
            option_name=opt.name if opt else None,
            pathway_title=pathway.title if pathway else None,
            payment_option_id=ap.payment_option_id,
            option_included_items=_included_items(ap.payment_option_id),
            access_source=_access_source(ap),
            payment_transaction_id=ap.payment_transaction_id,
            created_at=ap.created_at,
            user_id=ap.user_id,
            member_name=user.name if user else None,
            member_email=user.email if user else None,
            total_bookings=total_bookings_map.get(ap.id, 0),
            recent_bookings=recent_bookings_map.get(ap.id, 0),
        ))
    return results


@router.post("/spaces/{slug}/passes/grant", response_model=GrantPassResponse, status_code=201)
def grant_pass_manually(
    slug: str,
    body: GrantPassRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> GrantPassResponse:
    """Manually grant an AccessPass to a member. Optionally also grant PathwayEntitlement and record payment."""
    from app.models.access_pass import AccessPass as _AP, AccessPassSource, AccessPassStatus, AccessPassType
    from app.models.payment import PaymentTransaction, PaymentTransactionStatus, PaymentProvider, PayoutStatus
    from app.models.payment_option import PaymentOption as _PO
    from app.models.platform import PathwayEntitlement, EntitlementSource, EntitlementStatus, Pathway as _Pathway
    from datetime import datetime as _dt, date as _date

    space = _get_managed_space(slug, current_user, db)

    if not body.payment_option_id:
        raise HTTPException(
            status_code=400,
            detail="Please select a payment option before granting a pass.",
        )

    # Verify member is in this space
    membership = (
        db.query(SpaceMembership)
        .filter(SpaceMembership.space_id == space.id, SpaceMembership.user_id == body.user_id)
        .first()
    )
    if not membership:
        raise HTTPException(status_code=404, detail="Member not found in this space.")

    now = _dt.utcnow()

    # --- Auto-populate from payment option ---
    total_credits = body.total_credits
    credits_per_week = body.credits_per_week
    valid_from = body.valid_from
    valid_until = body.valid_until
    eligible_pathway_id = body.eligible_pathway_id
    payment_option_id = body.payment_option_id

    if payment_option_id:
        opt = db.query(_PO).filter(_PO.id == payment_option_id, _PO.pathway_id.isnot(None)).first()
        if not opt:
            raise HTTPException(status_code=404, detail="Payment option not found.")
        # Verify the option belongs to a pathway in this space
        pathway_check = db.query(_Pathway).filter(_Pathway.id == opt.pathway_id, _Pathway.space_id == space.id).first()
        if not pathway_check:
            raise HTTPException(status_code=403, detail="Payment option does not belong to a pathway in this space.")
        if total_credits is None:
            total_credits = opt.total_sessions
        if credits_per_week is None:
            credits_per_week = opt.sessions_per_week
        if valid_from is None and opt.term_start_date:
            valid_from = opt.term_start_date
        if valid_until is None and opt.term_end_date:
            valid_until = opt.term_end_date
        if eligible_pathway_id is None:
            eligible_pathway_id = opt.pathway_id

    # Verify eligible_pathway_id belongs to this space
    if eligible_pathway_id:
        pathway_obj = db.query(_Pathway).filter(_Pathway.id == eligible_pathway_id, _Pathway.space_id == space.id).first()
        if not pathway_obj:
            raise HTTPException(status_code=404, detail="Pathway not found in this space.")

    # Check for existing active pass for same pathway
    if eligible_pathway_id:
        existing_pass = (
            db.query(_AP)
            .filter(
                _AP.user_id == body.user_id,
                _AP.space_id == space.id,
                _AP.eligible_pathway_id == eligible_pathway_id,
                _AP.status == AccessPassStatus.active,
            )
            .first()
        )
        if existing_pass:
            raise HTTPException(
                status_code=409,
                detail="Member already has an active pass for this pathway.",
            )

    # Map source string to enum
    source_map = {
        "manual": AccessPassSource.manual,
        "bank_transfer": AccessPassSource.manual,
        "cash": AccessPassSource.manual,
        "complimentary": AccessPassSource.free,
        "test": AccessPassSource.manual,
        "admin_grant": AccessPassSource.admin_grant,
    }
    pass_source = source_map.get(body.source, AccessPassSource.manual)

    # Map pass_type string to enum
    pass_type_map = {
        "term_pass": AccessPassType.term_pass,
        "class_pass": AccessPassType.class_pass,
        "pathway_access": AccessPassType.pathway_access,
        "event_ticket": AccessPassType.event_ticket,
    }
    pass_type_enum = pass_type_map.get(body.pass_type, AccessPassType.term_pass)

    valid_from_dt = _dt.combine(valid_from, _dt.min.time()) if valid_from else now
    valid_until_dt = _dt.combine(valid_until, _dt.min.time()) if valid_until else None

    # --- Create AccessPass ---
    access_pass = _AP(
        id=str(uuid4()),
        user_id=body.user_id,
        space_id=space.id,
        payment_option_id=payment_option_id,
        pass_type=pass_type_enum,
        status=AccessPassStatus.active,
        valid_from=valid_from_dt,
        valid_until=valid_until_dt,
        total_credits=total_credits,
        used_credits=0,
        credits_per_week=credits_per_week,
        eligible_pathway_id=eligible_pathway_id,
        grants_pathway_id=eligible_pathway_id,
        source=pass_source,
        notes=body.notes,
        created_at=now,
        updated_at=now,
    )
    db.add(access_pass)
    db.flush()

    # --- Optionally grant PathwayEntitlement ---
    ent_id: str | None = None
    if body.also_grant_pathway_access and eligible_pathway_id:
        existing_ent = (
            db.query(PathwayEntitlement)
            .filter(
                PathwayEntitlement.user_id == body.user_id,
                PathwayEntitlement.pathway_id == eligible_pathway_id,
                PathwayEntitlement.status == EntitlementStatus.active,
            )
            .first()
        )
        if not existing_ent:
            ent = PathwayEntitlement(
                id=str(uuid4()),
                user_id=body.user_id,
                space_id=space.id,
                pathway_id=eligible_pathway_id,
                source=EntitlementSource.manual_grant,
                status=EntitlementStatus.active,
                starts_at=valid_from_dt,
                ends_at=valid_until_dt,
                notes=body.notes,
                granted_by_user_id=current_user.id,
                created_at=now,
                updated_at=now,
            )
            db.add(ent)
            db.flush()
            ent_id = ent.id
            access_pass.pathway_entitlement_id = ent_id
        else:
            ent_id = existing_ent.id
            access_pass.pathway_entitlement_id = ent_id

    # --- Optionally record manual payment ---
    txn_id: str | None = None
    if body.record_payment and body.payment_amount_cents and body.payment_amount_cents > 0:
        pathway_id_for_txn = eligible_pathway_id
        txn = PaymentTransaction(
            id=str(uuid4()),
            transaction_type="member_pathway_purchase",
            status=PaymentTransactionStatus.succeeded,
            payment_provider=PaymentProvider.manual,
            payer_user_id=body.user_id,
            creator_user_id=current_user.id,
            space_id=space.id,
            pathway_id=pathway_id_for_txn,
            payment_option_id=payment_option_id,
            currency="AUD",
            gross_amount_cents=body.payment_amount_cents,
            platform_fee_basis_points=0,
            platform_fee_cents=0,
            net_creator_amount_cents=body.payment_amount_cents,
            payout_status=PayoutStatus.not_applicable,
            notes=f"Manual payment — {body.source}" + (f": {body.notes}" if body.notes else ""),
            created_at=now,
            updated_at=now,
        )
        db.add(txn)
        # BI-1 — the other hand-recorded settlement path, alongside the
        # Payment Option one.
        business_events.mark_settled(
            db, txn, occurred_at=now, settlement_path="manual_pass_grant",
        )
        db.flush()
        txn_id = txn.id
        access_pass.payment_transaction_id = txn_id

    db.commit()

    source_label = {
        "bank_transfer": "bank transfer",
        "cash": "cash",
        "complimentary": "complimentary",
        "test": "test",
    }.get(body.source, "manual grant")

    return GrantPassResponse(
        pass_id=access_pass.id,
        entitlement_id=ent_id,
        transaction_id=txn_id,
        message=f"Pass granted ({source_label})." + (" Payment recorded." if txn_id else ""),
    )


@router.get("/spaces/{slug}/members/{user_id}/passes", response_model=list[AccessPassAdminOut])
def get_member_passes(
    slug: str,
    user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list:
    """Get a specific member's access passes for this space."""
    from app.models.access_pass import AccessPass as _AP, AccessPassStatus
    from app.models.payment_option import PaymentOption as _PO
    from app.models.platform import Pathway as _Pathway
    from app.models.user import User as _User
    from datetime import timedelta as _td

    space = _get_managed_space(slug, current_user, db)

    membership = (
        db.query(SpaceMembership)
        .filter(SpaceMembership.space_id == space.id, SpaceMembership.user_id == user_id)
        .first()
    )
    if not membership:
        raise HTTPException(status_code=404, detail="Member not found in this space.")

    passes = (
        db.query(_AP)
        .filter(_AP.user_id == user_id, _AP.space_id == space.id)
        .order_by(_AP.created_at.desc())
        .all()
    )

    user_obj = db.query(_User).filter(_User.id == user_id).first()
    option_ids = {ap.payment_option_id for ap in passes if ap.payment_option_id}
    pathway_ids = {ap.eligible_pathway_id for ap in passes if ap.eligible_pathway_id}
    options = {o.id: o for o in db.query(_PO).filter(_PO.id.in_(option_ids)).all()} if option_ids else {}
    pathways = {p.id: p for p in db.query(_Pathway).filter(_Pathway.id.in_(pathway_ids)).all()} if pathway_ids else {}

    # Booking counts per pass
    thirty_days_ago = datetime.utcnow() - _td(days=30)
    booking_counts = (
        db.query(EventBooking.access_pass_id, func.count(EventBooking.id).label("total"))
        .filter(EventBooking.access_pass_id.in_([ap.id for ap in passes]), EventBooking.status == BookingStatus.confirmed)
        .group_by(EventBooking.access_pass_id).all()
    )
    recent_counts = (
        db.query(EventBooking.access_pass_id, func.count(EventBooking.id).label("recent"))
        .filter(EventBooking.access_pass_id.in_([ap.id for ap in passes]), EventBooking.status == BookingStatus.confirmed, EventBooking.booked_at >= thirty_days_ago)
        .group_by(EventBooking.access_pass_id).all()
    )
    total_map = {r.access_pass_id: r.total for r in booking_counts}
    recent_map = {r.access_pass_id: r.recent for r in recent_counts}

    results = []
    for ap in passes:
        opt = options.get(ap.payment_option_id) if ap.payment_option_id else None
        pathway = pathways.get(ap.eligible_pathway_id) if ap.eligible_pathway_id else None
        results.append(AccessPassAdminOut(
            id=ap.id,
            pass_type=ap.pass_type.value if hasattr(ap.pass_type, "value") else str(ap.pass_type),
            status=ap.status.value if hasattr(ap.status, "value") else str(ap.status),
            valid_from=ap.valid_from,
            valid_until=ap.valid_until,
            total_credits=ap.total_credits,
            used_credits=ap.used_credits,
            remaining_credits=ap.remaining_credits,
            credits_per_week=ap.credits_per_week,
            eligible_pathway_id=ap.eligible_pathway_id,
            option_name=opt.name if opt else None,
            pathway_title=pathway.title if pathway else None,
            created_at=ap.created_at,
            member_name=user_obj.name if user_obj else None,
            member_email=user_obj.email if user_obj else None,
            total_bookings=total_map.get(ap.id, 0),
            recent_bookings=recent_map.get(ap.id, 0),
        ))
    return results


@router.get("/spaces/{slug}/members/{user_id}/active-pass", response_model=MemberActivePassOut | None)
def get_member_active_pass(
    slug: str,
    user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
):
    """Get the most recent active AccessPass for a member in this space."""
    from app.models.access_pass import AccessPass as _AP, AccessPassStatus as _APS
    from app.models.payment_option import PaymentOption as _PO
    from app.models.platform import Pathway as _Pathway

    space = _get_managed_space(slug, current_user, db)
    membership = db.query(SpaceMembership).filter(
        SpaceMembership.space_id == space.id,
        SpaceMembership.user_id == user_id,
    ).first()
    if not membership:
        raise HTTPException(status_code=404, detail="Member not found in this space.")

    ap = db.query(_AP).filter(
        _AP.user_id == user_id,
        _AP.space_id == space.id,
        _AP.status == _APS.active,
    ).order_by(_AP.created_at.desc()).first()

    if not ap:
        return None

    opt = db.query(_PO).filter(_PO.id == ap.payment_option_id).first() if ap.payment_option_id else None
    pathway = db.query(_Pathway).filter(_Pathway.id == ap.eligible_pathway_id).first() if ap.eligible_pathway_id else None
    remaining = (ap.total_credits - ap.used_credits) if ap.total_credits is not None else None

    return MemberActivePassOut(
        pass_id=ap.id,
        option_name=opt.name if opt else None,
        pathway_title=pathway.title if pathway else None,
        total_credits=ap.total_credits,
        used_credits=ap.used_credits,
        remaining_credits=remaining,
        credits_per_week=ap.credits_per_week,
        valid_from=ap.valid_from.isoformat() if ap.valid_from else None,
        valid_until=ap.valid_until.isoformat() if ap.valid_until else None,
        status=ap.status.value if hasattr(ap.status, "value") else str(ap.status),
    )


@router.post("/spaces/{slug}/members/{user_id}/bookings/recurring", response_model=RecurringBookingResponse)
def book_recurring_sessions(
    slug: str,
    user_id: str,
    body: RecurringBookingRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
):
    """Book a member into multiple upcoming sessions at once, respecting pass credits and weekly caps."""
    space = _get_managed_space(slug, current_user, db)

    membership = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.user_id == user_id,
            SpaceMembership.space_id == space.id,
            SpaceMembership.status == "active",
        )
        .first()
    )
    if not membership:
        raise HTTPException(status_code=400, detail="User is not an active member of this space.")

    target_user = db.query(User).filter(User.id == user_id).first()
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found.")

    # Resolve pass once
    ap: AccessPass | None = None
    if body.use_pass:
        if body.access_pass_id:
            ap = db.query(AccessPass).filter(
                AccessPass.id == body.access_pass_id,
                AccessPass.user_id == user_id,
                AccessPass.space_id == space.id,
                AccessPass.status == AccessPassStatus.active,
            ).first()
            if not ap:
                raise HTTPException(status_code=404, detail="Specified pass not found or not active for this member.")
        else:
            ap = db.query(AccessPass).filter(
                AccessPass.user_id == user_id,
                AccessPass.space_id == space.id,
                AccessPass.status == AccessPassStatus.active,
            ).order_by(AccessPass.created_at.desc()).first()
            if not ap:
                raise HTTPException(status_code=409, detail="This member has no active pass for this space.")

    booked_list: list[dict] = []
    skipped_list: list[dict] = []
    now = datetime.utcnow()

    for event_id in body.event_ids:
        event = db.query(Event).filter(Event.id == event_id, Event.space_id == space.id).first()
        if not event:
            skipped_list.append({"event_id": event_id, "event_title": "Unknown", "starts_at": "",
                                  "status": "skipped", "reason": "Event not found."})
            continue

        if event.status == "cancelled":
            skipped_list.append({"event_id": event_id, "event_title": event.title,
                                  "starts_at": event.starts_at.isoformat() if event.starts_at else "",
                                  "status": "skipped", "reason": "Event is cancelled."})
            continue

        existing = (
            db.query(EventBooking)
            .filter(EventBooking.event_id == event.id, EventBooking.user_id == user_id)
            .first()
        )
        if existing and existing.status == "confirmed":
            skipped_list.append({"event_id": event_id, "event_title": event.title,
                                  "starts_at": event.starts_at.isoformat() if event.starts_at else "",
                                  "status": "skipped", "reason": "Already booked."})
            continue

        if event.capacity is not None:
            confirmed_count = (
                db.query(func.count(EventBooking.id))
                .filter(EventBooking.event_id == event.id, EventBooking.status == "confirmed")
                .scalar()
            ) or 0
            if confirmed_count >= event.capacity:
                skipped_list.append({"event_id": event_id, "event_title": event.title,
                                      "starts_at": event.starts_at.isoformat() if event.starts_at else "",
                                      "status": "skipped", "reason": "Session is at full capacity."})
                continue

        if body.use_pass and ap:
            db.refresh(ap)  # reflect credits from bookings made earlier in this batch

            if ap.total_credits is not None and ap.used_credits >= ap.total_credits:
                skipped_list.append({"event_id": event_id, "event_title": event.title,
                                      "starts_at": event.starts_at.isoformat() if event.starts_at else "",
                                      "status": "skipped", "reason": "No remaining sessions on pass."})
                continue

            if ap.credits_per_week is not None:
                event_weekday = event.starts_at.weekday()
                event_week_start = (event.starts_at - timedelta(days=event_weekday)).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                event_week_end = event_week_start + timedelta(days=7)
                weekly_used = (
                    db.query(func.count(EventBooking.id))
                    .join(Event, EventBooking.event_id == Event.id)
                    .filter(
                        EventBooking.access_pass_id == ap.id,
                        EventBooking.status == BookingStatus.confirmed,
                        Event.starts_at >= event_week_start,
                        Event.starts_at < event_week_end,
                    )
                    .scalar()
                ) or 0
                if weekly_used >= ap.credits_per_week:
                    skipped_list.append({"event_id": event_id, "event_title": event.title,
                                          "starts_at": event.starts_at.isoformat() if event.starts_at else "",
                                          "status": "skipped",
                                          "reason": f"Weekly limit of {ap.credits_per_week} session(s) reached for this week."})
                    continue

        access_pass_to_charge = ap if body.use_pass else None
        if existing:
            existing.status = BookingStatus.confirmed
            existing.booked_at = now
            existing.cancelled_at = None
            existing.source = "creator_pass" if body.use_pass else "creator_manual"
            existing.note = body.note
            existing.access_pass_id = access_pass_to_charge.id if access_pass_to_charge else None
            existing.credits_used = 1 if access_pass_to_charge else 0
            if access_pass_to_charge:
                access_pass_to_charge.used_credits += 1
            db.commit()
            db.refresh(existing)
            booking = existing
        else:
            booking = EventBooking(
                id=str(uuid4()),
                event_id=event.id,
                user_id=user_id,
                status=BookingStatus.confirmed,
                booked_at=now,
                source="creator_pass" if body.use_pass else "creator_manual",
                note=body.note,
                access_pass_id=access_pass_to_charge.id if access_pass_to_charge else None,
                credits_used=1 if access_pass_to_charge else 0,
            )
            db.add(booking)
            if access_pass_to_charge:
                access_pass_to_charge.used_credits += 1
            db.commit()
            db.refresh(booking)

        booked_list.append({"event_id": event_id, "event_title": event.title,
                             "starts_at": event.starts_at.isoformat() if event.starts_at else "",
                             "booking_id": booking.id, "status": "booked"})

    pass_summary: dict | None = None
    if ap:
        db.refresh(ap)
        remaining = (ap.total_credits - ap.used_credits) if ap.total_credits is not None else None
        opt = db.query(PaymentOption).filter(PaymentOption.id == ap.payment_option_id).first() if ap.payment_option_id else None
        pass_summary = {
            "pass_id": ap.id,
            "option_name": opt.name if opt else None,
            "total_credits": ap.total_credits,
            "used_credits": ap.used_credits,
            "remaining_credits": remaining,
            "credits_per_week": ap.credits_per_week,
        }

    # Comms — ONE message for the whole action, never one per session.
    # A single booked session reads better as an ordinary "you've been
    # added" confirmation than as a one-line summary, so it takes the
    # single-gathering template; two or more take the summary.
    created = [
        db.query(EventBooking).filter(EventBooking.id == item["booking_id"]).first()
        for item in booked_list
    ]
    created = [b for b in created if b is not None]
    if len(created) == 1:
        emit_booking_confirmed(db, booking=created[0], added_by_creator=True)
    elif len(created) > 1:
        import hashlib
        digest = hashlib.sha256(
            "|".join(sorted(b.id for b in created)).encode()
        ).hexdigest()[:16]
        emit_multi_booking_confirmed(
            db,
            user_id=body.user_id,
            bookings=created,
            space=space,
            scope=f"recurring:{digest}",
            operation_at=now,
            series=None,
            added_by_creator=True,
        )

    return RecurringBookingResponse(
        booked=[RecurringBookingItem(**item) for item in booked_list],
        skipped=[RecurringBookingItem(**item) for item in skipped_list],
        pass_summary=PassSummary(**pass_summary) if pass_summary else None,
    )


# ---------------------------------------------------------------------------
# Manual / Offline Members
# ---------------------------------------------------------------------------

VALID_PAYMENT_STATUSES = {"unpaid", "pending", "paid", "complimentary"}


class ManualMemberCreateRequest(BaseModel):
    first_name: str
    last_name: str | None = None
    email: str | None = None
    phone: str | None = None
    notes: str | None = None
    pass_label: str | None = None


class ManualMemberUpdateRequest(BaseModel):
    first_name: str | None = None
    last_name: str | None = None
    email: str | None = None
    phone: str | None = None
    notes: str | None = None
    pass_label: str | None = None
    payment_option_id: str | None = None
    payment_status: str | None = None


class ManualMemberPathwayItem(BaseModel):
    pathway_id: str
    pathway_title: str
    pathway_slug: str
    grant_id: str
    granted_at: str
    notes: str | None


class ManualMemberResponse(BaseModel):
    id: str
    first_name: str
    last_name: str | None
    display_name: str
    email: str | None
    phone: str | None
    notes: str | None
    pass_label: str | None
    payment_option_id: str | None
    payment_option_name: str | None
    payment_status: str
    status: str
    created_at: str
    updated_at: str


def _manual_member_response(m: ManualMember, db: Session | None = None) -> ManualMemberResponse:
    display = f"{m.first_name} {m.last_name}".strip() if m.last_name else m.first_name
    payment_option_name: str | None = None
    if m.payment_option_id and db is not None:
        # Same broken import as the one removed from
        # ``_invitation_response``; ``PaymentOption`` is already in scope
        # from the module-level import. This one was guarded, so it only
        # raised for a manual member who had a Payment Option attached —
        # latent rather than reported, and the same defect.
        opt = db.query(PaymentOption.name).filter_by(id=m.payment_option_id).scalar()
        payment_option_name = opt
    return ManualMemberResponse(
        id=m.id,
        first_name=m.first_name,
        last_name=m.last_name,
        display_name=display,
        email=m.email,
        phone=m.phone,
        notes=m.notes,
        pass_label=m.pass_label,
        payment_option_id=m.payment_option_id,
        payment_option_name=payment_option_name,
        payment_status=m.payment_status or "unpaid",
        status=m.status.value if hasattr(m.status, "value") else str(m.status),
        created_at=m.created_at.isoformat(),
        updated_at=m.updated_at.isoformat(),
    )


@router.get("/spaces/{slug}/manual-members", response_model=list[ManualMemberResponse])
def list_manual_members(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[ManualMemberResponse]:
    space = _get_managed_space(slug, current_user, db)
    members = (
        db.query(ManualMember)
        .filter(ManualMember.space_id == space.id, ManualMember.status != ManualMemberStatus.converted)
        .order_by(ManualMember.created_at.desc())
        .all()
    )
    return [_manual_member_response(m, db) for m in members]


@router.post("/spaces/{slug}/manual-members", response_model=ManualMemberResponse, status_code=201)
def create_manual_member(
    slug: str,
    body: ManualMemberCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> ManualMemberResponse:
    space = _get_managed_space(slug, current_user, db)
    if not body.first_name.strip():
        raise HTTPException(status_code=422, detail="First name is required.")
    member = ManualMember(
        id=str(uuid4()),
        space_id=space.id,
        first_name=body.first_name.strip(),
        last_name=body.last_name.strip() if body.last_name else None,
        email=body.email.strip().lower() if body.email else None,
        phone=body.phone.strip() if body.phone else None,
        notes=body.notes.strip() if body.notes else None,
        pass_label=body.pass_label.strip() if body.pass_label else None,
        payment_status="unpaid",
        status=ManualMemberStatus.offline,
    )
    db.add(member)
    db.commit()
    db.refresh(member)
    return _manual_member_response(member, db)


@router.patch("/spaces/{slug}/manual-members/{member_id}", response_model=ManualMemberResponse)
def update_manual_member(
    slug: str,
    member_id: str,
    body: ManualMemberUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> ManualMemberResponse:
    space = _get_managed_space(slug, current_user, db)
    member = db.query(ManualMember).filter_by(id=member_id, space_id=space.id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Manual member not found.")
    if body.first_name is not None:
        member.first_name = body.first_name.strip() or member.first_name
    if body.last_name is not None:
        member.last_name = body.last_name.strip() or None
    if body.email is not None:
        member.email = body.email.strip().lower() or None
    if body.phone is not None:
        member.phone = body.phone.strip() or None
    if body.notes is not None:
        member.notes = body.notes.strip() or None
    if body.pass_label is not None:
        member.pass_label = body.pass_label.strip() or None
    if body.payment_option_id is not None:
        # empty string = clear the assignment
        member.payment_option_id = body.payment_option_id.strip() or None
    if body.payment_status is not None:
        if body.payment_status not in VALID_PAYMENT_STATUSES:
            raise HTTPException(status_code=422, detail=f"payment_status must be one of: {', '.join(VALID_PAYMENT_STATUSES)}")
        member.payment_status = body.payment_status
    db.commit()
    db.refresh(member)
    return _manual_member_response(member, db)


@router.delete("/spaces/{slug}/manual-members/{member_id}", status_code=204)
def delete_manual_member(
    slug: str,
    member_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    member = db.query(ManualMember).filter_by(id=member_id, space_id=space.id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Manual member not found.")
    db.delete(member)
    db.commit()


@router.post("/spaces/{slug}/manual-members/{member_id}/promote", response_model=ManualMemberResponse)
def promote_manual_member(
    slug: str,
    member_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> ManualMemberResponse:
    """Promote an offline record to 'managed' so pass/pathway/payment can be assigned."""
    space = _get_managed_space(slug, current_user, db)
    member = db.query(ManualMember).filter_by(id=member_id, space_id=space.id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Manual member not found.")
    if member.status == ManualMemberStatus.offline:
        member.status = ManualMemberStatus.managed
        db.commit()
        db.refresh(member)
    return _manual_member_response(member, db)


@router.get("/spaces/{slug}/manual-members/{member_id}/pathway-access", response_model=list[ManualMemberPathwayItem])
def list_manual_member_pathways(
    slug: str,
    member_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[ManualMemberPathwayItem]:
    space = _get_managed_space(slug, current_user, db)
    member = db.query(ManualMember).filter_by(id=member_id, space_id=space.id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Manual member not found.")
    rows = (
        db.query(ManualMemberPathwayAccess)
        .filter(ManualMemberPathwayAccess.manual_member_id == member_id)
        .order_by(ManualMemberPathwayAccess.created_at)
        .all()
    )
    result = []
    for row in rows:
        pathway = db.query(Pathway).filter_by(id=row.pathway_id).first()
        if not pathway:
            continue
        result.append(ManualMemberPathwayItem(
            pathway_id=row.pathway_id,
            pathway_title=pathway.title,
            pathway_slug=pathway.slug,
            grant_id=row.id,
            granted_at=row.created_at.isoformat(),
            notes=row.notes,
        ))
    return result


class GrantManualMemberPathwayRequest(BaseModel):
    pathway_slug: str
    notes: str | None = None


@router.post("/spaces/{slug}/manual-members/{member_id}/pathway-access", response_model=ManualMemberPathwayItem, status_code=201)
def grant_manual_member_pathway(
    slug: str,
    member_id: str,
    body: GrantManualMemberPathwayRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> ManualMemberPathwayItem:
    space = _get_managed_space(slug, current_user, db)
    member = db.query(ManualMember).filter_by(id=member_id, space_id=space.id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Manual member not found.")
    pathway = db.query(Pathway).filter_by(slug=body.pathway_slug, space_id=space.id).first()
    if not pathway:
        raise HTTPException(status_code=404, detail="Pathway not found.")
    existing = db.query(ManualMemberPathwayAccess).filter_by(
        manual_member_id=member_id, pathway_id=pathway.id
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="Pathway access already granted.")
    grant = ManualMemberPathwayAccess(
        id=str(uuid4()),
        manual_member_id=member_id,
        pathway_id=pathway.id,
        granted_by_user_id=current_user.id,
        notes=body.notes.strip() if body.notes else None,
    )
    db.add(grant)
    # Auto-promote to managed if still offline
    if member.status == ManualMemberStatus.offline:
        member.status = ManualMemberStatus.managed
    db.commit()
    db.refresh(grant)
    return ManualMemberPathwayItem(
        pathway_id=pathway.id,
        pathway_title=pathway.title,
        pathway_slug=pathway.slug,
        grant_id=grant.id,
        granted_at=grant.created_at.isoformat(),
        notes=grant.notes,
    )


@router.delete("/spaces/{slug}/manual-members/{member_id}/pathway-access/{pathway_id}", status_code=204)
def revoke_manual_member_pathway(
    slug: str,
    member_id: str,
    pathway_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> None:
    space = _get_managed_space(slug, current_user, db)
    member = db.query(ManualMember).filter_by(id=member_id, space_id=space.id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Manual member not found.")
    grant = db.query(ManualMemberPathwayAccess).filter_by(
        manual_member_id=member_id, pathway_id=pathway_id
    ).first()
    if not grant:
        raise HTTPException(status_code=404, detail="Pathway access record not found.")
    db.delete(grant)
    db.commit()


class InviteManagedMemberRequest(BaseModel):
    email: str


@router.post("/spaces/{slug}/manual-members/{member_id}/invite", response_model=ManualMemberResponse)
def invite_managed_member(
    slug: str,
    member_id: str,
    body: InviteManagedMemberRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_verified_creator_user),
) -> ManualMemberResponse:
    """Add email to a managed member and create a SpaceInvitation for them."""
    space = _get_managed_space(slug, current_user, db)
    member = db.query(ManualMember).filter_by(id=member_id, space_id=space.id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Manual member not found.")
    email = body.email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=422, detail="A valid email address is required.")
    # Check if there's already an active member with this email
    if _invite_create.is_active(_invite_create.membership_for_email(
        db, space_id=space.id, email=email,
    )):
        raise HTTPException(status_code=409, detail="A member with this email already exists in this collective.")
    # Check for a duplicate *live* invite — a spent one is history and
    # must not block a fresh invitation (see ``live_invitation_for``).
    if _invite_create.live_invitation_for(
        db, space_id=space.id, email=email,
    ) is not None:
        raise HTTPException(status_code=409, detail="An invitation to this email address is already pending.")
    # Update member email + status
    member.email = email
    member.status = ManualMemberStatus.invited
    # Create invitation
    display = f"{member.first_name} {member.last_name}".strip() if member.last_name else member.first_name
    _invite_create.create_draft_invitation(
        db,
        space=space,
        email=email,
        name=display,
        role="learner",
        invited_by_id=current_user.id,
    )
    db.commit()
    db.refresh(member)
    # TODO: Send invitation email when email service is connected.
    return _manual_member_response(member, db)


# ---------------------------------------------------------------------------
# Pathway Unlock Requirements (included_with_offer)
# ---------------------------------------------------------------------------

class PathwayUnlockOptionResponse(BaseModel):
    """Reserved — the response shape was previously returned by the
    retired ``/unlock-requirements`` endpoints (see below). Kept as a
    named type so external references (if any) still resolve while
    the class-level import graph settles."""
    id: str
    name: str
    payment_type: str


# ---------------------------------------------------------------------------
# Retired: ``/api/creator/spaces/{slug}/pathways/{slug}/unlock-requirements``
# GET + PUT (migration 125 backfilled every historical row into the
# canonical ``PaymentOptionGrant`` table). ``compute_pathway_access``,
# the mention-autocomplete branch, and the display readers now derive
# the "which Options unlock this Pathway" set from PaymentOptionGrant
# directly — the single source of truth for what a PaymentOption
# grants. The legacy ``pathway_unlock_requirements`` table is left in
# place for rollback safety; a housekeeping migration will drop it in
# a later release once we're confident nothing external reads it.
#
# No frontend caller existed at the time of retirement (confirmed via
# grep on the frontend tree). Creators manage the unlock relationship
# by editing the Payment Option's grants in Commerce → Payment Options.
# ---------------------------------------------------------------------------


@router.get("/spaces/{slug}/payment-options", response_model=list[PathwayUnlockOptionResponse])
def list_space_payment_options(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_creator_user),
) -> list[PathwayUnlockOptionResponse]:
    """All published payment options for this space (used to populate unlock-offer selector)."""
    space = _get_managed_space(slug, current_user, db)
    opts = (
        db.query(PaymentOption)
        .filter(
            PaymentOption.space_id == space.id,
            PaymentOption.status == "published",
        )
        .order_by(PaymentOption.position, PaymentOption.created_at)
        .all()
    )
    return [PathwayUnlockOptionResponse(id=o.id, name=o.name, payment_type=o.payment_type.value) for o in opts]


# ---------------------------------------------------------------------------
# Gathering Series routes (Step 2 — see _gathering_series_routes.py for
# the CRUD + Payment Option surface). Imported for side effect: the
# module registers its endpoints against the ``router`` above.
# ---------------------------------------------------------------------------

from app.creator import _gathering_series_routes as _gs_routes  # noqa: E402,F401

# ---------------------------------------------------------------------------
# Central Payment Options routes (U1 — see _space_payment_options_routes.py
# for the Collective-scoped, grants-first CRUD surface). Imported for
# side effect: the module registers its endpoints against ``router``.
# ---------------------------------------------------------------------------

from app.creator import _space_payment_options_routes as _spo_routes  # noqa: E402,F401

# ---------------------------------------------------------------------------
# Discount codes (Work Item 2). Imported for side effect: the module
# registers its endpoints against ``router``, same as the Payment Options
# surface above.
# ---------------------------------------------------------------------------

from app.creator import _discount_code_routes as _discount_routes  # noqa: E402,F401

# ---------------------------------------------------------------------------
# Event About Blocks (M1 refinement) — extends the polymorphic
# ``pathway_about_blocks`` table with owner_kind='event' so
# individual Gatherings get the same rich member-facing content
# capability as Pathways + Series. Imported for side effect.
# ---------------------------------------------------------------------------

from app.creator import _event_about_routes as _event_about_routes  # noqa: E402,F401
from app.services import business_events
