"""Shared test helpers."""

import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def load_fixture() -> Any:
    """Read a small checked JSON file; numbers with decimals stay exact strings."""

    def load(name: str) -> Any:
        return json.loads((FIXTURES / name).read_text(encoding="utf-8"), parse_float=str)

    return load
