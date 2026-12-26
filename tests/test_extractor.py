from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any, Self

import pytest

from adlake.extractor import BaseExtractor, ConfigError, Dataset
from adlake.fakes import RecordingWarehouse
from adlake.loader import WarehouseLoader
from adlake.synthetic import SyntheticAdsExtractor
from adlake.tables import CAMPAIGN_DAILY, PIPELINE_RUNS

TODAY = date(2026, 11, 16)
START, END = date(2026, 11, 9), date(2026, 11, 15)


def loader() -> tuple[RecordingWarehouse, WarehouseLoader]:
    warehouse = RecordingWarehouse()
    return warehouse, WarehouseLoader(warehouse, "p", "raw")


def test_a_real_run_loads_both_datasets_and_logs_each() -> None:
    warehouse, wl = loader()

    results = SyntheticAdsExtractor(loader=wl, today=TODAY, run_id="r1").run(START, END)

    assert [(r.dataset, r.status, r.rows_fetched) for r in results] == [
        ("campaign_daily", "success", 21),
        ("campaigns", "success", 3),
    ]
    runs = warehouse.loads[f"p.raw.{PIPELINE_RUNS.name}"]
    assert [r["dataset_name"] for r in runs] == ["campaign_daily", "campaigns"]
    assert {r["run_id"] for r in runs} == {"r1"}


def test_snapshots_get_todays_date_and_rows_get_the_api_version() -> None:
    warehouse, wl = loader()

    SyntheticAdsExtractor(loader=wl, today=TODAY).run(START, END, only={"campaigns"})

    rows = next(rs for table, rs in warehouse.loads.items() if "_stg_ads_campaigns" in table)
    assert {r["snapshot_date"] for r in rows} == {"2026-11-16"}
    assert {r["_source_api_version"] for r in rows} == {"v1-synthetic"}


def test_the_synthetic_source_is_deterministic() -> None:
    extractor = SyntheticAdsExtractor(dry_run=True, today=TODAY)
    [daily, _] = extractor.datasets()

    assert list(daily.fetch(START, START)) == list(daily.fetch(START, START))


def test_unknown_datasets_are_refused() -> None:
    with pytest.raises(ValueError, match="Unknown dataset"):
        SyntheticAdsExtractor(dry_run=True).run(START, END, only={"nope"})


def test_a_real_run_needs_a_loader() -> None:
    with pytest.raises(ValueError, match="WarehouseLoader"):
        SyntheticAdsExtractor()


def test_dry_run_writes_jsonl_and_touches_no_warehouse(tmp_path: Path) -> None:
    results = SyntheticAdsExtractor(dry_run=True, output_dir=tmp_path, today=TODAY).run(START, END)

    assert {r.status for r in results} == {"dry_run"}
    lines = (tmp_path / "ads_campaign_daily.jsonl").read_text().splitlines()
    assert len(lines) == 21
    assert '"conversion_value": null' in lines[0]


SECRET = "super-secret-token-123"  # noqa: S105 - a fake, to prove it is redacted


class Broken(BaseExtractor):
    platform = "broken"

    def __init__(self, fetch: Any, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._fetch = fetch

    @classmethod
    def from_env(cls, *, dry_run: bool = False, output_dir: str | None = None) -> Self:
        raise ConfigError(f"missing BROKEN_TOKEN (had access_token={SECRET})")

    def secrets(self) -> list[str]:
        return [SECRET]

    def datasets(self) -> list[Dataset]:
        return [
            Dataset("bad", CAMPAIGN_DAILY, self._fetch),
            Dataset("good", CAMPAIGN_DAILY, lambda s, e: iter(())),
        ]


def _boom(start: date, end: date) -> Iterator[dict[str, Any]]:
    if start <= end:
        raise RuntimeError(f"401 for https://api.test/?access_token={SECRET}")
    yield {}


def test_one_failing_dataset_does_not_stop_the_others_and_its_error_is_redacted() -> None:
    warehouse, wl = loader()

    results = Broken(_boom, loader=wl, today=TODAY).run(START, END)

    assert [r.status for r in results] == ["failed", "success"]
    assert results[0].error is not None
    assert SECRET not in results[0].error
    assert "access_token=***" in results[0].error
    logged = warehouse.loads[f"p.raw.{PIPELINE_RUNS.name}"]
    assert SECRET not in str(logged)


def test_an_empty_fact_window_is_noted() -> None:
    _, wl = loader()

    [_, good] = Broken(_boom, loader=wl, today=TODAY).run(START, END)

    assert good.note is not None
    assert good.note.startswith("0 rows in the window")


def test_a_failing_run_log_never_fails_the_load() -> None:
    warehouse, wl = loader()
    warehouse.existing.add(f"p.raw.{PIPELINE_RUNS.name}")
    warehouse.fail_on = PIPELINE_RUNS.name

    results = SyntheticAdsExtractor(loader=wl, today=TODAY).run(START, END, only={"campaign_daily"})

    assert results[0].status == "success"


def test_cli_exit_codes(tmp_path: Path) -> None:
    assert SyntheticAdsExtractor.main(["--date", "2026-11-10", "--output-dir", str(tmp_path)]) == 0
    assert SyntheticAdsExtractor.main(["--date", "2026-11-10", "--date-range", "a", "b"]) == 2
    assert SyntheticAdsExtractor.main(["--only", "nope", "--output-dir", str(tmp_path)]) == 2
    assert Broken.main([]) == 2
