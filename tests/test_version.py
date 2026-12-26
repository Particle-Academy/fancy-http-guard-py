"""The version a consumer reads must be the version that was released."""

from __future__ import annotations

import re
from pathlib import Path

import fancy_http_guard


def test_version_matches_the_package_metadata() -> None:
    text = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)
    assert match is not None
    assert fancy_http_guard.__version__ == match.group(1)
