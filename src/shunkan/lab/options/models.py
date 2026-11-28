"""Option strategies written down as rule sets, so a run can be repeated, counted and failed.

A model is a structure (straddle, strangle, iron condor, vertical, calendar), a side, an entry
rule (days to expiry, optional weekday), how strikes are picked (at the money, by delta, by points
from the forward) and exits (take-profit and stop as a percent of the entry premium, a days-to-
expiry time exit, else hold to expiry). Every model states its hypothesis; one that does not is
refused, as the equity Lab refuses a script without one.
"""

from __future__ import annotations

import copy
import hashlib
import json

STRUCTURES = ("straddle", "strangle", "iron_condor", "vertical", "calendar")
SIDES = ("short", "long")
STRIKE_BY = ("atm", "delta", "points")
AT_THE_MONEY = ("straddle", "calendar")

DEFAULTS = {
    "structure": "straddle",
    "side": "short",
    "hypothesis": "",
    "entry": {"dte": 7, "dte_tol": 3, "weekday": None},
    "strikes": {"by": "atm", "delta": 0.25, "points": 0.0, "wing_delta": 0.10, "wing_points": None,
                "right": "PE", "far_dte": 35, "delta_tol": 0.08},
    "exits": {"take_profit_pct": None, "stop_pct": None, "exit_dte": None},
    "capital": {"assumed_margin_pct": 15.0},
    "spread": {"measure": True, "fractions": None, "min_points": 0.0},
}

BUILTIN = {
    "short_straddle_weekly": {
        "structure": "straddle", "side": "short",
        "hypothesis": "weekly ATM straddles are priced above the move that follows (variance "
                      "risk premium), enough to pay costs and the spread",
        "entry": {"dte": 4, "dte_tol": 2}, "strikes": {"by": "atm"},
        "exits": {"stop_pct": 100}},
    "long_straddle_monthly": {
        "structure": "straddle", "side": "long",
        "hypothesis": "monthly ATM straddles bought 30 days out are cheap against the realised move",
        "entry": {"dte": 30, "dte_tol": 5}, "strikes": {"by": "atm"},
        "exits": {"take_profit_pct": 50, "exit_dte": 7}},
    "short_strangle_16d": {
        "structure": "strangle", "side": "short",
        "hypothesis": "16-delta strangles a month out collect more premium than the tails cost",
        "entry": {"dte": 30, "dte_tol": 5}, "strikes": {"by": "delta", "delta": 0.16},
        "exits": {"take_profit_pct": 50, "stop_pct": 200, "exit_dte": 5}},
    "iron_condor_16_5": {
        "structure": "iron_condor", "side": "short",
        "hypothesis": "16-delta condors with 5-delta wings earn the premium with the tail capped",
        "entry": {"dte": 30, "dte_tol": 5},
        "strikes": {"by": "delta", "delta": 0.16, "wing_delta": 0.05},
        "exits": {"take_profit_pct": 50, "exit_dte": 5}},
    "bull_put_spread": {
        "structure": "vertical", "side": "short",
        "hypothesis": "25-delta put credit spreads earn the put skew premium",
        "entry": {"dte": 14, "dte_tol": 4},
        "strikes": {"by": "delta", "right": "PE", "delta": 0.25, "wing_delta": 0.10},
        "exits": {"take_profit_pct": 50, "stop_pct": 100}},
    "bear_call_spread": {
        "structure": "vertical", "side": "short",
        "hypothesis": "25-delta call credit spreads earn the call premium",
        "entry": {"dte": 14, "dte_tol": 4},
        "strikes": {"by": "delta", "right": "CE", "delta": 0.25, "wing_delta": 0.10},
        "exits": {"take_profit_pct": 50, "stop_pct": 100}},
    "call_calendar": {
        "structure": "calendar", "side": "long",
        "hypothesis": "near-dated ATM calls decay faster than the next month's, so a long "
                      "calendar earns the term-structure roll",
        "entry": {"dte": 7, "dte_tol": 3}, "strikes": {"by": "atm", "right": "CE", "far_dte": 35},
        "exits": {"take_profit_pct": 25, "stop_pct": 50}},
}


class NoHypothesis(ValueError):
    pass


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k not in base:
            raise ValueError(f"unknown field {k!r}; known: {', '.join(base)}")
        if isinstance(base[k], dict):
            if not isinstance(v, dict):
                raise ValueError(f"{k} must be an object")
            for kk in v:
                if kk not in base[k]:
                    raise ValueError(f"unknown field {k}.{kk}; known: {', '.join(base[k])}")
            out[k].update(v)
        else:
            out[k] = v
    return out


def _pct(v, name, lo=0.0, hi=10_000.0):
    if v is None:
        return None
    v = float(v)
    if not lo < v <= hi:
        raise ValueError(f"{name} must be in ({lo:g}, {hi:g}]")
    return v


