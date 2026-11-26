"""Daily India and US equities score exactly as before periods_per_year was
threaded through the Lab: every field the pre-change Lab returned is equal.

The golden file was written by the pre-change code on these fixed bars
(SHUNKAN_WRITE_GOLDEN=1 rewrites it; only do that on purpose). That code
cross-checked every symbol but BANKNIFTY on NIFTY, so ^GSPC names NIFTY as
its cross-check here to run the same work. The Lab now charges each market's
dated cost table by default; with the "flat" preset (the old 5 + 5 bps) every
field is still the golden's."""

import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from shunkan.backtest.trials import TrialLedger
from shunkan.lab import Lab
from shunkan.store import HistoryArchive

GOLDEN = Path(__file__).parent / "fixtures" / "lab_parity_252.json"
DROP = {"id", "ts", "seconds"}
# The random-entry null is summed from prefix sums since Task B, not from a
# draws x bars matrix: same draws, rounding moves by under 1e-12 (the gate the
# plan set for that change). Every other field stays bit-identical.
NEAR = (".random_entry.null.", ".random_entry.null_sharpes[")


def _bars(seed: int, n: int = 3200) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=pd.Timestamp("2026-11-20"), periods=n)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.011, n)))
    return pd.DataFrame({"open": close * (1 + rng.normal(0, 0.002, n)), "high": close * 1.01,
                         "low": close * 0.99, "close": close, "volume": 1000.0}, index=idx)


FRAMES = {"^NSEI": 11, "^NSEBANK": 12, "^GSPC": 13, "^IXIC": 14}


@pytest.fixture(autouse=True)
def _every_row(monkeypatch):
    """The golden's bars are business days, so they sit on NSE and NYSE
    holidays the Lab now leaves out (audit.screen). Parity is of the scoring
    path on the same rows, so the screen keeps every row here."""
    from shunkan.lab import audit

    monkeypatch.setattr(audit, "screen", lambda market, raw: (raw.assign(
        date=pd.to_datetime(raw["date"])).sort_values("date").reset_index(drop=True),
        {"market": market, "calendar": True, "closed_days": [], "omitted": [], "kept": len(raw),
         "dropped": 0, "unchecked": None}))


class Fixed:
    history_source = "parity-feed"

    def history(self, symbol, period="1y", interval="1d"):
        from shunkan.markets import normalize_symbol

        return _bars(FRAMES[normalize_symbol(symbol)])


def _strip(x):
    if isinstance(x, dict):
        return {k: _strip(v) for k, v in x.items() if k not in DROP}
    if isinstance(x, list):
        return [_strip(v) for v in x]
    return x


def _outputs(tmp_path) -> dict:
    lab = Lab(tmp_path / "lab", Fixed(), TrialLedger(tmp_path / "trials.json"),
              HistoryArchive(tmp_path / "store"))
    lab._now = lambda: pd.Timestamp("2026-11-25T10:00:00Z")
    out = {"run_india": lab.run("05_golden_cross", ("NIFTY", "BANKNIFTY"), costs="flat"),
           "run_us": lab.run("05_golden_cross", ("^GSPC",), costs="flat"),
           "robust_india": lab.robustness("01_trend_calm", "NIFTY", costs="flat")}
    us = lab.robustness("01_trend_calm", "^GSPC", cross="NIFTY", costs="flat")
    out["robust_us"] = {k: v for k, v in us.items() if k not in ("cross", "cross_note", "funnel",
                                                                   "survived", "verdict",
                                                                   "trials_added")}
    board = lab.board()
    out["board"] = {**board, "rows": {f"{r['model']}|{r['symbol']}": r for r in board["rows"]}}
    return json.loads(json.dumps(_strip(out)))


def _same(old, new, path="$"):
    if isinstance(old, dict):
        assert isinstance(new, dict), path
        for k, v in old.items():
            assert k in new, f"{path}.{k} missing"
            _same(v, new[k], f"{path}.{k}")
    elif isinstance(old, list):
        assert isinstance(new, list) and len(old) == len(new), path
        for i, (a, b) in enumerate(zip(old, new)):
            _same(a, b, f"{path}[{i}]")
    elif isinstance(old, float) and any(k in path for k in NEAR):
        assert isinstance(new, float) and abs(old - new) < 1e-12, f"{path}: {old!r} != {new!r}"
    else:
        assert old == new, f"{path}: {old!r} != {new!r}"


def test_india_and_us_daily_results_are_unchanged(tmp_path):
    got = _outputs(tmp_path)
    if os.environ.get("SHUNKAN_WRITE_GOLDEN") == "1":
        GOLDEN.write_text(json.dumps(got, sort_keys=True))
        pytest.skip("golden written")
    _same(json.loads(GOLDEN.read_text()), got)
