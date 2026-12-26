from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from adlake.schema import (
    Column,
    KeyConflictError,
    SchemaValidationError,
    TableSpec,
    dedupe_rows,
    sql_str,
    validate_rows,
)
from adlake.tables import ALL_TABLES, CAMPAIGN_DAILY, CAMPAIGNS, PIPELINE_RUNS


def spec(**override: object) -> TableSpec:
    base: dict[str, object] = {
        "name": "t",
        "description": "d",
        "columns": (Column("date", "DATE", required=True), Column("id", "STRING", required=True)),
        "primary_key": ("date", "id"),
        "partition_field": "date",
    }
    return TableSpec(**(base | override))  # type: ignore[arg-type]


def test_column_rejects_bad_names_and_types() -> None:
    with pytest.raises(ValueError, match="Invalid column"):
        Column("bad-name", "STRING")
    with pytest.raises(ValueError, match="Unsupported"):
        Column("x", "VARCHAR")


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"name": "bad name"}, "Invalid table"),
        ({"primary_key": ()}, "needs a primary key"),
        ({"primary_key": ("id",)}, "must be part of the primary key"),
        ({"partition_field": None}, "needs a DATE partition"),
        ({"cluster_fields": ("nope",)}, "does not exist"),
        ({"cluster_fields": ("id",) * 5}, "at most 4"),
        ({"columns": (Column("date", "DATE", required=True), Column("id", "STRING"))}, "must be required"),
        (
            {"columns": (Column("date", "DATE", required=True), Column("date", "DATE", required=True))},
            "duplicate",
        ),
        ({"partition_field": "id"}, "DATE or TIMESTAMP"),
    ],
)
def test_spec_invariants(override: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        spec(**override)


def test_every_shipped_table_is_valid_and_merge_tables_never_expire() -> None:
    for table in ALL_TABLES:
        assert table.column_names
    assert CAMPAIGN_DAILY.retention_days is None
    assert CAMPAIGNS.retention_days is None


def test_money_is_numeric_never_float() -> None:
    assert CAMPAIGN_DAILY.column("spend").type == "NUMERIC"
    assert CAMPAIGN_DAILY.column("conversion_value").type == "NUMERIC"


def test_ddl_has_partition_cluster_labels_and_descriptions() -> None:
    ddl = CAMPAIGN_DAILY.ddl("p", "raw")

    assert ddl.startswith("CREATE TABLE IF NOT EXISTS `p.raw.ads_campaign_daily`")
    assert "PARTITION BY date" in ddl
    assert "CLUSTER BY account_id, campaign_id" in ddl
    assert '("layer", "raw"), ("source", "ads")' in ddl
    assert "spend NUMERIC NOT NULL OPTIONS(description=" in ddl
    assert "_ingested_at TIMESTAMP NOT NULL" in ddl


def test_timestamp_partition_uses_date_of() -> None:
    assert "PARTITION BY DATE(started_at)" in PIPELINE_RUNS.ddl("p", "raw")


def test_retention_ddl() -> None:
    assert "partition_expiration_days = NULL" in CAMPAIGN_DAILY.retention_ddl("p", "raw")
    assert "partition_expiration_days = 400" in PIPELINE_RUNS.retention_ddl("p", "raw")


def test_staging_takes_json_as_string_and_merge_parses_it() -> None:
    assert ("settings", "STRING") in CAMPAIGNS.staging_schema()
    assert CAMPAIGNS.source_expr("settings") == "PARSE_JSON(S.settings)"
    assert "INTERVAL 6 HOUR" in CAMPAIGNS.staging_ddl("p", "raw", "_stg")


def test_sql_str_escapes() -> None:
    assert sql_str('a "b"\\\n') == '"a \\"b\\"\\\\\\n"'


GOOD_ROW = {
    "date": date(2026, 11, 1),
    "account_id": "a",
    "campaign_id": "c",
    "spend": Decimal("10.50"),
    "impressions": 100,
}


def test_a_valid_row_has_no_problems() -> None:
    assert CAMPAIGN_DAILY.validate_row(GOOD_ROW) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"extra": 1}, "unknown column: extra"),
        ({"spend": None}, "missing required field: spend"),
        ({"impressions": True}, "invalid type in impressions"),
        ({"impressions": 1.5}, "invalid type in impressions"),
        ({"spend": float("nan")}, "invalid type in spend"),
        ({"spend": "ten"}, "invalid type in spend"),
        ({"date": datetime(2026, 11, 1, tzinfo=UTC)}, "invalid type in date"),
        ({"date": "2026-13-01"}, "invalid type in date"),
    ],
)
def test_invalid_rows(change: dict[str, object], problem: str) -> None:
    assert any(p.startswith(problem) for p in CAMPAIGN_DAILY.validate_row(GOOD_ROW | change))


def test_validate_rows_reports_the_count_and_examples() -> None:
    with pytest.raises(SchemaValidationError, match="2 invalid row"):
        validate_rows(CAMPAIGN_DAILY, [GOOD_ROW, {"x": 1}, {"y": 2}])


def test_serialization() -> None:
    row = CAMPAIGN_DAILY.serialize_row(
        GOOD_ROW | {"_ingested_at": datetime(2026, 11, 2, 9, 0), "impressions": "7"}
    )

    assert row["date"] == "2026-11-01"
    assert row["spend"] == "10.50"
    assert row["impressions"] == 7
    assert row["_ingested_at"] == "2026-11-02T09:00:00+00:00"


def test_json_values_serialize_compactly_and_strings_must_already_be_json() -> None:
    assert CAMPAIGNS.serialize_row({"settings": {"a": [1, 2]}})["settings"] == '{"a":[1,2]}'
    with pytest.raises(ValueError):
        CAMPAIGNS.serialize_row({"settings": "{not json"})


def test_identical_duplicates_are_dropped() -> None:
    unique, dropped = dedupe_rows([GOOD_ROW, dict(GOOD_ROW)], CAMPAIGN_DAILY.primary_key)

    assert (len(unique), dropped) == (1, 1)


def test_same_key_different_content_raises_instead_of_losing_data() -> None:
    with pytest.raises(KeyConflictError, match=r"differ in \['spend'\]"):
        dedupe_rows([GOOD_ROW, GOOD_ROW | {"spend": Decimal(11)}], CAMPAIGN_DAILY.primary_key)
