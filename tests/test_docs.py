from pathlib import Path

import pytest

from adlake import demo
from adlake.tables import data_dictionary

ROOT = Path(__file__).resolve().parent.parent


def test_the_data_dictionary_is_up_to_date() -> None:
    committed = (ROOT / "docs" / "data_dictionary.md").read_text(encoding="utf-8")

    assert committed == data_dictionary(), "run: uv run python -m adlake.catalog"


def test_the_demo_runs(capsys: pytest.CaptureFixture[str]) -> None:
    demo.main()

    out = capsys.readouterr().out
    assert "run 2: ads_campaign_daily" in out
    assert "MERGE `demo-project.marketing_raw.ads_campaign_daily` AS T" in out
    assert "ROAS n/a" in out
