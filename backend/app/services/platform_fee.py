"""The platform fee, calculated once.

F4. The rule was implemented seven times — six using ``round()`` and
one, the standalone Gathering ticket path, using floor division
(``gross * fee_bps // 10_000``). Floor is not a rounding convention
chosen for tickets; it is the same rule written slightly wrong, and
the specification explicitly forbids it. On a tie, or anywhere the
exact fee lands above ``.5``, the ticket path charged the creator a
cent less than every other purchase of the same amount.

Seven copies is the actual defect. A single cent of divergence is what
it produced *this* time; the next edit to a duplicated money rule
produces something else.

The convention, stated rather than inherited
--------------------------------------------
``fee = gross × bps / 10000``, rounded **half to even**, in integer
cents.

Half-to-even is what Python's ``round()`` does, and ``round()`` is
what every correct call site used — so this is the existing convention
made explicit, not a new one. That distinction matters: every
historical row was computed this way, and switching to half-up would
make this function disagree with the ledger at every tie amount.

It is computed with exact integer arithmetic rather than
``round(gross * bps / 10000)`` because the float version asks a binary
float to represent a decimal fraction and then rounds the
approximation. The results agree across every amount Fresh Collective
can charge — that agreement is asserted in the tests — but agreeing by
arithmetic is better than agreeing by luck.

Ties are reachable
------------------
A tie needs ``gross × bps ≡ 5000 (mod 10000)``. At the rates in
production — 0, 400 and 800 basis points — there are **no** solutions,
which is why the floor-vs-round divergence never produced a wrong
figure in live data. At 250, 750, 1000 or 1250 bps there are
thousands. The Organisation plan's rate is "tailored", so a tie-prone
rate is a pricing decision away rather than impossible.

What this function deliberately does not do
-------------------------------------------
* **Decide the gross.** Callers pass the amount already eligible for
  commission — the discounted amount, never the list price. Which
  amount that is belongs to the purchase, not to the arithmetic.
* **Decide the rate.** ``bps`` comes from the purchase snapshot, so a
  later plan change never reprices history. A platform-owned
  Collective and a Founding Creator both arrive here as ``0``, and
  zero needs no special case.
* **Touch processing fees.** Fresh Collective absorbs Stripe's
  processing cost; ``net_creator`` is ``gross - platform_fee`` and
  references nothing else. Two payout mechanisms depend on that
  identity.
"""

from __future__ import annotations

BASIS_POINT_DIVISOR = 10_000


def platform_fee_cents(gross_cents: int, fee_bps: int) -> int:
    """The platform's share of ``gross_cents`` at ``fee_bps``.

    Exact integer arithmetic, rounded half to even.

    >>> platform_fee_cents(1999, 800)      # A$19.99 at 8%
    160
    >>> platform_fee_cents(1999, 400)      # ...at 4%
    80
    >>> platform_fee_cents(1999, 0)        # platform-owned, or Founding
    0
    >>> platform_fee_cents(200, 250)       # an exact tie: 5.00 → even
    5
    >>> platform_fee_cents(600, 250)       # an exact tie: 15.00 → even
    15
    """
    if gross_cents < 0:
        raise ValueError(f"gross_cents must not be negative: {gross_cents}")
    if fee_bps < 0:
        raise ValueError(f"fee_bps must not be negative: {fee_bps}")
    if fee_bps > BASIS_POINT_DIVISOR:
        # 100% would leave the creator nothing, which is not a fee.
        raise ValueError(f"fee_bps must not exceed 10000: {fee_bps}")

    numerator = gross_cents * fee_bps
    whole, remainder = divmod(numerator, BASIS_POINT_DIVISOR)

    doubled = remainder * 2
    if doubled > BASIS_POINT_DIVISOR:
        return whole + 1
    if doubled < BASIS_POINT_DIVISOR:
        return whole
    # Exactly half. Round to even, matching ``round()`` — and matching
    # every row already in the ledger.
    return whole if whole % 2 == 0 else whole + 1


def net_creator_cents(gross_cents: int, fee_bps: int) -> int:
    """What the creator earns — ``gross - platform_fee``.

    Defined here beside the fee so the two can never disagree about
    what the remainder is, and so ``fee + net == gross`` holds by
    construction rather than by every caller subtracting correctly.
    """
    return gross_cents - platform_fee_cents(gross_cents, fee_bps)


def split(gross_cents: int, fee_bps: int) -> tuple[int, int]:
    """``(platform_fee, net_creator)``, for callers that want both."""
    fee = platform_fee_cents(gross_cents, fee_bps)
    return fee, gross_cents - fee


__all__ = [
    "BASIS_POINT_DIVISOR",
    "net_creator_cents",
    "platform_fee_cents",
    "split",
]
