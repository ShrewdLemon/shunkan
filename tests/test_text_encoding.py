"""Text files are read as UTF-8 whatever the locale (CHANGELOG, Packaging)."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _reads_without_encoding(tree: ast.AST) -> list[int]:
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or any(k.arg == "encoding" for k in n.keywords):
            continue
        f = n.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
        if name == "read_text":
            out.append(n.lineno)
        elif name == "open" and not (isinstance(f, ast.Attribute) and getattr(f.value, "id", "") == "os"):
            pos = n.args[0 if isinstance(f, ast.Attribute) else 1:][:1]
            mode = next((k.value for k in n.keywords if k.arg == "mode"), pos[0] if pos else None)
            mode = mode.value if isinstance(mode, ast.Constant) else ("r" if mode is None else "?")
            if isinstance(mode, str) and "r" in mode and "b" not in mode:
                out.append(n.lineno)
    return out


def test_every_text_read_names_utf8():
    hits = [f"{p.relative_to(ROOT)}:{ln}" for p in sorted((ROOT / "src").rglob("*.py"))
            for ln in _reads_without_encoding(ast.parse(p.read_text(encoding="utf-8")))]
    assert not hits, hits


def test_a_utf8_spec_reads_the_same_in_a_latin_locale(tmp_path):
    spec = {"name": "σ-strangle", "hypothesis": "IV ≥ RV — ₹ ← Łódź"}
    p = tmp_path / "spec.json"
    p.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "PYTHONUTF8": "0", "PYTHONPATH": str(ROOT / "src")}
    if os.name != "nt":
        env.update(LC_ALL="en_US.ISO8859-1", LANG="en_US.ISO8859-1")
    code = ("import locale, sys; from shunkan.lab.options.cli import load_spec; "
            "print(locale.getencoding()); print(ascii(load_spec(sys.argv[1])))")
    out = subprocess.run([sys.executable, "-c", code, str(p)], env=env, capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    enc, got = out.stdout.splitlines()[-2:]
    if enc.replace("-", "").lower() == "utf8":
        pytest.skip("no non-UTF-8 locale on this machine")
    assert got == ascii(spec)
