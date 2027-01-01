"""Retry the Connect transfers that are owed and unsent.

Exists because sending money is a network call that can fail for reasons
that clear on their own. The most common is not an outage at all: a transfer
tied to a charge that has not settled yet is refused for insufficient
balance, and the identical call succeeds a little later. Verified against
real Stripe behaviour in Phase 0.

What it looks at, and nothing else
----------------------------------
``payout_model = 'connect' AND connect_transfer_status = 'pending'``.

* ``manual`` and ``not_applicable`` rows are none of its business — their
  creator share is paid by batch, or there is no share at all.
* ``awaiting_payment`` rows are deliberately excluded. A transfer applies to
  them but is not yet due, and an abandoned Checkout Session sits there
  forever. Sweeping them would mean sending FC's money before the customer's
  arrived.
* ``sent`` rows are finished, and ``failed`` rows are terminal by
  classification rather than by exhaustion.

There is no permanent give-up. A row whose transfer keeps failing for a
retryable reason stays ``pending`` and keeps being tried; once its attempt
count passes :data:`connect_transfers.ATTENTION_ATTEMPTS` it is reported as
needing a look. A row marked done would be money quietly never sent, which
is the one outcome worth engineering against.

Missing fees
------------
A row can be ``pending`` with no processing fee — the webhook could not read
it, or a delayed payment settled after fulfilment. The sweeper still tries to
resolve it from Stripe, because it is Fresh Collective's cost of sale and
belongs on the row, but an unreadable fee no longer stops the transfer: the
creator is sent ``net_creator_amount_cents``, which does not depend on it.
Fresh Collective absorbs the processing cost out of its own commission.

What does stop a transfer is the payment itself not having succeeded. That is
checked against the ledger on every pass, and believed over the ledger when
Stripe is reached and disagrees.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

import stripe
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.checkout.stripe_client import get_stripe
from app.models.payment import (
    ConnectTransferStatus,
    PaymentTransaction,
    PaymentTransactionStatus,
    PayoutModel,
)
from app.services import connect_transfers

logger = logging.getLogger(__name__)

#: The ids of the rows still owed go here instead of to ``logger``.
#: Render keeps them; error reporting never sees them, as an issue or
#: as a breadcrumb on one. The ``.ids`` suffix is what arranges that —
#: see ``RENDER_ONLY_LOGGER_SUFFIX`` in ``app/core/observability.py``.
id_logger = logging.getLogger(__name__ + ".ids")

#: Transactions considered per run. Bounded so one invocation cannot run
#: unboundedly long; anything left over is picked up by the next run.
DEFAULT_BATCH_SIZE = 50


@dataclass
class SweepReport:
    considered: int = 0
    sent: int = 0
    still_pending: int = 0
    failed: int = 0
    skipped: int = 0
    fee_resolved: int = 0
    #: Rows whose Stripe processing fee could not be read. Bookkeeping only:
    #: the fee is Fresh Collective's cost of sale, not a deduction from the
    #: creator, so it no longer gates the transfer. A row counted here has
    #: still been sent.
    fee_unavailable: int = 0
    #: Owed, but held out of the queue while their charge is contested.
    held_by_dispute: int = 0
    #: Rows whose attempt count has passed the attention threshold. Reported
    #: rather than written off.
    needs_attention: list[str] = field(default_factory=list)

    def as_log_fields(self) -> dict[str, object]:
        return {
            "considered": self.considered,
            "sent": self.sent,
            "still_pending": self.still_pending,
            "failed": self.failed,
            "skipped": self.skipped,
            "fee_resolved": self.fee_resolved,
            "fee_unavailable": self.fee_unavailable,
            "held_by_dispute": self.held_by_dispute,
            "needs_attention": len(self.needs_attention),
        }


def _claim_ids(db: Session, *, limit: int) -> list[str]:
    """The owed-and-unsent transfers, oldest first.

    Ids only, and read without locking: each is re-read under its own row
    lock inside :func:`connect_transfers.execute_transfer`, which is where
    two workers racing on the same row resolve to one transfer. Selecting a
    row here that another worker takes first is harmless — the loser's
    attempt returns ``skipped``.
    """
    rows = db.execute(
        text(
            """
            SELECT id
            FROM payment_transactions
            WHERE payout_model = 'connect'
              AND connect_transfer_status = 'pending'
              AND provider_transfer_id IS NULL
              -- A contested charge does not keep paying its creator. The
              -- transfer stays owed; the hold lifts when the dispute closes
              -- in FC's favour. Counted separately below so a held row is
              -- reported rather than silently stalled.
              AND connect_dispute_opened_at IS NULL
              -- F2. Nor does a purchase that delivered nothing. Money was
              -- collected and no grants were written, so there is nothing
              -- for the creator to be paid for yet.
              --
              -- Written as a query condition, exactly as
              -- ``payout_batch_orchestration`` writes it for the manual
              -- queue, rather than by flipping the row out of ``pending``:
              -- if an operator resolves the block and fulfilment is
              -- applied, the row becomes claimable again by itself, with
              -- no clearing step to forget.
              --
              -- ``execute_transfer`` re-checks this under the row lock, so
              -- the two inline callers that bypass this query are covered
              -- too. Excluding it here as well keeps a permanently blocked
              -- row from being claimed every tick and inflating its
              -- attempt count into a false "transfer needs attention".
              AND fulfilment_status IS DISTINCT FROM 'blocked'
            ORDER BY created_at ASC
            LIMIT :limit
            """
        ),
        {"limit": limit},
    ).all()
    return [row[0] for row in rows]


#: ``_resolve_missing_fee`` returns this instead of a bool when Stripe says
#: the payment has not succeeded. That is not a bookkeeping problem like an
#: unreadable fee — it means the money is not in, and nothing may be sent.
#: Kept as a distinct value because the two used to be the same ``False``,
#: and collapsing them again would transfer against an unsucceeded payment.
PAYMENT_NOT_SUCCEEDED = "payment_not_succeeded"


def _resolve_missing_fee(
    db: Session, txn: PaymentTransaction,
) -> bool | str:
    """Fetch the actual processing fee for a row that lacks one.

    Returns True when the row now has a fee, False when the fee could not
    be read — which no longer blocks the transfer, because Fresh Collective
    absorbs that cost and the creator's share does not depend on it — and
    :data:`PAYMENT_NOT_SUCCEEDED` when Stripe says the payment is not in,
    which does block.

    Never estimates the fee.
    """
    if txn.processing_fee_cents is not None:
        return True
    if not txn.provider_payment_intent_id:
        logger.warning(
            "connect sweeper: txn=%s has no payment intent to read a fee from",
            txn.id,
        )
        return False

    api = get_stripe()
    try:
        pi = api.PaymentIntent.retrieve(
            txn.provider_payment_intent_id,
            expand=["latest_charge.balance_transaction"],
        )
    except Exception as exc:  # noqa: BLE001 — logged, retried next run
        logger.warning(
            "connect sweeper: txn=%s could not read its payment: %s", txn.id, exc,
        )
        return False

    if getattr(pi, "status", None) != "succeeded":
        # Should not happen for a ``pending`` row, but if it does, the money
        # is not in and nothing should be sent.
        logger.error(
            "connect sweeper: txn=%s is owed a transfer but its payment status "
            "is %r — not sending", txn.id, getattr(pi, "status", None),
        )
        return PAYMENT_NOT_SUCCEEDED

    charge = getattr(pi, "latest_charge", None)
    fee: int | None = None
    if charge is not None and not isinstance(charge, str):
        cid = getattr(charge, "id", None)
        if cid and not txn.provider_charge_id:
            txn.provider_charge_id = cid
        bt = getattr(charge, "balance_transaction", None)
        if bt is not None and hasattr(bt, "fee"):
            fee = int(bt.fee)

    if fee is None:
        logger.warning(
            "connect sweeper: txn=%s payment succeeded but its balance "
            "transaction carries no fee yet", txn.id,
        )
        db.commit()   # keep any charge id we did learn
        return False

    txn.processing_fee_cents = fee
    db.commit()
    logger.info("connect sweeper: txn=%s processing fee resolved as %s", txn.id, fee)
    return True


def sweep_pending_transfers(
    db: Session, *, limit: int = DEFAULT_BATCH_SIZE, now: datetime | None = None,
) -> SweepReport:
    """One bounded pass over the owed transfers."""
    report = SweepReport()
    report.held_by_dispute = int(
        db.execute(
            text(
                """
                SELECT COUNT(*) FROM payment_transactions
                WHERE payout_model = 'connect'
                  AND connect_transfer_status = 'pending'
                  AND provider_transfer_id IS NULL
                  AND connect_dispute_opened_at IS NOT NULL
                """
            )
        ).scalar()
        or 0
    )
    if report.held_by_dispute:
        logger.warning(
            "connect sweeper: %s owed transfer(s) held while their charge is "
            "disputed", report.held_by_dispute,
        )
    ids = _claim_ids(db, limit=limit)
    report.considered = len(ids)
    if not ids:
        return report

    logger.info("connect sweeper: %s transfer(s) owed", len(ids))

    for txn_id in ids:
        txn = (
            db.query(PaymentTransaction)
            .filter(PaymentTransaction.id == txn_id)
            .first()
        )
        if txn is None:
            report.skipped += 1
            continue

        # Re-checked rather than trusted from the claim query: another
        # worker may have finished this row since.
        if (
            txn.payout_model != PayoutModel.connect.value
            or txn.connect_transfer_status != ConnectTransferStatus.pending.value
            or txn.provider_transfer_id
        ):
            report.skipped += 1
            continue

        # Nothing is sent for a payment the ledger does not call succeeded.
        # ``mark_transfer_owed`` already requires it before a row becomes
        # ``pending``, so this is the second lock on the same door — and it
        # is the one that does not depend on reading Stripe.
        if txn.status != PaymentTransactionStatus.succeeded:
            logger.error(
                "connect sweep: txn=%s is pending a transfer but its ledger "
                "status is %r — not sending",
                txn_id, getattr(txn.status, "value", txn.status),
            )
            report.still_pending += 1
            continue

        if txn.processing_fee_cents is None:
            # Worth one attempt — the fee is FC's cost of sale and belongs on
            # the row — but an unreadable fee must not gate the payment. The
            # creator's share is ``net_creator_amount_cents``, which does not
            # depend on it, so refusing here would strand a transfer that was
            # always sendable.
            fee_outcome = _resolve_missing_fee(db, txn)
            if fee_outcome == PAYMENT_NOT_SUCCEEDED:
                # Stripe disagrees with the ledger. Believe Stripe.
                report.still_pending += 1
                continue
            if fee_outcome:
                report.fee_resolved += 1
            else:
                report.fee_unavailable += 1
                logger.warning(
                    "connect sweep: txn=%s processing fee unreadable; "
                    "transferring anyway — the creator's share does not "
                    "depend on it",
                    txn_id,
                )

        outcome = connect_transfers.execute_transfer(
            db, payment_transaction_id=txn_id, now=now,
        )

        if outcome.status == ConnectTransferStatus.sent.value:
            report.sent += 1
        elif outcome.status == ConnectTransferStatus.failed.value:
            report.failed += 1
        elif outcome.status == ConnectTransferStatus.pending.value:
            report.still_pending += 1
        else:
            report.skipped += 1

        db.refresh(txn)
        if (
            txn.connect_transfer_status == ConnectTransferStatus.pending.value
            and (txn.transfer_attempt_count or 0) >= connect_transfers.ATTENTION_ATTEMPTS
        ):
            report.needs_attention.append(txn.id)

    if report.needs_attention:
        # Still owed, and never mistaken for resolved. The ids go to the
        # Render-only logger and the level is WARNING, for one reason
        # each: the cron script turns this same condition into a single
        # counted summary, so an ERROR here would file the same problem
        # twice, and a breadcrumb would carry the ids alongside the
        # summary that deliberately omits them.
        id_logger.warning(
            "connect sweeper: %s transfer(s) still owed after %s+ attempts: %s",
            len(report.needs_attention),
            connect_transfers.ATTENTION_ATTEMPTS,
            ", ".join(report.needs_attention),
        )

    logger.info("connect sweeper: finished %s", report.as_log_fields())
    return report
