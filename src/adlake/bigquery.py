"""The production :class:`~adlake.loader.Warehouse`: a thin wrapper over google-cloud-bigquery.

Install with ``uv sync --extra bigquery``. Not exercised by the test suite,
which runs offline against :class:`~adlake.fakes.RecordingWarehouse`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


class BigQueryWarehouse:
    def __init__(self, project: str, *, location: str = "US", client: Any | None = None) -> None:
        if client is None:
            from google.cloud import bigquery

            client = bigquery.Client(project=project, location=location)
        self.client = client

    def table_exists(self, table: str) -> bool:
        from google.api_core.exceptions import NotFound

        try:
            self.client.get_table(table)
        except NotFound:
            return False
        return True

    def execute(self, sql: str) -> int:
        job = self.client.query(sql)
        job.result()
        return int(job.num_dml_affected_rows or 0)

    def load_json(self, table: str, rows: Sequence[Mapping[str, Any]], schema: list[tuple[str, str]]) -> None:
        from google.cloud import bigquery

        config = bigquery.LoadJobConfig(
            schema=[bigquery.SchemaField(name, kind, mode="NULLABLE") for name, kind in schema],
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        )
        self.client.load_table_from_json(list(rows), table, job_config=config).result()

    def drop_table(self, table: str) -> None:
        self.client.delete_table(table, not_found_ok=True)
