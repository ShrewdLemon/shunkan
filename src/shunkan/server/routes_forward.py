"""Forward-run routes: promote a passing Lab run, list, show, advance.

`run-due` is what a user's own cron or launchd entry would call; the app
installs no scheduler. Nothing here can place an order (see lab/forward.py).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel


class PromoteRequest(BaseModel):
    run_id: str
    capital: float | None = None
    limits: dict | None = None


def build(get_lab, make=None) -> APIRouter:
    """`get_lab` returns the app's Lab; forward runs live beside its folder.
    `make(lab)` builds the Forward (tests give it their own price source)."""
    from shunkan.lab.forward import Forward, LedgerError, NotPromotable, UnknownForward
    from shunkan.lab.lab import NoHypothesis, UnknownModel, UnknownRun

    r = APIRouter()
    box: dict = {}

    def fwd() -> Forward:
        lab = get_lab()
        if box.get("lab") is not lab:
            box.update(lab=lab, fwd=(make or Forward)(lab))
        return box["fwd"]

    def call(fn, *a, **k):
        try:
            return fn(*a, **k)
        except (UnknownForward, UnknownRun, UnknownModel) as exc:
            raise HTTPException(404, str(exc)) from exc
        except (NotPromotable, NoHypothesis) as exc:
            raise HTTPException(422, str(exc)) from exc
        except LedgerError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @r.post("/api/forward/promote")
    def promote(req: PromoteRequest):
        return call(fwd().promote, req.run_id, req.capital, req.limits)

    @r.get("/api/forward")
    def runs():
        return {"runs": call(fwd().list)}

    @r.get("/api/forward/{fid}")
    def show(fid: str, tail: int = 50):
        return call(fwd().show, fid, max(0, min(int(tail), 5000)))

    @r.post("/api/forward/run-due")
    def run_due():
        return call(fwd().run_due)

    return r
