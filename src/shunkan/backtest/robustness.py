"""Many paths and a counted parameter map, so a model is judged on more than
one history and one lucky setting.

One backtest is one draw. A Sharpe that only exists at one setting, only on
one split, or only in the order the trades happened is not a property of the
idea. Each function here asks one of those questions and returns plain
numbers; the Lab records every search backtest as a trial and decides how to
say the answers.

All runs are long/flat with next-bar fills at the Lab's costs: a flat
fraction a side (5 + 5 bps), or dated per-date charges of the whole history
(lab.costing.Charges, sliced with the bars), through `_kernel`, which is `engine.run_backtest`'s arithmetic on a
matrix of signals at once so a grid or a walk-forward costs one pass instead
of thousands of engine calls. A test pins the two together.
"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pandas as pd

from shunkan.backtest.engine import BacktestConfig
from shunkan.backtest.result import Trade
from shunkan.script.engine import Memo, _decimals, run_script
from shunkan.script.engine import settings as declared_settings

CFG = BacktestConfig(allow_short=False)
COST = CFG.commission + CFG.slippage
PERIODS = 252
MAX_CELLS = 400
MIN_OOS_BARS = 20
MIN_IS_BARS = 120


# -- the shared kernel ---------------------------------------------------------------------------


def _cut(cost, a: int, b: int):
    """The cost for bars a:b: a flat fraction as it is, dated charges sliced."""
    return cost if isinstance(cost, float | int) else cost.cut(a, b)


def _kernel(sig: np.ndarray, close: np.ndarray, cost=COST) -> np.ndarray:
    """Per-bar returns of each row of target signals over one slice of bars,
    exactly as run_backtest computes them on that slice: the slice starts flat,
    fills land a bar after the signal, and the position earns from the bar after
    the fill. Long/flat: shorts clip to flat. `cost` is a flat fraction a side
    or the slice's dated Charges (a buy pays the buy side of its fill date,
    a sale the sell side)."""
    s = np.clip(np.nan_to_num(np.atleast_2d(sig).astype(np.float64), nan=0.0), 0.0, 1.0)
    pos = np.zeros_like(s)
    pos[:, 2:] = s[:, :-2]
    bar = np.zeros(len(close))
    bar[1:] = close[1:] / close[:-1] - 1.0
    if isinstance(cost, float | int):
        turn = np.abs(np.diff(pos, axis=1, prepend=0.0))
        return pos * bar - turn * cost
    buy, sell = cost.at_bars()
    step = np.diff(pos, axis=1, prepend=0.0)
    return pos * bar - np.clip(step, 0.0, None) * buy - np.clip(-step, 0.0, None) * sell


def _sharpe_rows(r: np.ndarray, periods: int = PERIODS) -> np.ndarray:
    """stats.sharpe per row, its near-zero-spread guard included."""
    r = np.atleast_2d(r)
    if r.shape[1] < 2:
        return np.zeros(r.shape[0])
    mu = r.mean(axis=1)
    sd = r.std(axis=1, ddof=1)
    ok = sd > np.maximum(np.abs(mu), 1.0) * 1e-12
    out = np.zeros(r.shape[0])
    out[ok] = mu[ok] / sd[ok] * math.sqrt(periods)
    return out


def _cagr_rows(r: np.ndarray, periods: int = PERIODS) -> np.ndarray:
    """stats.cagr of the equity each row compounds to. The engine's equity
    starts after the first bar's return, so the first bar is left out."""
    r = np.atleast_2d(r)
    n = r.shape[1]
    if n < 2:
        return np.zeros(r.shape[0])
    total = np.prod(1.0 + r[:, 1:], axis=1)
    years = (n - 1) / periods
    with np.errstate(invalid="ignore"):
        out = np.where(total > 0, np.abs(total) ** (1.0 / years) - 1.0, -1.0)
    return out


def _row(code: str, hist: pd.DataFrame, settings: dict, memo: Memo | None = None) -> np.ndarray:
    sig = run_script(code, hist, settings=settings, memo=memo).signal
    if sig is None:
        raise ValueError("the model never calls long_when, short_when or exit_when")
    return sig.reindex(hist.index).to_numpy(dtype=np.float64)


def _setting_key(c: dict) -> tuple:
    return tuple(sorted((k, type(v).__name__, v) for k, v in c.items()))


