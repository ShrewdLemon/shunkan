"""Every bundled library is named with its licence, and the page credits TradingView as its licence asks."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "shunkan" / "server" / "static"
TV_NOTICE = "TradingView Lightweight Charts™\nCopyright (с) 2025 TradingView, Inc. https://www.tradingview.com/"


def test_every_bundled_file_is_listed_with_its_licence():
    text = (ROOT / "THIRD_PARTY_NOTICES").read_text(encoding="utf-8")
    missing = [p.name for p in (STATIC / "vendor").iterdir() if p.name not in text]
    assert not missing, missing
    assert TV_NOTICE in text
    assert "Apache License\n                           Version 2.0, January 2004" in text
    assert "Copyright © 2010-2023 three.js authors" in text
    assert "Copyright (c) 2019-2023 Alain Dumesny" in text


def test_the_page_credits_tradingview_with_a_link():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'href="https://www.tradingview.com/"' in html
    assert "TradingView Lightweight Charts&trade; Copyright (&#x441;) 2025 TradingView, Inc." in html


def test_the_page_decodes_on_a_windows_default_locale():
    (STATIC / "index.html").read_bytes().decode("cp1252")


def test_the_wheel_carries_the_notices():
    py = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert py["tool"]["setuptools"]["license-files"] == ["LICENSE", "THIRD_PARTY_NOTICES"]
