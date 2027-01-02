"""Did Stripe collect what we asked for?

F8. Two purchase paths take a member's money through Stripe Checkout,
and until this module existed only one of them checked the answer.

The **standalone Gathering ticket** path compared the Session's
``amount_total`` and ``currency`` against the transaction it was
fulfilling and refused on disagreement. The **Payment Option** path
read ``metadata``, ``payment_status`` and ``payment_intent`` and never
read ``amount_total`` at all — so every downstream figure (platform
fee, creator earnings, transfer, reporting) was computed from the
amount decided when the Session was *created*, and any drift was
absorbed silently.

Drift is not hypothetical: a coupon applied in the Stripe Dashboard,
automatic tax, or a currency settlement difference all change what is
actually collected without changing what we recorded.

What is compared, and against what
----------------------------------
The **purchase snapshot** — ``PaymentTransaction.gross_amount_cents``
and ``.currency``, written when the Session was created and already
net of any discount. Never the creator's *current* catalogue price: a
creator who repriced an experience mid-checkout has not changed what
this member agreed to pay, and re-deriving the expected figure would
turn their edit into a mismatch.

Three answers, not two
----------------------
``MATCH``        proceed.
``MISMATCH``     money was genuinely collected and the figures
                 disagree. No retry reconciles that — it needs a
                 person — but the money is real and must be recorded.
``UNAVAILABLE``  the payload carried no amount. That is not a
                 mismatch and must not be treated as one: we do not
                 know that anything is wrong, only that we cannot yet
                 tell. Safe to retry.

Collapsing the third into the second would refuse good purchases on a
malformed delivery; collapsing it into the first would grant access on
no evidence at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class AmountVerdict(str, Enum):
    MATCH = "match"
    MISMATCH = "mismatch"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class AmountCheck:
    """The verdict plus everything needed to record it.

    Carries both figures deliberately. An administrator resolving one
    of these needs to see what was expected *and* what arrived; a
    reason string saying only "amount mismatch" sends them to Stripe
    to find out what this object already knows.
    """
    verdict: AmountVerdict
    expected_cents: int
    expected_currency: str
    actual_cents: int | None
    actual_currency: str | None
    #: Which field disagreed — ``amount``, ``currency``, or both.
    #: Empty on MATCH and UNAVAILABLE.
    fields: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.verdict is AmountVerdict.MATCH

    def describe(self) -> str:
        """One line for an operator, with the figures in it."""
        if self.verdict is AmountVerdict.UNAVAILABLE:
            return (
                "Stripe reported no amount for this payment, so it could "
                f"not be checked against the expected "
                f"{self.expected_currency} {self.expected_cents} cents."
            )
        if self.verdict is AmountVerdict.MATCH:
            return (
                f"Verified: {self.expected_currency} "
                f"{self.expected_cents} cents."
            )
        return (
            "Stripe collected "
            f"{(self.actual_currency or '?')} "
            f"{('?' if self.actual_cents is None else self.actual_cents)} "
            "cents but this purchase expected "
            f"{self.expected_currency} {self.expected_cents} cents "
            f"({', '.join(self.fields)} disagree)."
        )


def verify_collected_amount(
    *,
    expected_cents: int,
    expected_currency: str,
    actual_cents: int | None,
    actual_currency: str | None,
) -> AmountCheck:
    """Compare what Stripe collected with what the purchase expected.

    Pure — no session, no database, no provider. Both callers hand it
    the two pairs and act on the verdict themselves, because what
    "refuse" means differs: the ticket path raises into its existing
    terminal/retryable split, while the Payment Option path records a
    blocked fulfilment and keeps the money on the books.

    ``actual_cents is None`` is UNAVAILABLE. A present ``0`` is not:
    zero is a real figure and, against a non-zero expectation, a real
    mismatch. Treating a missing value and a zero value alike is how a
    malformed payload would come to look like a free purchase.

    Currency comparison is case-insensitive — Stripe sends ``"aud"``
    and the column holds ``"AUD"`` — but a missing currency alongside
    a present amount is still a mismatch rather than unavailable: we
    can see money arrived and cannot confirm which money it was.
    """
    if actual_cents is None:
        return AmountCheck(
            verdict=AmountVerdict.UNAVAILABLE,
            expected_cents=expected_cents,
            expected_currency=(expected_currency or "").upper(),
            actual_cents=None,
            actual_currency=(actual_currency or None),
        )

    exp_cur = (expected_currency or "").upper()
    act_cur = (actual_currency or "").upper()

    fields: list[str] = []
    if int(actual_cents) != int(expected_cents):
        fields.append("amount")
    if act_cur != exp_cur:
        fields.append("currency")

    return AmountCheck(
        verdict=(
            AmountVerdict.MISMATCH if fields else AmountVerdict.MATCH
        ),
        expected_cents=expected_cents,
        expected_currency=exp_cur,
        actual_cents=int(actual_cents),
        actual_currency=act_cur or None,
        fields=tuple(fields),
    )
