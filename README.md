# Marketing Data Pipeline

[![CI](https://github.com/jordanmagave/marketing-data-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/jordanmagave/marketing-data-pipeline/actions/workflows/ci.yml)
[![Checked with mypy](https://www.mypy-lang.org/static/mypy_badge.svg)](https://mypy-lang.org/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Python 3.13](https://img.shields.io/badge/python-3.13-blue)](https://www.python.org/)

The core of a paid media data pipeline: ad platform data into BigQuery,
loaded idempotently, documented from code, and read with metrics that refuse
to make numbers up.

**This repository is a public extract of a private production system** that
loads Meta Ads and Google Ads (about thirty tables, daily on Cloud Run) for an
education company and feeds a weekly performance report and a live dashboard.
The framework that every extractor and table is built on is here, typed and
tested, with no runtime dependencies. The platform extractors, the report and
the dashboard are not. See [What was left out](#what-was-left-out).

```bash
uv sync
uv run python -m adlake.demo   # one synthetic week, loaded twice, offline
./scripts/check.sh              # ruff -> ruff format -> mypy --strict -> pytest
```

---

## The problem

The marketing team had spend in two ad platforms, leads in a CRM and sales
that close offline weeks later. Every question ("which campaign brings
enrollments?") started with exports and spreadsheets, and the numbers
disagreed with each other.

Three things make this harder than "call the API and append rows":

1. **Platforms revise the past.** Meta re-attributes conversions for up to 28
   days; Google Ads reports conversions with a lag. Yesterday's number changes
   next week.
2. **The sale is not in the ad platform.** It happens in the CRM. Unless the
   CRM sends it back, the platform's "conversion value" is not zero, it is
   *unknown*.
3. **The warehouse has defaults that delete data.** A dataset-level expiration
   silently drops every table and partition older than N days unless each
   table overrides it.

## How a load works

```mermaid
flowchart LR
    API[Ad platform API] -->|fetch rows| X[Extractor<br/>Dataset list]
    X -->|validate against TableSpec| V{valid?}
    V -- no --> F[fail this dataset<br/>log redacted error]
    V -- yes --> D[drop identical duplicates<br/>refuse key conflicts]
    D --> S[(staging table<br/>expires in 6h)]
    S -->|MERGE on natural key<br/>partition-pruned| T[(raw table)]
    X --> L[(_pipeline_runs)]
    T --> VW[analytics views] --> R[weekly report<br/>dashboard]
```

Every load reprocesses a lookback window (28 days by default) ending
yesterday, in the business time zone. Because the write is a MERGE on the
natural key, reloading the same days leaves the table as it should be:
revised numbers are updated, nothing is duplicated.

## Design decisions

**One declaration per table.** A `TableSpec` is the single source of truth:
the `CREATE TABLE` DDL, the staging schema, row validation, serialization and
the [data dictionary](docs/data_dictionary.md) are all generated from it. A
test fails when the committed dictionary drifts from the code.

**The spec enforces the rules that keep MERGE correct and cheap.** A merge
table must have a primary key, a `DATE` partition, and the partition column
inside the key. That last rule is what allows a constant `BETWEEN` predicate in
the `ON` clause, so each MERGE only reads the partitions it touches.

**Retention is always explicit.** Every load re-applies the table's retention
with an `ALTER TABLE`, not only on creation, so a table created by hand or by
an older version cannot inherit a dataset default that deletes history.

**Duplicates are dropped only when identical.** Two rows with the same key and
different content are not duplicates: they mean the API returned a dimension
the key does not capture. Keeping one would lose data under a "success"
status, so the load fails loudly instead.

**Money is `NUMERIC`, and unknown is `NULL`.** ROAS is "n/a" when the sale
value is unknown, never 0 and never an alert. Per-campaign ROAS is only shown
once at least 80% of sales carry a campaign ID; in production the coverage was
5%, and the report said so instead of showing a number.

**Failures are isolated and secrets never leak.** One dataset failing does not
stop the others. Error messages pass through a redactor that knows token
shapes (Meta, Google OAuth, API keys), `key=value` pairs in URLs, JSON and
headers, and the URL-encoded and JSON-escaped forms of known secrets. The run
log itself can fail without failing the load.

**Every run is a dry-run away.** `--dry-run` validates and writes JSONL
instead of touching the warehouse, which is how a new extractor is tested
against the real API before its first load.

## Architecture

```
src/adlake/
├── schema.py     # Column, TableSpec: DDL, validation, serialization, docs
├── tables.py     # the table declarations (+ data dictionary generator)
├── loader.py     # Warehouse protocol, staging + MERGE, retention, append for logs
├── extractor.py  # BaseExtractor: window, validation, dry-run, run log, CLI
├── dates.py      # business-time-zone windows and chunking
├── redact.py     # secret hygiene for logs and errors
├── metrics.py    # ROAS / CPA that return None instead of inventing a value
├── bigquery.py   # the production Warehouse (google-cloud-bigquery)
├── synthetic.py  # an offline ad platform with deterministic numbers
├── fakes.py      # a warehouse that records statements, for tests and the demo
└── demo.py
```

A platform extractor is a subclass that lists its datasets; each dataset is a
destination `TableSpec` and a fetch function. The production Meta and Google
Ads extractors are exactly that shape, plus the HTTP client.

## Stack

Python 3.13, standard library only at runtime (`google-cloud-bigquery` as an
optional extra). pytest, mypy in strict mode over source and tests, Ruff, uv,
GitHub Actions. In production also BigQuery, Cloud Run Jobs, Cloud Scheduler,
Secret Manager, the Meta Marketing API, the Google Ads API, the native GA4 and
Search Console exports, and a Claude routine that builds the weekly report
through the BigQuery connector.

## Tests

79 tests, offline. They pin the spec invariants, the generated DDL and MERGE,
partition pruning per chunk, staging cleanup on failure, retention on existing
tables, key conflicts, dry-run output, failure isolation, redaction in every
encoding, the date windows and the `NULL` rules for metrics.

## What was left out

The production repository also has the Meta Ads and Google Ads extractors
(insights by placement, demographics, device and hour; keywords, search terms,
assets and conversion goals), spend reconciliation, the analytics views, the
data quality checks (freshness, completeness, uniqueness, validity, schema
drift, retention), the weekly report generator, the live dashboard and the
Cloud Run deployment. They carry account IDs, business rules and client data.
