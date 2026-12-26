"""Idempotent loading: staging table + MERGE on the natural key.

Why MERGE and not append: ad platforms revise numbers they already delivered
(attribution windows of up to 28 days, conversion lag). With append, every
reprocessing would duplicate rows. With MERGE on the natural key, loading the
same day twice leaves the table unchanged.

The loader speaks to the warehouse through the small :class:`Warehouse`
protocol, so the whole load path runs in tests against a recording fake.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Protocol

from adlake.schema import TableSpec, dedupe_rows, validate_rows

DEFAULT_CHUNK_SIZE = 20_000


class Warehouse(Protocol):
    def table_exists(self, table: str) -> bool: ...

    def execute(self, sql: str) -> int:
        """Run a statement; return the DML affected rows (0 for DDL)."""
        ...

    def load_json(
        self, table: str, rows: Sequence[Mapping[str, Any]], schema: list[tuple[str, str]]
    ) -> None: ...

    def drop_table(self, table: str) -> None: ...


@dataclass
class LoadResult:
    table: str
    rows_in: int = 0
    rows_loaded: int = 0
    duplicates_dropped: int = 0


def merge_sql(
    spec: TableSpec, project: str, dataset: str, staging: str, min_date: date, max_date: date
) -> str:
    """MERGE (upsert) from staging into the final table.

    The constant predicate on ``T.<partition>`` in the ON clause prunes the
    partitions read (cost). It is valid because the partition column is part
    of the primary key, which :class:`TableSpec` enforces.
    """
    if spec.write_mode != "merge" or not spec.partition_field:
        raise ValueError(f"{spec.name} does not support MERGE")
    on_keys = " AND ".join(f"T.{col} = S.{col}" for col in spec.primary_key)
    prune = (
        f"T.{spec.partition_field} BETWEEN DATE '{min_date.isoformat()}' AND DATE '{max_date.isoformat()}'"
    )
    update_set = ",\n    ".join(f"{col} = {spec.source_expr(col)}" for col in spec.non_key_columns)
    columns = spec.column_names
    return (
        f"MERGE {spec.fqn(project, dataset)} AS T\n"
        f"USING `{project}.{dataset}.{staging}` AS S\n"
        f"ON {on_keys} AND {prune}\n"
        f"WHEN MATCHED THEN UPDATE SET\n    {update_set}\n"
        f"WHEN NOT MATCHED THEN INSERT ({', '.join(columns)}) "
        f"VALUES ({', '.join(spec.source_expr(c) for c in columns)})"
    )


def _chunks(items: Sequence[dict[str, Any]], size: int) -> Iterator[Sequence[dict[str, Any]]]:
    for offset in range(0, len(items), size):
        yield items[offset : offset + size]


@dataclass
class WarehouseLoader:
    warehouse: Warehouse
    project: str
    dataset: str
    _ensured: set[str] = field(default_factory=set)

    def ref(self, name: str) -> str:
        return f"{self.project}.{self.dataset}.{name}"

    def ensure_table(self, spec: TableSpec) -> bool:
        """Create the table if missing and pin its retention. True if it was created.

        The retention ALTER runs every time, not only on creation: it also
        covers a table created by hand, by an older version, or whose ALTER
        failed right after the CREATE.
        """
        if spec.name in self._ensured:
            return False
        created = not self.warehouse.table_exists(self.ref(spec.name))
        if created:
            self.warehouse.execute(spec.ddl(self.project, self.dataset))
        self.warehouse.execute(spec.retention_ddl(self.project, self.dataset))
        self._ensured.add(spec.name)
        return created

    def upsert(
        self,
        spec: TableSpec,
        rows: Iterable[Mapping[str, Any]],
        *,
        run_id: str,
        ingested_at: datetime | None = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
    ) -> LoadResult:
        if spec.write_mode != "merge" or spec.partition_field is None:
            raise ValueError(f"{spec.name} is an append table; use append()")
        materialized = [dict(row) for row in rows]
        result = LoadResult(table=spec.name, rows_in=len(materialized))
        if not materialized:
            return result
        validate_rows(spec, materialized)
        unique, result.duplicates_dropped = dedupe_rows(materialized, spec.primary_key)
        self.ensure_table(spec)
        stamp = ingested_at or datetime.now(UTC)
        prepared = [spec.serialize_row({**row, "_ingested_at": stamp, "_run_id": run_id}) for row in unique]
        partition = spec.partition_field
        prepared.sort(key=lambda row: str(row[partition]))
        for chunk in _chunks(prepared, chunk_size):
            result.rows_loaded += self._merge_chunk(spec, partition, chunk)
        return result

    def _merge_chunk(self, spec: TableSpec, partition: str, chunk: Sequence[dict[str, Any]]) -> int:
        dates = [date.fromisoformat(str(row[partition])) for row in chunk]
        staging = f"_stg_{spec.name}_{uuid.uuid4().hex[:12]}"
        self.warehouse.execute(spec.staging_ddl(self.project, self.dataset, staging))
        try:
            self.warehouse.load_json(self.ref(staging), chunk, spec.staging_schema())
            return self.warehouse.execute(
                merge_sql(spec, self.project, self.dataset, staging, min(dates), max(dates))
            )
        finally:
            self.warehouse.drop_table(self.ref(staging))

    def append(self, spec: TableSpec, rows: Iterable[Mapping[str, Any]]) -> LoadResult:
        """Plain append, for log tables only."""
        if spec.write_mode != "append":
            raise ValueError(f"{spec.name} is a merge table; use upsert()")
        materialized = [dict(row) for row in rows]
        result = LoadResult(table=spec.name, rows_in=len(materialized))
        if not materialized:
            return result
        validate_rows(spec, materialized)
        self.ensure_table(spec)
        self.warehouse.load_json(
            self.ref(spec.name), [spec.serialize_row(r) for r in materialized], spec.staging_schema()
        )
        result.rows_loaded = len(materialized)
        return result
