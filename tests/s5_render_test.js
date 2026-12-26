/* Stage-5 views: the SHIPPED pure builders cut out of app.js (S5_LIFT_START..END), run on
   API-shaped inputs: the vol mesh is clipped to each expiry's quoted k range, rejection
   reasons read in the approved order, forward rows show the next look; the newest stored run is
   picked, a stored minute run reads today's trial count, --bars takes only offered bars. */
const fs = require("fs");
const path = require("path");

const src = fs.readFileSync(path.join(__dirname, "..", "src/shunkan/server/static/app.js"), "utf8");
const fails = [];
const check = (ok, m, o) => { if (!ok) fails.push(o === undefined ? m : `${m}: ${JSON.stringify(o).slice(0, 300)}`); };
const cut = (a, b) => {
  const i = src.indexOf(a), j = src.indexOf(b, i + 1);
  if (i < 0 || j < 0) { console.error(`FAIL: markers missing: ${a} / ${b}`); process.exit(1); }
  return src.slice(i, j);
};
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = { i: (v) => (v === null || v === undefined ? "—" : Math.round(v).toLocaleString("en-IN")) };
const clean = (html, what) => check(!/NaN|undefined|\bnull\b|\[object|Infinity/.test(html), `${what} leaks a raw value`,
  html.match(/.{0,50}(NaN|undefined|null|\[object|Infinity).{0,50}/));

const S5 = new Function("esc", "fmt", "LAB_GLYPH", `${cut("\nconst S5_LIFT_START = true;", "\nconst S5_LIFT_END = true;")}
  return { s5Surface, s5Why, s5FwdListHtml, s5StratParts, s5FigsHtml, s5Figs, s5Latest, s5Rejudge, s5WhyNow, s5BarsOk, s5BarsOf };`)(esc, fmt, { INR: "₹", USD: "$" });

const ks = Array.from({ length: 29 }, (_, i) => -0.15 + (0.3 * i) / 28);
const row = (lvl) => ks.map((k) => lvl + 0.5 * k * k);
const ex = (expiry, dte, t, kmin, kmax, fit = true) => ({ expiry, dte, t, forward: 100, points: 10, k_min: kmin, k_max: kmax,
  ...(fit ? { fit: { quality: "tight", n_used: 9, rmse_vol_pts: 0.2, beta: 0.5 } } : { why: "too thin" }) });
const S = {
  date: "2026-11-25", history: "stored", points: [],
  expiries: [ex("A", 6, 0.016, -0.2, 0.09), ex("B", 34, 0.09, -0.05, 0.04), ex("C", 216, 0.59, -0.4, 0.2), ex("D", 900, 2.4, -0.3, 0.1, false)],
  grid: { k: ks, by_expiry: { k: ks, expiry: ["A", "B", "C"], dte: [6, 34, 216], k_min: [-0.2, -0.05, -0.4], k_max: [0.09, 0.04, 0.2],
                              iv: [row(0.2), row(0.18), row(0.17)] } },
};
const sv = S5.s5Surface(S);
check(sv.zs.join() === "6,34", "the mesh keeps expiries within 100 days", sv.zs);
check(sv.refused.length === 1 && sv.beyond === 1, "refused and beyond-100-day expiries are counted", [sv.refused.length, sv.beyond]);
const [a, b] = sv.mesh;
check(a.length === 29 && b.length === 29, "29-point rows", [a.length, b.length]);
ks.forEach((k, i) => {
  check((a[i] !== null) === (k <= 0.09 + 1e-9), `front row clipped at k_max (k=${k.toFixed(4)})`, a[i]);
  check((b[i] !== null) === (k >= -0.05 - 1e-9 && k <= 0.04 + 1e-9), `second row clipped to [k_min, k_max] (k=${k.toFixed(4)})`, b[i]);
});
check(Math.abs(a[14] - 20) < 1e-9, "IV in vol points at the money", a[14]);

const old = { ...S, expiries: S.expiries.map(({ k_min, k_max, ...e }) => e),
  grid: { k: ks, by_expiry: { k: ks, dte: [6, 34, 216], iv: [row(0.2), row(0.18), row(0.17)] } },
  points: [{ expiry: "A", k: -0.02, iv: 0.2 }, { expiry: "A", k: 0.02, iv: 0.2 }, { expiry: "B", k: -0.1, iv: 0.2 }, { expiry: "B", k: 0.1, iv: 0.2 }] };
const so = S5.s5Surface(old);
check(so.mesh[0].filter((v) => v !== null).length === 3, "older responses clip to the quoted points", so.mesh[0]);

const r = { trials: { n: 683 }, label: "NIFTY", dsr: 0.004 };
const w = S5.s5Why("timing is not distinguishable from random placement (p=0.608); and Sharpe does not survive 683 trials (DSR=0.004)", r, true);
check(/^the Sharpe is nowhere near what the best of 683 NIFTY trials scores by luck/.test(w), "deflation reads first, in the approved words", w);
check(/calendar rule fails the random-entry timing test by design$/.test(w), "a calendar rule's timing failure is named as by design", w);
const w2 = S5.s5Why("timing is not distinguishable from random placement (p=0.608)", r, false);
check(/^timing is not distinguishable/.test(w2), "a signal rule's timing failure is a finding", w2);

const runs = [
  { id: "f1", model: "orb_nifty", symbol: "NIFTY", instrument: "NSE:NIFTY", bars: "1m", sessions: 64, next_look: 120, alarm: true,
    verdict: "decay: below the band", pnl: -1200, pnl_pct: -0.012, currency: "INR", promoted_at: "2026-05-04T09:15:00", status: "active" },
  { id: "f2", model: "01_trend_calm", symbol: "AAPL", instrument: "US:AAPL", bars: "1d", sessions: 130, next_look: null, alarm: false,
    verdict: "inside", pnl: 50, pnl_pct: 0.0005, currency: "USD", promoted_at: "2026-05-04", status: "halted: risk governor tripped (loss: day)" },
];
const fl = S5.s5FwdListHtml(runs, "f1");
clean(fl, "forward list");
check(/64 <span class="faint">\/ 120<\/span>/.test(fl), "sessions / next look", fl);
check(/all looks done/.test(fl), "every look written reads as done", fl);
check(/BELOW BAND/.test(fl) && /INSIDE BAND/.test(fl), "band verdict tags", fl);
check(/HALTED/.test(fl), "a halted run is tagged", fl);
check(/−₹1,200/.test(fl) && /\+\$50/.test(fl), "money in each run's own currency", fl);

const trades = Array.from({ length: 4 }, (_, i) => ({ exit: `2025-0${i + 1}-10`, pnl_close: 10 * (i - 1), pnl_spread: 10 * (i - 1) - 2,
  capital_basis: "assumed: 15% of the underlying notional per lot (no historical margin model in this app)" }));
const run = { gate: "FAIL", verdict: "rejected: timing is not distinguishable from random placement (p=0.6); and Sharpe does not survive 3 trials (DSR=0.2) [3 configurations run]",
  trials: { n: 3 }, label: "NIFTY", dsr: 0.2, p_timing: 0.6, timing_significant: false, test_sharpe: 0.4, timing: { method: "random entry" },
  spec: { entry: { dte: 4, dte_tol: 2, weekday: null } }, build: { trades: 2, close: { pnl: 5 }, spread: { pnl: 1 } },
  test: { trades: 2, close: { pnl: 25, max_drawdown: -10 }, spread: { pnl: 20 } }, fills: { used: { "assumed spread": 8 }, basis: ["close"] },
  per_year: [{ return: 0.1 }, { return: 0.3 }], trades, data: { first: "2019-01-01", last: "2026-11-25", sessions: 10 }, split: "2023-01-01" };
const p = S5.s5StratParts(run, "INR");
clean(p.verdict + p.kl, "strategy card");
check(/ON 15% OF NOTIONAL · ASSUMED BASIS/.test(p.kl), "return on capital names its assumed basis", p.kl);
check(/CALENDAR RULE · FAILS BY DESIGN/.test(p.kl), "timing row labels the calendar rule", p.kl);
check(/after an assumed spread/.test(p.verdict) && !/\[3 configurations/.test(p.verdict), "verdict words", p.verdict);
check(p.spreadWord === "ASSUMED SPREAD" && p.trades === 4 && p.curve.length === 4, "curve and spread label", [p.spreadWord, p.trades, p.curve.length]);

const waiting = S5.s5FigsHtml(S5.s5Figs(null), "", true);
check((waiting.match(/reading a year of history/g) || []).length === 4, "figures wait quietly for the history", waiting);

const w1 = S5.s5Why("Sharpe does not survive 1 trial (DSR=0.801)", { trials: { n: 1 }, label: "NIFTY", dsr: 0.801 }, true);
check(!/nowhere near|below what/.test(w1) && /beats what the best of 1 NIFTY trial scores by luck, but the deflated Sharpe 0\.80 is under the 0\.95 bar/.test(w1),
  "a Sharpe above the luck bar is not called nowhere near it", w1);
const w3 = S5.s5Why("Sharpe does not survive 4 trials (DSR=0.300)", { trials: { n: 4 }, label: "NIFTY", dsr: 0.3 }, false);
check(/^the Sharpe is below what the best of 4 NIFTY trials scores by luck \(DSR 0\.30\)$/.test(w3), "a Sharpe under the luck bar but not far under it", w3);

const ol = [{ id: "a", ts: "2026-11-28T17:09:36", model: "short_straddle_weekly", instrument: "NSE:NIFTY" },
  { id: "b", ts: "2026-11-28T17:12:00", model: "short_strangle_weekly", instrument: "NSE:NIFTY" },
  { id: "c", ts: "2026-11-28T17:16:33", model: "short_straddle_weekly", instrument: "NSE:NIFTY" },
  { id: "d", ts: "2026-11-28T17:20:00", model: "short_straddle_weekly", instrument: "NSE:BANKNIFTY" }];
const pick = (rs) => (S5.s5Latest(rs, (x) => x.model === "short_straddle_weekly" && x.instrument === "NSE:NIFTY") || {}).id;
check(pick(ol) === "c", "the newest run of a model is shown, not the first one in the file", pick(ol));
check(pick([...ol, { id: "e", ts: "2026-11-28T17:16:33", model: "short_straddle_weekly", instrument: "NSE:NIFTY" }]) === "e", "a stamp tie goes to the later entry");
check(S5.s5Latest(ol, () => false) === null, "no match, no run");

const rec = { id: "h", verdict: "rejected: timing is not distinguishable from random placement (p=0.400); and Sharpe does not survive 3 trials (DSR=0.200) [3 configurations]",
  dsr: 0.2, passes: false, trials: { n: 3, source: "3 configurations" } };
const hit = { id: "h", dsr: 0.1, passes: false, trials: { n: 4, source: "4 configurations" }, trials_at_run: { n: 3 } };
const rj = S5.s5Rejudge(rec, hit);
check(rj.trials.n === 4 && rj.dsr === 0.1 && rj.at_run.trials.n === 3 && rj.at_run.dsr === 0.2, "a stored run reads today's count, keeps the at-run one", rj);
const wn = S5.s5WhyNow(rj);
check(/^timing is not distinguishable/.test(wn) && /under the 0\.95 bar at today's 4 trials \(0\.20 at 3 when run\)$/.test(wn) && !/survive 3 trials/.test(wn), "verdict words at today's count", wn);
const was = S5.s5Rejudge({ ...rec, verdict: "passes both: the timing fits better than chance AND the Sharpe survives the number of trials. Still in-sample.", dsr: 0.97, passes: true },
  { ...hit, dsr: 0.93, passes: false });
check(!rj.passes && !was.passes && was.at_run.passes, "a PASS at run that fails today is not a PASS", was);
check(/^the deflated Sharpe 0\.93 is under the 0\.95 bar at today's 4 trials \(0\.97 at 3 when run\)$/.test(S5.s5WhyNow(was)), "passed-at-run words", S5.s5WhyNow(was));
const only = S5.s5Rejudge(rec, { ...hit, dsr: null });
check(only.trials.n === 3 && only.at_run.only && S5.s5WhyNow(only) === rec.verdict.replace(/^rejected:\s*/, "").replace(/\s*\[[^\]]*\]$/, ""), "no returns to re-judge keeps the at-run figures", only);
check(S5.s5Rejudge(rec, { id: "h" }) === rec, "an older list row without trials leaves the record alone");

["7m", "2d", "1h", ""].forEach((b) => check(!S5.s5BarsOk(b, []), `--bars ${b} is refused`));
["1d", "1m", "5m", "15m", "30m"].forEach((b) => check(S5.s5BarsOk(b, []), `--bars ${b} is taken`));
check(!S5.s5BarsOk("30m", ["1m", "5m"]) && S5.s5BarsOk("5m", ["1m", "5m"]), "the offered bar list rules when the API gave one");
check(S5.s5BarsOf("# hypothesis: x\n# bars: 1m\nlong_when(close > 0)") === "1m" && S5.s5BarsOf("# bars: 1d\n") === null && S5.s5BarsOf("long_when(close > 0)") === null, "minute-bar header read");

const fw = (o) => S5.s5FwdListHtml([{ id: "g", model: "m", symbol: "NIFTY", instrument: "NSE:NIFTY", bars: "1d", sessions: 30, alarm: null,
  verdict: "no band verdict at 20 sessions: no closed forward trades yet", pnl: 0, pnl_pct: 0, currency: "INR", promoted_at: "2026-11-01", status: "active", looks: [20, 60, 120], ...o }], "");
check(/NO VERDICT/.test(fw({ next_look: 60 })) && !/BEFORE FIRST LOOK/.test(fw({ next_look: 60 })), "a look written without a band verdict is not 'before first look'", fw({ next_look: 60 }));
check(/NO VERDICT/.test(fw({ next_look: null })), "the last look written without a verdict");
check(/BEFORE FIRST LOOK/.test(fw({ sessions: 12, next_look: 20 })), "before the first look");

const pa = S5.s5StratParts({ ...run, gate: "PASS", dsr: 0.97, ts: "2026-11-28T17:16:33" }, "INR", true);
check(/DEFLATED SHARPE · 3 TRIALS AT RUN/.test(pa.kl) && /Passed the gate at the run\./.test(pa.verdict), "an option run's gate reads as judged at the run", [pa.kl.slice(0, 0), pa.verdict]);
check(!/AT RUN/.test(p.kl), "no at-run label unless asked");

if (fails.length) { console.error("FAIL\n" + fails.join("\n")); process.exit(1); }
console.log("ok");
