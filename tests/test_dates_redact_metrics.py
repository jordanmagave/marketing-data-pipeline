from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from adlake.dates import chunk_range, resolve_window, today_in
from adlake.metrics import Coverage, campaign_roas, cpa, fmt, roas
from adlake.redact import redact

TODAY = date(2026, 11, 16)


def test_today_is_in_the_operation_time_zone() -> None:
    late_utc = datetime(2026, 11, 16, 1, 30, tzinfo=UTC)

    assert today_in("America/Sao_Paulo", now=late_utc) == date(2026, 11, 15)


def test_default_window_is_the_lookback_ending_yesterday() -> None:
    assert resolve_window(lookback_days=7, today=TODAY) == (date(2026, 11, 9), date(2026, 11, 15))


def test_single_date_and_range() -> None:
    assert resolve_window(single_date="2026-11-01", lookback_days=7, today=TODAY) == (
        date(2026, 11, 1),
        date(2026, 11, 1),
    )
    assert resolve_window(date_range=["2026-11-01", "2026-11-03"], lookback_days=7, today=TODAY)[1] == date(
        2026, 11, 3
    )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"single_date": "2026-11-01", "date_range": ["2026-11-01", "2026-11-02"]}, "not both"),
        ({"date_range": ["2026-11-03", "2026-11-01"]}, "after end"),
        ({"single_date": "2026-11-20"}, "future"),
        ({"single_date": "11/01/2026"}, "YYYY-MM-DD"),
        ({"date_range": ["2026-11-01"]}, "START and END"),
        ({"lookback_days": 0}, ">= 1"),
    ],
)
def test_window_errors(kwargs: dict[str, object], message: str) -> None:
    args: dict[str, object] = {"lookback_days": 7, "today": TODAY} | kwargs
    with pytest.raises(ValueError, match=message):
        resolve_window(**args)  # type: ignore[arg-type]


def test_chunk_range() -> None:
    assert chunk_range(date(2026, 11, 1), date(2026, 11, 5), 2) == [
        (date(2026, 11, 1), date(2026, 11, 2)),
        (date(2026, 11, 3), date(2026, 11, 4)),
        (date(2026, 11, 5), date(2026, 11, 5)),
    ]
    with pytest.raises(ValueError):
        chunk_range(date(2026, 11, 1), date(2026, 11, 5), 0)


@pytest.mark.parametrize(
    "text",
    [
        "https://graph.test/v21/insights?access_token=abc123def&fields=spend",
        '{"refresh_token": "1//0abc"}',
        "developer-token: XYZ987",
        "Authorization: " + "Bear" + "er abc.def.ghi",
        "token EAA" + "B" * 30 + " leaked",
        "key AIza" + "x" * 35,
    ],
)
def test_redact_masks_keys_and_token_shapes(text: str) -> None:
    out = redact(text)

    assert "***" in out
    for leak in ("abc123def", "1//0abc", "XYZ987", "abc.def.ghi", "B" * 30, "x" * 35):
        assert leak not in out


def test_redact_masks_known_secrets_in_every_encoding() -> None:
    secret = "app|s3cr3t value"  # noqa: S105 - a fake
    text = f"raw {secret} url app%7Cs3cr3t%20value plus app%7Cs3cr3t+value"

    assert "s3cr3t" not in redact(text, [secret])


def test_redact_ignores_short_secrets_to_avoid_masking_everything() -> None:
    assert redact("a b c", ["a"]) == "a b c"


def test_unknown_value_means_unknown_roas_not_zero() -> None:
    assert roas(None, Decimal(100)) is None
    assert roas(Decimal(0), Decimal(100)) == Decimal(0)
    assert roas(Decimal(300), Decimal(100)) == Decimal(3)
    assert roas(Decimal(1), Decimal(0)) is None
    assert fmt(None) == "n/a"


def test_cpa() -> None:
    assert cpa(Decimal(100), 4) == Decimal(25)
    assert cpa(Decimal(100), 0) is None
    assert cpa(Decimal(100), None) is None


@pytest.mark.parametrize(
    ("attributed", "total", "allowed"), [(80, 100, True), (79, 100, False), (0, 0, False)]
)
def test_campaign_roas_needs_attribution_coverage(attributed: int, total: int, allowed: bool) -> None:
    coverage = Coverage(attributed, total)

    assert coverage.allows_campaign_roas is allowed
    assert (campaign_roas(Decimal(300), Decimal(100), coverage) is not None) is allowed
