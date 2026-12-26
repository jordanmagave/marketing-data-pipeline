# Data dictionary

Generated from the TableSpecs in `src/adlake/tables.py` by `uv run python -m adlake.catalog`. Do not edit by hand.

Every table also carries the audit columns `_ingested_at`, `_run_id` and `_source_api_version`, except internal logs.

### `ads_campaign_daily`

Daily performance per campaign. One row per (date, account_id, campaign_id). Platforms revise past days (attribution windows, conversion lag), so every load reprocesses a lookback window with MERGE.

- **Primary key:** `date`, `account_id`, `campaign_id`
- **Partition:** `date` · **Cluster:** `account_id`, `campaign_id`
- **Load:** idempotent MERGE · **Retention:** never expires · **Expected freshness:** 30 h

| Column | Type | Required | Description |
|---|---|---|---|
| `date` | DATE | yes | Reference day in the ad account's time zone. |
| `account_id` | STRING | yes | Ad account ID. |
| `campaign_id` | STRING | yes | Campaign ID. Joins to site sessions through the UTM, never by name. |
| `campaign_name` | STRING |  | Campaign name at extraction time. |
| `currency_code` | STRING |  | Account currency (ISO 4217). spend is in this currency. |
| `spend` | NUMERIC | yes | Cost of the day in the account currency. Money is NUMERIC, never FLOAT64. |
| `impressions` | INT64 | yes | Impressions. |
| `clicks` | INT64 |  | Clicks. |
| `leads` | INT64 |  | Lead conversions reported by the platform. |
| `conversion_value` | NUMERIC |  | Value of conversions. NULL when the sale happens offline and is not sent back: never 0. |
| `_ingested_at` | TIMESTAMP | yes | When (UTC) the pipeline wrote the row. |
| `_run_id` | STRING | yes | Extractor run that wrote the row. |
| `_source_api_version` | STRING |  | Source API version used for the extraction. |

### `ads_campaigns`

Daily snapshot of campaign settings. One snapshot per day keeps the history of status and budget, which the platforms themselves do not.

- **Primary key:** `snapshot_date`, `account_id`, `campaign_id`
- **Partition:** `snapshot_date` · **Cluster:** `account_id`
- **Load:** idempotent MERGE · **Retention:** never expires · **Expected freshness:** 30 h

| Column | Type | Required | Description |
|---|---|---|---|
| `snapshot_date` | DATE | yes | Day the snapshot was taken, in the operation's time zone. |
| `account_id` | STRING | yes | Ad account ID. |
| `campaign_id` | STRING | yes | Campaign ID. |
| `campaign_name` | STRING |  | Campaign name. |
| `status` | STRING |  | ACTIVE, PAUSED or ARCHIVED. |
| `daily_budget` | NUMERIC |  | Daily budget in the account currency, if set at campaign level. |
| `settings` | JSON |  | Raw settings the reports do not model yet. |
| `_ingested_at` | TIMESTAMP | yes | When (UTC) the pipeline wrote the row. |
| `_run_id` | STRING | yes | Extractor run that wrote the row. |
| `_source_api_version` | STRING |  | Source API version used for the extraction. |

### `_pipeline_runs`

One row per extractor x dataset x run: window, volume, status and error. Feeds the data health block of the weekly report.

- **Primary key:** none
- **Partition:** `started_at` · **Cluster:** `extractor`, `status`
- **Load:** append · **Retention:** 400 days · **Expected freshness:** 30 h

| Column | Type | Required | Description |
|---|---|---|---|
| `run_id` | STRING | yes | Run identifier, shared by every dataset of the run. |
| `extractor` | STRING | yes | Extractor name. |
| `dataset_name` | STRING | yes | Short dataset name. |
| `table_name` | STRING |  | Destination table. |
| `started_at` | TIMESTAMP | yes | Start (UTC). |
| `finished_at` | TIMESTAMP |  | End (UTC). |
| `status` | STRING | yes | success, failed or dry_run. |
| `window_start` | DATE |  | First day extracted. |
| `window_end` | DATE |  | Last day extracted. |
| `rows_fetched` | INT64 |  | Rows received from the API. |
| `rows_loaded` | INT64 |  | Rows written (inserted plus updated by the MERGE). |
| `duplicates_dropped` | INT64 |  | Identical duplicates dropped before the load. |
| `api_version` | STRING |  | API version used. |
| `error` | STRING |  | Error message, with credentials redacted. |
| `notes` | STRING |  | Notes, such as an empty window. |
