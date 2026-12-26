"""`shunkan lab options ...`: the options lab's HTTP routes, from the shell."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def load_spec(path) -> dict:
    """A spec file is UTF-8 whatever the locale: its name and hypothesis are free text."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def register(sub) -> None:
    lab = sub.choices.get("lab") or sub.add_parser("lab", help="The model Lab (options lab: `lab options`)")
    lsub = next((a for a in lab._actions if isinstance(a, argparse._SubParsersAction)), None) \
        or lab.add_subparsers(dest="lab_command")
    p = lsub.add_parser("options", help="Option surfaces, scenarios and strategy tests")
    o = p.add_subparsers(dest="options_command", required=True)

    o.add_parser("models", help="Built-in option strategy models")

    s = o.add_parser("surface", help="IV surface: points, SABR fit per expiry, grid")
    s.add_argument("symbol")
    s.add_argument("--date", default=None)
    s.add_argument("--json", action="store_true")

    h = o.add_parser("history", help="ATM IV, risk reversal, butterfly, term slope by day")
    h.add_argument("symbol")
    h.add_argument("--start", default=None)
    h.add_argument("--end", default=None)
    h.add_argument("--json", action="store_true")

    c = o.add_parser("scenario", help="P&L grid over spot x IV x days forward")
    c.add_argument("--leg", action="append", required=True,
                   help="RIGHT:STRIKE:QTY:EXPIRY[:IV] e.g. CE:25000:-1:2026-12-22:0.12 (IV a fraction; "
                        "required with --forward, read from the store with --symbol and --date)")
    c.add_argument("--symbol", default=None)
    c.add_argument("--date", default=None, help="read forward and IVs from this stored session")
    c.add_argument("--forward", type=float, default=None)
    c.add_argument("--multiplier", type=float, default=1.0)
    c.add_argument("--json", action="store_true")

    r = o.add_parser("run", help="Test a strategy model through the Lab's gate")
    r.add_argument("symbol")
    r.add_argument("model", nargs="?", default=None)
    r.add_argument("--spec", default=None, help="JSON file with a model spec")
    r.add_argument("--split", default=None)
    r.add_argument("--grid", action="append", default=[], help="PATH=V1,V2 e.g. exits.stop_pct=50,100")
    r.add_argument("--json", action="store_true")

    o.add_parser("runs", help="Option runs kept so far")


def _lab():
    from shunkan.backtest.trials import TrialLedger
    from shunkan.config import APP_DIR
    from shunkan.data.provider import is_offline
    from shunkan.lab.options.runner import OptionsLab

    if is_offline():
        import tempfile

        return OptionsLab(Path(tempfile.mkdtemp(prefix="shunkan-options-lab-")), TrialLedger(None))
    return OptionsLab(APP_DIR / "lab" / "options", TrialLedger(APP_DIR / "trials.json"))


def _num(v: str):
    try:
        f = float(v)
        return int(f) if f.is_integer() and "." not in v else f
    except ValueError:
        return None if v.lower() in ("none", "null") else v


