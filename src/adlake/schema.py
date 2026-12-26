"""Declarative table model.

A :class:`TableSpec` is the single source of truth for a table. The BigQuery
DDL, the load schema, row validation, serialization and the data dictionary
(``docs/data_dictionary.md``) are all derived from it. Change a column here and
regenerate the docs; a test fails if they go stale.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

BQ_TYPES = frozenset({"STRING", "INT64", "FLOAT64", "NUMERIC", "BOOL", "DATE", "TIMESTAMP", "JSON"})
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_INT_LIKE = re.compile(r"^-?\d+$")

WriteMode = Literal["merge", "append"]


class SchemaValidationError(ValueError):
    """Rows that break the spec: unknown column, missing required value, wrong type."""


class KeyConflictError(ValueError):
    """Two rows share a primary key but differ in content: the key is incomplete."""


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    description: str = ""
    required: bool = False

    def __post_init__(self) -> None:
        if not _IDENT.match(self.name):
            raise ValueError(f"Invalid column name: {self.name!r}")
        if self.type not in BQ_TYPES:
            raise ValueError(f"Unsupported BigQuery type on {self.name}: {self.type!r}")


AUDIT_COLUMNS: tuple[Column, ...] = (
    Column("_ingested_at", "TIMESTAMP", "When (UTC) the pipeline wrote the row.", True),
    Column("_run_id", "STRING", "Extractor run that wrote the row.", True),
    Column("_source_api_version", "STRING", "Source API version used for the extraction."),
)


def sql_str(value: str) -> str:
    """A double-quoted BigQuery string literal, escaped."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