def normalise(spec: dict) -> dict:
    """Defaults filled in, every value checked; raises ValueError on anything it cannot run,
    including a strike rule the structure would not use (the run would test another rule than
    the one its record names)."""
    given = spec.get("strikes") if isinstance(spec, dict) else None
    given_by = given.get("by") if isinstance(given, dict) else None
    s = _merge(DEFAULTS, spec)
    if s["structure"] not in STRUCTURES:
        raise ValueError(f"structure must be one of {STRUCTURES}")
    if s["side"] not in SIDES:
        raise ValueError("side must be short or long")
    if not str(s["hypothesis"]).strip():
        raise NoHypothesis("state the hypothesis: what should this structure earn, and why")
    e, k, x = s["entry"], s["strikes"], s["exits"]
    e["dte"], e["dte_tol"] = int(e["dte"]), int(e["dte_tol"])
    if not (0 <= e["dte"] <= 400 and 0 <= e["dte_tol"] <= 60):
        raise ValueError("entry.dte must be 0..400 and entry.dte_tol 0..60")
    if e["weekday"] is not None and int(e["weekday"]) not in range(7):
        raise ValueError("entry.weekday is 0 (Monday) .. 6, or null")
    if e["weekday"] is not None:
        e["weekday"] = int(e["weekday"])
    if k["by"] not in STRIKE_BY:
        raise ValueError(f"strikes.by must be one of {STRIKE_BY}")
    st = s["structure"].replace("_", " ")
    if s["structure"] in AT_THE_MONEY:
        if k["by"] != "atm":
            raise ValueError(f"a {st} is struck at the money; strikes.by must be 'atm'")
    elif given_by is None:
        k["by"] = "delta"
    elif k["by"] == "atm":
        raise ValueError(f"a {st} picks its short strikes by delta or by points from the forward; "
                         "strikes.by 'atm' is not a rule it can run")
    if k["right"] not in ("CE", "PE"):
        raise ValueError("strikes.right must be CE or PE")
    for f in ("delta", "wing_delta", "delta_tol"):
        k[f] = float(k[f])
        if not 0 < k[f] < 1:
            raise ValueError(f"strikes.{f} must be in (0, 1)")
    k["points"] = float(k["points"])
    k["wing_points"] = None if k["wing_points"] is None else float(k["wing_points"])
    k["far_dte"] = int(k["far_dte"])
    if s["structure"] == "iron_condor" or s["structure"] == "vertical":
        if k["wing_points"] is None and not k["wing_delta"] < k["delta"]:
            raise ValueError("strikes.wing_delta must be below strikes.delta (wings further out)")
        if k["wing_points"] is not None and not k["wing_points"] > 0:
            raise ValueError("strikes.wing_points must be positive")
    if s["structure"] == "calendar" and not k["far_dte"] > e["dte"]:
        raise ValueError("strikes.far_dte must be beyond entry.dte")
    x["take_profit_pct"] = _pct(x["take_profit_pct"], "exits.take_profit_pct")
    x["stop_pct"] = _pct(x["stop_pct"], "exits.stop_pct")
    if x["exit_dte"] is not None:
        x["exit_dte"] = int(x["exit_dte"])
        if not 0 <= x["exit_dte"] < max(e["dte"] + e["dte_tol"], 1):
            raise ValueError("exits.exit_dte must be below the entry DTE")
    s["capital"]["assumed_margin_pct"] = _pct(s["capital"]["assumed_margin_pct"],
                                              "capital.assumed_margin_pct", 0.0, 100.0)
    sp = s["spread"]
    sp["measure"] = bool(sp["measure"])
    sp["min_points"] = float(sp["min_points"])
    return s


def sha(spec: dict) -> str:
    raw = json.dumps(spec, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get(name: str, override: dict | None = None) -> dict:
    if name not in BUILTIN:
        raise KeyError(name)
    base = copy.deepcopy(BUILTIN[name])
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            base[k].update(v)
        else:
            base[k] = v
    return normalise(base)


def describe(spec: dict) -> str:
    k, e, x = spec["strikes"], spec["entry"], spec["exits"]
    how = {"atm": "at the money", "delta": f"{k['delta']:g} delta",
           "points": f"{k['points']:g} points from the forward"}[k["by"]]
    parts = [f"{spec['side']} {spec['structure'].replace('_', ' ')}", how,
             f"entered {e['dte']}±{e['dte_tol']} days to expiry"]
    if e["weekday"] is not None:
        parts.append("on " + ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[e["weekday"]])
    if x["take_profit_pct"]:
        parts.append(f"take {x['take_profit_pct']:g}% of premium")
    if x["stop_pct"]:
        parts.append(f"stop at {x['stop_pct']:g}% of premium")
    parts.append(f"out at {x['exit_dte']} DTE" if x["exit_dte"] is not None else "else to expiry")
    return ", ".join(parts)


def catalogue() -> list[dict]:
    return [{"name": n, "spec": get(n), "describe": describe(get(n))} for n in BUILTIN]


def set_path(spec: dict, path: str, value) -> dict:
    """A copy with one dotted field changed, for a parameter grid: 'exits.take_profit_pct'."""
    out = copy.deepcopy(spec)
    head, _, tail = path.partition(".")
    if head not in out or (tail and (not isinstance(out[head], dict) or tail not in out[head])):
        raise ValueError(f"grid axis {path!r} is not a model field")
    if tail:
        out[head][tail] = value
    else:
        out[head] = value
    return normalise(out)