def _legs(tokens):
    out = []
    for t in tokens:
        p = t.split(":")
        if len(p) not in (4, 5):
            raise ValueError(f"leg {t!r}: RIGHT:STRIKE:QTY:EXPIRY[:IV]")
        leg = {"right": p[0].upper(), "strike": float(p[1]), "qty": int(p[2]), "expiry": p[3]}
        if len(p) == 5:
            leg["iv"] = float(p[4])
        out.append(leg)
    return out


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def run(args) -> int:
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    from shunkan.lab.options import data, models, scenario, surface
    from shunkan.lab.options.runner import DEFAULT_SPLIT, clean
    from shunkan.markets import resolve

    con = Console()
    cmd = args.options_command
    if cmd == "models":
        t = Table(title="Option models")
        t.add_column("name")
        t.add_column("rule")
        for m in models.catalogue():
            t.add_row(m["name"], m["describe"])
        con.print(t)
        return 0
    if cmd == "surface":
        inst = resolve(args.symbol)
        res = (surface.for_day(data.fo_symbol(inst), args.date) if data.market_of(inst) == "india"
               else surface.live(inst.yahoo or inst.code))
        if args.json:
            _print(clean(res))
            return 0
        t = Table(title=f"{res['symbol']} {res['date']} · {res['source']}")
        for c in ("expiry", "DTE", "points", "forward", "ATM IV", "rho", "nu", "RMSE vol pts", "fit"):
            t.add_column(c)
        for e in res["expiries"]:
            f = e.get("fit")
            atm = surface._model_iv(e, [0.0])[0] if f else None
            t.add_row(e["expiry"], str(e["dte"]), str(e["points"]), f"{e['forward']:,.2f}",
                      f"{atm:.1%}" if atm else "—", f"{f['rho']:+.2f}" if f else "—",
                      f"{f['nu']:.2f}" if f else "—", f"{f['rmse_vol_pts']:.2f}" if f else "—",
                      f["quality"] if f else e.get("why", "—"))
        con.print(t)
        return 0
    if cmd == "history":
        inst = resolve(args.symbol)
        res = surface.history(data.fo_symbol(inst), args.start, args.end)
        if args.json:
            _print(clean(res))
            return 0
        t = Table(title=f"{res['symbol']} surface history · {res['first']}..{res['last']}")
        for c in ("date", "ATM 30d", "ATM 60d", "RR25", "BF25", "60-30"):
            t.add_column(c)
        for i in range(max(0, len(res["dates"]) - 20), len(res["dates"])):
            row = [res[k][i] for k in ("atm_iv_30d", "atm_iv_60d", "rr25_30d", "bf25_30d", "term_slope_30_60")]
            t.add_row(res["dates"][i], *[f"{v:.2%}" if v is not None else "—" for v in row])
        con.print(t)
        return 0
    if cmd == "scenario":
        legs = _legs(args.leg)
        if args.symbol and args.date and args.forward is None:
            res = scenario.from_store(data.fo_symbol(resolve(args.symbol)), args.date, legs,
                                      multiplier=args.multiplier)
        elif args.forward is not None:
            res = scenario.grid(legs, args.forward, args.multiplier)
        else:
            raise ValueError("give --forward, or --symbol and --date")
        if args.json:
            _print(clean(res))
            return 0
        m0 = res["matrices"][0]
        t = Table(title=f"P&L today, mark {res['mark']:,.2f} · rows IV pts, cols spot %")
        t.add_column("IV \\ spot")
        for s in res["spot_pct"]:
            t.add_column(f"{s:+g}%")
        for v, row in zip(res["iv_pts"], m0["pnl"]):
            t.add_row(f"{v:+g}", *[f"{x:,.0f}" for x in row])
        con.print(t)
        con.print("greeks at centre: " + ", ".join(f"{k} {v:,.4g}" for k, v in res["greeks_at_centre"].items()))
        return 0
    lab = _lab()
    if cmd == "runs":
        _print(lab.runs())
        return 0
    spec = load_spec(args.spec) if args.spec else None
    grid = {}
    for g in args.grid:
        path, _, vals = g.partition("=")
        grid[path] = [_num(v) for v in vals.split(",") if v]
    res = lab.run(args.symbol, args.model, spec, args.split or DEFAULT_SPLIT, grid or None)
    if args.json:
        _print(res)
        return 0
    te = res["test"]
    con.print(f"[bold]{res['model']}[/bold] on {res['label']}: {res['describe']}")
    con.print(f"test from {res['split']}: {te['trades']} trades, Sharpe {res['test_sharpe'] or 0:.2f}, "
              f"P&L at close {te['close']['pnl']:,.0f} / with spread {te['spread']['pnl']:,.0f} "
              f"{res['currency']} per lot, charges {te['charges']:,.0f}")
    con.print(f"DSR {res['dsr'] if res['dsr'] is not None else '—'} at {res['trials']['n']} trials; "
              f"timing p {res['p_timing'] if res['p_timing'] is not None else '—'}")
    if res["pbo"].get("pbo") is not None:
        con.print(escape(res["pbo"]["verdict"]))
    con.print(("[green]PASS[/green] " if res["passes"] else "[red]FAIL[/red] ") + escape(res["verdict"]))
    for a in res["assumptions"]:
        con.print(f"[dim]assumed/missing: {escape(a)}[/dim]")
    con.print(f"[dim]run {res['id']}[/dim]")
    return 0