class Signals:
    """One model's signal rows on one history, each setting computed once.

    The parameter map, both walk-forwards and jitter all run the same model
    on the same bars (the map and jitter on build + test, which is the whole
    history again), so the map's cells were built three times over and their
    indicators recomputed for every cell. Here a row is computed once per
    setting with indicators shared through a Memo, and a search over a
    different history or model is computed as before. `computed` counts the
    rows built."""

    def __init__(self, code: str, hist: pd.DataFrame):
        self.code, self.hist = code, hist
        self.memo = Memo(hist)
        self.computed = 0
        self._rows: dict[tuple, np.ndarray] = {}
        self._mats: dict[tuple, np.ndarray] = {}

    def fits(self, code: str, hist: pd.DataFrame) -> bool:
        return code == self.code and (hist is self.hist or hist.equals(self.hist))

    def matrix(self, combos: list[dict]) -> np.ndarray:
        keys = tuple(_setting_key(c) for c in combos)
        if keys in self._mats:
            return self._mats[keys]
        rows = []
        for c, k in zip(combos, keys):
            if k not in self._rows:
                self._rows[k] = _row(self.code, self.hist, c, self.memo)
                self.computed += 1
            rows.append(self._rows[k])
        m = self._mats[keys] = np.vstack(rows)
        for i, k in enumerate(keys):
            self._rows[k] = m[i]
        return m


def _signals(code: str, hist: pd.DataFrame, combos: list[dict],
             cache: Signals | None = None) -> np.ndarray:
    if cache is not None and cache.fits(code, hist):
        return cache.matrix(combos)
    return np.vstack([_row(code, hist, c) for c in combos])


def _close(hist: pd.DataFrame) -> np.ndarray:
    cols = {c.lower(): c for c in hist.columns}
    return hist[cols["close"]].to_numpy(dtype=np.float64)


def _axes(code: str, x: str, y: str, others: dict) -> tuple[dict, list, list, dict]:
    declared = {s["name"]: s for s in declared_settings(code)}
    for name in (x, y):
        if name not in declared:
            raise ValueError(f"'{name}' is not a declared setting; declared: "
                             f"{', '.join(declared) or 'none'}")
    if x == y:
        raise ValueError("the map needs two different settings")
    if x in (others or {}) or y in (others or {}):
        raise ValueError("a setting on the map cannot also be held fixed")
    for name in others or {}:
        if name not in declared:
            raise ValueError(f"'{name}' is not a declared setting")
    xs, ys = declared[x]["values"], declared[y]["values"]
    if len(xs) * len(ys) > MAX_CELLS:
        raise ValueError(f"{len(xs)} x {len(ys)} = {len(xs) * len(ys)} cells; at most "
                         f"{MAX_CELLS}. Widen the step.")
    held = {n: (others or {}).get(n, s["default"]) for n, s in declared.items()
            if n not in (x, y)}
    return declared, xs, ys, held


def _join(hist_build: pd.DataFrame, hist_test: pd.DataFrame) -> pd.DataFrame:
    if len(hist_build) and len(hist_test) and hist_build.index[-1] >= hist_test.index[0]:
        raise ValueError("the build period must end before the test period starts")
    return pd.concat([hist_build, hist_test])


# -- the parameter map ---------------------------------------------------------------------------


def grid(hist_build: pd.DataFrame, hist_test: pd.DataFrame, code: str, x: str, y: str,
         others: dict, periods: int = PERIODS, cache: Signals | None = None, cost=COST) -> dict:
    """Every (x, y) combination of the declared ranges, run on BUILD and on TEST.

    Only the build numbers may be used to choose; the test numbers are shown
    beside them so the map can say whether the build peak was a place or an
    accident. The signal is computed once on build + test and then sliced,
    which is what the Lab does for a single run: indicators are causal, so the
    build half is unchanged and the test half starts warm.

    Arrays are indexed [i][j] with i over `xs` and j over `ys`. Settings not on
    the map are held at `others`, else at their defaults (`held`). `trials` is
    one entry per cell with its exact settings and build Sharpe, for the
    ledger.
    """
    declared, xs, ys, held = _axes(code, x, y, others)
    full = _join(hist_build, hist_test)
    combos = [{**held, x: xv, y: yv} for xv in xs for yv in ys]
    sig = _signals(code, full, combos, cache)
    close = _close(full)
    nb = len(hist_build)
    rb_ = _kernel(sig[:, :nb], close[:nb], _cut(cost, 0, nb))
    rt_ = _kernel(sig[:, nb:], close[nb:], _cut(cost, nb, len(close)))
    shape = (len(xs), len(ys))
    bs, ts = _sharpe_rows(rb_, periods).reshape(shape), _sharpe_rows(rt_, periods).reshape(shape)
    bc, tc = _cagr_rows(rb_, periods).reshape(shape), _cagr_rows(rt_, periods).reshape(shape)
    keys = [f"{x}={c[x]},{y}={c[y]}" for c in combos]
    pi, pj = np.unravel_index(int(np.argmax(bs)), shape)
    di, dj = xs.index(declared[x]["default"]), ys.index(declared[y]["default"])
    return {
        "x": x, "y": y, "xs": list(xs), "ys": list(ys), "held": held,
        "build_sharpe": bs.tolist(), "test_sharpe": ts.tolist(),
        "build_cagr": bc.tolist(), "test_cagr": tc.tolist(),
        "cells": len(combos),
        "peak": {"i": int(pi), "j": int(pj), "settings": combos[pi * len(ys) + pj],
                 "build_sharpe": float(bs[pi, pj]), "test_sharpe": float(ts[pi, pj])},
        "default": {"i": di, "j": dj, "settings": combos[di * len(ys) + dj],
                    "build_sharpe": float(bs[di, dj]), "test_sharpe": float(ts[di, dj])},
        "returns_build": {k: pd.Series(rb_[n], index=hist_build.index)
                          for n, k in enumerate(keys)},
        "trials": [{"settings": c, "sharpe": float(s)} for c, s in zip(combos, bs.ravel())],
    }


