const fs = require("fs");
const path = require("path");
const src = fs.readFileSync(path.join(__dirname, "..", "src/shunkan/server/static/app.js"), "utf8");
const fn = (name) => {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) { console.error(`${name} missing`); process.exit(1); }
  return src.slice(i, src.indexOf("\n}\n", i) + 2);
};
const fail = (m, o) => { console.error(m, o ?? ""); process.exit(1); };

const block = (a, b) => src.slice(src.indexOf(a), src.indexOf(b)).replace(/^const /, "var ");
eval(block("const fmt = {", "const esc ="));
eval(block("const FEED_UI", "function noTicks"));
eval(["dayMove", "feedLabel", "feedState", "syncViewSub"].map(fn).join("\n"));

const up = dayMove(25800.60, 25500.00);
if (up.text !== "+300.60 +1.18%") fail("up move", up);
const down = dayMove(25500.00, 25800.60);
if (down.text !== "-300.60 -1.17%" || !(down.chg < 0)) fail("down move", down);

const state = { feedClaim: "none", eod: { source: "Yahoo daily close", date: "2026-11-20" },
  view: "chain", symbol: "RELIANCE", autoSubs: new Set(), viewSub: null };
if (feedLabel(FEED_UI[feedState()]) !== "EOD · Yahoo daily close · 2026-11-20") fail("chip", feedLabel(FEED_UI.NONE));
state.eod = { why: "Yahoo unreachable" };
if (feedLabel(FEED_UI.NONE) !== "EOD") fail("undated chip", feedLabel(FEED_UI.NONE));
if (feedLabel(FEED_UI.DEMO) !== "DEMO FEED") fail("demo chip");

const SYMBOL_VIEWS = new Set(["chain"]);
const sent = [];
const ws = { readyState: 1, send: (m) => sent.push(JSON.parse(m)) };
syncViewSub(true);
if (sent.length || state.viewSub !== null) fail("a feed with no ticks subscribed", sent);
state.feedClaim = "kite";
syncViewSub(true);
if (JSON.stringify(sent) !== JSON.stringify([{ op: "sub", symbols: ["RELIANCE"] }])) fail("kite did not subscribe", sent);

eval(fn("briefBasis"));
const closed = { today: "2026-11-21", phase: "closed" }, open = { today: "2026-11-23", phase: "open" };
if (briefBasis({ served_from: "live", session: closed, positioning: {} }) !== "end of day") fail("closed day said live");
if (briefBasis({ served_from: "live", session: open, positioning: { fallback_reason: "no live chain: Kite: no broker connected" } }) !== "end of day") fail("eod chain said live");
if (briefBasis({ served_from: "live", session: open, positioning: { source: "Kite" } }) !== "live") fail("live session lost");
if (briefBasis({ served_from: "reconstructed from archives" }) !== "reconstructed from archives") fail("replay label");

(async () => {
  eval(src.slice(src.indexOf("const cls ="), src.indexOf("\n", src.indexOf("const cls ="))).replace(/^const /, "var "));
  const pb = src.indexOf("const paintBand = async");
  const band = eval(`(${src.slice(src.indexOf("async", pb), src.indexOf("\n  };\n", pb) + 4)})`);
  const els = {};
  var $ = (q) => (els[q] ||= { textContent: "", className: "" });
  var view = {}, document = { body: { contains: () => true } };
  var sym = "NIFTY", TICK_TO_PULSE = { NIFTY: "^NSEI" }, asked = [];
  var getJSON = async (u) => (asked.push(u), { close: 25800.60, prev_close: 25500.00, date: "2026-11-20",
    open: 25510, high: 25820, low: 25490, source: "Yahoo daily close" });
  state.feedClaim = "none";
  await band();
  if (els["#sb-chg"].textContent !== "+300.60 +1.18%") fail("eod band", els["#sb-chg"]);
  if (els["#sb-chg"].className !== "sb-chg up" || asked[0] !== "/api/eod/%5ENSEI") fail("eod band wiring", { els, asked });
  STALE_AFTER_MS = 120000;
  state.feedClaim = "kite";
  state.lastTickAt = Date.now();
  state.tickStore = new Map([["NIFTY", { ltp: 25500.00, prev_close: 25800.60, _at: Date.now() }]]);
  await band();
  if (els["#sb-chg"].textContent !== "-300.60 -1.17%" || asked.length !== 1) fail("live band", els["#sb-chg"]);
  console.log("ok");
})().catch((e) => fail("band threw", e));
