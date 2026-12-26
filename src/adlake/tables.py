"""The tables of the public example: one fact table, one snapshot and the run log.

Production has about thirty of these (two ad platforms, their segment and
creative breakdowns, the GA4 export and the quality log). Three are enough to
show the rules.
"""

from __future__ import annotations

from adlake.schema import Column as C  # noqa: N817 - keeps the column tables readable
from adlake.schema import TableSpec

CAMPAIGN_DAILY = TableSpec(
    name="ads_campaign_daily",
    description=(
        "Daily performance per campaign. One row per (date, account_id, campaign_id). "
        "Platforms revise past days (attribution windows, conversion lag), so every "
        "load reprocesses a lookback window with MERGE."
    ),
    source="ads",
    columns=(
        C("date", "DATE", "Reference day in the ad account's time zone.", True),
        C("account_id", "STRING", "Ad account ID.", True),
        C(
            "campaign_id",
            "STRING",
            "Campaign ID. Joins to site sessions through the UTM, never by name.",
            True,
        ),
        C("campaign_name", "STRING", "Campaign name at extraction time."),
        C("currency_code", "STRING", "Account currency (ISO 4217). spend is in this currency."),
        C(
            "spend",
            "NUMERIC",
            "Cost of the day in the account currency. Money is NUMERIC, never FLOAT64.",
            True,
        ),
        C("impressions", "INT64", "Impressions.", True),
        C("clicks", "INT64", "Clicks."),
        C("leads", "INT64", "Lead conversions reported by the platform."),
        C(
            "conversion_value",
            "NUMERIC",
            "Value of conversions. NULL when the sale happens offline and is not sent back: never 0.",
        ),
    ),
    primary_key=("date", "account_id", "campaign_id"),
    partition_field="date",
    cluster_fields=("account_id", "campaign_id"),
)

CAMPAIGNS = TableSpec(
    name="ads_campaigns",
    description=(
        "Daily snapshot of campaign settings. One snapshot per day keeps the history of "
        "status and budget, which the platforms themselves do not."
    ),
    source="ads",
    columns=(
        C("snapshot_date", "DATE", "Day the snapshot was taken, in the operation's time zone.", True),
        C("account_id", "STRING", "Ad account ID.", True),
        C("campaign_id", "STRING", "Campaign ID.", True),
        C("campaign_name", "STRING", "Campaign name."),
        C("status", "STRING", "ACTIVE, PAUSED or ARCHIVED."),
        C("daily_budget", "NUMERIC", "Daily budget in the account currency, if set at campaign level."),
        C("settings", "JSON", "Raw settings the reports do not model yet."),
    ),
    primary_key=("snapshot_date", "account_id", "campaign_id"),
    partition_field="snapshot_date",
    cluster_fields=("account_id",),
)

PIPELINE_RUNS = TableSpec(
    name="_pipeline_runs",
    description=(
        "One row per extractor x dataset x run: window, volume, status and error. "
        "Feeds the data health block of the weekly report."
    ),
    source="pipeline",
    layer="internal",
    columns=(
        C("run_id", "STRING", "Run identifier, shared by every dataset of the run.", True),
        C("extractor", "STRING", "Extractor name.", True),
        C("dataset_name", "STRING", "Short dataset name.", True),
        C("table_name", "STRING", "Destination table."),
        C("started_at", "TIMESTAMP", "Start (UTC).", True),
        C("finished_at", "TIMESTAMP", "End (UTC)."),
        C("status", "STRING", "success, failed or dry_run.", True),
        C("window_start", "DATE", "First day extracted."),
        C("window_end", "DATE", "Last day extracted."),
        C("rows_fetched", "INT64", "Rows received from the API."),
        C("rows_loaded", "INT64", "Rows written (inserted plus updated by the MERGE)."),
        C("duplicates_dropped", "INT64", "Identical duplicates dropped before the load."),
        C("api_version", "STRING", "API version used."),
        C("error", "STRING", "Error message, with credentials redacted."),
        C("notes", "STRING", "Notes, such as an empty window."),
    ),
    primary_key=(),
    partition_field="started_at",
    cluster_fields=("extractor", "status"),
    write_mode="append",
    with_audit=False,
    retention_days=400,
)

ALL_TABLES: tuple[TableSpec, ...] = (CAMPAIGN_DAILY, CAMPAIGNS, PIPELINE_RUNS)


def data_dictionary() -> str:
    """The generated ``docs/data_dictionary.md``. Never edit that file by hand."""
    header = [
        "# Data dictionary",
        "",
        "Generated from the TableSpecs in `src/adlake/tables.py` by "
        "`uv run python -m adlake.catalog`. Do not edit by hand.",
        "",
        "Every table also carries the audit columns `_ingested_at`, `_run_id` and "
        "`_source_api_version`, except internal logs.",
        "",
    ]
    return "\n".join(header + [spec.describe_markdown() + "\n" for spec in ALL_TABLES])
