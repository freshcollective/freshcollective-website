"""F4 — one fee calculation, and it is the right one.

The rule was implemented seven times. Six used ``round()``; the
standalone Gathering ticket path used floor division
(``gross * fee_bps // 10_000``). Floor was never a convention chosen
for tickets — it is the same rule written slightly wrong, and the
specification forbids it. Wherever the exact fee landed above ``.5``,
a ticket charged its creator a cent less than an identical purchase
made any other way.

Seven copies is the defect. One cent is what it produced this time.

How the expected values here are obtained
-----------------------------------------
By hand, or by an independent formula — never by calling the function
under test. A test that computes its expectation with
``platform_fee_cents`` asserts only that the function is
deterministic, which was never in doubt; it would have agreed with the
floor version just as happily.

Where an exact figure is written in a table below, it was worked out
from the money: A$19.99 at 8% is 159.92 cents, which rounds to 160.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_platform_fee_is_one_calculation.py
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from app.services.platform_fee import (
    net_creator_cents,
    platform_fee_cents,
    split,
)


def _independent(gross: int, bps: int) -> int:
    """The same convention via a different mechanism.

    ``Decimal`` with ``ROUND_HALF_EVEN`` rather than the module's
    integer ``divmod``, so agreement between them is evidence about
    the convention and not about one implementation.
    """
    return int(
        (Decimal(gross) * Decimal(bps) / Decimal(10_000)).quantize(
            Decimal("1"), rounding=ROUND_HALF_EVEN,
        )
    )


# ---------------------------------------------------------------------------
# Worked figures
# ---------------------------------------------------------------------------


class TestExactExpectedFigures:
    @pytest.mark.parametrize(
        "gross,bps,fee,net",
        [
            # A$19.99 — the awkward value the brief asks for, at each
            # live rate. 1999 × 8% = 159.92 → 160.
            (1999, 800, 160, 1839),
            # 1999 × 4% = 79.96 → 80.
            (1999, 400, 80, 1919),
            # Community and Founding Creator, and platform-owned.
            (1999, 0, 0, 1999),
            # A round price, so the fee is exact and no rounding is
            # involved at all: 10000 × 8% = 800.
            (10000, 800, 800, 9200),
            (10000, 400, 400, 9600),
            # One cent, the smallest chargeable amount. 1 × 8% = 0.08,
            # which rounds to nothing — the creator keeps the cent.
            (1, 800, 0, 1),
            # Just under a half-cent: 1993 × 8% = 159.44 → 159.
            (1993, 800, 159, 1834),
            # Just over: 1994 × 8% = 159.52 → 160.
            (1994, 800, 160, 1834),
            # Large but plausible — A$9,999.99 at 8% = 79999.92 → 80000.
            (999999, 800, 80000, 919999),
            # Zero gross. A complimentary grant is recorded as a $0
            # row, and zero of anything is zero.
            (0, 800, 0, 0),
        ],
    )
    def test_the_fee_and_the_earnings(self, gross, bps, fee, net):
        assert platform_fee_cents(gross, bps) == fee
        assert net_creator_cents(gross, bps) == net
        assert fee + net == gross

    def test_the_floor_version_would_have_disagreed(self):
        """The defect, demonstrated rather than described.

        A$19.99 at 8% is 159.92. Floor gives 159 and keeps a cent that
        belongs to the creator; the correct convention gives 160.
        """
        gross, bps = 1999, 800
        assert gross * bps // 10_000 == 159
        assert platform_fee_cents(gross, bps) == 160


class TestTheRoundingConventionIsHalfToEven:
    @pytest.mark.parametrize("bps", [250, 750, 1000, 1250])
    def test_every_tie_rounds_to_even(self, bps):
        """Ties exist at these rates in their thousands. Each one must
        land on the even neighbour, which is what ``round()`` did and
        therefore what every historical row already records."""
        ties = [
            g for g in range(0, 20_000)
            if (g * bps) % 10_000 == 5_000
        ]
        assert ties, f"no ties at {bps} bps — the test proves nothing"
        for gross in ties:
            whole = (gross * bps) // 10_000
            expected = whole if whole % 2 == 0 else whole + 1
            assert platform_fee_cents(gross, bps) == expected, (
                f"{gross} at {bps}bps"
            )

    @pytest.mark.parametrize("bps", [0, 400, 800])
    def test_no_ties_exist_at_the_live_rates(self, bps):
        """Recorded because it is the reason the floor defect never
        corrupted production data — and because it stops being true
        the day a rate changes."""
        assert not [
            g for g in range(0, 100_000)
            if (g * bps) % 10_000 == 5_000
        ]

    @pytest.mark.parametrize("bps", [0, 250, 400, 750, 800, 1000, 1250, 9999])
    def test_it_agrees_with_an_independent_implementation(self, bps):
        """Decimal ROUND_HALF_EVEN over the module's integer divmod,
        across every amount and rate combination that matters."""
        for gross in list(range(0, 3000)) + list(range(99_000, 100_100)):
            assert platform_fee_cents(gross, bps) == _independent(gross, bps)


class TestNoRoundingLossesOrGains:
    @pytest.mark.parametrize("bps", [0, 250, 400, 800, 1000])
    def test_the_split_always_sums_to_the_gross(self, bps):
        """The invariant that makes a rounding convention safe: the
        member's money is fully allocated, never created or lost."""
        for gross in range(0, 5000):
            fee, net = split(gross, bps)
            assert fee + net == gross
            assert 0 <= fee <= gross

    def test_a_zero_rate_never_takes_anything(self):
        for gross in range(0, 5000):
            assert platform_fee_cents(gross, 0) == 0

    def test_a_full_rate_leaves_nothing(self):
        """10000 bps is the boundary, not a supported price."""
        assert platform_fee_cents(5000, 10_000) == 5000
        assert net_creator_cents(5000, 10_000) == 0


