"""Metrics that refuse to make numbers up.

The sale behind most of this spend happens offline, in a CRM. The ad
platforms only see it if the CRM sends it back, and most of the time it does
not. So a missing value is ``None`` and stays ``None``: ROAS becomes "n/a",
never 0, and never triggers an alert. A 0 would claim the campaign returned
nothing, which nobody measured.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

MIN_ATTRIBUTION_COVERAGE = Decimal("0.80")
"""Per-campaign ROAS enters the report only when this share of sales carries a campaign ID."""


def ratio(numerator: Decimal | None, denominator: Decimal | None) -> Decimal | None:
    if numerator is None or denominator is None or denominator == 0:
        return None
    return (numerator / denominator).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def roas(conversion_value: Decimal | None, spend: Decimal | None) -> Decimal | None:
    return ratio(conversion_value, spend)


def cpa(spend: Decimal | None, conversions: int | None) -> Decimal | None:
    return ratio(spend, Decimal(conversions) if conversions is not None else None)


def fmt(value: Decimal | None, *, places: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{places}f}"


@dataclass(frozen=True)
class Coverage:
    attributed: int
    total: int

    @property
    def share(self) -> Decimal | None:
        return ratio(Decimal(self.attributed), Decimal(self.total))

    @property
    def allows_campaign_roas(self) -> bool:
        share = self.share
        return share is not None and share >= MIN_ATTRIBUTION_COVERAGE


def campaign_roas(
    conversion_value: Decimal | None, spend: Decimal | None, coverage: Coverage
) -> Decimal | None:
    """ROAS for one campaign, or ``None`` while attribution coverage is too low to trust it."""
    return roas(conversion_value, spend) if coverage.allows_campaign_roas else None
