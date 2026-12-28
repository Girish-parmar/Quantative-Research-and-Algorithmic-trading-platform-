"""Proves that a clean environment has the right Python, package and pinned versions."""

import re
import sys
import tomllib
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from typing import Any

from packaging.markers import Marker

import quantdesk

BACKEND = Path(__file__).resolve().parents[2]


def pins() -> list[str]:
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))
    return [*project["project"]["dependencies"], *project["dependency-groups"]["dev"]]


def test_python_version() -> None:
    assert sys.version_info[:2] == (3, 13)


def test_package_is_installed() -> None:
    assert quantdesk.__version__ == version("quantdesk")


def test_every_dependency_is_pinned_and_installed_exactly() -> None:
    assert pins()
    for pin in pins():
        pin, _, marker = pin.partition("; ")
        if marker and not Marker(marker).evaluate():
            continue  # for another operating system
        # "+cpu" names the build, so that the one for graphics cards is noticed too
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)(?:\[[a-z,]+\])?==([0-9][0-9A-Za-z.]*(?:\+[a-z]+)?)", pin)
        assert match, f"{pin} is not an exact version"
        assert version(match[1]) == match[2]


def test_fixture_prices_stay_exact(load_fixture: Any) -> None:
    closes = [Decimal(bar["close"]) for bar in load_fixture("sample_bars.json")["bars"]]
    assert closes[1] - closes[0] == Decimal("0.25")
