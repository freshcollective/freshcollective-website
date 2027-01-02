import re
from datetime import date, datetime

from pydantic import BaseModel, Field, field_validator, model_validator

from app.services.discount_pricing import MAX_PERCENT_BPS

ALLOWED_THEMES: set[str] = {
    "Inner Work", "Wellbeing", "Creativity", "Leadership", "Reflection",
    "Movement", "Business", "Spirituality", "Relationships", "Parenting",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def slugify(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_]+", "-", text)
    text = re.sub(r"-+", "-", text)
    return text.strip("-")[:80]


# ---------------------------------------------------------------------------
# Space
# ---------------------------------------------------------------------------

class PlaceRef(BaseModel):
    """A compact view of a Geographic Location on the response side.

    Included in SpaceDetail so the Creator UI can render the current
    Primary Location without a second round trip. Not editable
    directly — Creators change the link via connection_style +
    primary_place_id on the update request.
    """

    model_config = {"from_attributes": True}

    id: str
    slug: str
    name: str
    region: str | None = None
    country_code: str


class SpaceCreateRequest(BaseModel):
    name: str
    tagline: str | None = None
    description: str | None = None
    about_content: str | None = None
    is_public: bool = False
    themes: list[str] = []

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name cannot be empty.")
        if len(v) > 200:
            raise ValueError("Name must be 200 characters or fewer.")
        return v

    @field_validator("themes")
    @classmethod
    def validate_themes(cls, v: list[str]) -> list[str]:
        invalid = [t for t in v if t not in ALLOWED_THEMES]
        if invalid:
            raise ValueError(f"Invalid themes: {invalid}")
        return v


#: Pricing types a creator may choose today.
SELECTABLE_PRICING_TYPES: set[str] = {
    "free", "paid_one_time", "paid_monthly", "paid_annual", "invite_only",
}

#: Retired, but still readable.
#:
#: ``coming_soon`` advertised "Paid — coming soon" while there was no way
#: to charge for membership at all. Stage 5A builds that, so the holding
#: state has nothing left to say and is no longer offered.
#:
#: It stays accepted *here* on purpose. The settings form resends
#: ``pricing_type`` on every save, read from the Collective's own stored
#: value — so rejecting it outright at the schema would lock a creator
#: holding it out of saving anything at all, including the pricing change
#: that would move them off it. The route refuses it only as a *change*;
#: see ``_refuse_retired_pricing_change``.
RETIRED_PRICING_TYPES: set[str] = {"coming_soon"}

#: What the wire accepts. Selectable plus retired, so a historical value
#: round-trips unchanged rather than failing validation.
ALLOWED_PRICING_TYPES: set[str] = SELECTABLE_PRICING_TYPES | RETIRED_PRICING_TYPES


#: Largest Collective membership amount accepted, in cents.
#:
#: Mirrors ``MEMBERSHIP_AMOUNT_MAX_CENTS`` in the Creator Studio form.
#: Well under the ``INTEGER`` column ceiling, so a typo is refused with
#: a 422 rather than overflowing the database.
MEMBERSHIP_AMOUNT_MAX_CENTS: int = 99_999_999


class SpaceUpdateRequest(BaseModel):
    name: str | None = None
    slug: str | None = None
    tagline: str | None = None
    description: str | None = None
    about_content: str | None = None
    #: Which image welcomes people in — ``location`` or ``banner``.
    #: Lets a creator switch back to a banner they already uploaded
    #: without sending the file again.
    header_image_preference: str | None = None
    is_public: bool | None = None
    status: str | None = None
    timezone: str | None = None
    themes: list[str] | None = None
    # Public pricing display
    pricing_type: str | None = None
    #: Collective membership price, in integer cents.
    #:
    #: Bounded on both ends because neither bound was enforced and the
    #: column is a PostgreSQL ``INTEGER``: a negative price is not a
    #: price, and anything past 2,147,483,647 cents reaches the database
    #: as an overflow — a 500 where a 422 belongs. The ceiling here is
    #: the same one the Creator Studio form applies, so the two agree
    #: rather than each having an opinion.
    #:
    #: Precision cannot be wrong at this layer: the wire format is
    #: already integer cents, so "5.99" has been resolved before it
    #: arrives. The form owns that conversion and is tested on it.
    pricing_amount_cents: int | None = Field(
        default=None, ge=0, le=MEMBERSHIP_AMOUNT_MAX_CENTS,
    )
    pricing_currency: str | None = None
    pricing_note: str | None = None
    #: The day membership starts having to be paid for, in the
    #: Collective's own timezone. Stored as the UTC instant that day
    #: begins there — see ``membership_pricing.transition_instant``.
    #:
    #: Explicit ``null`` clears it, and the route reads
    #: ``model_fields_set`` to tell that apart from the field being
    #: absent. The settings form sends every pricing field on every
    #: save, so "absent" has to keep meaning "leave alone" or saving
    #: the Pricing tab would wipe a date the creator set last week.
    paid_membership_effective_on: date | None = None
    #: Consent to a transition that takes effect immediately, where
    #: existing members would be paused by it. Not stored: it is a
    #: statement about *this request*, and the next save must ask
    #: again rather than inherit an answer given once.
    #:
    #: A pricing dropdown is not consent to remove anybody's access —
    #: so this is required, by the route, exactly when the date being
    #: saved has already passed and there are members it would pause.
    paid_membership_transition_ack: bool = False
    has_paid_internal_content: bool | None = None
    included_access_summary: str | None = None
    paid_content_summary: str | None = None
    guidance_start_title: str | None = None
    guidance_start_body: str | None = None
    guidance_focus_title: str | None = None
    guidance_focus_body: str | None = None
    guidance_links_title: str | None = None
    guidance_links_body: str | None = None
    # Member directory. A member-experience decision, deliberately not
    # in the auto-managed lock list with access and pricing: World
    # Builders gets to answer "can members see each other" for itself
    # like every other Collective.
    show_member_directory: bool | None = None
    # 'open' | 'purchase_required'. Validated strictly in the route —
    # an unknown value must not quietly widen or close a door.
    join_policy: str | None = None
    # {"areas": {"gatherings": "public", ...}} — validated strictly in
    # the route. Unknown areas are ignored; an invalid policy for a
    # known area is refused rather than reinterpreted.
    area_policies: dict | None = None
    # Place & Feel — Discovery pillar. See
    # docs/foundations/discovery-connection-belonging-location-model.md.
    # connection_style is one of 'online' | 'in_person' | 'both';
    # primary_place_id is the Place row a Geographic Location resolves
    # to (created via /api/places/resolve). Passing primary_place_id=""
    # clears the current Place link. When connection_style is 'online',
    # the backend clears the link regardless of what primary_place_id
    # was sent.
    connection_style: str | None = None
    primary_place_id: str | None = None

    @field_validator("connection_style")
    @classmethod
    def validate_connection_style(cls, v: str | None) -> str | None:
        if v is not None and v not in ("online", "in_person", "both"):
            raise ValueError("connection_style must be one of: online, in_person, both.")
        return v

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.strip()
            if not v:
                raise ValueError("Name cannot be empty.")
        return v

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.strip().lower()
            if not v:
                raise ValueError("Slug cannot be empty.")
            if len(v) > 80:
                raise ValueError("Slug must be 80 characters or fewer.")
            if not re.match(r'^[a-z0-9]([a-z0-9-]*[a-z0-9])?$', v):
                raise ValueError(
                    "Slug must contain only lowercase letters, numbers, and hyphens, "
                    "and cannot start or end with a hyphen."
                )
        return v

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str | None) -> str | None:
        if v is not None and v not in ("draft", "active", "archived"):
            raise ValueError("Invalid status.")
        return v

    @field_validator("pricing_type")
    @classmethod
    def validate_pricing_type(cls, v: str | None) -> str | None:
        if v is not None and v not in ALLOWED_PRICING_TYPES:
            raise ValueError(f"Invalid pricing_type. Must be one of: {sorted(ALLOWED_PRICING_TYPES)}")
        return v

    @field_validator("themes")
    @classmethod
    def validate_themes(cls, v: list[str] | None) -> list[str] | None:
        if v is not None:
            invalid = [t for t in v if t not in ALLOWED_THEMES]
            if invalid:
                raise ValueError(f"Invalid themes: {invalid}")
        return v


    @field_validator("header_image_preference")
    @classmethod
    def _validate_header_image_preference(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from app.services.collective_header_image import PREFERENCES

        if v not in PREFERENCES:
            raise ValueError(
                f"Header image preference must be one of: {', '.join(PREFERENCES)}."
            )
        return v


class SpaceDetail(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    slug: str
    #: Whether the caller OWNS this Collective, as opposed to helping
    #: manage it. ``_get_managed_space`` admits moderators, so a
    #: creator-studio surface cannot tell the two apart without this —
    #: and some decisions are the founder's alone (deleting the
    #: Collective, blocking somebody from ever rejoining).
    is_owner: bool = False
    name: str
    tagline: str | None
    description: str | None
    about_content: str | None = None
    is_public: bool
    status: str
    timezone: str = 'Australia/Melbourne'
    cover_image_url: str | None = None
    logo_url: str | None = None
    #: The creator's choice of header image — ``location`` (the
    #: default, and what every existing Collective reads as) or
    #: ``banner``. See ``services/collective_header_image``.
    header_image_preference: str = "location"
    #: The image a primary Collective surface should actually show,
    #: resolved server-side by that one rule so Creator Studio and the
    #: member pages cannot disagree. Null when a Collective has neither
    #: a banner nor Location artwork.
    header_image_url: str | None = None
    themes: list[str] = []
    pricing_type: str = 'free'
    pricing_amount_cents: int | None = None
    pricing_currency: str = 'AUD'
    pricing_note: str | None = None
    has_paid_internal_content: bool = False
    included_access_summary: str | None = None
    paid_content_summary: str | None = None
    derived_has_paid_internal_content: bool = False
    #: When membership starts having to be paid for. The instant is
    #: authoritative and UTC; the date is that instant read back in
    #: the Collective's timezone, so a creator is shown the day they
    #: chose rather than whichever day it is in the reader's.
    paid_membership_effective_at: datetime | None = None
    paid_membership_effective_on: date | None = None
    #: How many current members would be paused if that date passed
    #: now: active, not the owner, holding no agreement that satisfies
    #: the requirement. The same predicate the sweep acts on
    #: (``collective_membership_access.members_without_agreement``), so
    #: the warning cannot describe a different group from the one that
    #: would actually be paused.
    #:
    #: Zero for a Collective that does not charge for membership —
    #: answered without a query, since there is nothing to transition.
    members_needing_subscription: int = 0
    guidance_start_title: str | None = None
    guidance_start_body: str | None = None
    guidance_focus_title: str | None = None
    guidance_focus_body: str | None = None
    guidance_links_title: str | None = None
    guidance_links_body: str | None = None
    # Whether learners can see each other. Read here so the Collective
    # Home settings tab can render the toggle without a second fetch.
    show_member_directory: bool = False
    join_policy: str = "open"
    # Whether Offerings is available to this creator in this
    # Collective: ``OFFERINGS_ENABLED`` and the pilot allow-list,
    # resolved server-side in ``_space_detail_response`` by the same
    # predicate ``area_access`` uses for the member side. Creator
    # Studio hides its Offerings nav entry and 404s the Offerings
    # routes when this is false, so a creator outside the pilot is
    # never shown a workflow the backend will refuse.
    #
    # Defaults to False, so a client reading an older payload — or a
    # response built by something that forgot to derive it — hides the
    # feature rather than exposing it. Same stance as the pilot's own
    # empty-list-admits-nothing rule.
    offerings_available: bool = False
    # Every area's effective policy, defaults filled in — so the panel
    # shows what is actually in force even when nothing is stored.
    #
    # Typed loosely because this field shadows the ORM column of the
    # same name, which holds the *stored* ``{"areas": {...}}`` document
    # or NULL. ``model_validate`` reads that shape; the route then
    # overwrites it with the resolved flat map. Keeping the name is
    # worth the loose annotation — the panel reads
    # ``area_policies.gatherings`` and nothing else would read as well.
    area_policies: dict | None = None
    # Which of those a creator may change, and to what.
    area_policy_options: dict[str, list[str]] = {}
    # Atlas v1.2 identity fields — Location provides artwork, Colour Palette
    # drives the collective's visual interface, atmosphere + identity + welcome
    # personalise the experience. Legacy collectives (created before v1.2)
    # may have NULLs in the underlying columns; the pre-validator below
    # coerces those NULLs into safe defaults so response shape stays stable.
    location: dict | None = None
    location_id: str | None = None
    colour_palette: dict | None = None
    colour_palette_key: str | None = None
    atmosphere_keys: list[str] = []
    identity_statement: str | None = None
    welcome_message: str | None = None
    # When set, this space auto-grants membership to every user whose
    # ``users.role`` matches this value (see Space.auto_grant_role in
    # models/platform.py). Read-only in the API — never editable via
    # Creator Studio. Frontend uses this to render the locked
    # "access managed automatically" Settings panel.
    auto_grant_role: str | None = None
    # Place & Feel — Discovery pillar. connection_style is set by the
    # Creator through Place & Feel; primary_place is the resolved
    # Geographic Location (null when connection_style is 'online').
    connection_style: str = 'online'
    primary_place: "PlaceRef | None" = None

    @field_validator("atmosphere_keys", mode="before")
    @classmethod
    def _coerce_atmosphere_keys(cls, v: object) -> list[str]:
        # Legacy rows may store None where the migration expected a list.
        if v is None:
            return []
        return v  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Space Resources (collective-level)
# ---------------------------------------------------------------------------

ALLOWED_RESOURCE_TYPES: set[str] = {
    "link", "file", "replay", "guide", "template", "audio", "video", "other",
}


ALLOWED_RESOURCE_STATUSES: set[str] = {"draft", "published", "archived"}

class ResourceCreateRequest(BaseModel):
    title: str
    description: str | None = None
    resource_type: str = "link"
    url: str | None = None
    status: str = "draft"
    sort_order: int = 0
    # Unified Library folder — optional. Null → "All items".
    folder_id: str | None = None
    # v2 multi-pathway. Empty/missing list = General. Legacy `scope` and
    # `pathway_id` fields are still accepted from old clients but ignored
    # whenever `pathway_ids` is provided; route writes both old + new for
    # back-compat (see creator/routes.py).
    pathway_ids: list[str] | None = None
    # Legacy (kept for back-compat with older API consumers)
    scope: str = "general"
    pathway_id: str | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Title is required.")
        if len(v) > 300:
            raise ValueError("Title must be 300 characters or fewer.")
        return v

    @field_validator("resource_type")
    @classmethod
    def validate_resource_type(cls, v: str) -> str:
        if v not in ALLOWED_RESOURCE_TYPES:
            raise ValueError(f"Invalid resource_type. Must be one of: {sorted(ALLOWED_RESOURCE_TYPES)}")
        return v

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        if v not in ALLOWED_RESOURCE_STATUSES:
            raise ValueError(f"Status must be one of: {sorted(ALLOWED_RESOURCE_STATUSES)}.")
        return v


class ResourceUpdateRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    resource_type: str | None = None
    url: str | None = None
    status: str | None = None
    sort_order: int | None = None
    # Unified Library folder. Explicit ``null`` moves to "All items";
    # omitting the field leaves the folder unchanged. Handler uses
    # ``model_fields_set`` to distinguish.
    folder_id: str | None = None
    pathway_ids: list[str] | None = None
    # Legacy (kept for back-compat)
    scope: str | None = None
    pathway_id: str | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.strip()
            if not v:
                raise ValueError("Title cannot be empty.")
        return v

    @field_validator("resource_type")
    @classmethod
    def validate_resource_type(cls, v: str | None) -> str | None:
        if v is not None and v not in ALLOWED_RESOURCE_TYPES:
            raise ValueError(f"Invalid resource_type. Must be one of: {sorted(ALLOWED_RESOURCE_TYPES)}")
        return v

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str | None) -> str | None:
        if v is not None and v not in ALLOWED_RESOURCE_STATUSES:
            raise ValueError(f"Status must be one of: {sorted(ALLOWED_RESOURCE_STATUSES)}.")
        return v


class ResourcePathwayInfo(BaseModel):
    """Minimal pathway info for resource badges in Creator Studio."""
    model_config = {"from_attributes": True}
    id: str
    slug: str
    title: str


class ResourceResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    title: str
    description: str | None
    resource_type: str
    url: str | None
    file_name: str | None
    file_size: int | None
    status: str
    sort_order: int
    # Unified Library folder — nullable ("All items").
    folder_id: str | None = None
    # v2: list of pathways this resource belongs to. Empty list = General.
    pathways: list[ResourcePathwayInfo] = []
    # Count of references from step + about blocks. Computed server-side
    # in a single grouped query (see creator/routes.py).
    usage_count: int = 0
    # Legacy back-compat fields (still populated, but new UI uses `pathways`)
    scope: str = "general"
    pathway_id: str | None = None
    created_at: datetime
    updated_at: datetime


class ResourceUsageReference(BaseModel):
    """One place where a resource is referenced."""
    kind: str  # "step_block" | "about_block"
    pathway_id: str | None = None
    pathway_title: str | None = None
    pathway_slug: str | None = None
    step_id: str | None = None
    step_title: str | None = None
    step_slug: str | None = None
    href: str | None = None  # creator-studio link to the location


class ResourceUsageResponse(BaseModel):
    resource_id: str
    references: list[ResourceUsageReference]


# ---------------------------------------------------------------------------
# Library — one creator surface over the two asset stores
# ---------------------------------------------------------------------------


class LibraryFolderResponse(BaseModel):
    """One folder in the unified Library."""

    model_config = {"from_attributes": True}
    id: str
    name: str
    position: int
    item_count: int = 0


class LibraryFolderCreateRequest(BaseModel):
    name: str
    position: int | None = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Folder name is required.")
        if len(v) > 200:
            raise ValueError("Folder name must be 200 characters or fewer.")
        return v


class LibraryFolderUpdateRequest(BaseModel):
    name: str | None = None
    position: int | None = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("Folder name cannot be empty.")
        if len(v) > 200:
            raise ValueError("Folder name must be 200 characters or fewer.")
        return v


class LibraryFileInfo(BaseModel):
    """Shape for a ``kind='file'`` Library item — the file portion.

    Files live in ``creator_media_assets``; legacy file rows in
    ``space_resources`` (uploaded via the pre-Library Resources page)
    are also surfaced here with derived fields so the creator sees
    every historical file alongside new uploads.
    """

    url: str
    mime_type: str | None = None
    size_bytes: int | None = None
    original_filename: str | None = None
    media_type: str  # image | video | audio | document | other
    extension: str | None = None


class LibraryLinkInfo(BaseModel):
    """Shape for a ``kind='link'`` Library item — the link portion."""

    url: str
    resource_type: str  # 'link' for new items; legacy values preserved


class LibraryItem(BaseModel):
    """One entry in the unified Library list.

    ``kind`` discriminates the two backing tables; the creator never
    sees this — it drives which of ``file`` / ``link`` is populated.
    """

    kind: str  # 'file' | 'link'
    id: str
    title: str
    description: str | None = None
    folder_id: str | None = None
    used_in_count: int = 0
    file: LibraryFileInfo | None = None
    link: LibraryLinkInfo | None = None
    created_at: datetime
    updated_at: datetime


class LibraryListResponse(BaseModel):
    items: list[LibraryItem]
    total: int
    limit: int
    offset: int
    # Always returned so the sidebar can render without a second
    # round trip. Cheap — one query per Collective.
    folders: list[LibraryFolderResponse] = []


# ---------------------------------------------------------------------------
# Pathways
# ---------------------------------------------------------------------------

class PathwayCreateRequest(BaseModel):
    title: str
    slug: str | None = None
    description: str | None = None
    practice_body: str | None = None
    status: str = "draft"
    is_sequential: bool = True
    access_type: str = "free"
    price_cents: int | None = None
    # Free / included pathways don't carry a currency; the frontend
    # explicitly sends null for these, and the `pathways.currency`
    # column is nullable in the DB.
    currency: str | None = "AUD"
    billing_interval: str | None = None
    # When True (default), a 🛤 pathway-typed Conversation Channel is
    # created alongside the Pathway. Members are auto-joined by their
    # active Enrollment through the permissions layer.
    #: Deprecated and ignored. Conversations channels are created and
    #: managed only in Creator Studio → Conversations → Channels. Still
    #: accepted so an older client does not 422; see the note in the
    #: create handler.
    create_channel: bool = True

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Title is required.")
        return v

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        if v not in ("draft", "active", "coming_soon", "archived"):
            raise ValueError("Invalid status.")
        return v

    @field_validator("access_type")
    @classmethod
    def validate_access_type(cls, v: str) -> str:
        # ``included_with_offer`` was missing here while the update
        # validator accepted it, so a creator choosing "Payment Option
        # access" on a *new* Pathway got a 422 from a choice the form
        # offered them. Live since Stage 0 (50dc1db), and invisible
        # because every test for that access type builds the row
        # directly instead of posting to this route.
        if v not in (
            "free", "included", "included_with_offer",
            "one_time", "subscription",
        ):
            raise ValueError("Invalid access type.")
        return v


class PathwayUpdateRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    practice_body: str | None = None
    status: str | None = None
    is_sequential: bool | None = None
    access_type: str | None = None
    pricing_mode: str | None = None
    price_cents: int | None = None
    currency: str | None = None
    # Stage 2B — is the saved price an active offer? Accepted only
    # while the Stage 2B gate is open; with the gate shut the column is
    # a maintained mirror of pricing_mode + access_type + price, so
    # honouring a creator's value here would be overwritten moments
    # later and is refused instead of silently ignored.
    direct_purchase_enabled: bool | None = None
    billing_interval: str | None = None
    cover_image_url: str | None = None
    pathway_type: str | None = None
    #: Who may *discover* this Pathway — ``public`` or ``members``. A
    #: separate question from ``access_type``, which decides who may
    #: open a step. Validated against the one vocabulary in
    #: ``spaces.pathway_visibility`` rather than a second list here.
    visibility: str | None = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str | None) -> str | None:
        if v is not None and v not in ("draft", "active", "coming_soon", "archived"):
            raise ValueError("Invalid status.")
        return v

    @field_validator("visibility")
    @classmethod
    def validate_visibility(cls, v: str | None) -> str | None:
        if v is None:
            return None
        from app.spaces import pathway_visibility
        try:
            return pathway_visibility.validate_visibility(v)
        except pathway_visibility.PathwayVisibilityError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("access_type")
    @classmethod
    def validate_access_type(cls, v: str | None) -> str | None:
        if v is not None and v not in ("free", "included", "one_time", "subscription", "included_with_offer"):
            raise ValueError("Invalid access type.")
        return v

    @field_validator("pricing_mode")
    @classmethod
    def validate_pricing_mode(cls, v: str | None) -> str | None:
        if v is not None and v not in ("legacy", "payment_options"):
            raise ValueError("pricing_mode must be 'legacy' or 'payment_options'.")
        return v

    @field_validator("pathway_type")
    @classmethod
    def validate_pathway_type(cls, v: str | None) -> str | None:
        if v is not None and v not in ("guided_experience", "knowledge_guide"):
            raise ValueError(
                "pathway_type must be 'guided_experience' or 'knowledge_guide'."
            )
        return v


class PathwayResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    slug: str
    title: str
    description: str | None
    practice_body: str | None = None
    cover_image_url: str | None = None
    status: str
    access_type: str = "free"
    pricing_mode: str = "legacy"
    price_cents: int | None = None
    # Stage 2B — whether the saved price is an active offer. While the
    # gate is shut this is a mirror of the three columns above, so the
    # editor can read it without branching on the gate.
    direct_purchase_enabled: bool = False
    # Stage 2B gate, mirrored so the editor knows whether the control
    # above is live. With it off the editor keeps presenting access as
    # a single exclusive choice, which is what the API still enforces.
    multiple_purchase_options_enabled: bool = False
    currency: str = "AUD"
    billing_interval: str | None = None
    is_sequential: bool
    pathway_type: str = "guided_experience"
    #: Who may discover it. Always serialised so the editor renders the
    #: Pathway's real state rather than a client-side guess; defaulted
    #: for any row read before migration 191 landed.
    visibility: str = "public"
    position: int
    step_count: int = 0
    updated_at: datetime | None = None
    created_at: datetime


class ReorderRequest(BaseModel):
    ids: list[str]


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

class SectionCreateRequest(BaseModel):
    title: str
    banner_image_url: str | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Title is required.")
        if len(v) > 200:
            raise ValueError("Title must be 200 characters or fewer.")
        return v


class SectionUpdateRequest(BaseModel):
    title: str | None = None
    banner_image_url: str | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.strip()
            if not v:
                raise ValueError("Title cannot be empty.")
        return v


class SectionResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    pathway_id: str
    title: str
    position: int
    banner_image_url: str | None = None
    created_at: datetime


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

class StepCreateRequest(BaseModel):
    title: str
    slug: str | None = None
    content_type: str = "text"
    content_body: str | None = None
    content_url: str | None = None
    estimated_minutes: int | None = None
    is_required: bool = True
    section_id: str | None = None
    reflection_enabled: bool = True
    discussion_enabled: bool = True
    banner_image_url: str | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Title is required.")
        return v

    @field_validator("content_type")
    @classmethod
    def validate_content_type(cls, v: str) -> str:
        if v not in ("text", "video", "reflection", "exercise", "audio"):
            raise ValueError("Invalid content type.")
        return v


_VALID_RELEASE_TYPES = {
    "immediate", "days_after_enrollment", "fixed_date", "after_previous", "manual",
}
_VALID_PREVIOUS_STATES = {"completed", "started"}


class StepUpdateRequest(BaseModel):
    title: str | None = None
    content_type: str | None = None
    content_body: str | None = None
    content_url: str | None = None
    estimated_minutes: int | None = None
    is_required: bool | None = None
    section_id: str | None = None
    reflection_enabled: bool | None = None
    discussion_enabled: bool | None = None
    banner_image_url: str | None = None
    # Drip scheduling — see app.services.pathway_release for the rules.
    release_type: str | None = None
    release_offset_days: int | None = None
    release_at: datetime | None = None
    release_timezone: str | None = None
    release_previous_state: str | None = None
    #: ``'draft'`` or ``'published'`` — the explicit Publish / Return
    #: to draft action. Sent on its own by those buttons and by nothing
    #: else: the step editor saves content without it, so editing a
    #: published step never republishes it and editing a draft never
    #: publishes it by accident.
    publication_status: str | None = None

    @field_validator("content_type")
    @classmethod
    def validate_content_type(cls, v: str | None) -> str | None:
        if v is not None and v not in ("text", "video", "reflection", "exercise", "audio"):
            raise ValueError("Invalid content type.")
        return v

    @field_validator("publication_status")
    @classmethod
    def validate_publication_status(cls, v: str | None) -> str | None:
        if v is None:
            return None
        from app.spaces.step_visibility import (
            StepPublicationError,
            validate_publication_status,
        )
        try:
            return validate_publication_status(v)
        except StepPublicationError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("release_type")
    @classmethod
    def validate_release_type(cls, v: str | None) -> str | None:
        if v is not None and v not in _VALID_RELEASE_TYPES:
            raise ValueError("Invalid release type.")
        return v

    @field_validator("release_previous_state")
    @classmethod
    def validate_release_previous_state(cls, v: str | None) -> str | None:
        if v is not None and v not in _VALID_PREVIOUS_STATES:
            raise ValueError("Invalid release_previous_state.")
        return v


class StepResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    slug: str
    title: str
    content_type: str
    content_body: str | None
    content_url: str | None
    estimated_minutes: int | None
    is_required: bool
    position: int
    section_position: int | None = None
    section_id: str | None = None
    reflection_enabled: bool = True
    discussion_enabled: bool = True
    banner_image_url: str | None = None
    # Drip scheduling — echoed so the editor form can populate itself.
    release_type: str = "immediate"
    release_offset_days: int | None = None
    release_at: datetime | None = None
    release_timezone: str | None = None
    release_previous_state: str = "completed"
    #: ``'draft'`` or ``'published'``. The builder reads it to mark the
    #: row and to decide which action to offer.
    publication_status: str = "draft"


class PublishAllStepsResponse(BaseModel):
    """What "Publish all draft steps" did.

    ``published_count`` is what was actually published, read from the
    rows rather than from what the client believed — a creator who
    published one step in another tab first should be told two, not
    three. ``pathway_status`` is echoed back so the caller can see,
    from the response itself, that publishing the steps did not
    publish the Pathway.
    """

    published_count: int
    pathway_status: str


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

class RecurrenceRequest(BaseModel):
    """Describes a weekly recurrence pattern for bulk event creation."""
    pattern: str = "weekly"  # only "weekly" supported for now
    days_of_week: list[int]  # 0=Mon, 1=Tue, ..., 6=Sun
    series_label: str | None = None
    end_after_n: int | None = None       # stop after N total occurrences
    repeat_until: datetime | None = None  # stop on/before this date

    @field_validator("pattern")
    @classmethod
    def validate_pattern(cls, v: str) -> str:
        if v not in ("weekly",):
            raise ValueError("Only 'weekly' recurrence is supported.")
        return v

    @field_validator("days_of_week")
    @classmethod
    def validate_days(cls, v: list[int]) -> list[int]:
        for d in v:
            if d < 0 or d > 6:
                raise ValueError("days_of_week values must be 0 (Mon) to 6 (Sun).")
        if not v:
            raise ValueError("At least one day of the week is required.")
        return sorted(set(v))


class BulkEventCreateResponse(BaseModel):
    """Response for POST /events/bulk.

    Historically returned ``series_id`` which meant "the recurrence
    UUID stamped on every row generated together" — NOT the semantic
    Gathering Series introduced in migration 105. To avoid confusion
    (an Event now has two very different id-shaped things called
    "series"), the recurrence UUID is exposed under the clearer name
    ``recurrence_series_id``. The legacy ``series_id`` field is kept
    on the wire so existing frontend callers don't break, and returns
    the same value; new callers should read ``recurrence_series_id``.

    Deprecation: remove ``series_id`` once no consumer reads it. The
    current bulk POST caller (``frontend/.../events/EventForm.tsx``)
    ignores the field entirely, so removal is safe as soon as any
    future consumer is confirmed to be on the new name.
    """

    created_count: int
    # New canonical name. Same value as ``series_id`` below.
    recurrence_series_id: str
    # Deprecated alias — historical field name. Kept only so callers
    # that read it don't break silently. Will be removed once every
    # consumer has migrated to ``recurrence_series_id``.
    series_id: str


#: Width of ``events.venue_locality`` (migration 114). Stated here so
#: the schema bound, the editor's input cap and the column cannot drift.
VENUE_LOCALITY_MAX = 160


class EventCreateRequest(BaseModel):
    title: str
    description: str | None = None
    starts_at: datetime
    ends_at: datetime | None = None
    # Legacy `location_type` is preserved for the older UI + iCal
    # generator. New surfaces should send `attendance_format` +
    # `venue_*` / `location_url` instead.
    location_type: str = "zoom"
    location_url: str | None = None
    recording_url: str | None = None
    is_published: bool = False
    is_public: bool = False
    requires_booking: bool = False
    capacity: int | None = None
    #: Presentation only — see ``Event.show_remaining_publicly``. Default
    #: True so a client that omits the field keeps the behaviour every
    #: existing Gathering has.
    show_remaining_publicly: bool = True
    #: "Notify Collective members about this Gathering". Default
    #: True; read only at first publication, so carrying True
    #: through a fortnight of draft edits announces nothing.
    notify_members: bool = True
    booking_closes_at: datetime | None = None
    booking_note: str | None = None
    thumbnail_url: str | None = None
    recurrence: RecurrenceRequest | None = None
    # Gatherings 2.0 vocabulary — see services/gathering_types.py.
    gathering_type: str = "other"
    attendance_format: str = "online"
    venue_name: str | None = None
    venue_address: str | None = None
    #: Public location. Bounded to the column width so an over-long
    #: value is a field-scoped 422 rather than a DataError surfacing
    #: as a 500 — the editor caps its input at the same number.
    venue_locality: str | None = Field(
        default=None, max_length=VENUE_LOCALITY_MAX,
    )
    access_instructions: str | None = None
    booking_access_type: str = "included_with_collective"
    booking_required_pathway_id: str | None = None
    # Standalone paid Gatherings (booking_access_type='paid_separately').
    # Draft-safe (nullable) — validation that publish requires both is
    # applied server-side, not by field-level required.
    ticket_price_cents: int | None = None
    ticket_currency: str | None = None
    # When True (default), a 📅 gathering-typed Conversation Channel is
    # created alongside the Event. Confirmed attendees are auto-joined
    # by their EventBooking through the permissions layer. For bulk
    # (recurring) creation this flag is ignored — the series shares
    # a single channel via the series-level flag if we add one later.
    #: Deprecated and ignored. Conversations channels are created and
    #: managed only in Creator Studio → Conversations → Channels. Still
    #: accepted so an older client does not 422; see the note in the
    #: create handler.
    create_channel: bool = True
    # Optional semantic Gathering Series membership. Distinct from
    # the low-level ``recurrence_series_id`` bulk-create tag: an
    # Event can belong to a Series without being bulk-created, and a
    # bulk-created batch can now be assigned to an existing Series
    # instead of getting a fresh recurrence UUID with no semantic
    # meaning. Nullable — an Event may live outside any Series.
    series_id: str | None = None

    @field_validator("location_type")
    @classmethod
    def validate_location_type(cls, v: str) -> str:
        if v not in ("zoom", "in_person", "async_recorded"):
            raise ValueError("Invalid location type.")
        return v

    @field_validator("gathering_type")
    @classmethod
    def _validate_gathering_type(cls, v: str) -> str:
        from app.services.gathering_types import GATHERING_TYPE_VALUES
        if v not in GATHERING_TYPE_VALUES:
            raise ValueError("Invalid gathering type.")
        return v

    @field_validator("attendance_format")
    @classmethod
    def _validate_attendance_format(cls, v: str) -> str:
        from app.services.gathering_types import ATTENDANCE_FORMAT_VALUES
        if v not in ATTENDANCE_FORMAT_VALUES:
            raise ValueError("Invalid attendance format.")
        return v

    @field_validator("booking_access_type")
    @classmethod
    def _validate_access_type(cls, v: str) -> str:
        from app.services.gathering_types import normalise_access_type, ACCESS_TYPE_VALUES
        normalised = normalise_access_type(v)
        if normalised not in ACCESS_TYPE_VALUES:
            raise ValueError("Invalid access type.")
        return normalised

    @field_validator("description")
    @classmethod
    def _sanitize_description(cls, v: str | None) -> str | None:
        """The authoritative boundary for formatted description HTML.

        At the schema rather than in each handler, so create, update
        and bulk-create are all covered by one rule and a new write
        path cannot forget it. The editor constrains what a creator
        can produce; this constrains what the API will store.
        """
        from app.services.rich_text import sanitize_rich_text

        return sanitize_rich_text(v)


class EventThumbnailReferenceRequest(BaseModel):
    """Point a Gathering's header at an already-existing image — a
    Media Library asset, or an external URL. ``None`` removes it.
    Distinct from the multipart upload request: there is no file here,
    by design — see ``routes.set_event_thumbnail_reference``."""

    thumbnail_url: str | None = None


class EventUpdateRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    location_type: str | None = None
    location_url: str | None = None
    recording_url: str | None = None
    is_published: bool | None = None
    is_public: bool | None = None
    requires_booking: bool | None = None
    capacity: int | None = None
    #: None = not supplied, leave as-is. A PATCH that omits this must
    #: not silently re-reveal a count the creator hid.
    show_remaining_publicly: bool | None = None
    #: None = not supplied, leave as-is.
    notify_members: bool | None = None
    booking_closes_at: datetime | None = None
    booking_note: str | None = None
    thumbnail_url: str | None = None
    gathering_type: str | None = None
    attendance_format: str | None = None
    venue_name: str | None = None
    venue_address: str | None = None
    #: See the note on ``EventCreateRequest``.
    venue_locality: str | None = Field(
        default=None, max_length=VENUE_LOCALITY_MAX,
    )
    access_instructions: str | None = None
    booking_access_type: str | None = None
    booking_required_pathway_id: str | None = None
    # Standalone paid Gatherings — nullable on update; edit-lock and
    # publish validation are enforced in the route handler.
    ticket_price_cents: int | None = None
    ticket_currency: str | None = None
    # Attach / detach this Event from a Gathering Series. The handler
    # uses ``model_fields_set`` to distinguish "field omitted" from
    # "explicitly null" so a caller can detach an Event without
    # accidentally clearing the field via a partial update elsewhere.
    series_id: str | None = None

    @field_validator("location_type")
    @classmethod
    def validate_location_type(cls, v: str | None) -> str | None:
        if v is not None and v not in ("zoom", "in_person", "async_recorded"):
            raise ValueError("Invalid location type.")
        return v

    @field_validator("gathering_type")
    @classmethod
    def _validate_gathering_type(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from app.services.gathering_types import GATHERING_TYPE_VALUES
        if v not in GATHERING_TYPE_VALUES:
            raise ValueError("Invalid gathering type.")
        return v

    @field_validator("attendance_format")
    @classmethod
    def _validate_attendance_format(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from app.services.gathering_types import ATTENDANCE_FORMAT_VALUES
        if v not in ATTENDANCE_FORMAT_VALUES:
            raise ValueError("Invalid attendance format.")
        return v

    @field_validator("booking_access_type")
    @classmethod
    def _validate_access_type(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from app.services.gathering_types import normalise_access_type, ACCESS_TYPE_VALUES
        normalised = normalise_access_type(v)
        if normalised not in ACCESS_TYPE_VALUES:
            raise ValueError("Invalid access type.")
        return normalised

    @field_validator("description")
    @classmethod
    def _sanitize_description(cls, v: str | None) -> str | None:
        """The authoritative boundary for formatted description HTML.

        At the schema rather than in each handler, so create, update
        and bulk-create are all covered by one rule and a new write
        path cannot forget it. The editor constrains what a creator
        can produce; this constrains what the API will store.
        """
        from app.services.rich_text import sanitize_rich_text

        return sanitize_rich_text(v)


class EventResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    title: str
    description: str | None
    #: None while a duplicated Gathering is still a dateless draft.
    starts_at: datetime | None
    ends_at: datetime | None
    location_type: str
    location_url: str | None
    recording_url: str | None
    is_published: bool
    is_public: bool = False
    requires_booking: bool = False
    capacity: int | None = None
    show_remaining_publicly: bool = True
    notify_members: bool = True
    booking_closes_at: datetime | None = None
    booking_note: str | None = None
    booked_count: int = 0
    attended_count: int = 0
    no_show_count: int = 0
    thumbnail_url: str | None = None
    status: str = "active"
    recurrence_series_id: str | None = None
    recurrence_label: str | None = None
    recurrence_index: int | None = None
    recurrence_total: int | None = None
    # Semantic Gathering Series membership (see migration 105).
    series_id: str | None = None
    gathering_type: str = "other"
    attendance_format: str = "online"
    venue_name: str | None = None
    venue_address: str | None = None
    venue_locality: str | None = None
    access_instructions: str | None = None
    booking_access_type: str = "included_with_collective"
    booking_required_pathway_id: str | None = None
    # Standalone paid Gatherings — always present on the wire (null for
    # non-paid access types) so the creator UI doesn't need to branch.
    ticket_price_cents: int | None = None
    ticket_currency: str | None = None
    # Ticket-sales aggregate, computed by `services/ticket_summary.py`.
    # Null for non-paid Gatherings to keep the payload small.
    ticket_sales: "TicketSalesSummaryOut | None" = None
    created_at: datetime


class TicketSalesSummaryOut(BaseModel):
    """Creator-facing aggregate for a standalone paid Gathering.

    Mirror of `services.ticket_summary.TicketSalesSummary`. Never contains
    Stripe internal identifiers or per-attendee data.
    """
    status: str
    paid_ticket_count: int = 0
    complimentary_count: int = 0
    confirmed_booking_count: int = 0
    active_hold_count: int = 0
    remaining_capacity: int | None = None
    gross_ticket_revenue_cents: int = 0
    revenue_currency: str | None = None
    has_completed_ticket_sales: bool = False
    has_active_payment_holds: bool = False
    sales_enabled: bool = False
    # Stage 3 — whether this Gathering may be included in a Payment
    # Option. Distinct from ``sales_enabled``, which is about its own
    # ticket; the editor shows different guidance for each.
    payment_option_gatherings_enabled: bool = False
    stripe_mode: str = "test"


class BookedMemberItem(BaseModel):
    booking_id: str
    user_id: str
    name: str | None
    email: str
    booked_at: datetime
    status: str
    source: str | None = None
    note: str | None = None
    attendance_status: str | None = None
    attendance_marked_at: datetime | None = None
    credits_used: int = 0
    access_pass_id: str | None = None
    # Stage 3 additions — creator-facing, DB-authoritative labelling for
    # standalone paid Gatherings. Non-paid Gatherings still get an
    # access_source label ("Included" / "Creator added" / etc.) but
    # amount_paid_cents/currency/purchased_at stay null.
    access_source: str = "Complimentary"
    amount_paid_cents: int | None = None
    currency: str | None = None
    purchased_at: datetime | None = None


class ManualBookingRequest(BaseModel):
    user_id: str
    note: str | None = None
    use_pass: bool = False          # if True: find active pass, enforce caps, deduct credit
    access_pass_id: str | None = None  # optional: use specific pass; auto-detected if omitted


class MemberActivePassOut(BaseModel):
    pass_id: str
    option_name: str | None
    pathway_title: str | None
    total_credits: int | None
    used_credits: int
    remaining_credits: int | None
    credits_per_week: int | None
    valid_from: str | None = None  # ISO date string
    valid_until: str | None = None  # ISO date string
    status: str


class RecurringBookingRequest(BaseModel):
    event_ids: list[str]
    use_pass: bool = True
    access_pass_id: str | None = None
    note: str | None = None


class RecurringBookingItem(BaseModel):
    event_id: str
    event_title: str
    starts_at: str
    booking_id: str | None = None
    status: str  # "booked" | "skipped"
    reason: str | None = None


class PassSummary(BaseModel):
    pass_id: str
    option_name: str | None
    total_credits: int | None
    used_credits: int
    remaining_credits: int | None
    credits_per_week: int | None


class RecurringBookingResponse(BaseModel):
    booked: list[RecurringBookingItem]
    skipped: list[RecurringBookingItem]
    pass_summary: PassSummary | None = None


class AttendanceUpdateRequest(BaseModel):
    status: str  # 'attended' | 'no_show' | 'pending'


class CreatorMemberItem(BaseModel):
    id: str
    display_name: str
    email: str
    space_role: str
    joined_at: datetime
    is_creator: bool = False


class MemberBookingItem(BaseModel):
    booking_id: str
    event_id: str
    event_title: str
    event_starts_at: datetime
    event_location_type: str
    booking_status: str
    attendance_status: str | None = None
    booked_at: datetime


class RemoveMemberRequest(BaseModel):
    """What the creator decided when removing somebody.

    ``reason`` is required: a removal with no recorded reason is the
    state this release exists to leave behind. ``rejoin_blocked`` is a
    separate, explicit decision — no reason implies it, which is why it
    is not derived from ``reason`` here or anywhere else.

    ``note`` is optional for an ordinary removal and **required for a
    block**, validated below rather than only in the service so the
    creator gets a field-level error rather than a 500.
    """

    reason: str
    note: str | None = None
    rejoin_blocked: bool = False
    #: Set by the client only after the creator has been shown, and has
    #: acknowledged, that an instalment plan will keep billing. Without
    #: it an urgent removal of somebody mid-plan is refused, so the
    #: warning cannot be skipped by a scripted call.
    acknowledge_active_payment_plan: bool = False

    @field_validator("reason")
    @classmethod
    def _valid_reason(cls, v: str) -> str:
        from app.services.membership_removal import REMOVAL_REASONS

        if v not in REMOVAL_REASONS:
            raise ValueError(f"reason must be one of: {REMOVAL_REASONS}")
        return v

    @field_validator("note")
    @classmethod
    def _trim_note(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @model_validator(mode="after")
    def _block_needs_explanation(self) -> "RemoveMemberRequest":
        if self.rejoin_blocked and not (self.note or "").strip():
            raise ValueError(
                "Blocking future membership requires a written explanation.",
            )
        return self


class RemoveMemberResponse(BaseModel):
    removed: bool
    rejoin_blocked: bool
    #: True when the removal went ahead with money still outstanding.
    #: The creator was warned and acknowledged it; this is the receipt,
    #: and the reason the UI must not call the removal financially
    #: settled.
    payment_action_required: bool = False
    #: How many of the member's payment plans are still live after the
    #: removal — either Stripe refused the cancellation, or the plan's
    #: grants could not be read so it was deliberately not touched.
    #:
    #: Only ever non-zero on a behavioural removal: a routine one is
    #: refused while this is outstanding, so it never reaches a
    #: response. Zero is the normal case and must stay distinguishable
    #: from it, which is why there is a count here and not just a flag.
    payment_plans_not_cancelled: int = 0
    #: The sentence to show when the above is non-zero, and ``None``
    #: otherwise so a UI cannot render a warning about nothing. Built
    #: server-side because the difference between "we could not cancel"
    #: and "we could not check" is a financial statement, not copy.
    payment_action_message: str | None = None


class RemovedMemberItem(BaseModel):
    """One removed person, for the creator's Removed People view.

    Caretaker-only. ``note`` in particular is never serialised to a
    member-facing surface.
    """

    user_id: str
    display_name: str
    email: str
    removal_kind: str | None
    removal_reason: str | None
    note: str | None
    rejoin_blocked: bool
    #: **Audit.** This removal was taken while a plan was collecting and
    #: the creator acknowledged it. Immutable — it happened, and stays
    #: true whatever becomes of the plan.
    payment_action_required: bool
    #: **Live state.** Whether money is still outstanding *now* —
    #: derived from ``purchase_plans``, not stored, so it cannot drift
    #: and needs no clearing. False once every live plan has been
    #: cancelled (by creator or admin), completed, or failed. A failed
    #: cancellation leaves the plan live and so leaves this True.
    payment_action_outstanding: bool = False
    #: The plan to take the creator to, when something is outstanding.
    live_payment_plan_id: str | None = None
    removed_at: datetime | None
    removed_by_display_name: str | None = None
    #: Whether the ordinary Join / purchase route would let them back.
    may_rejoin: bool = False


class RejoinPolicyRequest(BaseModel):
    """Impose or lift a rejoin block on an already-removed person."""

    rejoin_blocked: bool
    note: str | None = None

    @field_validator("note")
    @classmethod
    def _trim(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return v.strip() or None

    @model_validator(mode="after")
    def _block_needs_explanation(self) -> "RejoinPolicyRequest":
        if self.rejoin_blocked and not (self.note or "").strip():
            raise ValueError(
                "Blocking future membership requires a written explanation.",
            )
        return self


class RejoinPolicyResponse(BaseModel):
    rejoin_blocked: bool


class AddMemberRequest(BaseModel):
    email: str
    first_name: str | None = None
    last_name: str | None = None
    name: str | None = None          # legacy / fallback
    role: str = "learner"
    note: str | None = None
    payment_option_id: str | None = None
    payment_status: str = "unpaid"


class AddMemberResponse(BaseModel):
    result: str  # 'added_as_member' | 'pending_invite_created' | 'already_member' | 'invite_already_pending'
    message: str


# ---------------------------------------------------------------------------
# Community
# ---------------------------------------------------------------------------

class PostCreateRequest(BaseModel):
    post_type: str = "announcement"
    title: str | None = None
    body: str
    is_pinned: bool = False
    image_url: str | None = None

    @field_validator("post_type")
    @classmethod
    def validate_post_type(cls, v: str) -> str:
        if v not in ("prompt", "reflection", "discussion", "announcement"):
            raise ValueError("Invalid post type.")
        return v

    @field_validator("body")
    @classmethod
    def validate_body(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Body is required.")
        return v


_VALID_POST_TYPES = {
    "reflection", "question", "poll", "announcement", "celebration", "share",
    # Legacy — round-trip cleanly.
    "prompt", "discussion",
}


class PostUpdateRequest(BaseModel):
    post_type: str | None = None
    title: str | None = None
    body: str | None = None
    is_pinned: bool | None = None
    image_url: str | None = None
    # Community Phase 2 — reschedule support. `scheduled_for=None` on an
    # already-scheduled post transitions it back to immediate publication;
    # a datetime in the future keeps / updates the schedule.
    scheduled_for: datetime | None = None
    scheduling_timezone: str | None = None

    @field_validator("post_type")
    @classmethod
    def validate_post_type(cls, v: str | None) -> str | None:
        if v is not None and v not in _VALID_POST_TYPES:
            raise ValueError("Invalid post type.")
        return v

    @field_validator("body")
    @classmethod
    def validate_body(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.strip()
            if not v:
                raise ValueError("Body cannot be empty.")
        return v


class PostManageResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    post_type: str
    title: str | None
    body: str
    image_url: str | None = None
    is_pinned: bool
    is_visible: bool
    created_at: datetime
    author_name: str = ""
    # Community Phase 2 — scheduling state, so the creator UI can render
    # scheduled cards without a second lookup.
    publication_status: str = "published"
    scheduled_for: datetime | None = None
    scheduling_timezone: str | None = None
    published_at: datetime | None = None
    # Channels — surfaced so the Queue timeline can label rows by
    # destination Channel and flag archived-destination rows.
    channel_id: str | None = None
    channel_slug: str | None = None
    channel_name: str | None = None
    channel_archived: bool = False


# ---------------------------------------------------------------------------
# Step Resources
# ---------------------------------------------------------------------------

class StepResourceCreateRequest(BaseModel):
    title: str
    description: str | None = None
    resource_type: str = "link"
    url: str

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Title is required.")
        return v

    @field_validator("resource_type")
    @classmethod
    def validate_resource_type(cls, v: str) -> str:
        if v not in ("video", "audio", "link"):
            raise ValueError("Invalid resource type. For links use: video, audio, or link.")
        return v

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("URL is required.")
        return v


class StepResourceUpdateRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    url: str | None = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.strip()
            if not v:
                raise ValueError("URL cannot be empty.")
        return v


class StepResourceResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    resource_type: str
    title: str
    description: str | None
    url: str | None
    file_name: str | None
    file_size: int | None
    mime_type: str | None
    position: int
    is_downloadable: bool
    created_at: datetime


# ---------------------------------------------------------------------------
# Space Invitations
# ---------------------------------------------------------------------------

class InvitationCreateRequest(BaseModel):
    email: str
    first_name: str | None = None
    last_name: str | None = None
    name: str | None = None          # legacy / fallback
    role: str = "learner"
    note: str | None = None
    payment_option_id: str | None = None
    payment_status: str = "unpaid"

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        v = v.strip().lower()
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", v):
            raise ValueError("Enter a valid email address.")
        return v

    @field_validator("role")
    @classmethod
    def validate_role(cls, v: str) -> str:
        if v not in ("learner", "moderator", "creator"):
            raise ValueError("Invalid role. Must be learner, moderator, or creator.")
        return v

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.strip() or None
        return v


class InvitationResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    space_id: str
    email: str
    name: str | None
    role: str
    note: str | None
    invited_by_id: str
    token: str
    payment_option_id: str | None = None
    payment_option_name: str | None = None
    payment_status: str = "unpaid"
    sent_at: datetime | None = None
    created_at: datetime


class AccessRequestOut(BaseModel):
    id: str
    space_id: str
    user_id: str
    user_display_name: str
    user_email: str
    status: str                # pending | approved | declined
    message: str | None
    created_at: datetime
    #: Approved and not yet admitted — whether or not a fee is owed.
    #:
    #: Read from ``admitted_at``, so it stays true when a creator makes
    #: membership free while somebody is approved and waiting. Before
    #: that column existed the fee was the only signal, and turning it
    #: off removed the person from this list entirely.
    awaiting_admission: bool = False
    #: Approved, and not a member yet because the fee is unpaid.
    #:
    #: Stage 5A.4d. On a paid Collective, approval establishes
    #: eligibility to join and stops — so the person neither remains in
    #: the pending queue nor appears in Members, and before this field
    #: existed they simply vanished from the creator's view at the
    #: moment the creator acted. The flag is what lets the list show
    #: them as waiting on payment rather than silently dropping them.
    #:
    #: Computed per row at read time, never stored: it is the
    #: conjunction of a persisted ``approved`` status and two facts that
    #: can change without this row changing — whether the Collective
    #: charges, and whether they have since taken a place. A column
    #: would be wrong the moment either moved.
    awaiting_payment: bool = False


# ---------------------------------------------------------------------------
# Media Library
# ---------------------------------------------------------------------------

class MediaAssetResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    space_id: str
    uploaded_by_user_id: str
    title: str
    description: str | None
    alt_text: str | None = None
    tags: str | None = None
    original_filename: str
    stored_filename: str
    storage_path: str
    file_url: str
    mime_type: str
    media_type: str
    file_size_bytes: int
    extension: str
    status: str
    # Unified Library folder — nullable ("All items").
    folder_id: str | None = None
    usage_count: int = 0
    created_at: datetime
    updated_at: datetime


class MediaAssetUpdateRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    alt_text: str | None = None
    tags: str | None = None
    # Unified Library folder. Explicit ``null`` moves the asset to
    # "All items"; omitting the field leaves the folder unchanged.
    # The handler uses ``model_fields_set`` to distinguish "not sent"
    # from "sent as null".
    folder_id: str | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str | None) -> str | None:
        if v is not None:
            v = v.strip()
            if not v:
                raise ValueError("Title cannot be empty.")
            if len(v) > 300:
                raise ValueError("Title must be 300 characters or fewer.")
        return v


class MediaUsageReference(BaseModel):
    """One place where a media asset is referenced."""
    kind: str  # "step_block_image" | "step_block_audio" | "step_block_file" | "about_block_image" | "about_block_audio" | "about_block_file" | "pathway_cover" | "step_banner"
    pathway_id: str | None = None
    pathway_title: str | None = None
    pathway_slug: str | None = None
    step_id: str | None = None
    step_title: str | None = None
    step_slug: str | None = None
    label: str | None = None  # human-readable description of the location


class MediaUsageResponse(BaseModel):
    media_id: str
    references: list[MediaUsageReference]


# ---------------------------------------------------------------------------
# Step Blocks
# ---------------------------------------------------------------------------

VALID_BLOCK_TYPES = (
    "heading", "text", "image", "video_embed", "audio",
    "file_download", "link", "reflection_prompt", "exercise", "callout", "divider",
    "embed", "button", "resource", "columns",
)

# Soft container palette keys. NULL = no container. Must mirror the
# frontend palette in `frontend/src/lib/calloutPalette.ts`.
VALID_CONTAINER_STYLES = (
    "teal", "gold", "blue", "rose", "sage", "grey", "lilac", "orange",
)


_PALETTE_ROLE_PATTERN = re.compile(r"^palette:(primary|secondary|accent|background)$")
_CUSTOM_HEX_PATTERN = re.compile(r"^custom:#[0-9a-fA-F]{6}$")


def _validate_container_style(v: str | None) -> str | None:
    """Accept the three storage flavours the frontend picker emits:

      * ``None`` / empty → clears any existing container style
      * ``palette:<role>`` where role ∈ primary|secondary|accent|background
        → resolved against the collective palette at render time
      * ``custom:#RRGGBB`` → literal hex; preserved verbatim across
        palette changes
      * one of the eight legacy fixed keys (teal|gold|blue|rose|sage|
        grey|lilac|orange) → kept for back-compat with pre-migration
        rows that still hold these values

    A prior version of this validator accepted only the legacy set,
    which silently 422'd every new palette-driven selection and left
    the block's container_style untouched on the server (the autosave
    handler swallows the error). See docs/container-style.md and the
    calloutPalette resolver on the frontend for the encoding contract.
    """
    if v is None or v == "":
        return None
    if v in VALID_CONTAINER_STYLES:
        return v
    if _PALETTE_ROLE_PATTERN.match(v):
        return v
    if _CUSTOM_HEX_PATTERN.match(v):
        return v
    raise ValueError(
        "Invalid container style. Expected one of "
        f"{', '.join(VALID_CONTAINER_STYLES)}, "
        "'palette:<primary|secondary|accent|background>', "
        "or 'custom:#RRGGBB'."
    )


class BlockMediaInfo(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    title: str
    file_url: str
    media_type: str
    mime_type: str
    original_filename: str


class BlockResourceInfo(BaseModel):
    """Live snapshot of the linked SpaceResource served inside a block response.

    The block itself only stores resource_id; this snapshot is read at request
    time so any edit to the underlying Resource (title, description, status,
    url) immediately flows through to every block that references it.
    """
    model_config = {"from_attributes": True}
    id: str
    title: str
    description: str | None
    resource_type: str
    url: str | None
    file_name: str | None
    status: str
    scope: str


# ``response_enabled`` — Exercise blocks only: whether members get a
# private response area. Deliberately absent from the About-block
# schemas, because ``pathway_about_blocks`` has no such column and
# public About pages must stay non-interactive.
#
# ``heading`` — optional creator-supplied title for media blocks. Its own
# column rather than a reuse of ``label``/``caption``, neither of which
# was free across video, audio and file download; see migration 151.
class StepBlockResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    step_id: str
    block_type: str
    position: int
    content: str | None
    label: str | None
    caption: str | None
    heading: str | None
    response_enabled: bool | None
    embed_url: str | None
    media_asset_id: str | None
    media_asset: BlockMediaInfo | None = None
    resource_id: str | None = None
    resource: BlockResourceInfo | None = None
    container_style: str | None = None
    created_at: datetime
    updated_at: datetime


class StepBlockCreateRequest(BaseModel):
    block_type: str
    position: int | None = None
    content: str | None = None
    label: str | None = None
    caption: str | None = None
    heading: str | None = None
    response_enabled: bool | None = None
    embed_url: str | None = None
    media_asset_id: str | None = None
    resource_id: str | None = None
    container_style: str | None = None

    @field_validator("block_type")
    @classmethod
    def validate_block_type(cls, v: str) -> str:
        if v not in VALID_BLOCK_TYPES:
            raise ValueError(f"Invalid block type. Must be one of: {', '.join(VALID_BLOCK_TYPES)}")
        return v

    @field_validator("container_style")
    @classmethod
    def validate_container_style(cls, v: str | None) -> str | None:
        return _validate_container_style(v)


class StepBlockUpdateRequest(BaseModel):
    content: str | None = None
    label: str | None = None
    caption: str | None = None
    heading: str | None = None
    response_enabled: bool | None = None
    embed_url: str | None = None
    media_asset_id: str | None = None
    resource_id: str | None = None
    container_style: str | None = None

    @field_validator("container_style")
    @classmethod
    def validate_container_style(cls, v: str | None) -> str | None:
        return _validate_container_style(v)


class StepBlockReorderRequest(BaseModel):
    ids: list[str]


# ---------------------------------------------------------------------------
# Pathway About Blocks
# ---------------------------------------------------------------------------

class AboutBlockResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    # ``pathway_id`` is nullable since migration 113 — Series-owned
    # rows carry NULL here and use the polymorphic ``owner_kind`` /
    # ``owner_id`` columns below to identify their owner.
    pathway_id: str | None = None
    owner_kind: str | None = None
    owner_id: str | None = None
    block_type: str
    position: int
    content: str | None
    label: str | None
    caption: str | None
    heading: str | None
    embed_url: str | None
    media_asset_id: str | None
    media_asset: BlockMediaInfo | None = None
    resource_id: str | None = None
    resource: BlockResourceInfo | None = None
    container_style: str | None = None
    created_at: datetime
    updated_at: datetime


class AboutBlockCreateRequest(BaseModel):
    block_type: str
    position: int | None = None
    content: str | None = None
    label: str | None = None
    caption: str | None = None
    heading: str | None = None
    embed_url: str | None = None
    media_asset_id: str | None = None
    resource_id: str | None = None
    container_style: str | None = None

    @field_validator("block_type")
    @classmethod
    def validate_block_type(cls, v: str) -> str:
        if v not in VALID_BLOCK_TYPES:
            raise ValueError(f"Invalid block type. Must be one of: {', '.join(VALID_BLOCK_TYPES)}")
        return v

    @field_validator("container_style")
    @classmethod
    def validate_container_style(cls, v: str | None) -> str | None:
        return _validate_container_style(v)


class AboutBlockUpdateRequest(BaseModel):
    content: str | None = None
    label: str | None = None
    caption: str | None = None
    heading: str | None = None
    embed_url: str | None = None
    media_asset_id: str | None = None
    resource_id: str | None = None
    container_style: str | None = None

    @field_validator("container_style")
    @classmethod
    def validate_container_style(cls, v: str | None) -> str | None:
        return _validate_container_style(v)


class AboutBlockReorderRequest(BaseModel):
    ids: list[str]


# ---------------------------------------------------------------------------
# Member pathway access (Creator Studio People detail panel)
# ---------------------------------------------------------------------------

class MemberPathwayAccessItem(BaseModel):
    """Access state + progress for one pathway, viewed from the creator's perspective."""
    id: str
    slug: str
    title: str
    pathway_status: str          # draft | active | coming_soon | archived
    access_type: str             # free | included | one_time | subscription
    price_cents: int | None
    currency: str
    billing_interval: str | None
    # Derived access fields
    access_state: str            # accessible | locked | coming_soon | draft | archived
    access_label: str            # Free | Included | Purchased | Subscribed | Locked | Coming soon | Draft
    access_source: str | None    # free | included | one_time | subscription | None
    # Progress
    total_steps: int
    completed_steps: int
    progress_pct: int
    last_activity_at: datetime | None
    enrollment_status: str | None  # active | paused | completed | None


# ---------------------------------------------------------------------------
# Creator Billing
# ---------------------------------------------------------------------------

class CreatorPlanOut(BaseModel):
    # Note: `model_config` intentionally omitted — this model is populated
    # explicitly by `_creator_plan_out` in routes.py so the capability
    # fields (which come from app.creator.plan_config, not the DB row)
    # can be merged into the response.

    # DB-backed identity + pricing
    id: str
    name: str
    slug: str
    description: str | None
    monthly_price_cents: int | None  # None for Organisation ("Talk to us")
    currency: str

    # DB-backed numeric limits (legacy fields; capability fields below
    # supersede them where they diverge)
    transaction_fee_basis_points: int | None
    collective_limit: int | None
    pathway_limit: int | None
    media_storage_limit_mb: int | None
    creator_admin_seat_limit: int | None

    # ----- capability record (from app.creator.plan_config) -----
    tagline: str = ""
    positioning: str = ""

    active_collective_limit: int | None = None
    member_allowance_per_collective: int | None = None
    pooled_member_allowance: int | None = None
    caretaker_limit_per_collective: int | None = None
    storage_allowance_mb: int | None = None

    location_scope: str = "atlas_full"
    analytics_level: str = "basic"

    paid_offers_enabled: bool = False
    pathways_enabled: bool = False
    gatherings_enabled: bool = False
    resources_enabled: bool = False
    automations_enabled: bool = False
    commercial_use: bool = False
    approval_required: bool = False
    is_self_service: bool = True
    is_purchasable: bool = True

    card_headline: str = ""
    card_features: list[str] = []


class CreatorSubscriptionOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    status: str
    starts_at: datetime
    ends_at: datetime | None
    stripe_connected: bool = False
    # Lifecycle surface for the Creator Studio Billing UI. Never
    # exposes Stripe subscription/customer ids — those live on
    # ``CreatorSubscription`` for server-side use and stay behind
    # the schema boundary.
    source: str = "manual_grant"       # 'stripe_paid' | 'manual_grant'
    # Why a manual grant was made — one of ``admin.schemas``'
    # ``PLAN_GRANT_REASONS`` ('comp', 'beta', 'migration', …), or None
    # for a ``stripe_paid`` row. Exposed because ``source`` alone cannot
    # tell a complimentary grant from any other administrative one, and
    # the Billing page must not describe free access as a paid
    # subscription. The operator's free-text ``grant_note`` is
    # deliberately NOT exposed — it is internal.
    grant_reason: str | None = None
    current_period_end: datetime | None = None
    cancel_at_period_end: bool = False
    grace_expires_at: datetime | None = None
    # Populated when a Pro → Creator downgrade is scheduled. Frontend
    # uses this to render "Downgrade to {plan_name} scheduled for {date}".
    pending_downgrade_plan_slug: str | None = None
    pending_downgrade_effective_at: datetime | None = None


class CreatorUsage(BaseModel):
    collectives_used: int
    pathways_used: int
    # media_storage_used_mb not yet calculated (requires file-size tracking per asset)
    media_storage_used_mb: int | None


class CreatorPaymentSetup(BaseModel):
    creator_billing_connected: bool   # True when creator's Stripe subscription billing is active
    member_payments_connected: bool   # True when FC platform Stripe is configured for member checkout
    stripe_connect_connected: bool    # True when creator's own Stripe Connect account is set up (Phase 2+)
    stripe_test_mode: bool            # True when platform is using Stripe test keys


class CreatorBillingResponse(BaseModel):
    # Platform Owners (role='admin') are a separate account type: they do not
    # belong to any creator subscription plan and receive `current_plan`,
    # `subscription`, and `available_plans` = None / []. Every other creator
    # either has an active/trialing CreatorSubscription (has_active_plan=True)
    # or is in the "not configured" state (has_active_plan=False) which
    # renders the Creator Studio warning card.
    current_plan: CreatorPlanOut | None = None
    subscription: CreatorSubscriptionOut | None = None
    usage: CreatorUsage
    available_plans: list[CreatorPlanOut] = []
    payment_setup: CreatorPaymentSetup
    is_platform_owner: bool = False
    # Convenience flags for the Creator Studio Billing UI so it doesn't
    # need to re-derive them from current_plan + capability lookup.
    # Platform Owner is treated as "has plan" (commerce works, fee=0).
    has_active_plan: bool = False
    # True iff the current plan's ``PlanCapability.paid_offers_enabled``.
    # Platform Owner is True. Community is False. Creator/Pro/Founding
    # Creator/Organisation are True.
    plan_permits_paid_offers: bool = False


class CreatorSubscribeRequest(BaseModel):
    """Body of ``POST /api/creator/billing/subscribe``."""
    plan_slug: str


class CreatorSubscribeResponse(BaseModel):
    """Response with the Stripe Checkout URL to redirect to."""
    checkout_url: str
    #: When the first paid invoice will be issued, when it is being
    #: deferred to the end of a complimentary term. None means billing
    #: starts on the ordinary Stripe schedule. Can be *later* than the
    #: grant's ``ends_at`` — Stripe requires a trial to begin at least
    #: 48 hours out, and that floor is always resolved forwards so the
    #: creator is never charged before the date they were shown.
    first_billing_at: datetime | None = None


class CreatorBillingPortalResponse(BaseModel):
    portal_url: str


class CreatorInvoiceOut(BaseModel):
    """One Stripe invoice row for Creator Studio Billing History.
    Read-only projection — never carries card / payment-method / PII."""
    id: str
    number: str | None
    created_at: datetime
    period_start: datetime | None
    period_end: datetime | None
    amount_paid_cents: int
    amount_due_cents: int
    currency: str
    status: str
    hosted_invoice_url: str | None
    invoice_pdf: str | None
    description: str | None


class CreatorInvoicesResponse(BaseModel):
    """``GET /api/creator/billing/invoices`` shape. When the creator
    has no Stripe subscription (Founding Creator / Community / no
    plan) the list is empty and ``billed_via_stripe=False`` — the
    frontend then renders the "not applicable" state."""
    invoices: list[CreatorInvoiceOut]
    billed_via_stripe: bool


class CreatorPlanChangeRequest(BaseModel):
    """Body of ``POST /api/creator/billing/upgrade`` +
    ``POST /api/creator/billing/downgrade``."""
    plan_slug: str


class SpaceBillingContextResponse(BaseModel):
    """Per-Space billing context for Creator Studio commerce surfaces.

    Deliberately separates two orthogonal signals:

    * ``viewer_is_platform_admin`` — the CALLER'S role (permission signal).
      Governs admin overrides (refund of paid/held rows, plan cancel on
      any Space, etc.).

    * ``selected_space_is_platform_owned`` — derived from
      ``Space.creator_id IS NULL`` on the RESOLVED Space. Governs the
      account-type card, transaction-fee copy, and payout-note phrasing
      on the Creator Studio Payments received page.

    * ``effective_transaction_fee_basis_points`` — the fee that applies
      to member purchases on THIS Space, resolved from THIS Space's
      creator (via ``services.checkout_orchestration.resolve_fee_context``).
      Zero for platform-owned. Never derived from the viewer's own
      billing identity — an admin viewing another creator's Space sees
      THAT creator's fee, not their own.
    """
    space_id: str
    space_slug: str
    space_name: str
    space_creator_user_id: str | None
    selected_space_is_platform_owned: bool
    # ``None`` when a creator-owned Space's creator has no active
    # CreatorSubscription AND ``CREATOR_PLAN_GUARD_ENABLED`` is on.
    # Creator Studio uses this + ``has_active_plan`` to render the
    # "not configured" state instead of a numeric fee.
    effective_transaction_fee_basis_points: int | None
    effective_currency: str
    viewer_is_platform_admin: bool
    viewer_is_space_owner: bool
    # ``True`` for platform-owned Spaces (no plan needed) OR for a
    # creator-owned Space whose creator has an active/trialing
    # CreatorSubscription. ``False`` = "commercial terms not configured".
    has_active_plan: bool = False
    # ``True`` when the Space's creator plan permits paid offers
    # (Creator / Pro / Founding Creator / Organisation). Community
    # returns False. Platform-owned returns True.
    plan_permits_paid_offers: bool = False


# ---------------------------------------------------------------------------
# Pathway Entitlements (Creator Studio People panel)
# ---------------------------------------------------------------------------

class EntitlementOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    pathway_id: str
    pathway_slug: str
    pathway_title: str
    pathway_status: str
    access_type: str
    source: str               # free | included | manual_grant | one_time_purchase | subscription | admin
    status: str               # active | revoked | expired | cancelled | pending
    starts_at: datetime
    ends_at: datetime | None
    granted_by_name: str | None
    revoked_by_name: str | None
    revoked_at: datetime | None
    notes: str | None
    # Progress (computed)
    total_steps: int
    completed_steps: int
    progress_pct: int
    last_activity_at: datetime | None


class GrantEntitlementRequest(BaseModel):
    pathway_id: str
    notes: str | None = None


class RevokeEntitlementRequest(BaseModel):
    pathway_id: str
    notes: str | None = None


class GrantPassRequest(BaseModel):
    user_id: str
    payment_option_id: str                         # required — auto-populates credits/dates/pathway
    pass_type: str = "term_pass"
    total_credits: int | None = None
    credits_per_week: int | None = None
    valid_from: date | None = None                # defaults to today
    valid_until: date | None = None
    eligible_pathway_id: str | None = None
    source: str = "manual"                         # "manual" | "bank_transfer" | "cash" | "complimentary" | "test"
    notes: str | None = None
    also_grant_pathway_access: bool = True         # create PathwayEntitlement if eligible_pathway_id is set
    record_payment: bool = False
    payment_amount_cents: int | None = None        # only used if record_payment=True


class GrantPassResponse(BaseModel):
    pass_id: str
    entitlement_id: str | None = None
    transaction_id: str | None = None
    message: str


# ---------------------------------------------------------------------------
# Payment Transactions (creator-visible)
# ---------------------------------------------------------------------------

class CreatorPaymentSummary(BaseModel):
    """Earnings summary for the current creator's transactions.

    Refund semantics (see ``get_creator_payment_summary``):

    * ``total_gross_amount_cents`` — original successful sale
      amounts before refunds. Historical fact. Fully-refunded
      transactions still contribute their original amount here.
    * ``total_refunded_amount_cents`` — cumulative refunded amount
      across in-scope rows.
    * ``total_net_retained_amount_cents`` — Gross minus Refunds.
      What the collective has actually kept, refunds subtracted.

    Aggregation base = rows whose payment historically succeeded
    (status IN succeeded, partially_refunded, refunded). ``failed``
    / ``cancelled`` / ``pending`` rows are excluded from every
    aggregate.
    """
    total_gross_amount_cents: int
    # Retained figures — original snapshot MINUS cumulative reversals
    # from ``PaymentTransaction.refunded_platform_fee_cents`` +
    # ``refunded_creator_amount_cents`` (migration 127). Prior to that
    # migration these columns did not exist and both figures overstated
    # after any refund; the field names stayed the same for API
    # backward-compatibility.
    total_platform_fee_cents: int
    total_creator_net_amount_cents: int

    # Payout estimate — sum of net_creator for succeeded transactions with payout_status=pending
    # TODO: subtract once Stripe Connect transfers are processed (payout_status → paid)
    pending_payout_cents: int

    # Refund figures (migration 126 + charge.refunded webhook).
    total_refunded_amount_cents: int = 0
    total_net_retained_amount_cents: int = 0

    # Transaction counts by status
    succeeded_count: int
    refunded_count: int
    disputed_count: int
    pending_count: int
    partially_refunded_count: int = 0


class TransactionConnectDetail(BaseModel):
    """The Connect economics of one sale, for the creator who made it.

    Mirrors ``connect_earnings.ConnectEarningRow`` field for field and is
    built from it, so Payments received and the Billing earnings list can
    never disagree about what a sale was worth or what happened to it.
    ``tests/test_connect_payout_status.py`` asserts the two stay in step.

    Present only on ``payout_model = 'connect'`` rows. Carries no Stripe
    ids, no attempt counts and no recovery amount: ``status_label``
    already folds an outstanding recovery into "Needs attention",
    because a creator being chased for money should hear it from a
    person.
    """

    currency: str
    sale_amount_cents: int
    platform_fee_cents: int
    #: ``None`` until Stripe has told us. Rendered as "being confirmed",
    #: never as zero — zero would be a claim about an unmeasured cost.
    processing_fee_cents: int | None
    #: What was transferred, or what will be once the fee is known. Not
    #: ``net_creator_amount_cents``: Stripe's fee comes out of that too.
    creator_amount_cents: int | None
    status: str
    #: "Sent to Stripe", never "Paid" — a transfer reaches the creator's
    #: Stripe balance, and Stripe pays their bank on its own schedule.
    status_label: str
    amount_is_estimate: bool
    refunded_amount_cents: int
    installment_number: int | None


class CreatorPaymentTransactionOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    transaction_type: str
    status: str
    # Stage 3E — may this viewer refund this payment, and if not, why?
    #
    # Answered by the same gate ``POST .../refund`` enforces, so the
    # button a creator sees and the endpoint behind it cannot
    # disagree. The frontend used to re-derive this from six fields;
    # when its answer was "no" it rendered nothing at all, which is
    # how a missing Refund action became undiagnosable — neither the
    # creator nor anyone reading the page could tell which condition
    # had failed, or that one had.
    can_refund: bool = False
    refund_blocked_reason: str | None = None
    # Stage 3E.2 — how many future Gathering places this payment is
    # currently holding.
    #
    # The refund dialog used to say a refund "does not automatically
    # change the member's access", which stopped being true once a
    # full refund began releasing future seats. Saying it anyway would
    # be wrong in the worst direction: a creator refunds believing the
    # member keeps their place, and the place is gone.
    #
    # Counted from the bookings rather than guessed from the
    # transaction's label, so a purchase with no future Gathering in
    # it promises nothing about bookings at all.
    future_gathering_booking_count: int = 0
    # Human-readable provider label — populated from the model row's
    # ``payment_provider`` enum. Frontend uses this to distinguish
    # Stripe purchases from manual (bank transfer / cash /
    # complimentary) records without having to guess.
    payment_provider: str | None = None

    payer_user_id: str | None
    # Denormalised member snapshot so the transactions list can show
    # names + emails without a per-row lookup. Populated by the
    # endpoint from the joined User row when present.
    payer_name: str | None = None
    payer_email: str | None = None

    space_id: str | None
    space_name: str | None = None

    pathway_id: str | None
    payment_option_id: str | None = None
    payment_option_name: str | None = None
    payment_option_schedule_id: str | None = None

    # Offerings Phase C/D. Populated only on rows that bought an
    # Offering, so an existing Pathway or Series row is unchanged and
    # any client that has not been updated simply never sees these.
    #
    # ``payment_option_name`` already carries the Offering's title (the
    # provisioned option is named after it), but a creator reading
    # their Payments received needs to know *that it is an Offering* —
    # and a title alone cannot say so. Named explicitly rather than
    # inferred from the option's ``attaches_to_kind``, which the client
    # does not receive.
    offering_id: str | None = None
    offering_title: str | None = None
    offering_slug: str | None = None

    currency: str
    gross_amount_cents: int
    platform_fee_basis_points: int
    platform_fee_cents: int
    net_creator_amount_cents: int | None

    # FIP4C — plan context for finite-payment-plan instalment rows.
    # Pay-in-full transactions leave both fields NULL; instalment
    # rows carry the parent PurchasePlan id + the 1-based ordinal
    # so the Payments received UI can render a compact
    # "Payment plan · Instalment 2 of 6" badge without exposing any
    # provider ids. Deliberately no provider-id leaks (subscription,
    # invoice, payment_intent, customer) — those live on the model
    # row but stay behind the schema boundary.
    purchase_plan_id: str | None = None
    installment_number: int | None = None

    # Refund state (migration 126). ``refunded_amount_cents`` is the
    # cumulative refunded amount on this transaction (Stripe's
    # ``charge.amount_refunded``). Zero when there has been no refund.
    # ``last_refunded_at`` is stamped when a refund webhook updates
    # the row and is monotonic (never moves backwards on out-of-order
    # events). Payment ``status`` continues to reflect the row's
    # payment lifecycle: ``succeeded`` when no refund, ``partially_refunded``
    # after a partial, ``refunded`` after a full — never downgrades.
    refunded_amount_cents: int = 0
    last_refunded_at: datetime | None = None

    # ── Discount, when one was applied ────────────────────────────────
    # Read from the transaction's immutable ``discount_snapshot_json``,
    # not from the live code — the definition may since have been edited,
    # deactivated or deleted, and none of that may change what this
    # purchase says it charged.
    #
    # All optional and all None on historical rows, which is every
    # transaction predating discount codes. A creator looking at one of
    # those sees exactly what they saw before.
    #
    # ``gross_amount_cents`` above remains the amount actually paid; these
    # explain how it got there.
    discount_code: str | None = None
    discount_original_amount_cents: int | None = None
    discount_amount_cents: int | None = None
    #: 'percentage' | 'fixed_amount' — lets the UI say "50% off" rather
    #: than only naming a dollar figure.
    discount_type: str | None = None
    #: Basis points, when percentage (5000 = 50%).
    discount_percent_bps: int | None = None
    #: Stage 4 — what the figures above describe.
    #:
    #: ``'purchase'`` — this charge. ``'payment_plan'`` — the whole
    #: commitment, because the snapshot came from the PurchasePlan rather
    #: than from this instalment. ``None`` when no code was used.
    #:
    #: Present because the distinction is not cosmetic: on a plan
    #: instalment the original and discount amounts are the plan's, so a
    #: surface that printed "Original A$306" next to a A$43.33 payment
    #: would mislead in a new way while fixing the old one. The amount
    #: actually paid is always ``gross_amount_cents``, whichever this is.
    discount_applies_to: str | None = None
    # Fee-split reversal (migration 127). Cumulative reversed portions
    # of ``platform_fee_cents`` and ``net_creator_amount_cents``. Both
    # zero until a refund lands. Frontend uses these to display
    # retained-figures ("FC fee retained: $X after refunds") without
    # needing to compute proportional arithmetic client-side.
    refunded_platform_fee_cents: int = 0
    refunded_creator_amount_cents: int = 0
    # Payout state — surfaced so the Refund modal can gate the button
    # for creators when the transaction has been paid out. Values match
    # the ``PayoutStatus`` enum.
    #
    # Note for readers of this field on a Connect row: it means
    # ``not_applicable`` there, and that is correct rather than missing.
    # ``payout_status`` is the state of FC's *manual* payout bookkeeping;
    # a Connect sale is settled by Stripe transfer and reports itself
    # through ``connect`` below.
    payout_status: str = "pending"

    # How this sale's creator share reaches them: 'manual' | 'connect'.
    # Frozen at creation and never re-derived, so a creator enabled for
    # Connect halfway through does not change how earlier sales paid out.
    payout_model: str = "manual"

    # Populated only when ``payout_model == 'connect'``. The whole point
    # of the field: without it the page cannot tell a Connect sale from a
    # manual one, and showed every creator the same pre-Connect copy.
    connect: TransactionConnectDetail | None = None

    # Grant-lifecycle indicator, orthogonal to Stripe payment status.
    # Derived from the AccessPass rows attached to this transaction
    # plus their linked PathwayEntitlement rows (the same universe
    # ``revoke_purchase`` touches). ``grant_state`` values:
    #
    #   intact              — no grant row admin-revoked
    #   partially_revoked   — some but not all grant rows admin-revoked
    #                         (surgical AccessPass or PathwayEntitlement
    #                         revoke on a multi-grant purchase)
    #   fully_revoked       — every grant row admin-revoked
    #   no_grant_records    — no AccessPass rows for this txn
    #                         (legacy / free-flow / fulfilment never
    #                         landed a pass)
    #
    # Deliberately NOT derived from ``AccessPass.status`` alone
    # (natural expiry ≠ administrative revoke) and deliberately NOT
    # keyed on the payment ``status`` (refund status and grant state
    # are separate concepts — a refunded payment may still have
    # active grants that need revoking, and vice-versa).
    grant_state: str = "intact"
    # Earliest admin ``revoked_at`` across the grant-row universe.
    # NULL for ``intact`` and ``no_grant_records``.
    grant_revoked_at: datetime | None = None

    notes: str | None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# FIP4C — Creator visibility of finite payment plans
# ---------------------------------------------------------------------------


class CreatorPurchasePlanSummary(BaseModel):
    """FIP4C — one row per PurchasePlan a creator can see.

    Deliberately narrow: answers only the two questions creators
    care about in a plan-level view — "what agreement is this
    member in?" and "how far through it are they?". Excludes every
    provider identifier (Stripe customer / subscription / schedule
    / invoice / payment_method) — those are internals of the FIP2 /
    FIP3 / FIP4B pipelines and do not belong on the creator surface.

    ``paid_amount_cents`` is the contractual sum of the plan's
    succeeded PaymentTransaction rows' ``gross_amount_cents`` —
    matching the FIP4A accounting rule that gross_amount is the
    contractual instalment amount even when Stripe customer-balance
    credit contributed to settlement. The UI labels this as
    "Paid to date" (not "Cash received"); a genuine
    cash-settlement view would require a separate accounting model
    and is intentionally out of scope for FIP4C.

    ``remaining_amount_cents`` = ``total_amount_cents - paid_amount_cents``.
    """

    model_config = {"from_attributes": True}

    id: str
    status: str
    # Denormalised member + option snapshots. Same batch-load pattern
    # as CreatorPaymentTransactionOut so a page of many plans stays at
    # a small constant number of queries.
    member_user_id: str
    member_name: str | None = None
    member_email: str | None = None
    space_id: str
    space_name: str | None = None
    payment_option_id: str
    payment_option_name: str | None = None
    payment_option_schedule_id: str | None = None

    # Progress
    installments_paid: int
    installments_expected: int

    # Money — see class docstring for the "paid_amount" accounting rule.
    currency: str
    total_amount_cents: int
    paid_amount_cents: int
    remaining_amount_cents: int

    # Timestamps — every "when did X happen?" answerable by the
    # summary. All optional so pending_setup / freshly-active plans
    # render cleanly.
    created_at: datetime
    activated_at: datetime | None = None
    payment_problem_started_at: datetime | None = None
    grace_expires_at: datetime | None = None
    suspended_at: datetime | None = None
    reinstated_at: datetime | None = None
    completed_at: datetime | None = None
    cancelled_at: datetime | None = None


class CreatorPaymentPlansAttentionCount(BaseModel):
    """FIP4C — small aggregate for the "needs attention" indicator.

    Cheap enough for the sidebar to fetch on mount and re-poll on
    focus without any of the summary bodies. Scoped to the caller's
    managed spaces (same set-union rule as the plans list). Never
    leaks counts across unauthorised Collectives.
    """

    count: int
    payment_problem_count: int
    suspended_count: int


# ---------------------------------------------------------------------------
# Payment Options
# ---------------------------------------------------------------------------

_VALID_OPTION_TYPES = ("free", "one_time", "term_pass", "subscription")
_VALID_OPTION_STATUSES = ("draft", "published", "archived")


class PaymentOptionCreateRequest(BaseModel):
    name: str
    description: str | None = None
    payment_type: str = "one_time"
    status: str = "draft"
    term_start_date: date | None = None
    term_end_date: date | None = None
    sessions_per_week: int | None = None
    total_sessions: int | None = None
    price_per_session_cents: int | None = None
    calculated_total_cents: int | None = None
    override_total_cents: int | None = None
    currency: str = "AUD"
    buyer_note: str | None = None
    internal_note: str | None = None
    grants_pathway_id: str | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name is required.")
        return v

    @field_validator("payment_type")
    @classmethod
    def validate_payment_type(cls, v: str) -> str:
        if v not in _VALID_OPTION_TYPES:
            raise ValueError(f"payment_type must be one of: {_VALID_OPTION_TYPES}")
        return v

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        if v not in _VALID_OPTION_STATUSES:
            raise ValueError(f"status must be one of: {_VALID_OPTION_STATUSES}")
        return v


class PaymentOptionUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    payment_type: str | None = None
    status: str | None = None
    term_start_date: date | None = None
    term_end_date: date | None = None
    sessions_per_week: int | None = None
    total_sessions: int | None = None
    price_per_session_cents: int | None = None
    calculated_total_cents: int | None = None
    override_total_cents: int | None = None
    currency: str | None = None
    buyer_note: str | None = None
    internal_note: str | None = None
    grants_pathway_id: str | None = None
    # Offer this Option as a way into a purchase-required Collective.
    # Nomination is allowed at any status; only published Options are
    # ever presented to a visitor (see the public joining-doors
    # projection), so a creator can prepare a door before opening it.
    is_joining_option: bool | None = None

    @field_validator("payment_type")
    @classmethod
    def validate_payment_type(cls, v: str | None) -> str | None:
        if v is not None and v not in _VALID_OPTION_TYPES:
            raise ValueError(f"payment_type must be one of: {_VALID_OPTION_TYPES}")
        return v

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str | None) -> str | None:
        if v is not None and v not in _VALID_OPTION_STATUSES:
            raise ValueError(f"status must be one of: {_VALID_OPTION_STATUSES}")
        return v


class PaymentOptionResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    space_id: str
    is_joining_option: bool = False
    pathway_id: str | None
    # Polymorphic attachment (migration 105). Frontend reads these to
    # distinguish pathway-attached vs series-attached options.
    attaches_to_kind: str
    attaches_to_id: str
    grants_pathway_id: str | None
    name: str
    description: str | None
    payment_type: str
    status: str
    term_start_date: date | None
    term_end_date: date | None
    sessions_per_week: int | None
    total_sessions: int | None
    price_per_session_cents: int | None
    calculated_total_cents: int | None
    override_total_cents: int | None
    effective_price_cents: int | None
    currency: str
    buyer_note: str | None
    internal_note: str | None
    position: int
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Payment option schedules
# ---------------------------------------------------------------------------

_VALID_SCHEDULE_TYPES = ("pay_in_full", "recurring_installments", "manual")
_VALID_SCHEDULE_STATUSES = ("draft", "published", "archived")


class PaymentOptionScheduleCreateRequest(BaseModel):
    name: str
    description: str | None = None
    schedule_type: str = "pay_in_full"
    status: str = "draft"
    total_amount_cents: int | None = None
    upfront_amount_cents: int | None = None
    installment_amount_cents: int | None = None
    installment_count: int | None = None
    interval: str | None = None
    stripe_interval: str | None = None
    stripe_interval_count: int | None = None
    currency: str = "AUD"
    buyer_note: str | None = None
    internal_note: str | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("name is required")
        return v.strip()

    @field_validator("schedule_type")
    @classmethod
    def validate_schedule_type(cls, v: str) -> str:
        if v not in _VALID_SCHEDULE_TYPES:
            raise ValueError(f"schedule_type must be one of: {_VALID_SCHEDULE_TYPES}")
        return v

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        if v not in _VALID_SCHEDULE_STATUSES:
            raise ValueError(f"status must be one of: {_VALID_SCHEDULE_STATUSES}")
        return v


class PaymentOptionScheduleUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    schedule_type: str | None = None
    status: str | None = None
    total_amount_cents: int | None = None
    upfront_amount_cents: int | None = None
    installment_amount_cents: int | None = None
    installment_count: int | None = None
    interval: str | None = None
    stripe_interval: str | None = None
    stripe_interval_count: int | None = None
    currency: str | None = None
    buyer_note: str | None = None
    internal_note: str | None = None

    @field_validator("schedule_type")
    @classmethod
    def validate_schedule_type(cls, v: str | None) -> str | None:
        if v is not None and v not in _VALID_SCHEDULE_TYPES:
            raise ValueError(f"schedule_type must be one of: {_VALID_SCHEDULE_TYPES}")
        return v

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str | None) -> str | None:
        if v is not None and v not in _VALID_SCHEDULE_STATUSES:
            raise ValueError(f"status must be one of: {_VALID_SCHEDULE_STATUSES}")
        return v


class PaymentOptionScheduleResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    payment_option_id: str
    name: str
    description: str | None
    schedule_type: str
    status: str
    total_amount_cents: int | None
    upfront_amount_cents: int | None
    installment_amount_cents: int | None
    installment_count: int | None
    interval: str | None
    stripe_interval: str | None
    stripe_interval_count: int | None
    currency: str
    buyer_note: str | None
    internal_note: str | None
    position: int
    # FIP4C — surfaces the SAME authoritative "can members
    # actually check out through this schedule right now?" flag
    # already exposed on member-facing responses. Consulted by the
    # Creator Studio Payment Options UI so the "checkout coming
    # later" / "payment plans are being enabled" placeholder copy
    # can render truthfully in both feature-gate states.
    # Populated by the endpoints via
    # ``spaces.routes._schedule_is_member_checkoutable``; defaults
    # to False so any endpoint that hasn't been updated yet
    # fails-closed rather than lying to the UI.
    is_member_checkoutable: bool = False
    created_at: datetime
    updated_at: datetime


class GenerateSchedulesRequest(BaseModel):
    """
    Request body for the 'generate standard schedules' convenience endpoint.

    Generates draft pay_in_full, weekly, and fortnightly schedules based
    on the payment option's effective_price_cents. Caller supplies installment
    counts (defaults to 10 weekly / 5 fortnightly if not provided).
    """
    weekly_installment_count: int = 10
    fortnightly_installment_count: int = 5


# ---------------------------------------------------------------------------
# Payment Option Grants — B1 foundation
#
# One-to-many "what this Option grants" layer introduced by
# migration 108. Schemas below are for internal backend use during
# B1 (constructing grants in tests, backfill helpers, future
# Creator UI). No endpoint reads them yet; the wire contract for
# Creator Studio's Payment Options CRUD is unchanged in B1.
# ---------------------------------------------------------------------------


_ALLOWED_GRANT_KINDS: set[str] = {"pathway", "event_series", "gathering"}


class PaymentOptionGrantCreate(BaseModel):
    """Shape used when constructing a grant on a PaymentOption.

    Exactly one of ``pathway_id`` / ``series_id`` / ``event_id`` must
    be set, matched to ``grant_kind``. Series-only fields
    (``sessions_per_week`` / ``total_sessions`` / window overrides)
    are permitted only when ``grant_kind='event_series'``. Both
    invariants are also enforced by CHECK constraints in Postgres —
    the validators here surface the same rule with a friendlier
    error at the request boundary.
    """

    grant_kind: str
    pathway_id: str | None = None
    series_id: str | None = None
    event_id: str | None = None
    sessions_per_week: int | None = None
    total_sessions: int | None = None
    valid_from_override: datetime | None = None
    valid_until_override: datetime | None = None
    position: int = 0

    @field_validator("grant_kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in _ALLOWED_GRANT_KINDS:
            raise ValueError(
                f"grant_kind must be one of: {', '.join(sorted(_ALLOWED_GRANT_KINDS))}."
            )
        return v

    @model_validator(mode="after")
    def _target_matches_kind(self) -> "PaymentOptionGrantCreate":
        # Exactly-one-target invariant.
        targets = {
            "pathway": self.pathway_id,
            "event_series": self.series_id,
            "gathering": self.event_id,
        }
        expected = targets[self.grant_kind]
        others = [k for k, v in targets.items() if k != self.grant_kind and v is not None]
        if expected is None:
            raise ValueError(
                f"grant_kind={self.grant_kind!r} requires the matching target id."
            )
        if others:
            raise ValueError(
                f"grant_kind={self.grant_kind!r} must not carry target ids for {others}."
            )
        # Credits (sessions_per_week / total_sessions) are Series-only.
        if self.grant_kind != "event_series" and (
            self.sessions_per_week is not None
            or self.total_sessions is not None
        ):
            raise ValueError(
                "sessions_per_week / total_sessions are only valid on "
                "event_series grants."
            )
        # Windows are allowed on event_series + pathway grants, but not
        # on gathering grants (a Gathering booking's window is the
        # Event's own starts_at / ends_at).
        if self.grant_kind == "gathering" and (
            self.valid_from_override is not None
            or self.valid_until_override is not None
        ):
            raise ValueError(
                "valid_from_override / valid_until_override are not "
                "valid on gathering grants."
            )
        # Basic sanity on the credit fields.
        for name, val in (
            ("sessions_per_week", self.sessions_per_week),
            ("total_sessions", self.total_sessions),
        ):
            if val is not None and val <= 0:
                raise ValueError(f"{name} must be positive when set.")
        return self


class PaymentOptionGrantResponse(BaseModel):
    """Read shape mirroring the model row. Included for
    B2 / test surfaces so callers can round-trip grants without
    reaching for the ORM directly."""

    id: str
    payment_option_id: str
    grant_kind: str
    pathway_id: str | None = None
    series_id: str | None = None
    event_id: str | None = None
    sessions_per_week: int | None = None
    total_sessions: int | None = None
    valid_from_override: datetime | None = None
    valid_until_override: datetime | None = None
    position: int
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Access Passes (Phase B)
# ---------------------------------------------------------------------------

class AccessPassAdminOut(BaseModel):
    """Creator-facing AccessPass summary, includes member info and booking stats."""

    id: str
    pass_type: str
    status: str
    valid_from: datetime
    valid_until: datetime | None = None
    total_credits: int | None = None
    used_credits: int
    remaining_credits: int | None = None
    credits_per_week: int | None = None
    eligible_pathway_id: str | None = None
    eligible_series_id: str | None = None
    # Legacy pointers, kept for backwards compat with existing readers.
    option_name: str | None = None
    pathway_title: str | None = None
    # ── Central Payment Option context (U1) ─────────────────────
    payment_option_id: str | None = None
    # Titles of all the experiences the Payment Option includes,
    # in display order — so the UI can print e.g.
    # "EMBODY Term 3 2026 · The EMBODY Practice" without a
    # per-row fetch of the grants list.
    option_included_items: list[str] = []
    # Where this access came from, in creator language:
    # ``purchase`` | ``complimentary`` | ``bank_transfer`` |
    # ``cash`` | ``admin_grant`` | ``manual`` (legacy fallback).
    access_source: str | None = None
    # The linked ledger row — populated so the Access UI can offer
    # a Correct action on manual grants (populated for manual-
    # grant rows; may also be present on Stripe-created rows).
    payment_transaction_id: str | None = None
    created_at: datetime
    # Member info
    user_id: str | None = None
    member_name: str | None = None
    member_email: str | None = None
    # Booking stats
    total_bookings: int = 0
    recent_bookings: int = 0  # last 30 days


# ---------------------------------------------------------------------------
# Gathering Series (Step 2 — Creator UI groundwork over migration 105)
#
# The domain name is ``EventSeries``; the Creator-facing wording is
# "Gathering Series" everywhere. These schemas keep the initial
# creation modal lightweight — a title, an optional description, a
# start date, an optional end date, an optional cover image. Detailed
# editing happens on the Series editor page.
# ---------------------------------------------------------------------------


_VALID_GATHERING_SERIES_STATUSES = ("draft", "published", "archived")


class GatheringSeriesCreateRequest(BaseModel):
    title: str
    description: str | None = None
    starts_at: datetime
    ends_at: datetime | None = None
    cover_image_url: str | None = None
    slug: str | None = None  # auto from title if omitted
    #: "Notify Collective members about this Series". Default True;
    #: read only when the Series is first published.
    notify_members: bool = True

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Title is required.")
        if len(v) > 300:
            raise ValueError("Title must be 300 characters or fewer.")
        return v

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip().lower()
        if not v:
            return None
        if len(v) > 120:
            raise ValueError("Slug must be 120 characters or fewer.")
        if not re.match(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$", v):
            raise ValueError(
                "Slug must contain only lowercase letters, numbers and hyphens."
            )
        return v

    @field_validator("description")
    @classmethod
    def _sanitize_description(cls, v: str | None) -> str | None:
        """The authoritative boundary for formatted description HTML.

        At the schema rather than in each handler, so create, update
        and bulk-create are all covered by one rule and a new write
        path cannot forget it. The editor constrains what a creator
        can produce; this constrains what the API will store.
        """
        from app.services.rich_text import sanitize_rich_text

        return sanitize_rich_text(v)


class GatheringSeriesUpdateRequest(BaseModel):
    """PATCH — every field optional. ``ends_at`` uses
    ``model_fields_set`` at the handler so a caller can explicitly
    clear it (turning a finite Series ongoing) without accidentally
    detaching it via a partial update."""

    title: str | None = None
    description: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    cover_image_url: str | None = None
    status: str | None = None
    #: None = not supplied, leave as-is.
    notify_members: bool | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("Title cannot be empty.")
        if len(v) > 300:
            raise ValueError("Title must be 300 characters or fewer.")
        return v

    @field_validator("status")
    @classmethod
    def _status(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if v not in _VALID_GATHERING_SERIES_STATUSES:
            raise ValueError(
                f"Status must be one of: {', '.join(_VALID_GATHERING_SERIES_STATUSES)}."
            )
        return v

    @field_validator("description")
    @classmethod
    def _sanitize_description(cls, v: str | None) -> str | None:
        """The authoritative boundary for formatted description HTML.

        At the schema rather than in each handler, so create, update
        and bulk-create are all covered by one rule and a new write
        path cannot forget it. The editor constrains what a creator
        can produce; this constrains what the API will store.
        """
        from app.services.rich_text import sanitize_rich_text

        return sanitize_rich_text(v)


class GatheringSeriesResponse(BaseModel):
    """Full editor payload."""

    model_config = {"from_attributes": True}

    id: str
    space_id: str
    slug: str
    title: str
    description: str | None
    starts_at: datetime
    ends_at: datetime | None
    status: str
    cover_image_url: str | None
    # Set on the first publish and never cleared. Frontend uses this
    # to decide whether the Series can be hard-deleted (never
    # published) or must be archived instead (has been public).
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class GatheringSeriesSummary(BaseModel):
    """Row for the Gathering Series list — light shape."""

    model_config = {"from_attributes": True}

    id: str
    slug: str
    title: str
    starts_at: datetime
    ends_at: datetime | None
    status: str
    cover_image_url: str | None
    # Populated by the route handler, not read from the ORM. Lets
    # the list render "3 Gatherings · Term Awaken / Activate /
    # Empower" without an N+1 fetch per row.
    gathering_count: int = 0
    payment_option_count: int = 0
    published_at: datetime | None = None
    updated_at: datetime
    #: Where the Series sits in its life — draft / scheduled / running
    #: / completed / archived. Derived at read time from ``status`` and
    #: the dates (see ``services/series_lifecycle``); nothing stores
    #: it, and ``status`` above is the unchanged stored value. Optional
    #: so a caller that does not set it still validates.
    lifecycle: str | None = None


# ---------------------------------------------------------------------------
# Series-attached Payment Options
#
# Same shape as ``PaymentOptionCreateRequest`` above minus the field
# names that only make sense for a pathway-attached option. The Creator
# UI presents these under a Series editor; the route handler stamps
# ``attaches_to_kind='event_series'`` + ``attaches_to_id=<series.id>``
# so the model-layer polymorphism (migration 105) is populated
# consistently.
# ---------------------------------------------------------------------------


class SeriesPaymentOptionCreateRequest(BaseModel):
    name: str
    description: str | None = None
    payment_type: str = "term_pass"
    status: str = "draft"
    term_start_date: date | None = None
    term_end_date: date | None = None
    sessions_per_week: int | None = None
    total_sessions: int | None = None
    price_per_session_cents: int | None = None
    calculated_total_cents: int | None = None
    override_total_cents: int | None = None
    currency: str = "AUD"
    buyer_note: str | None = None
    internal_note: str | None = None
    # Optional included Pathway grant — same field as the pathway-
    # attached authoring surface, kept identically named so the
    # webhook branch already reads it correctly.
    grants_pathway_id: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name is required.")
        return v

    @field_validator("payment_type")
    @classmethod
    def _payment_type(cls, v: str) -> str:
        if v not in _VALID_OPTION_TYPES:
            raise ValueError(f"payment_type must be one of: {_VALID_OPTION_TYPES}")
        return v

    @field_validator("status")
    @classmethod
    def _status(cls, v: str) -> str:
        if v not in _VALID_OPTION_STATUSES:
            raise ValueError(f"status must be one of: {_VALID_OPTION_STATUSES}")
        return v


class SeriesPaymentOptionUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    payment_type: str | None = None
    status: str | None = None
    term_start_date: date | None = None
    term_end_date: date | None = None
    sessions_per_week: int | None = None
    total_sessions: int | None = None
    price_per_session_cents: int | None = None
    calculated_total_cents: int | None = None
    override_total_cents: int | None = None
    currency: str | None = None
    buyer_note: str | None = None
    internal_note: str | None = None
    grants_pathway_id: str | None = None

    @field_validator("payment_type")
    @classmethod
    def _payment_type(cls, v: str | None) -> str | None:
        if v is not None and v not in _VALID_OPTION_TYPES:
            raise ValueError(f"payment_type must be one of: {_VALID_OPTION_TYPES}")
        return v

    @field_validator("status")
    @classmethod
    def _status(cls, v: str | None) -> str | None:
        if v is not None and v not in _VALID_OPTION_STATUSES:
            raise ValueError(f"status must be one of: {_VALID_OPTION_STATUSES}")
        return v


# ---------------------------------------------------------------------------
# Discount codes (Work Item 2)
# ---------------------------------------------------------------------------
#
# Shape validation only. Anything needing the database — uniqueness, that a
# scoped Payment Option belongs to this Collective, whether a field may
# still be edited — belongs in the route, where the Collective is known.


#: The instant a code stops working is derived from the Collective's
#: timezone, never supplied. Kept as a named constant so the create and
#: update requests refuse it in the same words.
LEGACY_EXPIRES_AT_MESSAGE = (
    "expires_at is no longer accepted; send expires_on as a calendar date"
)


class _RefusesLegacyExpiresAt(BaseModel):
    """Refuses an ``expires_at`` in the request body.

    Discount expiry used to be sent as an instant. Accepting one now and
    quietly dropping it would be the worst outcome available: the client
    gets a 201, and the code it believes ends on 31 October either ends
    eleven hours late or never expires at all. Neither is visible until
    someone redeems a code that should have been dead.

    So the field is refused rather than ignored, and refused on presence
    rather than on value — a client still sending ``expires_at: null``
    holds the old model just as firmly as one sending a timestamp, and
    saying so now is cheaper than the silence.
    """

    @model_validator(mode="before")
    @classmethod
    def _refuse_legacy_expires_at(cls, data):
        if isinstance(data, dict) and "expires_at" in data:
            raise ValueError(LEGACY_EXPIRES_AT_MESSAGE)
        return data


class DiscountCodeCreateRequest(_RefusesLegacyExpiresAt):
    code: str
    discount_type: str                      # 'percentage' | 'fixed_amount'
    percent_bps: int | None = None          # 5000 = 50%
    amount_cents: int | None = None
    currency: str | None = None
    scope_kind: str = "space"               # 'space' | 'payment_option'
    scope_id: str | None = None
    #: A calendar DAY, not an instant. "Ends 31 Oct" means the code works
    #: for all of 31 October in the Collective's timezone; the server
    #: resolves it, so the browser's timezone cannot shift the answer.
    expires_on: date | None = None
    max_redemptions: int | None = None
    is_active: bool = True

    @field_validator("code")
    @classmethod
    def _code_is_present_and_canonical(cls, v: str) -> str:
        # Upper-cased here so the stored value is canonical and matching is
        # case-insensitive without a functional index.
        cleaned = (v or "").strip().upper()
        if not cleaned:
            raise ValueError("Code is required.")
        if len(cleaned) > 40:
            raise ValueError("Code must be 40 characters or fewer.")
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]*", cleaned):
            raise ValueError(
                "Code may use letters, numbers, hyphens and underscores, "
                "and must start with a letter or number."
            )
        return cleaned

    @field_validator("currency")
    @classmethod
    def _currency_is_canonical(cls, v: str | None) -> str | None:
        return v.strip().upper() if v else v

    @model_validator(mode="after")
    def _value_shape(self):
        if self.discount_type == "percentage":
            if self.amount_cents is not None:
                raise ValueError("A percentage code cannot also carry an amount.")
            if self.percent_bps is None:
                raise ValueError("A percentage code needs a percentage.")
            if not 1 <= self.percent_bps <= MAX_PERCENT_BPS:
                raise ValueError(
                    "Percentage must be between 0.01% and "
                    f"{MAX_PERCENT_BPS / 100:g}%. A 100% discount is a "
                    "complimentary pass, not a discount."
                )
        elif self.discount_type == "fixed_amount":
            if self.percent_bps is not None:
                raise ValueError("A fixed-amount code cannot also carry a percentage.")
            if self.amount_cents is None or self.amount_cents <= 0:
                raise ValueError("A fixed-amount code needs an amount above zero.")
            if not self.currency:
                raise ValueError("A fixed-amount code needs a currency.")
        else:
            raise ValueError("Discount type must be 'percentage' or 'fixed_amount'.")

        if self.scope_kind == "payment_option":
            if not self.scope_id:
                raise ValueError("Choose the Payment Option this code applies to.")
        elif self.scope_kind == "space":
            if self.scope_id:
                raise ValueError("A Collective-wide code does not name a Payment Option.")
        else:
            raise ValueError("Scope must be 'space' or 'payment_option'.")

        if self.max_redemptions is not None and self.max_redemptions < 1:
            raise ValueError("Maximum redemptions must be at least 1.")
        return self


class DiscountCodeUpdateRequest(_RefusesLegacyExpiresAt):
    """Every field optional — the route decides which are still editable.

    Which fields may change depends on whether the code has been redeemed,
    and that is a database question, so it is answered there rather than
    split across two places.
    """

    code: str | None = None
    discount_type: str | None = None
    percent_bps: int | None = None
    amount_cents: int | None = None
    currency: str | None = None
    scope_kind: str | None = None
    scope_id: str | None = None
    #: Calendar day, resolved server-side. See the create request.
    expires_on: date | None = None
    max_redemptions: int | None = None
    is_active: bool | None = None

    @field_validator("code")
    @classmethod
    def _code_is_canonical(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return DiscountCodeCreateRequest._code_is_present_and_canonical(v)

    @field_validator("currency")
    @classmethod
    def _currency_is_canonical(cls, v: str | None) -> str | None:
        return v.strip().upper() if v else v


class DiscountCodeResponse(BaseModel):
    id: str
    space_id: str
    code: str
    discount_type: str
    percent_bps: int | None
    amount_cents: int | None
    currency: str | None
    scope_kind: str
    scope_id: str | None
    #: Resolved for display so the list does not need a second fetch.
    scope_payment_option_name: str | None = None
    is_active: bool
    #: The calendar day the Creator chose, in the Collective's timezone.
    #: This is what a surface should show — it is the date they picked.
    expires_on: date | None
    #: The canonical instant the code stops working, UTC. Exclusive: the
    #: start of the day AFTER ``expires_on``, locally. Checkout compares
    #: against this.
    expires_at: datetime | None
    max_redemptions: int | None
    #: Counted from ``discount_redemptions``, which is the source of truth.
    #: The column of the same name on the model is a denormalised cache
    #: maintained by redemption fulfilment; this never reads it.
    redemption_count: int
    #: False once redeemed — the definition is frozen from then on.
    definition_editable: bool
    #: False once redeemed — deactivate instead.
    deletable: bool
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# CSV member import
#
# Counts rather than contact lists. The preview tells a creator how
# many people fall into each bucket and on which lines the unreadable
# rows are, never what was written on them: the file is somebody's
# contact list, and an API response is a place it can be logged.
# ---------------------------------------------------------------------------

class MemberImportPreview(BaseModel):
    """What an import would do, before it does anything."""

    #: The file's own column headings, so the creator can pick a
    #: different one when the guess is wrong.
    headings: list[str] = []
    email_column: str | None = None
    name_column: str | None = None

    rows_read: int
    valid: int
    invalid: int
    duplicates: int
    already_member: int
    already_invited: int
    invitable: int

    #: Line numbers only — never the values on them.
    invalid_lines: list[int] = []
    duplicate_lines: list[int] = []
    #: True when the file held more rows than one import may carry.
    truncated: bool = False
    #: The file was readable but no column looked like an email
    #: address. Every count above is zero and ``headings`` is the list
    #: to choose from; nothing can be imported until one is named.
    needs_email_column: bool = False
    #: Shown to the creator when something needs their attention.
    message: str | None = None
    collective_name: str


class MemberImportResult(BaseModel):
    """What an import did.

    No per-row failure list: an import commits whole or not at all, so
    a response that arrives at all describes rows that are all there.
    """

    invited: int
    already_member: int
    already_invited: int
    invalid: int
    duplicates: int
    truncated: bool = False
    collective_name: str
