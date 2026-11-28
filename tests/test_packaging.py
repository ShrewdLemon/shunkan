"""Files a non-editable install needs are found as package resources, not via the repo tree."""

from __future__ import annotations

import json
import re
import tomllib
from importlib import resources
from pathlib import Path

import shunkan

ROOT = Path(__file__).resolve().parents[1]


def test_rules_json_load_as_resources():
    rules = resources.files("shunkan.markets.rules")
    for name in ("india.json", "us.json", "nse_calendar.json"):
        assert json.loads(rules.joinpath(name).read_text(encoding="utf-8"))


def test_static_index_and_assets_are_resources():
    static = resources.files("shunkan.server").joinpath("static")
    assert "<html" in static.joinpath("index.html").read_text(encoding="utf-8").lower()
    for name in ("app.js", "styles.css", "vendor/three.module.min.js"):
        assert static.joinpath(name).is_file()


def test_lab_examples_and_tui_stylesheet_are_resources():
    lab = resources.files("shunkan.lab").joinpath("examples")
    assert any(p.name.endswith(".shn") for p in lab.iterdir())
    assert resources.files("shunkan.ui").joinpath("shunkan.tcss").is_file()


def test_every_package_data_glob_matches_a_file():
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    for pkg, globs in cfg["tool"]["setuptools"]["package-data"].items():
        base = ROOT / "src" / Path(*pkg.split("."))
        for g in globs:
            assert list(base.glob(g)), f"{pkg}: {g} matches nothing"


def test_version_matches_pyproject():
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert cfg["project"]["version"] == shunkan.__version__
    assert re.search(rf"^## {re.escape(shunkan.__version__)}\b",
                     (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)


def test_release_notes_name_the_markets_options_and_intraday_runs_reach():
    for doc in ("CHANGELOG.md", "ROADMAP.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        for name in ("Options lab", "Intraday Lab"):
            line = next(ln for ln in text.splitlines() if f"**{name}" in ln)
            assert "NSE" in line and "US" in line, (doc, name)


def test_release_workflow_publishes_tags_by_trusted_publishing_only():
    wf = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert 'tags: ["v*"]' in wf
    assert "id-token: write" in wf and "pypa/gh-action-pypi-publish@release/v1" in wf
    assert "password" not in wf and "PYPI_API_TOKEN" not in wf
