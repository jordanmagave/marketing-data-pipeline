"""Date windows for the loads.

Business dates use the operation's time zone: "yesterday" for a 06:00 job is
the previous day where the business is, not in UTC.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_TZ = "America/Sao_Paulo"


def today_in(tz: str = DEFAULT_TZ, *, now: datetime | None = None) -> date:
    zone = ZoneInfo(tz)
    return (now.astimezone(zone) if now else datetime.now(zone)).date()


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid date: {value!r} (use YYYY-MM-DD)") from exc


def resolve_window(
    *,
    single_date: str | None = None,
    date_range: Sequence[str] | None = None,
    lookback_days: int,
    today: date,
) -> tuple[date, date]:
    """Inclusive ``(start, end)``.

    * ``single_date``: that day only;
    * ``date_range``: explicit start and end;
    * default: the last ``lookback_days`` days ending yesterday, the
      reprocessing window that picks up the platforms' retroactive revisions.
    """
    if single_date and date_range:
        raise ValueError("Use --date or --date-range, not both.")
    if single_date:
        start = end = parse_date(single_date)
    elif date_range:
        if len(date_range) != 2:
            raise ValueError("--date-range expects START and END.")
        start, end = parse_date(date_range[0]), parse_date(date_range[1])
    else:
        if lookback_days < 1:
            raise ValueError("lookback_days must be >= 1")
        end = today - timedelta(days=1)
        start = end - timedelta(days=lookback_days - 1)
    if start > end:
        raise ValueError(f"Start ({start}) is after end ({end}).")
    if end > today:
        raise ValueError(f"End ({end}) is in the future (today is {today}).")
    return start, end


def chunk_range(start: date, end: date, days: int) -> list[tuple[date, date]]:
    """Split ``[start, end]`` into blocks of at most ``days`` days, for large API queries."""
    if days < 1:
        raise ValueError("days must be >= 1")
    chunks: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        block_end = min(cursor + timedelta(days=days - 1), end)
        chunks.append((cursor, block_end))
        cursor = block_end + timedelta(days=1)
    return chunks
