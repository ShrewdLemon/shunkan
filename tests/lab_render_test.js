/* Renders the SHIPPED Lab view builders out of app.js against a board the
   real API produced (path in argv[2]), plus an all-null row. */
const fs = require("fs");
const path = require("path");

const src = fs.readFileSync(path.join(__dirname, "..", "src/shunkan/server/static/app.js"), "utf8");
const start = src.indexOf("\nconst LAB_LIFT_START = true;");
const end = src.indexOf("\nconst LAB_LIFT_END = true;");
const fails = [];
const check = (ok, m, o) => { if (!ok) fails.push(o === undefined ? m : `${m}: ${JSON.stringify(o).slice(0, 300)}`); };
if (start < 0 || end < start) { console.error("FAIL: LAB lift markers missing"); process.exit(1); }

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = {
  i: (v) => v === null || v === undefined ? "—" : Math.round(v).toLocaleString("en-IN"),
  pct: (v, d = 2) => v === null || v === undefined ? "—" : `${v >= 0 ? "+" : ""}${(v * 100).toFixed(d)}%`,
};
const L = new Function("esc", "fmt", `${src.slice(start, end)}
  return { labModelsHtml, labLedgerHtml, labBoardHtml, labKvHtml, labStressHtml, labYearsHtml,
           labPipeHtml, labWhyHtml, labDataChip, labStatusText, labSynthetic, labRow, LAB_TIMING_TIP };`)(esc, fmt);

const resp = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const board = resp.board, rows = board.rows;
const models = [...new Set(rows.map((r) => r.model))].map((name) => ({ name }));
const sel = { model: rows[0].model, sym: rows[0].symbol };
const clean = (html, what) => check(!/NaN|undefined|\bnull\b|\[object/.test(html), `${what} leaks a raw value`, html.match(/.{0,40}(NaN|undefined|null|\[object).{0,40}/));

check(rows.length >= 2 && rows.every((r) => !("equity" in r)), "board rows should come without curves");
const lb = L.labBoardHtml(board, sel);
const order = [...lb.matchAll(/data-m="([^"]+)" data-s="([^"]+)"/g)].map((m) => `${m[1]}|${m[2]}`);
check(JSON.stringify(order) === JSON.stringify(rows.map((r) => `${r.model}|${r.symbol}`)), "leaderboard order is not the API's DSR order", order);
const dsr = rows.map((r) => r.dsr).filter((d) => d !== null);
check(JSON.stringify(dsr) === JSON.stringify([...dsr].sort((a, b) => b - a)), "API rows not ranked by DSR", dsr);
check((lb.match(/<td/g) || []).length === rows.length * 8, "leaderboard needs 8 cells a row");
check(lb.includes('class="on"') || lb.includes('class="on" '), "selected row not marked");
check(lb.includes(`title="${L.LAB_TIMING_TIP}"`), "TIMING p cell lacks its tooltip");
check(lb.includes("at the run it was"), "DSR at run missing from the tooltip");
clean(lb, "leaderboard");

const view = src.slice(src.indexOf("async function renderLab(view)"), src.indexOf("\nfunction labChrome()"));
for (const h of ["MODEL", "INDEX", "DSR", "TEST SR", "BUILD SR", "HOLD SR", "${LAB_P}", "GATE", "RANKED BY DSR",
                 "TRIAL LEDGER", "PATH TO LIVE", "EQUITY", "BUILD ◂ ▸ TEST", "COST STRESS"]) {
  check(view.includes(h), `view lacks ${h}`);
}
const labSrc = src.slice(src.indexOf("/* ---------- LAB:"), src.indexOf("\nconst RENDER = {"));
check(!/shuffle/i.test(labSrc), "the Lab still says shuffle");
check(L.LAB_TIMING_TIP.includes("random placement") && L.LAB_TIMING_TIP.includes("cannot see how many models"), "timing tooltip");

const r = rows[0];
const kv = L.labKvHtml(r);
for (const k of ["SHARPE 95% CI", "TIME UNDER WATER", "TOP-5 SHARE", "TIMING", "DSR", "TEST CAGR"]) check(kv.includes(k), `KV lacks ${k}`);
check((kv.match(/<label>/g) || []).length === 12, "KV strip should have 12 cells");
clean(kv, "kv");

const led = L.labLedgerHtml(board, sel);
check(/\d+<\/b> trials \(N_eff ≈ \d/.test(led), "ledger lacks N trials (N_eff ≈ x)");
check(led.includes("BEST OF N vs NOISE") && led.includes("measured") && led.includes("used"), "ledger lacks best-of-N or spreads");
check((led.match(/class="gz"/g) || []).length === 3, "ledger needs three gauges");
check(/gz-l (green|amber|red)/.test(led), "gauge band colour missing");
clean(led, "ledger");

const st = L.labStressHtml(r);
for (const k of ["×0", "×1", "×2", "×3", "CAGR", "SR", "BREAK-EVEN"]) check(st.includes(k), `stress lacks ${k}`);
const yrs = L.labYearsHtml(r);
check(r.per_year.every((y) => yrs.includes(`<th>${y.year}</th>`)) && yrs.includes("HOLD"), "per-year table");
clean(st + yrs, "stress/years");

const synth = L.labSynthetic(resp);
check(synth === true, "offline board must read as synthetic");
check(L.labWhyHtml(r, r.symbol, synth).includes("Synthetic prices"), "verdict must say synthetic");
check(L.labWhyHtml({ ...r, passes: true }, r.symbol, true).indexOf("paper trading tomorrow") < 0, "a synthetic pass must not read as tradable");
check(L.labStatusText(board, synth).includes("SYNTHETIC"), "status bar must say synthetic");
check(L.labStatusText(board, false).includes("RUNS COUNTED"), "status bar credits");
check(L.labDataChip(board).includes("DAYS"), "data chip");
check(L.labPipeHtml(r).includes("timing p") && L.labPipeHtml(r).includes("4 LIVE"), "path to live");
clean(L.labModelsHtml(models, board, sel), "models");

const hollow = { id: "x", model: "m", symbol: "NIFTY", test: {}, hold: {}, trials: {}, sharpe_ci: [null, null],
  time_under_water: {}, top_trades: { share_top: null }, per_year: [{ year: 2020, model: null, hold: null }],
  cost_stress: [{ mult: 0, bps_side: null, cagr: null, sharpe: null }], breakeven_bps: null,
  dsr: null, p_timing: null, test_sharpe: null, hold_sharpe: null, build_sharpe: null, turnover: null };
const hb = { rows: [hollow], symbols: { NIFTY: { trials: {}, best_of_n: null, best_of_n_note: null } }, gauges: {} };
for (const [what, html] of [["kv", L.labKvHtml(hollow)], ["stress", L.labStressHtml(hollow)], ["years", L.labYearsHtml(hollow)],
  ["board", L.labBoardHtml(hb, sel)], ["ledger", L.labLedgerHtml(hb, sel)], ["why", L.labWhyHtml(hollow, "NIFTY", false)],
  ["pipe", L.labPipeHtml(hollow)], ["empty board", L.labBoardHtml({ rows: [] }, sel)], ["no row", L.labWhyHtml(null, "NIFTY", false)]]) {
  clean(html, `hollow ${what}`);
}
check(L.labKvHtml(hollow).includes("—"), "missing values render a dash");

console.log(fails.length ? fails.join("\n") : "ok");
process.exit(fails.length ? 1 : 0);
