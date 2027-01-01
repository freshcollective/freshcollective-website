"""FC-API-12 — read-only evidence gathering for the incident window.

Answers the two questions the investigation could not answer from code:

1. **Were scheduled-post notifications silently lost?** The publisher
   stamps ``notifications_processed_at`` and commits *before* it
   dispatches. If the pool was exhausted at dispatch, the exception was
   logged and the row now looks processed — so no later tick will ever
   retry it. A post published inside the window whose members never
   received an email is the lasting damage from this incident, and this
   is how to find it.

2. **What does the pool look like now?** The running totals the new
   telemetry has accumulated since the process started — peak
   checkouts, saturation events, the longest hold and which surface
   held it.

**Strictly read-only.** Every statement is a ``SELECT``. Nothing is
inserted, updated or deleted, no notification is resent, and no
``notifications_processed_at`` is cleared — reversing that marker would
re-send historical email to real members, which is expressly not what
this incident calls for. The queries here *identify* affected rows and
stop there.

Usage
-----
Run from the backend directory, against whichever database
``DATABASE_URL`` names. For production, run it from an empty directory
so ``Settings`` does not read a local ``.env`` (see
``docs`` note on settings resolution), or set ``DATABASE_URL``
explicitly::

    cd backend
    .venv/bin/python scripts/diagnose_fc_api_12_window.py \\
        --from "2027-01-01T17:30" --to "2027-01-01T20:00"

Times are **naive UTC**, matching how every timestamp in this schema is
stored. Omit the window to default to the last 24 hours.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta


def _parse(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise SystemExit(
            f"Could not read {value!r} as a naive ISO timestamp, "
            "e.g. 2027-01-01T18:40"
        )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--from", dest="start", help="window start (naive UTC ISO)")
    ap.add_argument("--to", dest="end", help="window end (naive UTC ISO)")
    args = ap.parse_args()

    end = _parse(args.end) if args.end else datetime.utcnow()
    start = _parse(args.start) if args.start else end - timedelta(hours=24)
    if start >= end:
        raise SystemExit("--from must be earlier than --to")

    from sqlalchemy import text

    from app.core.database import SessionLocal, engine
    from app.core.pool_telemetry import pool_snapshot

    print(f"FC-API-12 diagnostics · window {start.isoformat()} → {end.isoformat()} (UTC)")
    print("=" * 78)

    # ── 1. Pool state ────────────────────────────────────────────────
    #
    # Read first, and before any query of our own, so the figures
    # describe the process as found rather than as this script left it.
    print("\n[1] Connection pool — current state and running totals")
    snap = pool_snapshot(engine)
    for key in (
        "pool_size", "max_overflow", "capacity", "checked_out", "overflow",
        "peak_checked_out", "peak_overflow", "saturation_events", "timeouts",
        "wait_count", "wait_avg", "wait_max", "wait_over_warn",
        "hold_count", "hold_avg", "hold_max", "hold_max_label",
        "hold_over_warn",
    ):
        print(f"    {key:>20}: {snap.get(key)}")
    print(
        "    note: totals accumulate from process start, so a recent "
        "restart\n          resets them. They describe this process, not the "
        "incident."
    )

    with SessionLocal() as db:
        # ── 2. Posts published in the window ─────────────────────────
        print("\n[2] Scheduled posts that published inside the window")
        rows = db.execute(text("""
            SELECT p.id,
                   p.space_id,
                   s.slug              AS space_slug,
                   p.publication_status,
                   p.scheduled_for,
                   p.published_at,
                   p.notifications_processed_at
              FROM community_posts p
              LEFT JOIN spaces s ON s.id = p.space_id
             WHERE p.published_at >= :start
               AND p.published_at <  :end
               AND p.scheduled_for IS NOT NULL
             ORDER BY p.published_at
        """), {"start": start, "end": end}).mappings().all()
        if not rows:
            print("    none — no scheduled post published in this window.")
        for r in rows:
            print(
                f"    {r['published_at']}  {r['space_slug'] or r['space_id']:<20} "
                f"status={r['publication_status']:<10} "
                f"notif_stamped={r['notifications_processed_at']}"
            )

        # ── 3. The two shapes a lost notification leaves ─────────────
        #
        # The scheduled publisher uses the LEGACY notification path
        # (``notification_service.trigger_new_post``), not the comms
        # layer — so the evidence is in ``notifications``, not
        # ``communication_events``. Rows are linked by post id inside
        # ``url``, which is the only reference that table carries.
        #
        # Two distinct failures, both unretryable once
        # ``notifications_processed_at`` is stamped:
        #
        #   a) no rows at all  — ``trigger_new_post`` died before
        #      creating any, i.e. the pool refused it at its very first
        #      ``SessionLocal()``.
        #   b) rows created, but fewer than expected — the loop stopped
        #      partway.
        #
        # **What ``email_sent_at`` does and does not mean.** Two things
        # make it a weaker signal than it looks, both verified in
        # ``notification_service.trigger_new_post``:
        #
        #   * ``email_service.send`` swallows every provider failure
        #     ("Callers never see an exception") and ``email_sent_at`` is
        #     stamped immediately after it returns. So it records *an
        #     attempt*, not an acceptance by Resend.
        #   * The ``new_post_email`` preference **defaults to False**, so
        #     most members are legitimately never emailed and NULL is the
        #     normal case, not a fault.
        #
        # Taken together, a naive "n of m emailed" reading would flag
        # almost every healthy post as partial. This section therefore
        # reports the counts and refuses to classify on them — the only
        # unambiguous signal available here is a post stamped as
        # processed with **zero** notification rows.
        print("\n[3] Notification outcome per published post")
        print("    (legacy `notifications` table — the path the publisher uses)")
        outcome = db.execute(text("""
            SELECT p.id,
                   s.slug                                    AS space_slug,
                   p.published_at,
                   p.notifications_processed_at,
                   COUNT(n.id)                               AS notif_rows,
                   COUNT(n.id) FILTER (
                       WHERE n.email_sent_at IS NOT NULL
                   )                                         AS emails_sent
              FROM community_posts p
              LEFT JOIN spaces s ON s.id = p.space_id
              LEFT JOIN notifications n
                     ON n.url LIKE '%' || p.id || '%'
             WHERE p.published_at >= :start
               AND p.published_at <  :end
               AND p.scheduled_for IS NOT NULL
             GROUP BY p.id, s.slug, p.published_at,
                      p.notifications_processed_at
             ORDER BY p.published_at
        """), {"start": start, "end": end}).mappings().all()

        if not outcome:
            print("    none — no scheduled post published in this window.")
        flagged = 0
        for r in outcome:
            rows, attempted = r["notif_rows"], r["emails_sent"]
            stamped = r["notifications_processed_at"] is not None
            if stamped and rows == 0:
                verdict = "NO NOTIFICATION ROWS — investigate"
                flagged += 1
            elif not stamped:
                verdict = "not yet dispatched (still retryable)"
            else:
                verdict = f"{rows} rows, {attempted} email attempt(s)"
            print(
                f"    {r['published_at']}  {r['space_slug'] or '?':<20} "
                f"{verdict}"
            )

        print(
            "\n    Reading this honestly:\n"
            "      * `email attempt(s)` counts calls to the provider, NOT\n"
            "        deliveries — the send path swallows provider failures and\n"
            "        stamps `email_sent_at` regardless.\n"
            "      * A low attempt count is usually CORRECT: the\n"
            "        `new_post_email` preference defaults to False, so most\n"
            "        members are deliberately not emailed.\n"
            "      * Only `NO NOTIFICATION ROWS` is an unambiguous signal, and\n"
            "        even then a Collective with no other members legitimately\n"
            "        produces none — check the member count before concluding."
        )
        if flagged:
            print(
                f"\n    {flagged} post(s) need a look. **Do not re-send from "
                "here** — this script only reads, and reversing\n    "
                "`notifications_processed_at` would re-send historical email "
                "to real members."
            )

        # ── 4. Scheduled posts still waiting ─────────────────────────
        print("\n[4] Scheduled posts still pending (should be empty if healthy)")
        pending = db.execute(text("""
            SELECT p.id, s.slug AS space_slug, p.scheduled_for
              FROM community_posts p
              LEFT JOIN spaces s ON s.id = p.space_id
             WHERE p.publication_status = 'scheduled'
               AND p.scheduled_for IS NOT NULL
               AND p.scheduled_for < :now
             ORDER BY p.scheduled_for
        """), {"now": datetime.utcnow()}).mappings().all()
        if not pending:
            print("    none — nothing overdue. Publication recovered cleanly.")
        for r in pending:
            print(f"    OVERDUE  due={r['scheduled_for']}  {r['space_slug']}  {r['id']}")

    print("\n" + "=" * 78)
    print("Read-only: no row was written, and no notification re-sent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
