"""The package and the code must name the same version: 0.4.1 shipped still calling itself 0.4.0."""
import tomllib
from pathlib import Path

import pytest

import reckon_mcp
from reckon_mcp.healer import main

ROOT = Path(__file__).parents[1]


def test_package_code_and_readme_agree():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert reckon_mcp.__version__ == version
    assert f"\nv{version}, " in (ROOT / "README.md").read_text().split("## Status")[1]


def test_the_command_says_its_version(capsys, monkeypatch):
    monkeypatch.setattr("sys.argv", ["reckon", "--version"])
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 0 and capsys.readouterr().out == f"reckon {reckon_mcp.__version__}\n"
