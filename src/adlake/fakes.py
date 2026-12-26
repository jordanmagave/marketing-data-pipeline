"""A warehouse that records what it is asked to do. Tests and the demo use it."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

_TARGET = re.compile(r"^(?:CREATE TABLE(?: IF NOT EXISTS)?|ALTER TABLE|MERGE)\s+`([^`]+)`")


@dataclass
class RecordingWarehouse:
    existing: set[str] = field(default_factory=set)
    statements: list[str] = field(default_factory=list)
    loads: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)
    merge_affected: int | None = None
    """Rows a MERGE reports as affected; by default the size of the last staged batch."""
    fail_on: str | None = None
    """Raise on any statement containing this text."""
    _last_batch: int = 0

    def table_exists(self, table: str) -> bool:
        return table in self.existing

    def execute(self, sql: str) -> int:
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError(f"warehouse rejected: {self.fail_on}")
        self.statements.append(sql)
        match = _TARGET.match(sql)
        if match and sql.startswith("CREATE"):
            self.existing.add(match.group(1))
        if sql.startswith("MERGE"):
            return self.merge_affected if self.merge_affected is not None else self._last_batch
        return 0

    def load_json(self, table: str, rows: Sequence[Mapping[str, Any]], schema: list[tuple[str, str]]) -> None:
        names = {name for name, _ in schema}
        for row in rows:
            if unknown := set(row) - names:
                raise ValueError(f"load into {table}: unknown columns {sorted(unknown)}")
        self.loads.setdefault(table, []).extend(dict(r) for r in rows)
        self._last_batch = len(rows)

    def drop_table(self, table: str) -> None:
        self.dropped.append(table)
        self.existing.discard(table)

    def merges(self) -> list[str]:
        return [s for s in self.statements if s.startswith("MERGE")]
