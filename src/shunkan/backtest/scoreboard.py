"""The numbers the Lab prints beside a model, so nobody has to take one on trust.

A single Sharpe hides most of what decides whether to believe it: how wide
it really is, how long the money sat under water, whether five trades made
the whole result, what doubling the costs does, and whether the best of a
search beats a search over noise. Each function here answers one of those
and returns plain numbers; the view decides how to say them.
"""

from __future__ import annotations

import ast
import math
import re
from dataclasses import replace

import numpy as np
import pandas as pd

from shunkan.analytics import stats
from shunkan.backtest.engine import BacktestConfig, run_backtest
from shunkan.backtest.result import Trade
from shunkan.backtest.validate import sharpe
from shunkan.script.engine import ScriptError, settings

NAN = float("nan")


def sharpe_ci(returns: pd.Series, periods: int = 252, z: float = 1.96) -> tuple[float, float]:
    """Confidence interval for the annualised Sharpe, skew and fat tails included.

    Mertens (2002) / Lo (2002) standard error on the per-period Sharpe. The
    plain sqrt(1/n) form assumes normal returns, and negative skew with fat
    tails, which most timing models have, makes the true interval wider.
    NaN when there is too little data or the moments leave the variance
    undefined: an interval made up from nothing is worse than none.
    """
    r = np.asarray(returns, dtype=np.float64)
    r = r[np.isfinite(r)]
    n = len(r)
    if n < 20:
        return NAN, NAN
    sd = r.std(ddof=1)
    if sd <= 1e-12:
        return NAN, NAN
    sr = r.mean() / sd
    g3 = float(((r - r.mean()) ** 3).mean() / sd ** 3)
    g4 = float(((r - r.mean()) ** 4).mean() / sd ** 4)
    var = 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr ** 2
    if var <= 0:
        return NAN, NAN
    se = math.sqrt(var / (n - 1))
    k = math.sqrt(periods)
    return float((sr - z * se) * k), float((sr + z * se) * k)


def _label(x) -> str:
    return str(x.date()) if hasattr(x, "date") else str(x)


def time_under_water(equity: pd.Series) -> dict:
    """Longest stretch spent below a prior peak.

    `start` is the peak the stretch fell from, `end` the bar that regained it,
    or the last bar if it never did: an unfinished drawdown is still one, and
    usually the one that matters. `bars` counts the bars below the peak.
    """
    eq = equity.dropna()
    out = {"bars": 0, "days": 0, "start": None, "end": None}
    if len(eq) < 2:
        return out
    v = eq.to_numpy(dtype=np.float64)
    peak = np.maximum.accumulate(v)
    under = v < peak
    best, i, n = 0, 0, len(v)
    span = None
    while i < n:
        if not under[i]:
            i += 1
            continue
        j = i
        while j < n and under[j]:
            j += 1
        if j - i > best:
            best = j - i
            span = (i - 1, min(j, n - 1))
        i = j
    if span is None:
        return out
    a, b = eq.index[span[0]], eq.index[span[1]]
    try:
        days = int((pd.Timestamp(b) - pd.Timestamp(a)).days)
    except (TypeError, ValueError):
        days = best
    return {"bars": best, "days": days, "start": _label(a), "end": _label(b)}


def top_trades_share(trades: list[Trade], k: int = 5) -> dict:
    """How much of the compounded result the best k trades carried.

    A share near 1 means the model is a handful of lucky trades and the rest
    is noise around zero; a share above 1 means everything else lost money.
    """
    rets = np.array([t.return_pct for t in trades], dtype=np.float64)
    total = float(np.prod(1.0 + rets) - 1.0) if len(rets) else 0.0
    rest = np.sort(rets)[:-k] if k > 0 else rets
    without = float(np.prod(1.0 + rest) - 1.0) if len(rest) else 0.0
    share = 1.0 - without / total if total > 0 else None
    return {"total": total, "without_top": without, "share_top": share}


def per_year(returns: pd.Series, bench_returns: pd.Series) -> list[dict]:
    """Compounded return per calendar year, model beside buy-and-hold."""
    def yearly(r):
        r = r.dropna()
        return (1.0 + r).groupby(r.index.year).prod() - 1.0

    m, h = yearly(returns), yearly(bench_returns)
    return [{"year": int(y), "model": float(m[y]),
             "hold": float(h[y]) if y in h.index else NAN} for y in m.index]


def turnover(positions: pd.Series, periods: int = 252) -> float:
    """Position units traded per year, the entry from flat included, as the
    engine charges costs. Long/flat: a round trip is 2."""
    p = positions.dropna().to_numpy(dtype=np.float64)
    if len(p) == 0:
        return 0.0
    return float(np.abs(np.diff(p, prepend=0.0)).sum() / (len(p) / periods))


