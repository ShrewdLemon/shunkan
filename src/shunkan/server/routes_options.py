"""HTTP routes of the options lab: surfaces, surface history, scenarios, strategy runs.

Mounted by api.create_app beside the Lab. Offline, runs go to a throwaway folder and the trial
ledger is the app's in-memory one, as the equity Lab does; the stored option history is real
data either way and is read from the store.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pandas as pd
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from shunkan.data.provider import DataError
from shunkan.lab.options import data, models, scenario, surface
from shunkan.lab.options.runner import DEFAULT_SPLIT, OptionsLab, clean
from shunkan.markets import resolve


class ScenarioRequest(BaseModel):
    legs: list[dict] = Field(..., min_length=1, max_length=12)
    symbol: str | None = None
    date: str | None = None
    forward: float | None = None
    multiplier: float = 1.0
    rate: float = 0.0
    spot_pct: list[float] | None = None
    iv_pts: list[float] | None = None
    days: list[float] | None = None


class OptionRunRequest(BaseModel):
    symbol: str
    model: str | None = None
    spec: dict | None = None
    override: dict | None = None
    split: str = DEFAULT_SPLIT
    grid: dict[str, list] | None = None


def _root(root: Path | None) -> Path:
    if root is not None:
        return root
    import atexit
    import shutil
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="shunkan-options-lab-"))
    atexit.register(shutil.rmtree, tmp, True)
    return tmp


def _lots(sym: str, out: dict, market: str) -> tuple[int | None, str | None, dict]:
    """One lot for the surface only when every expiry shown carries it; `lots` per expiry."""
    day = pd.Timestamp(out["date"]).normalize()
    shown = {pd.Timestamp(e["expiry"]).normalize() for e in out.get("expiries", []) if e.get("expiry")}
    got = data.contract_lots(sym, [day.date()])
    lots = {str(e.date()): v for (d, e), v in sorted(got.items()) if d == day and (not shown or e in shown)}
    vals = set(lots.values())
    if len(vals) == 1:
        return vals.pop(), "bhavcopy contract lot", lots
    if vals:
        return None, ("contracts of this day carry different lots (" + ", ".join(map(str, sorted(vals)))
                      + "); per-expiry lots in `lots`"), lots
    lot, src = data.rule_lot(sym, day.date(), market)
    return lot, src, lots


def router(ledger, root: Path | None = None) -> APIRouter:
    r = APIRouter()
    box: list[OptionsLab] = []
    lock = threading.Lock()

    def lab() -> OptionsLab:
        if not box:
            box.append(OptionsLab(_root(root), ledger))
        return box[0]

    def call(fn, *a, **k):
        try:
            return clean(fn(*a, **k))
        except models.NoHypothesis as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, f"not found: {exc}") from exc
        except (ValueError, DataError) as exc:
            raise HTTPException(400, str(exc)) from exc

    def _surface(symbol: str, date: str | None, beta: float) -> dict:
        inst = resolve(symbol)
        m = data.market_of(inst)
        if m == "india":
            out = surface.for_day(data.fo_symbol(inst), date, beta=beta)
            try:
                lot, lot_src, lots = _lots(data.fo_symbol(inst), out, inst.market)
            except (ValueError, DataError, KeyError):
                lot, lot_src, lots = None, None, {}
            return {**out, "instrument": inst.id, "lot": lot, "lot_source": lot_src, "lots": lots}
        if m == "us":
            if date is not None:
                raise data.NoOptionData("US surfaces come from a live chain; no stored history")
            return {**surface.live(inst.yahoo or inst.code, beta=beta), "instrument": inst.id}
        raise data.NoOptionData(f"no option source for {inst.label()} ({inst.market})")

    def _history(symbol: str, start, end) -> dict:
        inst = resolve(symbol)
        m = data.market_of(inst)
        if m is None:
            raise data.NoOptionData(f"no option source for {inst.label()} ({inst.market})")
        if m != "india":
            raise data.NoOptionData(f"{inst.label()}: live chain, no stored history")
        return {**surface.history(data.fo_symbol(inst), start, end), "instrument": inst.id}

    @r.get("/api/options/models")
    def option_models():
        return call(lambda: {"models": models.catalogue(), "defaults": models.DEFAULTS,
                             "structures": models.STRUCTURES})

    @r.get("/api/options/surface/{symbol}/history")
    def option_surface_history(symbol: str, start: str | None = None, end: str | None = None):
        return call(_history, symbol, start, end)

    @r.get("/api/options/surface/{symbol}")
    def option_surface(symbol: str, date: str | None = None, beta: float = 0.5):
        return call(_surface, symbol, date, beta)

    @r.post("/api/options/scenario")
    def option_scenario(req: ScenarioRequest):
        kw = {"multiplier": req.multiplier, "rate": req.rate}
        for k in ("spot_pct", "iv_pts", "days"):
            if getattr(req, k) is not None:
                kw[k] = tuple(getattr(req, k))
        if req.symbol and req.date and req.forward is None:
            inst = resolve(req.symbol)
            return call(scenario.from_store, data.fo_symbol(inst), req.date, req.legs, **kw)
        if req.forward is None:
            raise HTTPException(400, "give forward, or symbol and date to read the stored chain")
        return call(scenario.grid, req.legs, req.forward, **kw)

    @r.post("/api/options/run")
    def option_run(req: OptionRunRequest):
        with lock:
            return call(lab().run, req.symbol, req.model, req.spec, req.split, req.grid, req.override)

    @r.get("/api/options/runs")
    def option_runs():
        return call(lambda: {"runs": lab().runs()})

    @r.get("/api/options/runs/{run_id}")
    def option_run_get(run_id: str):
        return call(lab().get, run_id)

    return r
