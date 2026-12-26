"""Regenerate ``docs/data_dictionary.md`` from the table specs."""

from __future__ import annotations

from pathlib import Path

from adlake.tables import data_dictionary

TARGET = Path("docs/data_dictionary.md")


def main() -> None:
    TARGET.write_text(data_dictionary(), encoding="utf-8")


if __name__ == "__main__":
    main()