def plateau(z, i: int, j: int, radius: int = 1) -> dict:
    """Whether the cell (i, j) sits on a plateau or a spike.

    A real effect should survive nudging its settings: the neighbours of a
    good cell should be good too. An isolated peak, much higher than the
    cells around it, is what the best of a noisy grid looks like. Isolated
    means the neighbours' median Sharpe is under half the cell's, or fewer
    than half the neighbours are positive. A non-positive cell has no edge
    to be a plateau of, and a cell with no neighbours shows nothing.
    """
    z = np.asarray(z, dtype=np.float64)
    peak = float(z[i, j])
    lo_i, hi_i = max(i - radius, 0), min(i + radius + 1, z.shape[0])
    lo_j, hi_j = max(j - radius, 0), min(j + radius + 1, z.shape[1])
    block = z[lo_i:hi_i, lo_j:hi_j].copy()
    block[i - lo_i, j - lo_j] = np.nan
    nb = block[np.isfinite(block)]
    if len(nb) == 0:
        return {"cell": peak, "neighbours": 0, "share_positive": None, "median": None,
                "ratio": None, "isolated": True,
                "verdict": "no neighbouring settings to compare with"}
    share = float((nb > 0).mean())
    med = float(np.median(nb))
    ratio = med / peak if peak > 0 else None
    isolated = share < 0.5 or ratio is None or ratio < 0.5
    if ratio is None:
        verdict = "the cell itself does not make money, so there is no plateau to stand on"
    elif isolated:
        verdict = (f"a spike: the settings around it earn {ratio:.0%} of its Sharpe and "
                   f"{share:.0%} of them are positive")
    else:
        verdict = (f"a plateau: the settings around it keep {ratio:.0%} of its Sharpe and "
                   f"{share:.0%} of them are positive")
    return {"cell": peak, "neighbours": int(len(nb)), "share_positive": share, "median": med,
            "ratio": ratio, "isolated": bool(isolated), "verdict": verdict}


# -- probability of backtest overfitting ---------------------------------------------------------


PBO_PASS = 0.3
PBO_COIN = 0.6


def pbo_band(pbo: float) -> str:
    """The Lab's own reading of a PBO, not a threshold from the literature.

    Bailey et al. give no pass mark. Pure noise sits near 0.5, so a pass at
    0.5 would let a coin flip through: the Lab passes only below 0.3, calls
    0.3 to 0.6 a coin flip and above 0.6 likely overfit.
    """
    if pbo < PBO_PASS:
        return "unlikely to be overfit"
    return "near a coin flip" if pbo <= PBO_COIN else "likely overfit"


def pbo_verdict(pbo: float) -> str:
    return (f"{pbo_band(pbo)}: the in-sample winner lands in the bottom half out of "
            f"sample {pbo:.0%} of the time (PBO {pbo:.2f})")


