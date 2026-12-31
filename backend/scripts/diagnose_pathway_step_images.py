"""Read-only: why is an image in a Pathway step not rendering?

Why this exists
---------------
A signed-in non-member of EMBODY reported that 🌟 Free Monthly
Challenges → December – Advent Calendars 🎄 loads its text but not its
images, showing the creator's alt text instead. Alt text means the
browser *did* get a ``src`` and failed to fetch it — the renderer emits
nothing at all when there is no source — so the question is which
source, and what the answer to it was.

Two candidates remain and they need opposite fixes, which is why
guessing is not good enough:

* an **uploaded asset** whose key the authoriser does not recognise as
  belonging to this Pathway, so it falls through to the member-only
  rule and answers 403;
* an **external URL** pasted into the block, which the production
  Content-Security-Policy blocks whatever the authoriser says —
  ``img-src`` allows ``'self'``, the fc-api origin, R2 and
  ``data:``/``blob:`` only.

This prints the stored truth for every block in the Pathway and, for
each uploaded asset, asks the authoriser itself whether it recognises
the reference.

Safety
------
SELECT statements only, and the transaction is set ``READ ONLY`` before
anything is read, so an accidental write fails at the database rather
than relying on this docstring. No member, account or payment data is
touched. Block labels and captions are printed because they are how a
human matches a row to what they saw on screen; body prose is not.

Running it
----------
From the Render Shell for ``fc-api``::

    python scripts/diagnose_pathway_step_images.py
    python scripts/diagnose_pathway_step_images.py embody free-monthly-challenges
"""

from __future__ import annotations

import sys
from urllib.parse import urlparse

from sqlalchemy import text

from app.core.database import SessionLocal

#: Hosts the production CSP permits for images. Anything else in an
#: ``embed_url`` is blocked by the browser before any request is made,
#: which looks identical to a permissions failure from the outside.
CSP_IMG_HOSTS = (
    "r2.cloudflarestorage.com", "r2.dev", "freshcollective.au",
    "fc-api-2gzj.onrender.com",
)


