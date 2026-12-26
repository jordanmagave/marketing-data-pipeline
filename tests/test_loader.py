from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from adlake.fakes import RecordingWarehouse
from adlake.loader import WarehouseLoader, merge_sql
from adlake.schema import SchemaValidationError
from adlake.tables import CAMPAIGN_DAILY, CAMPAIGNS, PIPELINE_RUNS

STAMP = datetime(2026, 11, 2, tzinfo=UTC)


def row(day: int, campaign: str = "c1") -> dict[str, object]:
    return {
        "date": date(2026, 11, day),
        "account_id": "a",
        "campaign_id": campaign,
        "spend": Decimal("10"),
        "impressions": 100,
    }


def make() -> tuple[RecordingWarehouse, WarehouseLoader]:
    warehouse = RecordingWarehouse()
    return warehouse, WarehouseLoader(warehouse, "p", "raw")


def test_merge_sql_prunes_partitions_and_never_updates_the_key() -> None:
    sql = merge_sql(CAMPAIGN_DAILY, "p", "raw", "_stg_x", date(2026, 11, 1), date(2026, 11, 3))

    assert sql.startswith("MERGE `p.raw.ads_campaign_daily` AS T\nUSING `p.raw._stg_x` AS S")
    assert "ON T.date = S.date AND T.account_id = S.account_id AND T.campaign_id = S.campaign_id" in sql
    assert "T.date BETWEEN DATE '2026-11-01' AND DATE '2026-11-03'" in sql
    update = sql.split("WHEN MATCHED THEN UPDATE SET")[1].split("WHEN NOT MATCHED")[0]
    assert "campaign_id =" not in update
    assert "spend = S.spend" in update


def test_merge_sql_rejects_append_tables() -> None:
    with pytest.raises(ValueError):
        merge_sql(PIPELINE_RUNS, "p", "raw", "s", date(2026, 1, 1), date(2026, 1, 1))


def test_first_upsert_creates_the_table_pins_retention_and_cleans_staging() -> None:
    warehouse, loader = make()

    result = loader.upsert(CAMPAIGN_DAILY, [row(1), row(2)], run_id="r1", ingested_at=STAMP)

    kinds = [s.split()[0] for s in warehouse.statements]
    assert kinds == ["CREATE", "ALTER", "CREATE", "MERGE"]
    assert result.rows_in == result.rows_loaded == 2
    assert len(warehouse.dropped) == 1
    assert warehouse.dropped[0].startswith("p.raw._stg_ads_campaign_daily_")


def test_retention_is_pinned_even_when_the_table_already_exists() -> None:
    warehouse, loader = make()
    warehouse.existing.add("p.raw.ads_campaign_daily")

    loader.upsert(CAMPAIGN_DAILY, [row(1)], run_id="r1")

    assert [s.split()[0] for s in warehouse.statements] == ["ALTER", "CREATE", "MERGE"]


def test_ensure_table_runs_once_per_loader() -> None:
    warehouse, loader = make()

    assert loader.ensure_table(CAMPAIGN_DAILY) is True
    assert loader.ensure_table(CAMPAIGN_DAILY) is False
    assert len(warehouse.statements) == 2


def test_audit_columns_are_stamped_and_rows_sorted_by_partition() -> None:
    warehouse, loader = make()

    loader.upsert(CAMPAIGN_DAILY, [row(3), row(1)], run_id="r1", ingested_at=STAMP)

    [loaded] = warehouse.loads.values()
    assert [r["date"] for r in loaded] == ["2026-11-01", "2026-11-03"]
    assert {r["_run_id"] for r in loaded} == {"r1"}
    assert loaded[0]["_ingested_at"] == "2026-11-02T00:00:00+00:00"


def test_chunks_each_get_their_own_staging_and_merge_window() -> None:
    warehouse, loader = make()

    loader.upsert(CAMPAIGN_DAILY, [row(d) for d in (1, 2, 3)], run_id="r1", chunk_size=2)

    merges = warehouse.merges()
    assert len(merges) == 2
    assert "BETWEEN DATE '2026-11-01' AND DATE '2026-11-02'" in merges[0]
    assert "BETWEEN DATE '2026-11-03' AND DATE '2026-11-03'" in merges[1]
    assert len(warehouse.dropped) == 2


def test_identical_duplicates_are_dropped_before_the_load() -> None:
    _, loader = make()

    result = loader.upsert(CAMPAIGN_DAILY, [row(1), row(1)], run_id="r1")

    assert result.duplicates_dropped == 1
    assert result.rows_loaded == 1


def test_invalid_rows_never_reach_the_warehouse() -> None:
    warehouse, loader = make()

    with pytest.raises(SchemaValidationError):
        loader.upsert(CAMPAIGN_DAILY, [{"date": date(2026, 11, 1)}], run_id="r1")
    assert warehouse.statements == []


def test_staging_is_dropped_even_when_the_merge_fails() -> None:
    warehouse, loader = make()
    warehouse.fail_on = "WHEN MATCHED"

    with pytest.raises(RuntimeError):
        loader.upsert(CAMPAIGN_DAILY, [row(1)], run_id="r1")
    assert len(warehouse.dropped) == 1


def test_empty_input_does_nothing() -> None:
    warehouse, loader = make()

    assert loader.upsert(CAMPAIGN_DAILY, [], run_id="r1").rows_in == 0
    assert loader.append(PIPELINE_RUNS, []).rows_in == 0
    assert warehouse.statements == []


def test_write_modes_are_not_interchangeable() -> None:
    _, loader = make()

    with pytest.raises(ValueError, match="append table"):
        loader.upsert(PIPELINE_RUNS, [], run_id="r1")
    with pytest.raises(ValueError, match="merge table"):
        loader.append(CAMPAIGN_DAILY, [])


def test_json_columns_load_as_strings() -> None:
    warehouse, loader = make()
    snapshot = {
        "snapshot_date": date(2026, 11, 1),
        "account_id": "a",
        "campaign_id": "c",
        "settings": {"k": 1},
    }

    loader.upsert(CAMPAIGNS, [snapshot], run_id="r1")

    [loaded] = warehouse.loads.values()
    assert loaded[0]["settings"] == '{"k":1}'