def pbo_cscv(returns: dict[str, pd.Series], s: int = 16, chunk: int = 2048) -> dict:
    """Probability of backtest overfitting by combinatorially symmetric
    cross-validation: Bailey, Borwein, Lopez de Prado & Zhu, "The Probability
    of Backtest Overfitting", Journal of Computational Finance 20(4), 2017
    (SSRN 2326253, 2013-2015), Algorithm 2.3 and section 3.1.

    The return matrix (common dates x configs) is cut into S equal blocks in
    time order; the oldest T mod S rows are dropped so the blocks are equal.
    For every way of choosing S/2 blocks as in-sample (the rest out-of-sample,
    C(S, S/2) splits: 12,870 for S = 16; the paper's text misprints it as
    12,780), the config with the best in-sample Sharpe is found and its
    out-of-sample rank r among the N configs (1 = worst, ties averaged) becomes
    the relative rank w = r / (N + 1) and the logit L = ln(w / (1 - w)). PBO is
    the share of splits with L <= 0: how often the in-sample winner lands at
    or below the out-of-sample median. Near 0, choosing by backtest helps;
    near 1, it actively picks losers; pure noise sits near one half.

    Vectorised by keeping each block's sum and sum of squares per config, so
    every split's Sharpe is a matrix product. `prob_oos_loss` is the paper's
    probability of loss: the share of splits where the in-sample winner's
    out-of-sample Sharpe is negative. Display only: never a trial count. The
    verdict reads the PBO by the Lab's rule in `pbo_band`.
    """
    if s < 2 or s % 2:
        raise ValueError(f"S must be even and at least 2, got {s}")
    names = list(returns)
    base = {"pbo": None, "n_configs": len(names), "s": s, "n_splits": 0, "rows": 0,
            "logits": [], "prob_oos_loss": None}
    if len(names) < 2:
        return {**base, "reason": "needs at least 2 configurations"}
    frame = pd.concat([returns[k] for k in names], axis=1, join="inner", keys=range(len(names)))
    frame = frame.dropna()
    t = len(frame)
    if t < s * 10:
        return {**base, "rows": t,
                "reason": f"{t} common rows; needs at least {s * 10} for S = {s}"}
    b = t // s
    m = frame.to_numpy(dtype=np.float64)[t - b * s:].reshape(s, b, len(names))
    sums, sq = m.sum(axis=1), (m * m).sum(axis=1)
    tot, tot_sq = sums.sum(axis=0), sq.sum(axis=0)
    n_half = b * s // 2
    combos = np.array(list(itertools.combinations(range(s), s // 2)), dtype=np.intp)
    mask = np.zeros((len(combos), s))
    mask[np.arange(len(combos))[:, None], combos] = 1.0

    def sharpe(sm, ssq):
        mu = sm / n_half
        var = (ssq - n_half * mu * mu) / (n_half - 1)
        sd = np.sqrt(np.maximum(var, 0.0))
        ok = sd > np.maximum(np.abs(mu), 1.0) * 1e-12
        return np.where(ok, mu / np.where(ok, sd, 1.0), 0.0)

    lam, loss = [], []
    n = len(names)
    for a in range(0, len(mask), chunk):
        mk = mask[a:a + chunk]
        is_s, is_q = mk @ sums, mk @ sq
        r_is = sharpe(is_s, is_q)
        r_os = sharpe(tot - is_s, tot_sq - is_q)
        best = np.argmax(r_is, axis=1)
        chosen = r_os[np.arange(len(mk)), best][:, None]
        rank = (r_os < chosen).sum(axis=1) + ((r_os == chosen).sum(axis=1) + 1) / 2.0
        w = rank / (n + 1.0)
        lam.append(np.log(w / (1.0 - w)))
        loss.append(chosen[:, 0] < 0)
    lam = np.concatenate(lam)
    loss = np.concatenate(loss)
    pbo = float((lam <= 0).mean())
    keep = lam if len(lam) <= 1000 else lam[np.sort(
        np.random.default_rng(0).choice(len(lam), 1000, replace=False))]
    return {**base, "pbo": pbo, "n_splits": int(len(lam)), "rows": int(b * s),
            "logits": [float(v) for v in keep], "prob_oos_loss": float(loss.mean()),
            "verdict": pbo_verdict(pbo)}


# -- walk-forward cluster ------------------------------------------------------------------------


def _walk(sig: np.ndarray, close: np.ndarray, windows: list[tuple[int, int, int, int]],
          picks: list[int] | None = None, periods: int = PERIODS, cost=COST) -> list[dict]:
    """Per window (is_a, is_b, oos_a, oos_b) as bar positions: pick the row with
    the best in-sample Sharpe, freeze it, and run it out of sample. Each slice
    starts flat, as the engine's walk-forward does. `picks` forces the choice,
    so a test can hold the search fixed and compare the out-of-sample run."""
    out = []
    for w, (a, b, c, d) in enumerate(windows):
        r_is = _kernel(sig[:, a:b], close[a:b], _cut(cost, a, b))
        sr = _sharpe_rows(r_is, periods)
        k = int(np.argmax(sr)) if picks is None else int(picks[w])
        oos = _kernel(sig[k:k + 1, c:d], close[c:d], _cut(cost, c, d))[0]
        out.append({"pick": k, "is_sharpes": sr, "is_sharpe": float(sr[k]),
                    "is_ann": float(_cagr_rows(r_is[k:k + 1], periods)[0]), "oos": oos,
                    "oos_sharpe": float(_sharpe_rows(oos[None], periods)[0])})
    return out


def _windows(idx: pd.DatetimeIndex, is_years: int, oos_months: int,
             anchored: bool) -> list[tuple[int, int, int, int]]:
    wins = []
    start = idx[0] + pd.DateOffset(years=is_years)
    while start <= idx[-1]:
        end = start + pd.DateOffset(months=oos_months)
        c, d = idx.searchsorted(start), idx.searchsorted(end)
        a = 0 if anchored else idx.searchsorted(start - pd.DateOffset(years=is_years))
        if d - c >= MIN_OOS_BARS and c - a >= MIN_IS_BARS:
            wins.append((int(a), int(c), int(c), int(d)))
        start = end
    return wins


def _day(ts) -> str:
    return str(pd.Timestamp(ts).date())


def walk_forward(hist_full: pd.DataFrame, code: str, x: str, y: str, others: dict,
                 is_years=(2, 3, 4), oos_months=(6, 12), anchored: bool = False,
                 split: str = "2020-01-01", periods: int = PERIODS,
                 cache: Signals | None = None, cost=COST) -> dict:
    """Walk-forward as its own out-of-sample design, over the whole history.

    For every (in-sample years, out-of-sample months) pair, the cluster grid,
    windows roll forward to the last date: search the two settings on the
    in-sample window by Sharpe, freeze the pick, trade the next out-of-sample
    window. Many pairs, because a walk-forward that only works at one window
    length was tuned by its window length. `anchored=True` grows the
    in-sample window from the first date instead of rolling it.

    Signals for every cell are computed once on the whole history and sliced
    per window. Indicators are causal, so nothing leaks forward; unlike
    backtest.walkforward, the in-sample windows start warm instead of flat for
    the first indicator-length bars. Each out-of-sample window starts flat and
    pays its entry, as there.

    Per pair: stitched out-of-sample Sharpe and CAGR; WFE = annualised
    out-of-sample return / mean annualised in-sample return of the picks (None
    when that is not positive); share of windows profitable; how often the
    pick changes. Windows whose out-of-sample bars all fall on or after
    `split` are "test", all before it "build", else "both"; `test_oos_sharpe`
    is the stitched Sharpe on dates from `split` on. `trials` lists every
    in-sample grid backtest (windows x cells) with its exact settings, for the
    ledger. `default` is the 3y / 12m pair when asked for, else the first; it
    carries the stitched curve and buy-and-hold on the same dates, from 1.
    """
    declared, xs, ys, held = _axes(code, x, y, others)
    combos = [{**held, x: xv, y: yv} for xv in xs for yv in ys]
    sig = _signals(code, hist_full, combos, cache)
    close = _close(hist_full)
    idx = pd.DatetimeIndex(hist_full.index)
    cut = pd.Timestamp(split)
    pairs = [(int(iy), int(om)) for iy in is_years for om in oos_months]
    want = (3, 12) if (3, 12) in pairs else pairs[0]
    cluster, trials, default = [], [], None
    for iy, om in pairs:
        wins = _windows(idx, iy, om, anchored)
        runs = _walk(sig, close, wins, periods=periods, cost=cost)
        rows, rets = [], []
        for (a, b, c, d), r in zip(wins, runs):
            first, last = idx[c], idx[d - 1]
            period = "test" if first >= cut else "build" if last < cut else "both"
            pick = combos[r["pick"]]
            rows.append({"is_start": _day(idx[a]), "is_end": _day(idx[b - 1]),
                         "oos_start": _day(first), "oos_end": _day(last), "period": period,
                         "pick": {x: pick[x], y: pick[y]}, "is_sharpe": r["is_sharpe"],
                         "oos_sharpe": r["oos_sharpe"],
                         "oos_return": float(np.prod(1.0 + r["oos"]) - 1.0)})
            rets.append(pd.Series(r["oos"], index=idx[c:d]))
            for combo, s in zip(combos, r["is_sharpes"]):
                trials.append({"settings": combo, "sharpe": float(s), "is_years": iy,
                               "oos_months": om, "anchored": anchored,
                               "is_start": _day(idx[a]), "is_end": _day(idx[b - 1])})
        row = {"is_years": iy, "oos_months": om, "windows": len(rows),
               "oos_sharpe": None, "oos_cagr": None, "is_ann_return": None,
               "oos_ann_return": None, "wfe": None, "share_profitable": None,
               "pick_changes": 0, "stability": None, "test_windows": 0,
               "test_oos_sharpe": None}
        if rows:
            stitched = pd.concat(rets)
            arr = stitched.to_numpy()[None]
            is_ann = float(np.mean([r["is_ann"] for r in runs]))
            oos_ann = float(_cagr_rows(arr, periods)[0])
            picks = [tuple(w["pick"].values()) for w in rows]
            changes = sum(p != q for p, q in zip(picks, picks[1:]))
            tail = stitched[stitched.index >= cut].to_numpy()
            row.update({
                "oos_sharpe": float(_sharpe_rows(arr, periods)[0]), "oos_cagr": oos_ann,
                "is_ann_return": is_ann, "oos_ann_return": oos_ann,
                "wfe": oos_ann / is_ann if is_ann > 0 else None,
                "share_profitable": float(np.mean([w["oos_return"] > 0 for w in rows])),
                "pick_changes": int(changes),
                "stability": 1.0 - changes / (len(rows) - 1) if len(rows) > 1 else 1.0,
                "test_windows": sum(w["period"] == "test" for w in rows),
                "test_oos_sharpe": (float(_sharpe_rows(tail[None], periods)[0])
                                    if len(tail) > 1 else None),
            })
            if (iy, om) == want:
                bar = pd.Series(close, index=idx).pct_change().loc[stitched.index]
                bar.iloc[0] = 0.0
                default = {**row, "windows": rows,
                           "equity": (1.0 + stitched).cumprod().rename("equity"),
                           "hold": (1.0 + bar).cumprod().rename("hold")}
        cluster.append(row)
    return {"x": x, "y": y, "held": held, "anchored": anchored, "split": _day(cut),
            "cluster": cluster, "default": default, "trials": trials,
            "n_backtests": len(trials)}


# -- trade-level Monte Carlo ---------------------------------------------------------------------


def trade_monte_carlo(trades: list[Trade], n: int = 2000, skip: float = 0.10,
                      seed: int = 0) -> dict:
    """What the path could have looked like, trade by trade. Not whether the edge is real.

    Each simulated path draws the model's own trades with replacement and
    drops `skip` of them at random (missed fills, a week away), then
    compounds them in trade order. The bands answer: how deep could the
    drawdown have been, how often would the same trades have ended below
    the start. They cannot say whether the edge exists: every path inherits
    the realised trades' mean, so a lucky model looks lucky on every path.
    The timing test and the deflated Sharpe answer that.

    `actual_equity` is the real trades compounded in order, indexed by trade
    number from 0 = start as the bands are; it runs to `n_trades` while the
    bands run to `trades_per_path`.

    `actual_dd_percentile` is the share of simulated paths, in percent, whose
    worst drawdown was at least as deep as the real one: low means the real
    path was among the worst it could have been.
    """
    r = np.array([t.return_pct for t in trades], dtype=np.float64)
    m = len(r)
    k = max(1, m - int(round(skip * m)))
    base = {"n_paths": n, "n_trades": m, "trades_per_path": k, "skip": skip}
    if m < 5:
        return {**base, "equity": None, "actual_equity": None, "final": None, "max_dd": None,
                "prob_below_start": None, "actual_max_dd": None,
                "actual_dd_percentile": None, "reason": f"{m} trades; needs at least 5"}
    rng = np.random.default_rng(seed)
    paths = r[rng.integers(0, m, size=(n, k))]
    eq = np.concatenate([np.ones((n, 1)), np.cumprod(1.0 + paths, axis=1)], axis=1)
    dd = (eq / np.maximum.accumulate(eq, axis=1) - 1.0).min(axis=1)
    act = np.concatenate([[1.0], np.cumprod(1.0 + r)])
    act_dd = float((act / np.maximum.accumulate(act) - 1.0).min())
    bands = np.percentile(eq, [5, 50, 95], axis=0)
    q = lambda v: {f"p{p}": float(np.percentile(v, p)) for p in (5, 50, 95)}  # noqa: E731
    return {**base,
            "equity": {"p5": bands[0].tolist(), "p50": bands[1].tolist(),
                       "p95": bands[2].tolist()},
            "actual_equity": act.tolist(),
            "final": q(eq[:, -1]), "max_dd": q(dd),
            "prob_below_start": float((eq[:, -1] < 1.0).mean()),
            "actual_max_dd": act_dd,
            "actual_dd_percentile": float((dd <= act_dd).mean() * 100.0),
            "verdict": "path risk only: the same trades in another order, a tenth missed; "
                       "it cannot tell whether the edge is real"}


# -- random entries ------------------------------------------------------------------------------


def _runs(pos: np.ndarray) -> np.ndarray:
    """(start, length) of each stretch in the market."""
    p = (np.asarray(pos) > 0).astype(np.int8)
    d = np.diff(np.concatenate([[0], p, [0]]))
    starts, ends = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
    return np.column_stack([starts, ends - starts])


def _starts(lengths: np.ndarray, t: int, rng) -> tuple[np.ndarray, np.ndarray]:
    """The same holding periods, in random order, at random non-overlapping
    times, at least one flat bar apart so each stays its own entry: the
    start bar and length of each hold."""
    k = len(lengths)
    lens = rng.permutation(lengths)
    free = t - int(lens.sum()) - (k - 1)
    slots = np.sort(rng.choice(free + k, size=k, replace=False))
    return slots + np.concatenate([[0], np.cumsum(lens)[:-1]]), lens


def _place(lengths: np.ndarray, t: int, rng) -> np.ndarray:
    """One random placement as a position row (see _starts)."""
    starts, lens = _starts(lengths, t, rng)
    mark = np.zeros(t + 1)
    np.add.at(mark, starts, 1.0)
    np.add.at(mark, starts + lens, -1.0)
    return np.cumsum(mark)[:t]


def _placed_sharpes(lengths: np.ndarray, bar: np.ndarray, n: int, rng,
                    periods: int = PERIODS, cost=COST) -> np.ndarray:
    """The Sharpe of each of n random placements, from prefix sums of the bar
    returns and their squares: O(entries) per draw instead of a draws x bars
    matrix (2 GB at a million one-minute bars). The draws are the ones
    _place would make from the same generator. A hold earns its bars, pays
    the cost on its entry bar and on the bar after it when that bar exists,
    and is flat elsewhere, so the sum and the sum of squares of each row's
    returns come from its holds alone."""
    t = len(bar)
    if t < 2:
        return np.zeros(n)
    k = len(lengths)
    s = np.empty((n, k), dtype=np.intp)
    ln = np.empty((n, k), dtype=np.intp)
    for i in range(n):
        s[i], ln[i] = _starts(lengths, t, rng)
    e = s + ln
    b1 = np.concatenate([[0.0], np.cumsum(bar)])
    b2 = np.concatenate([[0.0], np.cumsum(bar * bar)])
    if isinstance(cost, float | int):
        turns = k + (e < t).sum(axis=1)
        s1 = (b1[e] - b1[s]).sum(axis=1) - cost * turns
        s2 = (b2[e] - b2[s]).sum(axis=1) - 2.0 * cost * bar[s].sum(axis=1) + cost * cost * turns
    else:
        buy, sell = cost.at_bars()
        out_ = np.where(e < t, sell[np.minimum(e, t - 1)], 0.0)
        cin = buy[s]
        s1 = (b1[e] - b1[s]).sum(axis=1) - cin.sum(axis=1) - out_.sum(axis=1)
        s2 = ((b2[e] - b2[s]).sum(axis=1) - 2.0 * (cin * bar[s]).sum(axis=1)
              + (cin * cin).sum(axis=1) + (out_ * out_).sum(axis=1))
    mu = s1 / t
    sd = np.sqrt(np.maximum((s2 - s1 * mu) / (t - 1), 0.0))
    ok = sd > np.maximum(np.abs(mu), 1.0) * 1e-12
    out = np.zeros(n)
    out[ok] = mu[ok] / sd[ok] * math.sqrt(periods)
    return out


def random_entry(hist: pd.DataFrame, positions: pd.Series, n: int = 1000, seed: int = 0,
                 periods: int = PERIODS, cost=COST) -> dict:
    """The model against random strategies with the same entries and holds.

    `positions` is the position held each bar (BacktestResult.positions).
    Each random strategy takes the model's holding periods, shuffles them,
    and places them at random non-overlapping times in the same bars: same
    number of entries, same time in the market, same costs. If the model's
    Sharpe is ordinary among them, its timing added nothing over being
    invested that often. Unlike the stage-1 timing test, which shuffles
    fixed-size blocks, whole holds move here, so a hold is never cut in two.
    p counts the model itself among the draws, so it is never zero.
    """
    close = _close(hist)
    pos = (positions.reindex(hist.index).fillna(0.0).to_numpy(dtype=np.float64) > 0).astype(float)
    bar = np.zeros(len(close))
    bar[1:] = close[1:] / close[:-1] - 1.0

    def rets(p):
        if isinstance(cost, float | int):
            return p * bar - np.abs(np.diff(p, axis=-1, prepend=0.0)) * cost
        buy, sell = cost.at_bars()
        step = np.diff(p, axis=-1, prepend=0.0)
        return p * bar - np.clip(step, 0.0, None) * buy - np.clip(-step, 0.0, None) * sell

    model = float(_sharpe_rows(rets(pos)[None], periods)[0])
    runs = _runs(pos)
    base = {"model_sharpe": model, "n_entries": int(len(runs)),
            "bars_held": int(runs[:, 1].sum()) if len(runs) else 0, "n": n}
    if len(runs) == 0:
        return {**base, "null_sharpes": [], "percentile": None, "p": None,
                "reason": "the model never entered"}
    null = _placed_sharpes(runs[:, 1], bar, n, np.random.default_rng(seed), periods, cost)
    p = float((np.sum(null >= model) + 1) / (n + 1))
    return {**base, "null_sharpes": null.tolist(),
            "null": {f"p{q}": float(np.percentile(null, q)) for q in (5, 50, 95)},
            "percentile": float((null < model).mean() * 100.0), "p": p,
            "verdict": (f"the timing beats {(null < model).mean():.0%} of random entries "
                        f"with the same holds (p={p:.3f})")}


# -- jitter --------------------------------------------------------------------------------------


def jitter(hist_build: pd.DataFrame, hist_test: pd.DataFrame, code: str, settings: dict,
           pct: float = 0.10, n: int = 50, seed: int = 0, periods: int = PERIODS,
           cache: Signals | None = None, cost=COST) -> dict:
    """Nudge every declared setting at once by up to +-pct and run it again.

    A model whose test Sharpe needs its exact numbers is a fit, not an idea.
    Starting from `settings` (defaults for any left out), each draw moves
    each setting by up to max(pct of its value, one unit), where a unit is 1
    for an int setting and its step for a float one, rounds, and clips to the
    declared range. A draw that lands within a unit of the start everywhere
    has one movable setting pushed a full unit, so no draw is the as-written
    model in disguise; small ints would otherwise round back every time.
    Repeated draws are scored once: `distinct` is the number of versions run,
    and `trials` is one entry per version with its build Sharpe, for the ledger.
    """
    declared = declared_settings(code)
    if not declared:
        raise ValueError("the model declares no settings to jitter")
    start = {s["name"]: (settings or {}).get(s["name"], s["default"]) for s in declared}
    unit = {s["name"]: 1 if s["int"] else s["step"] for s in declared}

    def snap(s, v):
        v = min(max(v, s["lo"]), s["hi"])
        if s["int"]:
            return int(round(v))
        return round(float(v), max(_decimals(s["step"]), _decimals(s["lo"]), _decimals(s["default"])))

    def moved(s, v):
        return abs(v - start[s["name"]]) >= unit[s["name"]] - 1e-9

    pushes = {s["name"]: [v for v in (snap(s, start[s["name"]] + d * unit[s["name"]]) for d in (-1, 1))
                          if moved(s, v)] for s in declared}
    movable = [s for s in declared if pushes[s["name"]]]
    rng = np.random.default_rng(seed)
    key = lambda c: tuple(c[s["name"]] for s in declared)  # noqa: E731
    seen, combos = {key(start)}, []
    for _ in range(n):
        c = {}
        for s in declared:
            h = max(pct * abs(start[s["name"]]), unit[s["name"]])
            c[s["name"]] = snap(s, start[s["name"]] + rng.uniform(-h, h))
        if movable and not any(moved(s, c[s["name"]]) for s in declared):
            s = movable[rng.integers(len(movable))]
            opts = pushes[s["name"]]
            c[s["name"]] = opts[rng.integers(len(opts))]
        if key(c) not in seen:
            seen.add(key(c))
            combos.append(c)
    base = {"pct": pct, "n": n, "distinct": len(combos), "start": start}
    if not combos:
        return {**base, "draws": [], "build": None, "test": None, "trials": []}
    full = _join(hist_build, hist_test)
    sig = _signals(code, full, combos, cache)
    close = _close(full)
    nb = len(hist_build)
    bs = _sharpe_rows(_kernel(sig[:, :nb], close[:nb], _cut(cost, 0, nb)), periods)
    ts = _sharpe_rows(_kernel(sig[:, nb:], close[nb:], _cut(cost, nb, len(close))), periods)

    def q(v):
        return {"min": float(v.min()), "median": float(np.median(v)), "max": float(v.max()),
                "share_positive": float((v > 0).mean())}

    return {**base,
            "draws": [{"settings": c, "build_sharpe": float(b), "test_sharpe": float(t)}
                      for c, b, t in zip(combos, bs, ts)],
            "build": q(bs), "test": q(ts),
            "trials": [{"settings": c, "sharpe": float(b)} for c, b in zip(combos, bs)]}


# -- funnel --------------------------------------------------------------------------------------


def funnel(steps: list[tuple[str, bool | None, str]]) -> list[dict]:
    """The survival funnel: each check in order, and whether the model is
    still standing after it. A check that could not be measured (None) does
    not pass: an unmeasured gate is not an open one."""
    out, alive = [], True
    for name, passed, detail in steps:
        alive = alive and passed is True
        out.append({"step": name, "passed": passed,
                    "status": "n/a" if passed is None else "pass" if passed else "fail",
                    "detail": detail, "survives": alive})
    return out
