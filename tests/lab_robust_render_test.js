/* Renders the SHIPPED Lab robustness builders out of app.js against results the
   real API produced (path in argv[2]: {full, bare, board, models}). */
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
  return { labRbHtml, labMapPanel, labHeatSvg, labMapLim, labWfPanel, labMcPanel, labMcSvg, labDdSvg,
           labRePanel, labReSvg, labJtPanel, labJtSvg, labPboPanel, labPboSvg, labCxPanel, labFunnelHtml,
           labRbVerdictHtml, labRbMeta, labRbLedgerHtml, labLedgerHtml, labRbPlan, labRbEmptyHtml,
           labStale, LAB_RB_TIPS, LAB_RB_STALE, labModelsHtml };`)(esc, fmt);

const fx = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const e = fx.full.robustness, bare = fx.bare.robustness, board = fx.board.board, models = fx.models.models;
const clean = (html, what) => check(!/NaN|undefined|\bnull\b(?! Sharpe)|\[object|Infinity/.test(html), `${what} leaks a raw value`,
  html.match(/.{0,50}(NaN|undefined|null|\[object|Infinity).{0,50}/));
const count = (s, re) => (s.match(re) || []).length;

check(fx.full.synthetic === true, "offline robustness must say synthetic");
const g = e.grid, cells = g.xs.length * g.ys.length;
check(g.cells === cells, "grid cells", g.cells);

const page = L.labRbHtml(e, { dim: "2d", synthetic: true, note: fx.full.data_note });
clean(page, "robustness page");
for (const k of ["PARAMETER MAP", "WALK-FORWARD", "MONTE CARLO · TRADES", "RANDOM ENTRY", "JITTER", "PBO", "CROSS-CHECK · BANK",
                 "AS WRITTEN", "BUILD PEAK", `${cells} CELLS · ALL COUNTED`, 'id="lab-hm-b"', 'id="lab-hm-t"',
                 'id="lab-wfc"', "BUY &amp; HOLD", "OOS 3Y/12M STITCHED", 'id="lab-mc-c"', 'id="lab-re-c"',
                 'id="lab-jt-c"', 'id="lab-pbo-c"', "NEEDS &lt; 0.30", "its own gate there", "SYNTHETIC PRICES",
                 'data-d="3d"', "IN ╲ OUT", "anchored 3y/12m"]) {
  check(page.includes(k), `robustness page lacks ${k}`);
}
check(!page.includes("STALE"), "fresh result must not say STALE");
check(count(page, /class="mk (ok|no|na)"/g) === 6, "six panels carry a funnel mark", count(page, /class="mk (ok|no|na)"/g));
check(count(page, /<td class="cell/g) === 6, "walk-forward cluster has 6 cells");
check(/<td class="cell def"/.test(page), "default walk-forward pair is framed");

const lim = L.labMapLim(g);
for (const [which, M] of [["build", g.build_sharpe], ["test", g.test_sharpe]]) {
  const svg = L.labHeatSvg(420, 200, M, which, g, lim);
  clean(svg, `${which} heat map`);
  check(count(svg, /<rect class="c"/g) === cells, `${which} map draws every cell`, count(svg, /<rect class="c"/g));
  check(svg.includes('stroke="#ffa62b"') && svg.includes('stroke="#5fa8dc"'), `${which} map marks AS WRITTEN and BUILD PEAK`);
  check(svg.includes(`build SR ${g.build_sharpe[g.peak.i][g.peak.j].toFixed(2)}`), `${which} map cell tooltip`);
}
check(L.labHeatSvg(420, 200, g.test_sharpe, "test", g, lim).includes('stroke-dasharray="3 2"'), "test map dashes the build peak");

const m3 = L.labMapPanel(e, "3d", true);
check(m3.includes('id="lab-v3h"') && m3.includes("+ TEST SURFACE") && m3.includes("TEST (WIREFRAME)") && m3.includes("ZERO PLANE"), "3D map panel");

const mc = L.labMcSvg(e.trade_mc, 300, 120);
clean(mc, "monte carlo");
check(mc.includes(`class="actual"`) && mc.includes("— ACTUAL"), "monte carlo draws the actual path");
check(mc.includes(`${e.trade_mc.n_trades} TRADES`), "monte carlo x runs to the real trade count");
check(e.trade_mc.actual_equity.length === e.trade_mc.n_trades + 1, "API carries the actual path");
clean(L.labDdSvg(e.trade_mc, 300), "drawdown strip");
const wf = e.walk_forward.rolling.default;
check(wf.hold_equity.length === wf.equity.length && wf.hold_equity.every((p, i) => p[0] === wf.equity[i][0]),
  "walk-forward hold curve on the stitched dates");
for (const [what, svg] of [["random entry", L.labReSvg(e.random_entry, 300, 120)], ["jitter", L.labJtSvg(e, 300, 90)],
  ["pbo", L.labPboSvg(e.pbo, 200, 90)]]) {
  clean(svg, what);
  check(svg.startsWith("<svg"), `${what} draws`);
}
check(L.labJtSvg(e, 300, 90).includes("AS WRITTEN"), "jitter marks the as-written test Sharpe");
check(L.labPboSvg(e.pbo, 200, 90).includes("OVERFIT"), "pbo histogram");

const pbStep = e.funnel.find((f) => f.step === "PBO < 0.3");
check(pbStep && pbStep.passed === (e.pbo.pbo < 0.3), "PBO step passes only below 0.3", pbStep);
check(L.LAB_RB_TIPS.pbo(e).includes("0.30") && /Lab's own rule/.test(L.LAB_RB_TIPS.pbo(e)), "PBO tooltip states the Lab's rule");
const cx = e.funnel[e.funnel.length - 1];
check(cx.step === `positive test Sharpe on the cross-check (${e.cross.symbol})` && cx.detail.includes("gate there"), "cross-check step", cx);

const fn = L.labFunnelHtml(e, false, { model: e.model, sym: e.symbol });
clean(fn.meta + fn.body, "funnel");
check(count(fn.body, /class="fr /g) === 10, "funnel has 10 rows");
check(fn.meta.includes(`${e.survived}</b> OF 10`), "funnel meta");
check(e.survived === 10 ? !fn.body.includes("STOPS HERE") : count(fn.body, /STOPS HERE/g) === 1, "funnel stop tag");
const stopAt = e.funnel.findIndex((f) => !f.survives);
if (stopAt >= 0) check(fn.body.split('class="fr ')[stopAt + 1].startsWith("stop"), "STOPS HERE sits on the step the verdict names");

const led = L.labLedgerHtml(board, { model: e.model, sym: e.symbol }, models, e);
const ta = e.trials_added[e.symbol];
check(led.includes(`+<b>${ta.after - ta.before}</b> trials from this robustness run`), "ledger +N line", led.slice(0, 400));
check(led.includes(`judged against <b>${board.symbols[e.symbol].trials.n}</b>`), "ledger shows today's N");
check(led.includes("map") && led.includes("walk-forward") && led.includes("jitter"), "ledger split by source");
clean(led, "ledger");
check(!L.labLedgerHtml(board, { model: e.model, sym: e.symbol }, models, null).includes("lg-add"), "no line without a run");

const meta = L.labRbMeta(e, true, false);
check(meta.includes("SPLIT 2020-01-01") && meta.includes("SYNTHETIC") && meta.includes(e.code_sha256.slice(0, 8)), "tab meta", meta);
check(L.labRbVerdictHtml(e).includes("ROBUSTNESS VERDICT"), "verdict");

const m = models.find((x) => x.name === e.model);
check(L.labStale(m, e) === false, "the saved code is the scored code");
const moved = { ...m, code_sha256: "f".repeat(64) };
check(L.labStale(moved, e) === true, "a changed model makes the result stale");
const sp = L.labRbHtml(e, { stale: true });
check(sp.includes(L.LAB_RB_STALE) && !/✓ PASS|✗ FAIL/.test(sp.replace(/data-tip="[^"]*"/g, "")), "stale page replaces the marks", sp.slice(0, 200));
const sf = L.labFunnelHtml(e, true, {});
check(sf.meta.includes("STALE") && sf.body.includes("fn-list stale"), "stale funnel");
check(L.labRbVerdictHtml(e, true).includes("STALE"), "stale verdict");
check(L.labRbMeta(e, false, true).includes("STALE"), "stale tab meta");

const plan = L.labRbPlan(m, "NIFTY", "BANKNIFTY");
check(plan.map === cells && plan.wf === 7 && plan.jit === 50 && plan.total === cells + 58, "ROBUST plan counts", plan);
check(plan.text.includes(`searches ${cells} settings`) && plan.text.includes("CONFIRM") && plan.text.includes("BANKNIFTY"), "plan text", plan.text);
const none = models.find((x) => x.name === bare.model);
const p0 = L.labRbPlan(none, "BANKNIFTY");
check(p0.total === 1 && p0.text.includes("searches nothing"), "plan for a model with no settings", p0);
check(L.labRbPlan({ settings: [{ name: "n", values: [1, 2, 3] }] }, "NIFTY").total === 51, "plan for one setting");

const bp = L.labRbHtml(bare, {});
clean(bp, "no-settings page");
check(bp.includes("NO MAP") && bp.includes("THE MODEL DECLARES NO SETTINGS") && bp.includes("# setting:"), "no-settings map");
check(count(bp, /<b>N\/A<\/b>/g) === 3, "walk-forward, jitter and PBO say N/A", count(bp, /<b>N\/A<\/b>/g));
check(bp.includes("CROSS-CHECK · NIFTY") && bp.includes('id="lab-mc-c"'), "no-settings page still has MC and cross-check");
const bl = L.labLedgerHtml(board, { model: bare.model, sym: bare.symbol }, models, bare);
check(bl.includes("trials from this robustness run"), "no-settings ledger line");

const emp = L.labRbEmptyHtml({ none: true }, { model: "01_trend_calm", sym: "NIFTY" });
check(emp.includes("No robustness run for trend calm on NIFTY") && emp.includes("data-robust"), "empty state carries ROBUST");
clean(emp + L.labRbEmptyHtml({ loading: true }, { model: "x", sym: "NIFTY" }) + L.labRbEmptyHtml(null, { model: null, sym: "NIFTY" }), "empty states");
clean(L.labFunnelHtml(null, false, { model: "x", sym: "NIFTY" }).body, "empty funnel");
check(L.labModelsHtml(models, board, { model: e.model, sym: e.symbol }).includes("sr cur"), "current index Sharpe marked");

const thin = { ...e, trade_mc: { ...e.trade_mc, equity: null, actual_equity: null, reason: "3 trades; needs at least 5" },
  random_entry: { ...e.random_entry, p: null, null_sharpes: [], reason: "no entries" } };
const tp = L.labMcPanel(thin) + L.labRePanel(thin);
check(tp.includes("3 trades; needs at least 5") && count(tp, /<b>N\/A<\/b>/g) === 2, "too few trades reads N/A");
clean(tp, "thin panels");

console.log(fails.length ? fails.join("\n") : "ok");
process.exit(fails.length ? 1 : 0);