@dataclass(frozen=True)
class TableSpec:
    name: str
    description: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]
    partition_field: str | None
    cluster_fields: tuple[str, ...] = ()
    source: str = ""
    layer: str = "raw"
    write_mode: WriteMode = "merge"
    with_audit: bool = True
    retention_days: int | None = None
    """``None`` never expires: year-over-year campaign comparisons need the history."""
    freshness_hours: int | None = 30

    def __post_init__(self) -> None:
        if not _IDENT.match(self.name):
            raise ValueError(f"Invalid table name: {self.name!r}")
        names = [c.name for c in self.all_columns]
        if len(names) != len(set(names)):
            raise ValueError(f"{self.name}: duplicate columns")
        by_name = {c.name: c for c in self.all_columns}
        for col in (*self.primary_key, *self.cluster_fields):
            if col not in by_name:
                raise ValueError(f"{self.name}: column {col!r} does not exist")
        if len(self.cluster_fields) > 4:
            raise ValueError(f"{self.name}: BigQuery allows at most 4 clustering columns")
        if self.partition_field:
            part = by_name.get(self.partition_field)
            if part is None or part.type not in {"DATE", "TIMESTAMP"}:
                raise ValueError(f"{self.name}: the partition must be a DATE or TIMESTAMP column")
        if self.write_mode == "merge":
            self._check_merge(by_name)

    def _check_merge(self, by_name: Mapping[str, Column]) -> None:
        if not self.primary_key:
            raise ValueError(f"{self.name}: a merge table needs a primary key")
        if not self.partition_field or by_name[self.partition_field].type != "DATE":
            raise ValueError(f"{self.name}: a merge table needs a DATE partition")
        if self.partition_field not in self.primary_key:
            raise ValueError(
                f"{self.name}: the partition column must be part of the primary key "
                "(that is what lets the MERGE prune partitions)"
            )
        for col in self.primary_key:
            if not by_name[col].required:
                raise ValueError(f"{self.name}: primary key column {col!r} must be required")

    @property
    def all_columns(self) -> tuple[Column, ...]:
        return (*self.columns, *AUDIT_COLUMNS) if self.with_audit else self.columns

    @property
    def column_names(self) -> list[str]:
        return [c.name for c in self.all_columns]

    def column(self, name: str) -> Column:
        for col in self.all_columns:
            if col.name == name:
                return col
        raise KeyError(name)

    @property
    def non_key_columns(self) -> list[str]:
        return [c.name for c in self.all_columns if c.name not in self.primary_key]

    def fqn(self, project: str, dataset: str) -> str:
        return f"`{project}.{dataset}.{self.name}`"

    def ddl(self, project: str, dataset: str) -> str:
        """``CREATE TABLE IF NOT EXISTS`` with partitioning, clustering, labels and descriptions."""
        columns = ",\n".join(_column_ddl(c) for c in self.all_columns)
        parts = [f"CREATE TABLE IF NOT EXISTS {self.fqn(project, dataset)} (\n{columns}\n)"]
        if self.partition_field:
            if self.column(self.partition_field).type == "TIMESTAMP":
                parts.append(f"PARTITION BY DATE({self.partition_field})")
            else:
                parts.append(f"PARTITION BY {self.partition_field}")
        if self.cluster_fields:
            parts.append("CLUSTER BY " + ", ".join(self.cluster_fields))
        labels = [("layer", self.layer)] + ([("source", self.source)] if self.source else [])
        options = [
            f"description={sql_str(self.description)}",
            "labels=[" + ", ".join(f'("{k}", "{v}")' for k, v in labels) + "]",
        ]
        parts.append("OPTIONS(\n  " + ",\n  ".join(options) + "\n)")
        return "\n".join(parts) + ";"

    def retention_ddl(self, project: str, dataset: str) -> str:
        """Pin the table's retention explicitly.

        A dataset can carry a default expiration; without this statement every
        new table would inherit it and the campaign history would be deleted
        silently.
        """
        days = "NULL" if self.retention_days is None else str(int(self.retention_days))
        return (
            f"ALTER TABLE {self.fqn(project, dataset)} "
            f"SET OPTIONS (expiration_timestamp = NULL, partition_expiration_days = {days});"
        )

    def staging_ddl(self, project: str, dataset: str, staging: str, *, expires_hours: int = 6) -> str:
        """Unpartitioned staging table that receives a batch before the MERGE; it expires on its own.

        JSON columns land as STRING and become JSON with ``PARSE_JSON`` in the
        MERGE, so the result does not depend on how the load job reads JSON.
        """
        columns = ",\n".join(f"  {c.name} {_staging_type(c)}" for c in self.all_columns)
        return (
            f"CREATE TABLE `{project}.{dataset}.{staging}` (\n{columns}\n)\n"
            f"OPTIONS(expiration_timestamp = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), "
            f"INTERVAL {int(expires_hours)} HOUR));"
        )

    def source_expr(self, column: str, alias: str = "S") -> str:
        if self.column(column).type == "JSON":
            return f"PARSE_JSON({alias}.{column})"
        return f"{alias}.{column}"

    def staging_schema(self) -> list[tuple[str, str]]:
        """``(name, type)`` pairs for the staging load job (JSON as STRING, all nullable)."""
        return [(c.name, _staging_type(c)) for c in self.all_columns]

    def validate_row(self, row: Mapping[str, Any]) -> list[str]:
        """Problems with the row; empty means valid. Audit columns are filled by the loader."""
        problems: list[str] = []
        audit = {c.name for c in AUDIT_COLUMNS} if self.with_audit else set()
        known = {c.name: c for c in self.columns}
        problems.extend(f"unknown column: {key}" for key in row if key not in known and key not in audit)
        for col in self.columns:
            value = row.get(col.name)
            if value is None:
                if col.required:
                    problems.append(f"missing required field: {col.name}")
                continue
            if not _type_ok(col.type, value):
                problems.append(f"invalid type in {col.name} ({col.type}): {value!r}")
        return problems

    def serialize_row(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """JSON-serializable values, in the format the load job accepts."""
        return {c.name: _serialize(c.type, row[c.name]) for c in self.all_columns if c.name in row}

    def describe_markdown(self) -> str:
        retention = "never expires" if self.retention_days is None else f"{self.retention_days} days"
        freshness = f"{self.freshness_hours} h" if self.freshness_hours else "n/a"
        load = "idempotent MERGE" if self.write_mode == "merge" else "append"
        lines = [
            f"### `{self.name}`",
            "",
            self.description,
            "",
            f"- **Primary key:** {', '.join(f'`{c}`' for c in self.primary_key) or 'none'}",
            f"- **Partition:** {f'`{self.partition_field}`' if self.partition_field else 'none'}"
            f" · **Cluster:** {', '.join(f'`{c}`' for c in self.cluster_fields) or 'none'}",
            f"- **Load:** {load} · **Retention:** {retention} · **Expected freshness:** {freshness}",
            "",
            "| Column | Type | Required | Description |",
            "|---|---|---|---|",
        ]
        for col in self.all_columns:
            desc = col.description.replace("|", "\\|")
            lines.append(f"| `{col.name}` | {col.type} | {'yes' if col.required else ''} | {desc} |")
        return "\n".join(lines)


def _column_ddl(col: Column) -> str:
    not_null = " NOT NULL" if col.required else ""
    options = f" OPTIONS(description={sql_str(col.description)})" if col.description else ""
    return f"  {col.name} {col.type}{not_null}{options}"


def _staging_type(col: Column) -> str:
    return "STRING" if col.type == "JSON" else col.type


def validate_rows(spec: TableSpec, rows: Iterable[Mapping[str, Any]], *, max_reported: int = 10) -> None:
    """Raise :class:`SchemaValidationError` if any row breaks the spec, with the first examples."""
    bad = 0
    examples: list[str] = []
    for index, row in enumerate(rows):
        if problems := spec.validate_row(row):
            bad += 1
            if len(examples) < max_reported:
                examples.append(f"row {index}: " + "; ".join(problems))
    if bad:
        raise SchemaValidationError(
            f"{spec.name}: {bad} invalid row(s). Examples:\n  " + "\n  ".join(examples)
        )


def dedupe_rows(rows: Iterable[Mapping[str, Any]], key: tuple[str, ...]) -> tuple[list[dict[str, Any]], int]:
    """Drop IDENTICAL duplicates. Returns ``(unique_rows, dropped)``.

    Same key with different content is not a duplicate: it is a dimension the
    key does not see (the API started returning a new segment, say). Dropping
    one of them would lose data under a "success" status, so it raises
    :class:`KeyConflictError` instead.
    """
    unique: dict[tuple[str, ...], dict[str, Any]] = {}
    total = 0
    for row in rows:
        total += 1
        ident = tuple(str(row.get(k)) for k in key)
        current = dict(row)
        previous = unique.get(ident)
        if previous is not None and previous != current:
            differing = sorted(
                k for k in current.keys() | previous.keys() if current.get(k) != previous.get(k)
            )
            raise KeyConflictError(
                f"two rows with key {dict(zip(key, ident, strict=True))} differ in {differing[:6]}: "
                "the primary key is incomplete for what the source returns"
            )
        unique[ident] = current
    return list(unique.values()), total - len(unique)


def _decimal_ok(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, float):
        return not (math.isnan(value) or math.isinf(value))
    if isinstance(value, int | Decimal):
        return True
    if isinstance(value, str):
        try:
            Decimal(value)
        except InvalidOperation:
            return False
        return True
    return False


def _date_ok(value: object) -> bool:
    if isinstance(value, datetime):
        return False
    if isinstance(value, date):
        return True
    if isinstance(value, str):
        try:
            date.fromisoformat(value)
        except ValueError:
            return False
        return True
    return False


def _timestamp_ok(value: object) -> bool:
    if isinstance(value, datetime):
        return True
    if isinstance(value, str):
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return False
        return True
    return False


def _type_ok(bq_type: str, value: object) -> bool:
    match bq_type:
        case "STRING":
            return isinstance(value, str)
        case "INT64":
            if isinstance(value, bool):
                return False
            return isinstance(value, int) or (isinstance(value, str) and bool(_INT_LIKE.match(value)))
        case "FLOAT64" | "NUMERIC":
            return _decimal_ok(value)
        case "BOOL":
            return isinstance(value, bool)
        case "DATE":
            return _date_ok(value)
        case "TIMESTAMP":
            return _timestamp_ok(value)
        case "JSON":
            return isinstance(value, dict | list | str | int | float | bool)
    return False


def _serialize(bq_type: str, value: Any) -> Any:
    if value is None:
        return None
    match bq_type:
        case "DATE":
            return value.isoformat() if isinstance(value, date) else str(value)
        case "TIMESTAMP":
            if isinstance(value, datetime):
                stamp = value if value.tzinfo else value.replace(tzinfo=UTC)
                return stamp.astimezone(UTC).isoformat()
            return str(value)
        case "NUMERIC":
            return str(Decimal(str(value)))
        case "FLOAT64":
            return float(value)
        case "INT64":
            return int(value)
        case "JSON":
            if isinstance(value, str):
                json.loads(value)
                return value
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    return value
