import numpy as np
import pandas as pd
import pytest

from shunkan.backtest.trials import TrialLedger
from shunkan.data.provider import SyntheticProvider
from shunkan.lab import Lab, regimes
from shunkan.store import HistoryArchive


def _rets(start, end, seed=2):
    idx = pd.bdate_range(start, end)
    rng = np.random.default_rng(seed)
    return pd.Series(rng.normal(0.0005, 0.01, len(idx)), index=idx)


def test_india_test_period_splits_at_the_dated_rule_changes():
    r = _rets("2024-06-03", "2026-11-20")
    t = regimes.table("NSE", r, r * 0.5)
    starts = [x["from"] for x in t["rows"]]
    assert starts[0] == "2024-06-03"
    assert {"2024-10-01", "2024-11-20", "2025-02-03", "2025-09-01", "2026-04-01"} <= set(starts)
    assert sum(x["days"] for x in t["rows"]) == len(r)
    one = next(x for x in t["rows"] if x["from"] == "2025-09-01")
    span = r["2025-09-01":"2026-03-31"]
    assert one["return"] == pytest.approx(np.prod(1 + span) - 1)
    assert one["days"] == len(span) and not one["tiny"]
    assert "NSE expiries move to Tuesday" in one["opens_with"]
    short = next(x for x in t["rows"] if x["from"] == "2024-11-20")
    assert short["tiny"] and short["days"] < regimes.TINY


def test_us_splits_at_t_plus_one_and_sec_fee_changes_and_others_have_one_span():
    r = _rets("2024-01-02", "2025-12-31")
    rows = regimes.table("US", r, r)["rows"]
    assert {"2024-05-22", "2024-05-28", "2025-05-14"} <= {x["from"] for x in rows}
    assert next(x for x in rows if x["from"] == "2024-05-22")["tiny"]
    c = regimes.table("CRYPTO", r, r)
    assert len(c["rows"]) == 1 and c["registry"] is None and "no dated rules" in c["note"]


def test_every_lab_result_carries_regimes(tmp_path):
    lab = Lab(tmp_path / "lab", SyntheticProvider(), TrialLedger(tmp_path / "t.json"),
              HistoryArchive(tmp_path / "store"))
    r = lab.run("05_golden_cross", ("NIFTY",))[0]
    rows = r["regimes"]["rows"]
    assert len(rows) >= 6 and rows[0]["from"] >= "2020-01-01"
    assert sum(x["days"] for x in rows) == lab.split_info("NIFTY")["test_days"]
    assert "regimes" not in lab.board()["rows"][0]
