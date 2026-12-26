"""The common base of every extractor.

A platform extractor only describes *what* it extracts: a list of
:class:`Dataset` (destination table plus a function that returns normalized
rows). The base does the rest: date window, validation against the
:class:`TableSpec`, idempotent load, dry-run, the ``_pipeline_runs`` log and
the command line::

    python -m <module> --date 2026-09-28
    python -m <module> --date-range 2026-09-01 2026-09-28 --only campaign_daily
    python -m <module> --lookback-days 28 --dry-run   # no warehouse; JSONL in .dryrun/

Row contract for ``Dataset.fetch``: dicts with the spec's columns (no audit
columns), native Python types (``date``, ``Decimal`` for money, ``int``,
``dict``/``list`` for JSON), and ``None`` for missing values.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, ClassVar, Literal, Self

from adlake.dates import DEFAULT_TZ, resolve_window, today_in
from adlake.loader import WarehouseLoader
from adlake.redact import redact
from adlake.schema import TableSpec, validate_rows
from adlake.tables import PIPELINE_RUNS

log = logging.getLogger("adlake")

Status = Literal["success", "failed", "dry_run"]


class ConfigError(Exception):
    """Missing or invalid configuration. Exit code 2."""


@dataclass(frozen=True)
class Dataset:
    name: str
    """Short name used by ``--only``."""
    spec: TableSpec
    fetch: Callable[[date, date], Iterable[Mapping[str, Any]]]
    kind: Literal["fact", "snapshot"] = "fact"
    """``fact`` uses the window; ``snapshot`` is a picture of today and ignores it."""


@dataclass
class DatasetResult:
    dataset: str
    table: str
    status: Status
    rows_fetched: int = 0
    rows_loaded: int = 0
    duplicates_dropped: int = 0
    seconds: float = 0.0
    error: str | None = None
    note: str | None = None


class BaseExtractor(ABC):
    platform: ClassVar[str]
    default_lookback_days: ClassVar[int] = 28

    def __init__(
        self,
        *,
        loader: WarehouseLoader | None = None,
        dry_run: bool = False,
        output_dir: str | Path | None = None,
        run_id: str | None = None,
        tz: str = DEFAULT_TZ,
        today: date | None = None,
    ) -> None:
        if not dry_run and loader is None:
            raise ValueError("Pass a WarehouseLoader or use dry_run=True")
        self.loader = loader
        self.dry_run = dry_run
        self.output_dir = Path(output_dir) if output_dir else Path(".dryrun") / self.platform
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.run_id = run_id or f"{self.platform}-{stamp}-{uuid.uuid4().hex[:6]}"
        self.tz = tz
        self._today = today

    @classmethod
    @abstractmethod
    def from_env(cls, *, dry_run: bool = False, output_dir: str | None = None) -> Self:
        """Build the extractor from environment variables."""

    @abstractmethod
    def datasets(self) -> list[Dataset]:
        """The datasets this extractor can produce."""

    @property
    def api_version(self) -> str | None:
        return None

    def secrets(self) -> Sequence[str]:
        """Sensitive values to mask in logs and error messages."""
        return ()

    @property
    def today(self) -> date:
        return self._today or today_in(self.tz)

    def _stamp(self, dataset: Dataset, row: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(row)
        if dataset.kind == "snapshot":
            out.setdefault("snapshot_date", self.today)
        if self.api_version and dataset.spec.with_audit:
            out.setdefault("_source_api_version", self.api_version)
        return out

    def run(self, start: date, end: date, *, only: set[str] | None = None) -> list[DatasetResult]:
        available = {ds.name: ds for ds in self.datasets()}
        if only:
            if unknown := sorted(only - set(available)):
                raise ValueError(
                    f"Unknown dataset(s): {', '.join(unknown)}. Available: {', '.join(available)}"
                )
            selected = [ds for name, ds in available.items() if name in only]
        else:
            selected = list(available.values())
        log.info(
            "[%s] run_id=%s window=%s..%s dry_run=%s", self.platform, self.run_id, start, end, self.dry_run
        )
        return [self._run_dataset(ds, start, end) for ds in selected]

    def _run_dataset(self, ds: Dataset, start: date, end: date) -> DatasetResult:
        started_at = datetime.now(UTC)
        clock = time.monotonic()
        result = DatasetResult(dataset=ds.name, table=ds.spec.name, status="success")
        try:
            rows = [self._stamp(ds, row) for row in ds.fetch(start, end)]
            result.rows_fetched = len(rows)
            if not rows and ds.kind == "fact":
                result.note = "0 rows in the window (no delivery, or an empty filter or permission?)"
                log.warning("%s: %s", ds.spec.name, result.note)
            if self.dry_run:
                validate_rows(ds.spec, rows)
                self._write_dry_run(ds.spec, rows)
                result.status = "dry_run"
            else:
                assert self.loader is not None
                load = self.loader.upsert(ds.spec, rows, run_id=self.run_id)
                result.rows_loaded = load.rows_loaded
                result.duplicates_dropped = load.duplicates_dropped
        except Exception as exc:  # one dataset failing must not stop the others
            result.status = "failed"
            result.error = redact(f"{type(exc).__name__}: {exc}", self.secrets())
            log.error("%s: failed: %s", ds.spec.name, result.error)
        result.seconds = round(time.monotonic() - clock, 2)
        self._record_run(ds, result, started_at, start, end)
        return result

    def _write_dry_run(self, spec: TableSpec, rows: Sequence[Mapping[str, Any]]) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = self.output_dir / f"{spec.name}.jsonl"
        with path.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(spec.serialize_row(row), ensure_ascii=False) + "\n")

    def _record_run(
        self, ds: Dataset, result: DatasetResult, started_at: datetime, start: date, end: date
    ) -> None:
        if self.dry_run or self.loader is None:
            return
        row = {
            "run_id": self.run_id,
            "extractor": self.platform,
            "dataset_name": ds.name,
            "table_name": ds.spec.name,
            "started_at": started_at,
            "finished_at": datetime.now(UTC),
            "status": result.status,
            "window_start": start,
            "window_end": end,
            "rows_fetched": result.rows_fetched,
            "rows_loaded": result.rows_loaded,
            "duplicates_dropped": result.duplicates_dropped,
            "api_version": self.api_version,
            "error": result.error,
            "notes": result.note,
        }
        try:
            self.loader.append(PIPELINE_RUNS, [row])
        except Exception as exc:  # the log must never take the load down
            log.warning("could not record in _pipeline_runs: %s", redact(str(exc), self.secrets()))

    @classmethod
    def build_parser(cls) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog=f"python -m adlake.{cls.platform}")
        parser.add_argument("--date", metavar="YYYY-MM-DD", help="extract a single day")
        parser.add_argument("--date-range", nargs=2, metavar=("START", "END"), help="inclusive range")
        parser.add_argument(
            "--lookback-days",
            type=int,
            help=f"reprocess the last N days up to yesterday (default {cls.default_lookback_days})",
        )
        parser.add_argument("--only", help="comma-separated dataset names")
        parser.add_argument(
            "--dry-run", action="store_true", help="no warehouse; write JSONL to --output-dir"
        )
        parser.add_argument("--output-dir", help="dry-run destination (default .dryrun/<platform>)")
        return parser

    @classmethod
    def main(cls, argv: Sequence[str] | None = None) -> int:
        """Entry point. Exit codes: 0 ok, 1 a dataset failed, 2 configuration or arguments."""
        args = cls.build_parser().parse_args(argv)
        try:
            extractor = cls.from_env(dry_run=args.dry_run, output_dir=args.output_dir)
            start, end = resolve_window(
                single_date=args.date,
                date_range=args.date_range,
                lookback_days=args.lookback_days or cls.default_lookback_days,
                today=extractor.today,
            )
            only = {name.strip() for name in args.only.split(",") if name.strip()} if args.only else None
            results = extractor.run(start, end, only=only)
        except (ConfigError, ValueError) as exc:
            log.error("%s", redact(str(exc)))
            return 2
        return 1 if any(r.status == "failed" for r in results) else 0
