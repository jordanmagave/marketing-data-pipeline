"""A deterministic stand-in for an ad platform API, so everything runs offline.

The production extractors (Meta Marketing API, Google Ads API) follow this
exact shape: a class with ``datasets()``, each one a fetch function that
returns normalized rows. Only the HTTP part is missing here.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Self

from adlake.extractor import BaseExtractor, Dataset
from adlake.tables import CAMPAIGN_DAILY, CAMPAIGNS

ACCOUNT = "act_1001"
_CAMPAIGNS = (
    ("c-101", "Search | Brand", Decimal("80")),
    ("c-102", "Search | Generic", Decimal("150")),
    ("c-103", "Social | Lead form", Decimal("120")),
)


def _noise(*parts: object) -> int:
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    return int(digest[:8], 16)


def _days(start: date, end: date) -> Iterator[date]:
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


class SyntheticAdsExtractor(BaseExtractor):
    """Synthetic ad platform: three campaigns, stable numbers for any date."""

    platform = "synthetic_ads"
    default_lookback_days = 7

    @classmethod
    def from_env(cls, *, dry_run: bool = False, output_dir: str | None = None) -> Self:
        return cls(dry_run=True, output_dir=output_dir)

    @property
    def api_version(self) -> str:
        return "v1-synthetic"

    def datasets(self) -> list[Dataset]:
        return [
            Dataset("campaign_daily", CAMPAIGN_DAILY, self._daily),
            Dataset("campaigns", CAMPAIGNS, self._campaigns, kind="snapshot"),
        ]

    def _daily(self, start: date, end: date) -> Iterator[dict[str, Any]]:
        for day in _days(start, end):
            for campaign_id, name, budget in _CAMPAIGNS:
                n = _noise(day, campaign_id)
                impressions = 2_000 + n % 3_000
                clicks = impressions * (2 + n % 4) // 100
                yield {
                    "date": day,
                    "account_id": ACCOUNT,
                    "campaign_id": campaign_id,
                    "campaign_name": name,
                    "currency_code": "BRL",
                    "spend": (budget * Decimal(70 + n % 30) / 100).quantize(Decimal("0.01")),
                    "impressions": impressions,
                    "clicks": clicks,
                    "leads": clicks // 12,
                    "conversion_value": None,  # the sale happens offline; unknown is not zero
                }

    def _campaigns(self, start: date, end: date) -> Iterator[dict[str, Any]]:
        for campaign_id, name, budget in _CAMPAIGNS:
            yield {
                "account_id": ACCOUNT,
                "campaign_id": campaign_id,
                "campaign_name": name,
                "status": "ACTIVE",
                "daily_budget": budget,
                "settings": {"bidding": "maximize_conversions"},
            }
