/* Stage-3 Lab view: renders the SHIPPED builders out of app.js against results
   the real API produced (path in argv[2]), and drives the shipped pane, channel,
   routing and command code against mocks. */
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
const fmt = {
  i: (v) => v === null || v === undefined ? "—" : Math.round(v).toLocaleString("en-IN"),
  pct: (v, d = 2) => v === null || v === undefined ? "—" : `${v >= 0 ? "+" : ""}${(v * 100).toFixed(d)}%`,
};
const clean = (html, what) => check(!/NaN|undefined|\bnull\b(?! Sharpe)|\[object|Infinity/.test(html), `${what} leaks a raw value`,
  html.match(/.{0,50}(NaN|undefined|null|\[object|Infinity).{0,50}/));
const count = (s, re) => (s.match(re) || []).length;

const L = new Function("esc", "fmt", `${cut("\nconst LAB_LIFT_START = true;", "\nconst LAB_LIFT_END = true;")}
  return { labBadge, labResolved, labPinsHtml, labCostShort, labAuditChip, labAuditHtml, labBoardHtml, labBoardRows,
           labKvCaption, labTradableHtml, labRegimesHtml, labHypLint, labParseCmd, labModelMatch, labWBoardHtml,
           labWFunnelHtml, labRbHtml, labCxPanel, labRbStep, labRbPlan, labModelsHtml, labLedgerHtml, labDataChip,
           labWfPanel, labMcSvg, labOne };`)(esc, fmt);

const fx = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const board = fx.board.board, rows = board.rows, models = fx.models.models, I = fx.inst;

/* ---- symbol strip ---- */
check(L.labBadge(I.NIFTY) === "NSE · INDEX · INR", "NIFTY badge", L.labBadge(I.NIFTY));
check(L.labBadge(I["^GSPC"]) === "US · INDEX · USD", "^GSPC badge", L.labBadge(I["^GSPC"]));
check(L.labBadge(I["BTC-USD"]) === "CRYPTO · 365d · USD", "crypto badge names 365 bars", L.labBadge(I["BTC-USD"]));
check(L.labBadge(I["US:AAPL"]) === "US · STOCK · USD", "stock badge", L.labBadge(I["US:AAPL"]));
const fell = { ...I["US:AAPL"], resolved: "AAPL: NSE does not list it; US does, so it reads as US:AAPL" };
check(L.labResolved(fell, "AAPL").text === "AAPL → US:AAPL (not listed on NSE)", "fallback note", L.labResolved(fell, "AAPL"));
check(L.labResolved(I.NIFTY, "NIFTY").text === "", "no note when the home market lists it");
check(L.labResolved({ ...fell, resolved: "AAPL: NSE, US, CRYPTO do not list it; FX does" }, "AAPL").text.includes("not listed on NSE, US, CRYPTO"), "multi-market fallback");
const pins = L.labPinsHtml(["NSE:NIFTY", "US:^GSPC"], "US:^GSPC", { "NSE:NIFTY": "NIFTY", "US:^GSPC": "^GSPC" });
check(count(pins, /data-s=/g) === 2 && pins.includes('class="chip on" data-s="US:^GSPC"') && pins.includes('id="lab-pin-add"'), "pinned chips", pins);
check(pins.includes(">NIFTY<") && pins.includes('data-x="NSE:NIFTY"'), "pins show labels and unpin by id");

/* ---- leaderboard: THIS, PINNED, ALL grouped by symbol, each ranked by its own DSR ---- */
const syms = [...new Set(rows.map((r) => r.symbol))];
check(syms.length >= 3, "fixture board spans symbols", syms);
const sel = { model: rows[0].model, sym: "BANKNIFTY" };
const all = L.labBoardHtml(board, sel, models, { filter: "all", pins: [] });
clean(all, "ALL board");
check(count(all, /<tr class="grp"/g) === syms.length, "ALL board has one group per symbol", count(all, /<tr class="grp"/g));
const groups = all.split('<tr class="grp"').slice(1);
check(groups[0].includes('data-g="BANKNIFTY"'), "the selected symbol's group comes first", groups[0].slice(0, 60));
for (const g of groups) {
  const s = g.match(/data-g="([^"]+)"/)[1];
  const got = [...g.matchAll(/data-m="([^"]+)" data-s="([^"]+)"/g)].map((m) => `${m[1]}|${m[2]}`);
  const want = rows.filter((r) => r.symbol === s).map((r) => `${r.model}|${r.symbol}`);
  check(JSON.stringify(got) === JSON.stringify(want), `group ${s} keeps the API's DSR order and only its own rows`, got);
  const d = rows.filter((r) => r.symbol === s).map((r) => (r.dsr === null ? -1 : Math.round(r.dsr * 100)));
  check(JSON.stringify(d) === JSON.stringify([...d].sort((a, b) => b - a)), `group ${s} ranked by its own DSR`, d);
  check(g.includes(`N=${board.symbols[s].trials.n}`), `group ${s} header names its own N`);
}
check(count(all, /<td/g) === rows.length * 8 + syms.length, "8 cells a row plus one per group header");
const one = L.labBoardHtml(board, sel, models, { filter: "this", pins: [] });
check(!one.includes('class="grp"') && count(one, /data-s="BANKNIFTY"/g) === rows.filter((r) => r.symbol === "BANKNIFTY").length
  && !/data-s="NIFTY"/.test(one), "THIS shows only the symbol, ungrouped");
const byId = L.labBoardRows(board, sel, { filter: "this", id: "NSE:BANKNIFTY" });
check(byId.length && byId.every((r) => r.instrument === "NSE:BANKNIFTY"), "THIS matches by instrument id");
const pin = L.labBoardHtml(board, sel, models, { filter: "pinned", pins: ["NSE:NIFTY", "US:^GSPC"] });
check(count(pin, /<tr class="grp"/g) === 2 && pin.includes('data-g="NIFTY"') && pin.includes('data-g="^GSPC"') && !pin.includes('data-s="BANKNIFTY"'), "PINNED groups the pinned symbols");
check(L.labBoardHtml(board, { model: "x", sym: "ZZZ" }, models, { filter: "this" }).includes("No runs on ZZZ yet"), "empty THIS says so");
const mh = L.labModelsHtml(models, board, { model: rows[0].model, sym: "^GSPC" }, {}, ["^GSPC", "NIFTY"]);
check(mh.includes('title="^GSPC test Sharpe"') && mh.includes('title="NIFTY test Sharpe"'), "model list columns follow [symbol, cross-check]");
const led = L.labLedgerHtml(board, { model: rows[0].model, sym: "^GSPC" }, models, null, ["^GSPC", "NIFTY"]);
check(led.includes(">^GSPC<") && led.includes(">NIFTY<") && !led.includes(">BANKNIFTY<"), "ledger blocks follow [symbol, cross-check]");
clean(mh + led, "models and ledger");

/* ---- results: tradable, cost table, regimes ---- */
const us = fx.run_us.runs[0], btc = fx.run_btc.runs[0], nf = fx.run_nifty.runs[0];
check(us.tradable && us.tradable.available, "^GSPC carries a tradable block", us.tradable);
const capS = L.labKvCaption(us, I["^GSPC"], "series", "market");
check(capS.includes("^GSPC INDEX") && capS.includes("THE GATE IS JUDGED ON THIS") && capS.includes("US EQUITIES"), "series caption names the cost table", capS);
check(L.labKvCaption(us, I["^GSPC"], "series", "flat").includes("SHOWN RUN CHARGED MARKET"), "caption says when the shown run used the other preset");
const capT = L.labKvCaption(us, I["^GSPC"], "tradable", "market");
check(capT.includes("US:SPY") && capT.includes("GATE STAYS ON THE INDEX"), "tradable caption", capT);
const tr = L.labTradableHtml(us, I["^GSPC"]);
clean(tr, "tradable strip");
check(count(tr, /<label>/g) === 12, "tradable strip has 12 cells", count(tr, /<label>/g));
check(/include dividends/.test(tr) && /price-only/.test(tr) && /gate stays on the index/i.test(tr), "tradable says the return basis differs and the gate stays", tr.slice(0, 300));
check(tr.includes(L.labOne ? "" : "") && tr.includes("index"), "tradable cells name the index beside");
const futs = L.labTradableHtml({ ...us, symbol: "NIFTY", tradable: { ...us.tradable, instrument: "NFO:NIFTY", label: "NFO:NIFTY", rolls: 83 } }, I.NIFTY);
check(/no interest on the cash/.test(futs) && /83 rolls/.test(futs), "futures basis note", futs.slice(0, 300));
const nt = L.labTradableHtml(nf, I.NIFTY);
check(!nf.tradable.available && nt.includes("NOT AVAILABLE") && !/<label>/.test(nt), "no tradable series says so and shows no number", nt);
check(L.labKvCaption(nf, I.NIFTY, "tradable", "market").includes("NO TRADABLE SERIES"), "no-tradable caption");
const bt = L.labTradableHtml(btc, I["BTC-USD"]);
check(btc.tradable.same_as_series && bt.includes("SAME SERIES") && L.labKvCaption(btc, I["BTC-USD"], "series", "market").includes("AS STORED"), "a non-index is its own tradable; toggle reads SERIES");
check(L.labCostShort({ preset: "flat" }) === "FLAT 5 + 5 BPS A SIDE", "flat preset named");
check(L.labCostShort(us.costs) === "US EQUITIES", "cost table short name", L.labCostShort(us.costs));
const rgUS = L.labRegimesHtml(fx.curves_us.regimes, us, I["^GSPC"]);
clean(rgUS, "US regimes");
const spans = fx.curves_us.regimes.rows.length;
check(spans >= 2 && count(rgUS, /<th[ >]/g) === spans + 1, "regime table: one column per span", [spans, count(rgUS, /<th[ >]/g)]);
for (const k of ["FROM", "DAYS", "MODEL SR", "MODEL RET", "HOLD SR", "HOLD RET"]) check(rgUS.includes(`>${k}<`), `regimes lack ${k}`);
check(rgUS.includes("SEC FEE") || rgUS.includes("T+1"), "US regime headers come from the rules", rgUS.slice(0, 400));
check(rgUS.includes("On the index these dates change nothing mechanically"), "index footnote");
const tiny = fx.curves_us.regimes.rows.filter((x) => x.tiny).length;
check(count(rgUS, /class="dt tiny"/g) === tiny * 2, "tiny spans are marked", [tiny, count(rgUS, /class="dt tiny"/g)]);
const rgB = L.labRegimesHtml(fx.curves_btc.regimes, btc, I["BTC-USD"]);
check(/one span/.test(rgB) && count(rgB, /<th[ >]/g) === 2, "a market without a registry is one span and says so", rgB.slice(-300));
check(L.labRegimesHtml(null, us, I["^GSPC"]).includes("predates the regime table"), "an old run says it has no table");
check(L.labRegimesHtml(null, null, I["^GSPC"]).includes("Not run"), "no run");

/* ---- data audit ---- */
const a = fx.audit;
const chip = L.labAuditChip(a);
check(chip.includes("<b>DATA</b>") && chip.includes(fmt.i(a.n_rows)) && chip.includes("SYNTHETIC"), "audit chip, synthetic flagged offline", chip);
const ah = L.labAuditHtml(a, I.NIFTY, "NIFTY");
clean(ah, "audit popover");
for (const k of ["DATA AUDIT · NIFTY", ">SERIES<", ">SOURCE<", ">CALENDAR<", ">GAPS<", ">SPIKES<", ">BROKEN OHLC<", ">STALE<", ">SEAMS<", ">VERDICT<", "SYNTHETIC PRICES"]) {
  check(ah.includes(k), `audit lacks ${k}`);
}
check(L.labAuditChip({ error: "x" }).includes("not read") && L.labAuditHtml({ error: "boom" }, null, "X").includes("boom"), "audit failure says so");
check(L.labDataChip("NIFTY", I.NIFTY, a, null).includes("DAYS"), "top chip");

/* ---- hypothesis lint ---- */
check(L.labHypLint("NIFTY above its 200-day average earns more", I["US:AAPL"])[0].includes("names NIFTY"), "NIFTY hypothesis on AAPL warns");
check(L.labHypLint("NIFTY above its 200-day average earns more", I.NIFTY).length === 0, "NIFTY hypothesis on NIFTY is fine");
check(L.labHypLint("NIFTY above its 200-day average", I.BANKNIFTY).length === 1, "NIFTY hypothesis on BANKNIFTY warns");
check(L.labHypLint("BANKNIFTY dips bounce", I.BANKNIFTY).length === 0, "BANKNIFTY is not read as NIFTY");
check(L.labHypLint("Indian large caps trend", I["^GSPC"])[0].includes("India"), "market words warn too");
check(L.labHypLint("the 50-day average above the 200-day sidesteps falls", I["BTC-USD"]).length === 0, "a neutral hypothesis passes");
check(L.labHypLint("bitcoin trends after halvings", I["BTC-USD"]).length === 0 && L.labHypLint("the S&P 500 trends", I["BTC-USD"]).length === 1, "named instruments compare by id");

/* ---- command verbs ---- */
const P = (s, ms = models) => JSON.stringify(L.labParseCmd(s.split(" ").filter(Boolean), ms));
check(P("") === JSON.stringify({ symbol: null, model: null, cross: null }), "LAB");
check(P("AAPL") === JSON.stringify({ symbol: "AAPL", model: null, cross: null }), "LAB AAPL");
check(P("AAPL golden_cross") === JSON.stringify({ symbol: "AAPL", model: "05_golden_cross", cross: null }), "LAB AAPL golden_cross", P("AAPL golden_cross"));
check(P("AAPL vs QQQ") === JSON.stringify({ symbol: "AAPL", model: null, cross: "QQQ" }), "LAB AAPL vs QQQ");
check(P("aapl golden_cross VS qqq") === JSON.stringify({ symbol: "AAPL", model: "05_golden_cross", cross: "QQQ" }), "case-insensitive");
check(P("golden_cross") === JSON.stringify({ symbol: null, model: "05_golden_cross", cross: null }), "LAB golden_cross");
check(P("GC=F momentum", []) === JSON.stringify({ symbol: "GC=F", model: "momentum", cross: null }), "second word is the model");
check(P("NSE:INFY new_idea", []) === JSON.stringify({ symbol: "NSE:INFY", model: "new_idea", cross: null }), "qualified symbol, unknown model kept");
check(L.labModelMatch(models, "trend_calm") === "01_trend_calm" && L.labModelMatch(models, "nope") === null, "model match");

/* ---- robustness page: panes, cross-check, step name ---- */
const e = fx.rob.robustness;
const page = L.labRbHtml(e, {});
check(page.includes('class="hs" data-k="r2"') && page.includes('class="hs" data-k="r3"'), "robustness rows sit on splitters");
for (const p of ["map", "wf", "mc", "re", "jt", "pbo", "cx"]) check(page.includes(`data-p="${p}"`), `robustness panel ${p} is a pane`);
check(page.includes('data-p="r2" data-row="1"') && page.includes('data-p="r3" data-row="1"'), "rows collapse as one");
check(L.labRbStep(e, /on the cross-check/) === e.funnel[9] && e.funnel[9].step === `positive test Sharpe on the cross-check (${e.cross.symbol})`, "cross-check step found by its new name");
check(L.labRbStep({ funnel: [{ step: "positive test Sharpe on the other index" }] }, /on the cross-check|on the other index/), "old saved name still found");
const other = rows.find((r) => r.symbol === "BANKNIFTY" && r.model === e.model);
const cxp = L.labCxPanel(e, false, "BANKNIFTY", other);
check(cxp.includes("CROSS-CHECK · BANKNIFTY") && cxp.includes("STALE") && cxp.includes(`funnel ran vs ${e.cross.symbol}`), "a different cross-check reads STALE", cxp.slice(0, 300));
check(L.labCxPanel(e, false, "ETH-USD", null).includes("NOT RUN"), "a cross-check with no run says so");
check(!L.labCxPanel(e).includes("STALE"), "the scored cross-check is not stale");
check(L.labRbPlan(models.find((m) => m.name === e.model), "^GSPC", "QQQ").text.includes("1 on QQQ"), "ROBUST plan names the cross-check");
check(L.labWfPanel(e).includes("$1 →"), "walk-forward money names the currency", L.labWfPanel(e).match(/rolling[^<]*/));
check(L.labMcSvg(e.trade_mc, 300, 120, "USD").includes("$ · LOG"), "Monte Carlo axis names the currency");
check(L.labOne("INR") === "₹1" && L.labOne("GBp") === "1 GBp" && L.labOne("") === "1", "money labels");

/* ---- workspace widget bodies ---- */
const wb = L.labWBoardHtml(rows.filter((r) => r.symbol === "NIFTY"), rows.find((r) => r.symbol === "NIFTY").model, 7);
check(count(wb, /<tr class="on"/g) === 1 && count(wb, /data-m=/g) === rows.filter((r) => r.symbol === "NIFTY").length, "widget board marks the channel's model");
check(L.labWBoardHtml([], null, null).includes("NOT RUN HERE"), "empty widget board");
const wf = L.labWFunnelHtml(e);
check(count(wf, /class="fr /g) === 10 && wf.includes("cross-check"), "widget funnel");
clean(wb + wf, "widgets");

/* ---- panes persist in the named workspace layout (layout API mocked) ---- */
const store = { main: { widgets: [{ type: "chart", x: 0, y: 0, w: 5, h: 4, config: { channel: "A" } }], channels: { A: "NIFTY" },
  models: { A: "05_golden_cross" }, lab: { sizes: { cl: 300 }, collapsed: { ledger: true }, pins: ["NSE:NIFTY"] } } };
const posts = [];
const getJSON = async (u) => { const n = decodeURIComponent(u.split("name=")[1]); return JSON.parse(JSON.stringify(store[n] || { widgets: null })); };
const postJSON = async (u, b) => { posts.push([u, JSON.parse(JSON.stringify(b))]); store[decodeURIComponent(u.split("name=")[1])] = b; return { ok: true }; };
const LABs = { panes: {}, layout: null };
const paneToasts = [];
let getFails = false;
const getJSONx = (u) => getFails ? Promise.reject(new Error("502")) : getJSON(u);
const PN = new Function("LAB", "getJSON", "postJSON", "toast", `${cut("\nconst LAB_PANES_LIFT_START = true;", "\nconst LAB_PANES_LIFT_END = true;")}
  return { labPanesFrom, labPanesLoad, labPanesSaveNow, labPanesSave };`)(LABs, getJSONx, postJSON, (m) => paneToasts.push(m));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  await PN.labPanesLoad("main");
  check(LABs.panes.sizes.cl === 300 && LABs.panes.collapsed.ledger === true && LABs.panes.pins[0] === "NSE:NIFTY", "panes load from the layout", LABs.panes);
  LABs.panes.sizes.r2 = 180; LABs.panes.collapsed.map = true; delete LABs.panes.collapsed.ledger;
  PN.labPanesSave(); PN.labPanesSave(); PN.labPanesSave();
  check(posts.length === 0, "saves are debounced");
  await sleep(450);
  check(posts.length === 1 && posts[0][0] === "/api/layout/lab?name=main", "one save of the Lab key to the named layout", posts.map((p) => p[0]));
  const b = posts[0][1];
  check(b.sizes.r2 === 180 && b.sizes.cl === 300 && b.collapsed.map === true && !b.collapsed.ledger, "sizes and collapsed state saved", b);
  check(!("widgets" in b) && !("channels" in b) && !("models" in b), "the Lab never posts the widgets, channels or models", b);
  await PN.labPanesLoad("fresh");
  check(JSON.stringify(LABs.panes) === JSON.stringify({ sizes: {}, collapsed: {}, pins: null }), "a new layout starts empty", LABs.panes);
  LABs.panes.sizes.cl = 250;
  const saved = await PN.labPanesSaveNow();
  check(saved.sizes.cl === 250 && posts[1][0] === "/api/layout/lab?name=fresh", "a new layout gets its Lab key", saved);
  getFails = true;
  await PN.labPanesLoad("main");
  check(paneToasts.length === 1 && /not be saved/.test(paneToasts[0]), "a failed load tells the user", paneToasts);
  LABs.panes.sizes.cl = 111;
  check(await PN.labPanesSaveNow() === null && posts.length === 2, "a layout that failed to load is never saved over", posts.length);
  getFails = false;
  check(PN.labPanesFrom({ lab: { pins: ["A", 3, "B"] } }).pins.join() === "A,B", "pins are strings only");

  /* ---- channels carry symbol and model ---- */
  const calls = [];
  let saves = 0;
  const mk = (id, channel) => ({ config: { channel }, onSymbol: (s) => calls.push([id, "sym", s]), onModel: (m) => calls.push([id, "model", m]) });
  const wsInstances = new Map([["w1", mk("w1", "A")], ["w2", mk("w2", "A")], ["w3", mk("w3", "B")], ["w4", mk("w4", undefined)]]);
  const WS_EXTRA = { lab: { sizes: { cl: 1 } } };
  const C = new Function("wsInstances", "saveLayoutSoon", "WS_EXTRA", `${cut("\nconst WS_CHAN_LIFT_START = true;", "\nconst WS_CHAN_LIFT_END = true;")}
    return { CHANNELS, CHMODEL, chanBroadcast, chanSetModel, wsModelOf, wsSetModel, wsLayoutBody };`)(wsInstances, () => { saves++; }, WS_EXTRA);
  C.chanBroadcast("A", "us:aapl");
  check(JSON.stringify(calls) === JSON.stringify([["w1", "sym", "US:AAPL"], ["w2", "sym", "US:AAPL"]]) && C.CHANNELS.A === "US:AAPL", "a symbol retunes its channel only", calls);
  calls.length = 0;
  C.chanSetModel("A", "05_golden_cross");
  check(JSON.stringify(calls) === JSON.stringify([["w1", "model", "05_golden_cross"], ["w2", "model", "05_golden_cross"]]), "a model retunes its channel only", calls);
  check(C.wsModelOf(wsInstances.get("w2")) === "05_golden_cross" && C.wsModelOf(wsInstances.get("w3")) === null, "a widget reads its channel's model");
  calls.length = 0;
  C.wsSetModel(wsInstances.get("w4"), "02_donchian");
  check(wsInstances.get("w4").config.model === "02_donchian" && JSON.stringify(calls) === JSON.stringify([["w4", "model", "02_donchian"]]), "an unlinked widget keeps its own model");
  C.chanSetModel("Z", "x");
  check(saves === 3, "every change saves the layout", saves);
  const body = C.wsLayoutBody([{ type: "labboard" }]);
  check(body.models.A === "05_golden_cross" && body.channels.A === "US:AAPL" && !("lab" in body), "the workspace saves models and leaves the Lab's panes to the server", body);

  /* ---- routing: LAB in the symbol views, symbols with = and : ---- */
  const location = { hash: "" };
  const RENDER = { lab: 1, chart: 1, tape: 1 };
  const R = new Function("location", "RENDER", `${cut("\nconst SYM_RE = ", "\nfunction syncHash(")}
    return { SYM_RE, SYMBOL_VIEWS, hashFor, parseHash };`)(location, RENDER);
  for (const s of ["GC=F", "NSE:INFY", "US:AAPL", "^GSPC", "BTC-USD", "EURUSD=X", "M&M", "CRYPTO:BTC-USD"]) check(R.SYM_RE.test(s), `SYM_RE takes ${s}`);
  for (const s of ["NI FTY", "<b>", "", "a/b"]) check(!R.SYM_RE.test(s), `SYM_RE refuses ${s}`);
  check(R.SYMBOL_VIEWS.has("lab") && R.hashFor("lab", "US:AAPL") === "#/lab/US:AAPL", "LAB takes the global symbol");
  location.hash = "#/lab/GC%3DF";
  check(JSON.stringify(R.parseHash()) === JSON.stringify({ viewId: "lab", symbol: "GC=F" }), "#/lab/GC=F round-trips", R.parseHash());
  location.hash = "#/lab/us:aapl";
  check(R.parseHash().symbol === "US:AAPL", "#/lab/US:AAPL round-trips");

  /* ---- command line verbs ---- */
  const shown = [], toasts = [], lab = [];
  const state = { view: "pulse" };
  const show = (...x) => shown.push(x), toast = (m) => toasts.push(m);
  const rc = src.indexOf("function runCommand(line)");
  const runCommand = new Function("show", "toast", "state", "postJSON", "labCommand", "labRunCmd", "labMoved", "RENDER", "SYMBOL_VIEWS",
    `${src.slice(rc, src.indexOf("\n}\n", rc) + 2)}; return runCommand;`)(show, toast, state, postJSON,
    (a, o) => lab.push(["lab", a, o || {}]), (a) => lab.push(["run", a]), (c, a) => lab.push(["moved", c, a]), RENDER, R.SYMBOL_VIEWS);
  runCommand("lab AAPL golden_cross vs QQQ");
  runCommand("robust AAPL golden_cross");
  runCommand("run all");
  runCommand("bt NIFTY momentum");
  runCommand("btl RELIANCE");
  runCommand("swarm ^GSPC");
  runCommand("wf X"); runCommand("mc Y");
  const want = [["lab", ["AAPL", "golden_cross", "vs", "QQQ"], {}], ["lab", ["AAPL", "golden_cross"], { robust: true }], ["run", ["all"]],
    ["moved", "bt", ["NIFTY", "momentum"]], ["moved", "btl", ["RELIANCE"]], ["moved", "swarm", ["^GSPC"]], ["moved", "wf", ["X"]], ["moved", "mc", ["Y"]]];
  check(JSON.stringify(lab) === JSON.stringify(want), "verbs route to the Lab", lab);
  const alias = cut("const CODE_ALIAS = {", "};");
  check(/BTL: "btl"/.test(alias) && /BLD: "backtest"/.test(alias) && /LAB: "lab"/.test(alias), "BTL routes to the Lab, the builder is BLD");
  const V = new Function("show", "toast", "state", "labParseCmd", "LAB", "labSetSym", "labSetCross", "labResolveModel", "labSelect", "labRobust", "$",
    `${cut("function labCommand(args", "/* ---- end command verbs ---- */")}; return { labCommand, labRunCmd, labMoved };`)(
    show, toast, state, L.labParseCmd, { models }, null, null, null, null, null, () => null);
  shown.length = 0;
  V.labCommand(["AAPL", "golden_cross", "vs", "QQQ"]);
  V.labCommand(["robust_me"], { robust: true });
  check(JSON.stringify(shown) === JSON.stringify([["lab", { symbol: "AAPL", model: "05_golden_cross", cross: "QQQ", robust: false }],
    ["lab", { model: "robust_me", cross: null, robust: true }]]), "LAB from another view opens the Lab with symbol, model and cross-check", shown);
  V.labMoved("bt", ["NIFTY"]);
  check(toasts.some((t) => /BT has moved to the Lab/.test(t)) && shown.length === 3 && shown[2][1].symbol === "NIFTY", "BT toasts the move and opens the Lab", [toasts, shown]);
  V.labRunCmd(["all"]);
  check(toasts.some((t) => /RUN works in the Lab/.test(t)), "RUN outside the Lab says where it works");

  console.log(fails.length ? fails.join("\n") : "ok");
  process.exit(fails.length ? 1 : 0);
})().catch((err) => { console.error(err); process.exit(1); });
