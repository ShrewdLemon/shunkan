"""HTTP routes of the intraday Lab. `router(get_lab)` is mounted by api.py
with the app's own Lab, so runs, models and the trial ledger are the Lab's."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from shunkan.data.provider import DataError
from shunkan.lab import intraday
from shunkan.lab.lab import NoHypothesis, ShortBuild, UnknownModel, clean


class IntradayRunRequest(BaseModel):
    model: str
    symbols: list[str]
    split: str | None = None
    costs: str = "market"
    cost_settings: dict | None = None
    bars: str | None = None


class IntradayRobustRequest(BaseModel):
    model: str
    symbol: str
    x: str | None = None
    y: str | None = None
    split: str | None = None
    costs: str = "market"
    cost_settings: dict | None = None
    bars: str | None = None


def _call(fn, *a, **k):
    try:
        return clean(fn(*a, **k))
    except NoHypothesis as exc:
        raise HTTPException(422, str(exc)) from exc
    except UnknownModel as exc:
        raise HTTPException(404, str(exc)) from exc
    except ShortBuild as exc:
        raise HTTPException(400, {"error": str(exc), "split_offer": exc.offer}) from exc
    except intraday.NoMinuteBars as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, DataError) as exc:
        raise HTTPException(400, str(exc)) from exc


def router(get_lab) -> APIRouter:
    r = APIRouter(prefix="/api/intraday", tags=["intraday"])

    @r.get("/examples")
    def examples():
        return {"examples": intraday.examples(), "bars": list(intraday.BARS)}

    @r.get("/session/{market}")
    def session(market: str, date: str):
        return _call(intraday.session, market.upper(), date)

    @r.get("/coverage/{symbol}")
    def coverage(symbol: str, bars: str = intraday.DEFAULT_BARS):
        return _call(intraday.coverage, get_lab(), symbol, bars)

    @r.post("/run")
    def run(req: IntradayRunRequest):
        if not 1 <= len(req.symbols) <= 4:
            raise HTTPException(400, "one to four symbols")
        lab = get_lab()
        return {"runs": [_call(intraday.run, lab, req.model, s, req.split, req.costs,
                               req.cost_settings, req.bars) for s in req.symbols]}

    @r.post("/robustness")
    def robustness(req: IntradayRobustRequest):
        return _call(intraday.robustness, get_lab(), req.model, req.symbol, req.x, req.y,
                     req.split, req.costs, req.cost_settings, req.bars)

    @r.get("/runs")
    def runs(symbol: str | None = None):
        return {"runs": _call(intraday.runs, get_lab(), symbol)}

    @r.get("/runs/{run_id}")
    def one(run_id: str):
        try:
            return clean(intraday.get(get_lab(), run_id))
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    return r
