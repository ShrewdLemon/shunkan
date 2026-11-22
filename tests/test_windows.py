"""The suite collects, and its POSIX-only tests skip, where fcntl, os.geteuid and time.tzset are missing."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

AS_WINDOWS = textwrap.dedent("""
    import os, sys, time, types

    def pytest_configure(config):
        try:
            import msvcrt
        except ImportError:
            import fcntl
            msvcrt = types.ModuleType("msvcrt")
            msvcrt.LK_UNLCK, msvcrt.LK_LOCK, msvcrt.LK_NBLCK = 0, 1, 2
            msvcrt.locking = lambda fd, mode, n: fcntl.flock(
                fd, fcntl.LOCK_UN if mode == 0 else fcntl.LOCK_EX | fcntl.LOCK_NB)
            sys.modules["msvcrt"] = msvcrt
        sys.modules["fcntl"] = None
        for mod, name in ((os, "geteuid"), (time, "tzset")):
            if hasattr(mod, name):
                delattr(mod, name)
""")

POSIX_ONLY = [
    "tests/test_fo_store.py::test_an_unreadable_raw_file_fails_the_build_and_keeps_the_other_months",
    "tests/test_algo_risk.py::test_governed_backtest_uses_tick_time_not_wall_time",
    "tests/test_algo_risk.py::test_governed_backtest_refuses_ticks_after_the_close",
    "tests/test_algo_risk.py::test_event_clock_can_be_switched_off",
]


def _pytest(tmp_path, *args):
    (tmp_path / "as_windows.py").write_text(AS_WINDOWS)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), str(ROOT / "src")]),
           "SHUNKAN_HOME": str(tmp_path / ".shunkan")}
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           "-p", "as_windows", "--basetemp", str(tmp_path / "pt"), *args],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)


def test_every_test_module_collects_without_posix_calls(tmp_path):
    out = _pytest(tmp_path, "--collect-only", "tests")
    assert out.returncode == 0, out.stdout[-3000:] + out.stderr[-3000:]
    assert " error" not in out.stdout.splitlines()[-1]


def test_posix_only_tests_skip_without_posix_calls(tmp_path):
    out = _pytest(tmp_path, "-rs", *POSIX_ONLY)
    assert out.returncode == 0, out.stdout[-3000:] + out.stderr[-3000:]
    assert f"{len(POSIX_ONLY)} skipped" in out.stdout.splitlines()[-1]


def test_ci_runs_windows_as_advisory_with_utf8_and_python_3_14():
    ci = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert 'PYTHONUTF8: "1"' in ci
    assert "continue-on-error: ${{ matrix.os == 'windows-latest' }}" in ci
    assert 'python-version: ["3.12", "3.13", "3.14"]' in ci