def heading(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def csp_verdict(url: str) -> str:
    """Would the browser even attempt this URL?"""
    if url.startswith("/"):
        return "same-origin — CSP allows"
    if url.startswith("data:") or url.startswith("blob:"):
        return "inline — CSP allows"
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return "UNPARSEABLE"
    if any(host == h or host.endswith("." + h) for h in CSP_IMG_HOSTS):
        return f"{host} — CSP allows"
    return f"{host} — *** BLOCKED BY CSP (img-src) ***"


def report(db, space_slug: str, pathway_slug: str) -> None:
    """Print the diagnosis. Separated from :func:`main` so the branches
    below are reachable from a test — a diagnostic that crashes in the
    Render Shell is worse than no diagnostic, and the empty case is the
    only one a smoke run exercises."""
    row = db.execute(text("""
        SELECT p.id, p.title, p.access_type, p.visibility, p.status,
               s.id AS space_id, s.slug AS space_slug, s.is_public
        FROM pathways p JOIN spaces s ON s.id = p.space_id
        WHERE s.slug = :space AND p.slug = :pathway
    """), {"space": space_slug, "pathway": pathway_slug}).first()
    if row is None:
        print(f"No Pathway {space_slug}/{pathway_slug}")
        return

    heading(f"{row.space_slug}/{pathway_slug}")
    print(f"  title       : {row.title}")
    print(f"  access_type : {row.access_type}")
    print(f"  visibility  : {row.visibility}")
    print(f"  status      : {row.status}")
    print(f"  is_public   : {row.is_public}")

    steps = db.execute(text("""
        SELECT id, slug, title, position, banner_image_url
        FROM pathway_steps WHERE pathway_id = :pid ORDER BY position
    """), {"pid": row.id}).all()

    for step in steps:
        heading(f"STEP {step.position}: {step.slug}  —  {step.title}")
        if step.banner_image_url:
            print(f"  banner_image_url: {step.banner_image_url}")
            print(f"    CSP: {csp_verdict(step.banner_image_url)}")

        blocks = db.execute(text("""
            SELECT b.id, b.block_type, b.position, b.label, b.caption,
                   b.embed_url, b.media_asset_id, b.resource_id,
                   b.content,
                   m.storage_path, m.file_url, m.status AS asset_status,
                   m.mime_type, m.media_type, m.space_id AS asset_space_id
            FROM pathway_step_blocks b
            LEFT JOIN creator_media_assets m ON m.id = b.media_asset_id
            WHERE b.step_id = :sid ORDER BY b.position
        """), {"sid": step.id}).all()

        if not blocks:
            print("  (no blocks)")
            continue

        for b in blocks:
            print(f"\n  [{b.position}] block_type={b.block_type}")
            if b.label:
                print(f"      label        : {b.label!r}")
            if b.caption:
                print(f"      caption      : {b.caption!r}")
            if b.resource_id:
                print(f"      resource_id  : {b.resource_id}")

            if b.block_type == "columns":
                # Images nested in a columns envelope carry no
                # ``media_asset_id``, which is exactly why they were
                # invisible to the authoriser. Printed here, or this
                # script would report "no media" for the very step
                # that prompted it.
                from app.creator._columns_media import (
                    columns_image_references,
                )
                refs = sorted(columns_image_references(b.content))
                if not refs:
                    print("      (columns block, no image cells)")
                    continue
                print(f"      nested image refs: {refs}")
                for ref in refs:
                    if ref.startswith(("http://", "https://")):
                        print(f"        {ref}")
                        print(f"        CSP: {csp_verdict(ref)}")
                        continue
                    a = db.execute(text(
                        "SELECT id, storage_path, file_url, status, "
                        "space_id FROM creator_media_assets "
                        "WHERE id = :ref OR file_url = :ref "
                        "OR storage_path = :ref"
                    ), {"ref": ref}).first()
                    if a is None:
                        print(f"        {ref} -> no asset row found")
                        continue
                    print(f"        {ref} -> storage_path="
                          f"{a.storage_path} status={a.status}")
                    if a.space_id != row.space_id:
                        print("        *** CROSS-COLLECTIVE asset ***")
                    from app.models.platform import Space as _S
                    from app.uploads.authorization import (
                        _pathways_using_media_in_content as _using,
                    )
                    sp = db.query(_S).filter(_S.id == row.space_id).one()
                    # Asked as a member would ask it:
                    # ``include_draft_steps=False``. A caretaker's
                    # answer is never the one an operator is
                    # diagnosing.
                    _use = _using(
                        sp, a.storage_path, db, include_draft_steps=False,
                    )
                    slugs = sorted(pw.slug for pw in _use.pathways)
                    print(f"        authoriser recognises it in: "
                          f"{slugs or 'NOTHING'}")
                    if _use.draft_only:
                        print("        => DRAFT STEP ONLY: refused to "
                              "members until the step is published")
                    elif pathway_slug not in slugs:
                        print("        => *** NOT RECOGNISED: a "
                              "non-member gets 403 ***")
                continue

            if b.block_type not in ("image", "audio", "file_download"):
                continue

            if b.media_asset_id is None and not b.embed_url:
                print("      *** NO SOURCE: neither media_asset_id nor "
                      "embed_url — renders nothing ***")
                continue

            if b.embed_url and b.media_asset_id is None:
                print("      source       : EXTERNAL embed_url")
                print(f"      embed_url    : {b.embed_url}")
                print(f"      CSP          : {csp_verdict(b.embed_url)}")
                continue

            print("      source       : uploaded asset")
            print(f"      media_asset_id: {b.media_asset_id}")
            print(f"      storage_path : {b.storage_path}")
            print(f"      file_url     : {b.file_url}")
            print(f"      asset_status : {b.asset_status}")
            print(f"      mime / type  : {b.mime_type} / {b.media_type}")
            if b.storage_path is None:
                # Unreachable in a healthy database —
                # ``pathway_step_blocks.media_asset_id`` carries a
                # foreign key, and
                # ``test_a_dangling_reference_cannot_occur`` pins that.
                # Kept because it is the only thing between an operator
                # and a traceback if the constraint is ever dropped: a
                # diagnostic that dies is worse than one that says
                # something odd.
                print("      *** DANGLING: media_asset_id points at no "
                      "asset row ***")
                continue
            if b.asset_space_id != row.space_id:
                print("      *** CROSS-COLLECTIVE: the asset belongs to "
                      "another Collective, so the authoriser will not "
                      "match it ***")
            if b.asset_status != "active":
                print(f"      *** ASSET NOT ACTIVE ({b.asset_status}) ***")
            if b.file_url != f"/api/uploads/{b.storage_path}":
                print("      NOTE: file_url is not "
                      "'/api/uploads/' + storage_path")

            # The deciding question, asked of the authoriser itself
            # rather than restated here.
            from app.models.platform import Space
            from app.uploads.authorization import (
                _anonymous_may_read, _pathways_using_media_in_content,
            )
            space = db.query(Space).filter(
                Space.id == row.space_id,
            ).one()
            use = _pathways_using_media_in_content(
                space, b.storage_path, db, include_draft_steps=False,
            )
            slugs = sorted(p.slug for p in use.pathways)
            print(f"      authoriser recognises it in: {slugs or 'NOTHING'}")
            if pathway_slug in slugs:
                print("      => reference RECOGNISED; access follows "
                      "_check_pathway_access for this Pathway")
            elif use.draft_only:
                # Not a fault. Said plainly so an operator does not go
                # looking for one: the image is refused because its
                # step is unpublished, and publishing the step is the
                # whole remedy.
                print("      => DRAFT STEP ONLY: the only reference is "
                      "an unpublished step, so members are refused "
                      "until it is published")
            else:
                print("      => *** NOT RECOGNISED: falls through to the "
                      "member-only rule, so a non-member gets 403 ***")
            anon = _anonymous_may_read(b.storage_path, db)
            print(f"      anonymous may read: {anon}  (expected False)")

    heading("WHAT TO DO WITH THIS")
    print("  * 'BLOCKED BY CSP'        -> external image; the authoriser")
    print("                               is irrelevant. Decide whether")
    print("                               to allow that host or re-upload.")
    print("  * 'NOT RECOGNISED'        -> authoriser gap; report the")
    print("                               storage_path and which field")
    print("                               actually references it.")
    print("  * 'NO SOURCE' / 'DANGLING'-> the block has no usable image;")
    print("                               a content repair, not a code fix.")
    print("  * all RECOGNISED + CSP ok -> the cause is elsewhere; capture")
    print("                               the failing request in devtools.")


def main() -> None:
    space_slug = sys.argv[1] if len(sys.argv) > 1 else "embody"
    pathway_slug = (
        sys.argv[2] if len(sys.argv) > 2 else "free-monthly-challenges"
    )
    db = SessionLocal()
    try:
        # Before anything is read, so an accidental write fails at the
        # database rather than relying on the docstring.
        db.execute(text("SET TRANSACTION READ ONLY"))
        report(db, space_slug, pathway_slug)
    finally:
        db.close()


if __name__ == "__main__":
    main()