class TestItRefusesNonsense:
    @pytest.mark.parametrize(
        "gross,bps", [(-1, 800), (100, -1), (100, 10_001)],
    )
    def test_invalid_input_raises(self, gross, bps):
        """Better a loud failure than a negative fee silently recorded
        against a creator."""
        with pytest.raises(ValueError):
            platform_fee_cents(gross, bps)


# ---------------------------------------------------------------------------
# Every path now agrees
# ---------------------------------------------------------------------------


class TestEveryPurchaseMechanismUsesIt:
    """The duplication is the defect, so its absence is the fix.

    Source-level, deliberately and as the exception rather than the
    rule: what is being asserted is that no *second* implementation
    exists, and absence cannot be demonstrated behaviourally by
    exercising the paths that are present.
    """

    PATHS = (
        "app/services/gathering_tickets.py",
        "app/checkout/routes.py",
        "app/services/checkout_orchestration.py",
        "app/services/finite_plan_lifecycle.py",
        "app/services/collective_membership_lifecycle.py",
        "app/webhooks/finite_plan_handlers.py",
    )

    @pytest.mark.parametrize("path", PATHS)
    def test_the_path_calls_the_shared_function(self, path):
        from pathlib import Path

        src = Path(path).read_text()
        assert "_platform_fee." in src, f"{path} does not use the module"

    def test_no_file_recomputes_the_formula(self):
        """An eighth copy would be invisible to every test above,
        because it would agree with the module until somebody edited
        one of them."""
        import re
        from pathlib import Path

        pattern = re.compile(
            r"(basis_points|fee_bps|bps)\s*(/|//)\s*10[_ ]?000",
        )
        offenders: list[str] = []
        for path in Path("app").rglob("*.py"):
            if path.name == "platform_fee.py":
                continue
            for i, line in enumerate(path.read_text().splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#") or stripped.startswith("*"):
                    continue          # a comment describing the rule
                if pattern.search(line):
                    offenders.append(f"{path}:{i}")
        assert offenders == [], (
            f"the fee formula is written out again at: {offenders}"
        )

    def test_the_ticket_path_no_longer_floors(self):
        from pathlib import Path

        src = Path("app/services/gathering_tickets.py").read_text()
        # Mentioned in the explanatory comment, which is wanted; what
        # must not exist is the expression.
        code = "\n".join(
            line for line in src.splitlines()
            if not line.strip().startswith("#")
        )
        assert "// 10_000" not in code
        assert "// 10000" not in code


class TestInstalmentAllocationIsUntouched:
    """Two different roundings, deliberately separate.

    ``allocate_instalments`` splits the agreed **total** across N
    payments — ``total // count`` each, with the remainder on the final
    one — so the schedule sums to what the member agreed. The platform
    fee then applies per invoice, to whatever that invoice collected.

    They must not be conflated. Collapsing the fee's half-to-even into
    the allocation's floor-plus-remainder, or the reverse, would either
    change what the member is charged in total or leave the fee
    disagreeing with the gross it is taken from.
    """

    @pytest.mark.parametrize(
        "total,count,base,final",
        [
            # A$130 over three: 43.33 / 43.33 / 43.34. The brief's
            # worked example, figures taken from the money.
            (13000, 3, 4333, 4334),
            # Even division leaves no remainder to place.
            (12000, 3, 4000, 4000),
            # A$19.99 over two: 9.99 / 10.00.
            (1999, 2, 999, 1000),
            # One instalment is the whole amount.
            (1999, 1, 1999, 1999),
        ],
    )
    def test_the_schedule_sums_to_the_agreed_total(
        self, total, count, base, final,
    ):
        from app.services.discount_pricing import allocate_instalments

        assert allocate_instalments(total, count) == (base, final)
        assert base * (count - 1) + final == total

    def test_the_fee_applies_per_instalment_not_to_the_total(self):
        """Each invoice is its own transaction and carries its own fee,
        computed from that invoice's gross. Worked by hand: 4333 at 8%
        is 346.64 → 347; 4334 at 8% is 346.72 → 347.
        """
        assert platform_fee_cents(4333, 800) == 347
        assert platform_fee_cents(4334, 800) == 347

    def test_per_instalment_fees_may_not_sum_to_the_fee_on_the_total(self):
        """Recorded because it looks like a bug and is not.

        A$130 at 8% is 1040 cents. Three instalment fees of 347, 347
        and 347 sum to 1041 — one cent more, because each invoice
        rounds independently. That is inherent to charging a fee per
        payment, and it is the existing agreed behaviour: the member's
        total is unchanged, and no instalment's own fee is wrong.
        """
        from app.services.discount_pricing import allocate_instalments

        base, final = allocate_instalments(13000, 3)
        per_instalment = (
            platform_fee_cents(base, 800) * 2
            + platform_fee_cents(final, 800)
        )
        assert per_instalment == 1041
        assert platform_fee_cents(13000, 800) == 1040
        # What must hold is that the member pays the agreed total.
        assert base * 2 + final == 13000
