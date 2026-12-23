"""The package and the code must name the same version: 0.4.1 shipped still calling itself 0.4.0."""
import tomllib
from pathlib import Path

import reckon_mcp

ROOT = Path(__file__).parents[1]


def test_package_code_and_readme_agree():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert reckon_mcp.__version__ == version
    assert f"\nv{version}, " in (ROOT / "README.md").read_text().split("## Status")[1]