def _run(hist, signal, base: BacktestConfig, commission: float, slippage: float, costs=None):
    res = run_backtest(hist, signal, replace(base, commission=commission, slippage=slippage,
                                             costs=costs))
    return res, stats.sharpe(res.returns, periods_per_year=base.periods_per_year)


def cost_stress(hist, signal, multipliers=(0, 1, 2, 3),
                base: BacktestConfig = BacktestConfig()) -> list[dict]:
    """The same model at 0x, 1x, 2x, 3x the assumed costs.

    The default 5 + 5 bps a side is a guess about fills nobody has seen yet.
    A model that only works at 1x has no margin for the guess being wrong.
    With a dated cost model (base.costs) every part of it is scaled, and
    bps_side is its average a side over these bars.
    """
    rows = []
    for m in multipliers:
        if base.costs is None:
            res, sr = _run(hist, signal, base, base.commission * m, base.slippage * m)
            bps = (base.commission + base.slippage) * m * 1e4
        else:
            model = base.costs.scaled(m)
            res, sr = _run(hist, signal, base, base.commission, base.slippage, model)
            bps = model.mean_side_bps(hist.index, hist["close"].to_numpy())
        rows.append({"mult": m, "bps_side": bps,
                     "cagr": stats.cagr(res.equity, base.periods_per_year), "sharpe": sr})
    return rows


