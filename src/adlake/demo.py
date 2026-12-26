"""One week of synthetic ad data, loaded twice into a recording warehouse.

    uv run python -m adlake.demo

Shows the statements a real load sends to BigQuery, that the second load is
the same MERGE (so nothing duplicates), and that ROAS stays "n/a" when the
sale value is unknown.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from adlake.fakes import RecordingWarehouse
from adlake.loader import WarehouseLoader
from adlake.metrics import Coverage, campaign_roas, cpa, fmt
from adlake.synthetic import SyntheticAdsExtractor
from adlake.tables import CAMPAIGN_DAILY

TODAY = date(2026, 11, 16)


def main() -> None:
    warehouse = RecordingWarehouse()
    loader = WarehouseLoader(warehouse, project="demo-project", dataset="marketing_raw")
    start, end = date(2026, 11, 9), date(2026, 11, 15)
    for attempt in (1, 2):
        extractor = SyntheticAdsExtractor(loader=loader, today=TODAY, run_id=f"demo-run-{attempt}")
        for result in extractor.run(start, end):
            print(f"run {attempt}: {result.table:<20} {result.status:<8} rows={result.rows_loaded}")

    merges = warehouse.merges()
    print(f"\n{len(merges)} MERGE statements; the first one:\n")
    print(merges[0])

    rows = [r for t, rs in warehouse.loads.items() if CAMPAIGN_DAILY.name in t for r in rs]
    spend = sum((Decimal(r["spend"]) for r in rows), Decimal(0)) / 2  # loaded twice, merged once
    leads = sum(int(r["leads"]) for r in rows) // 2
    coverage = Coverage(attributed=3, total=56)
    print(f"\nweek spend {spend:.2f} | leads {leads} | CPA {fmt(cpa(spend, leads))}")
    shown = fmt(campaign_roas(None, spend, coverage))
    print(f"ROAS {shown} (sale value unknown, coverage {fmt(coverage.share)})")


if __name__ == "__main__":
    main()