def breakeven_bps(hist, signal, base: BacktestConfig = BacktestConfig(),
                  cap: float = 200.0) -> float | None:
    """Cost a side, in bps, at which the annualised Sharpe falls to zero.

    Commission and slippage are split equally; only their sum matters to the
    engine. It is a flat cost a side whatever base.costs says: it measures
    the signal, not the cost table. None when there is nothing to erase at
    zero cost; `cap` means "at least cap", a model that shrugs off 2% a side
    is a different problem.
    """
    def sr(bps):
        c = bps / 2.0 / 1e4
        return _run(hist, signal, base, c, c)[1]

    if sr(0.0) <= 0:
        return None
    if sr(cap) > 0:
        return float(cap)
    lo, hi = 0.0, float(cap)
    while hi - lo > 0.5:
        mid = (lo + hi) / 2.0
        if sr(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def effective_trials(returns: list[pd.Series]) -> tuple[float, float]:
    """How many independent tries a set of correlated models amounts to.

    n_eff = rho + (1 - rho) * N, with rho the mean pairwise correlation of
    their returns: a constant-correlation approximation in the spirit of
    Bailey & Lopez de Prado's deflated Sharpe; its primary source is not
    confirmed, so it is shown beside N and never replaces it. Six variants of one trend
    rule are closer to one trial than to six, and deflating by six would
    punish them for a search they did not really run.
    """
    n = len(returns)
    if n < 2:
        return float(n), NAN
    frame = pd.concat(list(returns), axis=1, join="inner", keys=range(n)).dropna()
    c = frame.corr().to_numpy()
    off = c[~np.eye(n, dtype=bool)]
    off = off[np.isfinite(off)]
    if len(off) == 0:
        return float(n), NAN
    rho = float(np.clip(off.mean(), 0.0, 1.0))
    return rho + (1.0 - rho) * n, rho


def best_of_n_permutation(positions: list[pd.Series], bar_returns: list[pd.Series],
                          n_permutations: int = 1000, block_size: int = 20,
                          seed: int = 0, periods: int = 252) -> dict:
    """The search-aware counterpart of the single-model timing test.

    `validate.permutation_test` asks whether one model's timing beats random
    placement. Asked of the best of N models it is fooled, because the best
    was picked for beating chance on this series. Here every permutation
    reshuffles EVERY model, block-wise as the single test does, and keeps the
    best null Sharpe across them, so the observed best is compared with the
    best that N shuffled models reach. Models of equal length share each
    shuffle, which keeps their correlation in the null; otherwise each draws
    its own.
    """
    pos_l, ret_l = [], []
    for p, r in zip(positions, bar_returns):
        p = np.asarray(p, dtype=np.float64)
        r = np.asarray(r, dtype=np.float64)
        n = min(len(p), len(r))
        p, r = p[:n], r[:n]
        good = np.isfinite(p) & np.isfinite(r)
        p, r = p[good], r[good]
        if len(p) < block_size * 4:
            raise ValueError(f"need at least {block_size * 4} bars, got {len(p)}")
        pos_l.append(p)
        ret_l.append(r)
    if not pos_l:
        raise ValueError("no models")

    observed = max(sharpe(p * r, periods) for p, r in zip(pos_l, ret_l))

    blocks = []
    for p in pos_l:
        nb = int(np.ceil(len(p) / block_size))
        padded = np.zeros(nb * block_size)
        padded[:len(p)] = p
        blocks.append(padded.reshape(nb, block_size))
    shared = len({b.shape[0] for b in blocks}) == 1

    rng = np.random.default_rng(seed)
    nulls = np.empty(n_permutations)
    for i in range(n_permutations):
        perm = rng.permutation(blocks[0].shape[0]) if shared else None
        best = -np.inf
        for b, p, r in zip(blocks, pos_l, ret_l):
            order = perm if shared else rng.permutation(b.shape[0])
            best = max(best, sharpe(b[order].ravel()[:len(p)] * r, periods))
        nulls[i] = best

    p_value = float((np.sum(nulls >= observed) + 1) / (n_permutations + 1))
    return {"observed_best": float(observed), "p_value": p_value,
            "n_models": len(pos_l), "n_permutations": n_permutations}


_HYPOTHESIS = re.compile(r"^\s*#\s*hypothesis\s*:(.*)$", re.IGNORECASE | re.MULTILINE)


def hypothesis(code: str) -> str | None:
    """The model's stated hypothesis: the first `# hypothesis:` line."""
    m = _HYPOTHESIS.search(code)
    text = m.group(1).strip() if m else ""
    return text or None


LAGS = ("shift", "change", "momentum")
_OPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b, ast.FloorDiv: lambda a, b: a // b}


def _const(node, names: dict, depth: int = 0):
    """A lag's value when the source fixes it: literals, arithmetic on them,
    and names assigned exactly once. None when it is not known before a run."""
    if depth > 20:
        return None
    if isinstance(node, ast.Constant):
        v = node.value
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _const(node.operand, names, depth + 1)
        return None if v is None else -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        a, b = _const(node.left, names, depth + 1), _const(node.right, names, depth + 1)
        try:
            return None if a is None or b is None else _OPS[type(node.op)](a, b)
        except ZeroDivisionError:
            return None
    if isinstance(node, ast.Name) and node.id in names:
        return _const(names[node.id], names, depth + 1)
    return None


def _assigned_once(tree) -> dict:
    seen: dict[str, list] = {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for t in targets:
                for x in ast.walk(t):
                    if isinstance(x, ast.Name):
                        seen.setdefault(x.id, []).append(
                            n.value if isinstance(n, ast.Assign) and t is x else None)
    return {k: v[0] for k, v in seen.items() if len(v) == 1 and v[0] is not None}


def lint(code: str) -> list[str]:
    """Plain-English warnings about a model's source, before it is run.

    These do not stop a run. They are the mistakes that make a backtest lie
    without any error: reading tomorrow's bar, never leaving a position, and
    testing an idea nobody wrote down first.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"line {exc.lineno}: does not parse ({exc.msg})"]
    warns, calls, names = [], set(), _assigned_once(tree)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        calls.add(node.func.id)
        if node.func.id in LAGS:
            n = node.args[1] if len(node.args) > 1 else next(
                (k.value for k in node.keywords if k.arg == "n"), None)
            v = None if n is None else _const(n, names)
            if v is not None and v < 0:
                warns.append(f"line {node.lineno}: {ast.unparse(node)} reads a future bar "
                             "(look-ahead); the backtest will look far better than any "
                             "live run can")
    if not calls & {"long_when", "short_when"}:
        warns.append("no long_when or short_when: the model never enters a position")
    if "exit_when" not in calls:
        warns.append("no exit_when: a position is held until the opposite entry fires, "
                     "or forever")
    if hypothesis(code) is None:
        warns.append("no '# hypothesis:' line: write down what should happen before "
                     "running it, or any result will look like it was expected")
    return warns + _settings_lint(code, tree)


def _settings_lint(code: str, tree) -> list[str]:
    try:
        declared = settings(code)
    except ScriptError as exc:
        return [str(exc)]
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    warns = [f"line {s['line']}: setting '{s['name']}' is declared but never used, so "
             "searching it only adds trials" for s in declared if s["name"] not in used]
    if len(declared) > 2:
        warns.append(f"{len(declared)} settings declared: the map searches the first two; "
                     "the others are held at their default values")
    return warns


def param_count(code: str) -> int:
    """Declared settings plus the numeric literals left in the source: every
    number a reader sees and could have tuned. Other comments do not count;
    ast never sees them. A malformed setting line counts nothing, and lint
    says why."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return 0
    try:
        n_set = len(settings(code))
    except ScriptError:
        n_set = 0
    return n_set + sum(1 for n in ast.walk(tree) if isinstance(n, ast.Constant)
                       and isinstance(n.value, (int, float)) and not isinstance(n.value, bool))
