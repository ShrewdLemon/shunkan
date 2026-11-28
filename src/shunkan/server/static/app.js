/* SHUNKAN web terminal — vanilla JS + lightweight-charts. No build step. */

"use strict";

/* ---------- helpers ---------- */

const $ = (sel, root = document) => root.querySelector(sel);
const elv = (tag, cls, html) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (html !== undefined) e.innerHTML = html;
  return e;
};

const apiStats = { lastMs: 0, lastPath: "", calls: 0 };
/* A request that never settles renders as a spinner that never stops. That is
   the worst refusal this app can make: it looks identical to "still working"
   and it lasts forever. Every fetch gets a deadline so a dead server, a
   suspended laptop or a restarted process fails LOUDLY. */
const API_TIMEOUT_MS = 45000;

async function getJSON(url, { timeoutMs = API_TIMEOUT_MS } = {}) {
  const t0 = performance.now();
  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), timeoutMs);
  let r;
  try {
    r = await fetch(url, { signal: ac.signal });
  } catch (e) {
    if (e.name === "AbortError") {
      throw new Error(`${url.split("?")[0]} did not respond within ${
        Math.round(timeoutMs / 1000)}s — is the server still running?`);
    }
    throw new Error(`${url.split("?")[0]} unreachable — ${e.message}`);
  } finally {
    clearTimeout(timer);
  }
  apiStats.lastMs = Math.round(performance.now() - t0);
  apiStats.lastPath = url.split("?")[0];
  apiStats.calls++;
  updateStatusbar();
  if (!r.ok) {
    let msg = `${r.status}`, detail = null;
    try { detail = (await r.json()).detail; } catch {}
    if (detail && typeof detail === "object") msg = detail.error || msg;
    else if (detail) msg = detail;
    // Structured details (source trails) ride along for views that render them.
    const err = new Error(msg);
    err.detail = detail;
    throw err;
  }
  return r.json();
}
async function postJSON(url, body, method = "POST") {
  const t0 = performance.now();
  const r = await fetch(url, {
    method, headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  apiStats.lastMs = Math.round(performance.now() - t0);
  apiStats.lastPath = url;
  apiStats.calls++;
  updateStatusbar();
  if (!r.ok) {
    let msg = `${r.status}`;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return r.json();
}

const fmt = {
  n: (v, d = 2) => v === null || v === undefined ? "—" :
    Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }),
  i: (v) => v === null || v === undefined ? "—" : Math.round(v).toLocaleString("en-IN"),
  pct: (v, d = 2) => v === null || v === undefined ? "—" :
    `${v >= 0 ? "+" : ""}${(v * 100).toFixed(d)}%`,
  compact: (v) => {
    if (v === null || v === undefined) return "—";
    const a = Math.abs(v);
    if (a >= 1e7) return (v / 1e7).toFixed(2) + "Cr";
    if (a >= 1e5) return (v / 1e5).toFixed(2) + "L";
    if (a >= 1e3) return (v / 1e3).toFixed(1) + "K";
    return String(Math.round(v));
  },
  age: (mins) => {
    if (mins === null || mins === undefined) return "";
    const m = Math.round(mins);
    if (m < 60) return `${m}m`;
    if (m < 60 * 24) return `${Math.floor(m / 60)}h${String(m % 60).padStart(2, "0")}m`;
    return `${Math.floor(m / 1440)}d${Math.floor((m % 1440) / 60)}h`;
  },
  // Accepts a Date or an epoch millis. lastTickAt is a number so that
  // staleness is a plain subtraction; every other caller passes a Date.
  ist: (date = new Date()) => (date = typeof date === "number" ? new Date(date) : date) &&
    date.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour12: false }),
};
const esc = (v) => String(v ?? "").replace(/[&<>"']/g,
  (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
const cls = (v) => (v == null || isNaN(v) ? "" : v >= 0 ? "up" : "down");
// Price precision tracks magnitude: an index needs no paise, USD/INR and
// INDIA VIX are unreadable without them.
const dp = (v) => (Math.abs(v) < 100 ? 2 : Math.abs(v) < 1000 ? 1 : 0);

function toast(msg, kind = "") {
  const t = elv("div", `toast ${kind}`);
  t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => { t.style.opacity = "0"; t.style.transition = "opacity .4s"; }, 5200);
  setTimeout(() => t.remove(), 5700);
}

/* ---------- panel + insight components ---------- */

function panel({ title, meta = "", body = "", flush = false, id = "" }) {
  return `
  <section class="panel" ${id ? `id="${id}"` : ""}>
    <div class="panel-head">
      <span class="panel-title">${title}</span>
      <span class="panel-meta">${meta}</span>
    </div>
    <div class="panel-body${flush ? " flush" : ""}">${body}</div>
  </section>`;
}

function stamp(extra = "") {
  return `<span class="upd">UPD ${fmt.ist()}</span>${extra ? " · " + extra : ""}`;
}

/* ---------- provenance (ⓘ marks) ----------
   Every calculative score carries its derivation from the API. iM(prov)
   renders an ⓘ; clicking it shows formula, real input values, sources,
   method, caveats and the compute timestamp. */

const provRegistry = new Map();
let provSeq = 0;

function iM(provObj, label = "") {
  if (!provObj) return "";
  const id = `pv${++provSeq}`;
  provRegistry.set(id, { ...provObj, label });
  return `<button class="imark" data-prov="${id}" title="How is this number computed?">i</button>`;
}

function showProvPop(id, anchor) {
  closeProvPop();
  const p = provRegistry.get(id);
  if (!p) return;
  const pop = elv("div", "prov-pop");
  pop.id = "prov-pop";
  pop.innerHTML = `
    <div class="pp-title"><span>DERIVATION${p.label ? " — " + p.label : ""}</span>
      <span class="pp-close" onclick="closeProvPop()">CLOSE</span></div>
    <div class="pp-formula">${p.formula}</div>
    ${p.inputs && p.inputs.length ? `<div class="pp-section">INPUTS (ACTUAL VALUES)</div>
      ${p.inputs.map((i) => `<div class="pp-input"><span class="k">${i.name}</span>
        <span><span class="v">${i.value}</span>${i.source ? ` <span class="src">· ${i.source}</span>` : ""}</span></div>`).join("")}` : ""}
    ${p.method ? `<div class="pp-section">METHOD</div><div class="pp-note">${p.method}</div>` : ""}
    <div class="pp-section">DATA SOURCE</div><div class="pp-note">${p.source}</div>
    ${p.caveat ? `<div class="pp-caveat">CAVEAT: ${p.caveat}</div>` : ""}
    <div class="pp-foot">computed ${p.computed_at ? p.computed_at.replace("T", " ").replace("+00:00", " UTC") : "—"}</div>`;
  document.body.appendChild(pop);
  const r = anchor.getBoundingClientRect();
  const W = pop.offsetWidth, H = pop.offsetHeight;
  let left = Math.min(r.left, window.innerWidth - W - 12);
  let top = r.bottom + 8;
  if (top + H > window.innerHeight - 8) top = Math.max(r.top - H - 8, 8);
  pop.style.left = `${Math.max(left, 8)}px`;
  pop.style.top = `${top}px`;
}
function closeProvPop() { const e = $("#prov-pop"); if (e) e.remove(); }
window.closeProvPop = closeProvPop;

document.addEventListener("click", (e) => {
  const mark = e.target.closest(".imark");
  if (mark) { showProvPop(mark.dataset.prov, mark); return; }
  if (!e.target.closest(".prov-pop")) closeProvPop();
});

/* Every insight states WHAT and WHY — conclusions without reasons are noise. */
function insightBlock(items) {
  if (!items.length) return "";
  return `
  <div class="insight">
    <div class="insight-title">INSIGHT</div>
    ${items.map((it) => `
      <div class="insight-item">
        <span class="marker">▸</span>
        <span><span class="what">${it.what}</span>${it.why ? ` <span class="why">— ${it.why}</span>` : ""}</span>
      </div>`).join("")}
  </div>`;
}

/* ---------- lightweight-charts ---------- */

const LWC = window.LightweightCharts;
const chartTheme = {
  layout: {
    background: { type: "solid", color: "transparent" },
    textColor: "#9aa1b0", fontSize: 10,
    fontFamily: "'SF Mono', ui-monospace, Menlo, monospace",
    attributionLogo: false,
  },
  grid: {
    vertLines: { color: "rgba(255,255,255,0.04)" },
    horzLines: { color: "rgba(255,255,255,0.04)" },
  },
  rightPriceScale: { borderColor: "rgba(255,255,255,0.08)" },
  timeScale: { borderColor: "rgba(255,255,255,0.08)", timeVisible: true },
  crosshair: {
    vertLine: { color: "rgba(240,168,38,0.45)", labelBackgroundColor: "#3a2c0c" },
    horzLine: { color: "rgba(240,168,38,0.45)", labelBackgroundColor: "#3a2c0c" },
  },
};
const liveCharts = [];
function mkChart(host, opts = {}) {
  const chart = LWC.createChart(host, { ...chartTheme, autoSize: true, ...opts });
  liveCharts.push(chart);
  return chart;
}
function destroyCharts() {
  while (liveCharts.length) { try { liveCharts.pop().remove(); } catch {} }
}

/* ---------- canvas plots ---------- */

function linePlot(canvas, seriesList, opts = {}) {
  const dpr = window.devicePixelRatio || 1;
  const W = canvas.clientWidth || canvas.parentElement.clientWidth || 600;
  const H = opts.height || 300;
  canvas.width = W * dpr; canvas.height = H * dpr;
  canvas.style.height = H + "px";
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);

  const all = seriesList.flatMap((s) => s.points).filter((p) => p.y !== null && p.y !== undefined);
  if (!all.length) return;
  const xs = all.map((p) => p.x), ys = all.map((p) => p.y);
  let xmin = Math.min(...xs), xmax = Math.max(...xs);
  let ymin = Math.min(...ys, opts.zeroLine ? 0 : Infinity);
  let ymax = Math.max(...ys, opts.zeroLine ? 0 : -Infinity);
  const ypad = (ymax - ymin) * 0.08 || 1;
  ymin -= ypad; ymax += ypad;
  const ML = 58, MR = 12, MT = 10, MB = 24;
  const X = (x) => ML + ((x - xmin) / (xmax - xmin || 1)) * (W - ML - MR);
  const Y = (y) => MT + (1 - (y - ymin) / (ymax - ymin || 1)) * (H - MT - MB);

  ctx.font = "9.5px 'SF Mono', Menlo, monospace";
  ctx.strokeStyle = "rgba(255,255,255,0.04)";
  ctx.fillStyle = "#5d6470";
  for (let i = 0; i <= 4; i++) {
    const yv = ymin + ((ymax - ymin) * i) / 4;
    ctx.beginPath(); ctx.moveTo(ML, Y(yv)); ctx.lineTo(W - MR, Y(yv)); ctx.stroke();
    ctx.fillText(opts.fmtY ? opts.fmtY(yv) : fmt.compact(yv), 4, Y(yv) + 3);
  }
  for (let i = 0; i <= 5; i++) {
    const xv = xmin + ((xmax - xmin) * i) / 5;
    ctx.fillText(opts.fmtX ? opts.fmtX(xv) : fmt.i(xv), X(xv) - 16, H - 8);
  }
  if (ymin < 0 && ymax > 0) {
    ctx.strokeStyle = "rgba(255,255,255,0.16)"; ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(ML, Y(0)); ctx.lineTo(W - MR, Y(0)); ctx.stroke();
    ctx.setLineDash([]);
  }
  (opts.vlines || []).forEach((v) => {
    ctx.strokeStyle = v.color; ctx.setLineDash(v.dash || [4, 3]);
    ctx.beginPath(); ctx.moveTo(X(v.x), MT); ctx.lineTo(X(v.x), H - MB); ctx.stroke();
    ctx.setLineDash([]);
    if (v.label) { ctx.fillStyle = v.color; ctx.fillText(v.label, X(v.x) + 3, MT + 9); }
  });
  for (const s of seriesList) {
    const pts = s.points;
    if (s.fillZero) {
      for (const sign of [1, -1]) {
        ctx.beginPath();
        ctx.moveTo(X(pts[0].x), Y(0));
        for (const p of pts) ctx.lineTo(X(p.x), Y(sign > 0 ? Math.max(p.y, 0) : Math.min(p.y, 0)));
        ctx.lineTo(X(pts[pts.length - 1].x), Y(0));
        ctx.closePath();
        ctx.fillStyle = sign > 0 ? "rgba(46,189,133,0.13)" : "rgba(241,86,75,0.13)";
        ctx.fill();
      }
    }
    ctx.beginPath();
    ctx.strokeStyle = s.color; ctx.lineWidth = s.width || 1.6; ctx.lineJoin = "round";
    let pen = false;
    for (const p of pts) {
      if (p.y === null || p.y === undefined) { pen = false; continue; }
      if (!pen) { ctx.moveTo(X(p.x), Y(p.y)); pen = true; }
      else ctx.lineTo(X(p.x), Y(p.y));
    }
    ctx.stroke();
  }
}

function sparkline(canvas, closes, w = 88, h = 24) {
  if (!closes || closes.length < 2) return;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = w * dpr; canvas.height = h * dpr;
  canvas.style.width = w + "px"; canvas.style.height = h + "px";
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const min = Math.min(...closes), max = Math.max(...closes);
  const X = (i) => (i / (closes.length - 1)) * (w - 2) + 1;
  const Y = (v) => 2 + (1 - (v - min) / (max - min || 1)) * (h - 4);
  // Deliberately NOT coloured by direction. This sparkline spans a month while
  // the CHG% beside it is the day, so colouring both left every row saying two
  // things at once: NIFTY down 0.5% on the day in red, next to a green line
  // because the month was up. The column header names the period; the line
  // carries shape, and CHG% is the only thing on the row allowed to carry
  // direction.
  ctx.strokeStyle = "rgba(255, 166, 43, 0.75)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  closes.forEach((v, i) => (i === 0 ? ctx.moveTo(X(i), Y(v)) : ctx.lineTo(X(i), Y(v))));
  ctx.stroke();
}

/* ---------- state / routing ---------- */

const state = {
  view: "pulse", symbol: "NIFTY", chartPeriod: "6mo",
  chartType: "candles", chartInterval: "1d", chartIndicators: [],
  timers: new Map(), tickStore: new Map(),
  // `feedClaim` is what the server said the feed IS (kite | demo | none | null).
  // `lastTickAt` is what we have actually SEEN. The badge is derived from both,
  // because the server stamps live=true when the ticker constructs, not when a
  // tick arrives: a dead token used to show a pulsing green LIVE all session
  // next to a tick counter stuck on zero.
  feedClaim: null, feedReason: "", eod: null, tickCount: 0, lastTickAt: null,
  // Declared, not implied. It is read in three places but was only ever
  // assigned by ws.onopen/onclose, so before the first socket event it was
  // undefined and worked purely because undefined is falsy.
  wsDown: false,
  // Rolling print log for the tape, newest first. Bounded: a full session at
  // index tick rates is hundreds of thousands of prints, and an unbounded
  // array is a memory leak with a tidy name.
  tape: [], tapeMax: 500,
  // Spot at the moment the book was last fully marked, so the delta P&L
  // between polls is measured from a known point rather than from nothing.
  markSpot: new Map(),
  // Tick routing. The server auto-subscribes the watchlist (autoSubs, from
  // the hello); on top of that the CURRENT view may subscribe its own symbol
  // (viewSub). One extra symbol at a time, released on view switch, so the
  // feed streams exactly what is being looked at.
  autoSubs: new Set(), viewSub: null,
  wsName: null,      // active named workspace layout
};
// Keyed and idempotent: re-registering the same key is a no-op, so a render
// function that reschedules itself can no longer double the interval count
// on every tick. clearTimers() on view switch is still the only teardown.
function addTimer(key, fn, ms) {
  if (state.timers.has(key)) return state.timers.get(key);
  const id = setInterval(fn, ms);
  state.timers.set(key, id);
  return id;
}
function clearTimers() { state.timers.forEach(clearInterval); state.timers.clear(); }

// Anything a view attaches OUTSIDE its own DOM has to be taken back, because
// show() only clears timers, charts and main.innerHTML. A listener on
// `document` survives the view that made it: renderChain's ticket dismiss
// added one on every visit and they all kept firing forever.
//
// Deliberately shaped like addTimer so there is one lifecycle idea in this
// file, not two. Forgetting to call it leaves today's behaviour rather than
// breaking the view, which matters with 19 render functions and no tests.
const _teardowns = [];
function onTeardown(fn) { _teardowns.push(fn); }
function runTeardowns() {
  while (_teardowns.length) {
    // One bad teardown must not strand the rest, or a single throw leaks
    // everything registered after it.
    try { _teardowns.pop()(); } catch (e) { console.warn("teardown failed", e); }
  }
}

/* Attach a listener that dies with the view. Same arguments as
   addEventListener, so a leaking call site is fixed by adding one word. */
function onView(target, type, handler, opts) {
  target.addEventListener(type, handler, opts);
  onTeardown(() => target.removeEventListener(type, handler, opts));
}

const VIEWS = [
  // Core workflow only. Every analysis tool lives behind ANL - the rail
  // used to list 22 screens with the hub duplicating half of them, which
  // is two navigations disagreeing about the same product.
  { id: "pulse",     code: "PLS", label: "Pulse" },
  { id: "analyse",   code: "ANL", label: "Analyse" },
  { id: "chart",     code: "CHT", label: "Chart" },
  { id: "chain",     code: "OPT", label: "Chain" },
  { id: "tape",      code: "TPE", label: "Tape" },
  { id: "portfolio", code: "PRT", label: "Folio" },
  { id: "alerts",    code: "ALR", label: "Alerts" },
  { id: "lab",       code: "LAB", label: "Lab" },
  { id: "optlab",    code: "OPTL", label: "Options lab" },
  { id: "forward",   code: "FWD", label: "Forward runs" },
  { id: "datastore", code: "DTA", label: "Store" },
];

function buildRail() {
  // v3: the rail's codes live in the command bar as chips; the rail itself
  // is retired by CSS (--rail-w: 0). Muscle memory carries over: same codes,
  // same order, one row instead of one column.
  const host = $("#cl-codes");
  if (!host) return;
  VIEWS.forEach((v) => {
    const b = elv("button", "cl-code", v.code);
    b.id = `rail-${v.id}`;
    b.title = `${v.label}`;
    b.onclick = () => show(v.id);
    host.appendChild(b);
  });
}

/* ---------- routing --------------------------------------------------------
   The URL is a PROJECTION of state, never a second copy of it. show() stays
   the only thing that renders and gains exactly one new job: after folding
   params into state, it writes the address bar. hashchange reads the address
   bar and calls show() with that write suppressed.

   That ordering is the whole safety argument. Every existing caller of show()
   keeps working untouched, including the three inline onclick attributes in
   generated HTML, and there is only ever one path that renders. A design
   where the rail wrote the hash and the hash drove the rail would give two
   independent entry points that can double-render, in a file with no tests.

   Deliberately view + symbol only. Per-view modifiers (chart period, chain
   expiry, payoff strategy, quant tab) are where the breakage risk lives and
   they are worth roughly a fifth of the value. */

// Exchange tickers, not free text: M&M, BAJAJ-AUTO and ^NSEI must pass, and a
// hash someone typed by hand must not reach state.symbol unchecked.
const SYM_RE = /^[\^A-Z0-9][A-Z0-9._&^=:-]{0,23}$/;

// Views that take a symbol. The rest refuse one, so #/tape/RELIANCE does not
// quietly set the global symbol as a side effect of a malformed link.
const SYMBOL_VIEWS = new Set([
  "chart", "chain", "payoff", "iv", "volume", "news", "backtest",
  "viz", "mlstudio", "brief", "oicharts", "oieod", "lab", "optlab",
]);

let _routing = false;   // true while show() is being driven BY the hash

function hashFor(viewId, symbol) {
  return SYMBOL_VIEWS.has(viewId) && symbol ? `#/${viewId}/${symbol}` : `#/${viewId}`;
}

function parseHash() {
  const raw = (location.hash || "").replace(/^#\/?/, "");
  if (!raw) return null;
  const [viewId, sym] = raw.split("/");
  if (!viewId || !RENDER[viewId]) return null;          // unknown view: ignore
  // A symbol only survives if this view actually takes one. SYMBOL_VIEWS was
  // being consulted when WRITING the hash but not when reading it, so
  // #/tape/RELIANCE set the global symbol as a side effect of a malformed
  // link and the next chain you opened was silently the wrong instrument.
  if (!SYMBOL_VIEWS.has(viewId)) return { viewId, symbol: "" };
  const symbol = sym ? decodeURIComponent(sym).toUpperCase() : "";
  return { viewId, symbol: SYM_RE.test(symbol) ? symbol : "" };
}

function syncHash() {
  const want = hashFor(state.view, state.symbol);
  if (location.hash === want) return;
  // replaceState, not assignment: a 60s auto-refresh or a repaint must not
  // stack history entries you then have to press Back through.
  history.replaceState(null, "", want);
}

/* The view's live subscription. Symbol views watching something outside the
   watchlist ask the tick bus for it and give it back on leaving, so e.g. a
   RELIANCE chart gets RELIANCE prints on the tape while it is open. Forced
   on reconnect: the server forgot us, so equality with viewSub proves
   nothing about what the new connection carries. */
function syncViewSub(force = false) {
  const want = state.feedClaim !== "none" && SYMBOL_VIEWS.has(state.view) && state.symbol
    && !state.autoSubs.has(state.symbol) ? state.symbol : null;
  if (!force && want === state.viewSub) return;
  if (ws && ws.readyState === 1) {
    if (state.viewSub && state.viewSub !== want) {
      ws.send(JSON.stringify({ op: "unsub", symbols: [state.viewSub] }));
    }
    if (want) ws.send(JSON.stringify({ op: "sub", symbols: [want] }));
  }
  state.viewSub = want;
}

function show(viewId, params = {}) {
  clearTimers();
  runTeardowns();
  destroyCharts();
  vizDispose();
  state.view = viewId;
  if (params.symbol && SYM_RE.test(String(params.symbol).toUpperCase())) {
    state.symbol = String(params.symbol).toUpperCase();
  }
  syncViewSub();
  document.querySelectorAll(".rail-btn, .cl-code").forEach((b) => b.classList.remove("active"));
  // A view without its own rail button belongs to the Analyse hub: light
  // ANL so the rail still says where you are.
  const btn = $(`#rail-${viewId}`) || (ANL_VIEWS.has(viewId) ? $("#rail-analyse") : null);
  if (btn) btn.classList.add("active");
  const main = $("#main");
  main.innerHTML = "";
  const view = elv("div", "view");
  main.appendChild(view);
  if (!_routing) syncHash();
  if (!Object.hasOwn(RENDER, viewId)) {
    view.innerHTML = `<div class="empty" style="padding:24px">${esc(String(viewId).toUpperCase())} is not in this edition.</div>`;
    return;
  }
  RENDER[viewId](view, params);
}

// Back, forward, and a hash someone edited or pasted. Suppressed while it is
// this handler doing the driving, so the write above cannot loop.
window.addEventListener("keydown", (e) => {
  // 915's Shift+W reflex: jump to the workspace, focus the add-widget box.
  if (e.shiftKey && (e.key === "W" || e.key === "w")
      && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || "")) {
    e.preventDefault();
    if (state.view !== "workspace") show("workspace");
    setTimeout(() => $("#ws-add-type")?.focus(), 350);
  }
});

window.addEventListener("hashchange", () => {
  const r = parseHash();
  if (!r) return;
  if (r.viewId === state.view && (!r.symbol || r.symbol === state.symbol)) return;
  _routing = true;
  try { show(r.viewId, r.symbol ? { symbol: r.symbol } : {}); }
  finally { _routing = false; }
});
window.show = show;

/* Wisdom for the wait: short, famous, attributed. Shown one at a time
   under the loader - decoration with provenance, like everything else. */
const LOAD_QUOTES = [
  ["Be fearful when others are greedy, and greedy when others are fearful.", "Warren Buffett"],
  ["The big money is not in the buying and selling, but in the waiting.", "Charlie Munger"],
  ["It's not whether you're right or wrong, but how much you make when right.", "George Soros"],
  ["Losers average losers.", "Paul Tudor Jones"],
  ["The trend is your friend until the end when it bends.", "Ed Seykota"],
  ["Risk comes from not knowing what you're doing.", "Warren Buffett"],
  ["We're right 50.75 percent of the time. You can make billions that way.", "Robert Mercer, Renaissance"],
  ["Markets can remain irrational longer than you can remain solvent.", "attr. John Maynard Keynes"],
  ["The four most dangerous words in investing: this time it's different.", "Sir John Templeton"],
  ["Know what you own, and know why you own it.", "Peter Lynch"],
  ["Being too far ahead of your time is indistinguishable from being wrong.", "Howard Marks"],
  ["It never was my thinking that made the big money for me. It was my sitting.", "Jesse Livermore"],
  ["Whenever you find yourself on the side of the majority, pause and reflect.", "Mark Twain"],
  ["If you're not willing to react with equanimity to a 50% decline, you deserve the result.", "Charlie Munger"],
  ["Amateurs want to be right. Professionals want to make money.", "trading floor proverb"],
  ["All of humanity's problems stem from man's inability to sit quietly in a room.", "Blaise Pascal"],
];

// One quote per ~18s window, however often loaders repaint - progress
// polling was re-rolling the wisdom every 3.5s, which is not how wisdom works.
let _loadQuote = { at: 0, pick: LOAD_QUOTES[0] };
const loading = (msg = "loading") => {
  if (Date.now() - _loadQuote.at > 18000) {
    _loadQuote = { at: Date.now(),
                   pick: LOAD_QUOTES[Math.floor(Math.random() * LOAD_QUOTES.length)] };
  }
  const [q, who] = _loadQuote.pick;
  return `
  <div class="loading">
    <span class="load-candles">${Array.from({ length: 9 }, (_, i) =>
      `<i style="animation-delay:${(i * 0.11).toFixed(2)}s"></i>`).join("")}</span>
    <span class="load-msg">${msg}</span>
    <span class="load-quote">"${q}" <b>— ${who}</b></span>
  </div>`;
};

/* ---------- SAVED COLUMN VIEWS (COLS) ----------
   Which columns a table shows, named and reusable. Koyfin's idea, taken
   whole: every table below used to have its <th> text and its <td> template
   welded into one literal, so "I never look at IV" was not expressible.

   Four rules this block exists to keep, all of them house rules:

   1. A column the user has not chosen is NOT BUILT. There is no display:none
      anywhere in here. Hiding a rendered cell would mean the browser holds a
      number the screen denies, which is the same lie as a fabricated one told
      backwards, and it is also how a "hidden" column silently becomes stale.
   2. Every cell renders a dash when its value is missing. A blank <td> reads
      as a rendering fault and gets "fixed"; "—" reads as absence. Pinned over
      an all-nulls fixture by tests/colview_render_test.js.
   3. Column ORDER is the registry's, never the user's click order. The chain
      reads calls | strike | puts and a view that put P·OI left of the strike
      would not be a preference, it would be unreadable. The picker says so.
   4. The identity column (`locked`) cannot be dropped. Numbers with nothing
      to attach them to are not a narrower table, they are a worse one.

   TABLE_COLS is the RENDERER half of a pair. The other half is TABLES in
   src/shunkan/server/columns.py, which validates what gets persisted. Two
   registries that disagree about one product is this repo's most repeated
   bug (git 39df03b, a45f6d7), so ids, labels, order and defaults are pinned
   together by tests/test_column_views.py::test_the_two_column_registries_agree.

   LIFT BOUNDARY: tests/colview_render_test.js slices app.js between
   `const COLVIEW_LIFT_START = true;` and `const COLVIEW_LIFT_END = true;` and
   runs the shipped renderers, so editing a cell here breaks that test rather
   than drifting away from a re-typed copy. Both markers are deliberate, not
   whatever declaration happened to sit next door — net_render_test.js ended
   up swallowing three unrelated renderers by anchoring on a neighbour.
   Everything between them is compiled inside that sandbox, where only the
   identifiers the test injects exist. */

const COLVIEW_LIFT_START = true;

// Width of an OI bar. Never NaN: a missing OI is a dash in the number cell,
// and a bar of no width, not a bar of width "NaN%" which renders full-bleed.
const cvBar = (v, max) => `${(((Number(v) || 0) / (max || 1)) * 100).toFixed(2)}%`;
// A ΔOI cell. Suppressed wholesale on a modelled chain: synthetic.py invents
// the flow, so a green +4.2K there would be a number about nothing.
const cvDOI = (v, modelled) =>
  modelled || v === null || v === undefined
    ? `<td class="faint">—</td>`
    : `<td class="${cls(v)}">${fmt.compact(v)}</td>`;
const cvIV = (v) => `<td>${v ? (v * 100).toFixed(1) : "—"}</td>`;
const cvTxt = (v, extra = "") => `<td class="txt ${extra}">${esc(v || "—")}</td>`;
// Rupees with a symbol only when there is a number to put it in front of:
// "₹—" is a currency sign attached to nothing.
const cvRs = (v, d = 0) => (v === null || v === undefined ? "—" : "₹" + fmt.n(v, d));

// null is "no SMA to compare against", which is not the same claim as "below".
const cvSMA = (v) => v === null || v === undefined
  ? `<td class="faint" title="not enough history for that moving average">—</td>`
  : `<td class="${v ? "up" : "faint"}">${v ? "ABOVE" : "below"}</td>`;

const TABLE_COLS = {
  chain: {
    title: "OPTION CHAIN — STRIKES",
    locked: "strike",
    def: ["call_oi", "call_doi", "call_vol", "call_iv", "call_bid", "call_ltp",
          "strike", "put_ltp", "put_ask", "put_iv", "put_vol", "put_doi", "put_oi"],
    // /api/chain/{symbol} carries exactly these per strike and nothing else,
    // so there is no unused field to offer here.
    cols: [
      { id: "call_oi", label: "C·OI", th: `class="oi-h call"`,
        cell: (r, x) => `<td class="oi-cell call"><div class="oi-bar call" style="width:${
          cvBar(r.call.oi, x.maxC)}"></div><span class="oi-num">${fmt.compact(r.call.oi)}</span></td>` },
      { id: "call_doi", label: "C·ΔOI", cell: (r, x) => cvDOI(r.call.oi_change, x.modelled) },
      { id: "call_vol", label: "C·VOL", cell: (r) => `<td class="faint">${fmt.compact(r.call.volume)}</td>` },
      { id: "call_iv", label: "C·IV", cell: (r) => cvIV(r.call.iv) },
      { id: "call_bid", label: "C·BID", cell: (r) => `<td class="exec-px">${
          r.call.bid != null ? fmt.n(r.call.bid) : "—"}</td>` },
      { id: "call_ltp", label: "C·LTP", cell: (r) => `<td class="ltp-cell" data-right="CE" data-strike="${
          r.strike}" data-ltp="${r.call.ltp}">${fmt.n(r.call.ltp)}</td>` },
      { id: "strike", label: "STRIKE", th: `class="k-strike"`,
        cell: (r) => `<td class="k-strike${r.atm ? " amber" : ""}">${fmt.i(r.strike)}</td>` },
      { id: "put_ltp", label: "P·LTP", cell: (r) => `<td class="ltp-cell" data-right="PE" data-strike="${
          r.strike}" data-ltp="${r.put.ltp}">${fmt.n(r.put.ltp)}</td>` },
      { id: "put_ask", label: "P·ASK", cell: (r) => `<td class="exec-px">${
          r.put.ask != null ? fmt.n(r.put.ask) : "—"}</td>` },
      { id: "put_iv", label: "P·IV", cell: (r) => cvIV(r.put.iv) },
      { id: "put_vol", label: "P·VOL", cell: (r) => `<td class="faint">${fmt.compact(r.put.volume)}</td>` },
      { id: "put_doi", label: "P·ΔOI", cell: (r, x) => cvDOI(r.put.oi_change, x.modelled) },
      { id: "put_oi", label: "P·OI", th: `class="oi-h put"`,
        cell: (r, x) => `<td class="oi-cell put"><div class="oi-bar put" style="width:${
          cvBar(r.put.oi, x.maxP)}"></div><span class="oi-num">${fmt.compact(r.put.oi)}</span></td>` },
    ],
  },

  screener: {
    title: "SCREENER",
    locked: "symbol",
    // ret_1d and vol_surge are computed by run_screen and shipped by
    // /api/screen already — before this picker they were transmitted and
    // dropped. They are OFF by default so the table is byte-for-byte what it
    // was for anyone who never opens COLS.
    def: ["symbol", "price", "ret_1w", "ret_1mo", "ret_3mo", "rsi", "vol_ann",
          "from_high", "above_sma50", "above_sma200"],
    cols: [
      { id: "symbol", label: "SYMBOL", th: `class="txt"`,
        cell: (r) => `<td class="txt sym" data-scr-sym="${esc(r.symbol)}">${esc(r.symbol)}</td>` },
      { id: "price", label: "PRICE", cell: (r) => `<td>${fmt.n(r.price)}</td>` },
      { id: "ret_1d", label: "1D", cell: (r) => `<td class="${cls(r.ret_1d)}">${fmt.pct(r.ret_1d)}</td>` },
      { id: "ret_1w", label: "1W", cell: (r) => `<td class="${cls(r.ret_1w)}">${fmt.pct(r.ret_1w)}</td>` },
      { id: "ret_1mo", label: "1M", cell: (r) => `<td class="${cls(r.ret_1mo)}">${fmt.pct(r.ret_1mo)}</td>` },
      { id: "ret_3mo", label: "3M", cell: (r) => `<td class="${cls(r.ret_3mo)}">${fmt.pct(r.ret_3mo)}</td>` },
      { id: "rsi", label: "RSI", cell: (r) => `<td>${r.rsi ? r.rsi.toFixed(1) : "—"}</td>` },
      { id: "vol_ann", label: "VOL ANN",
        cell: (r) => `<td>${r.vol_ann ? (r.vol_ann * 100).toFixed(0) + "%" : "—"}</td>` },
      { id: "vol_surge", label: "VOL SURGE",
        cell: (r) => `<td class="${r.vol_surge == null ? "" : r.vol_surge >= 1 ? "up" : "faint"}">${
          r.vol_surge == null ? "—" : r.vol_surge.toFixed(2) + "×"}</td>` },
      { id: "from_high", label: "OFF HIGH", cell: (r) => `<td class="${cls(r.from_high)}">${fmt.pct(r.from_high)}</td>` },
      // A missing SMA flag is not "below". compute_metrics returns null when
      // there is not enough history, and printing "below" there would be a
      // claim about a line that was never drawn.
      { id: "above_sma50", label: "SMA50", cell: (r) => cvSMA(r.above_sma50) },
      { id: "above_sma200", label: "SMA200", cell: (r) => cvSMA(r.above_sma200) },
    ],
  },

  positions: {
    title: "PORTFOLIO — POSITIONS",
    locked: "contract",
    def: ["contract", "qty", "avg", "last", "value", "pnl"],
    cols: [
      { id: "contract", label: "CONTRACT",
        cell: (p) => `<td class="txt sym">${esc(p.label || p.symbol)}${
          p.is_short ? '<span class="tag-short">SHORT</span>' : ""}${
          p.expired ? '<span class="tag-dead">EXPIRED</span>' : ""}${
          p.settleable ? '<button class="tbtn pf-settle" style="padding:1px 7px;font-size:9px">SETTLE</button>' : ""}</td>` },
      { id: "kind", label: "KIND", th: `class="txt"`, cell: (p) => cvTxt(p.kind, "faint") },
      { id: "expiry", label: "EXPIRY", th: `class="txt"`, cell: (p) => cvTxt(p.expiry, "faint") },
      { id: "strike", label: "STRIKE", cell: (p) => `<td>${p.strike != null ? fmt.i(p.strike) : "—"}</td>` },
      { id: "qty", label: "QTY",
        cell: (p) => `<td class="${p.is_short ? "down" : "up"}">${fmt.n(p.quantity, 0)}${
          p.lot_size ? `<span class="faint"> (${fmt.n(p.quantity / p.lot_size, 0)}L)</span>` : ""}</td>` },
      { id: "lots", label: "LOTS",
        cell: (p) => p.lot_size
          ? `<td>${fmt.n(p.quantity / p.lot_size, 0)}</td>`
          : `<td class="faint" title="no lot size on this contract, so a lot count cannot be derived">—</td>` },
      { id: "avg", label: "AVG", cell: (p) => `<td>${fmt.n(p.avg_cost)}</td>` },
      { id: "last", label: "LAST", cell: (p) => `<td>${fmt.n(p.last)}</td>` },
      { id: "value", label: "VALUE", cell: (p) => `<td>${cvRs(p.market_value)}</td>` },
      { id: "pnl", label: "P&L",
        cell: (p) => `<td class="${cls(p.unrealized)}">${cvRs(p.unrealized)}</td>` },
    ],
  },

  insider: {
    title: "INSIDER DEALING — PIT REG 7",
    locked: "person",
    def: ["date", "person", "relation", "deal", "qty", "value", "shares", "stake"],
    cols: [
      { id: "date", label: "DATE", th: `class="txt"`,
        cell: (x) => `<td class="txt faint">${esc(String(x.date || "—").slice(0, 11))}</td>` },
      { id: "person", label: "PERSON", th: `class="txt"`, cell: (x) => cvTxt(x.name, "sym") },
      { id: "relation", label: "RELATION", th: `class="txt"`, cell: (x) => cvTxt(x.category, "faint") },
      { id: "deal", label: "DEAL", th: `class="txt"`,
        cell: (x) => `<td class="txt ${/buy/i.test(x.type || "") ? "up" : /sell/i.test(x.type || "") ? "down" : ""}">${
          esc(x.type || "—")}</td>` },
      // acqMode and secType ride in the same filing and were dropped before
      // this picker: an ESOP allotment and a market purchase are not the
      // same fact, and the feed distinguishes them.
      { id: "mode", label: "MODE", th: `class="txt"`, cell: (x) => cvTxt(x.mode, "faint") },
      { id: "security", label: "SECURITY", th: `class="txt"`, cell: (x) => cvTxt(x.security, "faint") },
      { id: "qty", label: "QTY", cell: (x) => `<td>${x.qty ? fmt.compact(x.qty) : "—"}</td>` },
      { id: "value", label: "VALUE", cell: (x) => `<td>${x.value ? fmt.compact(x.value) : "—"}</td>` },
      { id: "shares", label: "SHARES BEFORE→AFTER",
        cell: (x) => `<td class="faint">${x.shares_before != null && x.shares_after != null
          ? fmt.compact(x.shares_before) + " → " + fmt.compact(x.shares_after) : "—"}</td>` },
      { id: "stake", label: "STAKE",
        cell: (x) => `<td class="faint" title="${x.pct_before == null
          ? "the filing rounds this holding to 0% - the share counts are the fact" : ""}">${
          x.pct_before != null ? x.pct_before + "% → " + (x.pct_after ?? "—") + "%" : "—"}</td>` },
    ],
  },

  fund_holdings: {
    title: "SCHEME — DISCLOSED HOLDINGS",
    locked: "holding",
    def: ["holding", "symbol", "sector", "value_cr", "weight", "chg_1m"],
    cols: [
      { id: "holding", label: "HOLDING", th: `class="txt"`, cell: (h) => cvTxt(h.holding) },
      { id: "symbol", label: "SYMBOL", th: `class="txt"`,
        cell: (h) => `<td class="txt sym" ${h.symbol ? `data-sym="${esc(h.symbol)}" style="cursor:pointer"` : ""}>${
          esc(h.symbol || "—")}</td>` },
      { id: "sector", label: "SECTOR", th: `class="txt"`, cell: (h) => cvTxt(h.sector, "faint") },
      { id: "value_cr", label: "₹Cr",
        cell: (h) => `<td>${h.market_value_cr != null ? fmt.n(h.market_value_cr, 0) : "—"}</td>` },
      { id: "weight", label: "WEIGHT",
        cell: (h) => `<td>${h.weight_pct != null ? h.weight_pct.toFixed(2) + "%" : "—"}</td>` },
      { id: "chg_1m", label: "Δ1M",
        cell: (h) => `<td class="${cls(h.change_1m_pct)}">${
          h.change_1m_pct != null ? h.change_1m_pct.toFixed(2) : "—"}</td>` },
      { id: "as_of", label: "AS OF", th: `class="txt"`, cell: (h) => cvTxt(h.as_of, "faint") },
    ],
  },

  stock_holders: {
    title: "SCHEMES HOLDING A STOCK",
    locked: "scheme",
    def: ["scheme", "amc", "category", "weight", "value_cr", "chg_1m"],
    cols: [
      { id: "scheme", label: "SCHEME", th: `class="txt"`, cell: (x) => cvTxt(x.scheme, "sym") },
      { id: "amc", label: "AMC", th: `class="txt"`, cell: (x) => cvTxt(x.amc) },
      { id: "category", label: "CATEGORY", th: `class="txt"`,
        cell: (x) => `<td class="txt faint" style="font-size:10px">${esc(x.category || "—")}</td>` },
      { id: "weight", label: "WEIGHT",
        cell: (x) => `<td>${x.weight_pct != null ? x.weight_pct.toFixed(2) + "%" : "—"}</td>` },
      { id: "value_cr", label: "₹Cr",
        cell: (x) => `<td>${x.value_cr != null ? fmt.n(x.value_cr, 0) : "—"}</td>` },
      { id: "chg_1m", label: "Δ1M",
        cell: (x) => `<td class="${cls(x.change_1m_pct)}">${
          x.change_1m_pct != null ? x.change_1m_pct.toFixed(2) : "—"}</td>` },
    ],
  },
};

/* store: table -> the server's blob for it, plus `working` (the set actually
   on screen) and `dirty` (working differs from what `active` names).
   `down` is non-empty when /api/views could not be read at all. */
const COLVIEW = { store: {}, repaint: {}, down: "" };
let _cvReady = null;

function cvSpec(table) { return TABLE_COLS[table]; }

/* The columns on screen, in registry order, identity column always present. */
function colVisible(table) {
  const t = TABLE_COLS[table];
  const st = COLVIEW.store[table];
  const want = new Set((st && st.working) || t.def);
  want.add(t.locked);
  return t.cols.filter((c) => want.has(c.id));
}

/* The header ROW, not the <thead>: the option chain repaints its header in
   place inside a <thead> the shell already owns. */
function colHead(table) {
  return `<tr>${colVisible(table)
    .map((c) => `<th ${c.th || ""}>${esc(c.label)}</th>`).join("")}</tr>`;
}

function colRows(table, rows, ctx, trAttr) {
  const cs = colVisible(table);
  return (rows || []).map((r) => `<tr ${trAttr ? trAttr(r) : ""}>${
    cs.map((c) => c.cell(r, ctx || {})).join("")}</tr>`).join("");
}

function colTable(table, rows, o = {}) {
  return `<table class="tbl${o.cls ? " " + o.cls : ""}"><thead>${colHead(table)}</thead><tbody>${
    colRows(table, rows, o.ctx, o.tr)}</tbody></table>`;
}

function cvApply(table) {
  const st = COLVIEW.store[table], t = TABLE_COLS[table];
  if (!st || !t) return;
  const saved = st.active && st.views ? st.views[st.active] : null;
  st.working = (saved && saved.length ? saved : t.def).slice();
  st.dirty = false;
}

async function colviewLoad() {
  try {
    const d = await getJSON("/api/views");
    (d.tables || []).forEach((t) => {
      if (!TABLE_COLS[t.table]) return;   // a table this build cannot render
      COLVIEW.store[t.table] = t;
      cvApply(t.table);
    });
    COLVIEW.down = "";
  } catch (e) {
    // Losing the preference store is survivable; a spinner or a silently
    // wrong column set is not. Every table falls back to its shipped
    // columns, and the picker refuses to appear at all rather than offering
    // a SAVE that cannot reach disk.
    COLVIEW.down = e.message;
  }
}

/* Memoised: six tables share one round trip, and a table that renders twice
   in a session does not re-ask. */
function colviewReady() { return _cvReady || (_cvReady = colviewLoad()); }

/* An empty anchor a view can drop into any template synchronously; the
   control itself is mounted once the store has answered. */
function colviewSlot(table) { return `<span class="cv-wrap" data-cv="${table}"></span>`; }

function cvBtnLabel(table) {
  const t = TABLE_COLS[table], st = COLVIEW.store[table] || {};
  const name = st.dirty ? "UNSAVED" : st.active ? st.active.toUpperCase() : "DEFAULT";
  return `COLS ${colVisible(table).length}/${t.cols.length} · ${name}`;
}

function cvNoteHtml(table) {
  const t = TABLE_COLS[table], st = COLVIEW.store[table] || {};
  const stale = (st.stale || {})[st.active];
  const back = st.active ? esc(st.active) : "the built-in columns";
  return `${colVisible(table).length} of ${t.cols.length} columns · order is the table's,
    not your click order${st.dirty ? ` · <b class="amber">unsaved</b> — a reload returns to ${back}` : ""}${
    stale && stale.length
      ? `<br><b class="amber">this view named ${esc(stale.join(", "))}</b>, which this build no longer renders — re-save to drop ${
          stale.length > 1 ? "them" : "it"} for good`
      : ""}`;
}

function cvMenuHtml(table) {
  const t = TABLE_COLS[table], st = COLVIEW.store[table] || {};
  const on = new Set(st.working || t.def);
  const names = Object.keys(st.views || {}).sort();
  const opt = (c) => {
    const locked = c.id === t.locked;
    return `<label class="cv-opt"><input type="checkbox" data-col="${c.id}"${
      on.has(c.id) || locked ? " checked" : ""}${locked ? " disabled" : ""}>
      <span>${esc(c.label)}</span>${locked ? `<i>identifies the row</i>` : ""}</label>`;
  };
  return `<div class="cv-grp">${esc(t.title)}</div>
    <select class="in cv-sel">
      <option value="">DEFAULT — the shipped ${t.def.length} columns</option>
      ${names.map((n) => `<option value="${esc(n)}"${n === st.active ? " selected" : ""}>${
        esc(n)} (${st.views[n].length})</option>`).join("")}
    </select>
    <div class="cv-grp">COLUMNS</div>
    ${t.cols.map(opt).join("")}
    <div class="cv-note">${cvNoteHtml(table)}</div>
    <div class="cv-acts">${cvActsHtml(table)}</div>`;
}

/* SAVE and DELETE exist only when there is a named view to save over or
   delete. A greyed-out button is still an offer; a control that cannot
   succeed is not offered at all. */
function cvActsHtml(table) {
  const st = COLVIEW.store[table] || {};
  return `<button class="btn cv-saveas">SAVE AS…</button>${st.active
    ? `<button class="btn ghost cv-save">SAVE</button>
       <button class="btn ghost cv-del">DELETE</button>` : ""}`;
}

/* Repaint the table, then bring every COLS button and note back in step.
   The picker deliberately lives OUTSIDE whatever container each repaint
   rewrites, so ticking a box does not close the menu under the cursor. */
function cvSync(table) {
  const fn = COLVIEW.repaint[table];
  if (fn) fn();
  document.querySelectorAll(`[data-cv-btn="${table}"]`).forEach((b) => {
    b.textContent = cvBtnLabel(table);
  });
  document.querySelectorAll(`.cv-menu[data-cv="${table}"] .cv-note`).forEach((n) => {
    n.innerHTML = cvNoteHtml(table);
  });
}

function cvRebuild(menu, table) {
  menu.innerHTML = cvMenuHtml(table);
  cvWireMenu(menu, table);
  cvSync(table);
}

function cvWireMenu(menu, table) {
  const t = TABLE_COLS[table], st = COLVIEW.store[table];
  menu.querySelectorAll("input[data-col]").forEach((cb) => {
    cb.onchange = () => {
      const set = new Set(st.working);
      if (cb.checked) set.add(cb.dataset.col); else set.delete(cb.dataset.col);
      set.add(t.locked);
      st.working = t.cols.map((c) => c.id).filter((id) => set.has(id));
      st.dirty = true;
      cvSync(table);
    };
  });
  const sel = menu.querySelector(".cv-sel");
  if (sel) {
    sel.onchange = async () => {
      const name = sel.value || null;
      try {
        await postJSON(`/api/views/${table}/active`, { name });
        st.active = name;
        cvApply(table);
        cvRebuild(menu, table);
      } catch (e) { toast(e.message, "err"); }
    };
  }
  const saveAs = menu.querySelector(".cv-saveas");
  if (saveAs) {
    saveAs.onclick = async () => {
      const name = prompt(`Name this ${colVisible(table).length}-column view of ${t.title}`);
      if (name === null) return;
      await cvPersist(menu, table, name);
    };
  }
  const save = menu.querySelector(".cv-save");
  if (save) save.onclick = () => cvPersist(menu, table, st.active);
  const del = menu.querySelector(".cv-del");
  if (del) {
    del.onclick = async () => {
      const name = st.active;
      if (!confirm(`Delete the column view "${name}"? The table returns to its built-in columns.`)) return;
      try {
        await postJSON(`/api/views/${table}?name=${encodeURIComponent(name)}`, undefined, "DELETE");
        delete st.views[name];
        if (st.stale) delete st.stale[name];
        st.active = null;
        cvApply(table);
        cvRebuild(menu, table);
        toast(`deleted column view "${name}"`, "ok");
      } catch (e) { toast(e.message, "err"); }
    };
  }
}

/* The server, not this file, decides whether a name and a column set are
   storable — and it answers with a sentence, which is what the toast says.
   Echoing back what it accepted (the name it cleaned, the order it chose)
   rather than what was typed keeps the picker showing what is on disk. */
async function cvPersist(menu, table, name) {
  const st = COLVIEW.store[table];
  try {
    const r = await postJSON(`/api/views/${table}`, {
      name, columns: st.working,
    });
    st.views = st.views || {};
    st.views[r.name] = r.columns;
    if (st.stale) delete st.stale[r.name];
    st.active = r.name;
    cvApply(table);
    cvRebuild(menu, table);
    toast(`saved column view "${r.name}"`, "ok");
  } catch (e) { toast(e.message, "err"); }
}

/* Parented to <body> and anchored to the VIEWPORT, not to the button.
   .panel-body sets overflow-x:auto (styles.css:957) and CSS computes an
   overflow-y of visible to auto alongside it, so a menu parented inside a
   panel is clipped by that panel's own scroll box — which is invisible until
   you open the picker on a panel-hosted table and get a sliver. */
function cvToggleMenu(btn, table) {
  const already = document.querySelector(`.cv-menu[data-cv="${table}"]`);
  document.querySelectorAll(".cv-menu").forEach((m) => m.remove());
  if (already) return;                      // the button toggles

  const menu = elv("div", "cv-menu", cvMenuHtml(table));
  menu.dataset.cv = table;
  const r = btn.getBoundingClientRect();
  const W = 262;                            // must match .cv-menu width
  menu.style.left = `${Math.round(
    Math.max(Math.min(r.right - W, innerWidth - W - 8), 8))}px`;
  menu.addEventListener("click", (e) => e.stopPropagation());
  // Positioned only AFTER it is in the DOM, because its height depends on how
  // many columns the table has and cannot be known before layout. The chain
  // picker is ~430px tall; opened from a control low in the viewport it ran
  // off the bottom of the screen, and a fixed element cannot be scrolled to.
  menu.style.top = "-9999px";
  document.body.appendChild(menu);
  const h = menu.offsetHeight;
  const below = Math.round(r.bottom + 2);
  const top = (below + h <= innerHeight - 8)
    ? below
    : (r.top - h - 2 >= 8
        ? Math.round(r.top - h - 2)         // flip above the button
        : Math.max(8, innerHeight - h - 8)); // neither fits: clamp to viewport
  menu.style.top = `${top}px`;
  cvWireMenu(menu, table);

  let onScroll;                            // assigned below; close() clears it
  const close = () => {
    menu.remove();
    document.removeEventListener("click", close);
    window.removeEventListener("scroll", onScroll, true);
    window.removeEventListener("resize", close);
  };
  // A viewport-anchored menu cannot follow its button, so a PAGE scroll closes
  // it rather than leaving it hovering over an unrelated control. Scrolling
  // INSIDE it is the opposite: .cv-menu is max-height 62vh and the chain has
  // 13 columns, so reaching the lower tickboxes REQUIRES scrolling - and that
  // closed the menu, making those columns unreachable by the only gesture
  // that could get to them.
  onScroll = (e) => { if (!menu.contains(e.target)) close(); };
  setTimeout(() => {
    document.addEventListener("click", close, { once: true });
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", close);
  }, 0);
  // It lives outside the view now, so it needs telling when the view dies.
  onTeardown(close);
}

/* Mount the COLS control into the slot a view left for it, and register how
   that view repaints its table when the set changes. Await colviewReady()
   before painting rows, or the first paint shows the built-in set and then
   flips to the saved one. */
async function colviewMount(root, table, repaint) {
  await colviewReady();
  const wrap = (root || document).querySelector(`.cv-wrap[data-cv="${table}"]`);
  if (!wrap) return;                       // the view was switched away
  COLVIEW.repaint[table] = repaint;
  if (COLVIEW.down) {
    // The picker itself is NOT offered: saving would fail and selecting would
    // not survive a reload. What replaces it is the reason plus the one
    // control that can still succeed. The table below is already showing its
    // built-in columns, so nothing is missing from the screen — only the
    // ability to change them.
    wrap.innerHTML = `<span class="cv-off" title="${esc(COLVIEW.down)}">COLS UNAVAILABLE — ${
      esc(COLVIEW.down)}</span> <button class="btn ghost cv-retry">RETRY</button>`;
    wrap.querySelector(".cv-retry").onclick = () => {
      _cvReady = null;                     // drop the memo; ask once more
      colviewMount(root, table, repaint).then(() => {
        if (!COLVIEW.down && repaint) repaint();   // saved columns, at last
      });
    };
    return;
  }
  wrap.innerHTML = `<button class="btn ghost cv-btn" data-cv-btn="${table}">${cvBtnLabel(table)}</button>`;
  const btn = wrap.querySelector(".cv-btn");
  btn.onclick = (e) => { e.stopPropagation(); cvToggleMenu(btn, table); };
}

const COLVIEW_LIFT_END = true;

/* ---------- PULSE ---------- */

function pulseRow(q, sparkId) {
  const has = q.price !== undefined && q.price !== null;
  // data-chart-symbol is what the row routes on. It comes from the server via
  // denormalize_symbol rather than being derived from the display name here:
  // the old `name.replace(/\s.*/, "")` sent BANK NIFTY to "BANK", INDIA VIX to
  // "INDIA" and S&P 500 to "S&P". Delegated below, so nothing is interpolated
  // into an onclick attribute where a quote in a name would break out of it.
  return `<tr data-symbol="${esc(q.symbol || "")}" data-chart-symbol="${esc(q.chart_symbol || "")}">
    <td class="txt sym">${esc(q.name)}</td>
    <td class="px">${has ? fmt.n(q.price) : "—"}</td>
    <td class="chg ${has ? cls(q.change_pct) : "faint"}">${has ? fmt.pct(q.change_pct) : "—"}</td>
    <td class="${has ? cls(q.change) : "faint"}">${has ? fmt.n(q.change) : "—"}</td>
    <td class="faint">${has && q.day_low ? `${fmt.n(q.day_low, dp(q.day_low))}–${fmt.n(q.day_high, dp(q.day_high))}` : "—"}</td>
    <td>${sparkId ? `<canvas class="spark" id="${sparkId}"></canvas>` : ""}</td>
  </tr>`;
}

async function renderPulse(view) {
  view.innerHTML = `
    <div class="row cols-main-side">
      <div style="display:grid;gap:12px">
        ${panel({ title: `INDIA <button class="btn ghost pb-edit" data-board="india">EDIT</button>`,
                  meta: "—", id: "p-india", flush: true, body: loading("quotes") })}
        ${panel({ title: `GLOBAL <button class="btn ghost pb-edit" data-board="global">EDIT</button>`,
                  meta: "—", id: "p-global", flush: true, body: loading("quotes") })}
      </div>
      <div style="display:grid;gap:12px;align-content:start">
        ${panel({ title: `NIFTY 50 — 3M DAILY`, id: "p-mini", flush: true,
                  body: `<div class="chart-host mini" id="pulse-chart"></div>` })}
        ${panel({ title: "NEWS BIAS", id: "p-bias", body: loading("scoring headlines") })}
        ${panel({ title: "WORLD SESSIONS", id: "p-globe", flush: true, meta: "—",
                  body: `<div class="globe-host" id="globe-host">${loading("spinning up")}</div>
                         <div class="globe-strip" id="globe-strip"></div>` })}
      </div>
    </div>`;

  // Board editor: the lists are preferences, not firmware. One line per
  // instrument, "TICKER = LABEL" (label optional), saved server-side.
  const wireBoardEditors = () => {
    view.querySelectorAll(".pb-edit").forEach((btn) => {
      btn.onclick = async (ev) => {
        ev.stopPropagation();
        const key = btn.dataset.board;
        const cfg = await getJSON("/api/pulse/boards");
        const body = $(`#p-${key} .panel-body`);
        const text = cfg[key].map((r) => r.name && r.name !== r.ticker
          ? `${r.ticker} = ${r.name}` : r.ticker).join("\n");
        body.innerHTML = `
          <div style="padding:8px 12px">
            <textarea class="in pb-ta" rows="${Math.max(6, cfg[key].length + 2)}"
              spellcheck="false">${esc(text)}</textarea>
            <div style="display:flex;gap:8px;margin-top:6px;align-items:baseline">
              <button class="btn" id="pb-save-${key}">SAVE</button>
              <button class="btn ghost" id="pb-cancel-${key}">CANCEL</button>
              <span class="faint" style="font-size:10px">one per line · TICKER = LABEL · Yahoo notation (^NSEI, RELIANCE.NS, GC=F) · 1–20 rows</span>
            </div>
          </div>`;
        $(`#pb-cancel-${key}`).onclick = () => show("pulse");
        $(`#pb-save-${key}`).onclick = async () => {
          const rows = body.querySelector(".pb-ta").value.split("\n")
            .map((l) => l.trim()).filter(Boolean)
            .map((l) => {
              const [t, ...rest] = l.split("=");
              return { ticker: t.trim(), name: rest.join("=").trim() };
            });
          try {
            cfg[key] = rows;
            await postJSON("/api/pulse/boards", cfg);
            show("pulse");
          } catch (e) { toast(`boards: ${e.message}`, "err"); }
        };
      };
    });
  };
  wireBoardEditors();

  let globeHandle = null;
  const drawGlobe = async () => {
    try {
      const s = await getJSON("/api/sessions");
      const open = s.exchanges.filter((e) => e.open).map((e) => e.code);
      const gp = $("#p-globe");
      if (!gp) return;
      gp.querySelector(".panel-meta").innerHTML =
        stamp(`${open.length ? "OPEN: " + open.join(" · ") : "ALL CLOSED"} · HOLIDAYS NOT MODELED`);
      // viz3d.js loads after app.js, so the first pass used to lose the
      // race and the globe sat on "spinning up" until the NEXT 30s tick.
      // Retry the mount on a short fuse until the script lands.
      const tryMount = (tries = 0) => {
        if (globeHandle || !$("#globe-host")) return;
        if (window.Viz3D) {
          globeHandle = Viz3D.mountGlobe($("#globe-host"), s.exchanges);
        } else if (tries < 25) {
          setTimeout(() => tryMount(tries + 1), 400);
        }
      };
      if (!globeHandle) tryMount();
      else globeHandle.update(s.exchanges);
      // The 24h strip: every session window on one UTC axis, now-line in
      // amber. This is the information the globe only gestures at.
      const strip = $("#globe-strip");
      if (strip) {
        const now = new Date();
        const nowH = now.getUTCHours() + now.getUTCMinutes() / 60;
        strip.innerHTML = s.exchanges.map((ex) => `
          <div class="gs-row">
            <span class="gs-code ${ex.open ? "up" : ex.state === "lunch" ? "warn" : "faint"}">${esc(ex.code)}</span>
            <div class="gs-track">
              ${(ex.utc_windows || []).map(([a, b]) => `
                <div class="gs-win${ex.open ? " on" : ""}" style="left:${(a / 24) * 100}%;width:${((b - a) / 24) * 100}%"></div>`).join("")}
              <div class="gs-now" style="left:${(nowH / 24) * 100}%"></div>
            </div>
            <span class="gs-time faint">${esc(ex.local_time)}</span>
          </div>`).join("")
          + `<div class="gs-axis"><span>00 UTC</span><span>06</span><span>12</span><span>18</span><span>24</span></div>`;
      }
    } catch { /* globe is a bonus — pulse tables stay primary */ }
  };
  drawGlobe();
  addTimer("pulse:globe", drawGlobe, 30000);

  const paintBoards = (data, live) => {
    for (const [key, pid] of [["india", "p-india"], ["global", "p-global"]]) {
      const p = $(`#${pid}`);
      if (!p) return;
      // A snapshot says how old it is; only a live paint claims freshness.
      p.querySelector(".panel-meta").innerHTML = live
        ? stamp("REST 12s + WS TICKS")
        : ageStamp(data.as_of) + ' <span class="faint">· REFRESHING</span>';
      p.querySelector(".panel-body").innerHTML = `
        <table class="tbl"><thead><tr>
          <th>INSTRUMENT</th><th>LAST</th><th>CHG%</th><th>CHG</th><th>DAY RANGE</th><th>1M</th>
        </tr></thead><tbody>
          ${data[key].map((q, i) => pulseRow(q, `${key}-spark-${i}`)).join("")}
        </tbody></table>`;
    }
  };

  // Cold start used to sit on spinners for the ~20s the live quote fan-out
  // takes. Paint the last real snapshot immediately, aged honestly, while the
  // live fetch runs. 404 just means no snapshot yet, which is fine.
  getJSON("/api/pulse?cached=1")
    .then((snap) => { if (state.view === "pulse" && !state.pulseLive) paintBoards(snap, false); })
    .catch(() => {});

  const drawQuotes = async () => {
    try {
      const data = await getJSON("/api/pulse");
      state.pulseLive = true;
      paintBoards(data, true);
      // sparklines (cached server-side)
      for (const [key] of [["india"], ["global"]]) {
        const syms = (key === "india")
          ? ["NIFTY", "BANKNIFTY", "SENSEX", "INDIAVIX", "USDINR"]
          : ["^GSPC", "^IXIC", "^DJI", "^FTSE", "^GDAXI", "^N225", "^HSI", "BZ=F", "GC=F", "^TNX"];
        getJSON(`/api/sparks?symbols=${encodeURIComponent(syms.join(","))}`).then((sp) => {
          syms.forEach((s, i) => {
            const c = $(`#${key}-spark-${i}`);
            const closes = sp[s.toUpperCase()];
            if (c && closes) sparkline(c, closes);
          });
        }).catch(() => {});
      }
    } catch (e) { toast(`Pulse: ${e.message}`, "err"); }
  };

  const drawMini = async () => {
    try {
      const d = await getJSON(`/api/history/NIFTY?period=3mo`);
      const host = $("#pulse-chart");
      if (!host) return;
      host.innerHTML = "";
      const chart = mkChart(host, { timeScale: { visible: false }, rightPriceScale: { visible: true } });
      const s = chart.addSeries(LWC.CandlestickSeries, {
        upColor: "#2ebd85", downColor: "#f1564b",
        wickUpColor: "#2ebd85", wickDownColor: "#f1564b", borderVisible: false,
      });
      s.setData(d.candles);
      // autoSize lays out a frame later — fit after that, or candles bunch right
      requestAnimationFrame(() => chart.timeScale().fitContent());
    } catch {}
  };

  const drawBias = async () => {
    try {
      const news = await getJSON("/api/news?limit=20");
      const b = news.bias;
      const p = $("#p-bias");
      if (!p) return;
      const klass = b.label.includes("bullish") ? "up" : b.label.includes("bearish") ? "down" : "dim";
      p.querySelector(".panel-meta").innerHTML = stamp("FEED LAG 5–15M");
      p.querySelector(".panel-body").innerHTML = `
        <div style="display:flex;gap:10px;align-items:baseline;flex-wrap:wrap">
          <span class="${klass}" style="font-size:17px;font-weight:700">${b.label.toUpperCase()}</span>
          <span class="mono dim">${b.score >= 0 ? "+" : ""}${b.score.toFixed(2)}</span>
          <span class="faint" style="font-size:10px">${b.n_items} headlines · 6h half-life decay</span>
        </div>
        ${b.gap_call ? `<div class="dim" style="margin-top:6px;font-size:11px">${b.gap_call}</div>` : ""}
        <div style="margin-top:8px"><span class="badge" style="cursor:pointer" onclick="show('news')">OPEN NWS →</span></div>`;
    } catch {
      const p = $("#p-bias");
      if (p) p.querySelector(".panel-body").innerHTML = `<div class="empty">news feed unavailable</div>`;
    }
  };

  // Delegated on the view root rather than per-row: the rows are replaced on
  // every 12s repaint, so per-row handlers would be re-bound constantly. The
  // view root is destroyed by show(), so this needs no teardown.
  view.addEventListener("click", (ev) => {
    const row = ev.target.closest("tr[data-chart-symbol]");
    const sym = row && row.dataset.chartSymbol;
    if (sym) show("chart", { symbol: sym });
  });

  drawQuotes(); drawMini(); drawBias();
  addTimer("pulse:quotes", drawQuotes, 12000);
  addTimer("pulse:bias", drawBias, 60000);
}

/* ---------- CHART ---------- */

let CHART_CAT = null;            // /api/chart/catalog, fetched once
const CHART_INTERVALS = ["1m", "5m", "15m", "1h", "1d", "1wk", "1mo"];
const CHART_PERIODS = ["5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y"];
// Providers cap how far back each intraday interval reaches (Yahoo: ~7d of
// 1m, ~60d of 5m/15m, ~2y of 1h). A restored 5m config next to a 6mo period
// asked for data nobody serves and the chart opened onto an error. Clamp the
// period to the interval's reach instead of letting the combo fail.
const INTERVAL_MAX_PERIOD = { "1m": "5d", "5m": "1mo", "15m": "1mo", "1h": "1y" };
function clampChartSpan() {
  // Coarse candles with a short window is a handful of bars pretending to
  // be a chart: floor weekly at 1y and monthly at 5y.
  const FLOOR = { "1wk": "1y", "1mo": "5y" };
  const floor = FLOOR[state.chartInterval];
  if (floor && CHART_PERIODS.indexOf(state.chartPeriod) < CHART_PERIODS.indexOf(floor)) {
    state.chartPeriod = floor;
  }
  const cap = INTERVAL_MAX_PERIOD[state.chartInterval];
  if (!cap) return;
  if (CHART_PERIODS.indexOf(state.chartPeriod) > CHART_PERIODS.indexOf(cap)) {
    state.chartPeriod = cap;
  }
}

function _dropChart(ch) {
  if (!ch) return;
  try { ch.remove(); } catch {}
  const i = liveCharts.indexOf(ch);
  if (i >= 0) liveCharts.splice(i, 1);
}

async function renderChart(view) {
  const sym = state.symbol;
  state.chartType ||= "candles";
  state.chartInterval ||= "1d";
  state.chartIndicators ||= [];
  state.chartDrawings ||= [];
  if (!CHART_CAT) {
    try { CHART_CAT = (await getJSON("/api/chart/catalog")).indicators; }
    catch { CHART_CAT = {}; }
  }
  // Per-symbol saved config (best-effort) overrides session defaults. A
  // symbol WITHOUT a config opens on daily candles: the previous symbol's
  // interval used to leak across (click S&P from the pulse after browsing
  // NIFTY monthlies and you got a monthly S&P chart nobody asked for).
  try {
    const cfg = await getJSON(`/api/chart/config/${sym}`);
    if (cfg.type) state.chartType = cfg.type;
    state.chartInterval = cfg.interval || "1d";
    if (Array.isArray(cfg.indicators)) state.chartIndicators = cfg.indicators;
    state.chartDrawings = Array.isArray(cfg.drawings) ? cfg.drawings : [];
  } catch { state.chartDrawings = []; state.chartInterval = "1d"; }
  clampChartSpan();

  view.innerHTML = panel({
    title: `CHART — <span class="hl">${sym}</span>`, id: "chart-panel", flush: true,
    meta: chartControls(sym),
    body: `<div class="chart-indbar" id="chart-indbar"></div>
      <div class="chart-wrap">
        <div class="chart-tools" id="chart-tools"></div>
        <div class="chart-legend" id="chart-legend"></div>
        <div class="chart-host tall" id="chart-main">${loading("candles")}</div>
      </div>
      <div id="chart-insight"></div>
      <div class="shn-drawer">
        <div class="shn-head">
          <span class="shn-title">⟨/⟩ SHUN SCRIPT</span>
          <select id="shn-tpl" class="viz-select">
            <option value="">templates…</option>
            <option value="ema_cross">EMA crossover strategy</option>
            <option value="rsi_reversion">RSI mean reversion</option>
            <option value="bb_fade">Bollinger band fade</option>
            <option value="overlay_only">Overlays only (no strategy)</option>
          </select>
          <button class="viz-mini run" id="shn-run">RUN ▶</button>
          <button class="viz-mini" id="shn-lab" title="Save this script as a Lab model and score it there, gate and all">OPEN IN LAB ▸</button>
          <span class="faint" id="shn-note">a preview on the chart's bars, not gated: score it in the Lab · each run is counted as a look</span>
        </div>
        <div class="shn-ask" id="shn-ask" hidden></div>
        <textarea id="shn-code" class="shn-code" rows="7" spellcheck="false"
          placeholder="fast = ema(close, 12)&#10;slow = ema(close, 26)&#10;plot(fast, color='amber')&#10;plot(slow, color='blue')&#10;long_when(cross_above(fast, slow))&#10;short_when(cross_below(fast, slow))"></textarea>
        <div id="shn-out"></div>
      </div>`,
  });
  wireChartControls();
  renderIndBar();
  renderDrawTools();
  wireShnDrawer();
  await loadChart();
}

const SHN_TEMPLATES = {
  ema_cross: `fast = ema(close, 12)\nslow = ema(close, 26)\nplot(fast, color="amber", title="EMA 12")\nplot(slow, color="blue", title="EMA 26")\nlong_when(cross_above(fast, slow))\nshort_when(cross_below(fast, slow))`,
  rsi_reversion: `r = rsi(close, 14)\nplot(sma(close, 20), color="gray", title="SMA 20")\nlong_when(r < 30)\nexit_when(r > 55)`,
  bb_fade: `upper = bb_upper(close, 20, 2)\nlower = bb_lower(close, 20, 2)\nplot(upper, color="red", title="BB upper")\nplot(lower, color="green", title="BB lower")\nlong_when(close < lower)\nshort_when(close > upper)\nexit_when(cross_above(close, sma(close, 20)) or cross_below(close, sma(close, 20)))`,
  overlay_only: `plot(ema(close, 21), color="amber", title="EMA 21")\nplot(vwap(), color="blue", title="VWAP")\nplot(highest(high, 20), color="gray", title="20d high")`,
};

function wireShnDrawer() {
  const code = $("#shn-code");
  if (state.shnCode) code.value = state.shnCode;
  code.addEventListener("input", () => { state.shnCode = code.value; });
  $("#shn-tpl").onchange = (e) => {
    if (SHN_TEMPLATES[e.target.value]) {
      code.value = SHN_TEMPLATES[e.target.value];
      state.shnCode = code.value;
    }
  };
  $("#shn-run").onclick = runShnScript;
  $("#shn-lab").onclick = shnToLab;
  code.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") runShnScript();
  });
}

const SHN_HYP = /^\s*#\s*hypothesis\s*:\s*\S/im;

function shnToLab() {
  const code = $("#shn-code").value.trim(), ask = $("#shn-ask");
  if (!code) { $("#shn-out").innerHTML = `<div class="empty">Write a script or pick a template first.</div>`; return; }
  const sym = state.symbol, has = SHN_HYP.test(code);
  const base = `chart_${String(sym).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "")}`.slice(0, 36);
  const notes = [state.chartInterval !== "1d" ? `the Lab is daily-only: it scores this on daily bars, not ${esc(state.chartInterval)}` : "",
    /short_when\s*\(/.test(code) ? "the Lab is long/flat: short entries are not taken" : ""].filter(Boolean);
  ask.hidden = false;
  ask.innerHTML = `<span class="faint">MODEL</span><input class="in" id="shn-ask-name" value="${esc(base)}" size="18" spellcheck="false">
    ${has ? "" : `<span class="faint">HYPOTHESIS</span><input class="in" id="shn-ask-hyp" size="52" spellcheck="false" placeholder="what should happen on ${esc(sym)}, written before the run">`}
    <button class="viz-mini run" id="shn-ask-go">SAVE TO LAB ▸</button><button class="viz-mini" id="shn-ask-no">CANCEL</button>
    <span class="faint" id="shn-ask-msg">${has ? "" : "the Lab refuses a model without a written hypothesis"}${notes.length ? `${has ? "" : " · "}${notes.join(" · ")}` : ""}</span>`;
  const go = async () => {
    const name = $("#shn-ask-name").value.trim(), hyp = has ? "" : ($("#shn-ask-hyp").value || "").trim(), msg = $("#shn-ask-msg");
    if (!/^[a-z0-9_]{1,40}$/.test(name)) { msg.textContent = "model name: 1 to 40 lowercase letters, digits or _"; return; }
    if (!has && !hyp) { msg.textContent = "write the hypothesis first: what should happen, before you see the result"; return; }
    try {
      const have = (await getJSON("/api/lab/models")).models || [];
      if (have.some((m) => m.name === name)) { msg.textContent = `models/${name}.shn exists; pick another name`; return; }
      await postJSON(`/api/lab/models/${encodeURIComponent(name)}`, { code: has ? code : `# hypothesis: ${hyp}\n${code}\n` }, "PUT");
    } catch (e) { msg.textContent = `not saved: ${e.message}`; return; }
    show("lab", { symbol: sym, model: name });
  };
  $("#shn-ask-go").onclick = go;
  $("#shn-ask-no").onclick = () => { ask.hidden = true; ask.innerHTML = ""; };
  ask.querySelectorAll("input").forEach((i) => i.addEventListener("keydown", (e) => { e.stopPropagation(); if (e.key === "Enter") go(); }));
  ($("#shn-ask-hyp") || $("#shn-ask-name")).focus();
}

async function runShnScript() {
  const code = $("#shn-code").value.trim();
  const out = $("#shn-out");
  if (!code) { out.innerHTML = `<div class="empty">Write a script or pick a template.</div>`; return; }
  const btn = $("#shn-run");
  btn.disabled = true; btn.textContent = "RUNNING…";
  try {
    const d = await postJSON("/api/script/run", {
      symbol: state.symbol, code,
      period: state.chartPeriod, interval: state.chartInterval,
    });
    if (!d.ok) {
      out.innerHTML = `<div class="shn-err">✕ ${d.error}</div>`;
      return;
    }
    // replace previous script overlays
    for (const s of _shnSeries) { try { _chartObj.removeSeries(s); } catch {} }
    _shnSeries = [];
    if (_chartObj) {
      for (const p of d.plots) {
        const s = _chartObj.addSeries(LWC.LineSeries, {
          color: p.color, lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false,
        });
        s.setData(linePts(p.points));
        _shnSeries.push(s);
      }
      if (d.markers && _mainSeries && typeof LWC.createSeriesMarkers === "function") {
        LWC.createSeriesMarkers(_mainSeries, d.markers.map((m) => ({
          time: m.time, position: m.dir > 0 ? "belowBar" : "aboveBar",
          color: m.dir > 0 ? "#2ebd85" : m.dir < 0 ? "#f1564b" : "#9aa1b0",
          shape: m.dir > 0 ? "arrowUp" : m.dir < 0 ? "arrowDown" : "circle",
          text: m.dir > 0 ? "L" : m.dir < 0 ? "S" : "X",
        })));
      }
    }
    const bt = d.backtest;
    out.innerHTML = `${synthBanner(d)}
      <div class="shn-metrics">
        <span>${d.plots.length} plot${d.plots.length === 1 ? "" : "s"} · ${d.bars} bars · ${d.elapsed_ms.toFixed(1)}ms</span>
        ${bt ? `
          <span class="${bt.metrics.total_return >= 0 ? "up" : "down"}">RET ${fmt.pct(bt.metrics.total_return)}</span>
          <span>SHARPE ${bt.metrics.sharpe.toFixed(2)}</span>
          <span class="down">MAXDD ${fmt.pct(bt.metrics.max_drawdown)}</span>
          <span>TRADES ${fmt.i(bt.metrics.num_trades)}</span>
          <span class="faint">RUN ${fmt.i((d.trials || {}).n || 1)} ON ${esc(d.symbol)}${ledgerRestart(d.trials) ? " · " + ledgerRestart(d.trials).toUpperCase() : ""} · NOT GATED: OPEN IN LAB TO SCORE IT</span>
          ${iM(bt.prov, "SCRIPT BACKTEST")}` : `<span class="faint">no strategy verbs — overlays only</span>`}
      </div>`;
  } catch (e) {
    out.innerHTML = `<div class="shn-err">✕ ${e.message}</div>`;
  } finally {
    btn.disabled = false; btn.textContent = "RUN ▶";
  }
}

const DRAW_TOOLS = [
  { id: "cursor", label: "⌖", title: "Cursor / pan" },
  { id: "trend", label: "╱", title: "Trendline" },
  { id: "horiz", label: "─", title: "Horizontal line" },
  { id: "rect", label: "▭", title: "Rectangle / zone" },
  { id: "fib", label: "𝄜", title: "Fibonacci retracement" },
];
let _drawTool = "cursor";

function renderDrawTools() {
  const bar = $("#chart-tools");
  if (!bar) return;
  bar.innerHTML = DRAW_TOOLS.map((t) =>
    `<button class="draw-tool ${t.id === _drawTool ? "active" : ""}" data-tool="${t.id}"
      title="${t.title}">${t.label}</button>`).join("") +
    `<button class="draw-tool" id="draw-undo" title="Undo last">↶</button>
     <button class="draw-tool" id="draw-clear" title="Clear all">🗑</button>`;
  bar.querySelectorAll("[data-tool]").forEach((b) => {
    b.onclick = () => {
      _drawTool = b.dataset.tool;
      renderDrawTools();
      _drawLayer?.setTool(_drawTool);
    };
  });
  $("#draw-undo").onclick = () => _drawLayer?.undo();
  $("#draw-clear").onclick = () => _drawLayer?.clear();
}

function chartControls(sym) {
  const sel = (id, opts, val) => `<select class="in" id="${id}">${opts.map((o) =>
    `<option ${o === val ? "selected" : ""}>${o}</option>`).join("")}</select>`;
  return `<span class="controls">
    <input class="in" id="chart-sym" value="${sym}" size="8">
    ${sel("chart-interval", CHART_INTERVALS, state.chartInterval)}
    ${sel("chart-period", CHART_PERIODS, state.chartPeriod)}
    <select class="in" id="chart-type">
      ${["candles", "line", "area"].map((t) =>
        `<option value="${t}" ${t === state.chartType ? "selected" : ""}>${t.toUpperCase()}</option>`).join("")}
    </select>
    <button class="btn ghost" id="chart-ind-btn">+ INDICATOR</button>
    <button class="btn ghost" id="chart-lab" title="Open the Lab on this symbol with a new model draft">TEST A MODEL</button>
    <button class="btn" id="chart-go">LOAD</button></span>`;
}

function wireChartControls() {
  $("#chart-go").onclick = () => {
    state.chartPeriod = $("#chart-period").value;
    state.chartInterval = $("#chart-interval").value;
    show("chart", { symbol: $("#chart-sym").value });
  };
  $("#chart-sym").onkeydown = (e) => { if (e.key === "Enter") $("#chart-go").click(); };
  $("#chart-interval").onchange = () => {
    state.chartInterval = $("#chart-interval").value;
    clampChartSpan();
    const per = $("#chart-period");
    if (per && per.value !== state.chartPeriod) per.value = state.chartPeriod;
    saveChartConfig(); loadChart();
  };
  $("#chart-period").onchange = () => {
    state.chartPeriod = $("#chart-period").value; loadChart();
  };
  $("#chart-type").onchange = () => {
    state.chartType = $("#chart-type").value; saveChartConfig(); loadChart();
  };
  $("#chart-ind-btn").onclick = (e) => { e.stopPropagation(); toggleIndMenu(); };
  $("#chart-lab").onclick = () => {
    if (state.chartInterval !== "1d") toast(`The Lab is daily-only: it tests ${$("#chart-sym").value.toUpperCase()} on daily bars, not ${state.chartInterval}`);
    show("lab", { symbol: $("#chart-sym").value, draft: true });
  };
}

function toggleIndMenu() {
  const existing = $("#chart-ind-menu");
  if (existing) { existing.remove(); return; }
  const groups = { price: [], lower: [] };
  for (const [kind, m] of Object.entries(CHART_CAT)) groups[m.pane]?.push([kind, m]);
  const row = (kind, m) => `<button class="ind-opt" data-kind="${kind}" data-period="${m.default || 0}">
    ${m.label}${m.period ? ` (${m.default})` : ""}</button>`;
  const menu = elv("div", "chart-ind-menu");
  menu.id = "chart-ind-menu";
  menu.innerHTML = `<div class="ind-grp">OVERLAYS</div>${groups.price.map(([k, m]) => row(k, m)).join("")}
    <div class="ind-grp">OSCILLATORS</div>${groups.lower.map(([k, m]) => row(k, m)).join("")}`;
  $("#chart-panel").appendChild(menu);
  menu.querySelectorAll(".ind-opt").forEach((b) => {
    b.onclick = () => {
      const spec = `${b.dataset.kind.toLowerCase()}:${b.dataset.period}`;
      if (!state.chartIndicators.includes(spec)) state.chartIndicators.push(spec);
      menu.remove(); renderIndBar(); saveChartConfig(); loadChart();
    };
  });
  setTimeout(() => document.addEventListener("click", function close() {
    menu.remove(); document.removeEventListener("click", close);
  }, { once: true }), 0);
}

function renderIndBar() {
  const bar = $("#chart-indbar");
  if (!bar) return;
  if (!state.chartIndicators.length) {
    bar.innerHTML = `<span class="faint">No indicators — click + INDICATOR to overlay SMA/EMA/Bollinger/VWAP or add RSI/MACD/ATR panes.</span>`;
    return;
  }
  bar.innerHTML = state.chartIndicators.map((spec, i) => {
    const [kind, p] = spec.split(":");
    const m = CHART_CAT[kind.toUpperCase()] || { label: kind };
    return `<span class="chip ind-chip">${m.label}${m.period && +p ? " " + p : ""}
      <span class="chip-x" data-i="${i}">✕</span></span>`;
  }).join("");
  bar.querySelectorAll(".chip-x").forEach((x) => {
    x.onclick = () => {
      state.chartIndicators.splice(+x.dataset.i, 1);
      renderIndBar(); saveChartConfig(); loadChart();
    };
  });
}

function saveChartConfig() {
  postJSON(`/api/chart/config/${state.symbol}`, {
    type: state.chartType, interval: state.chartInterval,
    indicators: state.chartIndicators, drawings: state.chartDrawings,
  }).catch(() => {});
}

let _chartObj = null;
let _mainSeries = null;
let _shnSeries = [];
async function loadChart() {
  const host = $("#chart-main");
  if (!host) return;
  const sym = state.symbol;
  const q = `period=${state.chartPeriod}&interval=${state.chartInterval}`;
  // Named, because a typo'd symbol spins for ~5s before the provider gives
  // up - the wait should at least say what it is waiting for.
  host.innerHTML = loading(`${esc(sym)} ${state.chartInterval} candles`);
  try {
    const specs = state.chartIndicators.join(",");
    const [data, ind] = await Promise.all([
      getJSON(`/api/history/${sym}?${q}`),
      specs ? getJSON(`/api/chart/indicators/${sym}?${q}&specs=${specs}`)
        : Promise.resolve({ indicators: [] }),
    ]);
    host.innerHTML = "";
    drawChartView(host, data, ind.indicators);
    $("#chart-panel .panel-meta .upd")?.remove();
    const head = $("#chart-panel .panel-meta");
    if (head && !$("#chart-stamp")) {
      head.insertAdjacentHTML("afterbegin",
        `<span id="chart-stamp" class="faint" style="margin-right:8px">${data.candles.length} bars · ${fmt.ist()}</span>`);
    } else if ($("#chart-stamp")) {
      $("#chart-stamp").textContent = `${data.candles.length} bars · ${fmt.ist()}`;
    }
    const c = data.candles, last = c[c.length - 1], first = c[0];
    $("#chart-insight").innerHTML = insightBlock([
      { what: `${fmt.pct(last.close / first.close - 1)} over ${state.chartPeriod} (${state.chartInterval})`,
        why: `close ${fmt.n(first.close)} → ${fmt.n(last.close)}` },
    ]);
  } catch (e) {
    host.innerHTML = `<div class="empty">${e.message}</div>`;
  }
}

function drawChartView(host, data, indicators) {
  _dropChart(_chartObj);
  _shnSeries = [];
  const chart = mkChart(host);
  _chartObj = chart;
  const c = data.candles;
  const legendSeries = [];

  // Main price series by type.
  let main;
  if (state.chartType === "line") {
    main = chart.addSeries(LWC.LineSeries, { color: "#f0a826", lineWidth: 2 });
    main.setData(c.map((x) => ({ time: x.time, value: x.close })));
  } else if (state.chartType === "area") {
    main = chart.addSeries(LWC.AreaSeries, {
      lineColor: "#f0a826", topColor: "rgba(240,168,38,0.30)", bottomColor: "rgba(240,168,38,0.02)",
      lineWidth: 2,
    });
    main.setData(c.map((x) => ({ time: x.time, value: x.close })));
  } else {
    main = chart.addSeries(LWC.CandlestickSeries, {
      upColor: "#2ebd85", downColor: "#f1564b",
      wickUpColor: "#2ebd85", wickDownColor: "#f1564b", borderVisible: false,
    });
    main.setData(c);
  }

  _mainSeries = main;

  // Volume overlay on the price pane.
  const vol = chart.addSeries(LWC.HistogramSeries, {
    priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false,
  });
  chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.86, bottom: 0 } });
  vol.setData(data.volume);

  // Indicators: price-pane overlays, oscillators each in their own pane.
  let paneIdx = 1;
  for (const ind of indicators) {
    if (ind.pane === "price") {
      for (const ln of ind.lines) {
        const s = chart.addSeries(LWC.LineSeries, {
          color: ln.color, lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false,
        });
        s.setData(ln.data);
        legendSeries.push({ label: ln.title, color: ln.color, series: s });
      }
    } else {
      const p = paneIdx++;
      let first = null;
      for (const ln of ind.lines) {
        const s = chart.addSeries(LWC.LineSeries, {
          color: ln.color, lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false,
        }, p);
        s.setData(ln.data);
        legendSeries.push({ label: ln.title, color: ln.color, series: s });
        first ||= s;
      }
      if (ind.hist) {
        const h = chart.addSeries(LWC.HistogramSeries, { priceLineVisible: false, lastValueVisible: false }, p);
        h.setData(ind.hist.map((d) => ({ time: d.time, value: d.value,
          color: d.value >= 0 ? "rgba(46,189,133,0.5)" : "rgba(241,86,75,0.5)" })));
      }
      for (const g of (ind.guides || [])) {
        first?.createPriceLine({ price: g, color: "rgba(154,161,176,0.4)", lineWidth: 1,
          lineStyle: 2, axisLabelVisible: true, title: String(g) });
      }
      try {
        const panes = chart.panes();
        panes[0]?.setStretchFactor?.(3);
        panes[p]?.setStretchFactor?.(1);
      } catch {}
    }
  }
  chart.timeScale().fitContent();

  // Crosshair legend: OHLC of the hovered bar + each overlay/oscillator value.
  const legend = $("#chart-legend");
  const fmtOHLC = (b) => `O <b>${fmt.n(b.open)}</b> H <b>${fmt.n(b.high)}</b> L <b>${fmt.n(b.low)}</b> C <b>${fmt.n(b.close)}</b>`;
  const baseLegend = () => {
    const last = c[c.length - 1];
    legend.innerHTML = `<span class="lg-sym">${state.symbol}</span> · ${state.chartInterval} · ` +
      (state.chartType === "candles" ? fmtOHLC(last) : `C <b>${fmt.n(last.close)}</b>`);
  };
  baseLegend();
  chart.subscribeCrosshairMove((param) => {
    if (!param.time || !param.seriesData?.size) { baseLegend(); return; }
    const bar = param.seriesData.get(main);
    let html = `<span class="lg-sym">${state.symbol}</span> · ${state.chartInterval} · `;
    html += bar ? (bar.open !== undefined ? fmtOHLC(bar) : `C <b>${fmt.n(bar.value)}</b>`) : "";
    for (const ls of legendSeries) {
      const d = param.seriesData.get(ls.series);
      if (d && d.value !== undefined)
        html += `  <span style="color:${ls.color}">${ls.label} ${fmt.n(d.value)}</span>`;
    }
    legend.innerHTML = html;
  });

  // Drawing layer (trendlines / levels / zones / fib) on an overlay canvas.
  if (_drawLayer) { _drawLayer.destroy(); _drawLayer = null; }
  _drawLayer = createDrawingLayer($(".chart-wrap"), chart, main);
  _drawLayer.setTool(_drawTool);
}

let _drawLayer = null;

function createDrawingLayer(wrap, chart, series) {
  const canvas = elv("canvas", "chart-draw-canvas");
  wrap.appendChild(canvas);
  const ctx = canvas.getContext("2d");
  const drawings = state.chartDrawings;  // shared reference, persisted via config
  let tool = "cursor", pending = null, mouse = null;
  const FIB = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];

  const ts = () => chart.timeScale();
  const toXY = (a) => {
    const x = ts().timeToCoordinate(a.time), y = series.priceToCoordinate(a.price);
    return (x === null || y === null) ? null : { x, y };
  };
  const fromXY = (x, y) => {
    const time = ts().coordinateToTime(x), price = series.coordinateToPrice(y);
    return (time === null || price === null) ? null : { time, price };
  };

  function resize() {
    const dpr = window.devicePixelRatio || 1;
    const w = wrap.clientWidth, h = wrap.clientHeight;
    canvas.width = w * dpr; canvas.height = h * dpr;
    canvas.style.width = w + "px"; canvas.style.height = h + "px";
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    redraw();
  }

  function seg(a, b, color, width = 1.5, dash = []) {
    ctx.save(); ctx.strokeStyle = color; ctx.lineWidth = width; ctx.setLineDash(dash);
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke(); ctx.restore();
  }
  function tag(x, y, text, color) {
    ctx.save(); ctx.fillStyle = color; ctx.font = "10px ui-monospace,monospace";
    ctx.fillText(text, x, y); ctx.restore();
  }

  function renderOne(d) {
    if (d.kind === "horiz") {
      const y = series.priceToCoordinate(d.price);
      if (y === null) return;
      seg({ x: 0, y }, { x: canvas.clientWidth, y }, "#f0a826", 1.2, [4, 3]);
      tag(6, y - 3, fmt.n(d.price), "#f0a826");
      return;
    }
    const a = toXY(d.a), b = toXY(d.b);
    if (!a || !b) return;
    if (d.kind === "trend") seg(a, b, "#58a6ff", 1.8);
    else if (d.kind === "rect") {
      ctx.save(); ctx.fillStyle = "rgba(88,166,255,0.10)";
      ctx.strokeStyle = "rgba(88,166,255,0.7)"; ctx.lineWidth = 1;
      ctx.fillRect(a.x, a.y, b.x - a.x, b.y - a.y);
      ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y); ctx.restore();
    } else if (d.kind === "fib") {
      const x0 = Math.min(a.x, b.x), x1 = Math.max(a.x, b.x);
      for (const lv of FIB) {
        const price = d.a.price + (d.b.price - d.a.price) * lv;
        const y = series.priceToCoordinate(price);
        if (y === null) continue;
        seg({ x: x0, y }, { x: x1, y }, "rgba(188,140,255,0.8)", 1, lv === 0 || lv === 1 ? [] : [3, 3]);
        tag(x1 + 4, y + 3, `${(lv * 100).toFixed(1)}% ${fmt.n(price)}`, "rgba(188,140,255,0.9)");
      }
    }
  }

  function redraw() {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    drawings.forEach(renderOne);
    if (pending && mouse) {
      const a = toXY(pending);
      if (a) {
        if (tool === "rect") {
          ctx.save(); ctx.strokeStyle = "rgba(88,166,255,0.5)"; ctx.setLineDash([4, 3]);
          ctx.strokeRect(a.x, a.y, mouse.x - a.x, mouse.y - a.y); ctx.restore();
        } else seg(a, mouse, "rgba(154,161,176,0.7)", 1.2, [4, 3]);
      }
    }
  }

  canvas.onmousedown = (e) => {
    if (tool === "cursor") return;
    const r = canvas.getBoundingClientRect();
    const x = e.clientX - r.left, y = e.clientY - r.top;
    if (tool === "horiz") {
      const p = series.coordinateToPrice(y);
      if (p !== null) { drawings.push({ kind: "horiz", price: p }); commit(); }
      return;
    }
    const pt = fromXY(x, y);
    if (!pt) return;
    if (!pending) { pending = pt; mouse = { x, y }; }
    else { drawings.push({ kind: tool, a: pending, b: pt }); pending = null; commit(); }
  };
  canvas.onmousemove = (e) => {
    if (tool === "cursor" || !pending) return;
    const r = canvas.getBoundingClientRect();
    mouse = { x: e.clientX - r.left, y: e.clientY - r.top };
    redraw();
  };

  function commit() { mouse = null; redraw(); saveChartConfig(); }
  const rangeSub = () => redraw();
  ts().subscribeVisibleLogicalRangeChange(rangeSub);
  const ro = new ResizeObserver(resize); ro.observe(wrap);
  resize();

  return {
    setTool(t) {
      tool = t; pending = null; mouse = null;
      canvas.style.pointerEvents = t === "cursor" ? "none" : "auto";
      canvas.style.cursor = t === "cursor" ? "default" : "crosshair";
      redraw();
    },
    undo() { drawings.pop(); commit(); },
    clear() { drawings.length = 0; commit(); },
    destroy() {
      try { ts().unsubscribeVisibleLogicalRangeChange(rangeSub); } catch {}
      ro.disconnect(); canvas.remove();
    },
  };
}

/* ---------- OPTION CHAIN ----------
   The shell is built once and every refresh repaints only the strike rows it
   owns. Re-rendering the whole view on the timer flashed a spinner, reset the
   strike scroll, wiped a half-typed symbol and leaked one chart plus six
   provenance entries per minute. */

/* A modelled chain invents OI, ΔOI and volume — and the API still labels that
   fabricated oi_change "source-provided (NSE prev-day)". Reads derived from
   invented flow are suppressed, not merely labelled. */
const isModelledChain = (source) => /^(synthetic|model)/i.test(source || "");

function renderChain(view, params = {}) {
  const sym = state.symbol;
  const on = params.on || "";  // a stored bhavcopy session to replay
  let expiry = "";      // "" = let the server pick the front month
  let expiryKey = "";   // rebuild the <select> only when the ladder changes
  let strikeKey = "";   // re-centre the ATM row only when the strikes change
  let painted = false;
  let straddleChart = null, straddleSeries = null;

  view.innerHTML = `
    <div class="sym-band" id="sym-band">
      <span class="sb-name">${esc(sym)}</span>
      <span class="sb-px" id="sb-px">—</span>
      <span class="sb-chg" id="sb-chg">—</span>
      <span class="sb-ohlc faint" id="sb-ohlc"></span>
      <span class="sb-right">
        <select class="in" id="chain-exp"></select>
        <span class="badge" id="chain-dte">—</span>
        <span class="faint">LOT <b id="cv-lot">—</b></span>
        <span class="badge" id="chain-src">—</span>
        <input class="in" id="chain-sym" value="${esc(sym)}" size="7">
        <button class="btn" id="chain-go">LOAD</button>
      </span>
    </div>
    <div class="sym-sub faint"><span id="chain-doi">—</span><button class="imark" data-prov="chain:doi" title="How is this number computed?" style="display:none">i</button> <span id="chain-upd">LOADING…</span></div>
    <div class="chain-desk">
      <div class="desk-left">
        ${panel({ title: `STRIKES <span class="badge" id="chain-win">—</span>`, id: "chain-strikes", flush: true,
          meta: colviewSlot("chain"),
          body: `<div class="tbl-scroll" id="chain-scroll">
            <table class="tbl chain-tbl"><thead id="chain-head">${colHead("chain")}</thead><tbody id="chain-rows">
              <tr><td colspan="${TABLE_COLS.chain.cols.length}">${loading("chain")}</td></tr>
            </tbody></table></div>
          <div class="insight">
            <div class="insight-title">INSIGHT</div>
            <div class="insight-item"><span class="marker">▸</span>
              <span><span class="what" id="ci-bias-w">—</span><button class="imark" data-prov="chain:bias" title="How is this number computed?" style="display:none">i</button>
                <span class="why" id="ci-bias-y"></span></span></div>
            <div class="insight-item"><span class="marker">▸</span>
              <span><span class="what" id="ci-move-w">—</span> <span class="why" id="ci-move-y"></span></span></div>
            <div class="insight-item" id="ci-unusual" style="display:none"><span class="marker">▸</span>
              <span><span class="what" id="ci-unusual-w"></span> <span class="why" id="ci-unusual-y"></span></span></div>
          </div>` })}
      </div>
      <div class="desk-right">
        ${panel({ title: "CHAIN ANALYTICS", id: "dk-analytics", flush: true, meta: "", body: `
          <div class="dk-rows">
            <div class="dk-row"><span>SPOT</span><b id="cv-spot">—</b></div>
            <div class="dk-row"><span>PCR OI<button class="imark" data-prov="chain:pcr" title="How is this number computed?" style="display:none">i</button></span><b id="cv-pcr">—</b></div>
            <div class="dk-row"><span>MAX PAIN<button class="imark" data-prov="chain:maxpain" title="How is this number computed?" style="display:none">i</button></span><b class="amber" id="cv-mp">—</b></div>
            <div class="dk-row"><span>ATM IV<button class="imark" data-prov="chain:atmiv" title="How is this number computed?" style="display:none">i</button></span><b id="cv-iv">—</b></div>
            <div class="dk-row"><span>EXP MOVE<button class="imark" data-prov="chain:move" title="How is this number computed?" style="display:none">i</button></span><b id="cv-move">—</b></div>
            <div class="dk-row"><span>OI SUPPORT</span><b class="amber" id="cv-sup">—</b></div>
            <div class="dk-row"><span>OI RESIST</span><b class="amber" id="cv-res">—</b></div>
            <div class="dk-row"><span>STRADDLE</span><b id="cv-str">—</b></div>
            <div class="dk-row"><span>EXPIRY</span><b id="cv-exp">—</b></div>
            <div class="dk-row"><span>IV RANK</span><b id="cv-rank">—</b></div>
          </div>` })}
        <div id="chain-straddle" style="display:contents"></div>
        ${panel({ title: "BOOK RISK — NET", id: "dk-risk", flush: true,
          meta: `<span id="dk-risk-meta">—</span>`, body: `
          <div class="risk-grid" id="dk-risk-grid">${loading("book")}</div>` })}
        ${panel({ title: "TAPE", id: "dk-tape", flush: true,
          meta: `<span class="faint">UPTICK / DOWNTICK · NEWEST FIRST</span>`, body: `
          <div class="tape-mini" id="dk-tape-rows">${loading("ticks")}</div>` })}
      </div>
    </div>`;

  const symIn = $("#chain-sym"), expSel = $("#chain-exp");
  $("#chain-go").onclick = () => show("chain", { symbol: symIn.value });
  symIn.onkeydown = (e) => { if (e.key === "Enter") $("#chain-go").click(); };

  // Symbol band: a live tick while the feed is LIVE, otherwise the last
  // settled daily close with its date and source, otherwise a dash and why.
  const paintBand = async () => {
    const tick = feedState() === "LIVE" ? state.tickStore.get(sym) : null;
    const live = tick && tick.prev_close ? tick : null;
    let d = null, why = "";
    if (!live) {
      try {
        d = await getJSON(`/api/eod/${encodeURIComponent(TICK_TO_PULSE[sym] || `${sym}.NS`)}`);
      } catch (e) { why = e.message; }
      if (!document.body.contains(view)) return;
    }
    const el = $("#sb-chg");
    if (!live && !d) {
      $("#sb-px").textContent = "—";
      el.textContent = "—";
      el.className = "sb-chg";
      $("#sb-ohlc").textContent = `no end-of-day close: ${why}`;
      return;
    }
    const px = live ? live.ltp : d.close;
    const { chg, text } = dayMove(px, live ? live.prev_close : d.prev_close);
    $("#sb-px").textContent = fmt.n(px);
    el.textContent = text;
    el.className = `sb-chg ${cls(chg)}`;
    $("#sb-ohlc").textContent = live
      ? `LIVE TICK ${fmt.ist(live._at).slice(0, 8)}`
      : `CLOSE ${d.date} · O ${fmt.n(d.open)} H ${fmt.n(d.high)} L ${fmt.n(d.low)} · ${d.source}`;
  };
  paintBand();
  addTimer("chain:band", paintBand, 15000);

  // IV RANK from the local capture archive - honest counter until 20 days.
  (async () => {
    try {
      const r = await getJSON(`/api/iv/${sym}`);
      const k = r.iv_rank_local || {};
      $("#cv-rank").textContent = k.available
        ? `${(k.rank * 100).toFixed(0)}% · ${k.days_captured}d`
        : `${k.days_captured ?? 0} / ${k.days_required ?? 20}d`;
    } catch { /* stays dashed */ }
  })();

  // Book risk: net greeks + SPAN, from the paper book.
  const paintRisk = async () => {
    try {
      const d = await getJSON("/api/portfolio");
      if (!document.body.contains(view)) return;
      const g = (d.risk && (d.risk.net || d.risk)) || {};
      const nPos = (d.positions || []).length;
      const span = d.margin && (d.margin.total ?? d.margin_used);
      $("#dk-risk-meta").textContent =
        `${nPos} POS${span ? ` · SPAN ₹${fmt.n(span, 0)}` : ""}`;
      const cell = (k, v, dp = 1) => `
        <div class="rk"><span>${k}</span><b class="${cls(v ?? 0)}">${v == null ? "—" : fmt.n(v, dp)}</b></div>`;
      $("#dk-risk-grid").innerHTML = nPos
        ? cell("NET DELTA", g.delta, 1) + cell("GAMMA", g.gamma, 4)
          + cell("THETA/DAY", g.theta, 0) + cell("VEGA/PT", g.vega, 0)
          + cell("RHO", g.rho, 0)
          + `<div class="rk"><span>EQUITY</span><b>${fmt.n(d.equity, 0)}</b></div>`
        : `<div class="empty" style="padding:6px 10px">flat — paper book</div>`;
    } catch { /* next pass */ }
  };
  paintRisk();
  addTimer("chain:risk", paintRisk, 30000);

  // The mini tape: the live feed's prints, newest first.
  const paintTape = () => {
    const host = $("#dk-tape-rows");
    if (!host) return;
    if (!state.tape.length) {
      host.innerHTML = `<div class="empty" style="padding:6px 10px">${esc(state.feedClaim === "none"
        ? noTicks() : "no ticks yet on this connection")}</div>`;
      return;
    }
    host.innerHTML = state.tape.slice(0, 16).map((t) => `
      <div class="tp-row">
        <span class="faint">${fmt.ist(new Date(t.at)).slice(0, 8)}</span>
        <span class="${t.dir > 0 ? "up" : t.dir < 0 ? "down" : "faint"}">${t.dir > 0 ? "▲" : t.dir < 0 ? "▼" : "·"}</span>
        <span class="tp-sym">${esc(t.symbol)}</span>
        <span>${fmt.n(t.ltp)}</span>
      </div>`).join("");
  };
  paintTape();
  addTimer("chain:tape", paintTape, 2000);
  expSel.onchange = () => { expiry = expSel.value; load(); };

  /* ⓘ marks belong to the shell; only their derivation is replaced, so the
     registry cannot grow one entry per refresh. */
  const setProv = (id, p, label) => {
    const b = $(`.imark[data-prov="${id}"]`);
    if (!p) { provRegistry.delete(id); if (b) b.style.display = "none"; return; }
    provRegistry.set(id, { ...p, label });
    if (b) b.style.display = "";
  };

  /* The strike grid. This used to cache cell references POSITIONALLY
     (tr.cells[0]..tr.cells[12]) and write into them by name every 60s, which
     is precisely why a column picker was impossible here: drop C·IV and every
     index to its right moves. Now the visible column list builds the row and
     the row is replaced whole.

     Measured cost of the change: one innerHTML per strike per refresh instead
     of ~13 textContent writes — 41 rows once a minute. The premium click is
     delegated on #chain-rows (see the listener at the end of renderChain), so
     replacing rows does not unbind the order ticket, and the old code
     destroyed any text selection in the table too. */
  const paintStrikes = (c, modelled) => {
    const rows = c.rows || [];
    const key = rows.length
      ? `${c.expiry}|${rows[0].strike}|${rows[rows.length - 1].strike}|${rows.length}` : "";
    const rebuilt = key !== strikeKey;
    strikeKey = key;
    const ctx = {
      modelled,
      maxC: Math.max(...rows.map((r) => r.call.oi), 1),
      maxP: Math.max(...rows.map((r) => r.put.oi), 1),
    };
    $("#chain-head").innerHTML = colHead("chain");
    $("#chain-rows").innerHTML = colRows("chain", rows, ctx,
      (r) => (r.atm ? `class="atm-row"` : ""));

    $("#chain-win").textContent = c.rows_total > rows.length
      ? `${rows.length} OF ${c.rows_total} STRIKES · ATM±${c.strike_window}`
      : `${rows.length} STRIKES`;

    if (rebuilt) {
      // Centre the ATM row in the strike scroller. scrollIntoView walks every
      // scrollable ancestor and would jerk `main`, so scroll the box itself.
      // Not on a column change: the strike key is unchanged there, and a
      // scroll jump under the cursor while ticking boxes is disorienting.
      const atm = $("#chain-rows tr.atm-row");
      const box = $("#chain-scroll");
      if (atm && box) {
        box.scrollTop = Math.max(atm.offsetTop - (box.clientHeight - atm.offsetHeight) / 2, 0);
      }
    }
  };

  const paint = (c) => {
    const a = c.analytics, pv = c.prov || {};
    const modelled = isModelledChain(c.source);
    const exps = c.expiries && c.expiries.length ? c.expiries : [c.expiry];
    // Both dates read in IST: the expiry is an NSE trading date, so a
    // UTC-based diff is a day out after 18:30 IST.
    const istToday = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
    const dteOf = (d) => Math.round((Date.parse(d) - Date.parse(istToday)) / 86400000);

    const src = $("#chain-src");
    src.textContent = modelled ? `MODELLED · ${c.source.toUpperCase()}`
      : c.basis === "eod" ? `${c.source.toUpperCase()} · NOT LIVE` : c.source.toUpperCase();
    src.className = modelled ? "badge amb" : "badge bull";
    src.title = (c.source_trail || []).join("\n") || c.source;
    const dte = dteOf(c.expiry);
    const dteEl = $("#chain-dte");
    dteEl.textContent = dte === 0 ? "EXPIRY TODAY" : dte < 0 ? "EXPIRED" : `${dte} DTE`;
    dteEl.className = dte <= 1 ? "badge amb" : "badge";

    const ladder = exps.join(",");
    if (ladder !== expiryKey) {
      expiryKey = ladder;
      expSel.innerHTML = exps.map((e) => `<option value="${e}">${e} · ${dteOf(e)}D</option>`).join("");
    }
    expSel.value = c.expiry;
    $("#chain-upd").innerHTML = ageStamp(c.as_of) + ' <span class="faint">· AUTO 60s</span>';

    $("#cv-spot").textContent = fmt.n(c.spot);
    $("#cv-pcr").textContent = a.pcr_oi.toFixed(2);
    $("#cv-mp").textContent = fmt.i(a.max_pain);
    $("#cv-iv").textContent = a.atm_iv ? (a.atm_iv * 100).toFixed(1) + "%" : "—";
    $("#cv-move").textContent = `±${(a.expected_move_pct * 100).toFixed(1)}%`;
    $("#cv-sup").textContent = fmt.i(a.support);
    $("#cv-res").textContent = fmt.i(a.resistance);
    $("#cv-str").textContent = fmt.i(a.straddle_price);
    $("#cv-exp").textContent = c.expiry;
    $("#cv-lot").textContent = c.lot_size;
    setProv("chain:pcr", pv.pcr_oi, "PCR");
    setProv("chain:maxpain", pv.max_pain, "MAX PAIN");
    setProv("chain:atmiv", pv.atm_iv, "ATM IV");
    setProv("chain:move", pv.expected_move_pct, "EXPECTED MOVE");
    setProv("chain:bias", pv.bias, "POSITIONING BIAS");
    setProv("chain:doi", modelled ? null : pv.delta_oi, "ΔOI");

    $("#ci-bias-w").textContent = `Positioning: ${a.bias.toUpperCase()}`;
    $("#ci-bias-y").textContent = a.bias_reason ? `— ${a.bias_reason}` : "";
    $("#ci-move-w").textContent =
      `Implied move ±${(a.expected_move_pct * 100).toFixed(1)}% by ${c.expiry}`;
    $("#ci-move-y").textContent =
      `— ATM straddle ${fmt.i(a.straddle_price)} / spot ${fmt.i(c.spot)} — the market's own range estimate`;
    // Unusual activity is volume vs OI; on a modelled chain both are invented
    // (synthetic.py:73-75 plants two volume spikes so the detector finds something).
    const un = modelled ? [] : (a.unusual || []).slice(0, 3);
    $("#ci-unusual").style.display = un.length ? "" : "none";
    if (un.length) {
      $("#ci-unusual-w").textContent =
        `Unusual activity: ${un.map((u) => `${u.side} ${fmt.i(u.strike)}`).join(", ")}`;
      $("#ci-unusual-y").textContent =
        `— volume ${un.map((u) => u.ratio.toFixed(1) + "×").join(", ")} of OI — fresh positioning, not rollover`;
    }

    paintStrikes(c, modelled);
    $("#chain-doi").innerHTML = modelled
      ? `<span class="amber">ΔOI + UNUSUAL SUPPRESSED — MODELLED CHAIN</span>`
      : stamp(`ΔOI BASIS: ${c.delta_oi_basis.toUpperCase()}`);

    painted = true;

    // Straddle chart from today's REAL captured snapshots (>=2 needed).
    const sd = c.straddle_today || [];
    const host = $("#chain-straddle");
    if (sd.length >= 2) {
      const fresh = !straddleSeries;
      if (fresh) {
        host.innerHTML = panel({ title: "ATM STRADDLE — TODAY", id: "chain-str", flush: true,
          meta: `<span id="chain-str-meta">—</span>`,
          body: `<div class="chart-host mini" id="straddle-chart"></div>` });
        straddleChart = mkChart($("#straddle-chart"));
        straddleSeries = straddleChart.addSeries(LWC.LineSeries, { color: "#f0a826", lineWidth: 2 });
      }
      straddleSeries.setData(sd.map((s) => ({ time: s.time, value: s.value })));
      $("#chain-str-meta").innerHTML =
        stamp(`${sd.length} LOCAL SNAPSHOTS · CAPTURED EVERY ~10 MIN MARKET HOURS`);
      if (fresh) requestAnimationFrame(() => straddleChart.timeScale().fitContent());
    } else if (straddleSeries) {
      // mkChart handed this one to destroyCharts(); drop it by hand so an
      // expiry with no captured snapshots leaves no live chart behind.
      _dropChart(straddleChart);
      straddleChart = straddleSeries = null;
      host.innerHTML = "";
    }
  };

  // -- order ticket ---------------------------------------------------------
  // Click a premium to book that leg. Desk habits: it opens on SELL for an
  // option (premium selling is the default intent), S/B flip the side, digits
  // set lots, Enter books, Esc closes. Never a market order behind your back —
  // it books at the printed premium, which is what you just clicked.
  let ticket = null, last = null;
  const closeTicket = () => { ticket?.el.remove(); ticket = null; };

  const openTicket = (cell, chain) => {
    closeTicket();
    const right = cell.dataset.right;
    const strike = Number(cell.dataset.strike);
    const px = Number(cell.dataset.ltp);
    if (!Number.isFinite(px) || px <= 0) return toast("no premium on that strike", "err");

    const el = elv("div", "ticket");
    const label = `${chain.symbol} ${chain.expiry} ${fmt.i(strike)} ${right}`;
    let side = "SELL", lots = 1;
    const draw = () => {
      const lotTxt = chain.lot_size ? `${lots} LOT (${lots * chain.lot_size})` : `${lots} (no lot size)`;
      el.innerHTML = `
        <div class="ticket-head">${esc(label)}</div>
        <div class="ticket-row">
          <button class="tk-side ${side === "BUY" ? "on-buy" : ""}" data-side="BUY">BUY</button>
          <button class="tk-side ${side === "SELL" ? "on-sell" : ""}" data-side="SELL">SELL</button>
          <span class="tk-lots">${lotTxt}</span>
          <span class="tk-px">@ ${fmt.n(px)}</span>
        </div>
        <div class="ticket-foot">
          <span>${side === "SELL" ? "premium received" : "premium paid"}
            ${chain.lot_size ? `<b>${fmt.n(px * lots * chain.lot_size)}</b>` : "—"}</span>
          <span class="tk-keys">${chain.lot_size
            ? "S/B side · 1-9 lots · ↵ book · esc"
            : "no lot size — cannot book"}</span>
        </div>`;
      el.querySelectorAll(".tk-side").forEach((b) => {
        b.onclick = () => { side = b.dataset.side; draw(); };
      });
    };
    draw();

    const book = async () => {
      if (!chain.lot_size) {
        return toast(
          `No lot size for ${chain.symbol} — cannot size in lots. `
          + `Reconnect a source that names the contract lot.`, "err");
      }
      try {
        const r = await postJSON("/api/portfolio/trade", {
          side, symbol: chain.symbol, kind: right, expiry: chain.expiry,
          strike, lot_size: chain.lot_size, lots, price: px,
        });
        toast(`${side} ${r.label} x${r.quantity} @ ${fmt.n(r.price)}`, "ok");
        closeTicket();
      } catch (e) { toast(e.message, "err"); }
    };

    el.tabIndex = 0;
    el.onkeydown = (ev) => {
      if (ev.key === "Escape") return closeTicket();
      if (ev.key === "Enter") return book();
      if (ev.key.toLowerCase() === "s") { side = "SELL"; return draw(); }
      if (ev.key.toLowerCase() === "b") { side = "BUY"; return draw(); }
      if (/^[1-9]$/.test(ev.key)) { lots = Number(ev.key); return draw(); }
    };
    const box = cell.getBoundingClientRect();
    el.style.top = `${box.bottom + 4}px`;
    el.style.left = `${Math.min(box.left, innerWidth - 260)}px`;
    document.body.appendChild(el);
    el.focus();
    ticket = { el };
  };

  const load = async () => {
    try {
      // The saved column set must be known before the first paint, or the
      // grid shows 13 columns and then visibly loses the ones you dropped.
      // colviewReady() never rejects, so it cannot turn a live chain into
      // the refusal below.
      await colviewReady();
      const q = [expiry && `expiry=${expiry}`, on && `on=${on}`].filter(Boolean).join("&");
      const c = await getJSON(`/api/chain/${sym}${q ? `?${q}` : ""}`);
      if (!document.body.contains(view)) return;  // view switched mid-flight
      paint(c);
      last = c;
    } catch (e) {
      // A failed poll must never wipe the last good table.
      $("#chain-upd").innerHTML = `<span class="down">REFRESH FAILED ${fmt.ist()}</span>`;
      if (painted) return;  // a failed poll must never wipe the last good table
      const trail = (e.detail && e.detail.source_trail) || [];
      $("#chain-rows").innerHTML = `<tr><td colspan="${TABLE_COLS.chain.cols.length}">
        <div class="refusal">
          <div class="refusal-head">NO OPTION CHAIN</div>
          <p>Shunkan will not show a modelled book in place of one it could not
             source — every number below the chain would inherit the label.</p>
          ${trail.length ? `<ul class="refusal-trail">${
            trail.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>`
            : `<p class="refusal-why">${esc(e.message)}</p>`}
          <button class="tbtn" id="chain-retry">RETRY</button>
        </div></td></tr>`;
      const retry = $("#chain-retry");
      if (retry) retry.onclick = load;
    }
  };
  load();
  addTimer("chain:refresh", load, 60000);

  // Delegated on the tbody, which outlives every row replacement.
  $("#chain-rows").addEventListener("click", (ev) => {
    const cell = ev.target.closest(".ltp-cell");
    if (cell && last) openTicket(cell, last);
  });
  // Repaints the strikes only. Re-running paint() would re-stamp provenance
  // and re-fit the straddle chart for a question that was only about columns.
  // The <thead> above is painted synchronously, BEFORE the saved views have
  // loaded, so it shows the built-in 13 columns while the COLS button already
  // reads "3/13". Repainting the header on mount - not only after a
  // successful chain load - keeps the two agreeing even while /api/chain is
  // still in flight or has failed outright.
  colviewReady().then(() => {
    const head = $("#chain-head");
    if (head) head.innerHTML = colHead("chain");
  });
  colviewMount(view, "chain", () => {
    if (last) paintStrikes(last, isModelledChain(last.source));
  });
  onView(document, "mousedown", (ev) => {
    if (ticket && !ticket.el.contains(ev.target) && !ev.target.closest(".ltp-cell")) {
      closeTicket();
    }
  });
}

/* ---------- PAYOFF ---------- */

const STRAT_LIST = ["iron_condor", "iron_fly", "short_straddle", "long_straddle",
  "short_strangle", "long_strangle", "bull_call_spread", "bear_put_spread"];

async function renderPayoff(view, params) {
  const sym = state.symbol;
  const strat = params.strategy || "iron_condor";
  view.innerHTML = panel({
    title: `STRATEGY PAYOFF — <span class="hl">${sym}</span>`, id: "pay-panel", flush: true,
    meta: `<span class="controls">
      <input class="in" id="pay-sym" value="${sym}" size="7">
      <select class="in" id="pay-strat">${STRAT_LIST.map((s) =>
        `<option ${s === strat ? "selected" : ""}>${s}</option>`).join("")}</select>
      <input class="in" id="pay-legs" placeholder="+23200CE,-23400CE" size="18">
      <button class="btn" id="pay-go">BUILD</button></span>`,
    body: loading("pricing"),
  });
  $("#pay-go").onclick = () => loadPayoff($("#pay-sym").value, $("#pay-strat").value, $("#pay-legs").value);
  loadPayoff(sym, strat, "");
}

async function loadPayoff(sym, strat, legs) {
  state.symbol = sym.toUpperCase();
  const body = $("#pay-panel .panel-body");
  body.innerHTML = loading("pricing");
  try {
    const url = legs.trim()
      ? `/api/payoff/${sym}?legs=${encodeURIComponent(legs.trim())}`
      : `/api/payoff/${sym}?strategy=${strat}`;
    const p = await getJSON(url);
    // No source could name the contract lot -> every ₹ figure is per unit.
    const UNIT = p.per_lot ? "lot" : "unit";
    body.innerHTML = `
      <div class="row cols-main-side" style="padding:10px 12px">
        <div><canvas class="plot" id="pay-canvas"></canvas></div>
        <div class="stats">
          ${p.legs.map((l) => `<div class="stat"><span class="k">LEG</span><span class="v">${l}</span></div>`).join("")}
          <div class="stat"><span class="k">Net premium /${UNIT}</span>
            <span class="v ${cls(p.net_premium_lot)}">₹${fmt.n(Math.abs(p.net_premium_lot), 0)} ${p.net_premium_lot >= 0 ? "CR" : "DR"}</span></div>
          <div class="stat"><span class="k">Max profit /${UNIT}</span><span class="v up">${p.unlimited_profit ? "UNLIMITED" : "₹" + fmt.n(p.max_profit, 0)}</span></div>
          <div class="stat"><span class="k">Max loss /${UNIT}</span><span class="v down">${p.unlimited_loss ? "UNLIMITED" : "₹" + fmt.n(p.max_loss, 0)}</span></div>
          <div class="stat"><span class="k">Breakevens</span><span class="v">${p.breakevens.map((b) => fmt.i(b)).join(" · ") || "—"}</span></div>
          <div class="stat"><span class="k">POP (model)${iM((p.prov || {}).pop, "PROBABILITY OF PROFIT")}</span><span class="v amber">${(p.pop * 100).toFixed(0)}%</span></div>
          <div class="stat"><span class="k">Delta /${UNIT}${iM((p.prov || {}).greeks, "POSITION GREEKS")}</span><span class="v">${fmt.n(p.greeks.delta)}</span></div>
          <div class="stat"><span class="k">Gamma /${UNIT}</span><span class="v">${fmt.n(p.greeks.gamma, 4)}</span></div>
          <div class="stat"><span class="k">Theta /${UNIT} /day</span><span class="v ${cls(p.greeks.theta)}">₹${fmt.n(p.greeks.theta)}</span></div>
          <div class="stat"><span class="k">Vega /${UNIT} /volpt</span><span class="v">₹${fmt.n(p.greeks.vega)}</span></div>
        </div>
      </div>
      ${insightBlock([
        { what: p.net_premium_lot >= 0
            ? `Theta-positive structure earning ₹${fmt.n(p.greeks.theta, 0)}/day per ${UNIT}`
            : `Theta-negative: paying ₹${fmt.n(-p.greeks.theta, 0)}/day per ${UNIT} for the position`,
          why: p.net_premium_lot >= 0
            ? "credit structures profit from time decay while price holds the range"
            : "debit structures need the move to arrive before decay erodes the premium" },
        { what: `Model POP ${(p.pop * 100).toFixed(0)}% vs risk:reward ${p.max_loss && p.max_profit ? Math.abs(p.max_profit / p.max_loss).toFixed(2) : "—"}`,
          why: "lognormal estimate at ATM IV — high POP with poor R:R means many small wins, rare large losses" },
        { what: `Breakevens ${p.breakevens.map((b) => fmt.i(b)).join(" / ")}`,
          why: `spot ${fmt.i(p.spot)} must stay ${p.net_premium_lot >= 0 ? "inside" : "outside"} this band by ${p.expiry}` },
      ])}
      <div class="faint" style="padding:6px 12px;font-size:10px">${p.source}${p.basis === "eod" ? " · NOT LIVE" : ""} · POP is model-based, not market-implied · excludes margin, fees, slippage · not advice</div>`;
    $("#pay-panel .panel-meta").innerHTML = stamp(`LOT ${p.lot_size ?? "—"} · EXP ${p.expiry}`) +
      ` <span class="controls" style="display:inline-flex;margin-left:8px">
        <input class="in" id="pay-sym" value="${sym}" size="7">
        <select class="in" id="pay-strat">${STRAT_LIST.map((s) =>
          `<option ${s === strat ? "selected" : ""}>${s}</option>`).join("")}</select>
        <input class="in" id="pay-legs" placeholder="+23200CE,-23400CE" size="18">
        <button class="btn" id="pay-go">BUILD</button></span>`;
    $("#pay-go").onclick = () => loadPayoff($("#pay-sym").value, $("#pay-strat").value, $("#pay-legs").value);
    linePlot($("#pay-canvas"), [
      { points: p.curve, color: "#f0a826", width: 2, fillZero: true },
    ], {
      height: 340, zeroLine: true,
      vlines: [
        { x: p.spot, color: "rgba(88,166,255,0.85)", label: `SPOT ${fmt.i(p.spot)}`, dash: [2, 2] },
        ...p.breakevens.map((b) => ({ x: b, color: "rgba(255,255,255,0.35)", label: fmt.i(b) })),
      ],
      fmtY: (v) => "₹" + fmt.compact(v),
    });
  } catch (e) {
    body.innerHTML = `<div class="empty">${e.message}</div>`;
  }
}

/* ---------- IV ---------- */

async function renderIV(view) {
  const sym = state.symbol;
  view.innerHTML = panel({
    title: `VOLATILITY — <span class="hl">${sym}</span>`, id: "iv-panel", flush: true,
    meta: `<span class="controls"><input class="in" id="iv-sym" value="${sym}" size="8">
           <button class="btn" id="iv-go">LOAD</button></span>`,
    body: loading("solving surface"),
  });
  $("#iv-go").onclick = () => show("iv", { symbol: $("#iv-sym").value });
  try {
    const r = await getJSON(`/api/iv/${sym}`);
    const pv = r.prov || {};
    const rank = r.iv_rank_local || {};
    const rankCell = rank.available
      ? `<div class="v amber">${(rank.rank * 100).toFixed(0)}%</div>`
      : `<div class="v sm faint">${rank.days_captured ?? 0}d/${rank.days_required ?? 20}d</div>`;
    $("#iv-panel .panel-meta").innerHTML = stamp(`EXP ${r.expiry}${
      r.basis === "eod" ? ` · ${r.source.toUpperCase()} · NOT LIVE` : ""}`) + " " + ageStamp(r.as_of);
    $("#iv-panel .panel-body").innerHTML = `
      <div class="kv-strip">
        <div class="kv"><div class="k">ATM IV</div><div class="v">${(r.atm_iv * 100).toFixed(1)}%</div></div>
        <div class="kv"><div class="k">RV 21D CC${iM(pv.rv_cc_21, "REALIZED VOL")}</div><div class="v">${(r.rv_cc_21 * 100).toFixed(1)}%</div></div>
        <div class="kv"><div class="k">RV 21D PARK${iM(pv.rv_park_21, "PARKINSON VOL")}</div><div class="v">${(r.rv_park_21 * 100).toFixed(1)}%</div></div>
        <div class="kv"><div class="k">IV PREMIUM${iM(pv.iv_premium, "IV PREMIUM")}</div><div class="v ${cls(r.iv_premium)}">${(r.iv_premium * 100).toFixed(1)}pt</div></div>
        <div class="kv"><div class="k">RV %ILE 1Y${iM(pv.rv_percentile, "RV PERCENTILE")}</div><div class="v">${(r.rv_percentile * 100).toFixed(0)}%</div></div>
        <div class="kv"><div class="k">IV RANK LOCAL${iM(pv.iv_rank_local, "IV RANK (LOCAL)")}</div>${rankCell}</div>
      </div>
      <div class="row cols-main-side" style="padding:10px 12px">
        <div>
          <canvas class="plot" id="iv-canvas"></canvas>
          <div class="panel-title" style="margin:9px 0 5px">ATM IV TODAY <span class="faint">CAPTURED 60s</span></div>
          ${r.intraday && r.intraday.length > 1
            ? `<canvas class="plot" id="iv-intraday" style="height:90px"></canvas>`
            : `<div class="empty" style="padding:4px 2px">no captured IV path yet today — the 60s capture fills this while a session is open with a live token</div>`}
        </div>
        <div>
          <div class="panel-title" style="margin-bottom:7px">EXPECTED MOVE ±1σ/±2σ${iM(pv.cone, "EXPECTED-MOVE CONE")}</div>
          <table class="tbl"><thead><tr><th>HORIZON</th><th>-2σ</th><th>-1σ</th><th>+1σ</th><th>+2σ</th></tr></thead>
          <tbody>${Object.entries(r.cone).map(([d, [lo2, lo1, hi1, hi2]]) => `
            <tr><td class="txt">${d}D</td><td class="down">${fmt.i(lo2)}</td><td>${fmt.i(lo1)}</td>
            <td>${fmt.i(hi1)}</td><td class="up">${fmt.i(hi2)}</td></tr>`).join("")}</tbody></table>
        </div>
      </div>
      ${insightBlock([
        { what: `Options priced ${r.iv_premium > 0.02 ? "RICH" : r.iv_premium < -0.02 ? "CHEAP" : "FAIR"} vs realized`,
          why: `ATM IV ${(r.atm_iv * 100).toFixed(1)}% against ${(r.rv_cc_21 * 100).toFixed(1)}% actually realized over 21 days (${(r.iv_premium * 100).toFixed(1)}pt spread)` },
        rank.available
          ? { what: `IV rank ${(rank.rank * 100).toFixed(0)}% over ${rank.days_captured} locally captured days`,
              why: `range ${(rank.min_iv * 100).toFixed(1)}–${(rank.max_iv * 100).toFixed(1)}% since ${rank.first_day} — real observations, no proxy` }
          : { what: `IV rank: not reported yet (${rank.days_captured ?? 0}/${rank.days_required ?? 20} days captured)`,
              why: "a rank needs real local IV history; Shunkan refuses to fabricate one — RV percentile is the honest stand-in meanwhile" },
        ...r.notes.map((n) => {
          const [what, ...why] = n.split(" — ");
          return { what, why: why.join(" — ") };
        }),
      ])}`;
    if (r.intraday && r.intraday.length > 1) {
      linePlot($("#iv-intraday"), [
        { points: r.intraday.map((p) => ({ x: Date.parse(p.ts), y: p.iv * 100 })),
          color: "#f0a826", width: 1.4 },
      ], { height: 90, fmtY: (v) => v.toFixed(1) + "%",
           fmtX: (v) => fmt.ist(new Date(v)) });
    }
    linePlot($("#iv-canvas"), [
      { points: r.smile.map((s) => ({ x: s.strike, y: s.call_iv ? s.call_iv * 100 : null })), color: "#58a6ff", width: 1.6 },
      { points: r.smile.map((s) => ({ x: s.strike, y: s.put_iv ? s.put_iv * 100 : null })), color: "#f0a826", width: 1.6 },
    ], {
      height: 300,
      vlines: [{ x: r.spot, color: "rgba(255,255,255,0.3)", label: "SPOT" }],
      fmtY: (v) => v.toFixed(0) + "%",
    });
  } catch (e) {
    $("#iv-panel .panel-body").innerHTML = `<div class="empty">${e.message}</div>`;
  }
}

/* ---------- VOLUME / FLOW ---------- */

async function renderVolume(view) {
  const sym = state.symbol;
  view.innerHTML = panel({
    title: `VOLUME FLOW — <span class="hl">${sym}</span>`, id: "vol-panel", flush: true,
    meta: `<span class="controls"><input class="in" id="vol-sym" value="${sym}" size="8">
           <button class="btn" id="vol-go">ANALYZE</button></span>`,
    body: loading("profiling"),
  });
  $("#vol-go").onclick = () => show("volume", { symbol: $("#vol-sym").value });
  try {
    const r = await getJSON(`/api/volume/${sym}`);
    const maxV = Math.max(...r.profile.map((p) => p.volume), 1);
    const pocVol = Math.max(...r.profile.map((p) => p.volume));
    $("#vol-panel .panel-meta").innerHTML = stamp("120 BARS PROFILE") + " " + ageStamp(r.as_of);
    $("#vol-panel .panel-body").innerHTML = `
      <div class="kv-strip">
        <div class="kv"><div class="k">LAST</div><div class="v">${fmt.n(r.last_close)}</div></div>
        <div class="kv"><div class="k">VOL VS AVG</div><div class="v">${r.surge_ratio == null
          ? `<span class="faint" title="${esc(r.volume_note || "")}">—</span>` : r.surge_ratio.toFixed(2) + "×"}</div></div>
        <div class="kv"><div class="k">Z-SCORE${iM((r.prov || {}).surge_z, "VOLUME Z-SCORE")}</div><div class="v ${r.surge_z == null ? "faint" : cls(r.surge_z)}">${r.surge_z == null
          ? "—" : (r.surge_z >= 0 ? "+" : "") + r.surge_z.toFixed(2) + "σ"}</div></div>
        <div class="kv"><div class="k">POC${iM((r.prov || {}).poc, "POINT OF CONTROL")}</div><div class="v amber">${fmt.i(r.poc)}</div></div>
        <div class="kv"><div class="k">VALUE AREA</div><div class="v sm">${fmt.i(r.value_area[0])}–${fmt.i(r.value_area[1])}</div></div>
        <div class="kv"><div class="k">DAY TYPE</div><div class="v sm">${r.day_type.split(" (")[0].toUpperCase()}</div></div>
      </div>
      <div style="padding:10px 12px" id="vol-profile"></div>
      ${insightBlock([
        { what: `Day type: ${r.day_type.split(" (")[0]}`,
          why: r.day_type.includes("(") ? r.day_type.split("(")[1].replace(")", "") : `volume ${r.surge_ratio.toFixed(2)}× its 20-bar average` },
        ...(r.obv_divergence !== "none" ? [{
          what: r.obv_divergence.split(" (")[0],
          why: r.obv_divergence.includes("(") ? r.obv_divergence.split("(")[1].replace(")", "") : "" }] : []),
        ...r.notes.map((n) => {
          const [what, ...why] = n.split(" — ");
          return { what, why: why.join(" — ") };
        }),
      ])}`;
    const host = $("#vol-profile");
    [...r.profile].reverse().forEach((p) => {
      const inVA = p.price >= r.value_area[0] && p.price <= r.value_area[1];
      const isPoc = p.volume === pocVol;
      host.appendChild(elv("div", "vp-row", `
        <span class="vp-price">${fmt.i(p.price)}</span>
        <div class="vp-track"><div class="vp-fill ${isPoc ? "poc" : inVA ? "va" : ""}"
          style="width:${(p.volume / maxV) * 100}%"></div></div>
        <span class="faint mono" style="font-size:9px;width:48px">${fmt.compact(p.volume)}</span>`));
    });
  } catch (e) {
    $("#vol-panel .panel-body").innerHTML = `<div class="empty">${e.message}</div>`;
  }
}

/* ---------- NEWS ---------- */

async function renderNews(view, params) {
  const sym = params.symbol || "";
  view.innerHTML = panel({
    title: `NEWS INTELLIGENCE ${sym ? `— <span class="hl">${sym}</span>` : "— INDIAN MARKETS"}`,
    id: "news-panel", flush: true,
    meta: `<span class="controls"><input class="in" id="news-sym" value="${sym}" placeholder="market-wide" size="9">
           <button class="btn" id="news-go">LOAD</button></span>`,
    body: loading("reading wires"),
  });
  $("#news-go").onclick = () => show("news", { symbol: $("#news-sym").value });

  const draw = async () => {
    try {
      const n = await getJSON(`/api/news${sym ? `?symbol=${sym}` : ""}`);
      const b = n.bias;
      const host = $("#news-panel .panel-body");
      if (!host) return;
      $("#news-panel .panel-meta").innerHTML =
        stamp("AUTO 60s · SOURCE LAG 5–15M") + " " + ageStamp(null);
      const biasCls = b.label.includes("bullish") ? "up" : b.label.includes("bearish") ? "down" : "dim";
      host.innerHTML = `
        <div class="feed-note">SOURCE: GOOGLE NEWS RSS (IN) — aggregator runs 5–15 min behind the original wire.
          Ages use publish time. Very fresh items may already be priced in.</div>
        <div style="padding:9px 12px;border-bottom:1px solid var(--stroke-soft);display:flex;gap:12px;align-items:baseline;flex-wrap:wrap">
          <span class="${biasCls}" style="font-weight:700;font-size:14px">AGGREGATE: ${b.label.toUpperCase()}</span>
          <span class="mono dim">${b.score >= 0 ? "+" : ""}${b.score.toFixed(2)}</span>${iM(b.prov, "AGGREGATE BIAS")}
          <span class="faint" style="font-size:10px">${b.n_items} items · recency-decayed (6h half-life)</span>
          ${b.gap_call ? `<span class="badge amb">${b.gap_call.toUpperCase()}</span>` : ""}
        </div>
        ${(() => {
          // Sector blocks, NSE's own Industry taxonomy. Sections rank by
          // their freshest item; untagged macro/market stories lead as
          // MARKETS / MACRO. Inside a section, time descending — the whole
          // payload is already newest-first from the server.
          const groups = new Map();
          for (const it of n.items) {
            const key = it.sector || "MARKETS / MACRO";
            if (!groups.has(key)) groups.set(key, []);
            groups.get(key).push(it);
          }
          const freshest = (g) => Math.min(...g.map((x) => x.age_minutes ?? 1e9));
          return [...groups.entries()]
            .sort((a, b) => freshest(a[1]) - freshest(b[1]))
            .map(([sect, rows]) => `
              <div class="news-sect">${esc(sect.toUpperCase())} <span class="faint">· ${rows.length}</span></div>
              ${rows.map((it) => newsRow(it)).join("")}`).join("");
        })()}`;
    } catch (e) {
      const host = $("#news-panel .panel-body");
      if (host) host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  };
  draw();
  addTimer("news:refresh", draw, 60000);
}

function newsRow(it) {
  const sb = it.sentiment_label.includes("bullish") ? "bull" :
             it.sentiment_label.includes("bearish") ? "bear" : "";
  return `<div class="news-row">
            <div class="n-line1">
              <span class="n-age">${fmt.age(it.age_minutes)}</span>
              <span class="n-title">${it.link ? `<a href="${it.link}" target="_blank" rel="noopener">${it.title}</a>` : it.title}</span>
            </div>
            <div class="n-line2">
              <span class="badge ${sb}">${it.sentiment_label} ${it.sentiment >= 0 ? "+" : ""}${it.sentiment.toFixed(2)}</span>${iM((it.prov || {}).sentiment, "SENTIMENT SCORE")}
              <span class="badge">${it.impact.category.replace(/_/g, " ")}</span>
              <span class="faint" style="font-size:10px">${it.source}${it.published ? ` · ${new Date(it.published).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour12: false })} IST` : ""}</span>
            </div>
            <div class="n-impact">CALL: <b class="${it.impact.direction === "bullish" ? "up" : it.impact.direction === "bearish" ? "down" : "dim"}">${it.impact.direction.toUpperCase()}</b>
              ${(it.impact.confidence * 100).toFixed(0)}% conf${iM((it.prov || {}).confidence, "IMPACT CONFIDENCE")} · ${it.impact.magnitude} · ${it.impact.horizon} · ${it.impact.segment}
              ${it.summary ? `<span class="why"> — ${it.summary}</span>` : ""}</div>
          </div>`;
}

/* ---------- BACKTEST LAB ---------- */

async function renderBacktest(view) {
  const sym = state.symbol;
  view.innerHTML = panel({
    title: `RULE BUILDER — <span class="hl">${sym}</span>`, id: "bt-panel", flush: true,
    meta: `<span class="controls">
      <button class="tbtn" id="bt-tab-preset" title="The presets are Lab models now">PRESETS → LAB</button>
      <button class="tbtn active" id="bt-tab-builder">BUILDER</button></span>`,
    body: `<div id="bt-content"></div>`,
  });
  const tabs = { preset: showPresetTab, builder: showBuilderTab };
  for (const k of Object.keys(tabs)) {
    $(`#bt-tab-${k}`).onclick = () => {
      $("#bt-tab-preset").classList.toggle("active", k === "preset");
      $("#bt-tab-builder").classList.toggle("active", k === "builder");
      tabs[k]();
    };
  }
  showBuilderTab();
}

async function showPresetTab() {
  const sym = state.symbol;
  const box = $("#bt-content");
  box.innerHTML = loading("reading the presets");
  let presets = [];
  try { presets = (await getJSON("/api/lab/presets")).presets || []; } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  if (!$("#bt-content")) return;
  box.innerHTML = `<div class="empty" style="text-align:left;padding:12px 14px;line-height:1.6">The six presets moved to the Lab as long/flat models with declared settings.
      There a run is gated (timing test and deflated Sharpe at the trial count), and ROBUST does what WALK-FWD, MONTE CARLO and VALIDATE did here,
      plus the settings map, jitter, random entries and a cross-check. Opening one saves it as a Lab model; its runs count from then.</div>
    <table class="tbl"><thead><tr><th>PRESET</th><th>HYPOTHESIS</th><th>SETTINGS</th><th></th></tr></thead><tbody>
    ${presets.map((p) => `<tr><td class="txt sym">${esc(p.name)}</td><td class="txt" style="white-space:normal">${esc(p.hypothesis)}</td>
      <td class="txt">${esc((p.settings || []).map((x) => `${x.name} ${x.default}`).join(" · "))}</td>
      <td><button class="btn ghost" data-preset="${esc(p.name)}">OPEN IN LAB ▸</button></td></tr>`).join("")}</tbody></table>`;
  box.querySelectorAll("[data-preset]").forEach((b) => { b.onclick = () => show("lab", { symbol: sym, model: b.dataset.preset }); });
}

// Offline mode backtests random-walk prices; every result says so first.
function synthBanner(r) {
  return r && r.synthetic
    ? `<div style="padding:9px 12px 0"><div class="verdict bad">${esc(r.data_note)}</div></div>` : "";
}

function ledgerRestart(t) {
  const m = /ledger restarted [0-9-]+/.exec((t || {}).source || "");
  return m ? m[0] : "";
}

function trialsInsight(r, sym) {
  const n = (r.trials || {}).n || 1;
  return { what: `${n} configuration${n === 1 ? "" : "s"} run on ${esc(sym)} so far`,
           why: ledgerRestart(r.trials) ? esc(r.trials.source)
             : "each one is another look at the same history; VALIDATE deflates the Sharpe by all of them" };
}

// Chart lines arrive as columns {time: [...], value: [...]}; the chart takes points.
function linePts(c) {
  return c.time.map((t, i) => ({ time: t, value: c.value[i] }));
}

function metricsStrip(pairs) {
  return `<div class="kv-strip">${pairs.map(([k, v, c]) =>
    `<div class="kv"><div class="k">${k}</div><div class="v ${c || ""}">${v}</div></div>`).join("")}</div>`;
}

function drawBacktest(body, r) {
  const alpha = r.metrics.total_return - r.bench_return;
  body.innerHTML = `${synthBanner(r)}
    ${metricsStrip([
      ["TOTAL RET", fmt.pct(r.metrics.total_return), cls(r.metrics.total_return)],
      ["VS B&H", fmt.pct(alpha), cls(alpha)],
      ["SHARPE", r.metrics.sharpe.toFixed(2)],
      ["SORTINO", r.metrics.sortino === null ? "∞" : r.metrics.sortino.toFixed(2)],
      ["MAX DD", fmt.pct(r.metrics.max_drawdown), "down"],
      ["WIN RATE", (r.metrics.win_rate * 100).toFixed(0) + "%"],
      ["TRADES", r.metrics.num_trades],
      ["EXPOSURE", (r.metrics.exposure * 100).toFixed(0) + "%"],
    ])}
    <div class="chart-host short" id="bt-chart" style="margin-top:2px"></div>
    ${insightBlock([
      { what: alpha >= 0 ? `Strategy beat buy & hold by ${fmt.pct(alpha)}` : `Strategy LOST to buy & hold by ${fmt.pct(-alpha)}`,
        why: `strategy ${fmt.pct(r.metrics.total_return)} vs benchmark ${fmt.pct(r.bench_return)} — before validating, run WALK-FWD and MONTE CARLO` },
      { what: `Drawdown ${fmt.pct(r.metrics.max_drawdown)} with Sharpe ${r.metrics.sharpe.toFixed(2)}`,
        why: r.metrics.sharpe > 1 ? "decent risk-adjusted ratio, but single-history — validate" : "weak risk-adjusted return; edge may be noise" },
      trialsInsight(r, $("#bt-sym").value.toUpperCase()),
    ])}`;
  const chart = mkChart($("#bt-chart"));
  chart.addSeries(LWC.LineSeries, { color: "#f0a826", lineWidth: 2 }).setData(linePts(r.equity));
  chart.addSeries(LWC.LineSeries, { color: "rgba(88,166,255,0.65)", lineWidth: 1 }).setData(linePts(r.bench_equity));
  chart.timeScale().fitContent();
}

function drawWalkforward(body, r) {
  const vCls = r.verdict.includes("robust") ? "good" : r.verdict.includes("fragile") ? "warn" : "bad";
  body.innerHTML = `${synthBanner(r)}
    ${metricsStrip([
      ["OOS RETURN", fmt.pct(r.oos_return), cls(r.oos_return)],
      ["OOS SHARPE", r.oos_sharpe.toFixed(2)],
      ["OOS MAX DD", fmt.pct(r.oos_max_dd), "down"],
      ["EFFICIENCY", (r.efficiency * 100).toFixed(0) + "%"],
      ["PARAM STABILITY", (r.param_stability * 100).toFixed(0) + "%"],
    ])}
    <div style="padding:9px 12px"><div class="verdict ${vCls}">${r.verdict.toUpperCase()}</div></div>
    <div class="chart-host short" id="wf-chart"></div>
    <div style="padding:0 12px 10px">
    <table class="tbl"><thead><tr><th>TEST FROM</th><th>IS SHARPE</th><th>OOS SHARPE</th><th>OOS RET</th><th>PARAMS</th></tr></thead>
    <tbody>${r.windows.map((w) => `<tr>
      <td class="txt">${w.test_start}</td><td>${w.is_sharpe.toFixed(2)}</td>
      <td class="${cls(w.oos_sharpe)}">${w.oos_sharpe.toFixed(2)}</td>
      <td class="${cls(w.oos_return)}">${fmt.pct(w.oos_return)}</td>
      <td class="faint">${Object.entries(w.params).map(([k, v]) => `${k}=${v}`).join(" ")}</td></tr>`).join("")}
    </tbody></table></div>
    ${insightBlock([
      { what: `Out-of-sample efficiency ${(r.efficiency * 100).toFixed(0)}%`,
        why: `OOS Sharpe ${r.oos_sharpe.toFixed(2)} vs in-sample mean ${r.is_sharpe_mean.toFixed(2)} — below ~50% means the optimizer fit noise, not signal` },
      { what: `Parameters ${r.param_stability >= 0.75 ? "stable" : "unstable"} across windows (${(r.param_stability * 100).toFixed(0)}%)`,
        why: "if each era picks different parameters, there is no single tradable configuration" },
    ])}`;
  if (r.equity.time.length) {
    const chart = mkChart($("#wf-chart"));
    chart.addSeries(LWC.LineSeries, { color: "#f0a826", lineWidth: 2 }).setData(linePts(r.equity));
    chart.timeScale().fitContent();
  }
}

function drawMonteCarlo(body, r) {
  const vCls = r.verdict.includes("favorable") && !r.verdict.includes("un") ? "good" :
    r.verdict.includes("coin") ? "warn" : "bad";
  body.innerHTML = `${synthBanner(r)}
    ${metricsStrip([
      ["P(LOSS)", (r.prob_loss * 100).toFixed(0) + "%", r.prob_loss > 0.4 ? "down" : "up"],
      ["TERM P5", fmt.pct(r.terminal.p5 - 1), "down"],
      ["TERM MEDIAN", fmt.pct(r.terminal.p50 - 1), cls(r.terminal.p50 - 1)],
      ["TERM P95", fmt.pct(r.terminal.p95 - 1), "up"],
      ["DD MEDIAN", fmt.pct(r.max_dd_median), "down"],
      ["DD TAIL 5%", fmt.pct(r.max_dd_p95), "down"],
      ["PATHS", r.n_paths.toLocaleString()],
    ])}
    <div style="padding:9px 12px"><div class="verdict ${vCls}">${r.verdict.toUpperCase()}</div></div>
    <div class="chart-host short" id="mc-chart"></div>
    ${insightBlock([
      { what: `${(r.prob_loss * 100).toFixed(0)}% of resampled histories end at a loss`,
        why: "block-bootstrap reshuffles the strategy's own daily returns — if most orderings lose, the original curve was sequence luck" },
      { what: `Drawdown tail: 5% of histories exceed ${fmt.pct(r.max_dd_p95)}`,
        why: "size positions for the tail, not the median — the tail is what ends accounts" },
    ])}`;
  const chart = mkChart($("#mc-chart"));
  [["p95", "rgba(46,189,133,0.6)", 1], ["p50", "#f0a826", 2],
   ["p5", "rgba(241,86,75,0.6)", 1], ["actual", "rgba(88,166,255,0.8)", 1]]
    .forEach(([key, color, width]) => {
      chart.addSeries(LWC.LineSeries, { color, lineWidth: width }).setData(linePts(r.bands[key]));
    });
  chart.timeScale().fitContent();
}

/* ---------- STRATEGY BUILDER (no-code) ---------- */

let BUILDER_CAT = null;  // /api/builder/indicators catalog, fetched once

function _indOptions(selected) {
  const cats = {};
  for (const [kind, m] of Object.entries(BUILDER_CAT.indicators)) {
    (cats[m.category] ||= []).push([kind, m]);
  }
  return Object.entries(cats).map(([cat, items]) =>
    `<optgroup label="${cat.toUpperCase()}">${items.map(([kind, m]) =>
      `<option value="${kind}" data-period="${m.period ? 1 : 0}" data-default="${m.default || 14}"
        ${kind === selected ? "selected" : ""}>${m.label}</option>`).join("")}</optgroup>`).join("");
}

function _opOptions(selected) {
  return Object.entries(BUILDER_CAT.operators).map(([op, label]) =>
    `<option value="${op}" ${op === selected ? "selected" : ""}>${label}</option>`).join("");
}

function _modeOptions(selected) {
  const labels = { none: "off", percent: "%", pips: "points", atr: "× ATR" };
  return BUILDER_CAT.sl_tp_modes.map((m) =>
    `<option value="${m}" ${m === selected ? "selected" : ""}>${labels[m]}</option>`).join("");
}

function condRowHtml(preset = {}) {
  const ind = preset.ind || "RSI", op = preset.op || "<", period = preset.period || 14;
  const val = preset.value !== undefined ? preset.value : 30;
  return `<div class="bld-cond">
    <select class="in join" title="join with previous">
      <option value="AND">AND</option><option value="OR">OR</option></select>
    <select class="in c-ind" onchange="syncPeriod(this)">${_indOptions(ind)}</select>
    <input class="in c-period" type="number" min="2" max="200" value="${period}" size="3" title="period">
    <select class="in c-op">${_opOptions(op)}</select>
    <select class="in c-rhs" onchange="toggleRhs(this)">
      <option value="value">vs value</option><option value="ind">vs indicator</option></select>
    <input class="in c-val" type="number" value="${val}" size="6" step="any">
    <select class="in c-ind2" style="display:none">${_indOptions("EMA")}</select>
    <input class="in c-period2" type="number" min="2" max="200" value="50" size="3" style="display:none">
    <button class="btn c-del" title="remove" onclick="this.closest('.bld-cond').remove();renumberJoins()">✕</button>
  </div>`;
}

function syncPeriod(sel) {  // grey out the period box for indicators that ignore it
  const opt = sel.options[sel.selectedIndex];
  const box = $(".c-period", sel.closest(".bld-cond"));
  box.disabled = opt.dataset.period === "0";
  box.style.opacity = box.disabled ? "0.3" : "1";
}

function toggleRhs(sel) {
  const row = sel.closest(".bld-cond");
  const isInd = sel.value === "ind";
  $(".c-val", row).style.display = isInd ? "none" : "";
  $(".c-ind2", row).style.display = isInd ? "" : "none";
  $(".c-period2", row).style.display = isInd ? "" : "none";
}

function renumberJoins() {  // first condition in each block hides its AND/OR
  ["#bld-entry", "#bld-exit"].forEach((sel) => {
    [...document.querySelectorAll(`${sel} .bld-cond`)].forEach((row, i) => {
      $(".join", row).style.visibility = i === 0 ? "hidden" : "";
    });
  });
}

function addCond(containerSel, preset) {
  $(containerSel).insertAdjacentHTML("beforeend", condRowHtml(preset));
  const row = $(containerSel).lastElementChild;
  syncPeriod($(".c-ind", row));
  renumberJoins();
}

async function showBuilderTab() {
  const host = $("#bt-content");
  if (!BUILDER_CAT) {
    host.innerHTML = loading("loading indicator catalog");
    try { BUILDER_CAT = await getJSON("/api/builder/indicators"); }
    catch (e) { host.innerHTML = `<div class="empty">${e.message}</div>`; return; }
  }
  const sym = state.symbol;
  const intervals = BUILDER_CAT.intervals.filter((i) => !i.endsWith("wk") && i !== "1mo");
  host.innerHTML = `
    <div class="bld">
      <div class="controls bld-top">
        <input class="in" id="bld-sym" value="${sym}" size="8" title="symbol">
        <select class="in" id="bld-int" title="timeframe">${intervals.map((i) =>
          `<option ${i === "1d" ? "selected" : ""}>${i}</option>`).join("")}</select>
        <select class="in" id="bld-period" title="history window">${
          ["3mo","6mo","1y","2y","5y","10y"].map((p) =>
            `<option ${p === "2y" ? "selected" : ""}>${p}</option>`).join("")}</select>
        <select class="in" id="bld-dir" title="direction">
          <option value="long">LONG</option><option value="short">SHORT</option></select>
        <button class="btn" id="bld-go">RUN BACKTEST</button>
      </div>

      <div class="bld-sec"><div class="bld-h">ENTRY WHEN</div><div id="bld-entry"></div>
        <button class="btn ghost" onclick="addCond('#bld-entry')">+ condition</button></div>

      <div class="bld-sec"><div class="bld-h">EXIT WHEN <span class="faint">(optional — SL/TP can exit instead)</span></div>
        <div id="bld-exit"></div>
        <button class="btn ghost" onclick="addCond('#bld-exit')">+ condition</button></div>

      <div class="bld-sec bld-risk">
        <div class="bld-h">RISK</div>
        <div class="controls">
          <label class="bld-lbl">STOP</label>
          <select class="in" id="bld-sl-mode">${_modeOptions("atr")}</select>
          <input class="in" id="bld-sl-val" type="number" value="2" size="5" step="any">
          <label class="bld-lbl">TARGET</label>
          <select class="in" id="bld-tp-mode">${_modeOptions("atr")}</select>
          <input class="in" id="bld-tp-val" type="number" value="3" size="5" step="any">
          <label class="bld-lbl"><input type="checkbox" id="bld-trail"> trail stop</label>
        </div>
      </div>

      <div class="bld-sec">
        <div class="bld-h">FILTERS <span class="faint">(blank = off)</span></div>
        <div class="controls">
          <label class="bld-lbl">SESSION</label>
          <input class="in" id="bld-sess-start" placeholder="09:15" size="5">
          <span class="faint">→</span>
          <input class="in" id="bld-sess-end" placeholder="15:30" size="5">
          <label class="bld-lbl">COOLDOWN</label>
          <input class="in" id="bld-cooldown" type="number" value="0" size="4" title="bars between trades">
          <label class="bld-lbl">ATR</label>
          <input class="in" id="bld-atr-min" placeholder="min" size="5">
          <input class="in" id="bld-atr-max" placeholder="max" size="5">
        </div>
      </div>

      <div id="bld-result"><div class="empty">Define entry/exit rules and risk, then RUN. Fills are next-bar-open; stops &amp; targets are checked intrabar against each bar's high/low.</div></div>
    </div>`;
  addCond("#bld-entry", { ind: "RSI", op: "<", period: 14, value: 30 });
  addCond("#bld-exit", { ind: "RSI", op: ">", period: 14, value: 70 });
  $("#bld-go").onclick = runBuilder;
}

function readConditions(containerSel) {
  return [...document.querySelectorAll(`${containerSel} .bld-cond`)].map((row, i) => {
    const cond = {
      left: { indicator: $(".c-ind", row).value, period: +$(".c-period", row).value },
      op: $(".c-op", row).value,
    };
    if ($(".c-rhs", row).value === "ind") {
      cond.right = { indicator: $(".c-ind2", row).value, period: +$(".c-period2", row).value };
    } else {
      cond.value = parseFloat($(".c-val", row).value);
    }
    if (i > 0) cond.join = $(".join", row).value;
    return cond;
  });
}

async function runBuilder() {
  const res = $("#bld-result");
  res.innerHTML = loading("simulating bar-by-bar with stops & targets");
  const dir = $("#bld-dir").value;
  const spec = { direction: dir };
  spec[`${dir}_entry`] = readConditions("#bld-entry");
  spec[`${dir}_exit`] = readConditions("#bld-exit");
  const num = (sel) => { const v = $(sel).value.trim(); return v === "" ? null : +v; };
  const body = {
    symbol: $("#bld-sym").value, interval: $("#bld-int").value, period: $("#bld-period").value,
    spec,
    sl_mode: $("#bld-sl-mode").value, sl_value: +$("#bld-sl-val").value,
    tp_mode: $("#bld-tp-mode").value, tp_value: +$("#bld-tp-val").value,
    trailing: $("#bld-trail").checked,
    session_start: $("#bld-sess-start").value.trim() || null,
    session_end: $("#bld-sess-end").value.trim() || null,
    cooldown_bars: num("#bld-cooldown") || 0,
    atr_min: num("#bld-atr-min"), atr_max: num("#bld-atr-max"),
    allow_short: true,
  };
  try {
    const r = await postJSON("/api/backtest/build", body);
    state.symbol = body.symbol.toUpperCase();
    drawBuilderResult(res, r);
  } catch (e) { res.innerHTML = `<div class="empty">${e.message}</div>`; }
}

function drawBuilderResult(body, r) {
  const m = r.metrics, alpha = m.total_return - r.bench_return;
  const ex = r.exit_breakdown || {};
  const exChips = Object.entries(ex).map(([k, v]) =>
    `<span class="chip">${k} ${v}</span>`).join("") || "<span class='faint'>no trades</span>";
  body.innerHTML = `${synthBanner(r)}
    ${metricsStrip([
      ["TOTAL RET", fmt.pct(m.total_return), cls(m.total_return)],
      ["VS B&H", fmt.pct(alpha), cls(alpha)],
      ["SHARPE", m.sharpe.toFixed(2)],
      ["MAX DD", fmt.pct(m.max_drawdown), "down"],
      ["WIN RATE", (m.win_rate * 100).toFixed(0) + "%"],
      ["PROFIT FACTOR", m.profit_factor === null ? "∞" : m.profit_factor.toFixed(2)],
      ["TRADES", m.num_trades],
      ["EXPOSURE", (m.exposure * 100).toFixed(0) + "%"],
    ])}
    <div class="chart-host short" id="bld-chart" style="margin-top:2px"></div>
    <div class="bld-meta">${r.bars} ${r.interval} bars · exits → ${exChips}
      ${iM(r.prov.execution, "execution model")}${iM(r.prov.metrics, "metrics")}
      ${r.synthetic ? "" : `<div class="faint" style="margin-top:3px">${esc(r.data_note)}</div>`}</div>
    ${tradesTable(r.trades)}
    ${insightBlock([
      { what: alpha >= 0 ? `Beat buy & hold by ${fmt.pct(alpha)}` : `Lost to buy & hold by ${fmt.pct(-alpha)}`,
        why: `strategy ${fmt.pct(m.total_return)} vs benchmark ${fmt.pct(r.bench_return)} — validate any edge with PRESET tab's walk-forward + Monte Carlo` },
      { what: `${m.num_trades} trades, ${Object.keys(ex).includes("stop") ? (ex.stop || 0) : 0} stopped out`,
        why: m.num_trades < 20 ? "few trades — results are sample-thin, treat the metrics as indicative not significant"
          : "stops/targets are filled intrabar from bar high/low; same-bar SL+TP assumes the stop hit first" },
      trialsInsight(r, r.symbol),
    ])}`;
  const chart = mkChart($("#bld-chart"));
  chart.addSeries(LWC.LineSeries, { color: "#f0a826", lineWidth: 2 }).setData(linePts(r.equity));
  chart.addSeries(LWC.LineSeries, { color: "rgba(88,166,255,0.65)", lineWidth: 1 }).setData(linePts(r.bench_equity));
  chart.timeScale().fitContent();
}

function tradesTable(trades) {
  if (!trades || !trades.length) return "";
  const recent = trades.slice(-40).reverse();
  const reasonCls = { stop: "down", target: "up", signal: "", "end-of-data": "faint" };
  return `<div class="bld-trades"><table class="tbl">
    <thead><tr><th>ENTRY</th><th>SIDE</th><th>ENTRY ₹</th><th>EXIT ₹</th>
      <th>RET</th><th>BARS</th><th>EXIT</th></tr></thead>
    <tbody>${recent.map((t) => `<tr>
      <td class="txt">${t.entry_time.replace("T", " ").slice(0, 16)}</td>
      <td class="${t.direction > 0 ? "up" : "down"}">${t.direction > 0 ? "LONG" : "SHORT"}</td>
      <td>${fmt.n(t.entry_price)}</td><td>${fmt.n(t.exit_price)}</td>
      <td class="${cls(t.return_pct)}">${fmt.pct(t.return_pct)}</td>
      <td>${t.bars_held}</td>
      <td class="${reasonCls[t.exit_reason] || ""}">${t.exit_reason}</td></tr>`).join("")}
    </tbody></table>${trades.length > 40 ? `<div class="faint" style="padding:4px 12px">showing last 40 of ${trades.length}</div>` : ""}</div>`;
}

/* ---------- TAPE ---------- */

function renderTape(view) {
  // Two halves. The running print log is what a desk means by "the tape": a
  // snapshot table cannot show you that a level was hit six times in two
  // seconds, which is the thing you are watching the tape for.
  view.innerHTML = `<div class="row cols-main-side">
    ${panel({ title: "TAPE", id: "tape-panel", flush: true, meta: "—",
      body: `<div class="tbl-scroll" style="max-height:calc(100vh - 120px)">
        <table class="tbl"><thead><tr>
          <th class="txt">TIME</th><th class="txt">SYMBOL</th><th>LTP</th>
          <th>CHG%</th><th>VOLUME</th></tr></thead>
        <tbody id="tape-log"></tbody></table></div>` })}
    ${panel({ title: "LAST PRINT", id: "tape-snap", flush: true, meta: "—",
      body: `<table class="tbl"><thead><tr>
        <th class="txt">SYMBOL</th><th>LTP</th><th>CHG%</th><th>DAY RANGE</th>
        <th>VOLUME</th><th>OI</th><th>LAST TICK</th>
        </tr></thead><tbody id="tape-body"></tbody></table>` })}
  </div>`;
  drawTape();
  addTimer("tape:draw", drawTape, 300);
}

/* ---------- live book exposure ------------------------------------------- */
/* PRT marks the whole book off the chain every 30s, which is the honest number
   but a slow one: between marks a desk is blind to a move it can see happening
   on the tape.
   Delta is the first-order answer. Net delta times the spot move since the
   last mark is what the book has made or lost from direction, and it is exact
   to first order. It is NOT the P&L: gamma, theta and vega are all moving too.
   So it is labelled as what it is, and it resets to zero on every full mark
   rather than accumulating drift. */

function paintLiveDelta() {
  const cell = $("#pf-livedelta");
  if (!cell || !state.lastRisk) return;
  const v = cell.querySelector(".v");
  const live = liveDeltaPnl(state.lastRisk, Object.fromEntries(state.markSpot));
  if (!live || feedState() !== "LIVE") {
    // No tick, or a feed that has gone quiet. Either way there is no move to
    // measure, and a stale spot would report a move that already happened as
    // if it were happening now.
    v.textContent = "—";
    v.className = "v faint";
    cell.title = feedState() === "LIVE"
      ? "no ticking underlying in this book"
      : `feed is ${feedState()}; no live spot to measure against`;
    return;
  }
  v.textContent = (live.pnl >= 0 ? "+" : "") + fmt.n(live.pnl, 0);
  v.className = `v ${cls(live.pnl)}`;
  cell.title = `net delta x spot move since the last full mark `
    + `(${live.legs} underlying${live.legs > 1 ? "s" : ""}). `
    + `First-order only: gamma, theta and vega are moving too.`;
}

function liveDeltaPnl(risk, marks) {
  if (!risk || !risk.by_underlying) return null;
  let pnl = 0, seen = 0;
  for (const [sym, g] of Object.entries(risk.by_underlying)) {
    const mark = marks[sym];
    const now = state.tickStore.get(sym);
    if (!mark || !now || !g.delta) continue;
    pnl += g.delta * (now.ltp - mark);
    seen++;
  }
  return seen ? { pnl, legs: seen } : null;
}

function drawTapeLog() {
  const tb = $("#tape-log");
  if (!tb) return;
  if (!state.tape.length) {
    tb.innerHTML = `<tr><td colspan="5" class="empty">No prints yet on this
      connection. The tape fills from the tick feed as it arrives; nothing is
      replayed or backfilled into it.</td></tr>`;
    return;
  }
  // Direction is against this symbol's own previous print, not against the
  // previous close. An uptick into a down day is still an uptick.
  tb.innerHTML = state.tape.map((t) => `<tr>
    <td class="txt faint">${fmt.ist(new Date(t.at))}</td>
    <td class="txt sym">${esc(t.symbol)}</td>
    <td class="${t.dir > 0 ? "up" : t.dir < 0 ? "down" : ""}">${fmt.n(t.ltp)}${
      t.dir > 0 ? " ▲" : t.dir < 0 ? " ▼" : ""}</td>
    <td class="${cls(t.change_pct)}">${fmt.pct(t.change_pct)}</td>
    <td class="faint">${t.volume ? fmt.compact(t.volume) : "—"}</td></tr>`).join("");
}

function drawTape() {
  const tb = $("#tape-body");
  if (!tb) return;
  const meta = $("#tape-panel .panel-meta");
  if (meta) meta.innerHTML =
    (() => { const f = state.wsDown ? "DOWN" : feedState(); const u = FEED_UI[f];
             return u.cls ? `<span class="${u.cls}">${u.label}</span>` : u.label; })()
    + ` · ${state.tickCount.toLocaleString()} TICKS`
    + (state.lastTickAt ? ` · LAST ${fmt.ist(state.lastTickAt)}` : "");
  drawTapeLog();
  const rows = [...state.tickStore.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  tb.innerHTML = rows.map(([sym, t]) => `
    <tr><td class="txt sym" onclick="show('chart',{symbol:'${sym}'})">${sym}</td>
      <td>${fmt.n(t.ltp)}</td>
      <td class="${cls(t.change_pct)}">${fmt.pct(t.change_pct)}</td>
      <td class="faint">${t.high ? `${fmt.n(t.low, 1)}–${fmt.n(t.high, 1)}` : "—"}</td>
      <td>${t.volume ? fmt.compact(t.volume) : "—"}</td>
      <td>${t.oi ? fmt.compact(t.oi) : "—"}</td>
      <td class="faint">${t._at ? fmt.ist(t._at) : "—"}</td></tr>`).join("") ||
    `<tr><td colspan="7" class="empty">${esc(noTicks())}</td></tr>`;
}

/* ---------- SCREENER ---------- */

/* ---------- HEATMAP (MAP) ----------
   Equal tiles grouped by NSE's sector taxonomy, coloured by the day move.
   Equal ON PURPOSE: cap-weighted tiles need a cap source this codebase
   does not carry, and a guessed weight is a fabricated number as a layout. */

const MAP_UNIVERSES = [
  ["core", "NIFTY50+BANK"], ["next50", "NEXT 50"], ["n100", "NIFTY 100"],
  ["n200", "NIFTY 200"], ["n500", "NIFTY 500"], ["mid150", "MIDCAP 150"],
  ["small250", "SMALLCAP 250"],
];
let mapUniverse = "core";

async function renderHeatmap(view) {
  view.innerHTML = panel({
    title: `HEATMAP — BY SECTOR <span class="controls">${MAP_UNIVERSES.map(([k, label]) =>
      `<button class="btn ghost map-u${k === mapUniverse ? " active" : ""}" data-u="${k}">${label}</button>`).join("")}</span>`,
    id: "map-panel", flush: true, meta: `<span id="map-upd">…</span>`,
    body: loading("pricing the universe"),
  });
  view.querySelectorAll(".map-u").forEach((b) => {
    b.onclick = () => { mapUniverse = b.dataset.u; show("heatmap"); };
  });
  try {
    let d = await getJSON(`/api/heatmap?universe=${mapUniverse}`);
    while (d.building) {
      const host = $("#map-panel .panel-body");
      if (!host || !document.body.contains(view)) return;
      host.innerHTML = loading(`pricing ${d.done}/${d.total} names`);
      await new Promise((r) => setTimeout(r, 3500));
      d = await getJSON(`/api/heatmap?universe=${mapUniverse}`);
    }
    const host = $("#map-panel .panel-body");
    if (!host) return;
    $("#map-upd").innerHTML = stamp(`${d.priced}/${d.n} PRICED · ${d.sectors} SECTORS`) + " " + ageStamp(null);
    const bySector = new Map();
    d.tiles.forEach((t) => {
      if (!bySector.has(t.sector)) bySector.set(t.sector, []);
      bySector.get(t.sector).push(t);
    });
    const secMean = (rows) => {
      const v = rows.map((r) => r.chg_pct).filter((x) => x != null);
      return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
    };
    host.innerHTML = `
      <div class="feed-note">${esc(d.note)}</div>
      ${[...bySector.entries()]
        .sort((a, b) => (secMean(b[1]) ?? -99) - (secMean(a[1]) ?? -99))
        .map(([sect, rows]) => {
          const m = secMean(rows);
          return `<div class="news-sect">${esc(sect.toUpperCase())}
            <span class="${cls(m)}">${m == null ? "—" : fmt.pct(m / 100)}</span>
            <span class="faint">· ${rows.length}</span></div>
          <div class="map-grid">
            ${rows.sort((a, b) => (b.chg_pct ?? -99) - (a.chg_pct ?? -99)).filter((t) => t.price != null).map((t) => {
              const c = t.chg_pct;
              const mag = c == null ? 0 : Math.min(Math.abs(c) / 2.5, 1);
              const bg = c == null ? "transparent"
                : c >= 0 ? `rgba(63,185,80,${0.08 + 0.30 * mag})`
                         : `rgba(248,81,73,${0.08 + 0.30 * mag})`;
              return `<div class="map-tile" data-sym="${esc(t.symbol)}" style="background:${bg}">
                <div class="mt-sym">${esc(t.symbol)}</div>
                <div class="mt-chg ${cls(c)}">${c == null ? "—" : fmt.pct(c / 100)}</div>
              </div>`;
            }).join("")}
          </div>`;
        }).join("")}`;
    host.querySelectorAll(".map-tile").forEach((el) => {
      el.onclick = () => show("chart", { symbol: el.dataset.sym });
    });
  } catch (e) {
    const host = $("#map-panel .panel-body");
    if (host) host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
  addTimer("heatmap:refresh", () => show("heatmap"), 300000);
}

/* ---------- CALENDAR (CAL) ----------
   Expiries from the instruments dumps: real listings, per venue. Holidays
   and earnings REFUSE with reasons until a source is wired - a guessed
   calendar is how positions get held into mistimed settlements. */

async function renderCalendar(view) {
  view.innerHTML = panel({
    title: "CALENDAR — EXPIRIES FROM THE CONTRACT MASTER",
    id: "cal-panel", flush: true, meta: `<span id="cal-upd">…</span>`,
    body: loading("reading instrument dumps"),
  });
  try {
    const d = await getJSON("/api/calendar");
    const host = $("#cal-panel .panel-body");
    if (!host) return;
    $("#cal-upd").innerHTML = ageStamp(null);
    host.innerHTML = `
      ${Object.entries(d.venues).map(([venue, rows]) => `
        <div class="news-sect">${esc(venue)}</div>
        ${Array.isArray(rows) ? `<table class="tbl"><thead><tr>
            <th class="txt">EXPIRY</th><th>CONTRACTS</th><th class="txt">UNDERLYINGS</th>
          </tr></thead><tbody>
          ${rows.map((r) => `<tr>
            <td class="txt sym">${esc(r.date)}</td>
            <td>${fmt.i(r.contracts)}</td>
            <td class="txt faint">${r.names.map(esc).join(", ")}${r.contracts > r.names.length ? "…" : ""}</td>
          </tr>`).join("")}</tbody></table>`
          : `<div class="empty" style="padding:6px 12px">${esc(rows.error)}</div>`}`).join("")}
      <div class="news-sect">HOLIDAYS</div>
      <div class="empty" style="padding:6px 12px">${esc(d.holidays.error)}</div>
      <div class="news-sect">EARNINGS</div>
      <div class="empty" style="padding:6px 12px">${esc(d.earnings.error)}</div>`;
  } catch (e) {
    const host = $("#cal-panel .panel-body");
    if (host) host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

/* ---------- ANALYSE HUB (ANL) ----------
   One screen that arranges the analysis tools by INTENT, the way a desk
   asks questions - not a menu of implementation names. Every card says
   plainly what the tool can and cannot claim. */

const ANL_GROUPS = [
  ["READ DIRECTION & POSITIONING", [
    ["brief", "BRF", "Daily analysis", "root to derivatives; facts and base rates, no verdict by design"],
    ["iv", "VOL", "Volatility", "smile, cone, local IV rank (real days only), intraday ATM path"],
    ["volume", "FLW", "Volume & flow", "profile, surge, OBV — refuses zero-volume tapes by name"],
    ["oicharts", "OIC", "OI & straddle intraday", "per-strike walls through the day; ATM premium path; any contract's path"],
    ["oieod", "OIE", "OI & straddle, end of day", "OI by strike with the session's change; six strikes through the series; ATM straddle by session — NSE bhavcopies"],
    ["fiidii", "FII", "FII / DII positioning", "NSE's own file through time; fact, not signal — the 4y screen found no edge"],
    ["signals", "SIG", "Technical signals", "candle patterns WITH their measured record — most mean nothing, shown"],
  ]],
  ["FIND & TEST TRADES", [
    ["screener", "SCR", "Screener", "rule-based scan over real dailies"],
    ["heatmap", "MAP", "Heatmap", "sector-grouped day moves; equal tiles, no fake cap weights"],
    ["payoff", "PAY", "Payoff builder", "strategy P&L at expiry, real lots"],
    ["lab", "LAB", "Lab", "models with a written hypothesis on any market, scored so they can fail: DSR, timing, robustness"],
    ["backtest", "BLD", "Rule builder", "point-and-click rules with stops and sessions; score them in the Lab"],
    ["viz", "QNT", "Quant lab", "surfaces, Monte Carlo on real returns, Heston, VaR"],
    ["mlstudio", "MLS", "ML studio", "chronological split, baseline always shown"],
  ]],
  ["CONTEXT", [
    ["macro", "MAC", "Macro — India", "RBI policy corridor read from RBI, and the long-run series behind it — every rate carries the label it was found under"],
    ["news", "NWS", "News intelligence", "time-sorted, sector-grouped wires with sentiment provenance"],
    ["calendar", "CAL", "Calendar", "expiries from the contract master; refusals where no source exists"],
    ["workspace", "WSP", "Workspace", "saved layouts and notes"],
  ]],
];
const ANL_VIEWS = new Set(ANL_GROUPS.flatMap(([, items]) => items.map(([id]) => id)));

function renderAnalyse(view) {
  view.innerHTML = `
    <div style="display:grid;gap:12px">
      ${ANL_GROUPS.map(([title, items]) => panel({
        title, flush: true,
        body: `<div class="anl-grid">
          ${items.map(([id, code, name, desc]) => `
            <button class="anl-card" data-view="${id}">
              <span class="anl-code">${code}</span>
              <span class="anl-name">${esc(name)}</span>
              <span class="anl-desc">${esc(desc)}</span>
            </button>`).join("")}
        </div>`,
      })).join("")}
    </div>`;
  view.querySelectorAll(".anl-card").forEach((b) => {
    b.onclick = () => show(b.dataset.view);
  });
}

/* ---------- OI & STRADDLE CHARTS (OIC) ----------
   The wall-watch: per-strike OI through the day's captures, beside the ATM
   straddle/strangle premium path. Both read the chain snapshot store, so
   coverage is the capture's own - it starts when the session had a live
   token, and the panel says exactly that instead of drawing from the open. */

const OIC_COLORS = ["#f0a826", "#58a6ff", "#3fb950", "#f85149", "#bc8cff", "#d29922"];

async function renderOICharts(view, params = {}) {
  if (params.symbol) state.symbol = params.symbol.toUpperCase();
  const sym = state.symbol;
  view.innerHTML = panel({
    title: `OI & STRADDLE — <span class="hl">${esc(sym)}</span> INTRADAY, FRONT EXPIRY`,
    id: "oic-panel", flush: true,
    meta: `<span class="controls"><input class="in" id="oic-sym" value="${esc(sym)}" size="9">
           <button class="btn" id="oic-go">LOAD</button>
           <input class="in" id="oic-strike" placeholder="strike" size="7" title="chart one contract's CE/PE premium path">
           <button class="btn" id="oic-k">CONTRACT</button></span> <span id="oic-upd">…</span>`,
    body: loading("reading today's snapshots"),
  });
  $("#oic-go").onclick = () => show("oicharts", { symbol: $("#oic-sym").value });
  $("#oic-sym").onkeydown = (e) => { if (e.key === "Enter") $("#oic-go").click(); };
  const draw = async () => {
    try {
      const [oi, st] = await Promise.all([
        getJSON(`/api/oi/${encodeURIComponent(sym)}`),
        getJSON(`/api/straddle/${encodeURIComponent(sym)}`),
      ]);
      const host = $("#oic-panel .panel-body");
      if (!host) return;
      if (oi.error && st.error) {
        host.innerHTML = `<div class="empty">${esc(oi.error)}</div>`;
        return;
      }
      $("#oic-upd").innerHTML = stamp(`EXP ${esc(oi.expiry || st.expiry)} · ${(oi.times || []).length} SNAPSHOTS`)
        + " " + ageStamp((oi.times || []).length ? oi.times[oi.times.length - 1] : null);
      host.innerHTML = `
        <div class="panel-title" style="padding:8px 12px 2px">PUT OI BY STRIKE <span class="faint">the defense</span></div>
        <div style="padding:2px 12px"><canvas class="plot" id="oic-puts"></canvas></div>
        <div class="panel-title" style="padding:8px 12px 2px">CALL OI BY STRIKE <span class="faint">the ceiling</span></div>
        <div style="padding:2px 12px"><canvas class="plot" id="oic-calls"></canvas></div>
        <div id="oic-legend" class="empty" style="padding:4px 12px"></div>
        <div id="oic-contract"></div>
        <div class="panel-title" style="padding:8px 12px 2px">ATM STRADDLE / STRANGLE PREMIUM</div>
        <div style="padding:2px 12px"><canvas class="plot" id="oic-strad"></canvas></div>
        <div class="empty" style="padding:4px 12px"><span class="faint">${esc(st.note || "")} · ${esc(st.price_basis || "")}</span></div>
        <div class="empty" style="padding:2px 12px"><span class="faint">${esc(oi.note || "")}</span></div>`;
      if (!oi.error) {
        const xs = oi.times.map((t) => Date.parse(t));
        const mk = (side) => oi.strikes.map((k, i) => ({
          points: xs.map((x, j) => ({ x, y: oi.series[String(k)][side][j] })),
          color: OIC_COLORS[i % OIC_COLORS.length], width: 1.4,
        }));
        linePlot($("#oic-puts"), mk("put_oi"),
          { height: 150, fmtY: (v) => fmt.compact(v), fmtX: (v) => fmt.ist(new Date(v)) });
        linePlot($("#oic-calls"), mk("call_oi"),
          { height: 150, fmtY: (v) => fmt.compact(v), fmtX: (v) => fmt.ist(new Date(v)) });
        $("#oic-legend").innerHTML = oi.strikes.map((k, i) =>
          `<span style="color:${OIC_COLORS[i % OIC_COLORS.length]}">■ ${fmt.i(k)}</span>`).join(" ");
      }
      if (!st.error) {
        const pts = st.path.filter((r) => r.straddle != null);
        linePlot($("#oic-strad"), [
          { points: pts.map((r) => ({ x: Date.parse(r.ts), y: r.straddle })), color: "#f0a826", width: 1.6 },
          { points: st.path.filter((r) => r.strangle != null)
              .map((r) => ({ x: Date.parse(r.ts), y: r.strangle })), color: "#58a6ff", width: 1.2 },
        ], { height: 150, fmtY: (v) => "₹" + fmt.n(v, 1), fmtX: (v) => fmt.ist(new Date(v)) });
      }
    } catch (e) {
      const host = $("#oic-panel .panel-body");
      if (host) host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  };
  const drawContract = async () => {
    const k = parseFloat($("#oic-strike").value);
    if (!k) return;
    const hostc = $("#oic-contract");
    if (!hostc) return;
    try {
      const d = await getJSON(`/api/option_path/${encodeURIComponent(sym)}?strike=${k}`);
      if (d.error) {
        hostc.innerHTML = `<div class="empty" style="padding:6px 12px">${esc(d.error)}${
          d.nearest ? ` — nearest captured: ${fmt.i(d.nearest)}` : ""}</div>`;
        return;
      }
      hostc.innerHTML = `
        <div class="panel-title" style="padding:8px 12px 2px">CONTRACT ${fmt.i(d.strike)} <span class="faint">CE amber · PE blue · ${esc(d.price_basis)}</span></div>
        <div style="padding:2px 12px"><canvas class="plot" id="oic-kchart"></canvas></div>`;
      linePlot($("#oic-kchart"), [
        { points: d.path.filter((r) => r.ce != null).map((r) => ({ x: Date.parse(r.ts), y: r.ce })), color: "#f0a826", width: 1.5 },
        { points: d.path.filter((r) => r.pe != null).map((r) => ({ x: Date.parse(r.ts), y: r.pe })), color: "#58a6ff", width: 1.5 },
      ], { height: 140, fmtY: (v) => "₹" + fmt.n(v, 1), fmtX: (v) => fmt.ist(new Date(v)) });
    } catch (e) {
      hostc.innerHTML = `<div class="empty" style="padding:6px 12px">${esc(e.message)}</div>`;
    }
  };
  $("#oic-k").onclick = drawContract;
  $("#oic-strike").onkeydown = (e) => { if (e.key === "Enter") drawContract(); };
  draw();
  addTimer("oicharts:refresh", draw, 120000);
}

/* ---------- OI & straddle, end of day (OIE) ----------
   The same three questions as OIC, asked of NSE's bhavcopies instead of
   today's snapshots: OI by strike with the session's change, one series' OI
   through its life at six strikes, and the ATM straddle session by session.
   Drawn as SVG so every mark has its own hover and the TABLE twin carries
   every number. Call/put marks use --call/--put, a pair stepped off
   --down/--up so it stays apart under deuteranopia; position or a CE/PE
   label always carries the side too. */

const OE_NS = "http://www.w3.org/2000/svg";
const MON3 = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
const oeDay = (iso) => { const [, m, d] = String(iso).split("-"); return `${d} ${MON3[+m - 1]}`; };
// Strikes, premiums and ticks keep the decimals they have: ITC lists 267.5, IDEA's straddle is ₹0.91.
const oeK = (v) => (v == null || Number.isNaN(+v) ? "—" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 }));
const oePx = (v, traded) => (v == null ? "—" : fmt.n(v) + (traded ? "" : "*"));
const oeOrd = (n) => { const t = n % 100, u = n % 10; return n + (t >= 11 && t <= 13 ? "th" : u === 1 ? "st" : u === 2 ? "nd" : u === 3 ? "rd" : "th"); };
const oeSigned = (v) => (v > 0 ? "+" : v < 0 ? "−" : "") + fmt.compact(Math.abs(v));
const oeColors = () => {
  const s = getComputedStyle(document.documentElement), v = (n) => s.getPropertyValue(n).trim();
  return { call: v("--call"), put: v("--put"), amber: v("--amber"), grid: v("--stroke-soft"),
           axis: v("--stroke"), text: v("--text"), dim: v("--text-dim"), faint: v("--text-faint"),
           blue: v("--blue"), bg: v("--bg-panel") };
};
const oeNode = (tag, attrs = {}, parent) => {
  const n = document.createElementNS(OE_NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
};
const oeText = (parent, x, y, s, attrs = {}) => {
  const t = oeNode("text", { x, y, ...attrs }, parent);
  t.textContent = s;
  return t;
};
const oeEl = (tag, cls, s) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (s != null) n.textContent = s;
  return n;
};
const oeNice = (v) => {
  if (!(v > 0)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v))), m = v / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
};
const oeRange = (lo, hi, step) => {
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(v);
  return out;
};

function oeTip() {
  const tip = oeEl("div", "oe-tip");
  tip.setAttribute("role", "status");
  document.body.appendChild(tip);
  onTeardown(() => tip.remove());
  return {
    show(ev, head, rows) {
      tip.replaceChildren(oeEl("div", "h", head));
      for (const r of rows) {
        const row = oeEl("div", "r");
        if (r.color) { const k = oeEl("span", "oe-ln"); k.style.background = r.color; row.appendChild(k); }
        row.append(oeEl("span", "n", r.label), oeEl("b", null, r.value));
        tip.appendChild(row);
      }
      tip.style.display = "block";
      const pad = 14, w = tip.offsetWidth, h = tip.offsetHeight;
      let x = ev.clientX + pad, y = ev.clientY + pad;
      if (x + w > innerWidth - 8) x = ev.clientX - w - pad;
      if (y + h > innerHeight - 8) y = ev.clientY - h - pad;
      tip.style.left = Math.max(8, x) + "px";
      tip.style.top = Math.max(8, y) + "px";
    },
    hide() { tip.style.display = "none"; },
  };
}
const oeAnchor = (node) => { const r = node.getBoundingClientRect(); return { clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 }; };

function oeLegend(box, items) {
  box.replaceChildren();
  for (const it of items) {
    if (it.note) { box.appendChild(oeEl("span", "lg faint", it.note)); continue; }
    const g = oeEl("span", "lg"), s = oeEl("span", it.line ? "oe-ln" : "oe-sw");
    s.style.background = it.color;
    if (it.opacity) s.style.opacity = it.opacity;
    g.append(s, document.createTextNode(it.label));
    box.appendChild(g);
  }
}

function oeTable(host, head, rows, mark) {
  const t = oeEl("table", "tbl"), th = oeEl("thead"), tr = oeEl("tr");
  head.forEach((c) => tr.appendChild(oeEl("th", null, c)));
  th.appendChild(tr);
  t.appendChild(th);
  const tb = oeEl("tbody");
  rows.forEach((r, i) => {
    const row = oeEl("tr", i === mark ? "atm-row" : null);
    r.forEach((c) => row.appendChild(oeEl("td", null, c)));
    tb.appendChild(row);
  });
  t.appendChild(tb);
  host.replaceChildren(t);
}

function oePanel(id, title, meta) {
  return `<section class="panel oe-panel" id="${id}">
    <div class="panel-head"><span class="panel-title">${title}</span><span class="panel-meta" id="${id}-meta">${meta}</span>
      <span class="oe-seg" role="group" aria-label="View"><button type="button" data-v="chart" aria-pressed="true">CHART</button><button type="button" data-v="table" aria-pressed="false">TABLE</button></span>
    </div>
    <div id="${id}-top"></div>
    <div class="oe-body" data-view="chart">${loading("reading bhavcopies")}</div>
    <div class="oe-body oe-tblwrap" data-view="table" hidden></div>
  </section>`;
}

function oeToggles(id, renderTable, redraw, tip) {
  const p = $(`#${id}`);
  p.querySelectorAll(".oe-seg button").forEach((b) => b.addEventListener("click", () => {
    const v = b.dataset.v;
    p.querySelectorAll(".oe-seg button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    p.querySelectorAll("[data-view]").forEach((x) => { x.hidden = x.dataset.view !== v; });
    if (v === "table") renderTable(p.querySelector('[data-view="table"]'));
    else redraw();
    tip.hide();
  }));
}
const oeVisible = (id) => { const c = $(`#${id} [data-view="chart"]`); return c && !c.hidden; };

function oeLine(svg, opts) {
  const C = opts.colors;
  svg.replaceChildren();
  const ps = getComputedStyle(svg.parentElement);
  const W = svg.parentElement.clientWidth - parseFloat(ps.paddingLeft) - parseFloat(ps.paddingRight), H = opts.height;
  const L = opts.left || 46, R = opts.right || 10, T = 8, B = opts.xAxis ? 20 : 6;
  if (W < L + R + 40) return { at() {}, clear() {}, index: () => 0 };
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("width", W);
  svg.setAttribute("height", H);
  const n = opts.n, x = (i) => L + (n === 1 ? 0 : (i / (n - 1)) * (W - L - R));
  const [lo, hi] = opts.domain, y = (v) => T + (1 - (v - lo) / (hi - lo || 1)) * (H - T - B);
  for (const t of opts.ticks) {
    oeNode("line", { x1: L, x2: W - R, y1: y(t), y2: y(t), stroke: C.grid, "stroke-width": 1 }, svg);
    oeText(svg, L - 6, y(t) + 3, opts.fmt(t), { "text-anchor": "end", fill: C.faint, "font-size": 9 });
  }
  for (const m of opts.marks || []) oeNode("line", { x1: x(m), x2: x(m), y1: T, y2: H - B, stroke: C.axis, "stroke-width": 1 }, svg);
  if (opts.xAxis) for (const i of opts.xTicks) oeText(svg, x(i), H - 6, opts.xAxis(i), { "text-anchor": "middle", fill: C.faint, "font-size": 9 });
  for (const s of opts.series) {
    let d = "", pen = false;
    s.values.forEach((v, i) => {
      if (v == null) { pen = false; return; }
      d += (pen ? "L" : "M") + x(i).toFixed(1) + "," + y(v).toFixed(1);
      pen = true;
    });
    oeNode("path", { d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
  }
  if (opts.endLabels) oeEnds(svg, opts.series, x(n - 1), y, C);
  const cross = oeNode("line", { y1: T, y2: H - B, stroke: C.dim, "stroke-width": 1, opacity: 0 }, svg);
  const dots = opts.series.map((s) => oeNode("circle", { r: 4, fill: s.color, stroke: C.bg, "stroke-width": 2, opacity: 0 }, svg));
  const api = {
    at(i) {
      cross.setAttribute("x1", x(i));
      cross.setAttribute("x2", x(i));
      cross.setAttribute("opacity", 1);
      opts.series.forEach((s, k) => {
        const v = s.values[i];
        if (v == null) { dots[k].setAttribute("opacity", 0); return; }
        dots[k].setAttribute("cx", x(i));
        dots[k].setAttribute("cy", y(v));
        dots[k].setAttribute("opacity", 1);
      });
    },
    clear() { cross.setAttribute("opacity", 0); dots.forEach((d) => d.setAttribute("opacity", 0)); },
    index(clientX) {
      const r = svg.getBoundingClientRect(), px = ((clientX - r.left) / r.width) * W;
      return Math.max(0, Math.min(n - 1, Math.round(((px - L) / (W - L - R || 1)) * (n - 1))));
    },
  };
  const hit = oeNode("rect", { x: L, y: 0, width: Math.max(0, W - L - R + 6), height: H, fill: "transparent" }, svg);
  hit.addEventListener("pointermove", (ev) => opts.onHover(api.index(ev.clientX), ev));
  hit.addEventListener("pointerleave", () => opts.onLeave());
  return api;
}

// End labels that would overlap are pushed apart and tied back to their line.
function oeEnds(svg, series, x, y, C) {
  const items = series.map((s) => ({ s, v: s.values[s.values.length - 1] })).filter((o) => o.v != null)
    .map((o) => ({ ...o, y0: y(o.v), y1: y(o.v) })).sort((a, b) => a.y0 - b.y0);
  for (let i = 1; i < items.length; i++) if (items[i].y1 - items[i - 1].y1 < 11) items[i].y1 = items[i - 1].y1 + 11;
  for (const o of items) {
    if (Math.abs(o.y1 - o.y0) > 1) oeNode("line", { x1: x + 2, y1: o.y0, x2: x + 7, y2: o.y1, stroke: C.faint, "stroke-width": 1 }, svg);
    oeText(svg, x + 9, o.y1 + 3, `${o.s.short} ${fmt.compact(o.v)}`, { fill: C.text, "font-size": 9.5 });
  }
}

function oeBarPath(x, y, w, h, dir) {
  const r = Math.min(2, w);
  if (dir > 0) return `M${x},${y}h${w - r}a${r},${r} 0 0 1 ${r},${r}v${h - 2 * r}a${r},${r} 0 0 1 ${-r},${r}h${-(w - r)}z`;
  return `M${x + w},${y}h${-(w - r)}a${r},${r} 0 0 0 ${-r},${r}v${h - 2 * r}a${r},${r} 0 0 0 ${r},${r}h${w - r}z`;
}

function oeStrikes(a, svg, C, tip) {
  svg.replaceChildren();
  const W = svg.parentElement.clientWidth - 20, rowH = 18, bar = 12, mid = 96, top = 18;
  if (W < mid + 60) return;
  const rows = [...a.rows].sort((p, q) => q.strike - p.strike);
  const H = top + rows.length * rowH + 36;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("width", W);
  svg.setAttribute("height", H);
  const half = (W - mid) / 2, cx = W / 2, room = half > 150 ? 46 : 0;
  const max = Math.max(1, ...rows.flatMap((r) => [r.call_oi, r.put_oi, r.call_oi - r.call_oi_change, r.put_oi - r.put_oi_change]));
  const sx = (v) => (Math.max(0, v) / max) * (half - room - 4);
  const head = { fill: C.blue, "font-size": 9.5, "letter-spacing": "0.1em" };
  oeText(svg, cx - mid / 2 - 6, 11, "PUT OI", { "text-anchor": "end", ...head });
  oeText(svg, cx, 11, "STRIKE", { "text-anchor": "middle", ...head });
  oeText(svg, cx + mid / 2 + 6, 11, "CALL OI", head);
  const base = top + rows.length * rowH;
  for (const f of [0.25, 0.5, 0.75, 1]) {
    const dx = sx(max * f);
    for (const xx of [cx - mid / 2 - dx, cx + mid / 2 + dx]) oeNode("line", { x1: xx, x2: xx, y1: top, y2: base, stroke: C.grid, "stroke-width": 1 }, svg);
    if (f === 0.5 || f === 1) for (const xx of [cx - mid / 2 - dx, cx + mid / 2 + dx]) {
      oeText(svg, xx, base + 14, fmt.compact(max * f), { "text-anchor": "middle", fill: C.faint, "font-size": 9 });
    }
  }
  const topC = rows.reduce((p, r) => (r.call_oi > p.call_oi ? r : p)), topP = rows.reduce((p, r) => (r.put_oi > p.put_oi ? r : p));
  rows.forEach((r, i) => {
    const y = top + i * rowH, yb = y + (rowH - bar) / 2, atm = r.strike === a.atm_strike;
    if (atm) oeNode("rect", { x: cx - mid / 2, y, width: mid, height: rowH, fill: "rgba(255,166,43,0.14)" }, svg);
    const side = (oi, d, color, dir) => {
      const add = Math.max(d, 0), x0 = dir < 0 ? cx - mid / 2 : cx + mid / 2;
      const wC = sx(oi - add), wA = sx(add), gap = wC > 0 && wA > 0 ? 2 : 0;
      if (d < 0) {
        const wY = sx(oi - d);
        oeNode("rect", { x: dir < 0 ? x0 - wY : x0, y: yb, width: wY, height: bar, fill: color, opacity: 0.16 }, svg);
      }
      if (wC > 0) oeNode("rect", { x: dir < 0 ? x0 - wC : x0, y: yb, width: wC, height: bar, fill: color, opacity: 0.45 }, svg);
      if (wA > 0) oeNode("path", { d: oeBarPath(dir < 0 ? x0 - wC - gap - wA : x0 + wC + gap, yb, wA, bar, dir), fill: color }, svg);
      return x0 + dir * (sx(Math.max(oi, oi - d)) + 5);
    };
    const pEnd = side(r.put_oi, r.put_oi_change, C.put, -1), cEnd = side(r.call_oi, r.call_oi_change, C.call, 1);
    oeText(svg, cx, y + rowH / 2 + 3.5, oeK(r.strike), { "text-anchor": "middle", fill: atm ? C.amber : C.text, "font-size": 11, "font-weight": 700 });
    const tags = [r.strike === a.max_pain && "MP", r.strike === a.call_wall && "CW", r.strike === a.put_wall && "PW"].filter(Boolean);
    if (tags.length) oeText(svg, cx + mid / 2 - 4, y + rowH / 2 + 3, tags.join(" "), { "text-anchor": "end", fill: C.blue, "font-size": 8.5 });
    if (room && r === topP) oeText(svg, pEnd, y + rowH / 2 + 3.5, fmt.compact(r.put_oi), { "text-anchor": "end", fill: C.text, "font-size": 10 });
    if (room && r === topC) oeText(svg, cEnd, y + rowH / 2 + 3.5, fmt.compact(r.call_oi), { fill: C.text, "font-size": 10 });
    const hit = oeNode("rect", { x: 0, y, width: W, height: rowH, fill: "transparent", class: "oe-hit", tabindex: 0,
      "aria-label": `${r.strike}: put ${Math.round(r.put_oi)}, change ${Math.round(r.put_oi_change)}; call ${Math.round(r.call_oi)}, change ${Math.round(r.call_oi_change)}` }, svg);
    const show_ = (ev) => {
      hit.setAttribute("fill", "rgba(255,255,255,0.04)");
      tip.show(ev, `STRIKE ${oeK(r.strike)} · ${oeDay(a.expiry)}`, [
        { color: C.put, label: "PE OI", value: `${fmt.compact(r.put_oi)}  ${oeSigned(r.put_oi_change)}` },
        { color: C.call, label: "CE OI", value: `${fmt.compact(r.call_oi)}  ${oeSigned(r.call_oi_change)}` },
        { label: "PCR AT STRIKE", value: r.call_oi ? (r.put_oi / r.call_oi).toFixed(2) : "—" },
        { label: "PE / CE", value: `${oePx(r.put_price, r.put_traded)} / ${oePx(r.call_price, r.call_traded)}` }]);
    };
    const off = () => { hit.setAttribute("fill", "transparent"); tip.hide(); };
    hit.addEventListener("pointermove", show_);
    hit.addEventListener("focus", () => show_(oeAnchor(hit)));
    hit.addEventListener("pointerleave", off);
    hit.addEventListener("blur", off);
  });
  const ks = rows.map((r) => r.strike), i = ks.findIndex((k) => k < a.spot);
  if (i > 0) {
    const yS = top + (i - 1) * rowH + rowH / 2 + ((ks[i - 1] - a.spot) / (ks[i - 1] - ks[i])) * rowH;
    oeNode("line", { x1: 0, x2: W, y1: yS, y2: yS, stroke: C.amber, "stroke-width": 1, "pointer-events": "none" }, svg);
    oeText(svg, 2, yS - 3, `SPOT ${fmt.n(a.spot, 1)}`, { fill: C.amber, "font-size": 9, "pointer-events": "none" });
  }
  if (a.put_wall != null && a.put_wall < ks[ks.length - 1]) oeText(svg, 2, base + 30, `PUT WALL ${oeK(a.put_wall)} ↓ below range`, { fill: C.dim, "font-size": 9 });
  if (a.call_wall != null && a.call_wall > ks[0]) oeText(svg, W - 2, 11, `CALL WALL ${oeK(a.call_wall)} ↑`, { "text-anchor": "end", fill: C.dim, "font-size": 9 });
}

async function renderOIEOD(view, params = {}) {
  if (params.symbol) state.symbol = params.symbol.toUpperCase();
  const sym = state.symbol;
  view.innerHTML = `
    <div class="oe-filters">
      <span class="k">SYMBOL</span><input class="in" id="oe-sym" value="${esc(sym)}" size="10">
      <span class="k">EXPIRY</span><select class="in" id="oe-exp"><option value="">front</option></select>
      <button class="btn" id="oe-go">LOAD</button>
      <span class="faint" id="oe-asof"></span>
    </div>
    ${oePanel("oe-a", "OI by strike", "bright = added this session · dim = carried in · ghost = cut")}
    ${oePanel("oe-b", "OI over time · six strikes", "")}
    ${oePanel("oe-c", "ATM straddle · nearest expiry", "")}`;
  const go = () => {
    const s = $("#oe-sym").value.trim().toUpperCase();
    show("oieod", { symbol: s, expiry: s === sym ? $("#oe-exp").value : "" });
  };
  $("#oe-go").onclick = go;
  $("#oe-sym").onkeydown = (e) => { if (e.key === "Enter") go(); };
  const tip = oeTip();
  let d;
  try {
    d = await getJSON(`/api/oi_eod/${encodeURIComponent(sym)}${params.expiry ? `?expiry=${encodeURIComponent(params.expiry)}` : ""}`,
      { timeoutMs: 90000 });
  } catch (e) {
    if (!view.isConnected) return;
    view.querySelectorAll(".oe-body[data-view=chart]").forEach((b) => { b.innerHTML = `<div class="empty">${esc(e.message)}</div>`; });
    return;
  }
  if (!view.isConnected) return;
  if (d.error) {
    view.querySelectorAll(".oe-body[data-view=chart]").forEach((b) => { b.innerHTML = `<div class="empty">${esc(d.error)}</div>`; });
    return;
  }
  const sel = $("#oe-exp");
  sel.innerHTML = (d.expiries || []).map((e) => `<option value="${esc(e)}"${e === d.expiry ? " selected" : ""}>${esc(oeDay(e))} ${esc(e.slice(0, 4))}</option>`).join("");
  sel.onchange = go;
  $("#oe-asof").textContent = `${d.source} · as of ${oeDay(d.as_of)} ${d.as_of.slice(0, 4)}`;
  const C = oeColors();
  const fail = (id, err) => { $(`#${id} [data-view=chart]`).innerHTML = `<div class="empty">${esc(err)}</div>`; };

  const a = d.by_strike;
  const drawA = () => {
    const host = $("#oe-a [data-view=chart]");
    if (!host || a.error || !oeVisible("oe-a")) return;
    if (!host.querySelector("svg")) host.replaceChildren(oeNode("svg", { role: "img", "aria-label": "Open interest by strike, puts left and calls right" }));
    oeStrikes(a, host.querySelector("svg"), C, tip);
  };
  if (a.error) fail("oe-a", a.error);
  else {
    $("#oe-a-meta").textContent = `${oeDay(a.expiry)} expiry · ${a.unit} · bright = added this session · dim = carried in · ghost = cut`;
    const top = $("#oe-a-top");
    const stats = oeEl("div", "oe-stats");
    for (const [k, v, ch] of [["SPOT", fmt.n(a.spot, 1)], ["PCR OI", a.pcr == null ? "—" : a.pcr.toFixed(2)],
      ["MAX PAIN", oeK(a.max_pain)], ["CALL WALL", oeK(a.call_wall)], ["PUT WALL", oeK(a.put_wall)],
      ["CE OI", fmt.compact(a.totals.call_oi), a.totals.call_oi_change], ["PE OI", fmt.compact(a.totals.put_oi), a.totals.put_oi_change]]) {
      const s = oeEl("span", "oe-stat");
      s.append(oeEl("span", "k", k), oeEl("span", "v", v));
      if (ch != null) s.appendChild(oeEl("span", "d " + (ch >= 0 ? "up" : "down"), oeSigned(ch)));
      stats.appendChild(s);
    }
    const lg = oeEl("div", "oe-legend");
    oeLegend(lg, [{ color: C.put, label: "PUT OI" }, { color: C.call, label: "CALL OI" },
      { color: C.dim, label: "bright: added this session" }, { color: C.dim, opacity: 0.45, label: "dim: carried in" },
      { color: C.dim, opacity: 0.16, label: "ghost: cut this session" }, { note: "* settle price, no trade" }]);
    top.replaceChildren(stats, lg);
    drawA();
    oeToggles("oe-a", (host) => {
      const rows = [...a.rows].sort((p, q) => q.strike - p.strike);
      oeTable(host, ["STRIKE", "PE OI", "PE ΔOI", "PE PRICE", "CE PRICE", "CE ΔOI", "CE OI"], rows.map((r) => [
        oeK(r.strike), fmt.compact(r.put_oi), oeSigned(r.put_oi_change), oePx(r.put_price, r.put_traded),
        oePx(r.call_price, r.call_traded), oeSigned(r.call_oi_change), fmt.compact(r.call_oi)]),
      rows.findIndex((r) => r.strike === a.atm_strike));
    }, drawA, tip);
  }

  const b = d.history;
  let bCharts = [];
  const drawB = () => {
    const host = $("#oe-b [data-view=chart]");
    if (!host || b.error || !oeVisible("oe-b")) return;
    const n = b.days.length, xt = [...new Set([0, Math.floor((n - 1) / 2), n - 1])];
    const vals = Object.values(b.oi).flatMap((o) => [...o.call, ...o.put]).filter((v) => v != null);
    const bmax = oeNice(Math.max(1, ...vals));
    const sMin = Math.min(...b.spot), sMax = Math.max(...b.spot);
    const grain = oeNice((sMax - sMin) / 2 || sMax * 0.01);
    const sDom = [Math.floor(sMin / grain) * grain, Math.ceil(sMax / grain) * grain || sMax + grain];
    const last = b.spot[n - 1];
    const near = b.strikes.reduce((p, k) => (Math.abs(k - last) < Math.abs(p - last) ? k : p));
    host.innerHTML = `<div class="oe-sub">${esc(sym)} CLOSE <span class="t">${esc(fmt.n(b.spot[0], 1))} → ${esc(fmt.n(last, 1))}</span></div>
      <svg id="oe-b-spot" role="img" aria-label="Underlying close over the series"></svg><div class="oe-grid"></div>`;
    const grid = host.querySelector(".oe-grid");
    const hover = (i, ev, k) => {
      bCharts.forEach((c) => c.at(i));
      const rows = [{ label: sym, value: fmt.n(b.spot[i], 1) }];
      if (k != null) rows.push({ color: C.put, label: `${oeK(k)} PE`, value: fmt.compact(b.oi[k].put[i]) },
        { color: C.call, label: `${oeK(k)} CE`, value: fmt.compact(b.oi[k].call[i]) });
      tip.show(ev, `${oeDay(b.days[i])} ${b.days[i].slice(0, 4)}`, rows);
    };
    const leave = () => { bCharts.forEach((c) => c.clear()); tip.hide(); };
    bCharts = [oeLine(host.querySelector("#oe-b-spot"), { colors: C, n, height: 64, domain: sDom, ticks: oeRange(sDom[0], sDom[1], grain),
      fmt: (v) => oeK(v), series: [{ color: C.amber, values: b.spot }], onHover: (i, ev) => hover(i, ev, null), onLeave: leave, right: 54, left: 52 })];
    for (const k of b.strikes) {
      const f = oeEl("div", "oe-facet"), t = oeEl("h3", null, oeK(k)), dist = k - last;
      t.appendChild(oeEl("span", "t", `${dist >= 0 ? "+" : "−"}${oeK(Math.abs(dist))} from spot`));
      if (k === near) t.appendChild(oeEl("span", "atm", "ATM"));
      f.appendChild(t);
      const svg = oeNode("svg", { role: "img", "aria-label": `Open interest at ${k}` }, f);
      grid.appendChild(f);
      bCharts.push(oeLine(svg, { colors: C, n, height: 116, domain: [0, bmax], ticks: oeRange(0, bmax, bmax / 2), fmt: (v) => fmt.compact(v),
        right: 54, left: 40, xAxis: (i) => oeDay(b.days[i]), xTicks: xt, endLabels: true,
        series: [{ color: C.put, values: b.oi[String(k)].put, short: "PE" }, { color: C.call, values: b.oi[String(k)].call, short: "CE" }],
        onHover: (i, ev) => hover(i, ev, String(k)), onLeave: leave }));
    }
  };
  if (b.error) fail("oe-b", b.error);
  else {
    $("#oe-b-meta").textContent = `${oeDay(b.expiry)} series · ${b.days.length} sessions ${oeDay(b.days[0])} – ${oeDay(b.days[b.days.length - 1])} · ${b.listed ? `listed ${oeDay(b.listed)}` : `listed before ${oeDay(b.listed_before)}`}`;
    const lg = oeEl("div", "oe-legend");
    oeLegend(lg, [{ color: C.put, line: true, label: "PE OI (put)" }, { color: C.call, line: true, label: "CE OI (call)" },
      { note: `${b.unit} · one scale across all six panels` }]);
    $("#oe-b-top").replaceChildren(lg);
    drawB();
    oeToggles("oe-b", (host) => oeTable(host, ["SESSION", sym, ...b.strikes.flatMap((k) => [`${oeK(k)} PE`, `${oeK(k)} CE`])],
      b.days.map((day, i) => [oeDay(day), fmt.n(b.spot[i], 1), ...b.strikes.flatMap((k) => [fmt.compact(b.oi[String(k)].put[i]), fmt.compact(b.oi[String(k)].call[i])])])),
    drawB, tip);
  }

  const cs = (d.straddle && d.straddle.rows) || [];
  const drawC = () => {
    const host = $("#oe-c [data-view=chart]");
    if (!host || !cs.length || !oeVisible("oe-c")) return;
    const n = cs.length, rolls = [];
    for (let i = 1; i < n; i++) if (cs[i].expiry !== cs[i - 1].expiry) rolls.push(i);
    const xt = [...new Set([0, Math.round((n - 1) / 3), Math.round((2 * (n - 1)) / 3), n - 1])];
    const spot = cs.map((c) => c.spot), str = cs.map((c) => c.straddle);
    const grain = oeNice((Math.max(...spot) - Math.min(...spot)) / 3 || Math.max(...spot) * 0.01);
    const sDom = [Math.floor(Math.min(...spot) / grain) * grain, Math.ceil(Math.max(...spot) / grain) * grain];
    const tMax = oeNice(Math.max(...str));
    host.innerHTML = `<div class="oe-sub">${esc(sym)} CLOSE</div><svg id="oe-c-spot" role="img" aria-label="Underlying close"></svg>
      <div class="oe-sub">ATM STRADDLE · CE + PE AT THE STRIKE NEAREST THE CLOSE <span class="t">thin rules = expiry roll</span></div>
      <svg id="oe-c-str" role="img" aria-label="ATM straddle premium"></svg>`;
    const charts = [];
    const hover = (i, ev) => {
      charts.forEach((c) => c.at(i));
      const c = cs[i];
      tip.show(ev, `${oeDay(c.date)} ${c.date.slice(0, 4)}`, [{ label: sym, value: fmt.n(c.spot, 1) },
        { color: C.amber, label: `STRADDLE ${oeK(c.strike)}`, value: "₹" + fmt.n(c.straddle) + (c.traded ? "" : "*") },
        { label: "IMPLIED MOVE", value: "±" + c.implied_move_pct.toFixed(2) + "%" },
        { label: "EXPIRY", value: `${oeDay(c.expiry)} · ${c.sessions_to_expiry} to go` }]);
    };
    const leave = () => { charts.forEach((c) => c.clear()); tip.hide(); };
    charts.push(oeLine(host.querySelector("#oe-c-spot"), { colors: C, n, height: 92, domain: sDom, ticks: oeRange(sDom[0], sDom[1], grain),
      fmt: (v) => oeK(v), left: 52, series: [{ color: C.amber, values: spot }], marks: rolls, onHover: hover, onLeave: leave }));
    charts.push(oeLine(host.querySelector("#oe-c-str"), { colors: C, n, height: 150, domain: [0, tMax], ticks: oeRange(0, tMax, tMax / 4),
      fmt: (v) => oeK(v), left: 52, series: [{ color: C.amber, values: str }], marks: rolls, xAxis: (i) => oeDay(cs[i].date), xTicks: xt,
      onHover: hover, onLeave: leave }));
  };
  if (d.straddle.error) fail("oe-c", d.straddle.error);
  else if (!cs.length) fail("oe-c", "no session with a straddle on disk");
  else {
    const last = cs[cs.length - 1], vals = cs.map((c) => c.straddle);
    const lo = Math.min(...vals), hi = Math.max(...vals), pct = (vals.filter((v) => v < last.straddle).length / vals.length) * 100;
    $("#oe-c-meta").textContent = `${cs.length} sessions ${oeDay(cs[0].date)} – ${oeDay(last.date)} · end of day`;
    const tiles = oeEl("div", "oe-tiles");
    for (const [k, v, s] of [
      ["ATM STRADDLE", "₹" + fmt.n(last.straddle), `${oeK(last.strike)} CE + PE · ${oeDay(last.date)} close`],
      ["IMPLIED MOVE", "±" + last.implied_move_pct.toFixed(2) + "%", `±${fmt.n(last.straddle)} pts to the ${oeDay(last.expiry)} expiry`],
      ["TO EXPIRY", `${last.sessions_to_expiry} session${last.sessions_to_expiry === 1 ? "" : "s"}`, `${oeDay(last.expiry)} ${last.expiry.slice(0, 4)}`],
      [`${cs.length}-SESSION RANGE`, `₹${oeK(lo)} – ₹${oeK(hi)}`, `this session sits at the ${oeOrd(Math.round(pct))} percentile`]]) {
      const t = oeEl("div", "oe-tile");
      t.append(oeEl("div", "k", k), oeEl("div", "v", v), oeEl("div", "s", s));
      tiles.appendChild(t);
    }
    $("#oe-c-top").replaceChildren(tiles);
    drawC();
    oeToggles("oe-c", (host) => oeTable(host, ["SESSION", sym, "ATM", "STRADDLE", "IMPLIED", "EXPIRY", "TO GO"],
      [...cs].reverse().map((c) => [oeDay(c.date), fmt.n(c.spot, 1), oeK(c.strike), "₹" + fmt.n(c.straddle) + (c.traded ? "" : "*"),
        "±" + c.implied_move_pct.toFixed(2) + "%", oeDay(c.expiry), String(c.sessions_to_expiry)])), drawC, tip);
  }

  let rz;
  onView(window, "resize", () => { clearTimeout(rz); rz = setTimeout(() => { drawA(); drawB(); drawC(); }, 120); });
  onTeardown(() => clearTimeout(rz));
}

/* ---------- FII / DII (FII) ----------
   NSE's participant-wise positioning through time. Levels are structural
   (FII is net short index futures permanently - it hedges), the CHANGE is
   the read, and the 4-year screen found no next-day edge in either. This
   screen shows who is positioned where; it does not pretend to predict. */

const FII_COLORS = { FII: "#f0a826", Client: "#58a6ff", DII: "#3fb950", Pro: "#bc8cff" };
let fiiMode = "idx_fut_net";
let fiiWho = { FII: true, Client: true, DII: false, Pro: false };

async function renderFiiDii(view) {
  view.innerHTML = panel({
    title: "FII / DII — PARTICIPANT-WISE POSITIONING (NSE'S OWN FILE)",
    id: "fii-panel", flush: true,
    meta: `<span class="controls">
      <button class="btn fii-m" data-m="idx_fut_net">INDEX FUTURES</button>
      <button class="btn fii-m" data-m="idx_opt_net">INDEX OPTIONS</button>
      ${Object.keys(FII_COLORS).map((w) =>
        `<button class="btn fii-w" data-w="${w}" style="border-color:${FII_COLORS[w]}">${w}</button>`).join("")}
    </span> <span id="fii-upd">…</span>`,
    body: loading("reading the archive"),
  });
  const draw = async () => {
    try {
      const d = await getJSON("/api/participants?days=750");
      const host = $("#fii-panel .panel-body");
      if (!host) return;
      $("#fii-upd").innerHTML = stamp(`${d.days_on_disk} DAYS ON DISK`)
        + " " + ageStamp(d.as_of + "T18:00:00+05:30");
      const latest = d.latest || {};
      host.innerHTML = `
        <div style="padding:10px 12px"><canvas class="plot" id="fii-chart"></canvas></div>
        <div class="empty" style="padding:2px 12px">net contracts, direction-sign convention (long calls + short puts = bullish) ·
          window ${d.window_days} sessions</div>
        <table class="tbl"><thead><tr><th class="txt">WHO</th>
          <th>IDX FUT NET</th><th>Δ1D</th><th>IDX OPT NET</th><th>Δ1D</th><th class="txt">READ</th>
        </tr></thead><tbody>
          ${Object.entries(latest.by_participant || {}).map(([who, r]) => `<tr>
            <td class="txt sym" style="color:${FII_COLORS[who] || "inherit"}">${esc(who)}</td>
            <td class="${cls(r.idx_fut_net)}">${fmt.n(r.idx_fut_net, 0)}</td>
            <td class="${cls(r.idx_fut_net_chg)}">${r.idx_fut_net_chg == null ? "—" : fmt.n(r.idx_fut_net_chg, 0)}</td>
            <td class="${cls(r.idx_opt_net)}">${fmt.n(r.idx_opt_net, 0)}</td>
            <td class="${cls(r.idx_opt_net_chg)}">${r.idx_opt_net_chg == null ? "—" : fmt.n(r.idx_opt_net_chg, 0)}</td>
            <td class="txt ${r.read === "added bullish exposure" ? "up" : r.read === "added bearish exposure" ? "down" : "faint"}">${esc(r.read || "")}</td>
          </tr>`).join("")}
        </tbody></table>
        <div class="empty" style="padding:6px 12px"><span class="faint">${esc(d.caveat)}</span></div>`;
      const seriesList = Object.entries(d.series)
        .filter(([who]) => fiiWho[who])
        .map(([who, sr]) => ({
          points: sr.dates.map((dt, i) => ({ x: Date.parse(dt), y: sr[fiiMode][i] })),
          color: FII_COLORS[who] || "#8b949e", width: 1.5,
        }));
      if (seriesList.length) {
        linePlot($("#fii-chart"), seriesList, {
          height: 240, fmtY: (v) => fmt.compact(v),
          fmtX: (v) => new Date(v).toISOString().slice(5, 10),
        });
      }
      view.querySelectorAll(".fii-m").forEach((b) => {
        b.classList.toggle("active", b.dataset.m === fiiMode);
        b.onclick = () => { fiiMode = b.dataset.m; draw(); };
      });
      view.querySelectorAll(".fii-w").forEach((b) => {
        b.style.opacity = fiiWho[b.dataset.w] ? "1" : "0.4";
        b.onclick = () => { fiiWho[b.dataset.w] = !fiiWho[b.dataset.w]; draw(); };
      });
    } catch (e) {
      const host = $("#fii-panel .panel-body");
      if (host) host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  };
  draw();
  addTimer("fiidii:refresh", draw, 600000);
}

/* ---------- TECHNICAL SIGNALS (SIG) ----------
   The signal feed every charting site has, minus the part they all skip:
   next to each pattern, that symbol's own measured record - n, forward
   mean vs any-day baseline, hit rate. A pattern that has meant nothing
   says so in the same row that names it. */

let sigFilter = "all";

async function renderSignals(view) {
  view.innerHTML = panel({
    title: "TECHNICAL SIGNALS — candle patterns with their measured record",
    id: "sig-panel", flush: true,
    meta: `<span class="controls">
      <button class="btn sig-f" data-f="all">ALL</button>
      <button class="btn sig-f" data-f="bullish">BULLISH</button>
      <button class="btn sig-f" data-f="bearish">BEARISH</button>
    </span> <span id="sig-upd">…</span>`,
    body: loading("scanning the universe"),
  });
  const draw = async () => {
    try {
      const d = await getJSON("/api/candles/scan");
      const host = $("#sig-panel .panel-body");
      if (!host) return;
      $("#sig-upd").innerHTML = stamp(`${d.rows.length} SIGNALS · ${d.scanned} SYMBOLS SCANNED`)
        + " " + ageStamp(null);
      const rows = d.rows.filter((r) => sigFilter === "all" || r.direction === sigFilter);
      const rec1 = (r) => {
        const h = r.record && r.record.horizons && r.record.horizons["1"];
        if (!h) return '<span class="faint">no record</span>';
        const edge = h.mean_pct - h.baseline_pct;
        const cls_ = Math.abs(edge) < 0.05 || h.n < 20 ? "faint" : edge > 0 ? "up" : "down";
        return `<span class="${cls_}">n=${h.n} · +1d ${h.mean_pct >= 0 ? "+" : ""}${h.mean_pct.toFixed(2)}%`
          + ` vs ${h.baseline_pct >= 0 ? "+" : ""}${h.baseline_pct.toFixed(2)}% any-day`
          + ` · hit ${(h.hit_rate * 100).toFixed(0)}%</span>`
          + (h.n < 20 ? ' <span class="faint">(thin)</span>' : "");
      };
      host.innerHTML = `
        <div class="feed-note">${esc(d.note)}</div>
        ${rows.length ? `<table class="tbl"><thead><tr>
          <th class="txt">DATE</th><th class="txt">SIGNAL</th><th class="txt">SYMBOL</th>
          <th>LAST</th><th>CHG%</th><th class="txt">THE RECORD (THIS SYMBOL)</th>
        </tr></thead><tbody>
        ${rows.map((r) => `<tr data-sym="${esc(r.symbol)}" style="cursor:pointer">
          <td class="txt faint">${esc(r.date)}</td>
          <td class="txt ${r.direction === "bullish" ? "up" : r.direction === "bearish" ? "down" : "faint"}">${esc(r.pattern.toUpperCase())}</td>
          <td class="txt sym">${esc(r.symbol)}</td>
          <td>${fmt.n(r.close)}</td>
          <td class="${cls(r.chg_pct)}">${fmt.pct(r.chg_pct / 100)}</td>
          <td class="txt" style="font-size:10.5px">${rec1(r)}</td>
        </tr>`).join("")}</tbody></table>`
        : `<div class="empty">no defined pattern printed on the latest session under the current filter — most days most symbols print nothing, and that is the honest normal</div>`}`;
      host.querySelectorAll("tr[data-sym]").forEach((tr) => {
        tr.onclick = () => show("chart", { symbol: tr.dataset.sym });
      });
    } catch (e) {
      const host = $("#sig-panel .panel-body");
      if (host) host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  };
  view.querySelectorAll(".sig-f").forEach((b) => {
    b.onclick = () => { sigFilter = b.dataset.f; draw(); };
  });
  draw();
  addTimer("signals:refresh", draw, 300000);
}

async function renderScreener(view) {
  view.innerHTML = panel({
    title: "SCREENER", id: "scr-panel", flush: true,
    meta: `<span id="scr-upd">IDLE</span>
      <span class="controls" style="display:inline-flex;margin-left:8px">
      <select class="in" id="scr-uni">${["nifty50","banks","it","fno","mega","tech","semis","etf"]
        .map((u) => `<option>${u}</option>`).join("")}</select>
      <input class="in" id="scr-rules" placeholder="rsi<40, above_sma200" size="20">
      <button class="btn" id="scr-go">SCREEN</button>${colviewSlot("screener")}</span>`,
    body: `<div class="empty">Rules AND together: rsi, ret_1w/1mo/3mo, vol_ann, from_high, vol_surge, above_sma50/200</div>`,
  });

  // The query the timer repeats — the last one that SUCCEEDED, not whatever is
  // currently typed: half-finished text in the box must never fire a sweep.
  // Null until the trader screens once, because a universe sweep is a history
  // fetch per symbol and nobody asked for one by opening the view.
  let query = null, inflight = false, lastResp = null;

  // A column change repaints from the response already in hand. Re-running
  // the screen would be a fresh history fetch per symbol to answer a question
  // that has already been answered, and the two answers could differ.
  const paintRows = (r) => {
    const b = $("#scr-panel .panel-body");
    if (b) b.innerHTML = colTable("screener", r.rows);
  };

  const run = async (q, manual) => {
    if (inflight) {
      if (manual) toast("a screen is already running", "err");
      return;
    }
    inflight = true;
    const body = $("#scr-panel .panel-body");
    if (manual) body.innerHTML = loading("scanning");
    try {
      const r = await getJSON(
        `/api/screen?universe=${q.universe}&rules=${encodeURIComponent(q.rules)}`);
      if (!document.body.contains(view)) return;  // view switched mid-flight
      // The saved column set must be known BEFORE the first paint, or the
      // table shows the shipped columns and then visibly flips.
      await colviewReady();
      if (!document.body.contains(view)) return;
      query = q;
      lastResp = r;
      $("#scr-upd").innerHTML = stamp(
        `${r.rows.length}/${r.universe_size} PASS${r.errors ? ` · ${r.errors} ERRORS` : ""} · AUTO 5m`)
        + " " + ageStamp(null);
      paintRows(r);
    } catch (e) {
      if (!document.body.contains(view)) return;  // view switched mid-flight
      // A failed poll must never wipe the last good table; a failed manual
      // screen must always say why.
      $("#scr-upd").innerHTML = `<span class="down">SCREEN FAILED ${fmt.ist()}</span>`;
      if (manual || !query) body.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    } finally {
      inflight = false;
    }
  };

  $("#scr-go").onclick = () => run({
    universe: $("#scr-uni").value,
    rules: $("#scr-rules").value.split(",").map((s) => s.trim()).filter(Boolean).join(","),
  }, true);
  // Delegated, not an onclick attribute: a quote in an interpolated symbol
  // breaks out of the attribute, which is the bug pulseRow's comment records.
  onView(view, "click", (ev) => {
    const el = ev.target.closest("[data-scr-sym]");
    if (el) show("chart", { symbol: el.dataset.scrSym });
  });
  colviewMount(view, "screener", () => { if (lastResp) paintRows(lastResp); });
  // Every metric here is derived from daily candles behind a 15-minute history
  // cache (provider.py:169-170), so 5 minutes picks up a cache turnover well
  // inside its life without re-deriving identical rows every minute.
  addTimer("screener:refresh", () => { if (query) run(query, false); }, 300000);
}

/* ---------- PORTFOLIO ---------- */

/* Margin is the exchange's number or nothing. Priced, it shows the SPAN split
   and what the netting saved — the hedge benefit is the whole reason a condor
   is affordable and one naked short is not. Unpriced, it names the missing
   round trip instead of filling the gap with arithmetic of our own. */
function marginLine(p) {
  if (!p.positions.length) return "";
  const st = p.margin_status || {}, m = p.margin || {};
  const btn = `<button class="tbtn" id="pf-reprice" style="padding:2px 9px;font-size:9px">${
    st.state === "priced" ? "REPRICE" : "PRICE NOW"}</button>`;
  // A stale `margin` still holds the PREVIOUS basket's SPAN numbers, so the
  // breakdown is shown only when the status says it is the current book's.
  if (st.state !== "priced" || !m.final) {
    return `<div class="margin-line"><span>MARGIN —</span>
      <span class="why">${esc(st.reason || "not priced")}</span>${btn}</div>`;
  }
  return `<div class="margin-line">
    <span>SPAN <b>${fmt.i(m.final.span)}</b></span>
    <span>EXPOSURE <b>${fmt.i(m.final.exposure)}</b></span>
    <span>PREMIUM <b>${fmt.i(m.final.option_premium)}</b></span>
    <span>HEDGE BENEFIT <b class="up">${fmt.i(m.hedge_benefit)}</b></span>
    <span>${esc(m.source || "")}</span>${btn}</div>`;
}

let prtBasket = [];   // staged legs, view-independent so a mis-click keeps them

async function renderPortfolio(view) {
  view.innerHTML = `
    ${panel({ title: "BOOK", id: "pf-panel", flush: true, meta: colviewSlot("positions"),
      body: loading("valuing") })}
    <div class="row" style="display:grid;grid-template-columns:1fr 1fr;gap:0">
    ${panel({ title: "NEW TRADE — PAPER", id: "pf-trade", flush: true,
      meta: `<span class="faint">books instantly at your price; blank price = live quote (cash only)</span>`, body: `
      <div class="trade-form">
        <input class="in" id="tf-sym" placeholder="SYMBOL" size="9" spellcheck="false">
        <select class="in" id="tf-kind"><option>EQ</option><option>FUT</option><option>CE</option><option>PE</option></select>
        <input class="in" id="tf-exp" placeholder="YYYY-MM-DD" size="10">
        <input class="in" id="tf-strike" placeholder="strike" size="7">
        <select class="in" id="tf-side"><option>BUY</option><option>SELL</option></select>
        <input class="in" id="tf-lots" placeholder="lots" size="5">
        <input class="in" id="tf-qty" placeholder="or qty" size="7">
        <input class="in" id="tf-px" placeholder="price" size="8">
        <button class="btn" id="tf-go">BOOK</button>
        <button class="btn ghost" id="tf-stage">➕ BASKET</button>
      </div>
      <div class="empty" style="padding:2px 12px"><span class="faint">derivatives need expiry (+strike for CE/PE) and a price — the chain row carries it; EQ needs qty</span></div>` })}
    ${panel({ title: "BASKET — STAGED", id: "pf-basket", flush: true,
      meta: `<span id="bk-meta">empty</span>`, body: `
      <div id="bk-legs"><div class="empty" style="padding:8px 12px">stage legs from NEW TRADE (➕ BASKET) or the chain — price the whole idea before any of it becomes a position</div></div>
      <div class="trade-form" style="border-top:1px solid var(--stroke-soft)">
        <button class="btn" id="bk-margin">PRICE MARGIN (SPAN)</button>
        <button class="btn" id="bk-exec">EXECUTE ALL</button>
        <button class="btn ghost" id="bk-clear">CLEAR</button>
        <span id="bk-span" class="faint"></span>
      </div>` })}
    </div>`;

  const gk = (v, d = 0) => (v === null || v === undefined ? "—" : fmt.n(v, d));
  // The same identity margin is priced against server-side — position key AND
  // net size — so this changes exactly when the exchange's number stops
  // applying, and never more often.
  const bookKey = (p) => p.positions.map((x) => `${x.symbol}@${x.quantity}`).join("|");
  let asked = null;    // book state the exchange has already been asked about
  let ticket = null;   // open settlement ticket, if any

  const priceMargin = async (force) => {
    try { await postJSON(`/api/portfolio/margin${force ? "?force=true" : ""}`); }
    catch (e) { toast(e.message, "err"); }
    if (document.body.contains(view)) draw();
  };

  // Settlement ticket. Assignment is a real cash event, so the price is the
  // trader's to state: nothing here derives one from a spot we happen to hold,
  // and nothing pre-fills it. Lives inside the view, so switching views takes
  // it along — no document-level listener to leak, no ticket left floating.
  const closeTicket = () => { ticket?.remove(); ticket = null; };
  const openSettle = (tr) => {
    closeTicket();
    const key = tr.dataset.key, label = tr.dataset.label;
    const qty = Number(tr.dataset.qty), avg = Number(tr.dataset.avg);
    const el = elv("div", "ticket");
    el.innerHTML = `
      <div class="ticket-head">SETTLE ${esc(label)}</div>
      <div class="ticket-row">
        <span class="tk-lots" style="margin-left:0">${fmt.n(qty, 0)} @ AVG ${fmt.n(avg)}</span>
        <input class="in st-px" placeholder="settle px" size="8" style="margin-left:auto">
      </div>
      <div class="ticket-foot"><span class="st-note">price per unit — 0 is a number you type</span>
        <span class="tk-keys">↵ record · esc</span></div>
      <div class="tk-note">your number, not the exchange's — journalled as a settlement,
        not as a fill. Cash only: a physically settled stock option's delivery leg is a
        separate trade.</div>`;
    const pxIn = el.querySelector(".st-px"), note = el.querySelector(".st-note");
    // Preview only — both figures are arithmetic on numbers already on screen,
    // and the position is one-sided, so realized is exact rather than an
    // approximation of what the book will record.
    const preview = () => {
      const px = Number(pxIn.value);
      note.innerHTML = pxIn.value.trim() === "" || !(px >= 0)
        ? "price per unit — 0 is a number you type"
        : `${qty < 0 ? "pay" : "receive"} <b>${fmt.n(Math.abs(qty) * px, 0)}</b>
           · realized <span class="${cls((px - avg) * qty)}">${fmt.n((px - avg) * qty, 0)}</span>`;
    };
    const record = async () => {
      const px = Number(pxIn.value);
      if (pxIn.value.trim() === "" || !(px >= 0)) {
        return toast("settlement price required — type it, including 0", "err");
      }
      try {
        const r = await postJSON("/api/portfolio/settle", { symbol: key, price: px });
        toast(`SETTLED ${r.label} ${fmt.n(r.quantity, 0)} @ ${fmt.n(r.price)}`
          + ` · realized ${fmt.n(r.realized, 0)}`, "ok");
        closeTicket();
        draw();
      } catch (e) { toast(e.message, "err"); }
    };
    pxIn.oninput = preview;
    el.onkeydown = (ev) => {
      if (ev.key === "Escape") return closeTicket();
      if (ev.key === "Enter") return record();
    };
    const box = tr.getBoundingClientRect();
    el.style.top = `${box.bottom + 4}px`;
    el.style.left = `${Math.min(box.left, innerWidth - 260)}px`;
    view.appendChild(el);
    pxIn.focus();
    ticket = el;
  };

  // The row attributes openSettle() reads off the <tr>. They ride the row, not
  // a cell, so they survive whatever column set is on screen — SETTLE must not
  // stop working because someone dropped a column.
  let lastBook = null;
  const posTable = (positions) => colTable("positions", positions, {
    tr: (pos) => `class="${pos.expired ? "row-dead" : ""}" data-key="${esc(pos.symbol)}"`
      + ` data-label="${esc(pos.label || pos.symbol)}" data-qty="${pos.quantity}"`
      + ` data-avg="${pos.avg_cost}"`,
  });

  const draw = async () => {
    try {
      const p = await getJSON("/api/portfolio");
      await colviewReady();   // never rejects; see colviewLoad
      const host = $("#pf-panel .panel-body");
      if (!host) return;
      lastBook = p;
      const r = p.risk || { net: {}, by_underlying: {}, unmarked: [], complete: true };
      const net = r.net || {};
      state.lastRisk = r;

      // Snapshot the spot each underlying was marked at, so the live delta
      // number below measures from a known point and resets on every mark.
      state.markSpot = new Map();
      for (const sym of Object.keys(r.by_underlying || {})) {
        const t = state.tickStore.get(sym);
        if (t) state.markSpot.set(sym, t.ltp);
      }
      state.lastMarkAt = Date.now();

      // The COLS picker lives in this same meta span. Replacing innerHTML
      // wholesale destroyed it on the first draw and on every 30s refresh
      // after, so the control mounted, rendered, and could never be clicked.
      // Rebuild only the stamp, and re-mount the picker beside it.
      $("#pf-panel .panel-meta").innerHTML = ageStamp(p.as_of)
        + ' <span class="faint">· AUTO 30s</span>'
        + (r.summary ? ` · <span class="badge">${esc(r.summary)}</span>` : "")
        + colviewSlot("positions");
      // Re-mount with the SAME repaint the initial mount uses: the picker must
      // repaint from the book already in hand, never re-fetch. Re-fetching
      // would answer a question about columns with a different set of prices.
      colviewMount(view, "positions", () => {
        const box = $("#pf-pos-tbl");
        if (box && lastBook) box.innerHTML = posTable(lastBook.positions);
      });

      host.innerHTML = `
        ${metricsStrip([
          ["EQUITY", "\u20b9" + fmt.n(p.equity, 0)],
          ["CASH", "\u20b9" + fmt.n(p.cash, 0)],
          ["UNREALIZED", "\u20b9" + fmt.n(p.unrealized_pnl, 0), cls(p.unrealized_pnl)],
          ["REALIZED", "\u20b9" + fmt.n(p.realized_pnl, 0), cls(p.realized_pnl)],
          // margin is the exchange's number or nothing — never an estimate
          ["MARGIN", p.margin_used === null || p.margin_used === undefined
            ? "—" : "\u20b9" + fmt.n(p.margin_used, 0)],
        ])}
        ${marginLine(p)}

        <div class="risk-strip">
          <div class="risk-cell"><span class="k">NET DELTA</span><span class="v ${cls(net.delta)}">${gk(net.delta, 1)}</span></div>
          <div class="risk-cell"><span class="k">GAMMA</span><span class="v ${cls(net.gamma)}">${gk(net.gamma, 4)}</span></div>
          <div class="risk-cell"><span class="k">THETA / DAY</span><span class="v ${cls(net.theta)}">${gk(net.theta, 0)}</span></div>
          <div class="risk-cell"><span class="k">VEGA / PT</span><span class="v ${cls(net.vega)}">${gk(net.vega, 0)}</span></div>
          <div class="risk-cell"><span class="k">RHO</span><span class="v">${gk(net.rho, 0)}</span></div>
          <div class="risk-cell" id="pf-livedelta"><span class="k">DELTA P&amp;L SINCE MARK</span>
            <span class="v faint">—</span></div>
        </div>
        ${r.complete ? "" : `<div class="risk-warn">NET EXCLUDES ${r.unmarked.length}
          UNMARKED LEG${r.unmarked.length > 1 ? "S" : ""}: ${esc(r.unmarked.join(" · "))}
          — no chain to mark against, so they are left out rather than counted as zero.</div>`}

        ${p.positions.length
          ? `<div class="tbl-scroll" id="pf-pos-tbl">${posTable(p.positions)}</div>`
          : `<div class="empty">Flat. Paper-only — orders never reach a broker.
             Book a leg from the OPT chain by clicking a premium.</div>`}

        ${(p.history || []).length ? `
          <div class="panel-head" style="border-top:1px solid var(--stroke)">
            <span class="panel-title">JOURNAL</span>
            <span class="panel-meta">LAST ${Math.min((p.history || []).length, 30)} ·
              SETTLEMENTS ARE ASSERTED, NOT EXECUTED</span></div>
          <div class="tbl-scroll" style="max-height:26vh"><table class="tbl"><thead><tr>
            <th class="txt">TIME</th><th class="txt">SIDE</th><th class="txt">CONTRACT</th>
            <th>QTY</th><th>PRICE</th><th>REALIZED</th></tr></thead><tbody>
            ${p.history.slice(-30).reverse().map((h) => `<tr>
              <td class="txt faint">${esc((h.time || "").replace("T", " ").slice(5, 16))}</td>
              <td class="txt ${h.side === "BUY" ? "up" : "down"}">${esc(h.side || "")}${
                h.settlement ? ' <span class="tag-dead" title="closed at a price the trader supplied, not an executed fill">SETTLED</span>' : ""}</td>
              <td class="txt sym">${esc(h.label || h.symbol || "")}</td>
              <td>${fmt.n(h.qty, 0)}</td>
              <td>${fmt.n(h.price)}</td>
              <td class="${h.realized != null ? cls(h.realized) : "faint"}">${
                h.realized != null ? "\u20b9" + fmt.n(h.realized, 0) : "\u2014"}</td></tr>`).join("")}
          </tbody></table></div>` : ""}`;

      const rep = $("#pf-reprice");
      // Re-asking is the trader's call, and force is the only way past the
      // server's one-answer-per-book memo.
      if (rep) rep.onclick = () => { asked = bookKey(p); priceMargin(true); };
      // Fill the tile unprompted, at most one exchange round trip per book
      // state: SPAN nets across the whole basket, so margin cannot be kept
      // fresh leg by leg, and a desk that adjusts all day should not have to
      // click for the number after every fill. `asked` is the client-side half
      // of the guard — price_margin() is idempotent on the same fingerprint,
      // but a refusal that never reaches it (no broker) must not loop here.
      const key = bookKey(p);
      if ((p.margin_used === null || p.margin_used === undefined)
          && p.positions.length && asked !== key) {
        asked = key;
        priceMargin(false);
      }
    } catch (e) {
      const host = $("#pf-panel .panel-body");
      if (host) host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  };

  // The panel shell outlives every redraw, so one delegated listener covers
  // rows that do not exist yet and cannot stack up per draw.
  $("#pf-panel").addEventListener("click", (ev) => {
    const b = ev.target.closest(".pf-settle");
    if (b) openSettle(b.closest("tr"));
  });
  draw();
  addTimer("portfolio:draw", draw, 30000);
  // Repaint from the book already in hand: /api/portfolio marks every leg
  // against live quotes, and re-fetching it would answer a question about
  // columns with a different set of prices.
  colviewMount(view, "positions", () => {
    const box = $("#pf-pos-tbl");
    if (box && lastBook) box.innerHTML = posTable(lastBook.positions);
  });

  // ---- NEW TRADE + BASKET wiring ----
  const legFromForm = () => {
    const sym = $("#tf-sym").value.trim().toUpperCase();
    if (!sym) { toast("symbol?", "err"); return null; }
    const kind = $("#tf-kind").value;
    const leg = {
      symbol: sym, kind, side: $("#tf-side").value,
      expiry: $("#tf-exp").value.trim() || undefined,
      strike: parseFloat($("#tf-strike").value) || undefined,
      lots: parseInt($("#tf-lots").value, 10) || undefined,
      quantity: parseFloat($("#tf-qty").value) || undefined,
      price: parseFloat($("#tf-px").value) || undefined,
    };
    if (kind !== "EQ" && !leg.expiry) { toast("derivatives need an expiry", "err"); return null; }
    if ((kind === "CE" || kind === "PE") && !leg.strike) { toast("options need a strike", "err"); return null; }
    if (!leg.lots && !leg.quantity) { toast("lots or qty?", "err"); return null; }
    return leg;
  };
  const paintBasket = () => {
    const host = $("#bk-legs");
    if (!host) return;
    $("#bk-meta").textContent = prtBasket.length ? `${prtBasket.length} legs` : "empty";
    if (!prtBasket.length) {
      host.innerHTML = `<div class="empty" style="padding:8px 12px">stage legs from NEW TRADE (➕ BASKET) — price the whole idea before any of it becomes a position</div>`;
      return;
    }
    host.innerHTML = `<table class="tbl"><tbody>${prtBasket.map((l, i) => `
      <tr><td class="txt ${l.side === "BUY" ? "up" : "down"}">${l.side}</td>
        <td class="txt sym">${esc(l.symbol)} ${esc(l.kind)}${l.strike ? " " + fmt.i(l.strike) : ""}${l.expiry ? ` <span class="faint">${esc(l.expiry)}</span>` : ""}</td>
        <td>${l.lots ? l.lots + " lot" : fmt.n(l.quantity, 0)}</td>
        <td>${l.price ? "@ " + fmt.n(l.price) : "@ live"}</td>
        <td><span class="w-close" data-i="${i}" style="cursor:pointer">×</span></td></tr>`).join("")}
    </tbody></table>`;
    host.querySelectorAll(".w-close").forEach((x) => {
      x.onclick = () => { prtBasket.splice(+x.dataset.i, 1); paintBasket(); };
    });
  };
  $("#tf-go").onclick = async () => {
    const leg = legFromForm();
    if (!leg) return;
    try {
      const r = await postJSON("/api/portfolio/trade", leg);
      toast(`booked ${leg.side} ${r.quantity} ${leg.symbol} @ ${fmt.n(r.price)}`, "ok");
      draw();
    } catch (e) { toast(e.message, "err"); }
  };
  $("#tf-stage").onclick = () => {
    const leg = legFromForm();
    if (!leg) return;
    prtBasket.push(leg);
    paintBasket();
  };
  $("#bk-clear").onclick = () => { prtBasket = []; paintBasket(); };
  $("#bk-margin").onclick = async () => {
    if (!prtBasket.length) return;
    $("#bk-span").textContent = "asking the exchange…";
    try {
      const m = await postJSON("/api/basket/margin", { legs: prtBasket });
      const f = m.final || m.initial || {};
      $("#bk-span").innerHTML = `SPAN+EXP <b class="amber">₹${fmt.n(f.total ?? 0, 0)}</b>`
        + (m.initial && m.final ? ` <span class="faint">(legs alone ₹${fmt.n(m.initial.total, 0)} — hedge benefit ₹${fmt.n(m.initial.total - m.final.total, 0)})</span>` : "");
    } catch (e) { $("#bk-span").textContent = ""; toast(e.message, "err"); }
  };
  $("#bk-exec").onclick = async () => {
    if (!prtBasket.length) return;
    let done = 0;
    for (const leg of [...prtBasket]) {
      try {
        await postJSON("/api/portfolio/trade", leg);
        done++;
        prtBasket.shift();
      } catch (e) { toast(`${leg.symbol}: ${e.message}`, "err"); break; }
    }
    toast(`basket: ${done} legs booked`, done ? "ok" : "err");
    paintBasket();
    draw();
  };
  paintBasket();
}

/* ---------- ALERTS ---------- */

async function renderAlerts(view) {
  view.innerHTML = panel({ title: "ALERTS", id: "al-panel", flush: true, meta: "CHECKED EVERY 60s SERVER-SIDE",
    body: loading() });
  const draw = async () => {
    try {
      const a = await getJSON("/api/alerts");
      const host = $("#al-panel .panel-body");
      if (!host) return;
      $("#al-panel .panel-meta").innerHTML = stamp("CHECK INTERVAL 60s") +
        ` <span class="controls" style="display:inline-flex;margin-left:8px">
          <input class="in" id="al-rule" placeholder="NIFTY > 23500 · RELIANCE rsi < 30" size="26">
          <button class="btn" id="al-go">ARM</button></span>`;
      host.innerHTML = a.alerts.length
        ? `<table class="tbl"><thead><tr><th>STATE</th><th>RULE</th><th>FIRED</th><th></th></tr></thead><tbody>
           ${a.alerts.map((al) => `<tr>
             <td class="txt ${al.armed ? "up" : "faint"}">${al.armed ? "ARMED" : "FIRED"}</td>
             <td class="txt">${al.symbol}${al.metric === "price" ? "" : " " + al.metric} ${al.op} ${al.value}</td>
             <td class="faint">${al.fired_at ? `${al.fired_value.toFixed(2)} @ ${al.fired_at.slice(11, 16)}Z` : "—"}</td>
             <td><button class="btn danger" style="padding:2px 9px;font-size:9px" onclick="deleteAlert(${al.index})">REMOVE</button></td>
           </tr>`).join("")}</tbody></table>`
        : `<div class="empty">No alerts. Syntax: SYM &gt; price · SYM rsi &lt; 30 · SYM vol_surge &gt; 2</div>`;
      $("#al-go").onclick = async () => {
        try {
          const res = await postJSON("/api/alerts", { rule: $("#al-rule").value });
          toast(`ARMED: ${res.text}`, "ok");
          draw();
        } catch (e) { toast(e.message, "err"); }
      };
    } catch (e) { $("#al-panel .panel-body").innerHTML = `<div class="empty">${e.message}</div>`; }
  };
  window.deleteAlert = async (i) => {
    try { await postJSON(`/api/alerts/${i}`, undefined, "DELETE"); draw(); }
    catch (e) { toast(e.message, "err"); }
  };
  draw();
}

/* ---------- WORKSPACE (multi-widget canvas, 915-style linking) ----------
   Widgets live on a 12-col gridstack: drag by the header, resize from the
   corner. Each widget can join a link channel (A/B/C); selecting a symbol
   in any widget on that channel retunes every other widget on it. Layout
   persists server-side (~/.shunkan/layout.json). */

let gsGrid = null;
let wsSeq = 0;
const wsInstances = new Map(); // domId -> { type, config, el, onSymbol?, destroy? }

/* A channel carries a symbol and, for the Lab widgets, the selected model. */
const WS_CHAN_LIFT_START = true;
const CHANNELS = { A: "NIFTY", B: "BANKNIFTY", C: "RELIANCE" };
const CHMODEL = { A: null, B: null, C: null };

function chanBroadcast(ch, symbol) {
  if (!ch || !CHANNELS.hasOwnProperty(ch)) return;
  CHANNELS[ch] = symbol.toUpperCase();
  wsInstances.forEach((inst) => {
    if (inst.config.channel === ch && inst.onSymbol) inst.onSymbol(CHANNELS[ch]);
  });
  saveLayoutSoon();
}

function chanSetModel(ch, model) {
  if (!ch || !Object.hasOwn(CHMODEL, ch)) return;
  CHMODEL[ch] = model || null;
  wsInstances.forEach((inst) => {
    if (inst.config.channel === ch && inst.onModel) inst.onModel(CHMODEL[ch]);
  });
  saveLayoutSoon();
}

function wsModelOf(inst) {
  return (inst.config.channel ? CHMODEL[inst.config.channel] : inst.config.model) || null;
}

function wsSetModel(inst, model) {
  if (inst.config.channel) return chanSetModel(inst.config.channel, model);
  inst.config.model = model || null;
  if (inst.onModel) inst.onModel(inst.config.model);
  saveLayoutSoon();
}

function wsLayoutBody(widgets) {
  return { widgets, channels: { ...CHANNELS }, models: { ...CHMODEL } };
}
const WS_CHAN_LIFT_END = true;

const WS_WIDGETS = {
  watchlist: { title: "WATCHLIST", w: 3, h: 5 },
  chart:     { title: "CHART", w: 5, h: 5, hasSymbol: true },
  chain:     { title: "CHAIN ATM±6", w: 4, h: 5, hasSymbol: true },
  oi:        { title: "OPEN INTEREST", w: 4, h: 5, hasSymbol: true },
  tape:      { title: "TAPE", w: 3, h: 4 },
  news:      { title: "NEWS", w: 5, h: 4 },
  straddle:  { title: "STRADDLE (CAPTURED)", w: 4, h: 4, hasSymbol: true },
  migration: { title: "PAIN & WALLS INTRADAY", w: 4, h: 4, hasSymbol: true },
  positions: { title: "POSITIONS & P&L", w: 3, h: 4 },
  pulse:     { title: "PULSE", w: 3, h: 4 },
  heat:      { title: "HEATMAP MINI", w: 4, h: 4 },
  macro:     { title: "RBI POLICY CORRIDOR", w: 2, h: 3 },
  labboard:  { title: "LAB · LEADERBOARD", w: 5, h: 4, hasSymbol: true },
  labmap:    { title: "LAB · PARAMETER MAP", w: 4, h: 4, hasSymbol: true },
  labfunnel: { title: "LAB · FUNNEL", w: 3, h: 4, hasSymbol: true },
  labequity: { title: "LAB · EQUITY", w: 4, h: 4, hasSymbol: true },
};

const WS_DEFAULT = [
  { type: "watchlist", x: 0, y: 0, w: 3, h: 5, config: { channel: "A" } },
  { type: "chart",     x: 3, y: 0, w: 5, h: 5, config: { channel: "A", symbol: "NIFTY", period: "3mo" } },
  { type: "chain",     x: 8, y: 0, w: 4, h: 5, config: { channel: "A", symbol: "NIFTY" } },
  { type: "tape",      x: 0, y: 5, w: 3, h: 4, config: {} },
  { type: "news",      x: 3, y: 5, w: 5, h: 4, config: {} },
  { type: "straddle",  x: 8, y: 5, w: 4, h: 4, config: { channel: "A", symbol: "NIFTY" } },
];

const WS_DEFAULT_VOL = [
  { type: "chart",     x: 0, y: 0, w: 5, h: 6, config: { channel: "A", symbol: "NIFTY", period: "3mo" } },
  { type: "chain",     x: 5, y: 0, w: 4, h: 6, config: { channel: "A", symbol: "NIFTY" } },
  { type: "oi",        x: 9, y: 0, w: 3, h: 6, config: { channel: "A", symbol: "NIFTY" } },
  { type: "migration", x: 0, y: 6, w: 4, h: 4, config: { channel: "A", symbol: "NIFTY" } },
  { type: "straddle",  x: 4, y: 6, w: 4, h: 4, config: { channel: "A", symbol: "NIFTY" } },
  { type: "news",      x: 8, y: 6, w: 4, h: 4, config: {} },
];

const WS_DEFAULT_LAB = [
  { type: "chart",     x: 0, y: 0, w: 5, h: 4, config: { channel: "A", symbol: "NIFTY", period: "1y" } },
  { type: "labequity", x: 5, y: 0, w: 4, h: 4, config: { channel: "A", symbol: "NIFTY" } },
  { type: "chain",     x: 9, y: 0, w: 3, h: 4, config: { channel: "A", symbol: "NIFTY" } },
  { type: "labboard",  x: 0, y: 4, w: 5, h: 4, config: { channel: "A", symbol: "NIFTY" } },
  { type: "labmap",    x: 5, y: 4, w: 4, h: 4, config: { channel: "A", symbol: "NIFTY" } },
  { type: "labfunnel", x: 9, y: 4, w: 3, h: 4, config: { channel: "A", symbol: "NIFTY" } },
];

let saveTimer = null;
function saveLayoutSoon() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveLayoutNow, 800);
}
function saveLayoutNow() {
  if (!gsGrid) return;
  const widgets = [];
  gsGrid.engine.nodes.forEach((n) => {
    const inst = wsInstances.get(n.el.id);
    if (inst) widgets.push({ type: inst.type, x: n.x, y: n.y, w: n.w, h: n.h, config: inst.config });
  });
  postJSON(`/api/layout?name=${encodeURIComponent(state.wsName || "main")}`, wsLayoutBody(widgets)).catch(() => {});
}

function wsAddWidget(type, pos = {}, config = {}) {
  const spec = WS_WIDGETS[type];
  if (!spec) return;
  const id = `wsw-${++wsSeq}`;
  const item = elv("div", "grid-stack-item");
  item.id = id;
  const chanOpts = ["—", "A", "B", "C"].map((c) =>
    `<option value="${c === "—" ? "" : c}" ${config.channel === c ? "selected" : ""}>${c === "—" ? "·" : "CH " + c}</option>`).join("");
  item.innerHTML = `
    <div class="grid-stack-item-content"><div class="widget">
      <div class="w-head">
        <span class="w-title">${spec.title}</span>
        ${spec.hasSymbol ? `<input class="w-sym" value="${config.symbol || "NIFTY"}" spellcheck="false">` : ""}
        <select class="w-chan ${config.channel ? "ch-" + config.channel : ""}">${chanOpts}</select>
        <span class="w-close" title="Remove widget">×</span>
      </div>
      <div class="w-body"><div class="loading"><span class="spin"></span>loading</div></div>
    </div></div>`;
  $(".grid-stack").appendChild(item);
  gsGrid.makeWidget(item, { x: pos.x, y: pos.y, w: pos.w || spec.w, h: pos.h || spec.h, autoPosition: pos.x === undefined });

  const inst = { type, config: { ...config }, el: item };
  wsInstances.set(id, inst);

  const body = item.querySelector(".w-body");
  const symInput = item.querySelector(".w-sym");
  const chanSel = item.querySelector(".w-chan");

  chanSel.onchange = () => {
    inst.config.channel = chanSel.value || undefined;
    chanSel.className = `w-chan ${inst.config.channel ? "ch-" + inst.config.channel : ""}`;
    if (inst.config.channel && inst.onSymbol) inst.onSymbol(CHANNELS[inst.config.channel]);
    saveLayoutSoon();
  };
  // Stop the drag handle from hijacking input/select interaction.
  [symInput, chanSel].forEach((el) => el && el.addEventListener("pointerdown", (e) => e.stopPropagation()));
  item.querySelector(".w-close").onclick = () => {
    if (inst.destroy) inst.destroy();
    wsInstances.delete(id);
    gsGrid.removeWidget(item);
    saveLayoutSoon();
  };
  if (symInput) {
    symInput.onkeydown = (e) => {
      if (e.key === "Enter") {
        inst.config.symbol = symInput.value.toUpperCase();
        if (inst.config.channel) chanBroadcast(inst.config.channel, inst.config.symbol);
        else if (inst.onSymbol) inst.onSymbol(inst.config.symbol);
        saveLayoutSoon();
      }
    };
  }
  WS_RENDER[type](body, inst, symInput);
  return inst;
}

/* -- widget bodies -- */

function wWatchlist(body, inst) {
  const paint = async () => {
    try {
      const wl = (await getJSON("/api/watchlist")).symbols;
      const quotes = await getJSON(`/api/quotes?symbols=${encodeURIComponent(wl.join(","))}`);
      if (!document.body.contains(body)) return;
      body.innerHTML = `<table class="tbl"><tbody>
        ${wl.map((s) => {
          const q = quotes[s];
          const live = state.tickStore.get(s);
          const px = live ? live.ltp : q ? q.price : null;
          const chg = live ? live.change_pct : q ? q.change_pct : null;
          return `<tr data-ws-sym="${s}" style="cursor:pointer">
            <td class="txt sym">${s}</td>
            <td>${px !== null ? fmt.n(px) : "—"}</td>
            <td class="${chg !== null ? cls(chg) : "faint"}">${chg !== null ? fmt.pct(chg) : "—"}</td></tr>`;
        }).join("")}</tbody></table>`;
      body.querySelectorAll("[data-ws-sym]").forEach((row) => {
        row.onclick = () => {
          const ch = inst.config.channel;
          if (ch) chanBroadcast(ch, row.dataset.wsSym);
        };
      });
    } catch { /* next tick */ }
  };
  paint();
  addTimer("wq:paint", paint, 12000);
}

function wChart(body, inst, symInput) {
  let chart = null;
  const load = async (symbol) => {
    inst.config.symbol = symbol;
    if (symInput) symInput.value = symbol;
    body.innerHTML = `<div class="w-chart-host"></div>`;
    try {
      const d = await getJSON(`/api/history/${symbol}?period=${inst.config.period || "3mo"}`);
      if (!document.body.contains(body)) return;
      chart = mkChart(body.firstChild, { timeScale: { visible: false } });
      chart.addSeries(LWC.CandlestickSeries, {
        upColor: "#2ebd85", downColor: "#f1564b",
        wickUpColor: "#2ebd85", wickDownColor: "#f1564b", borderVisible: false,
      }).setData(d.candles);
      requestAnimationFrame(() => chart && chart.timeScale().fitContent());
    } catch (e) { body.innerHTML = `<div class="empty">${e.message}</div>`; }
  };
  inst.onSymbol = load;
  load(inst.config.symbol || "NIFTY");
}

function wChain(body, inst, symInput) {
  const load = async (symbol) => {
    inst.config.symbol = symbol;
    if (symInput) symInput.value = symbol;
    try {
      const c = await getJSON(`/api/chain/${symbol}`);
      if (!document.body.contains(body)) return;
      const atm = c.rows.findIndex((r) => r.atm);
      const lo = Math.max(atm - 6, 0), hi = Math.min(atm + 7, c.rows.length);
      const rows = c.rows.slice(lo, hi);
      const maxOI = Math.max(...rows.map((r) => Math.max(r.call.oi, r.put.oi)), 1);
      body.innerHTML = `
        <div style="display:flex;gap:10px;padding:5px 9px;border-bottom:1px solid var(--stroke-soft);font-size:10px" class="mono">
          <span class="dim">SPOT <b>${fmt.n(c.spot, 0)}</b></span>
          <span class="dim">PCR <b>${c.analytics.pcr_oi.toFixed(2)}</b></span>
          <span class="dim">MP <b class="amber">${fmt.i(c.analytics.max_pain)}</b></span>
          <span class="dim">±<b>${(c.analytics.expected_move_pct * 100).toFixed(1)}%</b></span>
        </div>
        <table class="tbl"><thead><tr><th>C·OI</th><th>C·LTP</th><th style="text-align:center">STRK</th><th>P·LTP</th><th>P·OI</th></tr></thead>
        <tbody>${rows.map((r) => `
          <tr class="${r.atm ? "atm-row" : ""}">
            <td class="oi-cell"><div class="oi-bar call" style="width:${(r.call.oi / maxOI) * 100}%"></div>
              <span class="oi-num">${fmt.compact(r.call.oi)}</span></td>
            <td>${fmt.n(r.call.ltp)}</td>
            <td style="text-align:center;font-weight:700" class="${r.atm ? "amber" : ""}">${fmt.i(r.strike)}</td>
            <td>${fmt.n(r.put.ltp)}</td>
            <td class="oi-cell"><div class="oi-bar put" style="width:${(r.put.oi / maxOI) * 100}%"></div>
              <span class="oi-num">${fmt.compact(r.put.oi)}</span></td>
          </tr>`).join("")}</tbody></table>`;
    } catch (e) { body.innerHTML = `<div class="empty">${e.message}</div>`; }
  };
  inst.onSymbol = load;
  load(inst.config.symbol || "NIFTY");
  addTimer("wchain:load", () => load(inst.config.symbol || "NIFTY"), 60000);
}

function wTape(body, inst) {
  const paint = () => {
    if (!document.body.contains(body)) return;
    const rows = [...state.tickStore.entries()].sort((a, b) => a[0].localeCompare(b[0]));
    body.innerHTML = rows.length ? `<table class="tbl"><tbody>
      ${rows.map(([sym, t]) => `<tr data-ws-sym="${sym}" style="cursor:pointer">
        <td class="txt sym">${sym}</td><td>${fmt.n(t.ltp)}</td>
        <td class="${cls(t.change_pct)}">${fmt.pct(t.change_pct)}</td></tr>`).join("")}
      </tbody></table>` : `<div class="empty">${esc(noTicks())}</div>`;
    body.querySelectorAll("[data-ws-sym]").forEach((row) => {
      row.onclick = () => inst.config.channel && chanBroadcast(inst.config.channel, row.dataset.wsSym);
    });
  };
  paint();
  addTimer("wtape:paint", paint, 500);
}

function wNews(body, inst) {
  const paint = async () => {
    try {
      const n = await getJSON("/api/news?limit=8");
      if (!document.body.contains(body)) return;
      body.innerHTML = n.items.map((it) => {
        const sb = it.sentiment_label.includes("bullish") ? "bull" :
                   it.sentiment_label.includes("bearish") ? "bear" : "";
        return `<div style="padding:6px 9px;border-bottom:1px solid var(--stroke-soft)">
          <div style="display:flex;gap:7px;align-items:baseline">
            <span class="n-age">${fmt.age(it.age_minutes)}</span>
            <span style="font-size:11px;font-weight:600;line-height:1.35">${it.title}</span>
          </div>
          <div style="padding-left:49px;margin-top:2px">
            <span class="badge ${sb}" style="font-size:8px">${it.sentiment_label}</span>
            <span class="faint" style="font-size:9px">${it.impact.direction} ${(it.impact.confidence * 100).toFixed(0)}%</span>
          </div></div>`;
      }).join("");
    } catch { /* retry on timer */ }
  };
  paint();
  addTimer("wbias:paint", paint, 60000);
}

function wStraddle(body, inst, symInput) {
  const load = async (symbol) => {
    inst.config.symbol = symbol;
    if (symInput) symInput.value = symbol;
    try {
      const c = await getJSON(`/api/chain/${symbol}`);
      if (!document.body.contains(body)) return;
      const s = c.straddle_today || [];
      if (s.length >= 2) {
        body.innerHTML = `<div class="w-chart-host"></div>
          <div class="faint" style="padding:3px 9px;font-size:9px">${s.length} captured snapshots · ATM ${fmt.i(s[s.length - 1].strike)} · last ₹${fmt.n(s[s.length - 1].value, 1)}</div>`;
        const chart = mkChart(body.firstChild);
        chart.addSeries(LWC.LineSeries, { color: "#f0a826", lineWidth: 2 })
          .setData(s.map((p) => ({ time: p.time, value: p.value })));
        requestAnimationFrame(() => chart.timeScale().fitContent());
      } else {
        body.innerHTML = `<div class="empty">straddle chart needs ≥2 captured snapshots today
          (${s.length} so far) — accumulates automatically during market hours</div>`;
      }
    } catch (e) { body.innerHTML = `<div class="empty">${e.message}</div>`; }
  };
  inst.onSymbol = load;
  load(inst.config.symbol || "NIFTY");
  addTimer("wnews:load", () => load(inst.config.symbol || "NIFTY"), 300000);
}

/* The policy corridor as a dashboard tile. Refreshed hourly, not per tick:
   the MPC meets six times a year, and polling a scraped page every 15 seconds
   would be rude to RBI and useless to the reader. */
function wMacro(body, inst) {
  const paint = async () => {
    try {
      const d = await getJSON("/api/macro/rates");
      if (!document.body.contains(body)) return;
      const by = {};
      d.rates.forEach((r) => { by[r.key] = r; });
      const row = (k, label) => {
        const r = by[k];
        const v = r && r.pct != null ? r.pct.toFixed(2) + "%" : "—";
        return `<tr><td class="txt sym">${label}</td>
          <td class="${r && r.pct != null ? "" : "faint"}">${v}</td></tr>`;
      };
      body.innerHTML = `<table class="tbl"><tbody>
        ${row("repo", "REPO")}
        ${row("sdf", "SDF")}
        ${row("msf", "MSF")}
        ${row("crr", "CRR")}
        ${row("slr", "SLR")}
        <tr><td class="txt faint">CORRIDOR</td>
          <td class="faint">${d.corridor_width_bps != null ? d.corridor_width_bps + " bps" : "—"}</td></tr>
        </tbody></table>`;
    } catch (e) {
      if (!document.body.contains(body)) return;
      // A scraped rate that cannot be read is a refusal, never a stale guess.
      body.innerHTML = `<div class="empty" style="padding:8px">
        <span class="bad">rates unavailable</span>
        <div class="faint" style="margin-top:3px;font-size:10px">${esc(e.message)}</div></div>`;
    }
  };
  paint();
  addTimer(`wmac:${inst.el.id}`, paint, 3600000);
}

const WS_RENDER = {

  watchlist: wWatchlist, chart: wChart, chain: wChain,
  tape: wTape, news: wNews, straddle: wStraddle,
  oi: wOI, migration: wMigration, positions: wPositions, pulse: wPulse, heat: wHeat,
  macro: wMacro,
  labboard: wLabWidget("board"), labmap: wLabWidget("map"), labfunnel: wLabWidget("funnel"), labequity: wLabWidget("equity"),
};

function wOI(body, inst, symInput) {
  // 915's Open Interest panel, honestly labelled: bars per strike, tabs for
  // OI / day change / PCR, and the WALLS named as what they are - the
  // largest put and call bases - not "strong support" prophecy.
  inst.config.tab = inst.config.tab || "oi";
  inst.config.n = inst.config.n || 7;
  const load = async (symbol) => {
    inst.config.symbol = symbol;
    if (symInput) symInput.value = symbol;
    try {
      const c = await getJSON(`/api/chain/${symbol}`);
      if (!document.body.contains(body)) return;
      const atmIdx = c.rows.findIndex((r) => r.atm);
      const lo = Math.max(0, atmIdx - inst.config.n);
      const rows = c.rows.slice(lo, atmIdx + inst.config.n + 1);
      const field = inst.config.tab === "chg" ? "oi_change" : "oi";
      const maxV = Math.max(1, ...rows.flatMap((r) =>
        [Math.abs(r.call[field] || 0), Math.abs(r.put[field] || 0)]));
      const putWall = rows.reduce((a, b) => ((b.put.oi || 0) > (a.put.oi || 0) ? b : a));
      const callWall = rows.reduce((a, b) => ((b.call.oi || 0) > (a.call.oi || 0) ? b : a));
      const totP = rows.reduce((a, b) => a + (b.put.oi || 0), 0);
      const totC = rows.reduce((a, b) => a + (b.call.oi || 0), 0);
      const bar = (v, side) => {
        const w = Math.abs(v || 0) / maxV * 100;
        const neg = (v || 0) < 0;
        return `<div class="oi-track ${side}"><div class="oi-fill ${side}${neg ? " neg" : ""}" style="width:${w}%"></div></div>`;
      };
      body.innerHTML = `
        <div class="oi-tabs">
          ${["oi", "chg", "pcr"].map((t) => `<button class="oi-tab${inst.config.tab === t ? " on" : ""}" data-t="${t}">${
            t === "oi" ? "OI" : t === "chg" ? "Δ OI" : "PCR"}</button>`).join("")}
          <span class="faint" style="margin-left:auto;font-size:9px">±<b id="oi-n">${inst.config.n}</b>
            <button class="oi-tab" data-n="-1">−</button><button class="oi-tab" data-n="1">+</button></span>
        </div>
        ${inst.config.tab === "pcr"
          ? `<div class="empty" style="padding:6px 10px">PCR (OI) over shown strikes:
               <b class="${totP / totC > 1 ? "up" : "down"}">${(totP / totC).toFixed(2)}</b>
               · put ${fmt.compact(totP)} / call ${fmt.compact(totC)}</div>`
          : `<div class="oi-grid">
            ${rows.map((r) => `
              <div class="oi-row${r.atm ? " atm" : ""}">
                ${bar(r.put[field], "put")}
                <span class="oi-k${r.strike === putWall.strike ? " pw" : ""}${r.strike === callWall.strike ? " cw" : ""}">${fmt.i(r.strike)}</span>
                ${bar(r.call[field], "call")}
              </div>`).join("")}
          </div>
          <div class="empty" style="padding:3px 10px;font-size:9.5px">
            <span class="up">put wall ${fmt.i(putWall.strike)}</span> ·
            <span class="down">call wall ${fmt.i(callWall.strike)}</span> ·
            largest bases, not prophecy · ${inst.config.tab === "chg" ? "Δ vs " + esc(c.delta_oi_basis || "basis") : "as of " + esc((c.as_of || "").slice(11, 19))}</div>`}
      `;
      body.querySelectorAll(".oi-tab[data-t]").forEach((b) => {
        b.onclick = () => { inst.config.tab = b.dataset.t; saveLayoutSoon(); load(symbol); };
      });
      body.querySelectorAll(".oi-tab[data-n]").forEach((b) => {
        b.onclick = () => {
          inst.config.n = Math.max(3, Math.min(15, inst.config.n + (+b.dataset.n)));
          saveLayoutSoon(); load(symbol);
        };
      });
    } catch (e) { body.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  };
  inst.onSymbol = load;
  load(inst.config.symbol || "NIFTY");
  addTimer(`woi:${inst.el.id}`, () => load(inst.config.symbol || "NIFTY"), 60000);
}

function wMigration(body, inst, symInput) {
  const load = async (symbol) => {
    inst.config.symbol = symbol;
    if (symInput) symInput.value = symbol;
    try {
      const d = await getJSON(`/api/analysis/intraday/${symbol}`);
      if (!document.body.contains(body)) return;
      if (d.error) { body.innerHTML = `<div class="empty">${esc(d.error)}</div>`; return; }
      body.innerHTML = `<div class="w-chart-host"><canvas class="plot"></canvas></div>
        <div class="empty" style="padding:2px 10px;font-size:9.5px">spot blue · pain amber · ${d.n_snapshots} snaps</div>`;
      linePlot(body.querySelector("canvas"), [
        { points: d.path.map((r) => ({ x: Date.parse(r.ts), y: r.spot })), color: "#58a6ff", width: 1.3 },
        { points: d.path.map((r) => ({ x: Date.parse(r.ts), y: r.max_pain })), color: "#f0a826", width: 1.3 },
      ], { height: Math.max(90, body.clientHeight - 40), fmtY: (v) => fmt.i(v), fmtX: (v) => fmt.ist(new Date(v)) });
    } catch (e) { body.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  };
  inst.onSymbol = load;
  load(inst.config.symbol || "NIFTY");
  addTimer(`wmig:${inst.el.id}`, () => load(inst.config.symbol || "NIFTY"), 120000);
}

function wPositions(body, inst) {
  const paint = async () => {
    try {
      const d = await getJSON("/api/portfolio");
      if (!document.body.contains(body)) return;
      const pnl = (d.realized_pnl || 0) + (d.unrealized_pnl || 0);
      body.innerHTML = `
        <div class="kv-strip" style="padding:4px 8px">
          <div class="kv"><div class="k">EQUITY</div><div class="v sm">${fmt.n(d.equity)}</div></div>
          <div class="kv"><div class="k">P&L</div><div class="v sm ${cls(pnl)}">${fmt.n(pnl)}</div></div>
          <div class="kv"><div class="k">MARGIN</div><div class="v sm">${d.margin_used ? fmt.n(d.margin_used) : "—"}</div></div>
        </div>
        ${(d.positions || []).length ? `<table class="tbl"><tbody>
          ${d.positions.slice(0, 8).map((po) => `<tr>
            <td class="txt sym" style="font-size:9.5px">${esc(po.label || po.key || "")}</td>
            <td>${fmt.n(po.net_quantity ?? po.quantity ?? 0, 0)}</td>
            <td class="${cls(po.unrealized ?? 0)}">${po.unrealized != null ? fmt.n(po.unrealized) : "—"}</td>
          </tr>`).join("")}</tbody></table>`
        : `<div class="empty" style="padding:6px 10px">flat — paper book</div>`}`;
    } catch { /* next tick */ }
  };
  paint();
  addTimer(`wpos:${inst.el.id}`, paint, 30000);
}

function wPulse(body, inst) {
  const SY = [["NIFTY", "^NSEI"], ["BANKNIFTY", "^NSEBANK"], ["VIX", "^INDIAVIX"], ["USD/INR", "USDINR=X"]];
  const paint = async () => {
    try {
      const q = await getJSON(`/api/quotes?symbols=${encodeURIComponent(SY.map(([, s]) => s).join(","))}`);
      if (!document.body.contains(body)) return;
      body.innerHTML = `<table class="tbl"><tbody>
        ${SY.map(([label, sym]) => {
          const d = q[sym] || {};
          const live = state.tickStore.get(label);
          const px = live ? live.ltp : d.price;
          const chg = live ? live.change_pct : d.change_pct;
          return `<tr><td class="txt sym">${label}</td>
            <td>${px != null ? fmt.n(px) : "—"}</td>
            <td class="${chg != null ? cls(chg) : "faint"}">${chg != null ? fmt.pct(chg) : "—"}</td></tr>`;
        }).join("")}</tbody></table>`;
    } catch { /* next tick */ }
  };
  paint();
  addTimer(`wpul:${inst.el.id}`, paint, 15000);
}

function wHeat(body, inst) {
  const paint = async () => {
    try {
      const d = await getJSON("/api/heatmap");
      if (!document.body.contains(body)) return;
      const by = new Map();
      d.tiles.forEach((t) => {
        if (!by.has(t.sector)) by.set(t.sector, []);
        by.get(t.sector).push(t);
      });
      const mean = (rows) => {
        const v = rows.map((r) => r.chg_pct).filter((x) => x != null);
        return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
      };
      const sects = [...by.entries()].map(([s, rows]) => [s, mean(rows), rows.length])
        .filter(([, m]) => m != null).sort((a, b) => b[1] - a[1]);
      body.innerHTML = `<table class="tbl"><tbody>
        ${sects.map(([sname, m, n]) => `<tr>
          <td class="txt" style="font-size:9.5px">${esc(sname.slice(0, 22).toUpperCase())}</td>
          <td class="faint">${n}</td>
          <td class="${cls(m)}">${fmt.pct(m / 100)}</td></tr>`).join("")}
      </tbody></table>`;
    } catch { /* next tick */ }
  };
  paint();
  addTimer(`wheat:${inst.el.id}`, paint, 300000);
}

/* -- Lab widgets: the Lab's board, map, funnel and equity on a channel. The
   channel carries the symbol and the model; a row clicked on the board widget
   retunes every Lab widget on it. -- */

const labWs = { board: null, at: 0, inflight: null };
function labWsBoard() {
  if (labWs.board && Date.now() - labWs.at < 15000) return Promise.resolve(labWs.board);
  if (!labWs.inflight) {
    labWs.inflight = getJSON("/api/lab/board")
      .then((b) => { labWs.board = b; labWs.at = Date.now(); return b; })
      .finally(() => { labWs.inflight = null; });
  }
  return labWs.inflight;
}

function wLabWidget(kind) {
  return (body, inst, symInput) => {
    let seq = 0, chart = null, which = "test";
    const drop = () => { if (chart) { try { chart.remove(); } catch {} chart = null; } inst.onResize = null; };
    const say = (b, t) => `<div class="ph"><b>${b}</b><span>${t}</span></div>`;
    const load = async () => {
      const my = ++seq, typed = String(inst.config.symbol || state.symbol || "NIFTY").toUpperCase();
      drop();
      let it, b;
      try { [it, b] = await Promise.all([labInstGet(typed), labWsBoard()]); }
      catch (e) { if (my === seq && document.body.contains(body)) body.innerHTML = say(`${esc(typed)} · NOT READ`, esc(e.message)); return; }
      if (my !== seq || !document.body.contains(body)) return;
      if (symInput && document.activeElement !== symInput) symInput.value = it.label;
      const board = b.board || {}, rows = (board.rows || []).filter((r) => r.instrument === it.id);
      let model = wsModelOf(inst);
      if (!model || !rows.some((r) => r.model === model)) model = (rows.find((r) => r.model === model) || rows[0] || {}).model || model;
      const r = rows.find((x) => x.model === model) || null, n = ((board.symbols || {})[it.label] || {}).trials;
      const synth = labSynthetic(b);
      const tag = synth ? `<span class="down">SYNTHETIC</span>` : "";
      const foot = (extra) => `<div class="wl-f">${extra}<a data-open="1" title="Open this symbol and model in the Lab">OPEN IN LAB ▸</a></div>`;
      const wire = () => {
        const a = body.querySelector("[data-open]");
        if (a) a.onclick = () => show("lab", { symbol: it.label, model: model || undefined });
      };
      if (kind === "board") {
        body.innerHTML = `<div class="w-lab"><div class="wl-h"><span class="k">TEST ${esc(String((r || rows[0] || {}).split || "2020").slice(0, 4))}→</span><span>${labBadge(it)}</span>${tag}<span class="r">RANKED BY DSR</span></div>
          <div class="wl-b">${labWBoardHtml(rows, model, (n || {}).n)}</div>${foot(`<span>DSR at <b>${labNum((n || {}).n) ? n.n : "—"}</b> trials on ${esc(it.label)}</span>`)}</div>`;
        body.querySelectorAll("tbody tr[data-m]").forEach((tr) => { tr.onclick = () => wsSetModel(inst, tr.dataset.m); });
        return wire();
      }
      if (!model) { body.innerHTML = say(`${esc(it.label)} · NOT RUN`, "No Lab model has run on this symbol. OPEN IN LAB and RUN."); return; }
      if (kind === "equity") {
        if (!r) { body.innerHTML = say("NOT RUN", `${esc(labName(model))} has no run on ${esc(it.label)}.`); return; }
        let c;
        try { c = await getJSON(`/api/lab/curves/${encodeURIComponent(r.id)}`); } catch (e) { if (my === seq) body.innerHTML = say("CURVES DID NOT LOAD", esc(e.message)); return; }
        if (my !== seq || !document.body.contains(body)) return;
        const ccy = r.currency || it.currency;
        body.innerHTML = `<div class="w-lab"><div class="wl-h"><b>${esc(labName(model)).toUpperCase()}</b><span>${labOne(ccy)} START${ccy ? ` (${esc(ccy)})` : ""} · LOG</span>${tag}<span class="r">TEST SR <b>${labF2(r.test_sharpe)}</b> · HOLD ${labF2(r.hold_sharpe)}</span></div>
          <div class="wl-b"><div class="w-chart-host" style="position:absolute;inset:0"><div class="w-legend"><span class="m">MODEL</span><span class="h">BUY &amp; HOLD</span></div></div></div>
          ${foot(`<span>CAGR <b>${labPct((r.test || {}).cagr)}</b> test · max DD ${labPct((r.test || {}).max_drawdown)} · ${esc(labCostShort(r.costs))}</span>`)}</div>`;
        wire();
        chart = mkChart(body.querySelector(".w-chart-host"), { rightPriceScale: { ...chartTheme.rightPriceScale, mode: 1 }, timeScale: { ...chartTheme.timeScale, timeVisible: false } });
        const pts = (a) => (a || []).filter(([, v]) => labNum(v) && v > 0).map(([t, v]) => ({ time: t, value: v }));
        chart.addSeries(LWC.LineSeries, { color: "#63605a", lineWidth: 1, priceLineVisible: false }).setData(pts(c.hold_equity));
        chart.addSeries(LWC.LineSeries, { color: "#ffa62b", lineWidth: 2, priceLineVisible: false }).setData(pts(c.equity));
        inst.onResize = () => chart && chart.timeScale().fitContent();
        requestAnimationFrame(inst.onResize);
        return;
      }
      let e;
      try { e = (await getJSON(`/api/lab/robustness/${encodeURIComponent(model)}/${encodeURIComponent(it.id)}`)).robustness; }
      catch (err) {
        if (my !== seq || !document.body.contains(body)) return;
        body.innerHTML = /no robustness run/i.test(err.message)
          ? say("NO ROBUSTNESS RUN", `${esc(labName(model))} on ${esc(it.label)}: stage-1 gate ${r && r.passes ? "PASS" : "FAIL"}, test SR ${labF2(r && r.test_sharpe)}. ROBUST in the Lab runs the ten checks.`)
          : say("NOT READ", esc(err.message));
        return;
      }
      if (my !== seq || !document.body.contains(body)) return;
      if (kind === "funnel") {
        body.innerHTML = `<div class="w-lab"><div class="wl-h"><b>${esc(labName(model)).toUpperCase()}</b>${tag}<span class="r">SURVIVES <b>${esc(e.survived)}</b> OF ${(e.funnel || []).length}</span></div>
          <div class="wl-b">${labWFunnelHtml(e)}</div>${foot(`<span>gate ${r && r.passes ? "<b>PASS</b>" : "FAIL"}</span>`)}</div>`;
        return wire();
      }
      const g = e.grid;
      if (!g) { body.innerHTML = say("NO MAP", esc(e.map_note || "the model declares fewer than two settings")); return; }
      const f = labRbStep(e, "isolated peak"), ok = f && f.status === "pass";
      const draw = () => {
        const el = body.querySelector(".wl-b.hm");
        if (!el || el.clientHeight < 60 || el.clientWidth < 80) return;
        el.innerHTML = labHeatSvg(el.clientWidth, el.clientHeight, which === "build" ? g.build_sharpe : g.test_sharpe, which, g, labMapLim(g));
      };
      body.innerHTML = `<div class="w-lab"><div class="wl-h"><b>${esc(labName(model)).toUpperCase()}</b><span>${esc(g.cells)} cells</span>${tag}<span class="r"><span class="${ok ? "up" : "down"}" style="font-weight:700;letter-spacing:.1em">${ok ? "✓ PLATEAU" : f && f.status === "fail" ? "✗ PEAK" : "– N/A"}</span>
          <span class="seg"><button data-w="build" class="${which === "build" ? "on" : ""}">BUILD</button><button data-w="test" class="${which === "test" ? "on" : ""}">TEST</button></span></span></div>
        <div class="wl-b hm"></div>${foot(`<span>as written ${labF2(which === "build" ? g.default.build_sharpe : g.default.test_sharpe)} · build peak ${labF2(which === "build" ? g.peak.build_sharpe : g.peak.test_sharpe)}</span>`)}</div>`;
      body.querySelectorAll(".seg button").forEach((x) => { x.onclick = () => { which = x.dataset.w; load(); }; });
      wire();
      inst.onResize = draw;
      requestAnimationFrame(draw);
    };
    inst.onSymbol = (s) => { inst.config.symbol = s; load(); };
    inst.onModel = () => load();
    inst.destroy = drop;
    new ResizeObserver(() => inst.onResize && inst.onResize()).observe(body);
    load();
  };
}

async function renderWorkspace(view) {
  wsInstances.clear();
  gsGrid = null;
  let names = ["main"];
  try { names = (await getJSON("/api/layouts")).names; } catch {}
  if (!state.wsName || !names.includes(state.wsName)) state.wsName = names[0];
  view.innerHTML = `
    <div class="ws-toolbar">
      <select class="in" id="ws-name">
        ${names.map((n) => `<option${n === state.wsName ? " selected" : ""}>${esc(n)}</option>`).join("")}
      </select>
      <button class="btn ghost" id="ws-new" title="new named layout">+ LAYOUT</button>
      <select class="in" id="ws-add-type">
        ${Object.entries(WS_WIDGETS).map(([k, v]) => `<option value="${k}">${v.title}</option>`).join("")}
      </select>
      <button class="btn" id="ws-add">ADD WIDGET</button>
      <button class="btn ghost" id="ws-preset" title="load the volatility-desk preset">VOL PRESET</button>
      <button class="btn ghost" id="ws-lab" title="load the Lab preset: chart, chain and four Lab widgets on channel A">LAB PRESET</button>
      <button class="btn ghost" id="ws-reset">RESET</button>
      <span class="ws-hint">SHIFT+W ADDS · DRAG HEADER · CH A/B/C LINK SYMBOLS AND LAB MODELS · AUTOSAVES TO "${esc(state.wsName)}"</span>
    </div>
    <div class="grid-stack"></div>`;
  $("#ws-name").onchange = () => { state.wsName = $("#ws-name").value; show("workspace"); };
  $("#ws-new").onclick = () => {
    const v = window.prompt("layout name (e.g. volatility, positional):", "");
    const n = v && v.trim().toLowerCase().replace(/[^a-z0-9_-]/g, "-");
    if (n) { state.wsName = n; show("workspace"); }
  };

  gsGrid = GridStack.init(
    { cellHeight: 86, margin: 0, float: false, handle: ".w-head", animate: true },
    view.querySelector(".grid-stack"),
  );
  gsGrid.on("change", saveLayoutSoon);

  let layout = null;
  try {
    const saved = await getJSON(`/api/layout?name=${encodeURIComponent(state.wsName || "main")}`);
    if (saved.widgets && saved.widgets.length) {
      layout = saved.widgets;
      Object.assign(CHANNELS, saved.channels || {});
      Object.assign(CHMODEL, saved.models || {});
    }
  } catch {}
  (layout || WS_DEFAULT).forEach((wdg) =>
    wsAddWidget(wdg.type, { x: wdg.x, y: wdg.y, w: wdg.w, h: wdg.h }, wdg.config || {}));

  $("#ws-add").onclick = () => { wsAddWidget($("#ws-add-type").value); saveLayoutSoon(); };
  $("#ws-reset").onclick = async () => {
    await postJSON(`/api/layout?name=${encodeURIComponent(state.wsName || "main")}`,
      wsLayoutBody(WS_DEFAULT.map((w) => ({ ...w }))));
    show("workspace");
  };
  $("#ws-preset").onclick = async () => {
    await postJSON(`/api/layout?name=${encodeURIComponent(state.wsName || "main")}`,
      wsLayoutBody(WS_DEFAULT_VOL.map((w) => ({ ...w }))));
    show("workspace");
  };
  $("#ws-lab").onclick = async () => {
    const sym = state.symbol || "NIFTY";
    CHANNELS.A = sym;
    await postJSON(`/api/layout?name=${encodeURIComponent(state.wsName || "main")}`,
      wsLayoutBody(WS_DEFAULT_LAB.map((w) => ({ ...w, config: { ...w.config, symbol: sym } }))));
    show("workspace");
  };
}

/* ---------- DATA STORE (capture coverage — what's real) ---------- */

async function renderDatastore(view) {
  view.innerHTML = `
    ${panel({ title: "BULK EXPORT — HISTORICAL CANDLES", id: "exp-panel", meta: "UP TO 20 SYMBOLS · LONG FORMAT", body: `
      <div class="exp-row">
        <input id="exp-syms" class="exp-input" spellcheck="false"
               placeholder="NIFTY, BANKNIFTY, RELIANCE, TCS…">
        <select id="exp-period" class="viz-select">
          ${["1mo", "6mo", "1y", "2y", "5y", "10y", "max"].map((p) => `<option${p === "5y" ? " selected" : ""}>${p}</option>`).join("")}
        </select>
        <select id="exp-interval" class="viz-select">
          ${["1d", "1h", "15m", "5m"].map((i) => `<option>${i}</option>`).join("")}
        </select>
        <button class="viz-mini run" id="exp-csv">↓ CSV</button>
        <button class="viz-mini run" id="exp-parquet">↓ PARQUET</button>
        <button class="viz-mini" id="exp-backfill" title="Pull period=max daily history for every symbol Shunkan knows (indexes, universes, watchlist, all F&O underlyings when a broker is connected) into the local archive">⛁ BACKFILL EVERYTHING · MAX HISTORY</button>
      </div>
      <div class="feed-note">Every row carries a <b>source</b> column naming the provider —
        offline demo data exports labeled <i>synthetic-demo</i>, never disguised as market data.
        Intraday intervals are limited by what the source keeps (Yahoo: ~2y of 1h, ~60d of 15m).</div>` })}
    ${panel({ title: "HISTORY ARCHIVE — GROWS WHILE THE TERMINAL RUNS", id: "arc-panel", flush: true, meta: "—",
              body: loading("reading archive") })}
    ${panel({ title: "LOCAL DATA STORE", id: "dta-panel", flush: true, meta: "—",
              body: loading("reading store") })}`;

  const dl = (fmt) => {
    const syms = $("#exp-syms").value.trim() || "NIFTY,BANKNIFTY";
    window.location.href = `/api/export/history?symbols=${encodeURIComponent(syms)}` +
      `&period=${$("#exp-period").value}&interval=${$("#exp-interval").value}&fmt=${fmt}`;
    toast(`Export started — check your downloads`, "ok");
  };
  $("#exp-csv").onclick = () => dl("csv");
  $("#exp-parquet").onclick = () => dl("parquet");

  const arcMeta = (html) => { const p = $("#arc-panel"); if (p) p.querySelector(".panel-meta").innerHTML = html; };
  const pollBackfill = async () => {
    try {
      const s = await getJSON("/api/archive/backfill");
      if (s.running) {
        arcMeta(`<b class="warn">BACKFILL ${s.done}/${s.total}</b> · ${s.current || "…"} · ${s.ok} OK` +
                (s.failed.length ? ` · ${s.failed.length} FAILED` : ""));
        setTimeout(pollBackfill, 2500);
      } else if (s.finished_at) {
        arcMeta(`BACKFILL DONE — ${s.ok}/${s.total} SYMBOLS` +
                (s.failed.length ? ` · FAILED: ${s.failed.slice(0, 8).join(", ")}${s.failed.length > 8 ? "…" : ""}` : ""));
        toast(`Backfill complete: ${s.ok}/${s.total} symbols archived`, "ok");
        if (state.view === "datastore") show("datastore");
      }
    } catch {}
  };
  $("#exp-backfill").onclick = async () => {
    try {
      const r = await postJSON("/api/archive/backfill");
      toast(`Backfill started — ${r.total} symbols, period=max`, "ok");
      pollBackfill();
    } catch (e) { toast(`Backfill: ${e.message}`, "err"); }
  };
  getJSON("/api/archive/backfill").then((s) => { if (s.running) pollBackfill(); }).catch(() => {});
  getJSON("/api/watchlist").then((w) => {
    const el = $("#exp-syms");
    if (el && !el.value && Array.isArray(w.symbols || w))
      el.value = (w.symbols || w).slice(0, 12).join(",");
  }).catch(() => {});

  try {
    const a = await getJSON("/api/store/archive");
    const entries = Object.entries(a.symbols);
    $("#arc-panel .panel-meta").innerHTML =
      stamp(`${entries.length} SYMBOLS · ${(a.size_bytes / 1048576).toFixed(1)} MB · SYNCS EVERY 6H WHILE LIVE`);
    $("#arc-panel .panel-body").innerHTML = entries.length ? `
      <table class="tbl"><thead><tr>
        <th>SYMBOL</th><th>ROWS</th><th>FIRST</th><th>LAST</th><th>SOURCE</th></tr></thead>
        <tbody>${entries.map(([s, e]) => `<tr>
          <td class="txt sym">${s}</td><td>${e.rows}</td>
          <td class="faint">${e.first}</td><td class="faint">${e.last}</td>
          <td class="faint">${e.source}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">Archive is empty — it fills automatically ~25s after a live
         (non-offline) server start, then re-syncs every 6 hours. Synthetic data is never written.</div>`;
  } catch (e) {
    $("#arc-panel .panel-body").innerHTML = `<div class="empty">${e.message}</div>`;
  }

  try {
    const s = await getJSON("/api/store/stats");
    $("#dta-panel .panel-meta").innerHTML = stamp(`${(s.size_bytes / 1048576).toFixed(1)} MB ON DISK`);
    const chainRows = Object.entries(s.chains);
    const barRows = Object.entries(s.bars);
    $("#dta-panel .panel-body").innerHTML = `
      <div class="feed-note">Everything below is REAL captured market data — the basis for ΔOI,
        local IV rank and straddle charts. Numbers derived from it cite their snapshot timestamps (ⓘ).
        Derived metrics refuse to report until enough history accumulates; nothing is back-filled or simulated.</div>
      <div class="row cols-2" style="padding:10px 12px">
        <div>
          <div class="panel-title" style="margin-bottom:7px">OPTION-CHAIN SNAPSHOTS</div>
          ${chainRows.length ? `<table class="tbl"><thead><tr>
            <th>SYMBOL</th><th>DAYS</th><th>FIRST</th><th>LAST</th><th>SNAPS TODAY</th></tr></thead>
            <tbody>${chainRows.map(([sym, c]) => `<tr>
              <td class="txt sym">${sym}</td><td>${c.days}</td>
              <td class="faint">${c.first}</td><td class="faint">${c.last}</td>
              <td>${c.snapshots_today}</td></tr>`).join("")}</tbody></table>`
            : `<div class="empty">No chain snapshots yet — they capture automatically every ~10 min
               during market hours and whenever the OPT view loads a live chain.</div>`}
          <div class="faint" style="margin-top:8px;font-size:10.5px">
            Unlocks: ΔOI vs stored basis · ATM-IV history → true IV rank (needs 20d) · intraday straddle chart</div>
        </div>
        <div>
          <div class="panel-title" style="margin-bottom:7px">1-MINUTE BARS (FROM LIVE TICKS)</div>
          ${barRows.length ? `<table class="tbl"><thead><tr>
            <th>SYMBOL</th><th>DAYS</th><th>FIRST</th><th>LAST</th></tr></thead>
            <tbody>${barRows.map(([sym, b]) => `<tr>
              <td class="txt sym">${sym}</td><td>${b.days}</td>
              <td class="faint">${b.first}</td><td class="faint">${b.last}</td></tr>`).join("")}</tbody></table>`
            : `<div class="empty">No bars yet — they build from the Kite tick stream while the
               server runs during market hours (demo-feed ticks are never stored).</div>`}
          <div class="faint" style="margin-top:8px;font-size:10.5px">
            Unlocks: tick-level charts · session VWAP from our own tape · intraday backtests</div>
        </div>
      </div>
      <div class="faint" style="padding:0 12px 10px;font-size:10px;font-family:var(--mono)">${s.root}</div>`;
  } catch (e) {
    $("#dta-panel .panel-body").innerHTML = `<div class="empty">${e.message}</div>`;
  }
}

/* ---------- QUANT LAB 3D (QNT) ----------
   WebGL surfaces over the same engines as everything else. The IV surface
   marks which slice is market data; the swarm optimizer replays a real PSO
   run where every fitness evaluation was a full backtest. */

const VIZ_TABS = [
  { id: "surface",    label: "IV SURFACE" },
  { id: "greeks",     label: "GREEKS" },
  { id: "montecarlo", label: "MONTE CARLO" },
  { id: "heston",     label: "HESTON" },
  { id: "correlation", label: "CORRELATION" },
  { id: "var",        label: "VAR" },
  { id: "frontier",   label: "FRONTIER" },
  { id: "kalman",     label: "KALMAN" },
  { id: "attention",  label: "ATTENTION" },
  { id: "swarm",      label: "SWARM → LAB" },
];
const vizState = { tab: "surface", greek: "gamma", side: "call", horizon: 60,
                   strategy: "sma_cross", period: "5y", handle: null,
                   universe: "indices", corrPeriod: "6mo",
                   start: "", end: "", xi: 0.6, rho: -0.7, q: 1e-5 };

/* researcher date window — appended to any request that supports it */
function vizWindowQS() {
  let qs = "";
  if (vizState.start) qs += `&start=${vizState.start}`;
  if (vizState.end) qs += `&end=${vizState.end}`;
  return qs;
}

function vizDispose() {
  if (vizState.handle) { try { vizState.handle.dispose(); } catch {} vizState.handle = null; }
}

async function renderViz(view, params = {}) {
  if (params.tab) vizState.tab = params.tab;
  vizDispose();
  view.innerHTML = `
    <div class="viz-bar">
      <input id="viz-sym" class="viz-sym" value="${state.symbol}" spellcheck="false"
             title="Symbol — Enter to reload">
      <div class="viz-tabs">
        ${VIZ_TABS.map((t) => `<button class="viz-tab${t.id === vizState.tab ? " active" : ""}"
          data-tab="${t.id}">${t.label}</button>`).join("")}
      </div>
      <span class="viz-controls" id="viz-controls"></span>
      <span class="viz-window" title="Optional exact date window — applies to CORRELATION, VAR, FRONTIER, KALMAN, ATTENTION and SWARM. Blank = rolling period.">
        <input type="date" id="viz-start" class="viz-date" value="${vizState.start}">
        <span class="faint">→</span>
        <input type="date" id="viz-end" class="viz-date" value="${vizState.end}">
      </span>
    </div>
    <div class="row viz-row">
      ${panel({ title: "3D — DRAG TO ORBIT · SCROLL TO ZOOM", meta: "—", id: "viz-panel",
                flush: true, body: `<div class="viz-host" id="viz-host">${loading("preparing scene")}</div>` })}
      <div style="display:grid;gap:12px;align-content:start">
        ${panel({ title: "READOUT", id: "viz-side", body: loading("…") })}
      </div>
    </div>`;

  $("#viz-sym").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { state.symbol = e.target.value.toUpperCase().trim(); loadVizTab(); }
  });
  $("#viz-start").onchange = (e) => { vizState.start = e.target.value; loadVizTab(); };
  $("#viz-end").onchange = (e) => { vizState.end = e.target.value; loadVizTab(); };
  view.querySelectorAll(".viz-tab").forEach((b) => {
    b.onclick = () => {
      vizState.tab = b.dataset.tab;
      view.querySelectorAll(".viz-tab").forEach((x) => x.classList.toggle("active", x === b));
      loadVizTab();
    };
  });
  loadVizTab();
}

function vizMeta(html) { const p = $("#viz-panel"); if (p) p.querySelector(".panel-meta").innerHTML = html; }
function vizSide(html) { const p = $("#viz-side"); if (p) p.querySelector(".panel-body").innerHTML = html; }
function vizHost() { return $("#viz-host"); }

async function loadVizTab() {
  vizDispose();
  const host = vizHost();
  if (!host) return;
  if (!window.Viz3D) {   // module script still parsing — retry shortly
    setTimeout(loadVizTab, 120);
    return;
  }
  $("#viz-controls").innerHTML = "";
  const title = $("#viz-panel .panel-title");
  if (title) title.textContent = {
    correlation: "PEARSON MATRIX — DAILY RETURNS",
    kalman: "KALMAN FILTER — LEVEL · TREND · SURPRISE",
  }[vizState.tab] || "3D — DRAG TO ORBIT · SCROLL TO ZOOM";
  host.innerHTML = loading("computing");
  vizSide(loading("…"));
  try {
    if (vizState.tab === "surface") await vizSurfaceTab(host);
    else if (vizState.tab === "greeks") await vizGreeksTab(host);
    else if (vizState.tab === "montecarlo") await vizMonteCarloTab(host);
    else if (vizState.tab === "correlation") await vizCorrelationTab(host);
    else if (vizState.tab === "var") await vizVarTab(host);
    else if (vizState.tab === "frontier") await vizFrontierTab(host);
    else if (vizState.tab === "heston") await vizHestonTab(host);
    else if (vizState.tab === "kalman") await vizKalmanTab(host);
    else if (vizState.tab === "attention") await vizAttentionTab(host);
    else await vizSwarmTab(host);
  } catch (e) {
    host.innerHTML = `<div class="empty">${e.message}</div>`;
    vizSide(`<div class="empty">${e.message}</div>`);
  }
}

async function vizSurfaceTab(host) {
  const d = await getJSON(`/api/viz/surface/${state.symbol}`);
  vizState.handle = Viz3D.mountSurface(host, {
    xs: d.strikes, zs: d.days, grid: d.iv,
    xLabel: "STRIKE", zLabel: "DAYS TO EXPIRY", yLabel: "IV",
    yFmt: (v) => `${(v * 100).toFixed(0)}%`,
    highlightRow: d.market_row, spotX: d.spot,
  });
  vizMeta(stamp(`SRC ${d.source.toUpperCase()} · GRID ${d.days.length}×${d.strikes.length} · ${d.elapsed_ms.toFixed(1)}ms`));
  const wingIdx = 0, atmIdx = d.iv[d.market_row].length >> 1;
  const skew = d.iv[d.market_row][wingIdx] - d.iv[d.market_row][atmIdx];
  vizSide(`
    <table class="viz-kv">
      <tr><td>SPOT</td><td>${fmt.n(d.spot)}</td></tr>
      <tr><td>ATM IV</td><td>${(d.atm_iv * 100).toFixed(1)}% ${iM(d.prov.surface, "IV SURFACE")}</td></tr>
      <tr><td>MARKET EXPIRY</td><td>${Math.round(d.chain_days)}d (amber slice)</td></tr>
      <tr><td>SMILE STRIKES</td><td>${d.strikes.length}</td></tr>
      <tr><td>SOURCE</td><td class="faint">${d.source}</td></tr>
    </table>
    ${insightBlock([
      { what: `Smile is ${skew > 0.01 ? "put-skewed" : skew < -0.01 ? "call-skewed" : "balanced"}`,
        why: `deep wing IV ${(d.iv[d.market_row][wingIdx] * 100).toFixed(1)}% vs ATM ${(d.atm_iv * 100).toFixed(1)}% on the market slice` },
      { what: "Only the amber slice is quoted data",
        why: "other maturities damp the smile by √(T_chain/T) — a documented model extension, not quotes" },
    ])}`);
}

async function vizGreeksTab(host) {
  $("#viz-controls").innerHTML = `
    ${["delta", "gamma", "theta", "vega"].map((g) =>
      `<button class="viz-mini${vizState.greek === g ? " active" : ""}" data-g="${g}">${g.toUpperCase()}</button>`).join("")}
    <span class="status-sep"></span>
    ${["call", "put"].map((s) =>
      `<button class="viz-mini${vizState.side === s ? " active" : ""}" data-s="${s}">${s.toUpperCase()}</button>`).join("")}`;
  document.querySelectorAll(".viz-mini[data-g]").forEach((b) => {
    b.onclick = () => { vizState.greek = b.dataset.g; loadVizTab(); };
  });
  document.querySelectorAll(".viz-mini[data-s]").forEach((b) => {
    b.onclick = () => { vizState.side = b.dataset.s; loadVizTab(); };
  });

  const d = await getJSON(`/api/viz/greeks/${state.symbol}?greek=${vizState.greek}&side=${vizState.side}`);
  vizState.handle = Viz3D.mountSurface(host, {
    xs: d.strikes, zs: d.days, grid: d.values,
    xLabel: "STRIKE", zLabel: "DAYS TO EXPIRY", yLabel: d.greek.toUpperCase(),
    spotX: d.spot,
  });
  vizMeta(stamp(`BS MODEL AT ${d.basis === "eod" ? `${d.source.toUpperCase()} · NOT LIVE ·` : "LIVE"} SPOT/IV · ${d.elapsed_ms.toFixed(1)}ms`));
  // locate the extreme cell to state where the exposure concentrates
  let mi = 0, mj = 0, mv = -Infinity;
  d.values.forEach((row, j) => row.forEach((v, i) => {
    if (Math.abs(v) > mv) { mv = Math.abs(v); mi = i; mj = j; }
  }));
  vizSide(`
    <table class="viz-kv">
      <tr><td>GREEK</td><td>${d.greek.toUpperCase()} (${d.side.toUpperCase()}) ${iM(d.prov.surface, "GREEKS SURFACE")}</td></tr>
      <tr><td>SPOT</td><td>${fmt.n(d.spot)}</td></tr>
      <tr><td>ATM IV USED</td><td>${(d.sigma * 100).toFixed(1)}%</td></tr>
      <tr><td>PEAK |${d.greek.toUpperCase()}|</td><td>${d.values[mj][mi].toPrecision(3)}</td></tr>
    </table>
    ${insightBlock([
      { what: `${d.greek} concentrates at K≈${fmt.n(d.strikes[mi], 0)}, T≈${Math.round(d.days[mj])}d`,
        why: "the grid's largest absolute value — where hedging flow is most sensitive" },
      { what: "Flat-IV model surface",
        why: "real smiles shift the concentration; read it as shape, not as quotes" },
    ])}`);
}

async function vizMonteCarloTab(host) {
  $("#viz-controls").innerHTML = [30, 60, 90, 120].map((h) =>
    `<button class="viz-mini${vizState.horizon === h ? " active" : ""}" data-h="${h}">${h}D</button>`).join("");
  document.querySelectorAll(".viz-mini[data-h]").forEach((b) => {
    b.onclick = () => { vizState.horizon = +b.dataset.h; loadVizTab(); };
  });

  const d = await getJSON(`/api/viz/montecarlo/${state.symbol}?horizon=${vizState.horizon}`);
  vizState.handle = Viz3D.mountFan(host, d);
  vizMeta(stamp(`${d.n_paths} PATHS · BLOCK BOOTSTRAP OF ${d.hist_bars} REAL DAILY RETURNS · ${d.elapsed_ms.toFixed(0)}ms`));
  const last = (k) => d.envelope[k][d.envelope[k].length - 1];
  vizSide(`
    <table class="viz-kv">
      <tr><td>ANCHOR SPOT</td><td>${fmt.n(d.spot)} ${iM(d.prov.fan, "PRICE FAN")}</td></tr>
      <tr><td>HORIZON</td><td>${d.horizon_days} sessions</td></tr>
      <tr><td>P(UP)</td><td class="${d.prob_up >= 0.5 ? "up" : "down"}">${(d.prob_up * 100).toFixed(1)}%</td></tr>
      <tr><td>P5 TERMINAL</td><td>${fmt.n(last("p5"))}</td></tr>
      <tr><td>P50 TERMINAL</td><td>${fmt.n(last("p50"))}</td></tr>
      <tr><td>P95 TERMINAL</td><td>${fmt.n(last("p95"))}</td></tr>
    </table>
    ${insightBlock([
      { what: `${d.horizon_days}-session range ${fmt.n(last("p5"), 0)}–${fmt.n(last("p95"), 0)} (90% of resampled histories)`,
        why: `${d.n_paths} block-bootstrap paths of ${state.symbol}'s own returns — fat tails preserved, no normality assumed` },
      { what: "Not a forecast",
        why: "resampling the past cannot see regime changes; it prices the *shape* of recent risk" },
    ])}`);
}

function corrCell(c, isDiag) {
  if (isDiag) return `<td class="cc diag">1.00</td>`;
  const a = Math.min(Math.abs(c), 1);
  const bg = c >= 0
    ? `rgba(241,86,75,${(a * 0.52).toFixed(3)})`
    : `rgba(88,166,255,${(a * 0.52).toFixed(3)})`;
  return `<td class="cc" style="background:${bg}">${c.toFixed(2)}</td>`;
}

async function vizCorrelationTab(host) {
  const UNIS = ["indices", "nifty50", "banks", "it", "fno", "mega", "tech", "etf"];
  $("#viz-controls").innerHTML = `
    <select id="corr-uni" class="viz-select">
      ${UNIS.map((u) => `<option${u === vizState.universe ? " selected" : ""}>${u}</option>`).join("")}
    </select>
    ${["3mo", "6mo", "1y"].map((p) =>
      `<button class="viz-mini${vizState.corrPeriod === p ? " active" : ""}" data-p="${p}">${p.toUpperCase()}</button>`).join("")}`;
  $("#corr-uni").onchange = (e) => { vizState.universe = e.target.value; loadVizTab(); };
  document.querySelectorAll(".viz-mini[data-p]").forEach((b) => {
    b.onclick = () => { vizState.corrPeriod = b.dataset.p; loadVizTab(); };
  });

  const d = await getJSON(`/api/viz/correlation?universe=${vizState.universe}&period=${vizState.corrPeriod}${vizWindowQS()}`);
  const n = d.symbols.length;
  host.innerHTML = `
    <div class="corr-wrap">
      <table class="corr-tbl">
        <thead><tr><th></th>${d.symbols.map((s) => `<th>${s}</th>`).join("")}</tr></thead>
        <tbody>
          ${d.matrix.map((row, j) => `<tr><th>${d.symbols[j]}</th>
            ${row.map((c, i) => corrCell(c, i === j)).join("")}</tr>`).join("")}
        </tbody>
      </table>
      <div class="corr-legend">
        <span class="lg neg">−1.0 inverse</span><span class="lg zero">0 independent</span>
        <span class="lg pos">+1.0 lockstep</span>
      </div>
    </div>`;
  vizMeta(stamp(`${n}×${n} · ${d.n_obs} OVERLAPPING DAYS · ${d.period.toUpperCase()} · ${d.elapsed_ms.toFixed(0)}ms`));
  const top = d.top_pairs[0], hedge = d.hedge_pairs[0];
  vizSide(`
    <table class="viz-kv">
      <tr><td>UNIVERSE</td><td>${d.universe} (${n}) ${iM(d.prov.matrix, "CORRELATION")}</td></tr>
      <tr><td>AVG CORR</td><td>${d.avg_corr.toFixed(2)}</td></tr>
      <tr><td>MOST CORRELATED</td><td>${top.a}↔${top.b} <span class="${top.corr >= 0 ? "down" : "up"}">${top.corr >= 0 ? "+" : ""}${top.corr.toFixed(2)}</span></td></tr>
      <tr><td>BEST HEDGE</td><td>${hedge.a}↔${hedge.b} <span class="${hedge.corr < 0 ? "up" : ""}">${hedge.corr >= 0 ? "+" : ""}${hedge.corr.toFixed(2)}</span></td></tr>
      ${d.dropped.length ? `<tr><td>DROPPED (THIN)</td><td class="faint">${d.dropped.join(", ")}</td></tr>` : ""}
    </table>
    <div class="panel-title" style="margin:10px 0 5px">TIGHTEST PAIRS</div>
    <table class="viz-kv">${d.top_pairs.map((p) =>
      `<tr><td>${p.a}↔${p.b}</td><td>${p.corr >= 0 ? "+" : ""}${p.corr.toFixed(2)}</td></tr>`).join("")}
    </table>
    <div class="panel-title" style="margin:10px 0 5px">DIVERSIFIERS</div>
    <table class="viz-kv">${d.hedge_pairs.map((p) =>
      `<tr><td>${p.a}↔${p.b}</td><td>${p.corr >= 0 ? "+" : ""}${p.corr.toFixed(2)}</td></tr>`).join("")}
    </table>
    ${insightBlock([
      { what: `Portfolio diversification is ${Math.abs(d.avg_corr) < 0.35 ? "healthy" : Math.abs(d.avg_corr) < 0.6 ? "moderate" : "poor"}`,
        why: `average pairwise correlation ${d.avg_corr.toFixed(2)} across ${d.n_obs} overlapping days` },
      { what: "Regime-dependent number",
        why: "correlations converge toward 1 in a crash — a calm-period matrix understates joint risk" },
    ])}`);
}

const VIZ_UNIVERSES = ["indices", "nifty50", "banks", "it", "fno", "mega", "tech", "etf"];

function vizUniverseControls(periods) {
  $("#viz-controls").innerHTML = `
    <select id="vu-uni" class="viz-select">
      ${VIZ_UNIVERSES.map((u) => `<option${u === vizState.universe ? " selected" : ""}>${u}</option>`).join("")}
    </select>
    ${periods.map((p) =>
      `<button class="viz-mini${vizState.corrPeriod === p ? " active" : ""}" data-p="${p}">${p.toUpperCase()}</button>`).join("")}`;
  $("#vu-uni").onchange = (e) => { vizState.universe = e.target.value; loadVizTab(); };
  document.querySelectorAll(".viz-mini[data-p]").forEach((b) => {
    b.onclick = () => { vizState.corrPeriod = b.dataset.p; loadVizTab(); };
  });
}

async function vizVarTab(host) {
  vizUniverseControls(["6mo", "1y", "2y"]);
  const d = await getJSON(`/api/viz/var?universe=${vizState.universe}&period=${vizState.corrPeriod}${vizWindowQS()}`);
  vizState.handle = Viz3D.mountSurface(host, {
    xs: d.surface_bins.map((b) => b * 100), zs: d.horizons, grid: d.surface,
    xLabel: "P&L %", zLabel: "HORIZON (SESSIONS)", yLabel: "DENSITY",
    yFmt: (v) => v.toFixed(1),
  });
  vizMeta(stamp(`${d.n_paths} JOINT BOOTSTRAP PATHS · ${d.n_obs} OVERLAPPING DAYS · ${d.elapsed_ms.toFixed(0)}ms`));
  const hz = d.horizons;
  const rows = [0, 3, 5, hz.length - 1].filter((i, k, a) => a.indexOf(i) === k)
    .map((i) => `<tr><td>${hz[i]}D VAR / ES</td>
      <td class="down">−${(d.var_curve[i] * 100).toFixed(2)}% / −${(d.es_curve[i] * 100).toFixed(2)}%</td></tr>`).join("");
  vizSide(`
    <table class="viz-kv">
      <tr><td>BASKET</td><td>equal-wt ${d.symbols.length} ${iM(d.prov.var, "VALUE AT RISK")}</td></tr>
      ${rows}
      <tr><td>${hz[hz.length - 1]}D UPSIDE P95</td><td class="up">+${(d.p95_curve[hz.length - 1] * 100).toFixed(2)}%</td></tr>
    </table>
    ${insightBlock([
      { what: `A 1-in-20 bad ${hz[hz.length - 1]}-session stretch loses ${(d.var_curve[hz.length - 1] * 100).toFixed(1)}%+`,
        why: `5th percentile of ${d.n_paths} joint-bootstrap paths; tail average (ES) −${(d.es_curve[hz.length - 1] * 100).toFixed(1)}%` },
      { what: "History-bounded estimate",
        why: "a loss larger than anything in the sample window cannot appear — VaR is a floor on surprise, not a ceiling" },
    ])}`);
}

async function vizFrontierTab(host) {
  if (vizState.universe === "indices") vizState.universe = "nifty50";
  vizUniverseControls(["1y", "2y"]);
  const d = await getJSON(`/api/viz/frontier?universe=${vizState.universe}&period=${vizState.corrPeriod}${vizWindowQS()}`);
  vizState.handle = Viz3D.mountScatter(host, {
    points: d.points.map((p) => [p[0] * 100, p[1] * 100, p[2]]),
    xLabel: "VOL % (ANN)", yLabel: "RETURN %", zLabel: "SHARPE",
    marks: [
      { x: d.max_sharpe.vol * 100, y: d.max_sharpe.ret * 100, c: d.max_sharpe.sharpe,
        color: 0xf0a826, label: "MAX SHARPE" },
      { x: d.min_vol.vol * 100, y: d.min_vol.ret * 100, c: d.min_vol.sharpe,
        color: 0x58a6ff, label: "MIN VOL" },
    ],
  });
  vizMeta(stamp(`${d.n_portfolios} RANDOM LONG-ONLY PORTFOLIOS · ${d.n_obs} DAYS · ${d.elapsed_ms.toFixed(0)}ms`));
  const wRows = (p) => Object.entries(p.weights).sort((a, b) => b[1] - a[1]).slice(0, 5)
    .map(([s, w]) => `<tr><td>${s}</td><td>${(w * 100).toFixed(1)}%</td></tr>`).join("");
  vizSide(`
    <table class="viz-kv">
      <tr><td>MAX SHARPE</td><td>${d.max_sharpe.sharpe.toFixed(2)} ${iM(d.prov.frontier, "FRONTIER")}</td></tr>
      <tr><td>· RET / VOL</td><td>${(d.max_sharpe.ret * 100).toFixed(1)}% / ${(d.max_sharpe.vol * 100).toFixed(1)}%</td></tr>
      <tr><td>MIN VOL</td><td>${(d.min_vol.vol * 100).toFixed(1)}% ann</td></tr>
    </table>
    <div class="panel-title" style="margin:10px 0 5px">MAX-SHARPE TOP WEIGHTS</div>
    <table class="viz-kv">${wRows(d.max_sharpe)}</table>
    <div class="panel-title" style="margin:10px 0 5px">MIN-VOL TOP WEIGHTS</div>
    <table class="viz-kv">${wRows(d.min_vol)}</table>
    ${insightBlock([
      { what: "The cloud's upper-left hull is the attainable frontier",
        why: `${d.n_portfolios} Dirichlet portfolios over ${d.symbols.length} names — no optimizer, no shorting` },
      { what: "Weights are illustrative, not advice",
        why: "μ from one year of history is the noisiest input in finance; re-run across periods before acting" },
    ])}`);
}

async function vizHestonTab(host) {
  $("#viz-controls").innerHTML = `
    <span class="faint" style="font-size:9.5px">ξ</span>
    ${[0.2, 0.6, 1.2].map((x) => `<button class="viz-mini${vizState.xi === x ? " active" : ""}" data-xi="${x}">${x}</button>`).join("")}
    <span class="status-sep"></span>
    <span class="faint" style="font-size:9.5px">ρ</span>
    ${[-0.9, -0.7, -0.3].map((r) => `<button class="viz-mini${vizState.rho === r ? " active" : ""}" data-rho="${r}">${r}</button>`).join("")}`;
  document.querySelectorAll(".viz-mini[data-xi]").forEach((b) => {
    b.onclick = () => { vizState.xi = +b.dataset.xi; loadVizTab(); };
  });
  document.querySelectorAll(".viz-mini[data-rho]").forEach((b) => {
    b.onclick = () => { vizState.rho = +b.dataset.rho; loadVizTab(); };
  });
  const d = await getJSON(`/api/viz/heston/${state.symbol}?xi=${vizState.xi}&rho=${vizState.rho}`);
  vizState.handle = Viz3D.mountFan(host, d);
  vizMeta(stamp(`v₀ FROM ${d.basis === "eod" ? `${d.source.toUpperCase()} · NOT LIVE ·` : "LIVE"} ATM IV (${(Math.sqrt(d.v0) * 100).toFixed(1)}%) · ${d.n_paths} PATHS · ${d.elapsed_ms.toFixed(0)}ms`));
  vizSide(`
    <table class="viz-kv">
      <tr><td>SPOT / v₀</td><td>${fmt.n(d.spot)} / ${d.v0.toFixed(4)} ${iM(d.prov.fan, "HESTON")}</td></tr>
      <tr><td>κ MEAN REVERSION</td><td>${d.kappa}</td></tr>
      <tr><td>ξ VOL-OF-VOL / ρ</td><td>${d.xi} / ${d.rho}</td></tr>
      <tr><td>FELLER 2κθ ≥ ξ²</td><td class="${d.feller_ok ? "up" : "down"}">${d.feller_ok ? "SATISFIED" : "VIOLATED"}</td></tr>
      <tr><td>P(UP) ${d.horizon_days}D</td><td class="${d.prob_up >= 0.5 ? "up" : "down"}">${(d.prob_up * 100).toFixed(1)}%</td></tr>
    </table>
    ${insightBlock([
      { what: `With ρ=${d.rho}, vol-of-vol buys crash risk`,
        why: `downside percentile deepens as ξ rises — the smile's skew is exactly this asymmetry priced in` },
      { what: "Scenario machine, not a forecast",
        why: `v₀ is anchored to the ${d.basis === "eod" ? "end-of-day" : "live"} chain; κ/θ/ξ/ρ are your inputs — calibrate to the smile before quoting` },
    ])}`);
}

async function vizKalmanTab(host) {
  $("#viz-controls").innerHTML = `
    <span class="faint" style="font-size:9.5px">TREND AGILITY</span>
    ${[["1e-7", "SMOOTH"], ["1e-5", "BALANCED"], ["1e-3", "FAST"]].map(([v, l]) =>
      `<button class="viz-mini${vizState.q === +v ? " active" : ""}" data-q="${v}">${l}</button>`).join("")}`;
  document.querySelectorAll(".viz-mini[data-q]").forEach((b) => {
    b.onclick = () => { vizState.q = +b.dataset.q; loadVizTab(); };
  });
  const d = await getJSON(`/api/viz/kalman/${state.symbol}?q=${vizState.q}${vizWindowQS()}`);
  vizDispose();
  host.innerHTML = `
    <div style="padding:12px">
      <canvas id="kal-price"></canvas>
      <div class="panel-title" style="margin:10px 0 4px">INNOVATION Z — SURPRISE PER BAR (±2σ RAILS)</div>
      <canvas id="kal-z"></canvas>
    </div>`;
  const X = (i) => i;
  const fx = (v) => d.times[Math.round(v)] ? d.times[Math.round(v)].slice(2) : "";
  linePlot($("#kal-price"), [
    { points: d.close.map((v, i) => ({ x: X(i), y: v })), color: "#5d6470", width: 1.1 },
    { points: d.level.map((v, i) => ({ x: X(i), y: v + 0 })), color: "#f0a826", width: 1.8 },
    { points: d.level.map((v, i) => ({ x: X(i), y: v * Math.exp(d.band[i]) })), color: "rgba(240,168,38,0.35)", width: 1 },
    { points: d.level.map((v, i) => ({ x: X(i), y: v * Math.exp(-d.band[i]) })), color: "rgba(240,168,38,0.35)", width: 1 },
  ], { height: 260, fmtX: fx, fmtY: (v) => fmt.compact(v) });
  linePlot($("#kal-z"), [
    { points: d.innovation_z.map((v, i) => ({ x: X(i), y: v })), color: "#58a6ff", width: 1.2, fillZero: true },
  ], { height: 120, zeroLine: true, fmtX: fx, fmtY: (v) => v.toFixed(1) });
  vizMeta(stamp(`${d.bars} BARS · q=${d.q} r=${d.r} · ${d.elapsed_ms.toFixed(1)}ms`));
  const slopeAnn = d.slope[d.slope.length - 1] * 252;
  vizSide(`
    <table class="viz-kv">
      <tr><td>FILTERED LEVEL</td><td>${fmt.n(d.level[d.level.length - 1])} ${iM(d.prov.filter, "KALMAN")}</td></tr>
      <tr><td>TREND (ANN.)</td><td class="${slopeAnn >= 0 ? "up" : "down"}">${(slopeAnn * 100).toFixed(1)}%/yr</td></tr>
      <tr><td>LAST SURPRISE z</td><td class="${Math.abs(d.last_z) > 2 ? "down" : ""}">${d.last_z.toFixed(2)}σ</td></tr>
    </table>
    ${insightBlock([
      { what: Math.abs(d.last_z) > 2
          ? `Latest bar was a ${d.last_z.toFixed(1)}σ surprise vs the filter`
          : "Price is tracking the filtered trend",
        why: `innovation z ${d.last_z.toFixed(2)} against the ±2σ rails` },
      { what: `Trend estimate ${(slopeAnn * 100).toFixed(1)}%/yr drift`,
        why: `state-space slope; agility set by q=${d.q} — a filter smooths the past, it does not know the future` },
    ])}`);
}

async function vizAttentionTab(host) {
  const d = await getJSON(`/api/viz/attention/${state.symbol}?window=90${vizWindowQS()}`);
  const n = d.dates.length;
  vizState.handle = Viz3D.mountSurface(host, {
    xs: d.dates.map((_, i) => i), zs: d.dates.map((_, i) => i), grid: d.matrix,
    xLabel: "KEY DAY →", zLabel: "QUERY DAY →", yLabel: "ATTN",
    yFmt: (v) => v.toFixed(2), highlightRow: n - 1,
  });
  vizMeta(stamp(`${n}×${n} UNTRAINED KERNEL ATTENTION · ${d.elapsed_ms.toFixed(1)}ms · AMBER ROW = TODAY`));
  vizSide(`
    <table class="viz-kv">
      <tr><td>TODAY</td><td>${d.dates[n - 1]} ${iM(d.prov.attention, "ATTENTION")}</td></tr>
      <tr><td>ANALOG ${d.fwd_days}D MEAN</td><td class="${d.analog_fwd_mean >= 0 ? "up" : "down"}">${fmt.pct(d.analog_fwd_mean)}</td></tr>
    </table>
    <div class="panel-title" style="margin:10px 0 5px">TODAY'S TOP ANALOG DAYS</div>
    <table class="viz-kv">
      ${d.top_analogs.map((t) => `<tr><td>${t.date} · w=${(t.weight * 100).toFixed(1)}%</td>
        <td class="${(t.fwd ?? 0) >= 0 ? "up" : "down"}">${t.fwd === null || t.fwd === undefined ? "—" : fmt.pct(t.fwd)}</td></tr>`).join("")}
    </table>
    ${insightBlock([
      { what: `After the days most like today, ${state.symbol} averaged ${fmt.pct(d.analog_fwd_mean)} over ${d.fwd_days} sessions`,
        why: "similarity-weighted history of the top analogs' forward returns" },
      { what: "Untrained attention — analog research, not prediction",
        why: "state similarity says setups rhyme; it cannot say they resolve the same way" },
    ])}`);
}

async function vizSwarmTab(host) {
  const sym = state.symbol;
  $("#viz-controls").innerHTML = `<button class="viz-mini run" id="swarm-lab">OPEN THE LAB ON ${esc(sym)} ▸</button>`;
  $("#swarm-lab").onclick = () => show("lab", { symbol: sym });
  host.innerHTML = `<div class="empty" style="text-align:left;line-height:1.6;max-width:720px">The swarm optimiser moved to the Lab.
    A model there declares its settings with ranges, and ROBUST searches them on the build period as a counted parameter map
    (every cell a trial, with its 3D surface), then reads the plateau, PBO, walk-forward, jitter and a cross-check, so the
    winner is never quoted as if it were the only thing tried. The six presets are Lab models: LAB ${esc(sym)} sma_cross opens one.</div>`;
  vizSide(`<div class="feed-note">A swarm finds an in-sample peak. The Lab's settings map shows the whole plane and whether the
    peak is a plateau or a spike, and every point it searched raises the bar the result has to clear.</div>`);
}

/* ---------- MORNING BRIEF (BRF) ----------
   The whole research loop in one screen: cues → positioning → vol setup →
   quant reads → news → a transparent vote count. Degraded sources are
   flagged on the vote itself — the brief never hides its weak legs. */

const CUE_LABELS = { "^GSPC": "S&P 500", "^IXIC": "NASDAQ", INDIAVIX: "INDIA VIX",
                     USDINR: "USD/INR", "GC=F": "GOLD", "BZ=F": "BRENT", "^TNX": "US 10Y" };
const DIR_CHIP = { bullish: ["▲", "up"], bearish: ["▼", "down"], neutral: ["•", "faint"] };

async function renderBrief(view, params = {}) {
  // The daily analysis: root first (what the underlying did), then vol, then
  // derivatives positioning, then who moved, then base rates, then news.
  // Modelled on a desk end-of-day note with one deliberate difference: it
  // ends at the facts. No verdict, no trade call.
  if (params.symbol) state.symbol = params.symbol.toUpperCase();
  view.innerHTML = `
    <div class="viz-bar">
      <input id="brf-sym" class="viz-sym" value="${esc(state.symbol)}" spellcheck="false">
      <input type="date" id="brf-on" class="viz-sym" style="width:140px"
             title="replay a past day: the close-of-day journal when recorded, else reconstructed from the stores">
      <span class="faint" style="font-size:10.5px">DAILY ANALYSIS — root to derivatives · facts and base rates, no verdict by design</span>
      <button class="viz-mini run" id="brf-run">REFRESH ⟳</button>
    </div>
    <div id="brf-body">${loading("composing: chart · vol · positioning · participants · base rates · news")}</div>`;
  $("#brf-sym").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { state.symbol = e.target.value.toUpperCase().trim(); loadDaily(); }
  });
  $("#brf-run").onclick = loadDaily;
  $("#brf-on").onchange = loadDaily;
  loadDaily();
}

const secErr = (v) => `<div class="empty" style="padding:8px 12px">${esc(v.error || "unavailable")}</div>`;

function factsCard(f) {
  const line = (html, pad = "6px 12px") => `<div class="empty" style="padding:${pad}">${html}</div>`;
  const warn = (t) => line(`<span class="warn">⚠ ${esc(t)}</span>`, "2px 12px");
  const err = (label, v) => line(`${label} · ${esc(v.source || "facts")}: ${esc(v.error || "unavailable")}`);
  if (f.error) return err("FACTS", f);
  const s = f.session || {}, pr = f.price || {}, po = f.positioning || {};
  const fl = f.flows || {}, ex = f.expiry || {}, ca = f.calendar || {};
  const out = [];

  if (s.error) out.push(err("SESSION", s));
  else {
    const exps = ex.error ? "" : Object.entries(ex.symbols || {}).map(([k, v]) => v.error
      ? `${esc(k)} —` : `${esc(k)} ${esc(v.next)} (${esc(v.sessions_left)} sess)`).join(" · ");
    out.push(line(`as of ${esc(s.as_of)} · for session ${esc(s.for_session)} · ${esc((s.phase || "").replace("_", " "))}${
      exps ? ` · next expiry ${exps}` : ""}${
      (s.holidays_skipped || []).length ? ` · holiday skipped ${esc(s.holidays_skipped.join(", "))}` : ""}`));
    (s.warnings || []).forEach((w) => out.push(warn(w)));
  }
  if (ex.error) out.push(err("EXPIRY", ex));
  else if (ex.warning) out.push(warn(ex.warning));

  if (pr.error) out.push(err("PRICE", pr));
  else {
    const v = pr.vix || {};
    out.push(line(`settled close ${fmt.n(pr.close)} <span class="${cls(pr.change_pct)}">${fmt.pct(pr.change_pct / 100)}</span>
      · gap ${fmt.pct(pr.gap_pct / 100)} · range ${fmt.n(pr.range_pct, 2)}%
      · realised vol ${fmt.n(pr.rv5, 1)}% (5d) / ${fmt.n(pr.rv21, 1)}% (21d)
      · ${v.error ? `VIX —` : `VIX ${fmt.n(v.close, 2)} (${fmt.n(v.pctile, 1)}th since ${esc((v.since || "").slice(0, 4))})`}
      · ${esc(pr.as_of)} <span class="faint">${esc(pr.source)}</span>`));
    if (pr.note) out.push(warn(pr.note));
    if (pr.unsettled_bar_dropped) out.push(line(`<span class="faint">${esc(pr.unsettled_bar_dropped.date)} bar dropped: ${esc(pr.unsettled_bar_dropped.reason)}</span>`, "2px 12px"));
    if (pr.fill_error) out.push(line(`<span class="faint">provider fill failed: ${esc(pr.fill_error)}</span>`, "2px 12px"));
  }

  if (po.error) out.push(err("POSITIONING", po));
  else {
    out.push(metricsStrip([
      ["PCR FRONT", fmt.n(po.pcr_front, 2), ""],
      ["PCR NEXT", fmt.n(po.pcr_next, 2), ""],
      ["CALL WALL", fmt.i(po.call_wall), "down"],
      ["PUT WALL", fmt.i(po.put_wall), "up"],
      ["MAX PAIN", fmt.i(po.max_pain), ""],
      ["STRADDLE", fmt.n(po.straddle, 2), ""],
      ["IMPLIED MOVE", po.implied_move_pct == null ? "—" : "±" + fmt.n(po.implied_move_pct, 2) + "%", ""],
      ["BASIS", fmt.n(po.basis, 2), cls(po.basis)],
    ]));
    const adds = (rows, c) => (rows || []).map((a) => `${fmt.i(a.strike)} <span class="${c}">+${
      a.lots == null ? fmt.compact(a.oi_change) : fmt.compact(a.lots) + " lots"}</span>`).join(" · ") || "—";
    out.push(line(`${esc(po.source)} · front ${esc(po.front_expiry)} · next ${esc(po.next_expiry || "—")}
      · ATM ${fmt.i(po.atm_strike)} · spot ${fmt.n(po.spot)} <span class="faint">(${esc(po.spot_source || "—")})</span>`));
    out.push(line(`OI adds · calls ${adds(po.call_oi_adds, "down")} · puts ${adds(po.put_oi_adds, "up")}`, "2px 12px"));
    [po.call_wall_note, po.put_wall_note].filter(Boolean)
      .forEach((n) => out.push(line(`<span class="faint">${esc(n)}</span>`, "2px 12px")));
  }

  if (fl.error) out.push(err("FLOWS", fl));
  else {
    const part = fl.participant || {}, fut = fl.fii_index_futures || {}, cash = fl.cash || {};
    const fii = (part.by_participant || {}).FII || {};
    const asOf = (v) => v.stale
      ? `<span class="warn" title="${esc(v.note || "")}">${esc(v.as_of)} · stale</span>` : esc(v.as_of);
    const row = (label, v, buy, sell, net, d) => v.error
      ? `<tr><td class="txt sym">${label}</td><td class="txt faint" colspan="4">${esc(v.source || "")}: ${esc(v.error)}</td></tr>`
      : `<tr><td class="txt sym">${label}</td><td>${buy == null ? "—" : fmt.n(buy, d)}</td>
          <td>${sell == null ? "—" : fmt.n(sell, d)}</td><td class="${cls(net)}">${fmt.n(net, d)}</td>
          <td class="txt">${asOf(v)}</td></tr>`;
    const side = (who) => (cash.error ? cash : { ...cash, ...(cash[who] || {}) });
    out.push(`<table class="tbl"><thead><tr><th class="txt">FLOW</th><th>BUY</th><th>SELL</th><th>NET</th>
      <th class="txt">AS OF</th></tr></thead><tbody>
      ${row("FII IDX FUT NET Δ1D · contracts", part, null, null, fii.idx_fut_net_chg, 0)}
      ${row("FII IDX FUT · ₹ cr", fut, fut.buy_cr, fut.sell_cr, fut.net_cr, 2)}
      ${row("FII CASH · ₹ cr", side("fii"), side("fii").buy_cr, side("fii").sell_cr, side("fii").net_cr, 2)}
      ${row("DII CASH · ₹ cr", side("dii"), side("dii").buy_cr, side("dii").sell_cr, side("dii").net_cr, 2)}
    </tbody></table>`);
    [part, fut, cash].filter((v) => v.stale && v.note)
      .forEach((v) => out.push(line(`<span class="faint">${esc(v.note)}</span>`, "2px 12px")));
    if (!cash.error && cash.basis) out.push(line(`<span class="faint">cash: ${esc(cash.basis)}</span>`, "2px 12px"));
  }

  if (ca.error) out.push(err("CALENDAR", ca));
  else {
    const rows = ca.rows || [];
    out.push(rows.length ? `<table class="tbl"><thead><tr><th class="txt">NEXT 48 H · IST</th>
      <th class="txt">EVENT</th><th class="txt">KIND</th></tr></thead><tbody>
      ${rows.map((r) => `<tr title="${esc(r.source)}"><td class="txt">${esc((r.at_ist || "").slice(0, 16).replace("T", " "))}</td>
        <td class="txt">${esc(r.what)}</td><td class="txt faint">${esc((r.kind || "").replace("_", " "))}</td></tr>`).join("")}
    </tbody></table>` : line("next 48 h: no expiry, holiday, board meeting or macro event"));
    Object.entries(ca.errors || {}).forEach(([k, v]) => out.push(line(`<span class="faint">${esc(k.replace("_", " "))}: ${esc(v)}</span>`, "2px 12px")));
    (ca.stale || []).forEach((k) => out.push(line(`<span class="faint">${esc(k)} schedule not sourced past ${esc((ca.coverage || {})[k] || "—")}</span>`, "2px 12px")));
  }
  return out.join("");
}

function briefBasis(d) {
  const pos = d.positioning || {};
  const live = d.session && d.session.phase === "open" && !pos.fallback_reason && !pos.error;
  return (d.served_from || "live") === "live" && !live ? "end of day" : d.served_from || "live";
}

async function loadDaily() {
  const host = $("#brf-body");
  if (!host) return;
  try {
    const on = $("#brf-on") && $("#brf-on").value ? `?on=${$("#brf-on").value}` : "";
    const [d, mig, cnd, facts] = await Promise.all([
      getJSON(`/api/analysis/daily/${encodeURIComponent(state.symbol)}${on}`),
      on ? Promise.resolve(null)
         : getJSON(`/api/analysis/intraday/${encodeURIComponent(state.symbol)}`).catch(() => null),
      getJSON(`/api/candles/${encodeURIComponent(state.symbol)}`).catch(() => null),
      on ? Promise.resolve(null)
         : getJSON(`/api/facts/${encodeURIComponent(state.symbol)}`)
             .catch((e) => ({ error: e.message, source: "/api/facts" })),
    ]);
    const ch = d.chart || {}, vol = d.vol || {}, pos = d.positioning || {};
    const parts = d.participants || {}, ev = d.events || {}, news = d.news || {};

    const chartBody = ch.error ? secErr(ch) : `
      ${metricsStrip([
        ["CLOSE", fmt.n(ch.close), ""],
        ["DAY", fmt.pct(ch.chg_pct / 100), cls(ch.chg_pct)],
        ["GAP", fmt.pct(ch.gap_pct / 100), cls(ch.gap_pct)],
        ["INTRADAY", fmt.pct(ch.intraday_pct / 100), cls(ch.intraday_pct)],
        ["WEEK", fmt.pct(ch.week_chg_pct / 100), cls(ch.week_chg_pct)],
        ["CANDLE", esc((ch.daily_candle || "").toUpperCase()),
          ch.daily_candle && ch.daily_candle.includes("bear") ? "down"
          : ch.daily_candle && ch.daily_candle.includes("bull") ? "up" : ""],
      ])}
      <div class="empty" style="padding:6px 12px">closed at ${
        ch.range_pos_pct == null ? "—" : fmt.n(ch.range_pos_pct, 0) + "% of the day range"} ·
        realised vol ${fmt.n(ch.rv5, 1)}% (5d) / ${fmt.n(ch.rv21, 1)}% (21d)${
        ch.vwap !== undefined ? ` · VWAP ${ch.vwap == null
          ? `— <span class="faint" title="${esc(ch.vwap_note || "")}">(${esc(ch.vwap_note || "unavailable")})</span>`
          : `${fmt.n(ch.vwap)} <span class="faint">(${esc(ch.vwap_note || "")})</span>`}` : ""}${
        ch.unsettled_bar_dropped ? ` · <span class="faint">${esc(ch.unsettled_bar_dropped.date)} bar dropped: ${
          esc(ch.unsettled_bar_dropped.reason)}</span>` : ""}</div>`;

    const volBody = vol.error ? secErr(vol) : `
      ${metricsStrip([
        ["INDIA VIX", fmt.n(vol.vix, 2), ""],
        ["PERCENTILE", fmt.n(vol.vix_pctile, 1) + "th", vol.vix_pctile < 20 ? "down" : vol.vix_pctile > 80 ? "up" : ""],
        ["ATM IV", pos.atm_iv_pct ? fmt.n(pos.atm_iv_pct, 2) + "%" : "—", ""],
        ["IMPLIED MOVE", pos.implied_move_pct ? "±" + fmt.n(pos.implied_move_pct, 2) + "%" : "—", ""],
      ])}
      <div class="empty" style="padding:6px 12px">VIX percentile is against every session since 2008 in the local archive (as of ${esc(vol.vix_date || "—")})</div>`;

    const pcrOi = pos.pcr_oi ?? pos.pcr_front, oiSup = pos.support ?? pos.put_wall;
    const oiRes = pos.resistance ?? pos.call_wall, posWarn = pos.staleness_warning || pos.warning;
    const mpDist = pos.dist_to_max_pain_pct
      ?? (pos.max_pain != null && pos.spot ? (pos.max_pain / pos.spot - 1) * 100 : null);
    const posBody = pos.error
      ? `<div class="empty" style="padding:8px 12px">${esc(pos.error)}${
          (pos.source_trail || []).map((t) => `<br><span class="faint">· ${esc(t)}</span>`).join("")}${
          pos.bhav_error ? `<br><span class="faint">· bhavcopy fallback: ${esc(pos.bhav_error)}</span>` : ""}</div>`
      : `${metricsStrip([
          ["PCR (OI)", fmt.n(pcrOi, 2), pcrOi > 1.1 ? "up" : pcrOi < 0.9 ? "down" : ""],
          ["MAX PAIN", fmt.i(pos.max_pain), ""],
          ["VS SPOT", mpDist == null ? "—" : fmt.pct(mpDist / 100), cls(mpDist)],
          ["OI SUPPORT", fmt.i(oiSup), "up"],
          ["OI RESIST", fmt.i(oiRes), "down"],
        ])}
        <div class="empty" style="padding:6px 12px">${esc(pos.source || "")} · expiry ${esc(pos.expiry || pos.front_expiry || "—")}${
          pos.is_model ? ' · <span class="warn">MODELLED — positioning here is not market data</span>' : ""}${
          pos.fallback_reason ? ` · <span class="faint">${esc(pos.fallback_reason)}</span>` : ""}${
          pos.bhav_error ? ` · <span class="faint">bhavcopy fallback: ${esc(pos.bhav_error)}</span>` : ""}${
          pos.vol_note ? ` · <span class="faint">${esc(pos.vol_note)}</span>` : ""}</div>${
        [pos.session_warning, posWarn].filter(Boolean).map((w) =>
          `<div class="empty" style="padding:2px 12px"><span class="warn">⚠ ${esc(w)}</span></div>`).join("")}`;

    const partBody = parts.error ? secErr(parts) : `
      <table class="tbl"><thead><tr><th class="txt">WHO</th>
        <th>IDX FUT NET</th><th>Δ1D</th><th>IDX OPT NET</th><th>Δ1D</th><th class="txt">READ</th>
      </tr></thead><tbody>
        ${Object.entries(parts.by_participant || {}).map(([who, r]) => `<tr>
          <td class="txt sym">${esc(who)}</td>
          <td class="${cls(r.idx_fut_net)}">${fmt.n(r.idx_fut_net, 0)}</td>
          <td class="${cls(r.idx_fut_net_chg)}">${r.idx_fut_net_chg == null ? "—" : fmt.n(r.idx_fut_net_chg, 0)}</td>
          <td class="${cls(r.idx_opt_net)}">${fmt.n(r.idx_opt_net, 0)}</td>
          <td class="${cls(r.idx_opt_net_chg)}">${r.idx_opt_net_chg == null ? "—" : fmt.n(r.idx_opt_net_chg, 0)}</td>
          <td class="txt ${r.read === "added bullish exposure" ? "up" : r.read === "added bearish exposure" ? "down" : "faint"}">${esc(r.read || "")}</td></tr>`).join("")}
      </tbody></table>
      <div class="empty" style="padding:6px 12px">NSE participant-wise OI, ${esc(parts.date || "")} vs ${esc(parts.prev_date || "")} ·
        contracts, direction-sign convention (long calls + short puts = bullish) · levels are structural, the CHANGE is the read</div>`;

    const evToday = (ev.today && ev.today.classification) || "—";
    const study = (key, label) => {
      const s0 = ev[key]; if (!s0 || s0.error) return "";
      const rows = ["1", "5", "10", "21"].map((h) => {
        const c = s0.horizons[h], b = s0.baseline[h];
        if (!c || !c.n) return "";
        return `<tr><td class="txt">${label} → +${h}d</td>
          <td class="${cls(c.mean_pct)}">${fmt.n(c.mean_pct, 2)}%</td>
          <td>${fmt.n(c.hit_rate * 100, 0)}%</td>
          <td class="faint">${fmt.n(b.mean_pct, 2)}%</td>
          <td class="faint">${c.t_stat == null ? "—" : fmt.n(c.t_stat, 1)}</td>
          <td class="faint">${c.n}</td></tr>`;
      }).join("");
      return rows;
    };
    const evBody = ev.error ? secErr(ev) : `
      <div class="empty" style="padding:6px 12px">latest session classifies as
        <b class="${evToday.includes("down") ? "down" : evToday.includes("up") ? "up" : ""}">${esc(evToday)}</b>
        (z = ${ev.today && ev.today.z != null ? ev.today.z : "—"}) ·
        base rates below are history, not a forecast</div>
      <table class="tbl"><thead><tr><th class="txt">AFTER A…</th>
        <th>MEAN</th><th>HIT</th><th>ANY-DAY MEAN</th><th>t</th><th>n</th></tr></thead>
      <tbody>${study("down_2s", "−2σ day")}${study("up_2s", "+2σ day")}</tbody></table>`;

    const newsBody = news.error ? secErr(news) : `
      <div class="empty" style="padding:6px 12px">bias ${esc(String(news.bias_label || "—"))}
        (${news.bias_score == null ? "—" : fmt.n(news.bias_score, 2)}) · ${news.n_items || 0} headlines</div>
      ${(news.headlines || []).map((h) => `<div class="empty" style="padding:2px 12px">· ${esc(h.title)}
        <span class="faint">${esc(h.source || "")}</span></div>`).join("")}`;

    const sec = (title, body) => panel({ title, flush: true, meta: "", body });
    host.innerHTML = `
      <div class="empty" style="padding:4px 2px">${(() => {
        if (!d.as_of) return ageStamp(null);
        const sn = d.session;
        if (sn && sn.prev_session && d.as_of >= sn.prev_session) {
          const label = sn.phase === "post_close"
            ? (d.as_of >= sn.today ? "SESSION CLOSED" : "TODAY'S CLOSE NOT SYNCED YET")
            : { open: "LIVE SESSION", pre_open: "PRE-OPEN", closed: "MARKET CLOSED TODAY" }[sn.phase] || esc(sn.phase);
          return `<span class="age" title="the chart reads settled bars only; today's bar counts once captured after the 15:30 close">LAST SETTLED CLOSE ${esc(d.as_of)} · ${label}</span>`;
        }
        return ageStamp(d.as_of + "T15:30:00+05:30");
      })()}
        <span class="faint">· ${esc(briefBasis(d))} · root → derivatives · every section fails to a named reason, never a filled box</span></div>
      <div style="display:grid;gap:6px">
        ${facts ? sec("FACTS — END OF DAY, FROM NSE FILES", factsCard(facts)) : ""}
        ${sec("CHART — THE UNDERLYING", chartBody)}
        ${cnd ? sec("CANDLE PATTERNS — SHAPES AND THEIR MEASURED RECORD", (() => {
          if (!cnd.recent || !cnd.recent.length) {
            return `<div class="empty" style="padding:8px 12px">no defined pattern in the last sessions — most days print none, honestly</div>`;
          }
          return cnd.recent.map((r) => {
            const h = r.record && r.record.horizons && r.record.horizons["1"];
            const rec = h
              ? `n=${r.record.n} · +1d ${h.mean_pct >= 0 ? "+" : ""}${h.mean_pct.toFixed(2)}% vs ${h.baseline_pct >= 0 ? "+" : ""}${h.baseline_pct.toFixed(2)}% any-day · hit ${(h.hit_rate * 100).toFixed(0)}%${h.n < 20 ? " (thin)" : ""}`
              : "no forward window yet";
            return `<div class="empty" style="padding:5px 12px">
              <b class="${r.direction === "bullish" ? "up" : r.direction === "bearish" ? "down" : "faint"}">${esc(r.pattern.toUpperCase())}</b>
              <span class="faint">${esc(r.date)}</span> · <span style="font-size:10.5px">${rec}</span></div>`;
          }).join("");
        })()) : ""}
        ${sec("VOLATILITY", volBody)}
        ${sec("OPEN INTEREST & POSITIONING", posBody)}
        ${mig && !mig.error && pos.expiry_today ? sec("EXPIRY INTRADAY — PAIN & WALL MIGRATION", `
          <div style="padding:8px 12px"><canvas class="plot" id="brf-mig" style="height:120px"></canvas></div>
          <div class="empty" style="padding:2px 12px">walls built since first capture (${esc((mig.window || [""])[0].slice(11, 19))} UTC):
            calls ${(mig.walls_built.calls || []).map(([k, v]) => `${fmt.i(k)} <span class="down">+${fmt.compact(v)}</span>`).join(" · ")} ·
            puts ${(mig.walls_built.puts || []).map(([k, v]) => `${fmt.i(k)} <span class="up">+${fmt.compact(v)}</span>`).join(" · ")}</div>
          <div class="empty" style="padding:2px 12px"><span class="faint">${esc(mig.note || "")} · ${mig.n_snapshots} snapshots</span></div>`) : ""}
        ${sec("PARTICIPANTS — WHO MOVED (FII / DII / CLIENT / PRO)", partBody)}
        ${sec("EVENT BASE RATES — WHAT HISTORY SAYS ABOUT A DAY LIKE TODAY", evBody)}
        ${sec("NEWS", newsBody)}
      </div>`;
    if (mig && !mig.error && pos.expiry_today && $("#brf-mig")) {
      linePlot($("#brf-mig"), [
        { points: mig.path.map((r) => ({ x: Date.parse(r.ts), y: r.spot })), color: "#58a6ff", width: 1.4 },
        { points: mig.path.map((r) => ({ x: Date.parse(r.ts), y: r.max_pain })), color: "#f0a826", width: 1.4 },
      ], { height: 120, fmtY: (v) => fmt.i(v), fmtX: (v) => fmt.ist(new Date(v)) });
    }
  } catch (e) {
    host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

/* ---------- ML STUDIO (MLS) ----------
   Pure-numpy models on real history: chronological split, majority-class
   baseline always shown, and the caveat that a small edge on one split is
   exploration, not a trading system. */

const mlsState = { model: "stumps", horizon: 5, period: "5y",
                   features: ["ret1", "ret5", "rsi14", "ema_gap", "vol20"] };

async function renderMLStudio(view, params = {}) {
  if (params.symbol) state.symbol = params.symbol.toUpperCase();
  let feats = {};
  try { feats = await getJSON("/api/ml/features"); } catch {}
  view.innerHTML = `
    <div class="row mls-row">
      ${panel({ title: "MODEL CONFIG", id: "mls-cfg", body: `
        <table class="viz-kv">
          <tr><td>SYMBOL</td><td><input id="mls-sym" class="viz-sym" style="width:100%" value="${state.symbol}"></td></tr>
          <tr><td>MODEL</td><td><select id="mls-model" class="viz-select" style="width:100%">
            <option value="stumps"${mlsState.model === "stumps" ? " selected" : ""}>boosted stumps (numpy)</option>
            <option value="ridge"${mlsState.model === "ridge" ? " selected" : ""}>ridge regression</option>
          </select></td></tr>
          <tr><td>HORIZON</td><td><select id="mls-h" class="viz-select" style="width:100%">
            ${[1, 5, 10, 21].map((h) => `<option value="${h}"${h === mlsState.horizon ? " selected" : ""}>${h} session${h > 1 ? "s" : ""}</option>`).join("")}
          </select></td></tr>
          <tr><td>HISTORY</td><td><select id="mls-p" class="viz-select" style="width:100%">
            ${["2y", "5y", "10y", "max"].map((p) => `<option${p === mlsState.period ? " selected" : ""}>${p}</option>`).join("")}
          </select></td></tr>
          <tr><td>WINDOW</td><td>
            <input type="date" id="mls-start" class="viz-date" value="${mlsState.start || ""}">
            <input type="date" id="mls-end" class="viz-date" value="${mlsState.end || ""}">
          </td></tr>
        </table>
        <div class="panel-title" style="margin:12px 0 6px">FEATURES</div>
        <div class="mls-feats">
          ${Object.entries(feats).map(([n, desc]) => `
            <label class="mls-feat" title="${desc}">
              <input type="checkbox" data-f="${n}"${mlsState.features.includes(n) ? " checked" : ""}> ${n}
            </label>`).join("")}
        </div>
        <button class="viz-mini run" id="mls-train" style="margin-top:12px;width:100%;padding:9px">TRAIN ▶</button>
        <div class="feed-note" style="margin-top:10px">Strictly chronological split — trains on the past,
          tests on the future. The majority-class baseline always ships next to accuracy.</div>` })}
      ${panel({ title: "RESULTS", id: "mls-out", meta: "—",
                body: `<div class="empty">Configure and hit TRAIN — models are pure numpy,
                       training takes well under a second.</div>` })}
    </div>`;
  $("#mls-sym").addEventListener("keydown", (e) => {
    if (e.key === "Enter") state.symbol = e.target.value.toUpperCase().trim();
  });
  $("#mls-train").onclick = trainML;
}

async function trainML() {
  state.symbol = $("#mls-sym").value.toUpperCase().trim() || state.symbol;
  mlsState.model = $("#mls-model").value;
  mlsState.horizon = +$("#mls-h").value;
  mlsState.period = $("#mls-p").value;
  mlsState.features = Array.from(document.querySelectorAll(".mls-feat input:checked"))
    .map((c) => c.dataset.f);
  mlsState.start = $("#mls-start").value;
  mlsState.end = $("#mls-end").value;
  const btn = $("#mls-train");
  const body = $("#mls-out .panel-body");
  btn.disabled = true; btn.textContent = "TRAINING…";
  body.innerHTML = loading(`fitting ${mlsState.model} on ${state.symbol}`);
  try {
    const d = await postJSON("/api/ml/train", {
      symbol: state.symbol, features: mlsState.features, model: mlsState.model,
      period: mlsState.period, horizon: mlsState.horizon,
      start: mlsState.start || null, end: mlsState.end || null,
    });
    $("#mls-out .panel-meta").innerHTML =
      stamp(`${d.n_train} TRAIN / ${d.n_test} TEST ROWS · ${d.elapsed_ms.toFixed(0)}ms`);
    const edgeCls = d.edge > 0.02 ? "up" : d.edge < -0.02 ? "down" : "faint";
    body.innerHTML = `${synthBanner(d)}
      <table class="viz-kv">
        <tr><td>TEST ACCURACY</td><td>${(d.acc_test * 100).toFixed(1)}% ${iM(d.prov.accuracy, "ML ACCURACY")}</td></tr>
        <tr><td>MAJORITY BASELINE</td><td>${(d.baseline_test * 100).toFixed(1)}%</td></tr>
        <tr><td>EDGE VS BASELINE</td><td class="${edgeCls}">${d.edge >= 0 ? "+" : ""}${(d.edge * 100).toFixed(1)}pp</td></tr>
        <tr><td>TRAIN ACCURACY</td><td class="faint">${(d.acc_train * 100).toFixed(1)}% ${d.acc_train - d.acc_test > 0.1 ? "· overfit gap!" : ""}</td></tr>
        <tr><td>FWD RET | MODEL SAYS UP</td><td class="${d.up_ret_test >= 0 ? "up" : "down"}">${fmt.pct(d.up_ret_test)}</td></tr>
        <tr><td>FWD RET | MODEL SAYS DOWN</td><td class="${d.down_ret_test >= 0 ? "up" : "down"}">${fmt.pct(d.down_ret_test)}</td></tr>
        <tr><td>COUNTED IN THE LEDGER</td><td title="${esc((d.trials || {}).source || "")}">${fmt.i((d.trials || {}).n)} looks at ${esc(d.symbol)} · test SR ${d.test_sharpe === null || d.test_sharpe === undefined ? "—" : d.test_sharpe.toFixed(2)} · the Lab's DSR deflates by it</td></tr>
      </table>
      <div class="panel-title" style="margin:12px 0 6px">FEATURE IMPORTANCE</div>
      ${Object.entries(d.importances).map(([n, v]) => `
        <div class="mls-imp"><span class="lbl">${n}</span>
          <span class="bar"><span style="width:${(v * 100).toFixed(1)}%"></span></span>
          <span class="val">${(v * 100).toFixed(0)}%</span></div>`).join("")}
      <div class="panel-title" style="margin:14px 0 6px">TEST SEGMENT — FOLLOW THE CALLS (FRICTIONLESS)</div>
      <canvas id="mls-eq"></canvas>
      ${insightBlock([
        { what: d.edge > 0.03
            ? `${(d.edge * 100).toFixed(1)}pp above baseline on unseen data`
            : d.edge > 0
              ? "Barely above the majority baseline"
              : "No edge over always guessing the majority class",
          why: `${(d.acc_test * 100).toFixed(1)}% vs ${(d.baseline_test * 100).toFixed(1)}% on ${d.n_test} future rows the model never saw` },
        { what: "One split, one market, no costs",
          why: "non-stationarity and test-set luck are real — treat as exploration, not a system" },
      ])}`;
    linePlot($("#mls-eq"), [
      { points: d.equity_bh.map((v, i) => ({ x: i, y: v })), color: "#5d6470", width: 1.3 },
      { points: d.equity_model.map((v, i) => ({ x: i, y: v })), color: "#f0a826", width: 1.8 },
    ], { height: 160, fmtY: (v) => v.toFixed(2), fmtX: (v) => d.test_index[Math.round(v)] ? d.test_index[Math.round(v)].slice(5) : "" });
  } catch (e) {
    body.innerHTML = `<div class="empty">${e.message}</div>`;
  } finally {
    btn.disabled = false; btn.textContent = "TRAIN ▶";
  }
}


/* ---------- MACRO (MAC) ----------
   The rate the whole book is priced off, and the decade behind it.

   Shunkan could price a straddle but could not say what the repo rate was,
   which is a hole in a derivatives terminal: after the underlying, the
   risk-free rate is the largest input to an option price, and the MPC sets
   it.

   Two institutions, kept visibly apart because they differ in KIND and in
   FRESHNESS. RBI's corridor is the number itself, current, and is what you
   trade against. The World Bank series are annual and are context - drawn
   deliberately quieter, and labelled with the year they end, so a 2025 CPI
   print can never be misread as today's. Blending them into one strip would
   invite exactly that. */

const MAC = { d: null };

async function renderMacro(view) {
  view.innerHTML = panel({
    title: "MACRO — INDIA", id: "mac-panel", flush: true,
    meta: `<span id="mac-upd"></span>`,
    body: loading("reading the policy corridor"),
  });
  try {
    const d = await getJSON("/api/macro");
    MAC.d = d;
    const h = $("#mac-panel .panel-body");
    if (!h) return;
    $("#mac-upd").innerHTML = stamp();
    h.innerHTML = macCorridor(d) + macSeries(d) + `
      <div class="net-prov">
        <div><b class="blue">CORRIDOR</b> ${esc(d.source_note.corridor)}</div>
        <div><b class="blue">SERIES</b> ${esc(d.source_note.series)}</div>
      </div>`;
  } catch (e) {
    const h = $("#mac-panel .panel-body");
    if (h) h.innerHTML = `<div class="empty" style="padding:12px 14px">
      <b class="bad">could not load macro</b>
      <div style="margin-top:5px;font-size:11px">${esc(e.message)}</div></div>`;
  }
}

/* The corridor drawn as what it is: a band with a floor and a ceiling, and
   the policy rate sitting inside it. A row of seven numbers says the same
   thing and shows none of the structure - whether policy sits mid-corridor,
   and how much room the MPC has before it hits its own floor. */
function macCorridor(d) {
  const c = d.corridor;
  if (!c) {
    return `<div class="empty" style="padding:12px 14px">
      <b class="bad">policy corridor unavailable</b>
      <div style="margin-top:5px;font-size:11px">${esc(d.corridor_reason || "")}</div>
      <div class="faint" style="margin-top:6px;font-size:11px">
        The rates are read from RBI's own homepage. No fallback value is shown,
        because a stale repo rate is worse than none.</div></div>`;
  }
  const by = {};
  c.rates.forEach((r) => { by[r.key] = r; });
  const val = (k) => (by[k] && by[k].pct != null) ? by[k].pct : null;
  const sdf = val("sdf"), msf = val("msf"), repo = val("repo");

  let band = "";
  if (sdf != null && msf != null && repo != null && msf > sdf) {
    const W = 1000, H = 96, PAD = 130;
    const span = msf - sdf;
    const x = (v) => PAD + ((v - sdf) / span) * (W - PAD * 2);
    band = `
    <svg class="mac-band" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
      <rect class="mac-band-bg" x="${x(sdf)}" y="34" width="${x(msf) - x(sdf)}" height="26"/>
      ${[["sdf", sdf, "FLOOR · SDF", "start"], ["msf", msf, "CEILING · MSF", "end"]].map(
        ([k, v, lab, anch]) => `
        <line class="mac-tick" x1="${x(v)}" y1="28" x2="${x(v)}" y2="66"/>
        <text class="mac-band-l" x="${x(v)}" y="22" text-anchor="middle">${lab}</text>
        <text class="mac-band-v" x="${x(v)}" y="82" text-anchor="middle">${v.toFixed(2)}%</text>`).join("")}
      <line class="mac-repo" x1="${x(repo)}" y1="22" x2="${x(repo)}" y2="72"/>
      <text class="mac-repo-l" x="${x(repo)}" y="14" text-anchor="middle">POLICY REPO</text>
      <text class="mac-repo-v" x="${x(repo)}" y="94" text-anchor="middle">${repo.toFixed(2)}%</text>
    </svg>
    <div class="mac-band-note">Corridor width <b class="hl">${c.corridor_width_bps} bps</b>
      · policy sits ${repo === sdf ? "on the floor"
        : repo === msf ? "on the ceiling"
        : `${Math.round((repo - sdf) * 100)} bps above the floor`}.
      A cut moves the whole band down; the floor is where surplus liquidity earns.</div>`;
  }

  const cell = (r) => `
    <div class="kv" title="${esc(r.note)}">
      <div class="k">${esc(r.label.toUpperCase())}</div>
      <div class="v ${r.pct == null ? "" : "amber"}">${
        r.pct == null ? "—" : r.pct.toFixed(2) + "%"}</div>
    </div>`;
  const missing = c.rates.filter((r) => r.pct == null);
  return `
    ${band}
    <div class="kv-strip">${c.rates.map(cell).join("")}</div>
    ${missing.length ? `<div class="net-fine"><b class="bad">${missing.length} of ${
      c.expected} rates could not be read.</b> ${missing.map((r) =>
      `${esc(r.label)} — ${esc(r.reason || "")}`).join(" · ")}</div>` : ""}
    <div class="net-fine">Read live from <a href="${esc(c.source)}" target="_blank"
      rel="noopener">rbi.org.in</a>. ${esc(c.source_note)}. Hover a tile for what it means.</div>`;
}

/* Small multiples. Area charts rather than bars: these ARE continuous annual
   series, unlike the half-yearly RPT filings, so a line is the honest shape
   here where it was the dishonest one there. */
function macSeries(d) {
  const card = (s) => {
    if (!s.points || !s.points.length) {
      return `<div class="mac-card">
        <div class="mac-card-h">${esc(s.label)}</div>
        <div class="empty" style="padding:10px 4px;font-size:11px">${esc(s.reason || "no data")}</div>
      </div>`;
    }
    const pts = s.points, W = 320, H = 84, PAD = 4;
    const vals = pts.map((p) => p.value);
    const mn = Math.min(...vals, 0), mx = Math.max(...vals);
    const rng = (mx - mn) || 1;
    const x = (i) => PAD + (i / Math.max(1, pts.length - 1)) * (W - PAD * 2);
    const y = (v) => H - PAD - ((v - mn) / rng) * (H - PAD * 2 - 12);
    const line = pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join("");
    const area = `${line}L${x(pts.length - 1).toFixed(1)},${H - PAD}L${x(0).toFixed(1)},${H - PAD}Z`;
    const last = pts[pts.length - 1];
    const fmtv = (v) => s.unit === "USD"
      ? "$" + (v / 1e9).toFixed(0) + "bn"
      : v.toFixed(2) + (s.unit === "%" || s.unit === "% GDP" ? "%" : "");
    const prev = pts.length > 1 ? pts[pts.length - 2].value : null;
    const dir = prev == null ? "" : last.value >= prev ? "up" : "down";
    return `<div class="mac-card" title="${esc(s.note)}">
      <div class="mac-card-h">${esc(s.label)}
        <span class="faint">${esc(s.unit)}</span></div>
      <div class="mac-card-v ${dir}">${fmtv(last.value)}
        <span class="faint">${last.year}</span></div>
      <svg class="mac-spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
        <path class="mac-area" d="${area}"/>
        <path class="mac-line" d="${line}"/>
        <circle class="mac-dot" cx="${x(pts.length - 1).toFixed(1)}"
                cy="${y(last.value).toFixed(1)}" r="2.4"/>
      </svg>
      <div class="mac-card-f">${pts[0].year}–${last.year} · ${pts.length} annual observations</div>
    </div>`;
  };
  return `<div class="news-sect">LONG-RUN SERIES <span class="faint">· annual · World Bank open data · context, not a trading signal</span></div>
    <div class="mac-grid">${d.series.map(card).join("")}</div>`;
}

/* ---------- LAB: written-down models, scored so they can fail ----------
   Ported from the approved Lab prototype. The board is ranked by the deflated
   Sharpe at today's trial count and carries no curves; the selected run's
   curves load on their own. The string builders sit between the lift markers
   so tests/lab_render_test.js renders the shipped code against a real board. */

const LAB_LIFT_START = true;

const LAB_TIMING_TIP = "Tests the model's timing against random placement of the same positions. "
  + "It cannot see how many models were tried; the DSR and best-of-N do.";
const LAB_DSR_TIP = "Deflated Sharpe at today's trial count: how sure we can be the test Sharpe "
  + "beats the best of that many tries on noise. Needs > 0.95.";
const LAB_BEST_TIP = "Places every model's positions at random, all at once, and asks how often the best of them "
  + "on noise does as well as the best real one. This test sees the whole search.";
const LAB_SPREAD_TIP = "Spread of the Lab models' test Sharpes, measured here, beside the spread "
  + "the deflation used (the ledger never lets it fall below 1.00).";
const LAB_GAUGE_TIP = "QuantConnect research-guide bands: green likely fine, amber possibly "
  + "overfit, red probably overfit.";
const LAB_P = `TIMING <span class="lc">p</span>`;
const LAB_STALE = "STALE — code changed since this run; RUN to score it";

const labName = (id) => String(id || "").replace(/^\d+_/, "").replace(/_/g, " ");
const labNum = (v) => v !== null && v !== undefined && !isNaN(v);
const labF2 = (v) => (labNum(v) ? Number(v).toFixed(2) : "—");
const labP = (v) => (labNum(v) ? Number(v).toFixed(3) : "—");
const labPct = (v) => (labNum(v) ? fmt.pct(v, 1) : "—");

function labStale(m, r) {
  return !!(m && r && m.code_sha256 && r.code_sha256 && m.code_sha256 !== r.code_sha256);
}

const labStaleIn = (models, r) => labStale((models || []).find((m) => m.name === r.model), r);
const labLive = (rows, models) => rows.filter((r) => r.passes && !labStaleIn(models, r));

function labRow(board, model, sym) {
  return ((board && board.rows) || []).find((r) => r.model === model && r.symbol === sym) || null;
}

function labSynthetic(resp) {
  const rows = ((resp && resp.board) || {}).rows || [];
  return !!(resp && resp.synthetic) || rows.some((r) => r.data && r.data.synthetic);
}

function labModelsHtml(models, board, sel, drafts = {}, syms = null) {
  if (!models.length) return `<div class="empty">No models yet.</div>`;
  const cols = (syms || [sel.sym]).filter(Boolean);
  return models.map((m) => {
    const rs = cols.map((s) => labRow(board, m.name, s));
    const ran = rs.some(Boolean), stale = rs.some((r) => labStale(m, r));
    const pass = rs.some((r) => r && r.passes && !labStale(m, r));
    const edited = m.draft || Object.hasOwn(drafts, m.name);
    const mb = (/^\s*#\s*bars\s*:\s*(\d+m)\b/im.exec(edited && Object.hasOwn(drafts, m.name) ? drafts[m.name] : m.code || "") || [])[1];
    return `<div class="mrow ${m.name === sel.model ? "on" : ""}" data-m="${esc(m.name)}">
      <span class="st ${stale ? "stale" : pass ? "pass" : ran ? "fail" : ""}"${stale ? ` title="${LAB_STALE}"` : ""}></span>
      <span class="nm" title="models/${esc(m.name)}.shn${mb ? ` · minute-bar model: runs in LAB --bars ${esc(mb)}, not here` : ""}">${esc(labName(m.name))}${edited ? " *" : ""}${mb ? ` <small class="faint">${esc(mb.toUpperCase())}</small>` : ""}</span>
      ${rs.map((r, i) => `<span class="sr${m.name === sel.model && cols[i] === sel.sym ? " cur" : ""}" title="${esc(cols[i])} test Sharpe">${labF2(r && r.test_sharpe)}</span>`).join("")}</div>`;
  }).join("");
}

function labGauge(label, g) {
  if (!g || !g.bands) return "";
  const [lo, hi] = g.bands, max = hi * 1.5;
  const w = (x) => Math.min(Math.max(Number(x) || 0, 0) / max, 1) * 100;
  const v = Number.isInteger(g.value) ? g.value : labNum(g.value) ? Number(g.value).toFixed(1) : "—";
  return `<div class="gz" title="${LAB_GAUGE_TIP} ${label}: ${lo} / ${hi}">
    <span class="gz-k">${label}</span><b>${v}</b><span class="gz-l ${esc(g.band)}">${esc(g.label)}</span>
    <div class="gz-t"><s class="green" style="width:${w(lo).toFixed(1)}%"></s><s class="amber" style="width:${(w(hi) - w(lo)).toFixed(1)}%"></s><s class="red"></s><i style="left:${w(g.value).toFixed(1)}%"></i></div></div>`;
}

function labLedgerHtml(board, sel, models = [], rob = null, cols = null) {
  const pick = (cols || [sel.sym]).filter(Boolean);
  const rows = ((board && board.rows) || []).filter((r) => pick.includes(r.symbol)), syms = (board && board.symbols) || {};
  const g = (board && board.gauges) || {}, gm = (g.models || {})[sel.model] || {};
  const pass = labLive(rows, models).length;
  const dsrs = rows.map((r) => r.dsr).filter(labNum);
  const best = dsrs.length ? Math.max(...dsrs) : null;
  const head = rows.length
    ? `<div class="big">${pass} / ${rows.length}</div>runs pass the gate<br>
      Every run on this data counts, kept or not. More tries raise the bar.
      <div class="bar"><s style="width:${best === null ? 0 : (Math.min(Math.max(best, 0), 1) * 100).toFixed(1)}%"></s><i style="left:95%"></i></div>
      best DSR <b>${labF2(best)}</b> of <b>0.95</b> needed<br>plus <span title="${LAB_TIMING_TIP}">timing p</span> under <b>0.05</b>`
    : `<div class="big">0 / 0</div>No runs on ${pick.map(esc).join(" or ")} yet. RUN scores the model on the symbol and its cross-check, RUN ALL every model on the pinned list; every run is counted.`;
  const per = pick.filter((s) => syms[s]).map((s) => {
    const x = syms[s], t = x.trials || {}, b = x.best_of_n;
    return `<div class="lg-s"><div class="lg-h"><span>${esc(s)}</span>
        <span title="${esc(t.source)}"><b>${labNum(t.n) ? t.n : "—"}</b> trials (N_eff ≈ ${labF2(x.n_eff)})${
          t.set_by === "runs" ? ` · RUNS FILE` : t.set_by === "ledger" ? " · LEDGER" : ""}</span></div>
      <div class="lg-r" title="${LAB_SPREAD_TIP}"><span>SR SPREAD</span><span><b>${labF2(x.measured_spread)}</b> meas · ${labF2(x.spread_used)} used</span></div>
      <div class="lg-r" title="${LAB_BEST_TIP}"><span>BEST OF N vs NOISE</span><span>${b
        ? `p <b>${labP(b.p_value)}</b>` : "—"}</span></div>${b ? "" : x.best_of_n_note
        ? `<div class="lg-n">${esc(x.best_of_n_note)}</div>` : ""}</div>`;
  }).join("");
  const gz = g.backtests ? `<div class="lg-g"><div class="lg-h"><span>OVERFIT GAUGES</span><span>${esc(labName(sel.model)).toUpperCase()}</span></div>
    ${labGauge("BACKTESTS", g.backtests)}${labGauge("PARAMS", gm.params)}${labGauge("HOURS", gm.hours)}</div>` : "";
  return head + (rows.length ? labRbLedgerHtml(rob, board) : "") + per + gz;
}

function labKvHtml(r, stale = false) {
  if (!r) return "";
  const k = (l, v, c = "", sub = "", tip = "") => `<div${tip ? ` title="${esc(tip)}"` : ""}><label>${l}</label><b class="${c}">${v}</b>${sub ? `<small>${sub}</small>` : ""}</div>`;
  const t = r.test || {}, hd = r.hold || {}, ci = r.sharpe_ci || [], tw = r.time_under_water || {};
  const tt = r.top_trades || {}, yr = String(r.split || "").slice(0, 4);
  const ciOk = labNum(ci[0]) && labNum(ci[1]);
  return (stale ? `<p class="stale">${LAB_STALE}. The numbers below score the previous code.</p>` : "")
    + k("TEST CAGR", labPct(t.cagr), t.cagr < 0 ? "down" : "", `hold ${labPct(hd.cagr)}`)
    + k("TEST SR", labF2(t.sharpe), "", `hold ${labF2(hd.sharpe)}`)
    + k("BUILD SR", labF2(r.build_sharpe), "", yr ? `before ${esc(yr)}` : "")
    + k("MAX DD", labPct(t.max_drawdown), "down", `hold ${labPct(hd.max_drawdown)}`)
    + k("IN MARKET", labNum(t.exposure) ? Math.round(t.exposure * 100) + "%" : "—", "", r.in_market_now ? "in now" : "flat now")
    + k("TRADES", labNum(t.num_trades) ? fmt.i(t.num_trades) : "—", "", labNum(t.win_rate) ? `win ${Math.round(t.win_rate * 100)}%` : "")
    + k(LAB_P, labP(r.p_timing), r.timing_significant ? "up" : "", "needs < 0.05", LAB_TIMING_TIP)
    + k("DSR", labF2(r.dsr), r.dsr > 0.95 ? "up" : "", `> 0.95 at N=${esc((r.trials || {}).n ?? "—")}`, LAB_DSR_TIP)
    + k("SHARPE 95% CI", ciOk ? `${labF2(ci[0])}…${labF2(ci[1])}` : "—", "", ciOk && ci[0] <= 0 ? "includes zero" : ciOk ? "excludes zero" : "too few days")
    + k("TIME UNDER WATER", labNum(tw.days) ? `${fmt.i(tw.days)} d` : "—", "",
        tw.start ? `${esc(tw.start.slice(0, 7))} → ${esc(String(tw.end || "").slice(0, 7))}` : labNum(tw.days) ? "never below a peak" : "")
    + k("TOP-5 SHARE", labNum(tt.share_top) ? Math.round(tt.share_top * 100) + "%" : "—", "",
        !labNum(tt.share_top) ? "no net gain to share" : tt.share_top > 1 ? "the other trades lose" : "from 5 best trades")
    + k("TURNOVER", labNum(r.turnover) ? `${Number(r.turnover).toFixed(1)}/yr` : "—", "", "position changes");
}

function labBreakeven(r) {
  if (!r || !Object.hasOwn(r, "breakeven_bps")) return "—";
  const be = r.breakeven_bps;
  if (!labNum(be)) return "loses even at zero cost";
  return be >= 200 ? "≥ 200 bps a side" : `${Number(be).toFixed(1)} bps a side`;
}

function labStressHtml(r) {
  const cs = (r && r.cost_stress) || [];
  if (!cs.length) return "";
  return `<table class="tbl"><thead><tr><th>COST STRESS</th>${cs.map((c) => `<th>×${esc(c.mult)}</th>`).join("")}</tr></thead><tbody>
    <tr><td class="txt">BPS A SIDE</td>${cs.map((c) => `<td>${labNum(c.bps_side) ? fmt.i(c.bps_side) : "—"}</td>`).join("")}</tr>
    <tr><td class="txt">CAGR</td>${cs.map((c) => `<td class="${c.cagr < 0 ? "neg" : ""}">${labPct(c.cagr)}</td>`).join("")}</tr>
    <tr><td class="txt">SR</td>${cs.map((c) => `<td class="${c.sharpe < 0 ? "neg" : ""}">${labF2(c.sharpe)}</td>`).join("")}</tr>
    <tr><td class="txt">BREAK-EVEN</td><td class="txt be" colspan="${cs.length}">${labBreakeven(r)}</td></tr></tbody></table>`;
}

function labYearsHtml(r) {
  const ys = (r && r.per_year) || [];
  if (!ys.length) return "";
  return `<table class="tbl"><thead><tr><th>TEST YEAR</th>${ys.map((y) => `<th>${esc(y.year)}</th>`).join("")}</tr></thead><tbody>
    <tr><td class="txt">MODEL</td>${ys.map((y) => `<td class="${y.model < 0 ? "neg" : labNum(y.model) && labNum(y.hold) && y.model > y.hold ? "beat" : ""}">${labPct(y.model)}</td>`).join("")}</tr>
    <tr><td class="txt">HOLD</td>${ys.map((y) => `<td>${labPct(y.hold)}</td>`).join("")}</tr></tbody></table>`;
}

function labPipeHtml(r, stale = false) {
  const st = (h, s, c, p) => `<div class="stage"><h4>${h}</h4><div class="s ${c}">${s}</div><p>${p}</p></div>`;
  if (r && stale) {
    return st("1 BACKTEST", "STALE", "stale", LAB_STALE)
      + st("2 GATE", "NOT RUN", "lock", "the last run scored the previous code")
      + st("3 PAPER", "LOCKED", "lock", "opens after the gate · signals logged daily, no broker")
      + st("4 LIVE", "LOCKED", "lock", "opens after 60 paper days · risk limits · kill switch · you confirm each order");
  }
  return (r ? st("1 BACKTEST", "DONE", "ok", `${labNum((r.test || {}).num_trades) ? fmt.i(r.test.num_trades) : "—"} test trades, costs in`)
            : st("1 BACKTEST", "NOT RUN", "lock", "RUN builds it before the split and tests it after"))
    + st("2 GATE", !r ? "—" : r.passes ? "PASS" : "FAIL", !r ? "lock" : r.passes ? "ok" : "no",
         r ? `<span title="${LAB_TIMING_TIP}">timing p</span> ${labP(r.p_timing)} · DSR ${labF2(r.dsr)}` : "timing p under 0.05 and DSR over 0.95")
    + st("3 PAPER", "LOCKED", "lock", "opens after the gate · signals logged daily, no broker")
    + st("4 LIVE", "LOCKED", "lock", "opens after 60 paper days · risk limits · kill switch · you confirm each order");
}

function labWhyHtml(r, sym, synthetic, stale = false) {
  if (!r) return `<b>Not run on ${esc(sym)}.</b> RUN builds it before the split and scores it after; the run is counted either way.`;
  const pre = synthetic ? `<b class="down">Synthetic prices.</b> Random-walk data: none of this says anything about ${esc(sym)}. ` : "";
  if (stale) {
    return pre + `<b class="stale">${LAB_STALE}.</b> The saved code has not been scored on ${esc(sym)}; `
      + `what shows here belongs to the previous version.`;
  }
  if (r.passes) {
    return pre + (synthetic ? `<b>Passed on noise.</b> That proves nothing; run it on real history.`
                            : `<b>Passed.</b> It can start paper trading tomorrow.`);
  }
  const n = (r.trials || {}).n;
  return pre + `<b>Not tradable yet.</b> Test Sharpe ${labF2(r.test_sharpe)} vs ${labF2(r.hold_sharpe)} for holding ${esc(sym)}; `
    + (!labNum(r.p_timing) || r.p_timing >= 0.05
      ? `the timing test can't tell its timing from random (p ${labP(r.p_timing)}).`
      : `deflated for ${esc(n)} trials it falls short (DSR ${labF2(r.dsr)}).`)
    + ` Worst fall ${labPct((r.test || {}).max_drawdown)}, holding ${labPct((r.hold || {}).max_drawdown)}.`;
}

function labDataChip(sym, inst, audit, row) {
  const d = (row && row.data) || {}, first = (audit && audit.first) || d.first, last = (audit && audit.last) || d.last;
  const n = (audit && audit.n_rows) || d.days;
  const head = `${esc(sym || "—")}${inst ? ` · ${labBadge(inst)}` : ""}`;
  return first ? `${head} · ${esc(String(first).slice(0, 4))}→${esc(last)} · ${fmt.i(n)} DAYS` : head;
}

function labStatusText(board, synthetic, models = []) {
  const rows = (board && board.rows) || [];
  const n = (((board || {}).gauges || {}).backtests || {}).value;
  return `${synthetic ? "LAB · SYNTHETIC PRICES" : "LAB · LOCAL DAILY STORE"} · ${labNum(n) ? fmt.i(n) : 0} RUNS COUNTED · ${labLive(rows, models).length} PASS`;
}

/* ---- stage 3: instruments, markets, tradable, regimes, audit, command verbs ---- */
const LAB_GLYPH = { INR: "₹", USD: "$", EUR: "€", GBP: "£", JPY: "¥" };
const labOne = (c) => (LAB_GLYPH[c] ? `${LAB_GLYPH[c]}1` : c ? `1 ${esc(c)}` : "1");
const labCcyTag = (c) => (LAB_GLYPH[c] || (c ? esc(c) : ""));
const LAB_KIND = { equity: "STOCK", etf: "ETF", index: "INDEX", future: "FUTURE", crypto: "CRYPTO", fx: "FX" };

function labBadge(inst) {
  if (!inst) return "—";
  const ccy = esc(inst.currency || "—"), mk = esc(inst.market || "—");
  if (inst.periods_per_year && inst.periods_per_year !== 252) return `${mk} · ${inst.periods_per_year}d · ${ccy}`;
  return `${mk} · ${esc(LAB_KIND[inst.kind] || String(inst.kind || "—").toUpperCase())} · ${ccy}`;
}

function labResolved(inst, typed) {
  const note = String((inst && inst.resolved) || "");
  if (!note) return { text: "", kind: "" };
  const fall = note.match(/^[^:]+: (.+?) (?:does|do) not list it/);
  if (fall) return { text: `${esc(typed || inst.code)} → ${esc(inst.id)} (not listed on ${esc(fall[1].replace(/, /g, ", "))})`, kind: "warn", note };
  if (/no market lists|could not check/i.test(note)) return { text: esc(note), kind: "bad", note };
  return { text: "", kind: "", note };
}

function labPinsHtml(pins, cur, labels = {}) {
  return (pins || []).map((id) => {
    const t = labels[id] || id;
    return `<span class="chip${id === cur ? " on" : ""}" data-s="${esc(id)}" title="${esc(id)}">${esc(t)}<span class="x" data-x="${esc(id)}" title="Unpin">×</span></span>`;
  }).join("") + `<span class="chip add" id="lab-pin-add" title="Pin a symbol (RUN ALL runs the pinned list)">+</span>`;
}

function labCostShort(c) {
  if (!c) return "COSTS NOT NAMED";
  if (c.preset === "flat") return "FLAT 5 + 5 BPS A SIDE";
  const [head, tail] = String(c.name || c.preset || "").split(": ");
  return (/^stated$/i.test(head) && tail ? `stated ${tail.split(" (")[0]}` : head).toUpperCase();
}

function labAuditChip(a) {
  if (!a) return `<b>DATA</b> —`;
  if (a.error) return `<b>DATA</b><span class="no">✗</span> not read`;
  const is = a.issues || {}, gaps = is["missing sessions"] || 0, sp = is.spikes || 0;
  const bad = (is["broken bars"] || 0) + (is["rows off the calendar"] || 0) + (is["duplicate dates"] || 0);
  return `<b>DATA</b><span class="${bad ? "no" : "ok"}">${bad ? "!" : "✓"}</span> ${labNum(a.n_rows) ? fmt.i(a.n_rows) : "—"} days · ${gaps} gap${gaps === 1 ? "" : "s"} · <span class="${sp ? "warn" : ""}">${sp} spike${sp === 1 ? "" : "s"}</span>${a.synthetic ? ` · <span class="no">SYNTHETIC</span>` : ""}`;
}

function labAuditHtml(a, inst, sym) {
  const r = (k, v, sub = "") => `<tr><td class="txt">${k}</td><td class="v">${v}${sub ? `<small>${sub}</small>` : ""}</td></tr>`;
  const head = `<div class="panel-head"><span class="panel-title">DATA AUDIT · ${esc(sym)}</span><span class="panel-meta">${labBadge(inst)}</span></div>`;
  if (!a || a.error) {
    return `${head}<table class="tbl"><tbody>${r("STATUS", `<span class="down">${a ? "not read" : "reading…"}</span>`, a ? esc(a.error) : "")}</tbody></table>`;
  }
  const src = a.source || {}, g = a.gaps || {}, oc = a.off_calendar_rows || {}, sp = a.spikes || {};
  const bo = a.broken_ohlc || {}, sl = a.stale || {}, sm = a.seams || {}, cal = a.calendar || {};
  const n = (v) => (labNum(v) ? fmt.i(v) : "—");
  const srcs = Object.entries(src.sources || {}).map(([k, v]) => `${esc(k)} ${n(v)}`).join(" · ") || "—";
  const gl = (g.list || []).slice(0, 4).map((x) => `${esc(x.from)}${x.to && x.to !== x.from ? `→${esc(x.to)}` : ""} (${n(x.sessions)})`).join(" · ");
  const before = g.weekdays_before_calendar ? `<br>${n(g.weekdays_before_calendar.count)} weekdays before ${esc(g.from || "the calendar")} not judged` : "";
  const ocl = (oc.list || []).slice(0, 5).map((x) => esc(x.date || x.from || x)).join(" · ");
  const spl = (sp.list || []).slice(0, 5).map((x) => `${esc(x.date)} ×${labNum(x.times) ? Number(x.times).toFixed(2) : "—"}${x.reverts_next_day ? " · reverts next day" : ""}`).join("<br>");
  const body = r("SERIES", `<b>${n(a.n_rows)}</b> rows · ${esc(a.first)} → ${esc(a.last)}`, esc(a.data || ""))
    + r("SOURCE", srcs, `fetched ${esc(String(src.fetched_last || "—").slice(0, 16).replace("T", " "))} · ${n(src.captures)} capture${src.captures === 1 ? "" : "s"}`)
    + r("CALENDAR", g.judged ? `judged ${esc(g.from)} → ${esc(g.to)}` : "not judged", g.judged ? esc((cal.method || "").split(". ")[0]) : esc(g.note || "no trading calendar for this market in the registry"))
    + r("GAPS", `<b>${n(g.missing ?? 0)}</b> missing session${g.missing === 1 ? "" : "s"}${labNum(g.runs) ? ` in ${n(g.runs)} run${g.runs === 1 ? "" : "s"}` : ""}`, `${gl}${before}`)
    + r("OFF CALENDAR", `<b>${n(oc.count ?? 0)}</b> row${oc.count === 1 ? "" : "s"} on closed days`, `${ocl}${(oc.special_sessions || []).length ? `${ocl ? "<br>" : ""}${oc.special_sessions.length} Muhurat or special sessions kept apart` : ""}`)
    + r("SPIKES", `<b>${n(sp.count ?? 0)}</b>`, `${esc(sp.rule || "")}${spl ? `<br>${spl}` : ""}`)
    + r("BROKEN OHLC", `<b class="${bo.count ? "down" : "up"}">${n(bo.count ?? 0)}</b>`, "a missing price, a price at or below zero, high below low, open or close outside high-low")
    + r("STALE", `<b>${n(sl.runs ?? 0)}</b> run${sl.runs === 1 ? "" : "s"}`, esc(sl.rule || ""))
    + r("SEAMS", `<b>${n(sm.count ?? 0)}</b>`, esc(sm.note || ""))
    + r("DUPLICATES", `<b>${n((a.duplicate_dates || []).length)}</b>`, "dates stored twice")
    + r("VERDICT", esc(a.verdict || "—"));
  const ft = a.synthetic ? `<b class="down">SYNTHETIC PRICES</b> ${esc(a.data_note || "")}`
    : `<b>NEVER EDITED</b> The audit reads the store as kept, every capture included; it reports and does not drop rows.`;
  return `${head}<table class="tbl"><tbody>${body}</tbody></table><div class="ft">${ft}</div>`;
}

function labBoardRow(r, sel, models) {
  const t = r.test_sharpe, h = r.hold_sharpe, at = r.trials_at_run || {}, now = r.trials || {};
  const stale = labStaleIn(models, r);
  const gate = stale ? `<td class="g stale" title="${LAB_STALE}">STALE</td>`
    : `<td class="g ${r.passes ? "pass" : "fail"}">${r.passes ? "PASS" : "—"}</td>`;
  return `<tr class="${r.model === sel.model && r.symbol === sel.sym ? "on" : ""}${stale ? " stale" : ""}" data-m="${esc(r.model)}" data-s="${esc(r.symbol)}"${stale ? ` title="${LAB_STALE}"` : ""}>
      <td class="txt">${esc(labName(r.model))}</td><td class="txt sym" title="${esc(r.instrument || r.symbol)}${r.currency ? ` · ${esc(r.currency)}` : ""}${r.costs ? ` · ${esc(r.costs.name)}` : ""}">${esc(r.symbol)}</td>
      <td class="${r.dsr > 0.95 ? "beat" : ""}" title="DSR at today's N=${esc(now.n)} on ${esc(r.symbol)}; at the run it was ${labF2(r.dsr_at_run)} with N=${esc(at.n ?? "—")}">${labF2(r.dsr)}</td>
      <td class="${t < 0 ? "neg" : labNum(t) && labNum(h) && t > h ? "beat" : ""}">${labF2(t)}</td>
      <td>${labF2(r.build_sharpe)}</td><td>${labF2(h)}</td>
      <td class="${r.timing_significant ? "beat" : ""}" title="${LAB_TIMING_TIP}">${labP(r.p_timing)}</td>
      ${gate}</tr>`;
}

function labBoardRows(board, sel, f = {}) {
  const all = (board && board.rows) || [], filter = f.filter || "this", pins = f.pins || [];
  const me = (r) => (f.id ? r.instrument === f.id : r.symbol === sel.sym);
  return filter === "this" ? all.filter(me)
    : filter === "pinned" ? all.filter((r) => pins.includes(r.instrument) || pins.includes(r.symbol)) : all;
}

function labBoardHtml(board, sel, models = [], f = {}) {
  const all = (board && board.rows) || [], filter = f.filter || "this", pins = f.pins || [];
  if (!all.length) return `<tr><td class="txt faint" colspan="8">No runs yet. RUN ALL fills the board.</td></tr>`;
  const rows = labBoardRows(board, sel, f);
  if (!rows.length) {
    return `<tr><td class="txt faint" colspan="8">${f.refused && filter === "this" ? `No runs: the Lab refused ${esc(sel.sym)} before anything ran.`
      : filter === "pinned" ? "No runs on the pinned symbols yet. RUN ALL runs every model on them."
      : `No runs on ${esc(sel.sym || "this symbol")} yet. RUN scores the selected model here and on its cross-check.`}</td></tr>`;
  }
  const syms = [...new Set(rows.map((r) => r.symbol))];
  if (syms.length === 1) return rows.map((r) => labBoardRow(r, sel, models)).join("");
  const pinAt = (s) => { const r = rows.find((x) => x.symbol === s); const i = pins.indexOf(r && r.instrument); return i < 0 ? pins.indexOf(s) : i; };
  const order = syms.sort((a, b) => (b === sel.sym) - (a === sel.sym)
    || ((pinAt(a) < 0) - (pinAt(b) < 0)) || (pinAt(a) - pinAt(b)) || a.localeCompare(b));
  const info = (board && board.symbols) || {};
  return order.map((s) => {
    const mine = rows.filter((r) => r.symbol === s), x = info[s] || {}, n = (x.trials || {}).n, c = (mine[0] || {}).currency;
    return `<tr class="grp" data-g="${esc(s)}"><td class="txt" colspan="8"><b>${esc(s)}</b>${c ? ` · ${esc(c)}` : ""} · ${mine.length} model${mine.length === 1 ? "" : "s"} · N=${labNum(n) ? n : "—"}<span> · ranked by its own DSR</span></td></tr>`
      + mine.map((r) => labBoardRow(r, sel, models)).join("");
  }).join("");
}

function labKvCaption(r, inst, view, preset) {
  const sym = esc((inst && inst.label) || (r && r.symbol) || "");
  const idx = !!inst && inst.kind === "index", series = idx ? "INDEX" : "SERIES";
  const ppy = (r && r.periods_per_year) || (inst && inst.periods_per_year) || 252;
  const charged = r && r.costs && r.costs.preset && preset && r.costs.preset !== preset
    ? ` · <span class="warn">SHOWN RUN CHARGED ${esc(r.costs.preset.toUpperCase())}</span>` : "";
  if (view === "tradable") {
    const t = (r && r.tradable) || {};
    if (!r) return `<b>NOT RUN</b>`;
    if (t.same_as_series) return `<b>${sym} IS WHAT ONE TRADES</b> · THE ${series} RESULT IS THE TRADABLE RESULT`;
    if (!t.available) return `<b>NO TRADABLE SERIES</b> · THE GATE STAYS ON THE ${series} RESULT`;
    return `<b>${esc(t.label)}</b> · ${esc(labCostShort({ name: t.costs }))} · THE GATE STAYS ON THE ${series} RESULT UNTIL YOU DECIDE OTHERWISE`;
  }
  return `<b>${sym} ${idx ? "INDEX" : "AS STORED"}</b> · THE GATE IS JUDGED ON THIS · SR ×√${ppy} · ${r ? esc(labCostShort(r.costs)) : "—"}${charged}`;
}

function labBasisNote(t, inst) {
  const sym = esc((inst && inst.label) || "the index");
  if (/^(NFO|BFO):/.test(t.instrument || "")) {
    return `Return basis differs: a future earns no interest on the cash not tied up in margin, so it trails ${sym} by about the carry (interest less dividends), and each of its ${labNum(t.rolls) ? t.rolls : ""} rolls pays a sale and a purchase.`;
  }
  if (inst && inst.market === "US" && inst.kind === "index") {
    return `Return basis differs: ${esc(t.label)}'s closes include dividends and ${sym} is price-only, so the ETF runs ahead of the index.`;
  }
  return `Return basis may differ from ${sym}: compare the hold columns before reading the model's.`;
}

function labTradableHtml(r, inst) {
  if (!r) return "";
  const t = r.tradable, sym = esc(r.symbol || (inst && inst.label) || "");
  const series = inst && inst.kind === "index" ? "index" : "series";
  const box = (tag, what, lines) => `<div class="notyet"><span class="tag">${tag}</span><span class="what">${what}</span>${lines.map((l) => `<span>${l}</span>`).join("")}</div>`;
  if (!t) return box("NOT IN THIS RUN", `${sym}: this run predates the tradable block`, ["RUN again to score the model on what one would trade beside it."]);
  if (t.same_as_series) return box("SAME SERIES", `${sym} is itself what one trades`, [`The ${series} strip is the tradable result: no basis, no roll.`]);
  if (!t.available) return box("NOT AVAILABLE", esc(t.note || "no tradable series"), [`The gate stays on the ${series} result.`]);
  const k = (l, v, c = "", sub = "", tip = "") => `<div${tip ? ` title="${esc(tip)}"` : ""}><label>${l}</label><b class="${c}">${v}</b>${sub ? `<small>${sub}</small>` : ""}</div>`;
  const ts = t.test || {}, th = t.hold || {}, it = t.index_test || {}, ih = t.index_hold || {};
  const synth = r.data && r.data.synthetic;
  return `<p class="trn">${synth ? `<b class="down">Synthetic index prices.</b> ` : ""}${labBasisNote(t, inst)} The gate stays on the ${series} result.</p>`
    + k("TEST CAGR", labPct(ts.cagr), ts.cagr < 0 ? "down" : "", `${series} ${labPct(it.cagr)}`)
    + k("TEST SR", labF2(ts.sharpe), "", `${series} ${labF2(it.sharpe)}`)
    + k("MAX DD", labPct(ts.max_drawdown), "down", `${series} ${labPct(it.max_drawdown)}`)
    + k("HOLD CAGR", labPct(th.cagr), "", `${series} hold ${labPct(ih.cagr)}`)
    + k("HOLD SR", labF2(th.sharpe), "", `${series} hold ${labF2(ih.sharpe)}`)
    + k("IN MARKET", labNum(ts.exposure) ? Math.round(ts.exposure * 100) + "%" : "—", "", `${series} ${labNum(it.exposure) ? Math.round(it.exposure * 100) + "%" : "—"}`)
    + k("TRADES", labNum(ts.num_trades) ? fmt.i(ts.num_trades) : "—", "", "test period")
    + k("ROLLS", labNum(t.rolls) ? fmt.i(t.rolls) : "—", "", t.roll_rule ? "charged as trades" : "none: an ETF", t.roll_rule || "")
    + k("TEST DAYS", labNum(t.days) ? fmt.i(t.days) : "—", "", `${esc(t.first)} → ${esc(t.last)}`)
    + k("INSTRUMENT", esc(t.label), "", esc(String(t.source || "").split(":")[0]), t.source || "")
    + k("COST TABLE", esc(labCostShort({ name: t.costs, preset: (r.costs || {}).preset })), "", "its own dated table", typeof t.costs === "string" ? t.costs : "")
    + k("GATE", series.toUpperCase(), "", "stays there until you decide otherwise", t.gate || "");
}

function labRegimeShort(x) {
  const t = String((x.opens_with || [])[0] || ""), y = String(x.from || "").slice(0, 4);
  if (/start of the test/i.test(t)) return "TEST START";
  if (/^STT/i.test(t)) return `STT ${y}`;
  if (/weekly index/i.test(t)) return "WEEKLY CUT";
  if (/upfront|calendar-spread/i.test(t)) return "UPFRONT";
  if (/Tuesday/i.test(t)) return "TUE EXPIRY";
  if (/closing auction/i.test(t)) return "CLOSE AUCTION";
  if (/Section 31/i.test(t)) return `SEC FEE ${y}`;
  if (/T\+1/i.test(t)) return "T+1";
  if (/margin/i.test(t)) return "MARGIN";
  return t.split(/\s+/).slice(0, 2).join(" ").toUpperCase() || "SPAN";
}

function labRegimesHtml(rg, r, inst) {
  if (!r) return `<div class="ft">Not run on this symbol yet.</div>`;
  const X = (rg && rg.rows) || [];
  if (!X.length) return `<div class="ft">${rg && rg.note ? esc(rg.note) : "This run predates the regime table; RUN again to split its test period at the market's dated rules."}</div>`;
  const flat = (x) => x.return === 0 && (x.sharpe === 0 || x.sharpe === null);
  const cell = (x, v, cls) => `<td class="${cls}${x.tiny ? " tiny" : ""}" title="${esc(x.from)} → ${esc(x.to)} · ${esc(x.days)} days${x.tiny ? " · under a quarter, so noisy" : ""}">${v}</td>`;
  const ppy = r.periods_per_year || (inst && inst.periods_per_year) || 252, idx = inst && inst.kind === "index";
  return `<table class="tbl"><thead><tr><th>REGIME</th>${X.map((x) => `<th title="${esc((x.opens_with || []).join("; "))}${(x.rule_rows || []).length ? ` · rules ${esc(x.rule_rows.join(", "))}` : ""} · from ${esc(x.from)}">${esc(labRegimeShort(x))}</th>`).join("")}</tr></thead><tbody>
    <tr><td class="txt">FROM</td>${X.map((x) => cell(x, esc(String(x.from || "").slice(0, 7)), "dt")).join("")}</tr>
    <tr><td class="txt">DAYS</td>${X.map((x) => cell(x, `${labNum(x.days) ? fmt.i(x.days) : "—"}${x.tiny ? "·" : ""}`, "dt")).join("")}</tr>
    <tr><td class="txt">MODEL SR</td>${X.map((x) => cell(x, flat(x) ? "flat" : labF2(x.sharpe), flat(x) ? "flat" : x.sharpe < 0 ? "neg" : labNum(x.sharpe) && labNum(x.hold_sharpe) && x.sharpe > x.hold_sharpe ? "beat" : "")).join("")}</tr>
    <tr><td class="txt">MODEL RET</td>${X.map((x) => cell(x, flat(x) ? "0%" : labPct(x.return), flat(x) ? "flat" : x.return < 0 ? "neg" : "")).join("")}</tr>
    <tr><td class="txt">HOLD SR</td>${X.map((x) => cell(x, labF2(x.hold_sharpe), x.hold_sharpe < 0 ? "neg" : "")).join("")}</tr>
    <tr><td class="txt">HOLD RET</td>${X.map((x) => cell(x, labPct(x.hold_return), x.hold_return < 0 ? "neg" : "")).join("")}</tr></tbody></table>
    <div class="ft">${rg.note ? `${esc(rg.note)}. ` : ""}Sharpe ×√${esc(ppy)} over each span of the run's own daily test returns; spans under ${esc(rg.tiny_days || 63)} sessions are marked · and dimmed, so read the days.${idx ? " On the index these dates change nothing mechanically: they move the tradable side's costs and expiries." : ""}</div>`;
}

const LAB_NAMED = [
  [/\bBANK\s?NIFTY\b|\^NSEBANK\b/i, "NSE:BANKNIFTY", "BANKNIFTY"],
  [/\bFIN\s?NIFTY\b/i, "NSE:FINNIFTY", "FINNIFTY"],
  [/\bNIFTY(?:\s?50)?\b|\^NSEI\b/i, "NSE:NIFTY", "NIFTY"],
  [/\bSENSEX\b|\^BSESN\b/i, "BSE:SENSEX", "SENSEX"],
  [/S&P\s?500|\bS&P\b|\bSPX\b|\^GSPC\b/i, "US:^GSPC", "the S&P 500"],
  [/\bNASDAQ\b|\^IXIC\b|\^NDX\b/i, "US:^IXIC", "the Nasdaq"],
  [/\bDow\b|\^DJI\b/, "US:^DJI", "the Dow"],
  [/\bbitcoin\b|\bBTC\b/i, "CRYPTO:BTC-USD", "bitcoin"],
  [/\bether(?:eum)?\b|\bETH\b/i, "CRYPTO:ETH-USD", "ether"],
  [/\bgold\b/i, "FUT:GC", "gold"],
];
const LAB_REGION_WORDS = [[/\bIndian?\b/i, "IN", "India"], [/\bUS\b|\bU\.S\.|\bAmerican?\b|\bWall Street\b/, "US", "the US"],
  [/\bcrypto\b/i, "CRYPTO", "crypto"]];
const labRegion = (m) => (["NSE", "BSE", "NFO", "BFO"].includes(m) ? "IN" : m);

function labHypLint(hyp, inst) {
  if (!hyp || !inst) return [];
  let t = String(hyp);
  const named = [];
  for (const [re, id, say] of LAB_NAMED) {
    if (!re.test(t)) continue;
    named.push([id, say]);
    t = t.replace(new RegExp(re.source, re.flags.includes("g") ? re.flags : re.flags + "g"), " ");
  }
  const others = named.filter(([id]) => id !== inst.id);
  if (others.length) {
    return [`the hypothesis names ${others.map(([, s]) => s).join(" and ")}, but this runs on ${inst.label} (${inst.market}): a run on one symbol does not test a hypothesis written for another`];
  }
  if (named.length) return [];
  const here = labRegion(inst.market);
  const away = LAB_REGION_WORDS.filter(([re, reg]) => reg !== here && re.test(t));
  return away.length ? [`the hypothesis speaks of ${away.map(([, , s]) => s).join(" and ")}, but ${inst.label} trades on ${inst.market}`] : [];
}

function labModelMatch(models, tok) {
  const k = String(tok || "").toLowerCase();
  if (!k) return null;
  const ms = models || [];
  const hit = ms.find((m) => m.name === k) || ms.find((m) => m.name.replace(/^\d+_/, "") === k);
  return hit ? hit.name : null;
}

function labParseCmd(args, models = []) {
  const toks = (args || []).map((t) => String(t).trim()).filter(Boolean);
  const out = { symbol: null, model: null, cross: null };
  const vs = toks.findIndex((t) => /^vs$/i.test(t));
  if (vs >= 0 && toks[vs + 1]) out.cross = toks[vs + 1].toUpperCase();
  for (const t of (vs >= 0 ? toks.slice(0, vs) : toks).slice(0, 2)) {
    const m = labModelMatch(models, t);
    const modelish = m || (/_/.test(t) && !/[\^=:.]/.test(t) && /^[a-z0-9_]+$/i.test(t));
    if (modelish && !out.model) out.model = m || t.toLowerCase();
    else if (!out.symbol) out.symbol = t.toUpperCase();
    else if (!out.model) out.model = t.toLowerCase();
  }
  return out;
}

function labWBoardHtml(rows, model, n) {
  if (!rows.length) return `<div class="ph"><b>NOT RUN HERE</b><span>No Lab runs on this symbol yet. OPEN IN LAB and RUN scores a model on it.</span></div>`;
  return `<table class="tbl"><thead><tr><th>MODEL</th><th>DSR</th><th>TEST SR</th><th>HOLD SR</th><th>TIMING p</th><th>GATE</th></tr></thead><tbody>
    ${rows.map((r) => `<tr class="${r.model === model ? "on" : ""}" data-m="${esc(r.model)}"><td class="txt">${esc(labName(r.model))}</td>
      <td class="${r.dsr > 0.95 ? "beat" : ""}" title="DSR at N=${esc(n ?? "—")}">${labF2(r.dsr)}</td>
      <td class="${r.test_sharpe < 0 ? "neg" : labNum(r.test_sharpe) && labNum(r.hold_sharpe) && r.test_sharpe > r.hold_sharpe ? "beat" : ""}">${labF2(r.test_sharpe)}</td>
      <td>${labF2(r.hold_sharpe)}</td><td class="${r.timing_significant ? "beat" : ""}">${labP(r.p_timing)}</td>
      <td class="g ${r.passes ? "pass" : "fail"}">${r.passes ? "PASS" : "—"}</td></tr>`).join("")}</tbody></table>`;
}

function labWFunnelHtml(e) {
  const fs = (e && e.funnel) || [], stop = fs.findIndex((x) => x.status !== "pass");
  return fs.map((x, i) => {
    const mk = x.status === "pass" ? ["ok", "✓"] : x.status === "fail" ? ["no", "✗"] : ["na", "–"];
    return `<div class="fr ${i === stop ? "stop" : stop >= 0 && i > stop ? "after" : ""}" title="${esc(`${x.step}: ${x.detail}`)}"><span class="m ${mk[0]}">${mk[1]}</span><span class="s">${esc(x.step)}</span>${i === stop ? `<span class="tag">STOPS</span>` : `<span class="n">${x.status === "n/a" ? "N/A" : i + 1}</span>`}</div>`;
  }).join("");
}

/* ---------- LAB robustness: ported from the approved prototype (robust.html).
   Builders return strings; the canvases take a measured width and height so the
   render test can draw them at a fixed size. ---------- */

const LAB_RB = { up: [0x23, 0xd1, 0x8b], down: [0xff, 0x5c, 0x5c], mid: [0x1c, 0x1e, 0x22], amber: "#ffa62b", blue: "#5fa8dc" };
const LAB_RB_STALE = "STALE — code changed since this robustness run; ROBUST to score it";
const labPc = (v, d = 0) => (labNum(v) ? (v * 100).toFixed(d) + "%" : "—");
const labSet = (o) => Object.entries(o || {}).map(([k, v]) => `${k}=${v}`).join(", ");
const labRbStep = (e, key) => ((e && e.funnel) || []).find((f) => (key instanceof RegExp ? key.test(f.step) : f.step.includes(key))) || null;

const LAB_RB_TIPS = {
  map: (e) => `Scores every pair of settings${e && e.grid ? ` (${e.grid.cells} runs)` : ""} before and after the split. Catches a setting that only works as a lucky spike; it can't prove a smooth map isn't smooth noise.`,
  wf: () => "Re-picks the best settings on a past window, then trades only the next unseen window, over and over. Catches settings that stop working once chosen; it can't add an edge that isn't there.",
  mc: (e) => `Replays the same trades in ${e && e.trade_mc ? fmt.i(e.trade_mc.n_paths) : ""} random orders with ${e && e.trade_mc ? labPc(e.trade_mc.skip) : ""} of them missed. Shows how deep a fall these trades can give; it can't tell whether the edge is real.`,
  re: (e) => `Places ${e && e.random_entry ? e.random_entry.n_entries : "the same number of"} entries with the same holding times at random dates, ${e && e.random_entry ? fmt.i(e.random_entry.n) : ""} times. Catches timing no better than chance; it can't see how many models were tried.`,
  jt: (e) => `Nudges every setting by up to ${e && e.jitter ? labPc(e.jitter.pct) : "10%"}, ${e && e.jitter ? e.jitter.n : 50} times, and rescores the test period. Catches a model that only works at exact numbers; it can't save one that is wrong everywhere.`,
  pbo: (e) => `Cuts history into ${e && e.pbo ? e.pbo.s : 16} slices and, over every way of splitting them, asks how often the build winner lands in the bottom half out of sample. Catches overfit from picking the best cell; it only sees the settings on this map. The Lab's own rule, not a published threshold: pass below 0.30; 0.30 to 0.60 is a coin flip; above 0.60 likely overfit.`,
  cx: () => "Runs the same code, same settings, on the cross-check symbol (the market's peer unless you pick one). The funnel step asks only for a positive test Sharpe there; the gate beside it is that symbol's own DSR and timing test. Peers move together, so passing is weak evidence.",
  fn: () => "Ten checks in order. The first failure is where the model stops; an unmeasured check never counts as a pass.",
};

function labDiv(v, lim) {
  const t = Math.max(-1, Math.min(1, v / (lim || 1))), b = t >= 0 ? LAB_RB.up : LAB_RB.down, u = Math.pow(Math.abs(t), 0.85);
  return `rgb(${LAB_RB.mid.map((a, k) => Math.round(a + (b[k] - a) * u)).join(",")})`;
}

function labMk(f, stale = false) {
  if (!f) return `<span class="mk"></span>`;
  const [c, t] = f.status === "pass" ? ["ok", "✓ PASS"] : f.status === "fail" ? ["no", "✗ FAIL"] : ["na", "– N/A"];
  if (stale) return `<span class="mk stale" data-tip="${esc(`${LAB_RB_STALE}. The old code read ${t}: ${f.detail}`)}">STALE</span>`;
  return `<span class="mk ${c}" data-tip="${esc(f.detail)}">${t}</span>`;
}

const labNa = (f, fallback = "not measured") => `<div class="na"><b>N/A</b>${esc(f ? f.detail : fallback)}</div>`;

function labRbHist(vals, lo, hi, nb) {
  const c = new Array(nb).fill(0), w = (hi - lo) / nb || 1;
  vals.forEach((v) => { const k = Math.min(nb - 1, Math.max(0, Math.floor((v - lo) / w))); c[k]++; });
  return c;
}

function labNice(lo, hi, n = 4) {
  if (!(hi > lo)) return [lo];
  const raw = (hi - lo) / n, p = Math.pow(10, Math.floor(Math.log10(raw))), s = [1, 2, 2.5, 5, 10].find((m) => m * p >= raw) * p;
  const out = []; for (let v = Math.ceil(lo / s) * s; v <= hi + 1e-9; v += s) out.push(+v.toFixed(6)); return out;
}

/* ---- parameter map ---- */
function labMapLim(g) {
  return Math.max(...[...g.build_sharpe, ...g.test_sharpe].flat().filter(labNum).map(Math.abs), 0.01);
}

function labHeatSvg(W, H, M, which, g, lim) {
  const nx = g.xs.length, ny = g.ys.length, ml = 30, mr = 4, mt = 3, mb = 28;
  const cw = (W - ml - mr) / nx, ch = (H - mt - mb) / ny;
  const X = (i) => ml + i * cw, Y = (j) => mt + (ny - 1 - j) * ch;
  const dec = cw >= 27 ? 2 : cw >= 19 ? 1 : 0, txt = ch >= 11 && dec > 0;
  let s = "";
  for (let i = 0; i < nx; i++) for (let j = 0; j < ny; j++) {
    const v = M[i][j], ok = labNum(v);
    const tipT = `${g.x} ${g.xs[i]} · ${g.y} ${g.ys[j]}\nbuild SR ${labF2(g.build_sharpe[i][j])} · CAGR ${labPct(g.build_cagr[i][j])}\ntest SR ${labF2(g.test_sharpe[i][j])} · CAGR ${labPct(g.test_cagr[i][j])}`;
    s += `<rect class="c" x="${X(i) + 0.5}" y="${Y(j) + 0.5}" width="${Math.max(cw - 1, 0.5)}" height="${Math.max(ch - 1, 0.5)}" fill="${ok ? labDiv(v, lim) : "#24262a"}" data-tip="${esc(tipT)}"/>`;
    if (txt && ok) s += `<text x="${X(i) + cw / 2}" y="${Y(j) + ch / 2 + 3}" text-anchor="middle" style="fill:rgba(230,225,214,${Math.abs(v) / lim > 0.55 ? 0.92 : 0.62});font-size:${ch >= 14 ? 8.5 : 7.5}px;pointer-events:none">${v.toFixed(dec).replace(/^(-?)0\./, "$1.")}</text>`;
  }
  const xs = Math.max(1, Math.ceil(22 / cw)), ys = Math.max(1, Math.ceil(11 / ch));
  for (let i = 0; i < nx; i += xs) s += `<text x="${X(i) + cw / 2}" y="${H - mb + 11}" text-anchor="middle">${esc(g.xs[i])}</text>`;
  for (let j = 0; j < ny; j += ys) s += `<text x="${ml - 4}" y="${Y(j) + ch / 2 + 3}" text-anchor="end">${esc(g.ys[j])}</text>`;
  s += `<text x="${ml + (W - ml - mr) / 2}" y="${H - 3}" text-anchor="middle" style="fill:var(--blue);letter-spacing:.12em">${esc(g.x.toUpperCase())} →</text>`;
  s += `<text x="9" y="${mt + (H - mt - mb) / 2}" text-anchor="middle" transform="rotate(-90 9 ${mt + (H - mt - mb) / 2})" style="fill:var(--blue);letter-spacing:.12em">${esc(g.y.toUpperCase())} →</text>`;
  const pk = g.peak, df = g.default;
  s += `<rect x="${X(pk.i) - 0.5}" y="${Y(pk.j) - 0.5}" width="${cw + 1}" height="${ch + 1}" fill="none" stroke="${LAB_RB.blue}" stroke-width="1.6" ${which === "test" ? 'stroke-dasharray="3 2"' : ""} pointer-events="none"/>`;
  s += `<rect x="${X(df.i) + 2}" y="${Y(df.j) + 2}" width="${Math.max(cw - 4, 1)}" height="${Math.max(ch - 4, 1)}" fill="none" stroke="${LAB_RB.amber}" stroke-width="1.6" pointer-events="none"/>`;
  return `<svg width="${W}" height="${H}">${s}</svg>`;
}

function labMapPanel(e, dim = "2d", show3 = false, stale = false) {
  const g = e.grid, f = labRbStep(e, "isolated peak"), n = (e.settings || []).length;
  const seg = (on3) => `<span class="seg" id="lab-dim"><button data-d="2d" class="${dim === "2d" || !on3 ? "on" : ""}">2D</button><button data-d="3d" class="${dim === "3d" && on3 ? "on" : ""}"${on3 ? "" : " disabled"}>3D</button></span>`;
  const head = (scale, meta, metaTip, on3) => `<div class="panel-head">
      <span class="panel-title">PARAMETER MAP<span class="q" data-tip-k="map">?</span></span>
      <span class="ph-r">${labMk(f, stale)}${scale}<span class="panel-meta"${metaTip ? ` data-tip="${esc(metaTip)}"` : ""}>${meta}</span>${seg(on3)}</span></div>`;
  if (!g) {
    const note = String(e.map_note || "");
    return `<div class="panel rb-map" data-p="map">${head("", `${n} SETTING${n === 1 ? "" : "S"} · NOT MEASURED`, "", false)}
      <div class="pb"><div class="na" style="align-items:center;text-align:center"><b>NO MAP · ${n ? `${n} SETTING DECLARED, THE MAP NEEDS TWO` : "THE MODEL DECLARES NO SETTINGS"}</b><span>${esc(note.split(" ('")[0])}, for example</span>
        <code style="color:var(--amber);border:1px solid var(--stroke);padding:3px 8px;font:10.5px var(--mono)">${esc((note.match(/'([^']+)'/) || [, ""])[1])}</code>
        <span>Plateau, PBO${n ? "" : ", jitter"} and walk-forward need the map too, so they show N/A; an unmeasured check does not pass.</span></div></div></div>`;
  }
  const lim = labMapLim(g), pl = e.plateau || {}, pk = g.peak, df = g.default;
  const fl = (cls, lab, c, pv) => `<span class="k"><i class="${cls}"></i>${lab}</span><span class="sv" data-tip="build ${labF2(c.build_sharpe)} → test ${labF2(c.test_sharpe)}">${esc(labSet(c.settings))}</span><span class="t" data-tip="${esc(`${pv.verdict}\n${pv.neighbours} neighbours · median ${labF2(pv.median)} · ${labPc(pv.share_positive)} positive`)}">${esc(pv.verdict)}</span>`;
  const held = Object.keys(e.held || {}).length ? `<span class="k"><i></i>HELD</span><span class="sv">${esc(labSet(e.held))}</span><span class="t">${esc(e.map_note || "")}</span>` : "";
  const foot = `<div class="mapfoot">${pl.default ? fl("aw", "AS WRITTEN", df, pl.default) : ""}${pl.peak ? fl("pk", "BUILD PEAK", pk, pl.peak) : ""}${held}</div>`;
  const scale = `<span class="scale" data-tip="Same diverging scale on both maps, centred on Sharpe 0: red below, green above">${labF2(-lim)}<svg class="ramp" viewBox="0 0 120 6" preserveAspectRatio="none">${Array.from({ length: 40 }, (_, k) => `<rect x="${k * 3}" y="0" width="3.2" height="6" fill="${labDiv(-lim + (2 * lim * (k + 0.5)) / 40, lim)}"/>`).join("")}</svg>+${labF2(lim)}</span>`;
  const meta = `${g.cells} CELLS · ALL COUNTED`;
  const metaTip = `${g.xs.length} values of ${g.x} × ${g.ys.length} values of ${g.y}; every cell is a run and every run raises the trial count${e.map_note ? `\n${e.map_note}` : ""}`;
  const yr = esc(String(e.split || "").slice(0, 4));
  const body = dim === "2d"
    ? `<div class="maps">
        <div class="hm"><h5>BUILD · BEFORE ${yr}<span>as written ${labF2(df.build_sharpe)} · peak ${labF2(pk.build_sharpe)}</span></h5><div class="cv" id="lab-hm-b"></div></div>
        <div class="hm"><h5>TEST · ${yr}→<span>as written ${labF2(df.test_sharpe)} · build peak ${labF2(pk.test_sharpe)}</span></h5><div class="cv" id="lab-hm-t"></div></div>
      </div>${foot}`
    : `<div class="v3" id="lab-v3"><div class="v3-l"><i style="background:${labDiv(lim, lim)}"></i>BUILD SHARPE SURFACE<br><i style="background:#e6e1d6;opacity:.5"></i>ZERO PLANE${show3 ? `<br><i style="background:${LAB_RB.blue}"></i>TEST (WIREFRAME)` : ""}<br>drag to turn · scroll to zoom</div>
        <span class="v3-t seg"><button data-t="1" class="${show3 ? "on" : ""}">+ TEST SURFACE</button></span><div id="lab-v3h" style="position:absolute;inset:0"></div></div>${foot}`;
  return `<div class="panel rb-map" data-p="map">${head(scale, meta, metaTip, true)}<div class="pb">${body}</div></div>`;
}

/* ---- walk-forward ---- */
function labWfPanel(e, stale = false) {
  const w = e.walk_forward, f = labRbStep(e, "walk-forward");
  const head = `<div class="panel-head"><span class="panel-title">WALK-FORWARD<span class="q" data-tip-k="wf">?</span></span><span class="ph-r">${labMk(f, stale)}</span></div>`;
  const d = w && w.rolling && w.rolling.default;
  if (!d) return `<div class="panel wf" data-p="wf">${head}<div class="pb">${labNa(f)}</div></div>`;
  const cl = w.rolling.cluster, an = (w.anchored || {}).default;
  const IS = [...new Set(cl.map((c) => c.is_years))], OOS = [...new Set(cl.map((c) => c.oos_months))];
  const lim = Math.max(...cl.map((c) => Math.abs(c.oos_sharpe)).filter(labNum), 0.01);
  const cell = (c) => {
    if (!c || !labNum(c.oos_sharpe)) return `<td class="cell">—</td>`;
    const def = c.is_years === d.is_years && c.oos_months === d.oos_months;
    return `<td class="cell ${def ? "def" : ""}" style="background:${labDiv(c.oos_sharpe, lim * 1.6)}" data-tip="${esc(`${c.is_years}y in-sample / ${c.oos_months}m out · ${c.windows} windows\nOOS Sharpe ${labF2(c.oos_sharpe)} · OOS CAGR ${labPct(c.oos_cagr)}\nWFE ${labF2(c.wfe)} (OOS return ÷ in-sample return) · ${labPc(c.share_profitable)} of windows profitable\npick changed ${c.pick_changes}× · test-era OOS Sharpe ${labF2(c.test_oos_sharpe)} over ${c.test_windows} windows`)}">${labF2(c.oos_sharpe)} <em>·</em> <span class="${c.wfe >= 0.5 ? "up" : ""}">${labF2(c.wfe)}</span></td>`;
  };
  const end = (q) => (q && q.equity && q.equity.length ? q.equity[q.equity.length - 1][1].toFixed(2) : "—");
  const one = labOne(e.currency);
  return `<div class="panel wf" data-p="wf">${head}<div class="pb"><table class="tbl"><thead><tr><th data-tip="Each cell: out-of-sample Sharpe · walk-forward efficiency (out-of-sample return ÷ in-sample return; needs ≥ 0.50). Amber frame = the 3y/12m cut the funnel uses.">IN ╲ OUT</th>${OOS.map((o) => `<th style="text-align:center">${o}M OUT</th>`).join("")}</tr></thead><tbody>
    ${IS.map((y) => `<tr><td class="txt">${y}Y</td>${OOS.map((o) => cell(cl.find((c) => c.is_years === y && c.oos_months === o))).join("")}</tr>`).join("")}</tbody></table>
    <div class="wfc" id="lab-wfc"><div class="wfl"><span class="m">OOS ${d.is_years}Y/${d.oos_months}M STITCHED</span><span class="h">BUY &amp; HOLD</span></div></div>
    <div class="ln" data-tip="${esc(`${f ? f.detail : ""}\nOOS Sharpe ${labF2(d.oos_sharpe)} · ${d.windows.length} windows · picks changed ${d.pick_changes}×\nbuy & hold over the same dates ${one} → ${end({ equity: d.hold_equity })}`)}">rolling ${d.is_years}y/${d.oos_months}m ${one} → <b>${end(d)}</b> · WFE <b>${labF2(d.wfe)}</b></div>
    ${an ? `<div class="ln" data-tip="${esc(`anchored: the in-sample window keeps its start and grows\n${an.windows.length} windows · picks changed ${an.pick_changes}× · ${one} → ${end(an)}`)}">anchored ${an.is_years}y/${an.oos_months}m SR <b>${labF2(an.oos_sharpe)}</b> · WFE <b>${labF2(an.wfe)}</b></div>` : ""}</div></div>`;
}

/* ---- trade Monte Carlo ---- */
function labMcPanel(e) {
  const m = e.trade_mc;
  const head = `<div class="panel-head"><span class="panel-title">MONTE CARLO · TRADES<span class="q" data-tip-k="mc">?</span></span><span class="ph-r"><span class="mk info">PATH RISK</span></span></div>`;
  if (!m || !m.equity) return `<div class="panel" data-p="mc">${head}<div class="pb">${labNa(null, (m && m.reason) || "no trades to resample")}</div></div>`;
  return `<div class="panel" data-p="mc">${head}<div class="pb"><div class="cv" id="lab-mc-c"></div><div class="cv" id="lab-mc-d" style="flex:0 0 22px"></div>
    <div class="ln wrap">actual max DD <b class="down">${labPct(m.actual_max_dd)}</b> at the <b>${labNum(m.actual_dd_percentile) ? m.actual_dd_percentile.toFixed(1) : "—"}th</b> percentile; P(below start) <b>${labPc(m.prob_below_start, 1)}</b></div>
    <div class="vt">${esc(m.verdict)}</div></div></div>`;
}

function labMcSvg(m, W, H, ccy = "") {
  const q = m.equity, act = (m.actual_equity || []).filter(labNum), nb = q.p50.length;
  const n = Math.max(nb, act.length);
  const lo = Math.min(...q.p5, ...act, 1), hi = Math.max(...q.p95, ...act, 1), ml = 30, mr = 6, mt = 4, mb = 14;
  const X = (i) => ml + (i / Math.max(n - 1, 1)) * (W - ml - mr);
  const Y = (v) => mt + (1 - (Math.log(v) - Math.log(lo)) / (Math.log(hi) - Math.log(lo) || 1)) * (H - mt - mb);
  const line = (a) => a.map((v, i) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(" ");
  let s = `<polygon points="${line(q.p95)} ${q.p5.map((v, i) => [X(i), Y(v)]).reverse().map((p) => p.map((z) => z.toFixed(1)).join(",")).join(" ")}" fill="rgba(255,166,43,0.13)"/>`;
  s += `<line x1="${ml}" x2="${W - mr}" y1="${Y(1)}" y2="${Y(1)}" stroke="#63605a" stroke-dasharray="2 3"/>`;
  s += `<polyline points="${line(q.p95)}" fill="none" stroke="rgba(255,166,43,0.45)" stroke-width="1"/><polyline points="${line(q.p5)}" fill="none" stroke="rgba(255,166,43,0.45)" stroke-width="1"/>`;
  s += `<polyline points="${line(q.p50)}" fill="none" stroke="${LAB_RB.amber}" stroke-width="1.5"/>`;
  if (act.length > 1) {
    s += `<polyline class="actual" points="${line(act)}" fill="none" stroke="var(--text)" stroke-width="1.3"/>`;
    s += `<text x="${ml + 52}" y="${mt + 7}" style="fill:var(--text);letter-spacing:.1em">— ACTUAL</text>`;
  }
  [lo, 1, hi].forEach((v) => { s += `<text x="${ml - 4}" y="${Y(v) + 3}" text-anchor="end">${v.toFixed(2)}</text>`; });
  s += `<text x="${X(nb - 1) - 2}" y="${Y(q.p95[nb - 1]) - 3}" text-anchor="end" style="fill:var(--amber)">p95</text><text x="${X(nb - 1) - 2}" y="${Y(q.p50[nb - 1]) - 3}" text-anchor="end" style="fill:var(--amber)">p50</text><text x="${X(nb - 1) - 2}" y="${Y(q.p5[nb - 1]) - 3}" text-anchor="end" style="fill:var(--amber)">p5</text>`;
  labNice(0, n - 1, 3).filter(Number.isInteger).filter((t) => X(n - 1) - X(t) > 56 || t === 0)
    .forEach((t, k) => { s += `<text x="${X(t)}" y="${H - 2}" text-anchor="${k === 0 ? "start" : "middle"}">${t}</text>`; });
  s += `<text x="${X(n - 1)}" y="${H - 2}" text-anchor="end" style="fill:var(--blue);letter-spacing:.08em">${n - 1} TRADES</text>`;
  s += `<text x="${ml + 2}" y="${mt + 7}" style="fill:var(--blue);letter-spacing:.1em">${ccy ? `${labCcyTag(ccy)} · ` : ""}LOG</text>`;
  const tip = `${fmt.i(m.n_paths)} paths · ${m.trades_per_path} of ${m.n_trades} test trades each (${labPc(m.skip)} skipped)\nfinal ${labOne(ccy)} → p5 ${labF2(m.final.p5)} · p50 ${labF2(m.final.p50)} · p95 ${labF2(m.final.p95)}\nwhite: the real ${m.n_trades} trades in order, ${labOne(ccy)} → ${labF2(act[act.length - 1])}`;
  return `<svg width="${W}" height="${H}" data-tip="${esc(tip)}">${s}</svg>`;
}

function labDdSvg(m, W2) {
  const ml = 30, mr = 6, dd = m.max_dd, a = Math.min(dd.p5, m.actual_max_dd) * 1.08 || -0.01, z = 0;
  const DX = (v) => ml + ((v - a) / (z - a)) * (W2 - ml - mr);
  return `<svg width="${W2}" height="22" data-tip="${esc(`max drawdown across the resampled paths: p5 ${labPct(dd.p5)} · p50 ${labPct(dd.p50)} · p95 ${labPct(dd.p95)}; actual ${labPct(m.actual_max_dd)}`)}">
    <text x="${ml - 4}" y="12" text-anchor="end" style="fill:var(--blue)">DD</text>
    <line x1="${ml}" x2="${W2 - mr}" y1="9" y2="9" stroke="var(--stroke)"/>
    <rect x="${DX(dd.p5)}" y="6" width="${Math.max(DX(dd.p95) - DX(dd.p5), 0)}" height="6" fill="rgba(255,92,92,0.22)"/>
    <line x1="${DX(dd.p50)}" x2="${DX(dd.p50)}" y1="4" y2="14" stroke="rgba(255,92,92,0.7)"/>
    <line x1="${DX(m.actual_max_dd)}" x2="${DX(m.actual_max_dd)}" y1="2" y2="16" stroke="var(--text)" stroke-width="1.5"/>
    <text x="${DX(dd.p5)}" y="21" text-anchor="middle">${labPc(dd.p5)}</text><text x="${DX(dd.p95)}" y="21" text-anchor="middle">${labPc(dd.p95)}</text>
    <text x="${DX(m.actual_max_dd) + 4}" y="8" style="fill:var(--text)">ACTUAL</text></svg>`;
}

/* ---- random entry ---- */
function labRePanel(e, stale = false) {
  const r = e.random_entry, f = labRbStep(e, "random entries");
  const head = `<div class="panel-head"><span class="panel-title">RANDOM ENTRY<span class="q" data-tip-k="re">?</span></span><span class="ph-r">${labMk(f, stale)}</span></div>`;
  if (!r || !labNum(r.p) || !(r.null_sharpes || []).length) return `<div class="panel" data-p="re">${head}<div class="pb">${labNa(f)}</div></div>`;
  return `<div class="panel" data-p="re">${head}<div class="pb"><div class="cv" id="lab-re-c"></div>
    <div class="ln">beats <b>${Math.round(r.percentile)}%</b> · p <b>${labP(r.p)}</b> · needs &lt; 0.05</div>
    <div class="vt">${esc(r.verdict)}</div></div></div>`;
}

function labReSvg(r, W, H) {
  const v = r.null_sharpes, lo = Math.min(...v, r.model_sharpe), hi = Math.max(...v, r.model_sharpe), nb = 36;
  const c = labRbHist(v, lo, hi, nb), cm = Math.max(...c, 1), ml = 6, mr = 6, mt = 14, mb = 13, bw = (W - ml - mr) / nb;
  if (H < mt + mb + 8) return "";
  const X = (x) => ml + ((x - lo) / (hi - lo || 1)) * (W - ml - mr);
  let s = c.map((k, i) => { const h = (k / cm) * (H - mt - mb), x0 = lo + (i * (hi - lo)) / nb;
    return `<rect x="${(ml + i * bw + 0.5).toFixed(1)}" y="${(H - mb - h).toFixed(1)}" width="${Math.max(bw - 1, 0.5).toFixed(1)}" height="${h.toFixed(1)}" fill="${x0 + (hi - lo) / nb <= r.model_sharpe ? "#3a3833" : "#24262a"}"/>`; }).join("");
  s += `<line x1="${ml}" x2="${W - mr}" y1="${H - mb + 0.5}" y2="${H - mb + 0.5}" stroke="var(--stroke)"/>`;
  if (lo < 0 && hi > 0) s += `<line x1="${X(0)}" x2="${X(0)}" y1="${mt - 4}" y2="${H - mb}" stroke="#63605a" stroke-dasharray="2 2"/>`;
  const mx = X(r.model_sharpe);
  s += `<line x1="${mx}" x2="${mx}" y1="${mt - 6}" y2="${H - mb}" stroke="${LAB_RB.amber}" stroke-width="1.5"/>`;
  s += `<text x="${mx + (mx > W * 0.7 ? -4 : 4)}" y="${mt + 1}" text-anchor="${mx > W * 0.7 ? "end" : "start"}" style="fill:var(--amber)">MODEL ${labF2(r.model_sharpe)}</text>`;
  labNice(lo, hi, 4).forEach((t) => { s += `<text x="${X(t)}" y="${H - 2}" text-anchor="middle">${t.toFixed(1)}</text>`; });
  return `<svg width="${W}" height="${H}" data-tip="${esc(`${fmt.i(r.n)} runs placing ${r.n_entries} entries at random dates with the model's own holding times (${fmt.i(r.bars_held)} bars in market)\nnull Sharpe p5 ${labF2(r.null.p5)} · p50 ${labF2(r.null.p50)} · p95 ${labF2(r.null.p95)}`)}">${s}</svg>`;
}

/* ---- jitter ---- */
function labJtPanel(e, stale = false) {
  const j = e.jitter, f = labRbStep(e, "jitter");
  const head = `<div class="panel-head"><span class="panel-title">JITTER ${j ? "±" + labPc(j.pct) : ""}<span class="q" data-tip-k="jt">?</span></span><span class="ph-r">${labMk(f, stale)}</span></div>`;
  if (!j || !j.test) return `<div class="panel" data-p="jt">${head}<div class="pb">${labNa(f)}</div></div>`;
  const t = j.test;
  return `<div class="panel" data-p="jt">${head}<div class="pb"><div class="cv" id="lab-jt-c"></div>
    <div class="ln" data-tip="test Sharpe across the jittered versions: min…max, median, share above zero">↔ <b>${labF2(t.min)}</b>…<b>${labF2(t.max)}</b> · med <b>${labF2(t.median)}</b> · <b class="${t.share_positive === 1 ? "up" : t.share_positive < 0.5 ? "down" : ""}">${labPc(t.share_positive)}</b> &gt; 0</div>
    <div class="vt">${esc(f ? f.detail : "")}</div></div></div>`;
}

function labJtSvg(e, W, H) {
  const j = e.jitter, t = j.test, vals = j.draws.map((d) => d.test_sharpe).filter(labNum), aw = (e.run || {}).test_sharpe;
  const lo = Math.min(0, t.min, labNum(aw) ? aw : 0), hi = Math.max(0, t.max, labNum(aw) ? aw : 0), pad = (hi - lo) * 0.06 || 0.05, a = lo - pad, z = hi + pad;
  const ml = 6, mr = 6, X = (x) => ml + ((x - a) / (z - a)) * (W - ml - mr), cy = Math.max(22, H / 2 + 2);
  let s = `<line x1="${ml}" x2="${W - mr}" y1="${cy}" y2="${cy}" stroke="var(--stroke)"/>`;
  s += `<line x1="${X(0)}" x2="${X(0)}" y1="${cy - 14}" y2="${cy + 14}" stroke="#63605a" stroke-dasharray="2 2"/><text x="${X(0)}" y="${cy + 24}" text-anchor="middle">0</text>`;
  s += `<rect x="${X(t.min)}" y="${cy - 10}" width="${Math.max(X(t.max) - X(t.min), 1)}" height="20" fill="rgba(255,166,43,0.07)"/>`;
  vals.forEach((v, i) => { const off = (((i * 37) % 19) - 9) * 0.85;
    s += `<circle cx="${X(v).toFixed(1)}" cy="${(cy + off).toFixed(1)}" r="1.9" fill="${v >= 0 ? LAB_RB.amber : "#ff5c5c"}" opacity=".8"/>`; });
  [t.min, t.median, t.max].forEach((v) => { s += `<line x1="${X(v)}" x2="${X(v)}" y1="${cy + 10}" y2="${cy + 14}" stroke="var(--text-dim)"/>`; });
  if (labNum(aw)) {
    const ax = X(aw), right = ax > W * 0.62;
    s += `<line x1="${ax}" x2="${ax}" y1="${cy - 20}" y2="${cy + 10}" stroke="var(--text)" stroke-width="1.5"/><text x="${ax + (right ? -4 : 4)}" y="${cy - 14}" text-anchor="${right ? "end" : "start"}" style="fill:var(--text)">AS WRITTEN ${labF2(aw)}</text>`;
  }
  labNice(a, z, 4).forEach((v) => { if (Math.abs(v) > 1e-9) s += `<text x="${X(v)}" y="${cy + 24}" text-anchor="middle">${v.toFixed(1)}</text>`; });
  return `<svg width="${W}" height="${H}" data-tip="${esc(`${j.distinct ?? j.n} distinct versions with every setting nudged by up to ${labPc(j.pct)} from ${labSet(j.start)}\ntest Sharpe min ${labF2(t.min)} · median ${labF2(t.median)} · max ${labF2(t.max)}\nbuild Sharpe min ${labF2(j.build.min)} · median ${labF2(j.build.median)} · max ${labF2(j.build.max)}`)}">${s}</svg>`;
}

/* ---- PBO ---- */
function labPboPanel(e, stale = false) {
  const p = e.pbo, f = labRbStep(e, "PBO");
  const head = `<div class="panel-head"><span class="panel-title">PBO<span class="q" data-tip-k="pbo">?</span></span><span class="ph-r">${labMk(f, stale)}</span></div>`;
  if (!p || !labNum(p.pbo)) return `<div class="panel" data-p="pbo">${head}<div class="pb">${labNa(f)}</div></div>`;
  const bar = Number(((f && f.step.match(/< ?([\d.]+)/)) || [, 0.3])[1]);
  return `<div class="panel" data-p="pbo">${head}<div class="pb"><div style="display:flex;gap:10px;flex:1 1 auto;min-height:0">
      <div style="flex:0 0 auto;display:flex;flex-direction:column;justify-content:center">
        <div style="font-size:26px;line-height:1;color:var(--amber)">${labF2(p.pbo)}</div>
        <div class="ln" style="font-size:9px;letter-spacing:.1em;color:var(--blue)" data-tip-k="pbo">PBO · NEEDS &lt; ${bar.toFixed(2)}</div>
        <div class="ln">P(OOS loss) <b>${labPc(p.prob_oos_loss, 1)}</b></div></div>
      <div class="cv" id="lab-pbo-c"></div></div>
    <div class="vt">${esc(p.verdict)}</div></div></div>`;
}

function labPboSvg(p, W, H) {
  const v = p.logits || [], m = Math.max(...v.map(Math.abs), 0.1), lo = -m, hi = m, nb = 24, c = labRbHist(v, lo, hi, nb), cm = Math.max(...c, 1);
  const ml = 2, mr = 2, mt = 12, mb = 12, bw = (W - ml - mr) / nb, X = (x) => ml + ((x - lo) / (hi - lo)) * (W - ml - mr);
  if (H < mt + mb + 8) return "";
  let s = `<rect x="${ml}" y="${mt - 2}" width="${X(0) - ml}" height="${H - mt - mb + 2}" fill="rgba(255,92,92,0.09)"/>`;
  s += c.map((k, i) => { const h = (k / cm) * (H - mt - mb), x0 = lo + (i * (hi - lo)) / nb;
    return `<rect x="${(ml + i * bw + 0.5).toFixed(1)}" y="${(H - mb - h).toFixed(1)}" width="${Math.max(bw - 1, 0.5).toFixed(1)}" height="${h.toFixed(1)}" fill="${x0 < 0 ? "rgba(255,92,92,0.55)" : "#3a3833"}"/>`; }).join("");
  s += `<line x1="${X(0)}" x2="${X(0)}" y1="${mt - 4}" y2="${H - mb}" stroke="var(--text-dim)"/>`;
  s += `<text x="${X(0) - 3}" y="${mt + 4}" text-anchor="end" style="fill:var(--down)">λ ≤ 0 · OVERFIT</text><text x="${X(0) + 3}" y="${mt + 4}" style="fill:var(--text-faint)">λ &gt; 0</text>`;
  [lo, 0, hi].forEach((t) => { s += `<text x="${X(t)}" y="${H - 2}" text-anchor="${t === lo ? "start" : t === hi ? "end" : "middle"}">${t.toFixed(1)}</text>`; });
  return `<svg width="${W}" height="${H}" data-tip="${esc(`${p.n_configs} configurations · ${p.s} slices · ${fmt.i(p.n_splits)} build/test splits (${v.length} logits drawn)\nλ is the out-of-sample rank of the build winner, as a logit; λ ≤ 0 means it fell to the bottom half`)}">${s}</svg>`;
}

/* ---- cross-check ---- */
function labCxPanel(e, stale = false, want = null, wantRow = null) {
  const c = e.cross, f = labRbStep(e, /on the cross-check|on the other index/), ran = c ? c.symbol : null;
  const other = !!want && !!ran && want !== ran;
  const title = other ? want : ran;
  const head = `<div class="panel-head"><span class="panel-title">CROSS-CHECK${title ? " · " + esc(title) : ""}<span class="q" data-tip-k="cx">?</span></span><span class="ph-r">${other
    ? `<span class="mk stale" data-tip="${esc(`the funnel's cross-check step was scored against ${ran}`)}">STALE</span>` : labMk(f, stale)}</span></div>`;
  if (!c && !other) return `<div class="panel" data-p="cx">${head}<div class="pb">${labNa(f)}</div></div>`;
  const s = other ? wantRow : c;
  if (!s) {
    return `<div class="panel" data-p="cx">${head}<div class="pb"><div class="na"><b>NOT RUN</b>${esc(want)} has no run of ${esc(labName(e.model))} yet; the funnel's step used ${esc(ran)}. RUN scores it on ${esc(want)}, ROBUST re-scores the funnel against it.</div></div></div>`;
  }
  const k = (l, v, cls, sub) => `<div style="min-width:0"><div style="color:var(--blue);font-size:9px;letter-spacing:.1em">${l}</div><div style="font-size:15px;color:var(--amber)" class="${cls}">${v}</div><div style="font-size:9.5px;color:var(--text-faint);white-space:nowrap">${sub}</div></div>`;
  return `<div class="panel" data-p="cx">${head}<div class="pb"><div style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;padding-top:2px">
      ${k("TEST SR", labF2(s.test_sharpe), s.test_sharpe < 0 ? "down" : s.test_sharpe > s.hold_sharpe ? "up" : "", `hold ${labF2(s.hold_sharpe)}`)}
      ${k("DSR", labF2(s.dsr), s.dsr > 0.95 ? "up" : "", `at N=${esc((s.trials || {}).n ?? "—")}`)}
      ${k("TIMING p", labP(s.p_timing), s.timing_significant ? "up" : "", "needs &lt; 0.05")}</div>
    <div class="ln" style="margin-top:auto">build SR ${labF2(s.build_sharpe)} · gate there <b class="${s.passes ? "up" : "down"}">${s.passes ? "PASS" : "FAIL"}</b></div>
    ${other ? `<div class="cxn" data-tip="${esc(`The numbers above are ${want}'s own run of this model. The funnel's cross-check step was scored against ${ran}.`)}">funnel ran vs ${esc(ran)} · ROBUST to score vs ${esc(want)}</div>`
      : `<div class="vt" data-tip="${esc(c.verdict)}">${esc(c.verdict)}</div>`}</div></div>`;
}

function labRbNote(e, o) {
  const out = [];
  if (o.synthetic) out.push(`<div class="rb-note bad">SYNTHETIC PRICES · ${esc(o.note || (e.data || {}).note || "offline")} · none of this says anything about ${esc(e.symbol)}</div>`);
  if (o.stale) out.push(`<div class="rb-note stale">${LAB_RB_STALE}. The panels below score the previous code.</div>`);
  return out.join("");
}

function labRbHtml(e, o = {}) {
  const st = !!o.stale;
  return labRbNote(e, o) + labMapPanel(e, o.dim || "2d", !!o.show3, st)
    + `<div class="hs" data-k="r2" data-s="-1" data-min="90" data-def="206" data-g=".rb-map" data-gmin="170" data-p2="r2"></div>`
    + `<div class="rb-row r2" data-p="r2" data-row="1">${labWfPanel(e, st)}${labMcPanel(e)}${labRePanel(e, st)}</div>`
    + `<div class="hs" data-k="r3" data-s="-1" data-min="80" data-def="152" data-g=".rb-map" data-gmin="170" data-p2="r3"></div>`
    + `<div class="rb-row r3" data-p="r3" data-row="1">${labJtPanel(e, st)}${labPboPanel(e, st)}${labCxPanel(e, st, o.cross || null, o.crossRow || null)}</div>`;
}

function labRbEmptyHtml(state, sel) {
  const who = `${esc(labName(sel.model))} on ${esc(sel.sym)}`;
  const say = !sel.model ? "No model selected."
    : state && state.loading ? "Reading the latest robustness run…"
    : state && state.err ? `The robustness run did not load: ${esc(state.err)}`
    : `No robustness run for ${who} yet.`;
  return `<div class="rb-empty"><b>ROBUSTNESS</b><p>${say}</p>
    <p class="faint">ROBUST searches the model's declared settings on the build period, walks it forward, jitters it, replays its trades, places random entries and runs it on the cross-check: ten checks in order. Every setting it shows is counted in the trial ledger.</p>
    ${sel.model ? `<button class="tb pri lab-robust" data-robust="1">ROBUST</button>` : ""}</div>`;
}

function labFunnelHtml(e, stale = false, sel = {}) {
  if (!e) return { meta: "—", body: `<div class="fn-empty">No robustness run for ${esc(labName(sel.model))} on ${esc(sel.sym || "")}. ROBUST runs the ten checks; an unmeasured check never passes.</div>` };
  const fs = e.funnel || [], stop = fs.findIndex((f) => f.status !== "pass");
  const meta = stale ? `<span class="stale" title="${LAB_RB_STALE}">STALE</span> · OLD CODE SURVIVED ${e.survived} OF ${fs.length}`
    : `SURVIVES <b style="color:var(--amber)">${e.survived}</b> OF ${fs.length}`;
  const rows = fs.map((f, i) => {
    const m = f.status === "pass" ? ["ok", "✓"] : f.status === "fail" ? ["no", "✗"] : ["na", "–"];
    const cls = i === stop ? "stop" : stop >= 0 && i > stop ? "after" : "";
    const right = i === stop ? `<span class="tag">STOPS HERE</span>` : f.status === "n/a" ? `<span class="n">N/A</span>` : `<span class="n">${i + 1}</span>`;
    return `<div class="fr ${cls}" data-tip="${esc(`${f.step}: ${f.detail}`)}"><span class="m ${m[0]}">${m[1]}</span><span class="s">${esc(f.step)}</span>${right}<span class="d">${esc(f.detail)}</span></div>`;
  }).join("");
  return { meta, body: `<div class="fn-list${stale ? " stale" : ""}">${rows}</div>` };
}

function labRbVerdictHtml(e, stale = false) {
  if (!e || !e.verdict) return "";
  const v = String(e.verdict);
  return `<label>ROBUSTNESS VERDICT</label>${stale ? `<b class="stale">STALE.</b> The previous code: ` : ""}${esc(v.charAt(0).toUpperCase() + v.slice(1))}.`;
}

function labRbMeta(e, synthetic = false, stale = false) {
  if (!e) return "NO ROBUSTNESS RUN";
  const secs = labNum((e.seconds || {}).total) ? `${e.seconds.total.toFixed(2)} s · ` : "";
  return `RUN ${esc(String(e.ts || "").slice(0, 16).replace("T", " "))} UTC · ${secs}SHA ${esc(String(e.code_sha256 || "").slice(0, 8))} · SPLIT ${esc(e.split)}`
    + (synthetic ? ` · <span class="down">SYNTHETIC</span>` : "") + (stale ? ` · <span class="stale">STALE</span>` : "");
}

function labRbLedgerHtml(e, board) {
  if (!e || !e.trials_added) return "";
  const sym = e.symbol, ta = e.trials_added[sym] || {};
  if (!labNum(ta.after) || !labNum(ta.before)) return "";
  const added = ta.after - ta.before;
  const parts = [["grid", "map"], ["walk_forward", "walk-forward"], ["jitter", "jitter"], ["run", "run"]]
    .filter(([k]) => ta[k]).map(([k, l]) => `${ta[k]} ${l}`).join(" · ");
  const now = ((((board || {}).symbols || {})[sym] || {}).trials || {}).n;
  const why = added ? `${parts}; ${ta.after} when this run finished`
    : (e.settings || []).length ? `all of it was counted before (same code); ${ta.after} when this run finished`
    : "no settings declared, so nothing was swept";
  return `<div class="lg-add">+<b>${added}</b> trials from this robustness run · every ${esc(sym)} model now judged against <b>${labNum(now) ? now : ta.after}</b>
    <small>${why}</small></div>`;
}

function labRbPlan(m, sym, cross = null) {
  const ds = (m && m.settings) || [], other = cross || "its cross-check";
  const map = ds.length >= 2 ? ds[0].values.length * ds[1].values.length : 0;
  const wf = ds.length >= 2 ? 7 : 0, jit = ds.length ? 50 : 0, total = map + wf + jit + 1;
  const what = ds.length >= 2
    ? `searches ${fmt.i(map)} settings (${ds[0].values.length} ${ds[0].name} × ${ds[1].values.length} ${ds[1].name})${ds.length > 2 ? `, ${ds.slice(2).map((d) => d.name).join(", ")} held at default` : ""}`
    : ds.length === 1 ? `has 1 setting, so no map: it only jitters ${ds[0].name}` : "declares no settings, so it searches nothing";
  const parts = [map && `${fmt.i(map)} map`, wf && `${wf} walk-forward`, jit && `up to ${jit} jitter`, "1 run"].filter(Boolean).join(" + ");
  return { map, wf, jit, total,
    text: `ROBUST on ${sym} ${what}; it adds up to ${fmt.i(total)} trials on ${sym} (${parts}) and 1 on ${other}, fewer where the same code was counted before. Click CONFIRM to run.` };
}

const LAB_LIFT_END = true;

const LAB_NEW = "# hypothesis: \nlong_when(close > sma(close, 50))\nexit_when(close < sma(close, 50))\n";
const LAB = { models: [], board: null, sel: { model: null, sym: null }, cross: null, inst: null, refused: null, typed: "",
              tag: { synthetic: false, note: "" }, prov: null, drafts: {}, curves: new Map(), full: new Map(), busy: false,
              chart: null, sM: null, sH: null, cur: null, tab: "eq", rob: new Map(), dim: "2d", show3: false, v3: null,
              wfChart: null, arm: null, kv: "series", lbf: "this", costs: "market", split: "2020-01-01", seq: 0,
              home: null, defaults: [], markets: [], audit: new Map(), pinLabels: {}, pending: null,
              panes: { sizes: {}, collapsed: {}, pins: null }, layout: null };

const labInstCache = new Map();
function labInstGet(sym) {
  const k = String(sym || "").trim().toUpperCase();
  if (!labInstCache.has(k)) {
    labInstCache.set(k, getJSON(`/api/lab/instrument/${encodeURIComponent(k)}`)
      .catch((e) => { labInstCache.delete(k); throw e; }));
  }
  return labInstCache.get(k);
}

/* ---------- LAB panes: sizes, collapsed panels and pins live in the named
   workspace layout on the server (/api/layout), beside the widgets. ---------- */
const LAB_PANES_LIFT_START = true;

function labPanesFrom(body) {
  const l = (body && body.lab) || {};
  return { sizes: { ...(l.sizes || {}) }, collapsed: { ...(l.collapsed || {}) },
           pins: Array.isArray(l.pins) ? l.pins.filter((x) => typeof x === "string").slice(0, 24) : null };
}

async function labPanesLoad(name) {
  let body = null, failed = false;
  try { body = await getJSON(`/api/layout?name=${encodeURIComponent(name)}`); } catch { failed = true; }
  LAB.layout = { name, failed };
  LAB.panes = labPanesFrom(body);
  if (failed) toast(`Workspace layout "${name}" did not load: Lab pane sizes will not be saved until it does`, "warn");
  return LAB.panes;
}

async function labPanesSaveNow() {
  clearTimeout(LAB.panesTimer);
  LAB.panesTimer = 0;
  const L = LAB.layout;
  if (!L || L.failed) return null;
  const lab = { sizes: { ...LAB.panes.sizes }, collapsed: { ...LAB.panes.collapsed }, pins: LAB.panes.pins };
  try { await postJSON(`/api/layout/lab?name=${encodeURIComponent(L.name)}`, lab); }
  catch (e) { toast(`Lab pane sizes not saved: ${e.message || e}`, "warn"); }
  return lab;
}

function labPanesSave() {
  clearTimeout(LAB.panesTimer);
  LAB.panesTimer = setTimeout(labPanesSaveNow, 400);
}

const LAB_PANES_LIFT_END = true;

const LAB_MEASURE = { cl: ".c-left", cr: ".c-right", lg: ".p-ledger", ed: ".ed .editor", fn: ".p-fn", pp: ".p-pipe",
                      sub: ".p-sub", r2: ".rb-row.r2", r3: ".rb-row.r3" };
const labRoot = () => document.querySelector(".lab");
const labStacked = () => innerWidth < 1280;

function labSetSize(k, v) {
  const root = labRoot();
  if (!root) return;
  if (v === null) { root.style.removeProperty(`--${k}`); delete LAB.panes.sizes[k]; }
  else { root.style.setProperty(`--${k}`, Math.round(v) + "px"); LAB.panes.sizes[k] = Math.round(v); }
}

function labCurSize(sp) {
  const k = sp.dataset.k;
  if (LAB.panes.sizes[k] !== undefined) return LAB.panes.sizes[k];
  const el = labRoot().querySelector(LAB_MEASURE[k]), r = el && el.getBoundingClientRect();
  if (r && (r.width || r.height)) return k === "cl" || k === "cr" ? r.width : r.height;
  return +sp.dataset.def;
}

function labLimits(sp) {
  const min = +sp.dataset.min, k = sp.dataset.k, root = labRoot();
  if (k === "cl" || k === "cr") {
    const W = $("#lab-cols").clientWidth, other = root.querySelector(`.vs[data-k="${k === "cl" ? "cr" : "cl"}"]`);
    return [min, Math.max(min, W - labCurSize(other) - 2 - 480)];
  }
  const g = sp.parentElement.querySelector(sp.dataset.g);
  const room = g && !g.classList.contains("collapsed") ? g.getBoundingClientRect().height - (+sp.dataset.gmin) : 0;
  return [min, Math.max(min, labCurSize(sp) + room)];
}

const labCollTarget = (p) => { const r = p.parentElement.closest("[data-row]"); return r && !p.dataset.row ? r : p; };

function labAddControls() {
  document.querySelectorAll(".lab [data-p]").forEach((p) => {
    if (p.dataset.row) return;
    const head = p.querySelector(":scope > .panel-head, :scope > .tabs");
    if (!head || head.querySelector(":scope > .pc")) return;
    head.appendChild(elv("span", "pc", `<button data-act="col" title="Collapse to the title bar">▾</button><button data-act="max" title="Maximise (Esc returns)">⤢</button>`));
  });
}

function labToggleCollapse(p, force) {
  const t = labCollTarget(p), id = t.dataset.p, on = force !== undefined ? force : !t.classList.contains("collapsed");
  if (p.classList.contains("maxed")) labToggleMax(p);
  t.classList.toggle("collapsed", on);
  if (on) LAB.panes.collapsed[id] = true; else delete LAB.panes.collapsed[id];
  labPanesSave();
  labRelayout();
}

function labToggleMax(p) {
  const root = labRoot(), on = !p.classList.contains("maxed");
  root.querySelectorAll(".maxed").forEach((x) => x.classList.remove("maxed"));
  if (on) { labCollTarget(p).classList.remove("collapsed"); p.classList.add("maxed"); root.scrollTop = 0; }
  root.classList.toggle("has-max", on);
  labRelayout();
}

function labRelayout() {
  const root = labRoot();
  if (!root) return;
  root.querySelectorAll("[data-p]").forEach((p) => {
    const c = labCollTarget(p).classList.contains("collapsed");
    const b = p.querySelector(":scope > .panel-head > .pc button[data-act=col], :scope > .tabs > .pc button[data-act=col]");
    if (b) { b.textContent = c ? "▸" : "▾"; b.title = c ? "Expand" : "Collapse to the title bar"; }
  });
  root.querySelectorAll(".fill").forEach((x) => x.classList.remove("fill"));
  [[".c-left", ".p-models"], [".c-mid", ".res"], [".c-right", ".p-lb"], ["#lab-eq", ".p-eq"], ["#lab-rb", ".rb-map"]].forEach(([c, g]) => {
    const col = root.querySelector(c), gr = col && col.querySelector(`:scope > ${g}`);
    if (!gr || !gr.classList.contains("collapsed")) return;
    const open = [...col.children].filter((x) => x.dataset.p && !x.classList.contains("collapsed"));
    if (open.length) open[open.length - 1].classList.add("fill");
  });
  root.querySelectorAll(".hs").forEach((sp) => {
    const t = root.querySelector(`[data-p="${sp.dataset.p2}"]`), g = sp.parentElement.querySelector(sp.dataset.g);
    sp.classList.toggle("off", !!(t && t.classList.contains("collapsed")) || !!(g && g.classList.contains("collapsed")));
  });
  requestAnimationFrame(() => { const e = labRbRes(); if (e && LAB.tab === "rb" && $("#lab-rb")) labRbDraw(e, true); labSplit(); });
}

function labPanesApply() {
  const root = labRoot();
  if (!root) return;
  Object.entries(LAB.panes.sizes).forEach(([k, v]) => { if (LAB_MEASURE[k] && labNum(v)) root.style.setProperty(`--${k}`, v + "px"); });
  labAddControls();
  root.querySelectorAll("[data-p]").forEach((p) => { p.classList.toggle("collapsed", !!LAB.panes.collapsed[p.dataset.p]); });
  labRelayout();
}

function labPaneWire(view) {
  const root = view.querySelector(".lab"), tip = view.querySelector("#lab-sz");
  root.addEventListener("pointerdown", (ev) => {
    const sp = ev.target.closest(".vs, .hs");
    if (!sp || sp.classList.contains("off") || (labStacked() && sp.classList.contains("vs"))) return;
    ev.preventDefault();
    const v = sp.classList.contains("vs"), start = v ? ev.clientX : ev.clientY, s0 = labCurSize(sp), sign = +sp.dataset.s;
    const [lo, hi] = labLimits(sp);
    sp.classList.add("drag");
    document.body.classList.add("lab-dragging", v ? "dv" : "dh");
    try { sp.setPointerCapture(ev.pointerId); } catch {}
    const move = (e) => {
      const n = Math.max(lo, Math.min(hi, s0 + sign * ((v ? e.clientX : e.clientY) - start)));
      labSetSize(sp.dataset.k, n);
      tip.style.display = "block";
      tip.textContent = `${Math.round(n)} PX${n <= lo ? " · MIN" : n >= hi ? " · MAX" : ""}`;
      tip.style.left = (e.clientX + 12) + "px"; tip.style.top = (e.clientY + 12) + "px";
    };
    const up = () => {
      sp.classList.remove("drag");
      document.body.classList.remove("lab-dragging", "dv", "dh");
      tip.style.display = "none";
      sp.removeEventListener("pointermove", move); sp.removeEventListener("pointerup", up); sp.removeEventListener("pointercancel", up);
      labPanesSave(); labRelayout();
    };
    sp.addEventListener("pointermove", move); sp.addEventListener("pointerup", up); sp.addEventListener("pointercancel", up);
  });
  root.addEventListener("dblclick", (ev) => {
    const sp = ev.target.closest(".vs, .hs");
    if (sp) { labSetSize(sp.dataset.k, null); labPanesSave(); labRelayout(); return; }
    const head = ev.target.closest(".panel-head, .tabs");
    if (!head || ev.target.closest("button, input, select, .seg, .tools, .pc")) return;
    const p = head.parentElement;
    if (p && p.dataset.p && root.contains(p)) labToggleMax(p);
  });
  root.addEventListener("click", (ev) => {
    const b = ev.target.closest(".pc button");
    if (!b) return;
    const p = b.closest("[data-p]:not([data-row])") || b.closest("[data-p]");
    if (!p) return;
    if (b.dataset.act === "col") labToggleCollapse(p);
    else if (b.dataset.act === "max") labToggleMax(p);
  });
  root.addEventListener("mouseover", (ev) => { const sp = ev.target.closest(".vs, .hs"); if (sp && !sp.title) sp.title = "Drag to resize · double-click resets"; });
  onView(window, "keydown", (e) => {
    if (e.key !== "Escape") return;
    if ($("#lab-pop") && $("#lab-pop").classList.contains("on")) { labAuditPop(false); return; }
    const m = root.querySelector(".maxed");
    if (m) labToggleMax(m);
  });
  onView(window, "resize", () => {
    root.querySelectorAll(".vs").forEach((sp) => {
      const k = sp.dataset.k;
      if (LAB.panes.sizes[k] === undefined) return;
      const [lo, hi] = labLimits(sp);
      labSetSize(k, Math.max(lo, Math.min(hi, LAB.panes.sizes[k])));
    });
  });
  onTeardown(() => { if (LAB.panesTimer) labPanesSaveNow(); });
}

/* ---------- LAB view ---------- */

/* The bar frequency is per visit: only LAB --bars and the 1D/1M segments ask for minute
   bars; every other way in (chart LAB, SAVE TO LAB, presets, swarm, the rail) is daily. */
async function renderLab(view, params = {}) {
  LAB.bars = String(params.bars || "1d").toLowerCase();
  if (LAB.bars !== "1d") return renderLabBars(view, params);
  view.classList.add("lab-view");
  view.innerHTML = `<div class="lab">
  <div class="lab-synth" id="lab-synth" hidden></div>
  <div class="lab-cols" id="lab-cols">
  <section class="col c-left">
    <div class="panel grow p-models" data-p="models">
      <div class="panel-head"><span class="panel-title">MODELS</span><span class="panel-meta" id="lab-mcount">—</span></div>
      <div class="newm" id="lab-new">+ NEW MODEL</div>
      <div class="mlist" id="lab-mlist">${loading("reading the lab")}</div>
    </div>
    <div class="hs" data-k="lg" data-s="-1" data-min="70" data-def="340" data-g=".p-models" data-gmin="90" data-p2="ledger"></div>
    <div class="panel p-ledger" data-p="ledger">
      <div class="panel-head"><span class="panel-title">TRIAL LEDGER</span><span class="panel-meta">THIS DATA</span></div>
      <div class="ledger" id="lab-ledger"></div>
    </div>
  </section>
  <div class="vs" data-k="cl" data-s="1" data-min="180" data-def="232"></div>
  <section class="col c-mid">
    <div class="ed" data-p="editor">
      <div class="panel-head">
        <span class="panel-title" id="lab-fname">—</span>
        <span class="tools">
          <button class="tb" id="lab-save" title="Save this model (⌘S)">SAVE</button>
          <button class="tb" id="lab-runall" title="Run every saved model on the pinned symbols (⇧⌘↵)">RUN ALL</button>
          <button class="tb lab-robust" id="lab-robust" title="Search the settings, walk forward, jitter and cross-check this model on the symbol; asks before it runs">ROBUST</button>
          <button class="tb pri" id="lab-run" title="Run this model on the symbol and its cross-check (⌘↵)">RUN ⌘↵</button>
        </span>
      </div>
      <div class="symstrip" id="lab-strip">
        <span class="ss-k">SYMBOL</span>
        <input class="ss-in" id="lab-sym" list="lab-syms" spellcheck="false" autocomplete="off" title="Any symbol: NIFTY, RELIANCE, AAPL, ^GSPC, BTC-USD, GC=F, or a qualified NSE:INFY / US:INFY">
        <span class="ss-badge" id="lab-badge" title="Market · kind · currency, from the instrument the symbol resolves to">—</span>
        <span class="ss-res" id="lab-res" hidden></span>
        <span class="ss-vs">VS</span>
        <input class="ss-in x" id="lab-xin" list="lab-syms" spellcheck="false" autocomplete="off" title="Cross-check: the same code and settings run here too. Defaults to the market's peer; type any symbol to override.">
        <span class="ss-sep"></span>
        <span class="ss-g"><span class="ss-k" title="The cost table a RUN charges. The preset is part of the run's fingerprint, so changing it makes the next RUN a new trial.">COSTS</span>
        <span class="seg" id="lab-costs"><button data-c="market" title="Dated costs of the market: India futures STT, exchange, stamp, SEBI, GST; US SEC Section 31 and FINRA TAF; others a stated bps">MARKET</button><button data-c="flat" title="5 bps commission + 5 bps slippage a side, the Lab's stage-1 costs">FLAT 5+5</button></span></span>
        <span class="ss-g"><span class="ss-k" title="Bar frequency: minute bars open the intraday Lab (LAB SYM --bars 1m)">BARS</span>
        <span class="seg" id="lab-bars"><button data-b="1d" class="on">1D</button><button data-b="1m">1M</button></span></span>
        <span class="ss-sep"></span>
        <span class="ss-k pk">PINNED</span>
        <span class="ss-pins" id="lab-pins"></span>
        <select class="ss-home" id="lab-home" title="Home market: a bare ticker reads here first, and the default symbols come from it"></select>
        <button class="dchip" id="lab-dchip" title="The data audit of the stored series: click for the checks">—</button>
      </div>
      <datalist id="lab-syms"></datalist>
      <div class="lab-msg" id="lab-msg" hidden></div>
      <div class="hyp" id="lab-hyp"></div>
      <div class="editor"><div class="gutter" id="lab-gutter"></div><textarea class="code" id="lab-code" spellcheck="false"></textarea></div>
      <div class="lint" id="lab-lint" hidden></div>
    </div>
    <div class="hs" data-k="ed" data-s="1" data-min="40" data-def="118" data-g=".res" data-gmin="190" data-p2="editor"></div>
    <div class="res" data-p="res">
      <div class="tabs" id="lab-tabs"><button data-tab="eq">EQUITY</button><button data-tab="rb">ROBUSTNESS</button><span class="tm" id="lab-tm">—</span></div>
      <div class="refuse" id="lab-refuse" hidden></div>
      <div class="eqp lab-pane" id="lab-eq">
        <div class="panel p-eq" data-p="eq">
          <div class="panel-head"><span class="panel-title" id="lab-eq-t">EQUITY · LONG/FLAT · NEXT-DAY FILLS</span><span class="panel-meta" id="lab-range">—</span></div>
          <div class="chart" id="lab-chart">
            <div class="legend"><span class="m">MODEL</span><span class="h">BUY &amp; HOLD</span><span class="t">TEST STARTS</span></div>
            <div class="split" id="lab-split"></div><div class="split-l" id="lab-split-l">BUILD ◂ ▸ TEST</div>
            <div class="nochart" id="lab-nochart" hidden></div>
          </div>
          <div class="kvbar">
            <span class="seg" id="lab-kvseg"><button data-v="series" id="lab-kv-idx">SERIES</button><button data-v="tradable">TRADABLE</button></span>
            <span class="cap" id="lab-kvcap">—</span>
          </div>
          <div class="kvs" id="lab-kvs"></div>
        </div>
        <div class="hs" data-k="sub" data-s="-1" data-min="60" data-def="176" data-g=".p-eq" data-gmin="210" data-p2="subrow"></div>
        <div class="subrow p-sub" data-p="subrow" data-row="1">
          <div class="panel" data-p="sub">
            <div class="panel-head"><span class="panel-title">COST STRESS · PER YEAR</span><span class="panel-meta">TEST PERIOD</span></div>
            <div class="sb sub" id="lab-sub"></div>
          </div>
          <div class="panel rg" data-p="rg">
            <div class="panel-head"><span class="panel-title" id="lab-rg-t">REGIMES</span><span class="panel-meta" id="lab-rg-m"></span></div>
            <div class="sb" id="lab-rg"></div>
          </div>
        </div>
      </div>
      <div class="rb" id="lab-rb" hidden></div>
    </div>
  </section>
  <div class="vs" data-k="cr" data-s="-1" data-min="360" data-def="472"></div>
  <section class="col c-right">
    <div class="panel grow p-lb" data-p="lb">
      <div class="panel-head"><span class="panel-title" id="lab-lbt">LEADERBOARD · TEST 2020→</span>
        <span class="ph-r"><span class="seg" id="lab-lbseg"><button data-f="this" title="This symbol">THIS</button><button data-f="pinned" title="The pinned symbols, grouped">PINNED</button><button data-f="all" title="Every symbol, grouped; each group ranked by its own DSR">ALL</button></span><span class="panel-meta" id="lab-lbm">RANKED BY DSR <span id="lab-prov"></span></span></span></div>
      <div class="lb">
        <table class="tbl"><thead><tr><th>MODEL</th><th>SYMBOL</th><th title="${LAB_DSR_TIP}">DSR</th><th>TEST SR</th><th>BUILD SR</th><th>HOLD SR</th><th title="${LAB_TIMING_TIP}">${LAB_P}</th><th>GATE</th></tr></thead>
        <tbody id="lab-lb"></tbody></table>
      </div>
    </div>
    <div class="hs" data-k="fn" data-s="-1" data-min="60" data-def="300" data-g=".p-lb" data-gmin="110" data-p2="fn"></div>
    <div class="panel p-fn" data-p="fn">
      <div class="panel-head"><span class="panel-title">SURVIVAL FUNNEL<span class="q" data-tip-k="fn">?</span></span><span class="panel-meta" id="lab-fn-m">—</span></div>
      <div class="fn" id="lab-fn"></div>
    </div>
    <div class="hs" data-k="pp" data-s="-1" data-min="60" data-def="206" data-g=".p-lb" data-gmin="110" data-p2="pipe"></div>
    <div class="panel p-pipe" data-p="pipe">
      <div class="panel-head"><span class="panel-title">PATH TO LIVE</span><span class="ph-r"><span class="panel-meta" id="lab-pipe-m">—</span><button class="tb" id="lab-promote" disabled title="Only a run whose gate reads PASS can be promoted">PROMOTE</button></span></div>
      <div class="pipe-b"><div class="pipe" id="lab-pipe"></div><div class="why" id="lab-why"></div><div class="why vd" id="lab-vd" hidden></div></div>
    </div>
  </section>
  </div><div class="lab-tip" id="lab-tip"></div><div class="lab-sz" id="lab-sz"></div><div class="lab-pop" id="lab-pop"></div></div>`;
  labChrome();
  labWire();
  labRbWire(view);
  labPaneWire(view);
  LAB.pending = { model: params.model || null, cross: params.cross ? String(params.cross).toUpperCase() : null,
                  robust: !!params.robust, draft: !!params.draft };
  try {
    const [m, b, mk] = await Promise.all([getJSON("/api/lab/models"), getJSON("/api/lab/board"),
      getJSON("/api/markets").catch(() => null), labPanesLoad(state.wsName || "main")]);
    if (!document.body.contains(view)) return;
    LAB.models = [...m.models, ...LAB.models.filter((x) => x.draft && !m.models.some((y) => y.name === x.name))];
    labTake(m);
    labTake(b);
    if (mk) { LAB.home = mk.home; LAB.defaults = mk.defaults || []; LAB.markets = mk.markets || []; }
  } catch (e) {
    if (!document.body.contains(view)) return;
    $("#lab-mlist").innerHTML = "";
    labMsg(`the lab did not load: ${e.message}`, "bad");
    return;
  }
  labPanesApply();
  labHomeSelect();
  await labPinsInit();
  if (!$("#lab-code")) return;
  const want = String(params.symbol || state.symbol || LAB.defaults[0] || "").toUpperCase();
  const p = LAB.pending;
  await labSetSym(want, { model: p.model, cross: p.cross });
  if (!$("#lab-code")) return;
  if (p.draft) labNewDraft();
  if (p.robust && LAB.sel.model) labRobust();
  LAB.pending = null;
}

function labChrome() {
  const top = $(".top-status");
  if (top) {
    const box = elv("span", "lab-top", `<span class="status-sep"></span><span class="status-cell">LAB</span>
      <span class="status-sep"></span><span class="status-cell" id="lab-chip">—</span>
      <span class="status-sep"></span><span class="status-cell"><span class="lab-tag" id="lab-tag">—</span></span>`);
    top.appendChild(box);
    onTeardown(() => box.remove());
  }
  const sb = $("#statusbar"), credit = sb && sb.querySelector("a");
  if (credit) {
    const span = elv("span", "", "LAB"), sep = elv("span", "status-sep");
    span.id = "sb-lab";
    span.title = "Panes: drag a rule to resize, double-click it to reset; ▾ collapses a panel, ⤢ maximises it (Esc returns)";
    [span, sep].forEach((x) => sb.insertBefore(x, credit));
    onTeardown(() => { [span, sep].forEach((x) => x.remove()); });
  }
  const hint = $(".cmdline .cl-hint");
  if (hint) {
    const was = hint.innerHTML;
    hint.innerHTML = "LAB <b>SYM</b> [model] [vs SYM] · ⌘↵ <b>RUN</b> · ⇧⌘↵ RUN ALL · ⌘S SAVE";
    onTeardown(() => { hint.innerHTML = was; });
  }
  const inp = $("#cl-input");
  if (inp && !inp.value && document.activeElement !== inp) {
    inp.value = "LAB";
    onView(inp, "focus", () => { if (/^LAB\b/.test(inp.value)) inp.select(); });
    onTeardown(() => { if (/^LAB\b/.test(inp.value)) inp.value = ""; });
  }
}

function labWire() {
  $("#lab-save").onclick = () => labSave();
  $("#lab-run").onclick = () => labRun(false);
  $("#lab-runall").onclick = () => labRun(true);
  $("#lab-new").onclick = labNewModel;
  $("#lab-promote").onclick = () => labPromote();
  $("#lab-bars").onclick = (e) => { const b = e.target.closest("button[data-b]"); if (b && b.dataset.b !== "1d") show("lab", { symbol: LAB.sel.sym || undefined, model: LAB.sel.model || undefined, bars: b.dataset.b }); };
  const code = $("#lab-code");
  code.addEventListener("input", () => {
    const name = LAB.sel.model, m = LAB.models.find((x) => x.name === name);
    if (!m) return;
    if (code.value === m.code && !m.draft) delete LAB.drafts[name];
    else LAB.drafts[name] = code.value;
    labGutter(code.value);
    labFname();
    $("#lab-mlist").innerHTML = labModelsHtml(LAB.models, LAB.board, LAB.sel, LAB.drafts, labCols());
    labWireRows();
  });
  code.addEventListener("scroll", () => { $("#lab-gutter").scrollTop = code.scrollTop; });
  code.addEventListener("keydown", (e) => {
    if (e.key !== "Tab" || e.metaKey || e.ctrlKey) return;
    e.preventDefault();
    code.setRangeText("    ", code.selectionStart, code.selectionEnd, "end");
    code.dispatchEvent(new Event("input"));
  });
  onView(window, "keydown", (e) => {
    if (!(e.metaKey || e.ctrlKey)) return;
    if (e.key === "Enter") { e.preventDefault(); labRun(e.shiftKey); }
    else if (e.key === "s" || e.key === "S") { e.preventDefault(); labSave(); }
  });
  const si = $("#lab-sym");
  si.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Enter") { labSetSym(si.value); si.blur(); }
    else if (e.key === "Escape") { si.value = LAB.sel.sym || ""; si.blur(); }
  });
  si.addEventListener("change", () => { if (si.value.trim().toUpperCase() !== LAB.sel.sym && document.activeElement !== si) labSetSym(si.value); });
  const xi = $("#lab-xin");
  xi.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Escape") { xi.value = LAB.cross || ""; xi.blur(); return; }
    if (e.key !== "Enter") return;
    labSetCross(xi.value);
    xi.blur();
  });
  $("#lab-costs").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-c]");
    if (!b || b.dataset.c === LAB.costs) return;
    labRbDisarm();
    LAB.costs = b.dataset.c;
    labStrip();
    labPaintResult();
    labMsg(`costs: ${LAB.costs === "flat" ? "FLAT 5 + 5 bps a side" : "the market's dated cost table"} for the next RUN. The preset is in a run's fingerprint, so a RUN with it is a new trial on ${LAB.sel.sym || "the symbol"}; the result names the cost table it was charged.`, "warn");
  });
  $("#lab-kvseg").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-v]");
    if (!b) return;
    LAB.kv = b.dataset.v;
    labPaintKv(labRow(LAB.board, LAB.sel.model, LAB.sel.sym));
  });
  $("#lab-lbseg").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-f]");
    if (!b) return;
    LAB.lbf = b.dataset.f;
    labPaint();
  });
  $("#lab-pins").addEventListener("click", (e) => {
    const x = e.target.closest("[data-x]");
    if (x) { LAB.panes.pins = LAB.panes.pins.filter((s) => s !== x.dataset.x); labPanesSave(); labStrip(); labPaint(); return; }
    if (e.target.closest("#lab-pin-add")) return labPinAdd();
    const c = e.target.closest(".chip[data-s]");
    if (c) labSetSym(c.dataset.s);
  });
  $("#lab-home").addEventListener("change", (e) => labSetHome(e.target.value));
  $("#lab-dchip").onclick = () => labAuditPop();
  onView(document, "pointerdown", (ev) => {
    const pop = $("#lab-pop");
    if (pop && pop.classList.contains("on") && !ev.target.closest("#lab-pop, #lab-dchip")) labAuditPop(false);
  });
}

function labWireRows() {
  document.querySelectorAll("#lab-mlist .mrow").forEach((el) => { el.onclick = () => labSelect(el.dataset.m, LAB.sel.sym); });
  document.querySelectorAll("#lab-lb tr[data-m]").forEach((el) => {
    el.onclick = () => (el.dataset.s === LAB.sel.sym ? labSelect(el.dataset.m, el.dataset.s) : labSetSym(el.dataset.s, { model: el.dataset.m }));
  });
}

const labCols = () => [LAB.sel.sym, LAB.cross].filter(Boolean);

function labTake(resp) {
  if (resp.board) LAB.board = resp.board;
  if (resp.board || resp.synthetic) LAB.tag = { synthetic: labSynthetic(resp), note: resp.data_note || "" };
  if (resp.prov) LAB.prov = resp.prov;
  (resp.runs || []).forEach((r) => { if (r && r.id) LAB.full.set(r.id, r); });
}

function labMsg(text, kind = "", html = false) {
  const el = $("#lab-msg");
  if (!el) return;
  el.hidden = !text;
  el.className = `lab-msg ${kind}`;
  if (html) el.innerHTML = text || ""; else el.textContent = text || "";
}

function labBusy(on, what = "") {
  LAB.busy = on;
  if (on) labRbDisarm();
  ["#lab-save", "#lab-run", "#lab-runall"].forEach((q) => { const b = $(q); if (b) b.disabled = on; });
  document.querySelectorAll(".lab .lab-robust").forEach((b) => { b.disabled = on; });
  if (on) labMsg(`${what}…`, "busy");
}

function labGutter(code) {
  $("#lab-gutter").innerHTML = String(code).split("\n").map((_, i) => i + 1).join("<br>");
}

function labFname() {
  const name = LAB.sel.model, el = $("#lab-fname");
  if (!el) return;
  const m = LAB.models.find((x) => x.name === name);
  el.innerHTML = name ? `models/${esc(name)}.shn${m && (m.draft || Object.hasOwn(LAB.drafts, name))
    ? ` <span class="hl">· EDITED, NOT SAVED</span>` : ""}` : "—";
}

/* ---- symbol, cross-check, pins, home market ---- */

async function labSetSym(raw, o = {}) {
  const typed = String(raw || "").trim().toUpperCase();
  if (!typed || !$("#lab-code")) return;
  const my = ++LAB.seq;
  labRbDisarm();
  let inst = null, err = null;
  try { inst = await labInstGet(typed); } catch (e) { err = e.message; }
  if (my !== LAB.seq || !$("#lab-code")) return;
  LAB.typed = typed;
  if (!inst) {
    LAB.inst = null;
    LAB.refused = { sym: typed, error: err };
    LAB.cross = null;
    labMsg(`${typed} refused: ${err}`, "bad");
    labSelect(LAB.models.some((x) => x.name === o.model) ? o.model : LAB.sel.model || (LAB.models[0] || {}).name || null, typed);
    return;
  }
  LAB.refused = null;
  if (LAB.inst && LAB.inst.id !== inst.id) LAB.split = "2020-01-01";
  LAB.inst = inst;
  const sym = inst.label;
  const x = o.cross ? await labInstGet(o.cross).catch(() => null) : null;
  if (my !== LAB.seq || !$("#lab-code")) return;
  LAB.cross = x && x.id !== inst.id ? x.label : inst.peer_label || null;
  if (SYM_RE.test(sym)) { state.symbol = sym; if (state.view === "lab") syncHash(); }
  if (o.cross && !x) labMsg(`cross-check ${o.cross} refused; using ${LAB.cross || "none"}`, "warn");
  else if (labResolved(inst, typed).kind === "bad") labMsg(inst.resolved, "bad");
  else labMsg("");
  labAuditLoad(inst);
  const model = await labResolveModel(o.model);
  if (my !== LAB.seq || !$("#lab-code")) return;
  labSelect(model || LAB.sel.model || (LAB.models[0] || {}).name || null, sym);
}

async function labSetCross(raw) {
  const t = String(raw || "").trim().toUpperCase();
  if (!t) return;
  let x;
  try { x = await labInstGet(t); } catch (e) { labMsg(`cross-check ${t} refused: ${e.message}`, "bad"); labStrip(); return; }
  if (!$("#lab-code")) return;
  if (LAB.inst && x.id === LAB.inst.id) { labMsg(`The cross-check must be another instrument than ${LAB.sel.sym}.`, "warn"); labStrip(); return; }
  labRbDisarm();
  LAB.cross = x.label;
  labMsg(x.id === (LAB.inst || {}).peer ? "" : `cross-check ${x.label} (${labBadge(x).replace(/<[^>]+>/g, "")}): RUN scores the model there too; ROBUST re-scores the funnel against it`, "");
  labSelect(LAB.sel.model, LAB.sel.sym);
}

async function labResolveModel(name) {
  if (!name) return null;
  const hit = labModelMatch(LAB.models, name);
  if (hit) return hit;
  let presets = [];
  try { presets = (await getJSON("/api/lab/presets")).presets || []; } catch {}
  const pr = presets.find((p) => p.name === String(name).toLowerCase());
  if (!pr) { labMsg(`no model named ${name}; the models are ${LAB.models.map((m) => labName(m.name)).join(", ")}`, "warn"); return null; }
  try {
    const r = await postJSON(`/api/lab/models/${encodeURIComponent(pr.name)}`, { code: pr.code }, "PUT");
    LAB.models.push(r.model);
    LAB.models.sort((a, b) => a.name.localeCompare(b.name));
    labMsg(`opened the ${pr.name} preset as models/${pr.name}.shn: long/flat, settings declared; its runs count from now`, "warn");
    return pr.name;
  } catch (e) { labMsg(`preset ${pr.name} not opened: ${e.message}`, "bad"); return null; }
}

async function labPinsInit() {
  if (!Array.isArray(LAB.panes.pins)) {
    const ids = await Promise.all((LAB.defaults || []).map((s) => labInstGet(s).then((i) => i.id).catch(() => null)));
    LAB.panes.pins = ids.filter(Boolean);
  }
  await Promise.all(LAB.panes.pins.map((id) => labInstGet(id).then((i) => { LAB.pinLabels[id] = i.label; }).catch(() => {})));
}

function labPinAdd() {
  const el = $("#lab-pin-add");
  if (!el || el.querySelector("input")) return;
  el.innerHTML = `+<input list="lab-syms" value="${LAB.inst && !LAB.panes.pins.includes(LAB.inst.id) ? esc(LAB.sel.sym) : ""}" placeholder="SYMBOL">`;
  const inp = el.querySelector("input");
  inp.focus(); inp.select();
  inp.addEventListener("keydown", async (e) => {
    e.stopPropagation();
    if (e.key === "Escape") return labStrip();
    if (e.key !== "Enter") return;
    const t = inp.value.trim().toUpperCase();
    if (!t) return labStrip();
    try {
      const i = await labInstGet(t);
      if (!LAB.panes.pins.includes(i.id)) { LAB.panes.pins.push(i.id); LAB.pinLabels[i.id] = i.label; labPanesSave(); }
      labMsg("");
    } catch (err) { labMsg(`${t} not pinned: ${err.message}`, "bad"); }
    labStrip(); labPaint();
  });
  inp.addEventListener("blur", () => setTimeout(() => { if ($("#lab-pin-add") && document.activeElement !== inp) labStrip(); }, 150));
}

function labHomeSelect() {
  const el = $("#lab-home");
  if (!el) return;
  const ms = (LAB.markets || []).filter((m) => m.home_ok);
  el.hidden = !ms.length;
  el.innerHTML = ms.map((m) => `<option value="${esc(m.code)}"${m.code === LAB.home ? " selected" : ""}>HOME ${esc(m.code)}</option>`).join("");
}

async function labSetHome(code) {
  if (!code || code === LAB.home) return;
  let mk;
  try { mk = await postJSON("/api/markets/home", { market: code }, "PUT"); }
  catch (e) { labMsg(`home market not changed: ${e.message}`, "bad"); labHomeSelect(); return; }
  LAB.home = mk.home; LAB.defaults = mk.defaults || []; LAB.markets = mk.markets || LAB.markets;
  labInstCache.clear();
  LAB.rob.clear(); LAB.audit.clear();
  LAB.pinLabels = {};
  try { labTake(await getJSON("/api/lab/board")); } catch {}
  await labPinsInit();
  if (!$("#lab-code")) return;
  labHomeSelect();
  toast(`HOME MARKET ${mk.home}: bare tickers read there first; defaults ${LAB.defaults.join(", ")}`);
  await labSetSym(LAB.inst ? LAB.inst.id : LAB.defaults[0], { model: LAB.sel.model });
}

function labStrip() {
  const si = $("#lab-sym");
  if (!si) return;
  const ref = !!LAB.refused, inst = LAB.inst;
  if (document.activeElement !== si) si.value = LAB.sel.sym || "";
  si.classList.toggle("bad", ref);
  const b = $("#lab-badge");
  b.innerHTML = ref ? "REFUSED" : labBadge(inst);
  b.classList.toggle("bad", ref);
  b.title = inst ? `${inst.id} · ${inst.market_name} · ${inst.currency} · ${inst.periods_per_year} bars a year${inst.tradable ? ` · traded as ${inst.tradable}` : ""}` : "";
  const rs = labResolved(inst, LAB.typed), re = $("#lab-res");
  re.hidden = !rs.text;
  re.className = `ss-res ${rs.kind}`;
  re.innerHTML = rs.text;
  re.title = rs.note || "";
  const xi = $("#lab-xin");
  if (document.activeElement !== xi) xi.value = LAB.cross || "";
  $("#lab-costs").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x.dataset.c === LAB.costs));
  $("#lab-pins").innerHTML = labPinsHtml(LAB.panes.pins || [], inst && inst.id, LAB.pinLabels);
  const opts = new Set([...Object.values(LAB.pinLabels), ...(((LAB.board || {}).rows) || []).map((r) => r.symbol), ...(LAB.defaults || [])]);
  $("#lab-syms").innerHTML = [...opts].map((s) => `<option value="${esc(s)}"></option>`).join("");
  const dc = $("#lab-dchip"), a = inst ? LAB.audit.get(inst.id) : null;
  dc.innerHTML = ref ? `<b>DATA</b><span class="no">✗</span> refused · nothing stored` : labAuditChip(a);
  const inp = $("#cl-input");
  if (inp && document.activeElement !== inp && /^LAB\b/i.test(inp.value || "LAB")) {
    inp.value = `LAB ${LAB.sel.sym || ""}${LAB.cross ? ` VS ${LAB.cross}` : ""}`.trim();
  }
}

async function labAuditLoad(inst) {
  if (!inst || LAB.audit.has(inst.id)) return;
  LAB.audit.set(inst.id, null);
  let a;
  try { a = await getJSON(`/api/lab/audit/${encodeURIComponent(inst.id)}`); } catch (e) { a = { error: e.message }; }
  LAB.audit.set(inst.id, a);
  if (LAB.inst && LAB.inst.id === inst.id && $("#lab-strip")) { labStrip(); labTopChip(); if ($("#lab-pop").classList.contains("on")) labAuditPop(true); }
}

function labAuditPop(force) {
  const pop = $("#lab-pop"), dc = $("#lab-dchip");
  if (!pop) return;
  const on = force === undefined ? !pop.classList.contains("on") : force;
  pop.classList.toggle("on", on);
  dc.classList.toggle("open", on);
  if (!on) return;
  const inst = LAB.inst, a = LAB.refused ? { error: LAB.refused.error } : inst ? LAB.audit.get(inst.id) : null;
  pop.innerHTML = labAuditHtml(a, inst, LAB.sel.sym || "");
  const b = dc.getBoundingClientRect();
  pop.style.top = (b.bottom + 4) + "px";
  pop.style.left = Math.max(12, Math.min(b.right - 440, innerWidth - 452)) + "px";
}

function labTopChip() {
  const chip = $("#lab-chip");
  if (!chip) return;
  const r = labRow(LAB.board, LAB.sel.model, LAB.sel.sym);
  chip.innerHTML = LAB.refused ? `${esc(LAB.sel.sym)} · REFUSED` : labDataChip(LAB.sel.sym, LAB.inst, LAB.inst && LAB.audit.get(LAB.inst.id), r);
  chip.title = LAB.tag.note;
}

/* ---- paint ---- */

function labPaint() {
  const synth = LAB.tag.synthetic, b = LAB.board;
  const s = $("#lab-synth");
  if (s) { s.hidden = !synth; s.textContent = synth ? `SYNTHETIC PRICES · ${LAB.tag.note}` : ""; }
  labTopChip();
  const tag = $("#lab-tag");
  if (tag) {
    tag.className = `lab-tag ${synth ? "bad" : ""}`;
    tag.textContent = synth ? "SYNTHETIC · NOT REAL PRICES" : "SAVED RUNS · LOCAL STORE";
    tag.title = LAB.tag.note;
  }
  const sb = $("#sb-lab");
  if (sb) sb.textContent = labStatusText(b, synth, LAB.models);
  $("#lab-mcount").textContent = `${LAB.models.length} FILES`;
  $("#lab-mlist").innerHTML = labModelsHtml(LAB.models, b, LAB.sel, LAB.drafts, labCols());
  $("#lab-ledger").innerHTML = labLedgerHtml(b, LAB.sel, LAB.models, labRbRes(), labCols());
  const f = { filter: LAB.lbf, pins: LAB.panes.pins || [], id: LAB.inst && LAB.inst.id, refused: !!LAB.refused };
  $("#lab-lb").innerHTML = labBoardHtml(b, LAB.sel, LAB.models, f);
  $("#lab-lbseg").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x.dataset.f === LAB.lbf));
  const shown = labBoardRows(b, LAB.sel, f), n = new Set(shown.map((r) => r.symbol)).size;
  $("#lab-lbm").title = `${shown.length} rows${n > 1 ? `; ${n} symbols, each deflated at its own trial count and ranked within its own group: a DSR on a lightly searched symbol is not comparable with one on a heavily searched symbol` : ""}`;
  const split = (labRow(b, LAB.sel.model, LAB.sel.sym) || ((b || {}).rows || [])[0] || {}).split || LAB.split;
  $("#lab-lbt").textContent = `LEADERBOARD · TEST ${String(split).slice(0, 4)}→`;
  $("#lab-prov").innerHTML = iM(LAB.prov, "LAB GATE");
  labStrip();
  labWireRows();
}

function labSelect(model, sym) {
  if (LAB.arm && LAB.arm.key !== labRbKey(model, sym)) labRbDisarm();
  LAB.sel = { model, sym };
  const m = LAB.models.find((x) => x.name === model);
  const code = m ? (Object.hasOwn(LAB.drafts, model) ? LAB.drafts[model] : m.code) : "";
  const ta = $("#lab-code");
  if (!ta) return;
  if (ta.value !== code) { ta.value = code; ta.scrollTop = 0; }
  ta.disabled = !m;
  labGutter(code);
  labFname();
  const hyp = $("#lab-hyp");
  hyp.className = `hyp ${m && m.hypothesis ? "" : "none"}`;
  hyp.innerHTML = `<label>HYPOTHESIS</label>${m && m.hypothesis ? esc(m.hypothesis)
    : "none written. Add a '# hypothesis:' line saying what should happen; RUN refuses without one."}`;
  const lint = [...((m && m.lint) || []), ...labHypLint(m && m.hypothesis, LAB.inst)];
  const le = $("#lab-lint");
  le.hidden = !lint.length;
  le.innerHTML = lint.map((w) => `<div>▸ ${esc(w)}</div>`).join("")
    + (lint.length && Object.hasOwn(LAB.drafts, model) ? `<div class="faint">checked on the saved version; SAVE to re-check</div>` : "");
  labPaint();
  labPaintResult();
  labRbPaint();
  labRbLoad(model, sym, false);
}

function labPaintResult() {
  const model = LAB.sel.model, sym = LAB.sel.sym, ref = !!LAB.refused;
  const m = LAB.models.find((x) => x.name === model);
  const r = ref ? null : labRow(LAB.board, model, sym), stale = labStale(m, r);
  const rf = $("#lab-refuse");
  if (!rf) return;
  rf.hidden = !ref;
  rf.innerHTML = ref ? `<b>${esc(sym)} REFUSED</b><span>The Lab would not read it, so nothing ran and nothing was counted:</span><code>${esc(LAB.refused.error)}</code>
    <span>A ticker the Lab takes: NIFTY, RELIANCE, AAPL, ^GSPC, BTC-USD, GC=F, EURUSD=X, or a qualified NSE:INFY / US:INFY.</span>` : "";
  $("#lab-tabs").querySelectorAll("button").forEach((b) => { b.disabled = ref; });
  labTabSet();
  const ccy = (LAB.inst && LAB.inst.currency) || (r && r.currency) || "";
  $("#lab-eq-t").innerHTML = `EQUITY · ${labOne(ccy)} START${ccy ? ` (${esc(ccy)})` : ""} · LONG/FLAT · ${r ? esc(labCostShort(r.costs)) : LAB.costs === "flat" ? "FLAT 5 + 5 BPS A SIDE" : "MARKET COSTS"} · NEXT-DAY FILLS`;
  $("#lab-eq-t").title = r && r.costs ? r.costs.name : "";
  labPaintKv(r, stale);
  $("#lab-sub").innerHTML = r ? labStressHtml(r) + labYearsHtml(r) : `<div class="empty">Not run on ${esc(sym)} yet.</div>`;
  labPaintRegimes(r);
  $("#lab-pipe-m").textContent = model ? `${labName(model).toUpperCase()} · ${sym}` : "—";
  $("#lab-pipe").innerHTML = labPipeHtml(r, stale);
  const pr = $("#lab-promote");
  if (pr) { const ok = !!(r && r.passes && !stale && !LAB.tag.synthetic); pr.disabled = !ok; pr.title = ok ? "Freeze this run as a paper forward run (FWD)" : "Only a run whose gate reads PASS can be promoted"; }
  $("#lab-why").innerHTML = ref ? `<b>Not run on ${esc(sym)}.</b> The Lab refused the symbol; nothing was counted.`
    : labWhyHtml(r, sym, LAB.tag.synthetic || !!(r && r.data && r.data.synthetic), stale);
  labCurves(r);
}

function labPaintKv(r, stale) {
  const idx = !!LAB.inst && LAB.inst.kind === "index";
  if (stale === undefined) stale = labStale(LAB.models.find((x) => x.name === LAB.sel.model), r);
  $("#lab-kv-idx").textContent = idx ? "INDEX" : "SERIES";
  $("#lab-kvseg").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x.dataset.v === LAB.kv));
  const cap = $("#lab-kvcap");
  cap.innerHTML = labKvCaption(r, LAB.inst, LAB.kv, LAB.costs);
  cap.title = cap.textContent;
  const box = $("#lab-kvs");
  const tr = LAB.kv === "tradable" && r && r.tradable && r.tradable.available;
  box.className = `kvs${LAB.kv === "tradable" && !tr ? " tr" : ""}`;
  box.innerHTML = LAB.kv === "tradable" ? labTradableHtml(r, LAB.inst) : labKvHtml(r, stale);
}

function labPaintRegimes(r) {
  const t = $("#lab-rg-t");
  if (!t) return;
  const full = r && (LAB.full.get(r.id) || LAB.curves.get(r.id));
  const rg = full && full.regimes;
  const mk = (rg && rg.market) || (LAB.inst && LAB.inst.market) || "";
  t.textContent = rg && !rg.registry ? `REGIMES · NO DATED RULES FOR ${mk}` : `REGIMES · ${rg ? `${rg.registry.toUpperCase()} ` : ""}DATED RULES`;
  const synth = r && r.data && r.data.synthetic;
  $("#lab-rg-m").innerHTML = synth ? `<span class="down">SYNTHETIC</span>` : rg ? `${(rg.rows || []).length} SPAN${(rg.rows || []).length === 1 ? "" : "S"}` : "";
  $("#lab-rg").innerHTML = r && !full ? `<div class="ft">reading the run's regime table…</div>` : labRegimesHtml(rg, r, LAB.inst);
}

async function labCurves(r) {
  if (!r) return labDraw(null);
  let c = LAB.curves.get(r.id);
  const still = () => { const now = labRow(LAB.board, LAB.sel.model, LAB.sel.sym); return now && now.id === r.id && $("#lab-chart"); };
  if (!c) {
    labDraw(r, null, "LOADING CURVES");
    try {
      c = await getJSON(`/api/lab/curves/${encodeURIComponent(r.id)}`);
    } catch (e) {
      if (still()) labDraw(r, null, "CURVES DID NOT LOAD");
      labMsg(`the equity curve did not load: ${e.message}`, "bad");
      return;
    }
    LAB.curves.set(r.id, c);
    if (LAB.curves.size > 48) LAB.curves.delete(LAB.curves.keys().next().value);
  }
  if (still()) { labDraw(r, c); labPaintRegimes(r); }
}

function labDraw(r, c, note = "") {
  const host = $("#lab-chart");
  if (!host) return;
  const none = $("#lab-nochart");
  const say = LAB.refused ? `${LAB.sel.sym} REFUSED · NOTHING RAN` : !r ? (LAB.sel.model ? `NOT RUN ON ${LAB.sel.sym} · PRESS RUN` : "NO MODEL SELECTED") : c ? "" : note || "NO CURVES";
  none.hidden = !say;
  none.textContent = say;
  if (!LAB.chart) {
    LAB.chart = mkChart(host, {
      rightPriceScale: { ...chartTheme.rightPriceScale, mode: 1 },
      timeScale: { ...chartTheme.timeScale, timeVisible: false },
    });
    LAB.sH = LAB.chart.addSeries(LWC.LineSeries, { color: "#63605a", lineWidth: 1, priceLineVisible: false, lastValueVisible: true });
    LAB.sM = LAB.chart.addSeries(LWC.LineSeries, { color: "#ffa62b", lineWidth: 2, priceLineVisible: false, lastValueVisible: true });
    LAB.chart.timeScale().subscribeVisibleTimeRangeChange(labSplit);
    const ro = new ResizeObserver(labSplit);
    ro.observe(host);
    onTeardown(() => { ro.disconnect(); LAB.chart = LAB.sM = LAB.sH = LAB.cur = null; });
  }
  const pts = (a) => (a || []).filter(([, v]) => labNum(v) && v > 0).map(([t, v]) => ({ time: t, value: v }));
  const eq = c ? pts(c.equity) : [];
  LAB.cur = r && eq.length ? { split: r.split, eq } : null;
  LAB.sH.setData(c ? pts(c.hold_equity) : []);
  LAB.sM.setData(eq);
  if (eq.length) LAB.chart.timeScale().fitContent();
  const synth = LAB.tag.synthetic || !!(c && c.data && c.data.synthetic);
  $("#lab-range").innerHTML = eq.length ? `${esc(eq[0].time)} → ${esc(eq[eq.length - 1].time)} · LOG SCALE${
    synth ? ` · <span class="down">SYNTHETIC</span>` : ""}` : esc(note) || "—";
  requestAnimationFrame(labSplit);
}

function labSplit() {
  const line = $("#lab-split"), lbl = $("#lab-split-l");
  if (!line || !lbl) return;
  let x = null;
  if (LAB.chart && LAB.cur) {
    const p = LAB.cur.eq.find((q) => q.time >= LAB.cur.split);
    if (p) x = LAB.chart.timeScale().timeToCoordinate(p.time);
  }
  const ok = x !== null && x !== undefined;
  line.style.display = lbl.style.display = ok ? "" : "none";
  if (ok) { line.style.left = x + "px"; lbl.style.left = (x - 44) + "px"; }
}

/* ---- save, run, new model ---- */

async function labSaveCore(name) {
  const code = Object.hasOwn(LAB.drafts, name) ? LAB.drafts[name] : $("#lab-code").value;
  const r = await postJSON(`/api/lab/models/${encodeURIComponent(name)}`, { code }, "PUT");
  const i = LAB.models.findIndex((m) => m.name === name);
  if (i >= 0) LAB.models[i] = r.model; else LAB.models.push(r.model);
  delete LAB.drafts[name];
  labTake(r);
  return r.model;
}

async function labSave() {
  const name = LAB.sel.model;
  if (!name || LAB.busy) return;
  labBusy(true, `saving models/${name}.shn`);
  let msg, kind = "";
  try {
    const m = await labSaveCore(name);
    msg = `saved models/${name}.shn`;
    if (!m.hypothesis) { msg += " · it has no hypothesis line, so RUN will refuse it"; kind = "warn"; }
  } catch (e) {
    msg = `not saved: ${e.message}`;
    kind = "bad";
  }
  labBusy(false);
  if (!$("#lab-code")) return;
  labSelect(LAB.sel.model, LAB.sel.sym);
  labMsg(msg, kind);
}

function labOffer(rs) {
  const r = (rs || []).find((x) => x && x.split_offer);
  return r ? { sym: r.symbol, at: r.split_offer } : null;
}

/* A model whose header writes "# bars: 1m" is a minute-bar model: the daily RUN and ROBUST
   would ignore that header, score it on daily bars and count the trial. */
function labMinuteOf(name) {
  const code = Object.hasOwn(LAB.drafts, name) ? LAB.drafts[name] : (LAB.models.find((x) => x.name === name) || {}).code;
  return s5BarsOf(code);
}

async function labMinuteRefuse(name) {
  const b = labMinuteOf(name);
  if (!b) return false;
  if (Object.hasOwn(LAB.drafts, name)) {
    try { await labSaveCore(name); } catch (e) { labMsg(`not saved: ${e.message}`, "bad"); return true; }
    if (!$("#lab-code")) return true;
    labSelect(name, LAB.sel.sym);
  }
  labMsg(`not run: ${esc(name)} writes <b># bars: ${esc(b)}</b>, a minute-bar model. The daily Lab would score it on daily bars and count the trial. <button class="tb" id="lab-tomin">OPEN IN LAB · ${esc(b.toUpperCase())}</button>`, "warn", true);
  const btn = $("#lab-tomin");
  if (btn) btn.onclick = () => show("lab", { symbol: LAB.sel.sym || undefined, model: name, bars: b });
  return true;
}

async function labRun(all) {
  const name = LAB.sel.model;
  if (LAB.busy || (!all && !name) || LAB.refused) return;
  if (!all && await labMinuteRefuse(name)) return;
  const pins = (LAB.panes.pins || []).slice();
  const syms = all ? pins : labCols();
  if (!syms.length) { labMsg(all ? "nothing pinned: pin a symbol with + first" : "no symbol", "warn"); return; }
  labBusy(true, all ? `running every model on ${syms.map((s) => LAB.pinLabels[s] || s).join(", ")}` : `running ${name} on ${syms.join(" and ")}`);
  let msg = "", kind = "", offer = null;
  try {
    if (name && Object.hasOwn(LAB.drafts, name)) await labSaveCore(name);
    const body = { split: LAB.split, costs: LAB.costs };
    if (all) {
      const ran = new Set(), sk = [];
      for (let i = 0; i < syms.length; i += 4) {
        const r = await postJSON("/api/lab/run_all", { ...body, symbols: syms.slice(i, i + 4) });
        labTake(r);
        r.ran.forEach((x) => ran.add(x));
        sk.push(...(r.skipped || []));
      }
      msg = `ran ${ran.size} model${ran.size === 1 ? "" : "s"} on ${syms.length} pinned symbol${syms.length === 1 ? "" : "s"} · costs ${LAB.costs.toUpperCase()}`
        + (sk.length ? `; skipped ${sk.map((s) => `${s.model}: ${s.error}`).join("; ")}` : "");
      kind = sk.length ? "warn" : "";
    } else {
      const r = await postJSON("/api/lab/run", { ...body, model: name, symbols: syms });
      labTake(r);
      offer = labOffer(r.runs);
      const n = (r.runs || []).map((x) => `${x.symbol} N=${(x.trials || {}).n}`).join(", ");
      const tables = [...new Set((r.runs || []).map((x) => labCostShort(x.costs)))].join("; ");
      msg = `ran ${name} · counted in the ledger (${n}) · charged ${tables}`;
    }
    const left = Object.keys(LAB.drafts);
    if (left.length) { msg += ` · unsaved edits to ${left.join(", ")} were not run`; kind = "warn"; }
  } catch (e) {
    msg = `not run: ${e.message}`;
    kind = "bad";
  }
  labBusy(false);
  if (!$("#lab-code")) return;
  labSelect(LAB.sel.model, LAB.sel.sym);
  if (kind !== "bad") labRbLoad(LAB.sel.model, LAB.sel.sym, true);
  if (offer) labOfferMsg(msg, offer);
  else labMsg(msg, kind);
}

function labOfferMsg(msg, offer) {
  labMsg(`${esc(msg)} · <b>${esc(offer.sym)}</b> has too little history before ${esc(LAB.split)} to search on. <button class="tb" id="lab-offer">SPLIT AT ${esc(offer.at)}</button> leaves enough on both sides; a new split is a new trial.`, "warn", true);
  const b = $("#lab-offer");
  if (b) b.onclick = () => { LAB.split = offer.at; labMsg(`split ${offer.at} for the next RUN and ROBUST: a new trial on every symbol it runs`, "warn"); };
}

function labNewDraft(base = "model") {
  let k = 1, name = `${base}_${k}`;
  while (LAB.models.some((m) => m.name === name)) name = `${base}_${++k}`;
  LAB.models.push({ name, code: LAB_NEW, hypothesis: null, params: null, lint: [], draft: true });
  LAB.drafts[name] = LAB_NEW;
  labSelect(name, LAB.sel.sym);
  labMsg(`new model ${name} on ${LAB.sel.sym}: write the hypothesis for ${LAB.sel.sym} first, then SAVE`, "warn");
  const ta = $("#lab-code");
  if (ta) { ta.focus(); ta.setSelectionRange(14, 14); }
}

function labNewModel(tpl) {
  const code0 = typeof tpl === "string" ? tpl : LAB_NEW;
  const box = $("#lab-new");
  if (!box || box.querySelector("input")) return;
  box.innerHTML = `<input class="lab-newin" placeholder="name: a-z 0-9 _" maxlength="40" spellcheck="false">`;
  const inp = box.querySelector("input");
  const done = () => { box.textContent = "+ NEW MODEL"; };
  inp.focus();
  inp.addEventListener("blur", () => setTimeout(done, 0));
  inp.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Escape") return done();
    if (e.key !== "Enter") return;
    e.preventDefault();
    const name = inp.value.trim();
    if (!/^[a-z0-9_]{1,40}$/.test(name)) { labMsg("model name: 1 to 40 lowercase letters, digits or _", "bad"); return; }
    if (!LAB.models.some((m) => m.name === name)) {
      LAB.models.push({ name, code: code0, hypothesis: null, params: null, lint: [], draft: true });
      LAB.drafts[name] = code0;
    }
    done();
    labSelect(name, LAB.sel.sym);
    labMsg(`new model ${name}: write the hypothesis first, then SAVE`, "warn");
    const ta = $("#lab-code");
    ta.focus();
    ta.setSelectionRange(14, 14);
  });
}

/* ---------- LAB robustness: tab, ROBUST with a confirm, latest saved run ---------- */

const labRbKey = (m, s) => `${m}|${s}`;

function labRbState() {
  return LAB.rob.get(labRbKey(LAB.sel.model, LAB.sel.sym)) || null;
}

function labRbRes() {
  const st = labRbState();
  return st && st.res ? st.res : null;
}

function labRbTake(resp) {
  const res = resp.robustness;
  return { res, synthetic: !!resp.synthetic || !!((res && res.data) || {}).synthetic,
           note: resp.data_note || ((res && res.data) || {}).note || "", prov: resp.prov || null };
}

async function labRbLoad(model, sym, force) {
  if (!model || LAB.refused) return;
  const k = labRbKey(model, sym), had = LAB.rob.get(k);
  if (had && !force && (had.res || had.none || had.loading)) return;
  if (!had || !had.res) LAB.rob.set(k, { loading: true });
  if (labRbKey(LAB.sel.model, LAB.sel.sym) === k) labRbPaint();
  let next;
  try {
    next = labRbTake(await getJSON(`/api/lab/robustness/${encodeURIComponent(model)}/${encodeURIComponent(sym)}`));
  } catch (e) {
    next = /no robustness run/i.test(e.message) ? { none: true } : had && had.res ? had : { err: e.message };
  }
  LAB.rob.set(k, next);
  if (labRbKey(LAB.sel.model, LAB.sel.sym) === k && $("#lab-rb")) labRbPaint();
}

function labRbWire(view) {
  const root = view.querySelector(".lab"), tip = $("#lab-tip");
  root.addEventListener("mouseover", (ev) => {
    const t = ev.target.closest("[data-tip],[data-tip-k]");
    if (!t) { tip.style.display = "none"; return; }
    const k = t.dataset.tipK, txt = t.dataset.tip || (LAB_RB_TIPS[k] ? LAB_RB_TIPS[k](labRbRes()) : "");
    if (!txt) { tip.style.display = "none"; return; }
    tip.textContent = txt;
    tip.style.display = "block";
  });
  root.addEventListener("mousemove", (ev) => {
    if (tip.style.display !== "block") return;
    const w = tip.offsetWidth, h = tip.offsetHeight;
    let x = ev.clientX + 14, y = ev.clientY + 14;
    if (x + w > innerWidth - 6) x = ev.clientX - w - 12;
    if (y + h > innerHeight - 6) y = ev.clientY - h - 12;
    tip.style.left = x + "px"; tip.style.top = y + "px";
  });
  root.addEventListener("mouseleave", () => { tip.style.display = "none"; });
  root.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-robust]");
    if (b && !b.disabled) labRobust();
  });
  $("#lab-robust").onclick = () => labRobust();
  document.querySelectorAll("#lab-tabs button[data-tab]").forEach((b) => { b.onclick = () => labTab(b.dataset.tab); });
  let rz = 0;
  const ro = new ResizeObserver(() => {
    cancelAnimationFrame(rz);
    rz = requestAnimationFrame(() => { const e = labRbRes(); if (e && LAB.tab === "rb" && $("#lab-rb")) labRbDraw(e, true); });
  });
  ro.observe($("#lab-rb"));
  onTeardown(() => { ro.disconnect(); labRbDispose(); labRbDisarm(); });
  labTabSet();
}

function labTabSet() {
  document.querySelectorAll("#lab-tabs button[data-tab]").forEach((b) => b.classList.toggle("on", b.dataset.tab === LAB.tab));
  const eq = $("#lab-eq"), rb = $("#lab-rb"), root = $(".lab");
  if (!eq || !rb) return;
  eq.hidden = LAB.tab !== "eq" || !!LAB.refused;
  rb.hidden = LAB.tab !== "rb" || !!LAB.refused;
  root.classList.toggle("rbt", LAB.tab === "rb");
  if (LAB.tab !== "rb" || LAB.refused) labRbDispose();
}

function labTab(t) {
  if (t === LAB.tab) return;
  LAB.tab = t;
  labTabSet();
  if (t === "rb") {
    labRbPaint();
    labRbLoad(LAB.sel.model, LAB.sel.sym, true);
  } else {
    requestAnimationFrame(labSplit);
  }
}

function labRbDispose() {
  if (LAB.v3) { try { LAB.v3.dispose(); } catch {} LAB.v3 = null; }
  if (LAB.wfChart) { try { LAB.wfChart.remove(); } catch {} LAB.wfChart = null; }
}

function labRbPaint() {
  if (!$("#lab-rb")) return;
  const st = labRbState(), e = st && st.res ? st.res : null;
  const m = LAB.models.find((x) => x.name === LAB.sel.model), stale = !!e && labStale(m, e);
  const synth = !!(st && st.synthetic);
  $("#lab-ledger").innerHTML = labLedgerHtml(LAB.board, LAB.sel, LAB.models, e, labCols());
  const fn = labFunnelHtml(e, stale, LAB.sel);
  $("#lab-fn-m").innerHTML = fn.meta + (e && st.prov ? ` ${iM(st.prov, "ROBUSTNESS")}` : "");
  $("#lab-fn").innerHTML = LAB.refused ? `<div class="fn-empty">Nothing to check: ${esc(LAB.sel.sym)} never loaded.</div>` : fn.body;
  const vd = $("#lab-vd");
  vd.hidden = !e;
  vd.innerHTML = labRbVerdictHtml(e, stale);
  $("#lab-tm").innerHTML = LAB.refused ? "REFUSED · NOTHING RAN" : st && st.loading ? "READING THE LATEST ROBUSTNESS RUN" : labRbMeta(e, synth, stale);
  labRbArmLabel();
  if (LAB.tab !== "rb" || LAB.refused) return;
  labRbDispose();
  const host = $("#lab-rb");
  if (!e) {
    host.innerHTML = labRbEmptyHtml(st, LAB.sel);
    labRbArmLabel();
    if (LAB.busy) host.querySelectorAll(".lab-robust").forEach((b) => { b.disabled = true; });
    return;
  }
  const want = LAB.cross && e.cross && e.cross.symbol !== LAB.cross ? LAB.cross : null;
  host.innerHTML = labRbHtml(e, { dim: LAB.dim, show3: LAB.show3, stale, synthetic: synth, note: st.note,
                                  cross: want, crossRow: want ? labRow(LAB.board, e.model, want) : null });
  host.querySelectorAll("#lab-dim button").forEach((b) => {
    b.onclick = () => { if (b.disabled || LAB.dim === b.dataset.d) return; LAB.dim = b.dataset.d; labRbPaint(); };
  });
  const t3 = host.querySelector("#lab-v3 .v3-t button");
  if (t3) t3.onclick = () => { LAB.show3 = !LAB.show3; labRbPaint(); };
  labPanesApply();
  labRbDraw(e, false);
}

function labRbSvg(sel, fn) {
  const el = $(sel);
  if (!el) return;
  const W = Math.max(10, el.clientWidth), H = Math.max(10, el.clientHeight);
  el.innerHTML = fn(W, H);
}

function labRbDraw(e, resize) {
  const g = e.grid;
  if (g && LAB.dim === "2d") {
    const lim = labMapLim(g);
    labRbSvg("#lab-hm-b", (W, H) => labHeatSvg(W, H, g.build_sharpe, "build", g, lim));
    labRbSvg("#lab-hm-t", (W, H) => labHeatSvg(W, H, g.test_sharpe, "test", g, lim));
  }
  if (e.trade_mc && e.trade_mc.equity && $("#lab-mc-c")) {
    labRbSvg("#lab-mc-c", (W, H) => labMcSvg(e.trade_mc, W, H, e.currency));
    labRbSvg("#lab-mc-d", (W) => labDdSvg(e.trade_mc, W));
  }
  if ($("#lab-re-c")) labRbSvg("#lab-re-c", (W, H) => labReSvg(e.random_entry, W, H));
  if ($("#lab-jt-c")) labRbSvg("#lab-jt-c", (W, H) => labJtSvg(e, W, H));
  if ($("#lab-pbo-c")) labRbSvg("#lab-pbo-c", (W, H) => labPboSvg(e.pbo, W, H));
  if (resize) return;
  if (g && LAB.dim === "3d") labRbMount3d(g);
  labRbWfChart(e);
}

function labRbMount3d(g) {
  const host = $("#lab-v3h");
  if (!host) return;
  if (!window.Viz3D || !window.Viz3D.mountSharpeSurface) {
    host.innerHTML = `<div class="na" style="height:100%;align-items:center">3D module not loaded</div>`;
    setTimeout(() => { if (window.Viz3D && LAB.tab === "rb" && LAB.dim === "3d" && $("#lab-v3h")) labRbPaint(); }, 300);
    return;
  }
  const T = (M) => g.ys.map((_, j) => g.xs.map((_, i) => M[i][j]));
  const surfaces = [{ grid: T(g.build_sharpe), solid: true }];
  if (LAB.show3) surfaces.push({ grid: T(g.test_sharpe), solid: false });
  LAB.v3 = window.Viz3D.mountSharpeSurface(host, {
    xs: g.xs, zs: g.ys, surfaces, xLabel: g.x.toUpperCase(), zLabel: g.y.toUpperCase(),
    marks: [{ i: g.default.i, j: g.default.j, color: 0xffa62b, label: "AS WRITTEN" },
            { i: g.peak.i, j: g.peak.j, color: 0x5fa8dc, label: "BUILD PEAK" }],
  });
}

function labRbWfChart(e) {
  const host = $("#lab-wfc"), d = (((e.walk_forward || {}).rolling) || {}).default;
  if (!host || !d) return;
  LAB.wfChart = LWC.createChart(host, {
    autoSize: true,
    layout: { background: { type: "solid", color: "transparent" }, textColor: "#63605a", fontSize: 9, fontFamily: "'SF Mono', ui-monospace, Menlo, monospace", attributionLogo: false },
    grid: { vertLines: { visible: false }, horzLines: { color: "rgba(255,255,255,0.035)" } },
    rightPriceScale: { visible: false, mode: 1, scaleMargins: { top: 0.22, bottom: 0.04 } },
    timeScale: { borderVisible: false, fixLeftEdge: true, fixRightEdge: true },
    crosshair: { vertLine: { color: "rgba(240,168,38,0.45)", labelBackgroundColor: "#3a2c0c" }, horzLine: { visible: false, labelVisible: false } },
    handleScroll: false, handleScale: false,
  });
  const pts = (a) => (a || []).filter(([, v]) => labNum(v) && v > 0).map(([t, v]) => ({ time: t, value: v }));
  const hold = pts(d.hold_equity);
  if (hold.length) {
    LAB.wfChart.addSeries(LWC.LineSeries, { color: "#63605a", lineWidth: 1, priceLineVisible: false, lastValueVisible: false }).setData(hold);
  }
  LAB.wfChart.addSeries(LWC.LineSeries, { color: "#ffa62b", lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }).setData(pts(d.equity));
  LAB.wfChart.timeScale().fitContent();
}

function labRbArmLabel() {
  const key = labRbKey(LAB.sel.model, LAB.sel.sym), on = !!LAB.arm && LAB.arm.key === key;
  document.querySelectorAll(".lab .lab-robust").forEach((b) => {
    b.classList.toggle("arm", on);
    b.textContent = on ? "CONFIRM ROBUST" : "ROBUST";
    b.disabled = LAB.busy || !LAB.sel.model || !!LAB.refused;
  });
  const run = $("#lab-run");
  if (run) run.disabled = LAB.busy || !!LAB.refused;
}

function labRbDisarm() {
  if (!LAB.arm) return;
  clearTimeout(LAB.arm.timer);
  const said = LAB.arm.text;
  LAB.arm = null;
  const msg = $("#lab-msg");
  if (msg && msg.textContent === said) labMsg("");
  labRbArmLabel();
}

async function labRobust() {
  const name = LAB.sel.model, sym = LAB.sel.sym, key = labRbKey(name, sym);
  if (!name || LAB.busy || LAB.refused) return;
  if (await labMinuteRefuse(name)) { labRbDisarm(); return; }
  if (!LAB.arm || LAB.arm.key !== key || Object.hasOwn(LAB.drafts, name)) {
    labRbDisarm();
    if (Object.hasOwn(LAB.drafts, name)) {
      labBusy(true, `saving models/${name}.shn`);
      try { await labSaveCore(name); } catch (e) { labBusy(false); labMsg(`not saved: ${e.message}`, "bad"); return; }
      labBusy(false);
      if (!$("#lab-code")) return;
      labSelect(name, sym);
    }
    const m = LAB.models.find((x) => x.name === name);
    const text = `${labRbPlan(m, sym, LAB.cross).text} Costs ${LAB.costs.toUpperCase()}.`;
    LAB.arm = { key, text, timer: setTimeout(labRbDisarm, 15000) };
    labMsg(text, "warn");
    labRbArmLabel();
    return;
  }
  labRbDisarm();
  labBusy(true, `robustness: searching ${name} on ${sym}, then the cross-check ${LAB.cross || ""}`);
  let msg = "", kind = "";
  try {
    const r = await postJSON("/api/lab/robustness", { model: name, symbol: sym, cross: LAB.cross || null,
                                                       split: LAB.split, costs: LAB.costs });
    const got = labRbTake(r), res = got.res;
    LAB.rob.set(labRbKey(res.model, res.symbol), got);
    labTake(await getJSON("/api/lab/board"));
    const ta = res.trials_added || {}, own = ta[res.symbol] || {};
    const other = Object.keys(ta).filter((s) => s !== res.symbol)
      .map((s) => `+${ta[s].after - ta[s].before} on ${s}`).join(", ");
    msg = `robustness on ${res.symbol}: ${res.verdict} · +${own.after - own.before} trials on ${res.symbol}`
      + `${other ? `, ${other}` : ""} · ${labNum((res.seconds || {}).total) ? res.seconds.total.toFixed(2) : "—"} s`;
    if (got.synthetic) { msg += " · synthetic prices"; kind = "warn"; }
  } catch (e) {
    msg = `robustness not run: ${e.message}`;
    kind = "bad";
  }
  labBusy(false);
  if (!$("#lab-code")) return;
  LAB.tab = "rb";
  labTabSet();
  labSelect(LAB.sel.model, LAB.sel.sym);
  labMsg(msg, kind);
}

/* ---- command verbs: LAB SYM [model] [vs SYM], ROBUST, RUN / RUN ALL, and the old BT/WF/MC/BTL/SWARM ---- */

function labCommand(args, o = {}) {
  args = [...(args || [])];
  let bars = null;
  const bi = args.findIndex((t) => /^--bars(=|$)/i.test(t));
  if (bi >= 0) {
    const eq = String(args[bi]).split("=")[1];
    bars = String(eq || args[bi + 1] || "").toLowerCase();
    args.splice(bi, eq ? 1 : 2);
    if (!s5BarsOk(bars, LI.bars)) { toast(`--bars takes ${["1d", ...(LI.bars.length ? LI.bars : S5_BARS.slice(1))].join(", ")} (got "${bars}")`, "err"); return null; }
  }
  const p = labParseCmd(args, LAB.models);
  const inMin = state.view === "lab" && !!$("#li-root");
  if (bars && bars !== (inMin ? LAB.bars : "1d")) {
    show("lab", { symbol: p.symbol || undefined, model: p.model, bars });
    return p;
  }
  if (inMin) {
    if (!p.symbol) { if (p.model) liSelect(p.model); return p; }
    show("lab", { symbol: p.symbol, model: p.model, bars: LAB.bars });
    return p;
  }
  if (state.view === "lab" && $("#lab-code")) {
    if (p.symbol) {
      labSetSym(p.symbol, { model: p.model, cross: p.cross }).then(() => { if (o.robust && LAB.sel.model) labRobust(); });
      return p;
    }
    const go = async () => {
      if (p.cross) await labSetCross(p.cross);
      if (p.model) { const m = await labResolveModel(p.model); if (m) labSelect(m, LAB.sel.sym); }
      if (o.robust && LAB.sel.model) labRobust();
    };
    go();
    return p;
  }
  show("lab", { symbol: p.symbol || undefined, model: p.model, cross: p.cross, robust: !!o.robust });
  return p;
}

function labRunCmd(args) {
  if (state.view === "lab" && $("#li-root")) { liRun(); return; }
  if (state.view === "optlab" && $("#ol-root")) { olRun(); return; }
  if (state.view !== "lab" || !$("#lab-code")) { toast("RUN works in the Lab: type LAB first", "err"); return; }
  labRun((args || []).some((t) => /^all$/i.test(t)));
}

function labMoved(cmd, args) {
  toast(`${cmd.toUpperCase()} has moved to the Lab: models are scored there with the gate, and ROBUST does the walk-forward, Monte Carlo and settings search. The rule builder stays as BLD.`);
  labCommand(args);
}
/* ---- end command verbs ---- */

/* ---------- STAGE 5: OPT LAB (options lab), LAB on minute bars, FWD (paper forward runs).
   Every figure comes from the API; anything non-finite prints as "—". ---------- */

const S5_LIFT_START = true;
const S5_MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const s5ok = (v) => v !== null && v !== undefined && v !== "" && typeof v !== "boolean" && Number.isFinite(+v);
const s5sg = (v, sign) => (v < 0 ? "−" : sign && v > 0 ? "+" : "");
const s5f = (v, d = 2, sign = false) => (s5ok(v) ? s5sg(+v, sign) + Math.abs(+v).toFixed(d) : "—");
const s5glyph = (ccy) => LAB_GLYPH[ccy] || (ccy ? `${ccy} ` : "");
const s5money = (v, ccy, sign = false) => (s5ok(v)
  ? s5sg(+v, sign) + s5glyph(ccy) + Math.round(Math.abs(+v)).toLocaleString(ccy === "INR" ? "en-IN" : "en-US") : "—");
const s5pct = (v, d = 1, sign = false) => (s5ok(v) ? s5sg(+v, sign) + Math.abs(v * 100).toFixed(d) + "%" : "—");
const s5cls = (v) => (!s5ok(v) ? "" : v < 0 ? "neg" : v > 0 ? "pos" : "");
const s5ord = (n) => { const r = Math.round(n), s = ["th", "st", "nd", "rd"], v = r % 100; return r + (s[(v - 20) % 10] || s[v] || s[0]); };
const s5dmy = (iso) => { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || "")); return m ? `${m[3]}-${S5_MON[+m[2] - 1]}-${m[1]}` : "—"; };
const s5name = (m) => String(m || "").replace(/^\d+_/, "").replace(/_/g, " ");

function s5k(v, ccy) {
  if (!s5ok(v)) return "—";
  const a = Math.abs(v), g = s5glyph(ccy), sg = v < 0 ? "−" : "";
  const u = ccy === "INR" ? [[1e7, "Cr"], [1e5, "L"], [1e3, "k"]] : [[1e9, "B"], [1e6, "M"], [1e3, "k"]];
  const hit = u.find(([d]) => a >= d);
  return sg + g + (hit ? (a / hit[0]).toFixed(hit[1] === "k" ? 0 : 1) + hit[1] : String(Math.round(a)));
}

function s5scale(d0, d1, r0, r1) { return (v) => r0 + ((v - d0) / ((d1 - d0) || 1)) * (r1 - r0); }

function s5ticks(lo, hi, n = 4) {
  const span = hi - lo || 1, mag = 10 ** Math.floor(Math.log10(span / n));
  const st = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n + 1) || span / n;
  const out = [];
  for (let v = Math.ceil(lo / st) * st; v <= hi + 1e-9; v += st) out.push(+v.toFixed(10));
  return out;
}

function s5spark(vals, now) {
  const v = vals.filter(Number.isFinite);
  if (v.length < 2) return "";
  const lo = Math.min(...v), hi = Math.max(...v), W = 100, H = 16;
  const x = (i) => (i / (vals.length - 1)) * W, y = (a) => H - 1 - ((a - lo) / ((hi - lo) || 1)) * (H - 2);
  const d = vals.map((a, i) => (Number.isFinite(a) ? `${i ? "L" : "M"}${x(i).toFixed(1)},${y(a).toFixed(1)}` : "")).join("");
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><path d="${d}" fill="none" stroke="#63605a" stroke-width="1" vector-effect="non-scaling-stroke"/><circle cx="${W}" cy="${y(now).toFixed(1)}" r="1.6" fill="#ffa62b"/></svg>`;
}

function s5heat(v, lim) {
  const t = Math.max(-1, Math.min(1, v / (lim || 1))), a = [0x1a, 0x1c, 0x20], c = t >= 0 ? [0x23, 0xd1, 0x8b] : [0xff, 0x5c, 0x5c];
  const u = Math.pow(Math.abs(t), 0.7);
  return `rgb(${a.map((x, k) => Math.round(x + (c[k] - x) * u * 0.85)).join(",")})`;
}

/* The last year of a daily series ending at its last finite value: the window, today's value
   and the share of the window at or below it. */
function s5window(dates, vals, days = 365) {
  let last = -1;
  for (let i = vals.length - 1; i >= 0; i--) if (s5ok(vals[i])) { last = i; break; }
  if (last < 0) return null;
  const end = Date.parse(dates[last]), from = end - days * 864e5, w = [];
  let first = null;
  for (let i = 0; i <= last; i++) {
    const t = Date.parse(dates[i]);
    if (t > from && s5ok(vals[i])) { w.push(+vals[i]); if (!first) first = dates[i]; }
  }
  const now = +vals[last];
  return { vals: w, now, date: dates[last], first, n: w.length, pct: (100 * w.filter((x) => x <= now).length) / w.length };
}

/* SABR rows per fitted expiry from the API's grid, each row cut to the k range that expiry
   quotes (the API's k_min/k_max), so the mesh never shows the model where the market has no
   price. Older responses without the range fall back to the quoted points. */
function s5Surface(S, maxDte = 100) {
  const be = ((S && S.grid) || {}).by_expiry || { k: [], dte: [], iv: [] };
  const fitted = ((S && S.expiries) || []).filter((e) => e.fit).sort((a, b) => a.t - b.t);
  const pts = (S && S.points) || [];
  const rng = {};
  pts.forEach((p) => { const r = rng[p.expiry] || (rng[p.expiry] = [Infinity, -Infinity]); r[0] = Math.min(r[0], p.k); r[1] = Math.max(r[1], p.k); });
  const xs = be.k || [];
  const named = Array.isArray(be.expiry) && be.expiry.length === (be.iv || []).length;
  const rows = (named ? be.expiry : fitted.map((e) => e.expiry)).map((ex, j) => {
    const e = fitted.find((x) => x.expiry === ex);
    if (!e) return null;
    const lo = s5ok((be.k_min || [])[j]) ? be.k_min[j] : s5ok(e.k_min) ? e.k_min : (rng[ex] || [Infinity])[0];
    const hi = s5ok((be.k_max || [])[j]) ? be.k_max[j] : s5ok(e.k_max) ? e.k_max : (rng[ex] || [0, -Infinity])[1];
    const iv = ((be.iv || [])[j] || []).map((v, i) => (s5ok(v) && xs[i] >= lo - 1e-9 && xs[i] <= hi + 1e-9 ? v * 100 : null));
    return { e, iv, lo, hi };
  }).filter((r) => r && r.iv.filter(s5ok).length >= 2).sort((a, b) => a.e.t - b.e.t);
  let front = rows.filter((r) => r.e.dte <= maxDte);
  if (front.length < 2) front = rows.slice(0, 2);
  const raw = front.map((r) => {
    const ps = pts.filter((p) => p.expiry === r.e.expiry);
    return { dte: r.e.dte, expiry: r.e.expiry, k: ps.map((p) => p.k), iv: ps.map((p) => p.iv * 100) };
  });
  return { xs, zs: front.map((r) => r.e.dte), mesh: front.map((r) => r.iv), raw, rows: front,
           fitted, refused: ((S && S.expiries) || []).filter((e) => !e.fit), beyond: rows.length - front.length };
}

const S5_FIGS = [["ATM IV · 30D", "atm_iv_30d", "%"], ["RISK REV · 25Δ", "rr25_30d", ""],
                 ["BUTTERFLY · 25Δ", "bf25_30d", ""], ["TERM · 60D−30D", "term_slope_30_60", ""]];

function s5Figs(H) {
  return S5_FIGS.map(([label, key, u]) => ({
    label, key, u, def: ((H && H.definitions) || {})[key] || "",
    w: H && Array.isArray(H[key]) ? s5window(H.dates || [], H[key].map((v) => (s5ok(v) ? v * 100 : null))) : null,
  }));
}

function s5FigsHtml(figs, why = "", wait = false) {
  return figs.map((x) => {
    if (wait) return `<div><span class="k">${x.label}</span><span class="v nd">···</span><span class="s s5-wait in">reading a year of history</span></div>`;
    if (!x.w) return `<div data-tip="${esc(x.def || why)}"><span class="k">${x.label}</span><span class="v nd">NO DATA</span><span class="s">${esc(why || x.def)}</span></div>`;
    return `<div data-tip="${esc(`${x.def} · percentile over ${x.w.n} sessions from ${x.w.first} to ${x.w.date}`)}"><span class="k">${x.label}</span>`
      + `<span class="v">${s5f(x.w.now, 2, x.key !== "atm_iv_30d")}${x.u}</span><span class="s">${s5ord(x.w.pct)} PCT · 1Y</span>${s5spark(x.w.vals, x.w.now)}</div>`;
  }).join("");
}

function s5SurfVerdict(figs) {
  const g = Object.fromEntries(figs.map((x) => [x.key, x.w]));
  const word = (p, hi, lo, mid) => (p >= 70 ? hi : p <= 30 ? lo : mid);
  const atm = g.atm_iv_30d, rr = g.rr25_30d, sl = g.term_slope_30_60, v = [];
  if (atm) v.push(`30-day vol is <b class="am">${word(atm.pct, "high", "low", "middling")}</b> for the year`);
  if (rr) v.push(rr.now < 0 ? `puts priced over calls, skew <b class="am">${word(rr.pct, "flatter", "steeper", "about usual")}</b>${rr.pct >= 70 || rr.pct <= 30 ? " than usual" : ""}` : "calls priced over puts");
  if (sl) v.push(sl.now < 0 ? `the curve is <b class="am">inverted</b> (60-day below 30-day)` : "the curve slopes up");
  return v.length ? v.join("; ").replace(/^./, (c) => c.toUpperCase()) + "." : "";
}

/* Today's position of an option model, picked from the day's quotes the way the runner picks
   them: expiry nearest the entry DTE, ATM = quoted strike nearest the forward, else by delta. */
function s5Legs(spec, S) {
  const st = spec.structure, s = spec.strikes || {}, sign = spec.side === "short" ? -1 : 1, want = (spec.entry || {}).dte;
  const ex = ((S && S.expiries) || []).filter((e) => e.dte >= 1 && s5ok(e.forward));
  if (!ex.length) return { error: "no expiry with a forward on this day" };
  const near = ex.reduce((a, e) => (Math.abs(e.dte - want) < Math.abs(a.dte - want) ? e : a));
  const P = (e, right) => (S.points || []).filter((p) => p.expiry === e.expiry && (!right || p.right === right));
  const close = (ps, f) => (ps.length ? ps.reduce((a, p) => (f(p) < f(a) ? p : a)).strike : null);
  const atm = (e) => close(P(e), (p) => Math.abs(p.strike - e.forward));
  const pick = (e, right, d, pts) => {
    const sg = right === "CE" ? 1 : -1;
    if (s.by === "points") return close(P(e, right), (p) => Math.abs(p.strike - (e.forward + sg * (pts || 0))));
    return close(P(e, right).filter((p) => s5ok(p.delta)), (p) => Math.abs(p.delta - sg * d));
  };
  const wing = (e, right, k) => {
    const sg = right === "CE" ? 1 : -1, ps = P(e, right).filter((p) => sg * (p.strike - k) > 0);
    if (s5ok(s.wing_points)) return close(ps, (p) => Math.abs(p.strike - (k + sg * s.wing_points)));
    return close(ps.filter((p) => s5ok(p.delta)), (p) => Math.abs(p.delta - sg * s.wing_delta));
  };
  const iv = (e, k, right) => { const ps = P(e).filter((p) => p.strike === k); const p = ps.find((q) => q.right === right) || ps[0]; return p ? p.iv : null; };
  const leg = (e, right, k, qty) => ({ expiry: e.expiry, right, strike: k, qty, dte: e.dte, forward: e.forward, iv: iv(e, k, right) });
  let legs = null;
  if (st === "straddle") { const k = atm(near); legs = k == null ? null : [leg(near, "CE", k, sign), leg(near, "PE", k, sign)]; }
  else if (st === "strangle" || st === "iron_condor") {
    const kc = pick(near, "CE", s.delta, s.points), kp = pick(near, "PE", s.delta, s.points);
    legs = kc == null || kp == null || kc <= kp ? null : [leg(near, "CE", kc, sign), leg(near, "PE", kp, sign)];
    if (legs && st === "iron_condor") {
      const wc = wing(near, "CE", kc), wp = wing(near, "PE", kp);
      legs = wc == null || wp == null ? null : [...legs, leg(near, "CE", wc, -sign), leg(near, "PE", wp, -sign)];
    }
  } else if (st === "vertical") {
    const r = s.right, k = pick(near, r, s.delta, s.points), w = k == null ? null : wing(near, r, k);
    legs = w == null ? null : [leg(near, r, k, sign), leg(near, r, w, -sign)];
  } else if (st === "calendar") {
    const far = ex.filter((e) => e.dte > near.dte);
    const x = far.length ? far.reduce((a, e) => (Math.abs(e.dte - s.far_dte) < Math.abs(a.dte - s.far_dte) ? e : a)) : null;
    const k = x ? atm(near) : null;
    legs = k == null ? null : [leg(near, s.right, k, -sign), leg(x, s.right, k, sign)];
  }
  if (!legs) return { error: `no ${st.replace("_", " ")} could be picked from the ${S.date} quotes` };
  const ks = [...new Set(legs.map((l) => l.strike))].map((k) => k.toLocaleString("en-US"));
  return { legs, expiry: near.expiry, dte: near.dte, forward: near.forward,
           desc: `${spec.side} ${st.replace("_", " ")} ${ks.join("/")}`.toUpperCase() };
}

function s5Days(dte) {
  const n = Math.max(0, Math.floor(dte));
  if (n <= 10) return Array.from({ length: n + 1 }, (_, i) => i);
  return [...new Set(Array.from({ length: 11 }, (_, i) => Math.round((i * n) / 10)))];
}

/* The newest run that matches: the API lists runs in file order (oldest first) and a new run
   is appended; ISO stamps compare as text, and a tie goes to the later entry. */
function s5Latest(runs, pred) {
  let best = null;
  (runs || []).forEach((r) => { if (pred(r) && (!best || String(r.ts || "") >= String(best.ts || ""))) best = r; });
  return best;
}

/* A stored minute-bar run with today's verdict: the list row is re-judged at the shared trial
   count, the stored record is not. Today's DSR, PASS and N replace the at-run ones, which are
   kept; a run with no saved returns to re-judge keeps its own and says so. */
function s5Rejudge(rec, hit) {
  if (!rec || !hit || !hit.trials) return rec;
  const at = { dsr: rec.dsr, passes: !!rec.passes, trials: rec.trials || {} };
  if (!s5ok(hit.dsr)) return { ...rec, at_run: { ...at, only: true } };
  return { ...rec, dsr: hit.dsr, passes: !!hit.passes, trials: hit.trials, at_run: at };
}

/* What the verdict line says about the gate when the stored words were written at an older
   trial count: today's count rules, the at-run words are named as such. */
function s5WhyNow(r) {
  const why = String(r.verdict || "").replace(/^[a-z ]+:\s*/i, "").replace(/\s*\[[^\]]*\]\s*$/, "");
  const A = r.at_run, n = (r.trials || {}).n, n0 = A && (A.trials || {}).n;
  if (!A || A.only || n === n0 || r.passes) return why;
  const keep = A.passes ? [] : why.split(/;\s*(?:and\s+)?/).filter((x) => x && !/sharpe does not survive/i.test(x));
  const dsr = s5ok(r.dsr) && r.dsr > 0.95 ? [] : [`the deflated Sharpe ${s5f(r.dsr, 2)} is under the 0.95 bar at today's ${n ?? "—"} trials (${s5f(A.dsr, 2)} at ${n0 ?? "—"} when run)`];
  return [...keep, ...dsr].join("; and ") || why;
}

const S5_BARS = ["1d", "1m", "5m", "15m", "30m"];
const s5BarsOk = (b, offered) => ["1d", ...((offered || []).length ? offered : S5_BARS.slice(1))].includes(String(b || "").toLowerCase());
const s5BarsOf = (code) => { const b = String(s5Directive(code, "bars") || "").toLowerCase(); return b && b !== "1d" ? b : null; };

function s5StratParts(r, ccy, atRun = false) {
  const b = r.build || {}, t = r.test || {};
  const sum = (a, k) => { const v = [b, t].map((x) => (x[a] || {})[k]).filter(s5ok); return v.length ? v.reduce((p, q) => p + q, 0) : null; };
  const trades = [b.trades, t.trades].filter(s5ok).reduce((p, q) => p + q, 0);
  const net = sum("close", "pnl"), sp = sum("spread", "pnl");
  const used = (r.fills || {}).used || {}, nAll = Object.values(used).reduce((p, q) => p + q, 0);
  const nAss = Object.entries(used).filter(([k]) => /^assumed/i.test(k)).reduce((p, [, v]) => p + v, 0);
  const yrs = (r.per_year || []).map((y) => y.return).filter(s5ok);
  const roc = yrs.length ? yrs.reduce((p, q) => p + q, 0) / yrs.length : null;
  const basis = ((r.trades || [])[0] || {}).capital_basis || "";
  const share = /(\d+(?:\.\d+)?)%\s+of the underlying notional/i.exec(basis);
  const bLbl = (/notional/i.test(basis) ? (share ? `ON ${share[1]}% OF NOTIONAL` : "ON NOTIONAL") : /premium/i.test(basis) ? "ON PREMIUM AT RISK"
    : /max loss/i.test(basis) ? "ON STATED MAX LOSS" : "BASIS NOT STATED") + (/^assumed/i.test(basis) ? " · ASSUMED BASIS" : "");
  const pass = r.gate === "PASS";
  const n = (r.trials || {}).n;
  const why = String(r.verdict || "").replace(/^[a-z ]+:\s*/i, "").replace(/\s*\[[^\]]*\]\s*$/, "");
  let said = "";
  if (s5ok(net)) {
    const spW = nAll && nAss === nAll ? "an assumed spread" : "the spread";
    said = net >= 0 ? `It made money on closing prices${s5ok(sp) ? (sp >= 0 ? ` and still does after ${spW}` : ` but not after ${spW}`) : ""}`
      : `It lost money on closing prices${s5ok(sp) && sp < net ? `, and more after ${spW}` : ""}`;
  }
  const ent = (r.spec || {}).entry || {}, entK = Object.keys(ent).filter((k) => ent[k] !== null && ent[k] !== undefined);
  const cal = entK.length > 0 && entK.every((k) => /^(dte|dte_tol|weekday)$/.test(k));
  const calWhat = [s5ok(ent.dte) ? `${ent.dte}${s5ok(ent.dte_tol) ? `±${ent.dte_tol}` : ""} days to expiry` : "", ent.weekday ? `on ${ent.weekday}` : ""].filter(Boolean).join(", ");
  const verdict = `<b class="${pass ? "ok" : "no"}">${pass ? (atRun ? "Passed the gate at the run." : "Passes the gate.") : "Not tradable yet."}</b> `
    + (said ? `${said}${pass ? "." : `, but ${s5Why(why, r, cal)}.`}` : esc(why));
  const row = (k, v, extra = "") => `<div class="r"><span>${k}</span><span>${v}${extra}</span></div>`;
  const money = (v) => `<span class="${s5cls(v)}">${s5money(v, ccy, true)}</span>`;
  const usedTip = Object.entries(used).map(([k, v]) => `${k}: ${v} fills`).join("\n");
  const kl = row(`TRADES · BUILD + TEST${r.data ? ` · ${esc(String(r.data.first).slice(0, 4))}→${esc(String(r.data.last).slice(0, 4))}` : ""}`, s5ok(trades) ? fmt.i(trades) : "—")
    + row("NET P&amp;L · 1 LOT · AT CLOSE", money(net))
    + row(`${nAss ? '<span class="lbl-assumed">ASSUMED</span>' : ""}WITH SPREAD`, money(sp))
    + row("SHARPE · TEST", s5f(r.test_sharpe, 2))
    + row(`DEFLATED SHARPE · ${esc(n ?? "—")} TRIAL${n === 1 ? "" : "S"}${atRun ? " AT RUN" : ""}`, `<span class="${s5ok(r.dsr) ? (r.dsr > 0.95 ? "pos" : "neg") : ""}">${s5f(r.dsr, 2)}</span>`,
      atRun ? `<small data-tip="${esc(`gate and deflated Sharpe as judged when this run was made${r.ts ? ` (${String(r.ts).slice(0, 16).replace("T", " ")})` : ""}; option runs are not re-judged as more trials are counted, so a later trial on ${r.label || "the instrument"} raises the bar without changing this figure`)}">ⓘ</small>` : "")
    + row("TIMING p · RANDOM ENTRY", `<span class="${r.timing_significant ? "pos" : ""}">${s5f(r.p_timing, 3)}</span>`,
      cal && !r.timing_significant ? `<small data-tip="${esc(`The rule enters on the calendar only (${calWhat}), so a random entry date with the same structure and exits is the same bet: like buy-and-hold in the daily Lab, it fails this test by design. ${(r.timing || {}).method || ""}`)}">CALENDAR RULE · FAILS BY DESIGN ⓘ</small>` : `<small data-tip="${esc((r.timing || {}).method || "")}">ⓘ</small>`)
    + row("MAX DRAWDOWN · TEST · 1 LOT", `<span class="neg">${s5money(((t.close || {}).max_drawdown), ccy)}</span>`)
    + row("RETURN ON CAPITAL", s5ok(roc) ? `${s5f(roc * 100, 1, true)}%/yr` : "—", `<small data-tip="${esc(basis || "the run names no capital basis")}">${bLbl} ⓘ</small>`)
    + `<div class="r"><span>SPREAD SOURCE</span><span class="txt" data-tip="${esc(usedTip)}">${!nAll ? "—" : nAss === nAll ? "assumed · no bid/ask stored" : nAss ? `partly measured · ${Math.round((100 * nAss) / nAll)}% assumed` : "measured"} ⓘ</span></div>`;
  const lines = [r.hypothesis ? `<span class="faint">${esc(r.hypothesis)}</span>` : "", esc(r.describe || ""),
    ...(r.assumptions || []).map((a) => (/assumed/i.test(a) ? `<span class="lbl-assumed">ASSUMED</span>${esc(a.replace(/^assumed:\s*/i, ""))}` : esc(a))),
    esc((r.costs || {}).name || ""), esc(`fills: ${((r.fills || {}).basis || []).join(" and ")}`),
    r.data ? esc(`data: ${r.data.first} → ${r.data.last}, ${r.data.sessions} sessions; split ${r.split}`) : ""].filter(Boolean);
  const spec = `<div class="hyp" style="cursor:pointer" id="ol-rules-h"><b>RULES ▸</b>written down before the run · click</div><div id="ol-rules-b" hidden>`
    + lines.map((x) => `<li>${x}</li>`).join("") + `</div>`;
  const eq = (r.trades || []).filter((x) => x.exit).sort((a, c) => (a.exit < c.exit ? -1 : a.exit > c.exit ? 1 : 0));
  let a = 0, c = 0;
  const curve = eq.map((x) => { a += s5ok(x.pnl_close) ? x.pnl_close : 0; c += s5ok(x.pnl_spread) ? x.pnl_spread : 0; return [x.exit, a, c]; });
  const spreadWord = !nAll ? "WITH SPREAD" : nAss === nAll ? "ASSUMED SPREAD" : nAss ? `SPREAD ${Math.round((100 * nAss) / nAll)}% ASSUMED` : "MEASURED SPREAD";
  return { verdict, kl, spec, curve, assumedSpread: nAss > 0, spreadWord, trades };
}

/* The API's rejection reasons, deflation first in the approved wording (only where the Sharpe
   sits at or under the luck bar: DSR <= 0.5); a calendar rule's timing failure is named as by
   design rather than read as a finding. */
function s5Why(why, r, cal) {
  const parts = String(why || "").split(/;\s*(?:and\s+)?/).map((x) => x.trim()).filter(Boolean);
  const n = (r.trials || {}).n, lbl = r.label || r.symbol || "";
  const out = [], tail = [];
  parts.forEach((x) => {
    if (/sharpe does not survive/i.test(x)) {
      const tr = `${esc(n ?? "—")} ${esc(lbl)} trial${n === 1 ? "" : "s"}`;
      out.unshift(!s5ok(r.dsr) || r.dsr < 0.05 ? `the Sharpe is nowhere near what the best of ${tr} scores by luck (DSR ${s5f(r.dsr, 2)})`
        : r.dsr <= 0.5 ? `the Sharpe is below what the best of ${tr} scores by luck (DSR ${s5f(r.dsr, 2)})`
        : `the Sharpe beats what the best of ${tr} scores by luck, but the deflated Sharpe ${s5f(r.dsr, 2)} is under the 0.95 bar`);
    }
    else if (/timing/i.test(x) && cal) tail.push("a calendar rule fails the random-entry timing test by design");
    else out.push(esc(x));
  });
  return [...out, ...tail].join("; ") || esc(why);
}

function s5GateRows(r) {
  const n = (r.trials || {}).n;
  return [
    { name: "deflated Sharpe > 0.95", pass: s5ok(r.dsr) && r.dsr > 0.95, why: `DSR ${s5f(r.dsr, 2)} at ${n ?? "—"} trials (${(r.trials || {}).source || ""})` },
    { name: "timing p < 0.05", pass: !!r.timing_significant, why: `p ${s5f(r.p_timing, 3)}: ${r.timing_method || ""}` },
    { name: "net after costs > 0", pass: s5ok((r.test || {}).total_return) && r.test.total_return > 0, why: `test return after costs ${s5pct((r.test || {}).total_return, 2, true)}; before costs ${s5pct(r.gross_test_return, 2, true)}` },
    { name: `test Sharpe > 0 (${String(r.split || "").slice(0, 4)}→)`, pass: s5ok(r.test_sharpe) && r.test_sharpe > 0, why: `test Sharpe ${s5f(r.test_sharpe, 2)}` },
  ];
}

function s5GateHtml(rows) {
  const ff = rows.findIndex((g) => !g.pass);
  return rows.map((g, i) => `<div class="g ${i === ff ? "stop" : ff >= 0 && i > ff ? "after" : ""}" data-tip="${esc(g.why)}"><span class="m ${g.pass ? "ok" : "no"}">${g.pass ? "✓" : "✗"}</span><span class="t">${esc(g.name)}</span><span>${i === ff ? '<span class="tag">STOPS HERE</span>' : ""}</span></div>`).join("");
}

function s5Directive(code, key) {
  const m = new RegExp(`^\\s*#\\s*${key}\\s*:\\s*(.*?)\\s*$`, "im").exec(String(code || ""));
  return m ? m[1].split("#")[0].trim() : null;
}

function s5SetDirective(code, key, val) {
  const re = new RegExp(`^[ \\t]*#[ \\t]*${key}[ \\t]*:.*$`, "im");
  if (val === null || val === undefined) return re.test(code) ? code.replace(new RegExp(`^[ \\t]*#[ \\t]*${key}[ \\t]*:.*(\\r?\\n)?`, "im"), "") : code;
  const line = `# ${key}: ${val}`;
  if (re.test(code)) return code.replace(re, line);
  const lines = String(code).split("\n");
  let i = 0;
  while (i < lines.length && /^\s*#/.test(lines[i])) i++;
  lines.splice(i, 0, line);
  return lines.join("\n");
}

const s5hm = (m) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
const s5min = (t) => { const m = /^(\d{1,2}):(\d{2})/.exec(String(t || "")); return m ? +m[1] * 60 + +m[2] : null; };

/* The chips a minute-bar model offers, read from its header: session filter, its own stop,
   a target in multiples of that stop, a time exit before the session's close. */
function s5Chips(code, settings, close) {
  const set = Object.fromEntries((settings || []).map((s) => [s.name, s.default]));
  String(code || "").split("\n").forEach((l) => { const m = /^\s*#\s*setting\s*:\s*(\w+)\s*=\s*([-\d.]+)/i.exec(l); if (m && !(m[1] in set)) set[m[1]] = +m[2]; });
  const num = (v) => (v === null ? null : s5ok(v) ? +v : s5ok(set[v]) ? +set[v] : null);
  const stopW = s5Directive(code, "stop"), stop = num(stopW && stopW.replace(/%$/, ""));
  const tgtW = s5Directive(code, "target"), tgt = num(tgtW && tgtW.replace(/%$/, ""));
  const exp = (s5Directive(code, "expiry") || "any").toLowerCase();
  const fa = s5Directive(code, "flat_after"), cm = s5min(close);
  const r = (x) => +x.toFixed(4);
  const target = [{ v: null, l: "NONE", on: !tgtW || tgt === 0 }];
  if (s5ok(stop) && stop > 0) [1, 2].forEach((m) => target.push({ v: r(stop * m), l: `${m}R`, on: s5ok(tgt) && Math.abs(tgt - stop * m) < 1e-9 }));
  if (tgtW && !target.some((x) => x.on)) target.push({ v: tgtW, l: `AS WRITTEN ${tgtW}`, on: true });
  const time = [{ v: null, l: "AT CLOSE", on: !fa }];
  if (cm !== null) [30, 10].forEach((d) => { const t = s5hm(cm - d); time.push({ v: t, l: t, on: fa === t }); });
  if (fa && !time.some((x) => x.on)) time.push({ v: fa, l: `AS WRITTEN ${fa}`, on: true });
  return {
    expiry: [{ v: "any", l: "ALL DAYS" }, { v: "skip", l: "SKIP EXPIRY DAYS" }, { v: "only", l: "EXPIRY DAYS ONLY" }].map((x) => ({ ...x, on: x.v === exp })),
    stop: stopW ? `${stopW}${s5ok(stop) && !s5ok(stopW) ? ` = ${stop}` : ""}%` : "NONE",
    target, time,
  };
}

function s5ChipsHtml(c) {
  const grp = (name, key, opts) => `<span class="cg"><span>${name}</span>${opts.map((o) => `<button data-k="${key}" data-v="${esc(o.v ?? "")}" class="${o.on ? "on" : ""}">${esc(o.l)}</button>`).join("")}</span>`;
  return grp("SESSIONS", "expiry", c.expiry)
    + `<span class="cg"><span>STOP</span><button class="fixed" data-tip="fixed in the model: edit the code to change it">${esc(c.stop)}</button></span>`
    + grp("TARGET", "target", c.target) + grp("TIME EXIT", "flat_after", c.time)
    + `<span class="cg-note" data-tip="every chip click edits the written model and runs it: one more trial in the ledger, and the deflated Sharpe uses the full count">EACH CLICK A COUNTED TRIAL ⓘ</span>`;
}

function s5FwdBand(row) {
  if (row.alarm === true) return /decay|below/i.test(row.verdict || "") ? ["below", "BELOW BAND"] : ["above", "ABOVE BAND"];
  if (row.alarm === false) return ["inside", "INSIDE BAND"];
  const L = row.looks || [];
  return L.length && row.next_look !== L[0] ? ["wait", "NO VERDICT"] : ["wait", "BEFORE FIRST LOOK"];
}

function s5FwdListHtml(runs, sel) {
  return `<table class="fl"><thead><tr><th>MODEL</th><th>INSTRUMENT</th><th>BARS</th><th>SESSIONS / NEXT LOOK</th><th>VS BACKTEST BAND</th><th>P&amp;L · PAPER</th><th>PROMOTED</th></tr></thead><tbody>`
    + runs.map((r) => {
      const [c, l] = s5FwdBand(r), st = String(r.status || "");
      const odd = st && st !== "active" ? `<span class="stt below" data-tip="${esc(st)}">${esc(st.split(":")[0].toUpperCase())}</span> ` : "";
      const nx = "next_look" in r ? (s5ok(r.next_look) ? r.next_look : "all looks done") : "";
      return `<tr data-id="${esc(r.id)}" class="${r.id === sel ? "on" : ""}"><td class="nm">${esc(s5name(r.model))}<small>${odd}${esc(r.id)}</small></td><td>${esc(r.instrument || r.symbol)}</td><td>${esc(r.bars)}</td>`
        + `<td class="n">${s5ok(r.sessions) ? fmt.i(r.sessions) : "—"}${nx !== "" ? ` <span class="faint">/ ${esc(nx)}</span>` : ""}</td><td><span class="stt ${c}" data-tip="${esc(r.verdict || "")}">${l}</span></td>`
        + `<td class="${s5cls(r.pnl)}">${s5money(r.pnl, r.currency, true)} <span class="faint">${s5pct(r.pnl_pct, 2, true)}</span></td><td class="faint">${s5dmy(r.promoted_at)}</td></tr>`;
    }).join("") + `</tbody></table>`;
}

function s5FwdEmptyHtml() {
  return `<div class="s5-empty"><h4>No forward runs yet.</h4>A forward run is a Lab model frozen at promotion and judged only on bars that arrive after it. Only a run whose gate reads PASS can be promoted; editing the model afterwards starts a new run.
    <ol><li>Open a model in <code>LAB</code> and run it until the gate reads PASS.</li><li><code>PROMOTE</code> (or <code>FWD PROMOTE &lt;run&gt;</code>) freezes its code, settings, costs and bar frequency.</li><li><code>shunkan forward run-due</code> (from your own cron or launchd) or <code>RUN DUE</code> appends each session to the ledger. Verdicts come only at the looks fixed at promotion.</li></ol></div>`;
}

function s5LedgerRows(rows, ccy) {
  const px = (r) => (s5ok(r.price) ? r.price : s5ok(r.close) ? r.close : null);
  const note = (r) => r.why || r.verdict || r.detail || r.reason || (r.type === "mark" ? `equity ${s5money(r.equity, ccy)}` : r.type === "signal" ? `target ${r.target}` : "");
  return rows.slice(-8).reverse().map((r) => `<tr><td class="ts">${esc(String(r.bar || r.at || r.session_bar || "").slice(0, 16))}</td><td class="ev">${esc(String(r.type || "").toUpperCase())}</td>`
    + `<td>${esc([r.side, s5ok(r.qty) ? r.qty : ""].filter(Boolean).join(" "))}</td><td class="px">${s5ok(px(r)) ? (+px(r)).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : ""}</td>`
    + `<td class="no" title="${esc(note(r))}">${esc(note(r))}</td></tr>`).join("");
}
const S5_LIFT_END = true;

/* ---- shared chrome, panes and tooltips for the stage-5 views ---- */

function s5Chrome(name, hint, sb) {
  const top = $(".top-status");
  if (top) {
    const box = elv("span", "lab-top", `<span class="status-sep"></span><span class="status-cell">${name}</span><span class="status-sep"></span><span class="status-cell" id="s5-chip">—</span>`);
    top.appendChild(box);
    onTeardown(() => box.remove());
  }
  const bar = $("#statusbar"), credit = bar && bar.querySelector("a");
  if (credit) {
    const span = elv("span", "", sb), sep = elv("span", "status-sep");
    span.id = "s5-sb";
    [span, sep].forEach((x) => bar.insertBefore(x, credit));
    onTeardown(() => [span, sep].forEach((x) => x.remove()));
  }
  const h = $(".cmdline .cl-hint");
  if (h) { const was = h.innerHTML; h.innerHTML = hint; onTeardown(() => { h.innerHTML = was; }); }
}

const s5Set = (id, html) => { const e = document.getElementById(id); if (e) e.innerHTML = html; return e; };
const s5Sb = (text, tip) => { const e = $("#s5-sb"); if (e) { e.textContent = text; e.title = tip || text; } };

function s5Panes(root, ns, onLayout) {
  const P = LAB.panes, key = (k) => `${ns}.${k}`;
  Object.entries(P.sizes).forEach(([k, v]) => { if (k.startsWith(ns + ".") && labNum(v)) root.style.setProperty(`--${k.slice(ns.length + 1)}`, v + "px"); });
  const lay = () => requestAnimationFrame(() => onLayout && onLayout());
  /* A collapsed panel hands its room to a neighbour: the last open panel of its column, or the
     other row when a whole row is folded, so collapsing never leaves a blank band. */
  const mark = () => {
    root.querySelectorAll("[data-p]").forEach((p) => {
      const b = p.querySelector(":scope > .panel-head > .pc button[data-act=col]");
      if (b) b.textContent = p.classList.contains("collapsed") ? "▸" : "▾";
    });
    root.querySelectorAll(".s5-col").forEach((c) => {
      const ps = [...c.querySelectorAll(":scope > .panel")], open = ps.filter((p) => !p.classList.contains("collapsed"));
      ps.forEach((p) => p.classList.remove("take"));
      if (open.length && !open.some((p) => p.classList.contains("grow"))) open[open.length - 1].classList.add("take");
    });
    root.querySelectorAll(":scope > .s5-row").forEach((r) => {
      const ps = [...r.querySelectorAll(".panel")];
      r.classList.toggle("folded", ps.length > 0 && ps.every((p) => p.classList.contains("collapsed")));
    });
  };
  root.querySelectorAll("[data-p]").forEach((p) => {
    const head = p.querySelector(":scope > .panel-head");
    if (head && !head.querySelector(":scope > .pc")) head.appendChild(elv("span", "pc", `<button data-act="col" title="Collapse to the title bar">▾</button><button data-act="max" title="Maximise (Esc returns)">⤢</button>`));
    p.classList.toggle("collapsed", !!P.collapsed[key(p.dataset.p)]);
  });
  mark();
  const max = (p) => {
    const on = !p.classList.contains("maxed");
    root.querySelectorAll(".maxed").forEach((x) => x.classList.remove("maxed"));
    if (on) p.classList.remove("collapsed");
    p.classList.toggle("maxed", on);
    root.classList.toggle("has-max", on);
    mark(); lay();
  };
  const sz = root.querySelector(".lab-sz");
  root.addEventListener("pointerdown", (ev) => {
    const sp = ev.target.closest(".vs, .hs");
    if (!sp || (innerWidth < 1280 && sp.classList.contains("vs"))) return;
    const tgt = root.querySelector(sp.dataset.t);
    if (!tgt) return;
    ev.preventDefault();
    const v = sp.classList.contains("vs"), k = sp.dataset.k, sign = +sp.dataset.s, min = +sp.dataset.min, mx = +sp.dataset.max || 1e9;
    const r = tgt.getBoundingClientRect(), s0 = v ? r.width : r.height, start = v ? ev.clientX : ev.clientY;
    const room = v ? root.clientWidth - 420 : root.clientHeight - 140;
    sp.classList.add("drag");
    document.body.classList.add("lab-dragging", v ? "dv" : "dh");
    try { sp.setPointerCapture(ev.pointerId); } catch {}
    const move = (e) => {
      const n = Math.round(Math.max(min, Math.min(Math.min(mx, room), s0 + sign * ((v ? e.clientX : e.clientY) - start))));
      root.style.setProperty(`--${k}`, n + "px");
      P.sizes[key(k)] = n;
      if (sz) { sz.style.display = "block"; sz.textContent = `${n} PX`; sz.style.left = (e.clientX + 12) + "px"; sz.style.top = (e.clientY + 12) + "px"; }
      lay();
    };
    const up = () => {
      sp.classList.remove("drag");
      document.body.classList.remove("lab-dragging", "dv", "dh");
      if (sz) sz.style.display = "none";
      sp.removeEventListener("pointermove", move); sp.removeEventListener("pointerup", up); sp.removeEventListener("pointercancel", up);
      labPanesSave(); lay();
    };
    sp.addEventListener("pointermove", move); sp.addEventListener("pointerup", up); sp.addEventListener("pointercancel", up);
  });
  root.addEventListener("dblclick", (ev) => {
    const sp = ev.target.closest(".vs, .hs");
    if (sp) { root.style.removeProperty(`--${sp.dataset.k}`); delete P.sizes[key(sp.dataset.k)]; labPanesSave(); lay(); return; }
    const head = ev.target.closest(".panel-head");
    if (!head || ev.target.closest("button, input, select, .seg, .pc")) return;
    if (head.parentElement && head.parentElement.dataset.p) max(head.parentElement);
  });
  root.addEventListener("click", (ev) => {
    const b = ev.target.closest(".pc button"), p = b && b.closest("[data-p]");
    if (!p) return;
    if (b.dataset.act === "max") { max(p); return; }
    if (p.classList.contains("maxed")) max(p);
    const on = p.classList.toggle("collapsed");
    if (on) P.collapsed[key(p.dataset.p)] = true; else delete P.collapsed[key(p.dataset.p)];
    labPanesSave(); mark(); lay();
  });
  onView(window, "keydown", (e) => { if (e.key === "Escape") { const m = root.querySelector(".maxed"); if (m) max(m); } });
  const tp = root.querySelector(".lab-tip");
  root.addEventListener("mouseover", (ev) => {
    const t = ev.target.closest("[data-tip]");
    if (!t || !t.dataset.tip) { tp.style.display = "none"; return; }
    tp.textContent = t.dataset.tip;
    tp.style.display = "block";
  });
  root.addEventListener("mousemove", (ev) => {
    if (tp.style.display !== "block") return;
    const w = tp.offsetWidth, h = tp.offsetHeight;
    let x = ev.clientX + 14, y = ev.clientY + 14;
    if (x + w > innerWidth - 6) x = ev.clientX - w - 12;
    if (y + h > innerHeight - 6) y = ev.clientY - h - 12;
    tp.style.left = x + "px"; tp.style.top = y + "px";
  });
  root.addEventListener("mouseleave", () => { tp.style.display = "none"; });
  let rz = 0;
  const ro = new ResizeObserver(() => { cancelAnimationFrame(rz); rz = requestAnimationFrame(() => onLayout && onLayout()); });
  ro.observe(root);
  onTeardown(() => { ro.disconnect(); if (LAB.panesTimer) labPanesSaveNow(); });
  /* A size or fold changed in the last moments before the tab closes would be lost with the
     debounce; the beacon survives the unload. */
  onView(window, "pagehide", () => {
    const L = LAB.layout;
    if (!LAB.panesTimer || !L || L.failed) return;
    clearTimeout(LAB.panesTimer); LAB.panesTimer = 0;
    const lab = { sizes: { ...LAB.panes.sizes }, collapsed: { ...LAB.panes.collapsed }, pins: LAB.panes.pins };
    try { navigator.sendBeacon(`/api/layout/lab?name=${encodeURIComponent(L.name)}`, new Blob([JSON.stringify(lab)], { type: "application/json" })); } catch {}
  });
}

function s5Box(host) { const r = host.getBoundingClientRect(); return { W: Math.max(60, r.width), H: Math.max(40, r.height) }; }

/* ---------- OPT LAB ---------- */

const OPTL = { sym: null, inst: null, S: null, Serr: null, H: null, Herr: null, models: [], model: null, runs: [],
               run: null, runErr: null, busy: false, dim: "3d", day: 0, v3: null, scen: null, scenErr: null, pos: null, seq: 0 };

async function renderOptLab(view, params = {}) {
  view.classList.add("lab-view");
  const sym = String(params.symbol || state.symbol || "").toUpperCase();
  const my = ++OPTL.seq;
  Object.assign(OPTL, { sym, inst: null, S: null, Serr: null, H: null, Herr: null, Merr: null, run: null, runErr: null, scen: null, scenErr: null, pos: null, day: 0, busy: false,
                        wait: { S: true, H: true, M: true, run: true } });
  view.innerHTML = `<div class="lab s5" id="ol-root">
  <div class="s5-row top" id="ol-top">
    <section class="s5-col grow">
      <div class="panel grow" data-p="surf">
        <div class="panel-head"><span class="panel-title" id="ol-surf-t">VOL SURFACE · <b>${esc(sym)}</b></span>
          <span class="ph-r"><span class="panel-meta" id="ol-surf-m">—</span><span class="seg" id="ol-dim"><button data-d="3d">3D</button><button data-d="2d">2D SMILES</button></span></span></div>
        <div class="vd1" id="ol-surf-v"><span class="s5-wait in">reading the ${esc(sym)} option surface</span></div>
        <div class="pb" style="overflow:hidden"><div class="viz3d" id="ol-v3"></div><div class="ch" id="ol-v2" hidden></div>
          <div class="v3key" id="ol-v3key"></div><div class="v3hint" id="ol-v3hint">DRAG TO ROTATE · SCROLL TO ZOOM</div></div>
        <div class="kf" id="ol-figs" style="--n:4"></div>
      </div>
    </section>
    <div class="vs" data-k="cr" data-s="-1" data-min="340" data-max="760" data-t="#ol-cr"></div>
    <section class="s5-col r" id="ol-cr">
      <div class="panel grow" data-p="strat">
        <div class="panel-head"><span class="panel-title">STRATEGY ·</span><select class="s5-sel ttl" id="ol-model" title="Built-in option models: each is a written-down rule set"></select>
          <span class="ph-r"><button class="tb pri" id="ol-run" title="Test this model over the stored option closes: a counted trial (⌘↵)">RUN ⌘↵</button></span></div>
        <div class="vd1" id="ol-st-v">—</div>
        <div class="kl" id="ol-st-k"></div>
        <div class="pb" style="min-height:90px"><div class="ch" id="ol-eq"></div></div>
        <div class="spec" id="ol-st-s" style="border-top:1px solid var(--stroke-soft);max-height:40%;overflow:auto"></div>
      </div>
    </section>
  </div>
  <div class="hs" data-k="top" data-s="1" data-min="300" data-t="#ol-top"></div>
  <div class="s5-row fill">
    <section class="s5-col grow">
      <div class="panel grow" data-p="scen">
        <div class="panel-head"><span class="panel-title" id="ol-sc-t">SCENARIO</span><span class="panel-meta" id="ol-sc-m">—</span></div>
        <div class="pb" style="overflow:hidden"><div class="hmw"><div class="ctl" id="ol-sc-c"><span class="s5-wait in">waiting for the surface</span></div><div class="hm5" id="ol-hm"></div></div></div>
      </div>
    </section>
  </div>
  <div class="lab-tip"></div><div class="lab-sz"></div></div>`;
  s5Chrome("OPT LAB", "OPT LAB <b>SYM</b> · ⌘↵ <b>RUN</b> · DAYS SLIDER · 3D / 2D", "OPT LAB");
  onTeardown(() => { if (OPTL.v3) { OPTL.v3.dispose(); OPTL.v3 = null; } });
  view.querySelectorAll("#ol-dim button").forEach((b) => { b.onclick = () => { OPTL.dim = b.dataset.d; olSurface(); }; });
  $("#ol-run").onclick = () => olRun();
  $("#ol-model").onchange = async (e) => {
    OPTL.model = e.target.value; OPTL.day = 0;
    e.target.title = ((OPTL.models.find((m) => m.name === OPTL.model) || {}).describe) || "";
    olScenario();
    await olPickRun();
    if ($("#ol-root")) olStrategy();
  };
  onView(window, "keydown", (e) => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter") { e.preventDefault(); olRun(); } });
  await labPanesLoad(state.wsName || "main");
  if (my !== OPTL.seq || !$("#ol-root")) return;
  s5Panes($("#ol-root"), "opt", olLayout);
  if (!sym) { s5Set("ol-surf-v", `<b class="no">No symbol.</b> Type OPT LAB and a symbol, e.g. OPT LAB NIFTY.`); return; }
  const enc = encodeURIComponent(sym), live = () => my === OPTL.seq && !!$("#ol-root");
  const P = (u, o) => getJSON(u, o).catch((e) => ({ error: e.message }));
  /* Each panel paints when its own call lands: the year of surface history can take seconds
     on a cold store and must not hold the surface, the strategy or the scenario. */
  OPTL.wait = { S: true, H: true, M: true, run: true };
  const pS = P(`/api/options/surface/${enc}`), pH = P(`/api/options/surface/${enc}/history`, { timeoutMs: 120000 });
  const pM = P("/api/options/models"), pR = getJSON("/api/options/runs").catch(() => ({ runs: [] }));
  const pI = labInstGet(sym).catch((e) => ({ error: e.message }));
  olHead(); olStrategy();
  pH.then((H) => { if (!live()) return; OPTL.H = H.error ? null : H; OPTL.Herr = H.error || null; OPTL.wait.H = false; olHead(); });
  pS.then((S) => {
    if (!live()) return;
    OPTL.S = S.error ? null : S; OPTL.Serr = S.error || null; OPTL.wait.S = false;
    olHead(); olSurface(); if (!OPTL.wait.M) olScenario();
  });
  const [inst, M, R] = await Promise.all([pI, pM, pR]);
  if (!live()) return;
  OPTL.inst = inst.error ? null : inst;
  OPTL.models = M.models || [];
  OPTL.Merr = M.error || null;
  OPTL.runs = R.runs || [];
  OPTL.wait.M = false;
  if (!OPTL.models.some((m) => m.name === OPTL.model)) OPTL.model = (OPTL.models[0] || {}).name || null;
  if (OPTL.inst && SYM_RE.test(OPTL.inst.label)) state.symbol = OPTL.inst.label;
  $("#ol-model").innerHTML = OPTL.models.map((m) => `<option value="${esc(m.name)}"${m.name === OPTL.model ? " selected" : ""}>${esc(s5name(m.name).toUpperCase())}</option>`).join("");
  $("#ol-model").title = ((OPTL.models.find((m) => m.name === OPTL.model) || {}).describe) || "";
  olHead(); olStrategy();
  if (!OPTL.wait.S) olScenario();
  await olPickRun();
  if (!live()) return;
  OPTL.wait.run = false;
  olStrategy();
}

const olCcy = () => (OPTL.run && OPTL.run.currency) || (OPTL.inst && OPTL.inst.currency) || "";
const olLabel = () => (OPTL.inst && OPTL.inst.label) || OPTL.sym;

async function olPickRun() {
  const id = OPTL.inst && OPTL.inst.id;
  const hit = s5Latest(OPTL.runs, (r) => r.model === OPTL.model && r.instrument === id);
  OPTL.run = null; OPTL.runErr = null;
  if (!hit) return;
  try { OPTL.run = await getJSON(`/api/options/runs/${encodeURIComponent(hit.id)}`); } catch (e) { OPTL.runErr = e.message; }
}

const s5cap = (t) => String(t || "").replace(/^./, (c) => c.toUpperCase()).replace(/\.?$/, ".");

function olHead() {
  const S = OPTL.S, I = OPTL.inst, W = OPTL.wait || {}, figs = s5Figs(OPTL.H);
  const kind = I ? LAB_KIND[I.kind] || String(I.kind || "").toUpperCase() : "";
  const noHist = /no stored history/i.test(OPTL.Herr || "") || /no stored history/i.test((S && S.history) || "");
  const when = S ? (S.history === "stored" ? `EOD ${s5dmy(S.date).toUpperCase()}` : `${esc(String(S.history || "").toUpperCase())} · ${s5dmy(S.date).toUpperCase()}`)
    : W.S ? "READING" : [noHist ? "LIVE CHAIN ONLY" : "", /offline/i.test(OPTL.Serr || "") ? "OFFLINE" : "NO SURFACE"].filter(Boolean).join(" · ");
  s5Set("s5-chip", I ? `${esc(I.label)} · ${esc(I.market)} · ${esc(kind)} OPTIONS · ${esc(I.currency)} · ${when}` : W.M ? `${esc(OPTL.sym)} · …` : `${esc(OPTL.sym)} · REFUSED`);
  s5Sb(S ? `${S.history === "stored" ? "STORE" : "LIVE"} · ${String(S.source || "").split(/[,(]/)[0].trim()}` : W.S ? "OPT LAB" : "NO SURFACE");
  const sv = s5Surface(S || {});
  const beta = ((sv.fitted[0] || {}).fit || {}).beta;
  s5Set("ol-surf-t", `VOL SURFACE · <b>${esc(olLabel())}</b>${S ? ` · ${s5dmy(S.date).toUpperCase()}` : ""}${s5ok(beta) ? ` · SABR β ${beta}` : ""}`);
  if (S) {
    const tip = sv.fitted.map((e) => `${e.expiry} (${e.dte}d): ${e.fit.quality} fit, ${e.fit.n_used} of ${e.points} quotes, RMSE ${s5f(e.fit.rmse_vol_pts, 2)} vol pts`).join("\n")
      + (sv.refused.length ? "\nnot fitted: " + sv.refused.map((x) => `${x.expiry}: ${x.why}`).join("; ") : "")
      + (sv.beyond ? `\n${sv.beyond} fitted expiries beyond 100 days are left off the mesh` : "")
      + "\neach mesh row stops where its expiry's quotes stop: no extrapolated surface";
    s5Set("ol-surf-m", `<span data-tip="${esc(tip)}">${sv.fitted.length} EXPIRIES · ${sv.refused.length} REFUSED</span>`);
  } else s5Set("ol-surf-m", W.S ? "" : "NO SURFACE");
  s5Set("ol-figs", s5FigsHtml(figs, String(OPTL.Herr || "").replace(/^[^\s:]+(:[^\s:]+)?:\s+/, ""), W.H));
  const v = W.H ? "" : s5SurfVerdict(figs);
  const sub = S && S.verified === false ? `<span class="sub">${esc(S.source || "")}</span>` : "";
  const res = I && I.resolved ? `<span class="sub">${esc(I.resolved)}</span>` : "";
  s5Set("ol-surf-v", W.S ? `<span class="s5-wait in">reading the ${esc(olLabel())} option surface</span>`
    : !S ? `<b class="no">No surface for ${esc(olLabel())}.</b> ${esc(s5cap(OPTL.Serr))}${!W.H && OPTL.Herr && OPTL.Herr !== OPTL.Serr ? `<span class="sub">History: ${esc(OPTL.Herr)}</span>` : ""}${res}`
    : W.H ? `<span class="s5-wait in">reading a year of surface history to rank today's figures</span>${sub}`
    : v ? v + sub : `<b class="am">${esc(s5cap(noHist ? (S.history !== "stored" ? S.history : OPTL.Herr) : OPTL.Herr || "no history"))}</b> Nothing stored to say whether this surface is high or low for the year.${sub}`);
}

function olSurface() {
  document.querySelectorAll("#ol-dim button").forEach((b) => b.classList.toggle("on", b.dataset.d === OPTL.dim));
  const S = OPTL.S, d3 = OPTL.dim === "3d";
  $("#ol-v3").hidden = !d3; $("#ol-v3key").hidden = $("#ol-v3hint").hidden = !d3 || !S; $("#ol-v2").hidden = d3;
  if (OPTL.v3) { OPTL.v3.dispose(); OPTL.v3 = null; }
  if (!S) { $("#ol-v3").innerHTML = OPTL.wait.S ? "" : `<div class="nd-note">No surface to draw for ${esc(olLabel())}.</div>`; $("#ol-v2").innerHTML = ""; return; }
  if (d3) olDraw3d(); else olDraw2d();
}

function olDraw3d(tries = 0) {
  const host = $("#ol-v3");
  if (!host || OPTL.dim !== "3d" || !OPTL.S) return;
  if (!window.Viz3D || !Viz3D.mountVolSurface) { if (tries < 25) setTimeout(() => olDraw3d(tries + 1), 300); return; }
  const sv = s5Surface(OPTL.S);
  if (!sv.mesh.length) { host.innerHTML = `<div class="nd-note">No expiry has two fitted strikes inside the grid: nothing to draw.</div>`; return; }
  if (OPTL.v3) OPTL.v3.dispose();
  OPTL.v3 = Viz3D.mountVolSurface(host, { xs: sv.xs, zs: sv.zs, mesh: sv.mesh, raw: sv.raw });
  s5Set("ol-v3key", `<i style="background:#ffa62b"></i>SABR FIT · ONE ROW PER EXPIRY · QUOTED STRIKES ONLY<br><i style="background:#e6e1d6"></i>MARKET IV · OTM SIDE`);
}

function olDraw2d() {
  const host = $("#ol-v2"), S = OPTL.S;
  if (!host || !S) return;
  const sv = s5Surface(S, Infinity), { W, H } = s5Box(host), m = { l: 40, r: 14, t: 26, b: 22 }, xs = sv.xs;
  if (!sv.rows.length) { host.innerHTML = `<div class="nd-note">No fitted smile.</div>`; return; }
  const inX = (k) => k >= xs[0] && k <= xs[xs.length - 1];
  const model = sv.rows.flatMap((r) => r.iv.filter(s5ok));
  const lo0 = Math.min(...model), hi0 = Math.max(...model), pad = (hi0 - lo0) * 0.25;
  const dots = sv.raw.flatMap((r) => r.iv.filter((v, i) => inX(r.k[i]) && v >= lo0 - pad && v <= hi0 + pad));
  const lo = Math.floor(Math.min(lo0, ...dots)), hi = Math.ceil(Math.max(hi0, ...dots));
  const X = s5scale(xs[0], xs[xs.length - 1], m.l, W - m.r), Y = s5scale(lo, hi, H - m.b, m.t);
  let g = "";
  s5ticks(lo, hi, 4).forEach((v) => { g += `<line class="gr" x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${m.l - 6}" y="${Y(v) + 3}" text-anchor="end">${v}%</text>`; });
  s5ticks(xs[0], xs[xs.length - 1], 6).forEach((v) => { g += `<text x="${X(v)}" y="${H - 6}" text-anchor="middle">${(v * 100).toFixed(0)}%</text>`; });
  if (xs[0] <= 0 && xs[xs.length - 1] >= 0) g += `<line class="ax" x1="${X(0)}" x2="${X(0)}" y1="${m.t}" y2="${H - m.b}" stroke-dasharray="3 3"/>`;
  sv.rows.forEach((r, j) => {
    const op = j === 0 ? 1 : Math.max(0.28, 0.85 - j * 0.08), c = j === 0 ? "#ffa62b" : "#9b968c";
    let pen = false;
    const d = xs.map((x, i) => { const v = r.iv[i]; if (!s5ok(v)) { pen = false; return ""; } const s = `${pen ? "L" : "M"}${X(x).toFixed(1)},${Y(v).toFixed(1)}`; pen = true; return s; }).join("");
    const rw = sv.raw[j];
    const dt = rw.k.map((k, i) => (inX(k) && rw.iv[i] >= lo && rw.iv[i] <= hi ? `<circle cx="${X(k).toFixed(1)}" cy="${Y(rw.iv[i]).toFixed(1)}" r="1.6" fill="${c}" opacity="${(op * 0.8).toFixed(2)}"/>` : "")).join("");
    const f = r.e.fit;
    const tip = `${r.e.expiry} · ${r.e.dte} days\nfit ${f.quality} · RMSE ${s5f(f.rmse_vol_pts, 2)} vol pts · ${f.n_used}/${r.e.points} quotes\nρ ${s5f(f.rho, 2)} · ν ${s5f(f.nu, 2)}${(f.warnings || []).length ? "\n" + f.warnings.join("; ") : ""}`;
    g += `<g data-tip="${esc(tip)}" style="cursor:pointer"><path d="${d}" fill="none" stroke="${c}" stroke-width="${j === 0 ? 1.6 : 1}" opacity="${op.toFixed(2)}"/>${dt}<path d="${d}" fill="none" stroke="transparent" stroke-width="9"/></g>`;
  });
  host.innerHTML = `<div class="lg"><span class="a"><i></i>NEAREST EXPIRY</span><span class="d"><i></i>LATER EXPIRIES</span><span>DOTS = MARKET IV · LINES = SABR, DRAWN ONLY WHERE THE EXPIRY HAS QUOTES</span></div><svg>${g}</svg>`;
}

function olStrategy() {
  const r = OPTL.run, ccy = olCcy(), m = OPTL.models.find((x) => x.name === OPTL.model) || {};
  const runBtn = $("#ol-run");
  if (runBtn) runBtn.disabled = OPTL.busy || !OPTL.model;
  const sel = $("#ol-model");
  if (sel) sel.disabled = !!OPTL.busy;
  if (OPTL.busy) { s5Set("ol-st-v", `<span class="s5-wait in">testing ${esc(s5name(OPTL.model))} on ${esc(olLabel())}: a counted trial</span>`); return; }
  if (OPTL.wait && (OPTL.wait.M || OPTL.wait.run)) {
    s5Set("ol-st-v", `<span class="s5-wait in">${OPTL.wait.M ? "reading the option models" : `reading the last ${esc(s5name(OPTL.model))} run on ${esc(olLabel())}`}</span>`);
    ["ol-st-k", "ol-st-s", "ol-eq"].forEach((id) => s5Set(id, ""));
    return;
  }
  if (!OPTL.models.length) { s5Set("ol-st-v", `<b class="no">No option models.</b> ${esc(s5cap(OPTL.Merr || "the API listed none"))}`); return; }
  if (!r) {
    s5Set("ol-st-v", OPTL.runErr ? `<b class="no">Refused.</b> ${esc(s5cap(OPTL.runErr))}`
      : `<b class="am">Not run on ${esc(olLabel())}.</b> ${esc(m.describe || "")}. RUN tests it on the stored option closes; every run is a counted trial.`);
    s5Set("ol-st-k", ""); s5Set("ol-st-s", m.spec ? `<div class="hyp"><b>HYPOTHESIS</b>${esc(m.spec.hypothesis || "")}</div>` : "");
    s5Set("ol-eq", `<div class="nd-note">No run, no equity curve.</div>`);
    return;
  }
  const p = s5StratParts(r, ccy, true);
  s5Set("ol-st-v", p.verdict + (OPTL.runErr ? `<span class="sub">${esc(OPTL.runErr)}</span>` : ""));
  s5Set("ol-st-k", p.kl);
  s5Set("ol-st-s", p.spec);
  const h = $("#ol-rules-h");
  if (h) h.onclick = () => { const b = $("#ol-rules-b"); b.hidden = !b.hidden; h.querySelector("b").textContent = b.hidden ? "RULES ▸" : "RULES ▾"; olEq(); };
  olEq();
}

function olEq() {
  const host = $("#ol-eq"), r = OPTL.run;
  if (!host || !r) return;
  const p = s5StratParts(r, olCcy()), e = p.curve, ccy = olCcy();
  if (!e.length) { host.innerHTML = `<div class="nd-note">No closed trades in the run.</div>`; return; }
  const { W, H } = s5Box(host), m = { l: 48, r: 10, t: 20, b: 18 };
  const ts = e.map((x) => Date.parse(x[0])), a = e.map((x) => x[1]), b = e.map((x) => x[2]);
  const lo = Math.min(0, ...a, ...b), hi = Math.max(0, ...a, ...b);
  const X = s5scale(ts[0], ts[ts.length - 1], m.l, W - m.r), Y = s5scale(lo, hi, H - m.b, m.t);
  let g = "";
  s5ticks(lo, hi, 3).forEach((v) => { g += `<line class="gr" x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${m.l - 5}" y="${Y(v) + 3}" text-anchor="end">${v ? s5k(v, ccy) : "0"}</text>`; });
  const y0 = new Date(ts[0]).getUTCFullYear(), y1 = new Date(ts[ts.length - 1]).getUTCFullYear();
  for (let y = y0 + 1; y <= y1; y++) g += `<text x="${X(Date.UTC(y, 0, 1))}" y="${H - 5}" text-anchor="middle">${y}</text>`;
  const path = (v) => v.map((q, i) => `${i ? "L" : "M"}${X(ts[i]).toFixed(1)},${Y(q).toFixed(1)}`).join("");
  g += `<line class="ax" x1="${m.l}" x2="${W - m.r}" y1="${Y(0)}" y2="${Y(0)}"/>`;
  g += `<path d="${path(b)}" fill="none" stroke="#9b968c" stroke-width="1" stroke-dasharray="3 2"/><path d="${path(a)}" fill="none" stroke="#ffa62b" stroke-width="1.4"/>`;
  host.innerHTML = `<div class="lg"><span class="a"><i></i>AT CLOSE</span><span class="d"><i class="dash"></i>${p.spreadWord}</span><span>${esc(s5glyph(ccy).trim() || ccy)} · 1 LOT · ${s5ok(p.trades) && p.trades > e.length ? `LAST ${fmt.i(e.length)} OF ${fmt.i(p.trades)}` : "CUMULATIVE"}</span></div><svg>${g}</svg>`;
}

async function olRun() {
  if (OPTL.busy || !OPTL.model || !$("#ol-root")) return;
  const my = OPTL.seq, model = OPTL.model, tok = OPTL.runTok = (OPTL.runTok || 0) + 1;
  OPTL.busy = true; OPTL.runErr = null;
  olStrategy();
  try {
    const r = await postJSON("/api/options/run", { symbol: OPTL.sym, model });
    if (my !== OPTL.seq) return;
    OPTL.runs = [...OPTL.runs, { id: r.id, ts: r.ts, model: r.model, instrument: r.instrument }];
    toast(`${s5name(r.model)} on ${r.label}: counted in the ledger (N=${(r.trials || {}).n ?? "—"})`);
    if (r.model === OPTL.model) OPTL.run = r;
  } catch (e) {
    if (my !== OPTL.seq || model !== OPTL.model) return;
    OPTL.run = null; OPTL.runErr = e.message;
  } finally {
    if (tok === OPTL.runTok) OPTL.busy = false;
    if (my === OPTL.seq && $("#ol-root")) olStrategy();
  }
}

async function olScenario() {
  const S = OPTL.S, m = OPTL.models.find((x) => x.name === OPTL.model);
  OPTL.scen = null; OPTL.scenErr = null; OPTL.pos = null;
  const say = (t) => { s5Set("ol-sc-t", "SCENARIO"); s5Set("ol-sc-m", "—"); s5Set("ol-sc-c", `<div class="nd-note" style="padding:0">${t}</div>`); s5Set("ol-hm", ""); };
  if (!S) { say(`No surface for ${esc(olLabel())}, so no position to reprice.`); return; }
  if (!m) { say("No option model selected."); return; }
  const pos = s5Legs(m.spec, S);
  if (pos.error) { say(esc(pos.error)); return; }
  const my = OPTL.seq, lot = s5ok(S.lot) ? +S.lot : null;
  const grid = { spot_pct: [-5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5], iv_pts: [5, 4, 3, 2, 1, 0, -1, -2, -3, -4, -5], days: s5Days(pos.dte), multiplier: lot || 1 };
  const body = S.history === "stored"
    ? { ...grid, symbol: OPTL.sym, date: S.date, legs: pos.legs.map((l) => ({ expiry: l.expiry, strike: l.strike, right: l.right, qty: l.qty })) }
    : { ...grid, forward: pos.forward, legs: pos.legs.map((l) => ({ days: l.dte, strike: l.strike, right: l.right, qty: l.qty, iv: l.iv, forward: l.forward })) };
  const tok = OPTL.scSeq = (OPTL.scSeq || 0) + 1;
  s5Set("ol-sc-c", `<span class="s5-wait in">repricing ${esc(pos.desc.toLowerCase())}</span>`); s5Set("ol-hm", "");
  try { OPTL.scen = await postJSON("/api/options/scenario", body); } catch (e) { OPTL.scenErr = e.message; }
  if (my !== OPTL.seq || tok !== OPTL.scSeq || !$("#ol-root")) return;
  OPTL.pos = { ...pos, lot };
  if (!OPTL.scen) { say(`<b class="neg">Refused.</b> ${esc(OPTL.scenErr)}`); return; }
  OPTL.day = Math.min(OPTL.day, OPTL.scen.matrices.length - 1);
  olScenCtl(); olHeat();
}

function olScenCtl() {
  const sc = OPTL.scen, p = OPTL.pos, S = OPTL.S, ccy = olCcy();
  s5Set("ol-sc-t", `SCENARIO · <b>${esc(p.desc)}</b> · EXP ${s5dmy(p.expiry).toUpperCase()} · ${p.lot ? `1 LOT (${fmt.i(p.lot)})` : "PER UNIT"}`);
  s5Set("ol-sc-m", `BLACK-76 · P&amp;L IN ${esc(ccy)}`);
  const legs = p.legs.map((l) => `${l.qty > 0 ? "buy" : "sell"} ${Math.abs(l.qty)} × ${l.strike} ${l.right} ${l.expiry}`).join("; ");
  const g = sc.greeks_at_centre || {};
  const tip = `${legs}; forward ${s5f(sc.forward, 2)}; ${S.history === "stored" ? `closes and IVs of ${S.date} from the stored panel` : "IV of each strike's quoted side"}; `
    + `${p.lot ? `lot ${p.lot} (${S.lot_source || "source not named"})` : "no lot size in the response: per unit"}. Greeks at the centre: Δ ${s5f(g.delta, 2)} · Γ ${s5f(g.gamma, 4)} · vega ${s5f(g.vega, 2)} · θ ${s5f(g.theta, 2)}. ${sc.method || ""}`;
  const n = sc.matrices.length - 1;
  s5Set("ol-sc-c", `<div class="pos-line" data-tip="${esc(tip)}">${p.legs.some((l) => l.qty < 0) && p.legs.every((l) => l.qty < 0) ? "Sold" : p.legs.every((l) => l.qty > 0) ? "Bought" : "Opened"} at ${esc(s5dmy(S.date))} prices; each leg repriced at its own IV, shifted. ⓘ</div>
    <div><label>DAYS FORWARD <span id="ol-df-l" style="color:var(--amber)"></span></label><input type="range" id="ol-df" min="0" max="${n}" step="1" value="${OPTL.day}"></div>
    <div><label>AT CURSOR</label><span class="rd" id="ol-rd">—</span><div class="faint" id="ol-rd-s" style="font-size:9.5px">hover a cell</div></div>
    <div class="faint" style="font-size:9.5px;margin-top:auto" data-tip="${esc(`mark ${s5money(sc.mark, ccy)}; entry ${s5money(sc.entry_value, ccy)}; P&L against today's mark`)}">Outlined cell: spot and IV unchanged at day 0 = today's mark (P&amp;L 0). ⓘ</div>`);
  $("#ol-df").oninput = (e) => { OPTL.day = +e.target.value; olHeat(); };
}

function olHeat() {
  const sc = OPTL.scen, hm = $("#ol-hm");
  if (!sc || !hm) return;
  const mx = sc.matrices[OPTL.day], gr = mx.pnl, ivs = sc.iv_pts, sps = sc.spot_pct, nR = ivs.length, nC = sps.length, ccy = olCcy();
  const lastD = sc.matrices[sc.matrices.length - 1].days_forward;
  const l = $("#ol-df-l");
  if (l) l.textContent = `+${mx.days_forward}${mx.days_forward === lastD && OPTL.pos && mx.days_forward >= OPTL.pos.dte ? " · EXPIRY" : ""}`;
  const lim = Math.max(...gr.flat().filter(s5ok).map(Math.abs), 1e-9);
  const { W, H } = s5Box(hm);
  let cells = "";
  gr.forEach((row, i) => row.forEach((v, j) => {
    const c0 = mx.days_forward === 0 && ivs[i] === 0 && sps[j] === 0;
    cells += `<div class="${c0 ? "c0" : ""}" data-i="${i}" data-j="${j}" style="background:${s5ok(v) ? s5heat(v, lim) : "var(--bg-panel-2)"}"></div>`;
  }));
  const sg = (v) => (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v);
  const yl = ivs.map((v, i) => `<span class="yl" style="top:${6 + ((i + 0.5) / nR) * (H - 24)}px">${sg(v)}</span>`).join("");
  const xl = sps.map((v, j) => `<span class="xl" style="left:${46 + ((j + 0.5) / nC) * (W - 58)}px">${sg(v)}%</span>`).join("");
  hm.innerHTML = `<div class="grid" style="grid-template-columns:repeat(${nC},1fr);grid-template-rows:repeat(${nR},1fr)">${cells}</div>${yl}${xl}<span class="ax-t" style="left:2px;top:-2px">IV PTS</span>`;
  hm.querySelectorAll(".grid div").forEach((el) => {
    el.addEventListener("mouseenter", () => {
      const i = +el.dataset.i, j = +el.dataset.j, v = gr[i][j], rd = $("#ol-rd");
      rd.className = "rd " + s5cls(v);
      rd.textContent = s5money(v, ccy, true);
      $("#ol-rd-s").textContent = `spot ${sg(sps[j])}% · IV ${sg(ivs[i])} pts · day +${mx.days_forward}`;
    });
  });
}

function olLayout() {
  if (!$("#ol-root")) return;
  if (OPTL.dim === "2d") olDraw2d();
  olEq(); olHeat();
}

/* ---------- LAB on minute bars ---------- */

const LI = { models: [], ex: [], bars: [], sel: null, sym: null, inst: null, run: null, busy: false, close: null, seq: 0 };

const liBars = () => LAB.bars || "1d";

async function renderLabBars(view, params = {}) {
  view.classList.add("lab-view");
  const my = ++LI.seq, b = liBars();
  LI.sym = String(params.symbol || state.symbol || LAB.defaults[0] || "").toUpperCase();
  LI.run = null; LI.inst = null; LI.close = null; LI.open = null; LI.busy = false;
  if (params.model) LI.sel = String(params.model);
  view.innerHTML = `<div class="lab s5" id="li-root"><div class="s5-row fill">
    <section class="s5-col l" id="li-cl">
      <div class="panel grow" data-p="models">
        <div class="panel-head"><span class="panel-title">MODELS · ${esc(b.toUpperCase())}</span><span class="panel-meta" id="li-mcount">—</span></div>
        <div class="newm" id="li-new" title="Models are written in the Lab editor: this opens it with a new model whose header says # bars: ${esc(b)}">+ NEW MODEL</div>
        <div class="mlist" id="li-mlist">${loading("reading the lab")}</div>
      </div>
      <div class="hs" data-k="lg" data-s="-1" data-min="120" data-t="#li-ledger-p"></div>
      <div class="panel" data-p="ledger" id="li-ledger-p" style="flex:0 0 var(--lg, 300px)">
        <div class="panel-head"><span class="panel-title">TRIAL LEDGER</span><span class="panel-meta" id="li-lg-m">—</span></div>
        <div class="ledger" id="li-ledger"></div>
      </div>
    </section>
    <div class="vs" data-k="cl" data-s="1" data-min="180" data-max="360" data-t="#li-cl"></div>
    <section class="s5-col grow">
      <div class="panel" data-p="spec">
        <div class="panel-head"><span class="panel-title" id="li-fname">—</span>
          <span class="ph-r"><span class="seg" id="li-bars" title="Bar frequency: 1D is the daily Lab; the rest run on minute bars"></span><button class="tb pri" id="li-run" title="Run this model on the symbol's minute bars: a counted trial (⌘↵)">RUN ⌘↵</button></span></div>
        <div class="spec" id="li-spec"></div>
        <div class="chips" id="li-chips"></div>
        <div class="s5msg" id="li-msg" hidden></div>
      </div>
      <div class="vd1" id="li-vd" style="background:var(--bg-panel)">—</div>
      <div class="panel grow" data-p="tod">
        <div class="panel-head"><span class="panel-title" id="li-tod-t">P&amp;L BY TIME OF DAY</span><span class="panel-meta" id="li-tod-m">—</span></div>
        <div class="pb" style="overflow:hidden"><div class="ch" id="li-tod"></div></div>
      </div>
      <div class="hs" data-k="dist" data-s="-1" data-min="110" data-t="#li-dist-p"></div>
      <div class="panel" data-p="dist" id="li-dist-p" style="flex:0 0 var(--dist, 220px)">
        <div class="panel-head"><span class="panel-title">P&amp;L PER SESSION · DISTRIBUTION</span><span class="panel-meta" id="li-dist-m">—</span></div>
        <div class="pb" style="overflow:hidden"><div class="ch" id="li-dist"></div></div>
      </div>
    </section>
    <div class="vs" data-k="cr" data-s="-1" data-min="300" data-max="560" data-t="#li-cr"></div>
    <section class="s5-col r" id="li-cr" style="flex-basis:var(--cr, 400px)">
      <div class="panel" data-p="gate"><div class="panel-head"><span class="panel-title">GATE</span><span class="ph-r"><span class="panel-meta" id="li-gate-m">—</span><button class="tb" id="li-promote" disabled title="Freeze this run as a paper forward run; only a PASS can be promoted">PROMOTE</button></span></div><div class="gate" id="li-gate"></div></div>
      <div class="panel" data-p="kv"><div class="panel-head"><span class="panel-title" id="li-kv-t">RESULT · TEST PERIOD</span><span class="panel-meta" id="li-kv-m">—</span></div><div class="kl" id="li-kv"></div></div>
      <div class="panel grow" data-p="costs"><div class="panel-head"><span class="panel-title">COSTS · NAMED</span></div><div class="pb"><div class="spec" id="li-costs" style="border:0"></div></div></div>
    </section>
  </div><div class="lab-tip"></div><div class="lab-sz"></div></div>`;
  s5Chrome(`LAB · ${esc(b.toUpperCase())}`, `LAB <b>SYM</b> model --bars ${esc(b)} · ⌘↵ <b>RUN</b> · CHIPS ARE COUNTED`, "LAB");
  $("#li-run").onclick = () => liRun();
  $("#li-new").onclick = () => liNewModel();
  $("#li-promote").onclick = () => liPromote();
  $("#li-mlist").onclick = (e) => { const r = e.target.closest(".mrow[data-m]"); if (r) liSelect(r.dataset.m); };
  $("#li-chips").onclick = (e) => { const c = e.target.closest("button[data-k]"); if (c && !c.classList.contains("on")) liChip(c.dataset.k, c.dataset.v || null); };
  $("#li-bars").onclick = (e) => { const c = e.target.closest("button[data-b]"); if (c && c.dataset.b !== liBars()) show("lab", { symbol: LI.sym || undefined, bars: c.dataset.b }); };
  onView(window, "keydown", (e) => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter") { e.preventDefault(); liRun(); } });
  const [mm, ex, inst] = await Promise.all([getJSON("/api/lab/models").catch((e) => ({ error: e.message, models: [] })),
    getJSON("/api/intraday/examples").catch(() => ({ examples: [], bars: [] })),
    LI.sym ? labInstGet(LI.sym).catch((e) => ({ error: e.message })) : Promise.resolve({ error: "no symbol" }),
    labPanesLoad(state.wsName || "main")]);
  if (my !== LI.seq || !$("#li-root")) return;
  s5Panes($("#li-root"), "i" + b, liLayout);
  LI.models = (mm.models || []).filter((m) => s5Directive(m.code, "bars"));
  LI.ex = (ex.examples || []).filter((x) => !(mm.models || []).some((m) => m.name === x.name));
  LI.bars = ex.bars || [];
  LI.inst = inst.error ? null : inst;
  if (LI.inst && SYM_RE.test(LI.inst.label)) { state.symbol = LI.inst.label; syncHash(); }
  if (!LI.sel || ![...LI.models, ...LI.ex].some((m) => m.name === LI.sel)) LI.sel = (LI.models[0] || LI.ex[0] || {}).name || null;
  if (!LI.inst) liMsg(`${LI.sym} refused: ${inst.error}`, "bad");
  if (mm.error) liMsg(`the lab did not load: ${mm.error}`, "bad");
  if (LI.inst) {
    const day = new Date().toISOString().slice(0, 10);
    getJSON(`/api/intraday/session/${encodeURIComponent(LI.inst.market)}?date=${day}`).then((s) => { LI.close = s.close || null; LI.open = s.open || null; if (my === LI.seq) liPaint(); }).catch(() => {});
  }
  await liLoadRun();
}

const liModel = () => LI.models.find((m) => m.name === LI.sel) || LI.ex.find((m) => m.name === LI.sel) || null;
const liSaved = (name) => LI.models.some((m) => m.name === name);

function liSelect(name) {
  if (LI.busy) { liMsg(`a run is in progress: ${LI.sel} stays selected until it lands`, "busy"); return; }
  LI.sel = name;
  liLoadRun();
}

function liMsg(text, kind = "", html = false) {
  const el = $("#li-msg");
  if (!el) return;
  el.hidden = !text;
  el.className = `s5msg ${kind}`;
  if (html) el.innerHTML = text || ""; else el.textContent = text || "";
}

async function liLoadRun() {
  const my = LI.seq;
  LI.run = null;
  liPaint();
  if (!LI.inst || !LI.sel) return;
  try {
    const rs = (await getJSON(`/api/intraday/runs?symbol=${encodeURIComponent(LI.inst.id)}`)).runs || [];
    const hit = rs.find((r) => r.model === LI.sel && r.bars === liBars());
    if (hit) LI.run = s5Rejudge(await getJSON(`/api/intraday/runs/${encodeURIComponent(hit.id)}`), hit);
  } catch (e) { liMsg(`runs did not load: ${e.message}`, "bad"); }
  if (my !== LI.seq || !$("#li-root")) return;
  liPaint();
}

function liPaint() {
  if (!$("#li-root")) return;
  const m = liModel(), r = LI.run, I = LI.inst, b = liBars();
  s5Set("li-bars", ["1d", ...LI.bars].map((x) => `<button data-b="${esc(x)}" class="${x === b ? "on" : ""}">${esc(x.toUpperCase())}</button>`).join(""));
  s5Set("li-mcount", `${LI.models.length} FILE${LI.models.length === 1 ? "" : "S"}`);
  s5Set("li-mlist", [...LI.models, ...LI.ex].map((x) => {
    const st = r && r.model === x.name ? (r.passes ? "pass" : "fail") : "";
    return `<div class="mrow ${x.name === LI.sel ? "on" : ""}" data-m="${esc(x.name)}" title="${esc(x.hypothesis || "")}"><span class="st ${st}"></span><span class="nm">${esc(s5name(x.name))}</span><span class="ex">${liSaved(x.name) ? "" : "EXAMPLE"}</span><span></span></div>`;
  }).join("") || `<div class="empty">No model writes a <b>#&nbsp;bars:</b> line yet.</div>`);
  s5Set("li-fname", m ? `MODELS/${esc(m.name.toUpperCase())}.SHN${liSaved(m.name) ? "" : " <b>· EXAMPLE, SAVED ON RUN</b>"}` : "—");
  const hdr = m ? String(m.code).split("\n") : [];
  const dirs = hdr.filter((l) => /^\s*#\s*(bars|window|skip_first|skip_last|weekdays|expiry|overnight|short|stop|target|trail|time_stop|flat_after|setting)\s*:/i.test(l));
  const body = hdr.filter((l) => l.trim() && !/^\s*#/.test(l));
  s5Set("li-spec", m ? `<div class="hyp"><b>HYPOTHESIS</b>${esc(m.hypothesis || s5Directive(m.code, "hypothesis") || "none written: RUN refuses a model without one")}</div>`
    + dirs.map((l) => `<li>${esc(l.replace(/^\s*#\s*/, ""))}</li>`).join("") + body.map((l) => `<li class="faint">${esc(l.trim())}</li>`).join("") : `<div class="nd-note">No minute-bar model. Write one with a <b>#&nbsp;bars: 1m</b> line in the daily Lab.</div>`);
  s5Set("li-chips", m ? s5ChipsHtml(s5Chips(m.code, m.settings, LI.close)) : "");
  document.querySelectorAll("#li-chips button[data-k]").forEach((x) => { x.disabled = LI.busy; });
  const rb = $("#li-run"); if (rb) rb.disabled = LI.busy || !m || !I;
  const night = !!(r && r.spec && r.spec.overnight);
  const pb = $("#li-promote");
  if (pb) {
    pb.disabled = LI.busy || !(r && r.passes) || night;
    pb.title = night ? "This model holds positions overnight: paper forward runs refuse overnight intraday models"
      : r && r.passes ? "Freeze this run as a paper forward run (FWD)" : "Only a run whose gate reads PASS can be promoted";
  }
  const ccy = (r && r.currency) || (I && I.currency) || "";
  const t = (r && r.trials) || {};
  s5Set("li-lg-m", esc((I && I.id) || LI.sym || "—"));
  s5Set("li-ledger", r ? `<div class="big">${s5ok(t.n) ? fmt.i(t.n) : "—"}</div>${esc(t.source || "")} judge this run on ${esc(r.symbol)}; daily, option and minute-bar trials share one count.<div class="lg-add">Changing a chip is not free. <small>Each click edits the written model and runs it: one more trial, and the deflated Sharpe uses the full count.</small></div>`
    : `<div class="faint">Not run on ${esc((I && I.label) || LI.sym)} at ${esc(b)} yet. RUN scores it after the split; the run is counted either way.</div><div class="lg-add">Changing a chip is not free. <small>Each click edits the written model and runs it: one more trial, and the deflated Sharpe uses the full count.</small></div>`);
  if (I) {
    const kind = LAB_KIND[I.kind] || String(I.kind || "").toUpperCase();
    s5Set("s5-chip", `${esc(I.label)} · ${esc(I.market)} · ${esc(kind)} · ${esc(I.currency)}${r ? ` · ${s5dmy(r.data.first).toUpperCase()} → ${s5dmy(r.data.last).toUpperCase()}` : ""}`);
  }
  s5Sb(r ? `STORE · ${String(r.data.note || "").replace(/^store:\s*/i, "").split(/[;(]/)[0].trim()}` : "LAB · MINUTE BARS", r ? r.data.note || "" : "");
  if (!r) {
    s5Set("li-vd", LI.busy ? loading("running on minute bars") : m ? `<b class="am">Not run yet.</b> RUN builds it before the split and tests it after, on ${esc(b)} bars; the run is a counted trial.` : "—");
    ["li-tod", "li-dist", "li-gate", "li-kv", "li-costs"].forEach((id) => s5Set(id, ""));
    s5Set("li-gate-m", "—"); s5Set("li-kv-m", "—"); s5Set("li-tod-m", "—"); s5Set("li-dist-m", "—");
    return;
  }
  const why = s5WhyNow(r);
  const net = (r.test || {}).total_return, M = liMoney(r);
  const lost = M ? (s5ok(M.net) ? `${M.net >= 0 ? "made" : "lost"} ${s5money(Math.abs(M.net), M.ccy)} a ${M.unit} after costs` : "")
    : s5ok(net) ? `${net >= 0 ? "made" : "lost"} ${s5pct(Math.abs(net), 1)} of capital after costs` : "";
  s5Set("li-vd", LI.busy ? `<span class="s5-wait in">running on ${esc(b)} bars: a counted trial</span>` : `<b class="${r.passes ? "ok" : "no"}">${r.passes ? "Passes the gate." : "Not tradable yet."}</b> `
    + `${fmt.i(r.trades_n)} trades over ${fmt.i((r.data || {}).test_sessions)} test sessions ${lost}${r.passes ? "." : `; ${esc(why)}.`}`);
  const rows = s5GateRows(r);
  s5Set("li-gate", s5GateHtml(rows));
  s5Set("li-gate-m", `${rows.filter((g) => g.pass).length} OF ${rows.length} · ${r.passes ? "PASS" : "FAIL"}`);
  const row = (k, v, tip = "") => `<div class="r"${tip ? ` data-tip="${esc(tip)}"` : ""}><span>${k}</span><span>${v}</span></div>`;
  const T = r.test || {}, sp = String(r.split || "").slice(0, 4);
  s5Set("li-kv-t", M ? `RESULT · 1 ${esc(M.unit.toUpperCase())} · ${esc(M.ccy || "")}` : "RESULT · TEST PERIOD");
  s5Set("li-kv-m", `${fmt.i((r.data || {}).test_sessions)} SESSIONS · ${esc(sp)}→`);
  const mon = (v) => `<span class="${s5cls(v)}">${s5money(v, M.ccy, true)}</span>`;
  s5Set("li-kv", row("TRADES", s5ok(r.trades_n) ? fmt.i(r.trades_n) : "—")
    + (M ? row("NET P&amp;L AFTER COSTS", mon(M.net), M.basis)
      : row("NET RETURN AFTER COSTS", `<span class="${s5cls(T.total_return)}">${s5pct(T.total_return, 2, true)}</span>`)
        + row("GROSS RETURN BEFORE COSTS", `<span class="${s5cls(r.gross_test_return)}">${s5pct(r.gross_test_return, 2, true)}</span>`))
    + row("SHARPE · BUILD, ANNUALISED", `<span class="${s5cls(r.build_sharpe)}">${s5f(r.build_sharpe, 2)}</span>`, `${r.periods_note || ""}; built before ${r.split}. Session open-to-close hold, test: ${s5f(r.hold_sharpe, 2)}`)
    + row(`DEFLATED SHARPE · ${esc(t.n ?? "—")} TRIAL${t.n === 1 ? "" : "S"}${r.at_run && r.at_run.only ? " AT RUN" : ""}`, `<span class="${s5ok(r.dsr) && r.dsr > 0.95 ? "pos" : "neg"}">${s5f(r.dsr, 2)}</span>`,
      [t.source || "", r.at_run ? (r.at_run.only ? "no saved returns to re-judge: the figure as judged when the run was made"
        : `today's count; when run: ${(r.at_run.trials || {}).n ?? "—"} trials, DSR ${s5f(r.at_run.dsr, 2)}, ${r.at_run.passes ? "PASS" : "FAIL"}`) : ""].filter(Boolean).join("\n"))
    + row("TIMING p · SESSION BLOCKS", `<span class="${r.timing_significant ? "pos" : ""}">${s5f(r.p_timing, 3)}</span>`, `null: ${r.timing_method || ""}; ${r.n_permutations ?? "—"} random placements`)
    + row(`TEST SHARPE · ${esc(sp)}→`, `<span class="${s5cls(r.test_sharpe)}">${s5f(r.test_sharpe, 2)}</span>`)
    + (M ? row("MAX DRAWDOWN", `<span class="neg">${s5money(M.dd, M.ccy)}</span>`)
        + `<div class="r"><span>COST A TRADE</span><span data-tip="${esc(`total costs ${s5money(M.costs, M.ccy)}; gross before costs ${s5money(M.gross, M.ccy, true)}; ${M.basis}`)}">${s5money(M.cpt, M.ccy)} ⓘ</span></div>`
      : row("MAX DRAWDOWN", `<span class="neg">${s5pct(T.max_drawdown, 1)}</span>`)));
  const c = r.costs || {}, se = c.settings || {}, per = (c.periods || [])[c.periods ? c.periods.length - 1 : 0];
  const TB = r.time_of_day_basis || {};
  s5Set("li-costs", `<div class="hyp">${esc(c.name || "")}</div>` + (c.notes || []).map((x) => `<li>${esc(x)}</li>`).join("")
    + (s5ok(se.slippage_bps) ? `<li><span class="lbl-assumed">ASSUMED</span>slippage ${s5f(se.slippage_bps, 1)} bps a side${s5ok(se.brokerage) ? `, brokerage ${s5money(se.brokerage, ccy)} an order` : ""}${s5ok(se.capital) ? ` at ${s5money(se.capital, ccy)} capital` : ""} (the cost model's settings)</li>` : "")
    + (per ? `<li>${esc(per.from)} → ${esc(per.to)}: buy ${s5f(per.buy_bps, 2)} bps, sell ${s5f(per.sell_bps, 2)} bps a side, rows ${esc((per.rows || []).join(", "))}</li>` : "")
    + (TB.pnl_unit === "lot" && (TB.lots || []).length ? `<li data-tip="${esc((TB.lot_rules || []).join(", "))}">lot size by date from the rules registry (${esc(TB.lots.join(", "))} units) ⓘ</li>` : TB.why ? `<li>money per unit: ${esc(TB.why)}</li>` : "")
    + (TB.notes || []).map((x) => `<li>${esc(x)}</li>`).join("")
    + `<li class="faint">${esc(r.fills || "")}</li>`);
  liTod(); liDist();
}

/* The run's money basis (one lot in force each session, else one unit) when the record has
   it; older runs carry only fractions of capital and get null. */
function liMoney(r) {
  const P = r && r.test_pnl;
  if (!P || !s5ok(P.net)) return null;
  return { net: P.net, gross: P.gross, costs: P.costs, cpt: P.cost_per_trade, dd: P.max_drawdown, ccy: P.currency || r.currency || "",
           unit: P.unit || "unit", basis: P.basis || "" };
}

/* First minute the model may enter, from its own header and the market's session: the
   generic form of the prototype's "range set" marker. */
function liEntryFrom(m) {
  if (!m) return null;
  const w = s5Directive(m.code, "window"), f = s5Directive(m.code, "skip_first"), op = s5min(LI.open);
  if (w && s5min(w) !== null) return { min: s5min(w), l: `ENTRY WINDOW ${w.replace("-", "–")}` };
  if (f && s5ok(f) && op !== null && +f > 0) return { min: op + +f, l: `ENTRIES FROM ${s5hm(op + +f)}` };
  return null;
}

function liTod() {
  const host = $("#li-tod"), r = LI.run;
  if (!host || !r) return;
  const B = r.time_of_day_basis || {}, all = r.time_of_day || [];
  const money = all.some((x) => s5ok(x.pnl));
  const b = all.filter((x) => s5ok(money ? x.pnl : x.total_return));
  if (!b.length) { host.innerHTML = `<div class="nd-note">No time-of-day table in the run.</div>`; return; }
  const mins = B.minutes || s5min(b[0].to) - s5min(b[0].from), ccy = B.currency || r.currency || "";
  s5Set("li-tod-t", `P&amp;L BY TIME OF DAY · ${mins}-MINUTE BUCKETS`);
  s5Set("li-tod-m", `<span data-tip="${esc([money ? B.pnl : B.total_return, B.clock, ...(B.notes || [])].filter(Boolean).join("\n"))}">TEST ${s5dmy(r.split).toUpperCase()} → ${s5dmy((r.data || {}).last).toUpperCase()} ⓘ</span>`);
  const v = b.map((x) => (money ? x.pnl : x.total_return * 100)), { W, H } = s5Box(host), m = { l: 54, r: 12, t: 22, b: 20 };
  const lo = Math.min(0, ...v), hi = Math.max(0, ...v), n = v.length, bw = (W - m.l - m.r) / n, Y = s5scale(lo, hi, H - m.b, m.t);
  const yl = (t) => (!t ? "0" : money ? s5k(t, ccy) : s5f(t, Math.abs(t) < 1 ? 1 : 0, true) + "%");
  let g = "";
  s5ticks(lo, hi, 4).forEach((t) => { g += `<line class="gr" x1="${m.l}" x2="${W - m.r}" y1="${Y(t)}" y2="${Y(t)}"/><text x="${m.l - 6}" y="${Y(t) + 3}" text-anchor="end">${yl(t)}</text>`; });
  let every = Math.max(1, Math.round(60 / mins));
  while (n / every > 9) every *= 2;
  v.forEach((x, i) => {
    const y0 = Y(0), y1 = Y(x), X = m.l + i * bw, q = b[i];
    const what = money ? `${s5money(x, ccy, true)} summed · ${s5money(q.pnl_per_session, ccy, true)} a session` : `${s5f(x, 2, true)}% of capital summed`;
    g += `<rect data-tip="${esc(`${q.from}–${q.to} · ${what} · in the market ${s5pct(q.in_market, 0)} of bars · ${s5pct(q.positive_sessions, 0)} of sessions positive`)}" x="${X + 1}" y="${Math.min(y0, y1)}" width="${Math.max(1, bw - 2)}" height="${Math.max(1, Math.abs(y1 - y0))}" fill="${x >= 0 ? "#23d18b" : "#ff5c5c"}" opacity=".78"/>`;
    if (i % every === 0) g += `<text x="${X + 1}" y="${H - 6}">${esc(q.from)}</text>`;
  });
  g += `<line class="ax" x1="${m.l}" x2="${W - m.r}" y1="${Y(0)}" y2="${Y(0)}"/>`;
  const ef = liEntryFrom(liModel()), f0 = s5min(b[0].from);
  if (ef && f0 !== null && ef.min > f0) {
    const ex = m.l + ((ef.min - f0) / mins) * bw;
    if (ex < W - m.r) g += `<line x1="${ex}" x2="${ex}" y1="${m.t}" y2="${H - m.b}" stroke="#5fa8dc" stroke-dasharray="2 3" opacity=".6"/><text x="${ex + 4}" y="${m.t + 8}" style="fill:#5fa8dc">${esc(ef.l)}</text>`;
  }
  const unit = B.pnl_unit === "lot" ? "1 LOT" : "1 UNIT";
  host.innerHTML = `<div class="lg"><span>${money ? `${esc(ccy)} · ${unit}${B.pnl_unit === "lot" ? " IN FORCE EACH SESSION" : ""}` : "% OF CAPITAL"} · SUMMED OVER ${fmt.i((r.data || {}).test_sessions)} TEST SESSIONS · AFTER COSTS · ${esc(String(B.clock || "exchange time").toUpperCase())}</span></div><svg>${g}</svg>`;
}

function liDist() {
  const host = $("#li-dist"), r = LI.run;
  if (!host || !r) return;
  const ps = r.per_session || {}, PM = ps.pnl && (ps.pnl.histogram || {}).counts ? ps.pnl : null, src = PM || ps;
  const h = src.histogram || {}, e = (h.edges || []).map((x) => (PM ? x : x * 100)), c = h.counts || [];
  const ccy = (r.time_of_day_basis || {}).currency || r.currency || "", unit = (r.test_pnl || {}).unit || "unit";
  s5Set("li-dist-m", `<span data-tip="${esc(PM ? `per session in ${ccy}, 1 ${unit}: p5 ${s5money(PM.p5, ccy, true)} · median ${s5money(PM.p50, ccy, true)} · p95 ${s5money(PM.p95, ccy, true)}; best ${(PM.best || {}).date} ${s5money((PM.best || {}).pnl, ccy, true)}; worst ${(PM.worst || {}).date} ${s5money((PM.worst || {}).pnl, ccy, true)}` : "")}">${fmt.i(ps.traded_sessions)} TRADED OF ${fmt.i(ps.sessions)} · WIN ${s5pct(ps.share_positive, 0)}${PM ? " ⓘ" : ""}</span>`);
  if (c.length < 1 || e.length !== c.length + 1) { host.innerHTML = `<div class="nd-note">No per-session distribution in the run.</div>`; return; }
  const { W, H } = s5Box(host), m = { l: 54, r: 12, t: 22, b: 20 };
  const X = s5scale(e[0], e[e.length - 1], m.l, W - m.r), Y = s5scale(0, Math.max(...c, 1), H - m.b, m.t);
  const xl = (t) => (!t ? "0" : PM ? s5k(t, ccy) : s5f(t, 1, true) + "%");
  let g = "";
  c.forEach((n, i) => {
    const mid = (e[i] + e[i + 1]) / 2;
    const rng = PM ? `${s5money(e[i], ccy, true)} to ${s5money(e[i + 1], ccy, true)}` : `${s5f(e[i], 2, true)}% to ${s5f(e[i + 1], 2, true)}%`;
    const fold = h.clipped && i === 0 && h.clipped.below ? ` (incl. ${h.clipped.below} further out)` : h.clipped && i === c.length - 1 && h.clipped.above ? ` (incl. ${h.clipped.above} further out)` : "";
    g += `<rect data-tip="${esc(`${rng} · ${n} sessions${fold}`)}" x="${X(e[i]) + 0.5}" y="${Y(n)}" width="${Math.max(1, X(e[i + 1]) - X(e[i]) - 1)}" height="${H - m.b - Y(n)}" fill="${mid >= 0 ? "#23d18b" : "#ff5c5c"}" opacity=".7"/>`;
  });
  s5ticks(e[0], e[e.length - 1], 6).forEach((t) => { g += `<text x="${X(t)}" y="${H - 6}" text-anchor="middle">${xl(t)}</text>`; });
  if (e[0] <= 0 && e[e.length - 1] >= 0) g += `<line x1="${X(0)}" x2="${X(0)}" y1="${m.t}" y2="${H - m.b}" stroke="#e6e1d6" opacity=".5"/>`;
  const traded = h.of === "traded sessions", cl = h.clipped || {};
  const tails = traded && (cl.below || cl.above) ? ` · TAILS BEYOND ${s5f((cl.tail || 0) * 100, 1)}% CLIPPED TO THE END BINS` : "";
  host.innerHTML = `<div class="lg"><span>${traded ? "TRADED SESSIONS" : "TEST SESSIONS"} · NET ${PM ? `${esc(ccy)} A SESSION · 1 ${esc(unit.toUpperCase())}` : "% OF CAPITAL A SESSION"}${traded ? tails : ` · ${c.length} BINS · SESSIONS WITHOUT A TRADE SIT IN THE 0 BIN`}</span></div><svg>${g}</svg>`;
}

function liLayout() { if ($("#li-root")) { liTod(); liDist(); } }

/* Minute-bar models are written in the daily Lab's editor; a new one starts from a header
   that already names this bar frequency. */
function liNewModel() {
  const tpl = `# hypothesis: \n# bars: ${liBars()}\nlong_when(change(close, 20) > 0)\n`, t0 = Date.now();
  show("lab", { symbol: LI.sym || undefined });
  const tick = () => { if ($("#lab-new") && LAB.models.length) labNewModel(tpl); else if (Date.now() - t0 < 8000) setTimeout(tick, 150); };
  setTimeout(tick, 150);
}

async function liSaveIfNeeded(m) {
  if (liSaved(m.name)) return;
  const r = await postJSON(`/api/lab/models/${encodeURIComponent(m.name)}`, { code: m.code }, "PUT");
  LI.ex = LI.ex.filter((x) => x.name !== m.name);
  LI.models.push(r.model);
}

async function liRun(code) {
  const m = liModel();
  if (LI.busy || !m || !LI.inst || !$("#li-root")) return;
  const my = LI.seq, tok = LI.runTok = (LI.runTok || 0) + 1;
  LI.busy = true;
  liMsg(code ? `editing models/${m.name}.shn and running it: a new trial` : `running ${m.name} on ${LI.inst.label} at ${liBars()}`, "busy");
  liPaint();
  try {
    await liSaveIfNeeded(m);
    if (code !== undefined) {
      const s = await postJSON(`/api/lab/models/${encodeURIComponent(m.name)}`, { code }, "PUT");
      const i = LI.models.findIndex((x) => x.name === m.name);
      if (i >= 0) LI.models[i] = s.model;
    }
    const res = await postJSON("/api/lab/run", { model: m.name, symbols: [LI.inst.id], bars: liBars(), costs: LAB.costs || "market" }, "POST");
    if (my !== LI.seq) return;
    const got = (res.runs || [])[0] || null, n = ((got || {}).trials || {}).n;
    if (m.name === LI.sel) LI.run = got;
    liMsg(`ran ${m.name} on ${LI.inst.label} at ${liBars()} · counted in the ledger (N=${n ?? "—"})`);
  } catch (e) {
    if (my !== LI.seq) return;
    liMsg(`not run: ${e.message}`, "bad");
  } finally {
    if (tok === LI.runTok) LI.busy = false;
    if (my === LI.seq) liPaint();
  }
}

function liChip(k, v) {
  const m = liModel();
  if (!m || LI.busy) return;
  liRun(s5SetDirective(m.code, k, v === "" ? null : v));
}

async function liPromote() {
  const r = LI.run;
  if (!r || !r.passes || LI.busy) return;
  try {
    const f = await postJSON("/api/forward/promote", { run_id: r.id });
    toast(`promoted: forward run ${f.id}`, "ok");
    show("forward");
  } catch (e) { liMsg(e.message, "bad"); }
}

/* Daily Lab: the PROMOTE button beside PATH TO LIVE, enabled only on a PASS. */
async function labPromote() {
  const r = labRow(LAB.board, LAB.sel.model, LAB.sel.sym);
  if (!r || !r.passes) return;
  try {
    const f = await postJSON("/api/forward/promote", { run_id: r.id });
    toast(`promoted: forward run ${f.id}`, "ok");
    show("forward");
  } catch (e) { labMsg(e.message, "bad"); }
}

/* ---------- FWD: paper forward runs ---------- */

const FW = { runs: [], sel: null, d: null, cands: [], busy: false, seq: 0 };

async function renderForward(view) {
  view.classList.add("lab-view");
  const my = ++FW.seq;
  view.innerHTML = `<div class="lab s5" id="fw-root">
  <div class="s5-row top" id="fw-top" style="--top-d:168px">
    <section class="s5-col grow">
      <div class="panel grow" data-p="list">
        <div class="panel-head"><span class="panel-title">FORWARD RUNS · PAPER</span>
          <span class="ph-r"><span class="panel-meta" id="fw-list-m">—</span><select class="s5-sel" id="fw-pick" style="max-width:280px" title="Lab runs: only one whose gate reads PASS can be promoted"></select><button class="tb" id="fw-promote" disabled>PROMOTE</button><button class="tb" id="fw-due" title="Advance every forward run to the last bar its source has (what your own cron or launchd would call)">RUN DUE</button></span></div>
        <div class="s5msg" id="fw-msg" hidden></div>
        <div class="pb" id="fw-list">${loading("reading forward runs")}</div>
      </div>
    </section>
  </div>
  <div class="hs" data-k="top" data-s="1" data-min="110" data-max="420" data-t="#fw-top"></div>
  <div class="s5-row fill" id="fw-detail">
    <section class="s5-col grow">
      <div class="panel grow" data-p="chart">
        <div class="panel-head"><span class="panel-title" id="fw-d-t">—</span><span class="panel-meta" id="fw-d-m">—</span></div>
        <div class="vd1" id="fw-vd">—</div>
        <div class="pb" style="overflow:hidden"><div class="ch" id="fw-chart"></div></div>
      </div>
    </section>
    <div class="vs" data-k="cr" data-s="-1" data-min="320" data-max="640" data-t="#fw-cr"></div>
    <section class="s5-col r" id="fw-cr" style="flex-basis:var(--cr, 440px)">
      <div class="panel" data-p="kv">
        <div class="panel-head"><span class="panel-title" id="fw-kv-t">SINCE PROMOTION · PAPER</span></div>
        <div class="refused" id="fw-status" hidden></div>
        <div class="kl" id="fw-kv"></div>
      </div>
      <div class="panel grow" data-p="ledger">
        <div class="panel-head"><span class="panel-title">LEDGER · APPEND-ONLY</span><span class="panel-meta" id="fw-lg-m">—</span></div>
        <div class="pb"><table class="lt" id="fw-lt"></table></div>
      </div>
    </section>
  </div>
  <div class="lab-tip"></div><div class="lab-sz"></div></div>`;
  s5Chrome("FORWARD · PAPER", "FWD · FWD PROMOTE <b>RUN</b> · FWD RUN-DUE · NO ORDERS ARE EVER SENT", "PAPER ONLY · NO BROKER ORDER PATH");
  $("#fw-due").onclick = () => fwRunDue();
  $("#fw-promote").onclick = () => fwPromote($("#fw-pick").value);
  $("#fw-pick").onchange = () => fwPickState();
  $("#fw-list").onclick = (e) => { const tr = e.target.closest("tr[data-id]"); if (tr) { FW.sel = tr.dataset.id; fwList(); fwDetail(); } };
  await labPanesLoad(state.wsName || "main");
  if (my !== FW.seq || !$("#fw-root")) return;
  s5Panes($("#fw-root"), "fwd", () => fwChart());
  await fwLoad();
}

async function fwLoad() {
  const my = FW.seq;
  const [L, B, I] = await Promise.all([getJSON("/api/forward").catch((e) => ({ error: e.message, runs: [] })),
    getJSON("/api/lab/board").catch(() => ({ board: { rows: [] } })), getJSON("/api/intraday/runs").catch(() => ({ runs: [] }))]);
  if (my !== FW.seq || !$("#fw-root")) return;
  if (L.error) fwMsg(`forward runs did not load: ${L.error}`, "bad");
  FW.runs = L.runs || [];
  if (!FW.runs.some((r) => r.id === FW.sel)) FW.sel = (FW.runs[0] || {}).id || null;
  const daily = ((B.board || {}).rows || []).map((r) => ({ id: r.id, model: r.model, symbol: r.symbol, bars: r.bars || "1d", pass: !!r.passes }));
  const minute = (I.runs || []).map((r) => ({ id: r.id, model: r.model, symbol: r.symbol, bars: r.bars, pass: !!r.passes }));
  FW.cands = [...daily, ...minute];
  $("#fw-pick").innerHTML = FW.cands.length
    ? FW.cands.map((c) => `<option value="${esc(c.id)}">${esc(`${s5name(c.model)} · ${c.symbol} · ${c.bars} · ${c.pass ? "PASS" : "FAIL"}`.toUpperCase())}</option>`).join("")
    : `<option value="">NO LAB RUNS</option>`;
  $("#fw-pick").disabled = !FW.cands.length;
  fwPickState(); fwList(); await fwDetail();
}

function fwPickState() {
  const c = FW.cands.find((x) => x.id === $("#fw-pick").value), b = $("#fw-promote");
  b.disabled = FW.busy || !(c && c.pass);
  b.title = c && c.pass ? "Freeze this run: code, settings, costs and bar frequency" : "Only a Lab run whose gate reads PASS can be promoted";
}

function fwMsg(text, kind = "") { const el = $("#fw-msg"); if (!el) return; el.hidden = !text; el.className = `s5msg ${kind}`; el.textContent = text || ""; }

function fwList() {
  const empty = !FW.runs.length, top = $("#fw-top");
  if (!top) return;
  $("#fw-detail").hidden = empty;
  $(".hs[data-k=top]", $("#fw-root")).hidden = empty;
  top.classList.toggle("fill", empty);
  const looks = (FW.d && FW.d.looks || []).map((l) => l.look);
  s5Set("fw-list-m", `${FW.runs.length} RUN${FW.runs.length === 1 ? "" : "S"}${looks.length ? ` · LOOKS AT ${looks.join(" / ")} SESSIONS` : ""}`);
  s5Set("s5-chip", `${FW.runs.length} RUN${FW.runs.length === 1 ? "" : "S"} · PAPER`);
  s5Set("fw-list", empty ? s5FwdEmptyHtml() : s5FwdListHtml(FW.runs, FW.sel));
}

async function fwDetail() {
  const my = FW.seq;
  FW.d = null;
  if (!FW.sel) return;
  try { FW.d = await getJSON(`/api/forward/${encodeURIComponent(FW.sel)}?tail=5000`); } catch (e) { fwMsg(`run ${FW.sel} did not load: ${e.message}`, "bad"); return; }
  if (my !== FW.seq || !$("#fw-root")) return;
  const d = FW.d, s = d.stats || {}, ccy = d.currency;
  fwList();
  s5Set("fw-d-t", `<b>${esc(s5name(d.model).toUpperCase())}</b> · ${esc(d.symbol)} · ${esc(d.bars)}`);
  s5Set("fw-d-m", `PROMOTED ${s5dmy(d.promoted_at).toUpperCase()}${s.last ? ` → ${s5dmy(s.last).toUpperCase()}` : ""}`);
  const word = d.alarm === true ? (/decay|below/i.test(d.verdict || "") ? `<b class="no">Decay alarm.</b>` : `<b class="am">Outside the band.</b>`)
    : d.alarm === false ? `<b class="ok">On track.</b>` : `<b class="am">No verdict yet.</b>`;
  s5Set("fw-vd", `${word} ${esc(d.verdict || "")}`);
  const odd = d.status !== "active" || d.model_edited_since;
  const st = $("#fw-status");
  st.hidden = !odd;
  const halted = /^halted/i.test(d.status || "");
  st.innerHTML = odd ? `<b>${esc(String(d.status || "").toUpperCase().split(":")[0])}</b><br>${esc(d.status)}`
    + (halted ? "<br>A tripped risk governor stays tripped: only promoting the model again (a new forward run) re-arms it." : "")
    + (d.model_edited_note ? `<br>${esc(d.model_edited_note)}` : "") : "";
  s5Set("fw-kv-t", `SINCE PROMOTION · PAPER · ${esc(ccy || "")}`);
  const row = (k, v) => `<div class="r"><span>${k}</span><span>${v}</span></div>`;
  const rk = d.risk || {};
  s5Set("fw-kv", row("SESSIONS", s5ok(s.sessions) ? fmt.i(s.sessions) : "—")
    + row("TRADES CLOSED", `${s5ok(s.trades) ? fmt.i(s.trades) : "—"}${s5ok(s.expected_trades) ? ` <small>BACKTEST PACE ${s5f(s.expected_trades, 1)}</small>` : ""}`)
    + row("P&amp;L", `<span class="${s5cls(s.pnl)}">${s5money(s.pnl, ccy, true)}</span> <small>${s5pct(s.pnl_pct, 2, true)}</small>`)
    + row("SHARPE · ANNUALISED", s5f(s.sharpe, 2))
    + row("MAX DRAWDOWN", `<span class="neg">${s5pct(s.max_drawdown, 1)}</span>`)
    + row("CAPITAL · PAPER", s5money(d.capital, ccy))
    + row("ORDERS CHECKED · REFUSED", `${s5ok(rk.orders_checked) ? fmt.i(rk.orders_checked) : "—"} · ${s5ok(rk.refused) ? fmt.i(rk.refused) : "—"}`));
  const L = d.ledger || [];
  s5Set("fw-lg-m", `LAST ${Math.min(8, L.length)} OF ${fmt.i(d.ledger_rows)} ROWS`);
  s5Set("fw-lt", s5LedgerRows(L, ccy));
  fwChart();
}

/* Forward closed-trade return (compounded, the looks' basis) against the backtest's trade
   Monte Carlo band drawn per session; verdict dots only where a look has been written. */
function fwChart() {
  const host = $("#fw-chart"), d = FW.d;
  if (!host || !d) return;
  const BS = d.band_series || {}, pts = ((d.forward_series || {}).points || []).filter((p) => s5ok(p.closed_return));
  const looks = d.looks || [], hasBand = (BS.sessions || []).length > 1 && !BS.reason;
  const pc = (v) => (s5ok(v) ? v * 100 : null);
  const f = pts.map((p) => ({ n: p.n, v: pc(p.closed_return), s: p.session, mtm: pc(p.pnl_pct), k: p.closed_trades }));
  const band = hasBand ? BS.sessions.map((n, i) => ({ n, p5: pc(BS.p5[i]), p50: pc(BS.p50[i]), p95: pc(BS.p95[i]), k: BS.expected_trades[i] })) : [];
  const written = looks.filter((l) => l.status === "written" && l.band && s5ok(l.band.forward));
  const n = Math.max(f.length ? f[f.length - 1].n : 0, band.length ? band[band.length - 1].n : 0, ...looks.map((l) => l.look), 1);
  const all = [0, ...f.map((x) => x.v), ...band.flatMap((x) => [x.p5, x.p95]), ...written.map((l) => pc(l.band.forward))].filter(Number.isFinite);
  const lo = Math.min(...all), hi = Math.max(...all, lo + 1e-6);
  const { W, H } = s5Box(host), m = { l: 56, r: 16, t: 40, b: 30 };
  const X = s5scale(0, n, m.l, W - m.r), Y = s5scale(lo, hi, H - m.b, m.t);
  let g = "";
  s5ticks(lo, hi, 5).forEach((t) => { g += `<line class="gr" x1="${m.l}" x2="${W - m.r}" y1="${Y(t)}" y2="${Y(t)}"/><text x="${m.l - 6}" y="${Y(t) + 3}" text-anchor="end">${t ? s5f(t, Math.abs(t) < 1 ? 2 : 1, true) + "%" : "0"}</text>`; });
  if (band.length) {
    const P = (k) => band.map((x) => `${X(x.n).toFixed(1)},${Y(x[k]).toFixed(1)}`);
    g += `<path d="M${P("p95").join(" L")} L${P("p5").reverse().join(" L")}Z" fill="rgba(95,168,220,.13)" stroke="rgba(95,168,220,.35)" stroke-width="1"/>`;
    g += `<path d="M${P("p50").join(" L")}" fill="none" stroke="#5fa8dc" stroke-dasharray="3 3" opacity=".7"/>`;
  }
  g += `<line class="ax" x1="${m.l}" x2="${W - m.r}" y1="${Y(0)}" y2="${Y(0)}"/>`;
  if (f.length) g += `<path d="M${X(0)},${Y(0)} ${f.map((x) => `L${X(x.n).toFixed(1)},${Y(x.v).toFixed(1)}`).join(" ")}" fill="none" stroke="#ffa62b" stroke-width="1.6"/>`;
  looks.forEach((l) => {
    const x = X(l.look), done = l.status === "written";
    const an = x > W - m.r - 30 ? "end" : "middle";
    g += `<line x1="${x}" x2="${x}" y1="${m.t}" y2="${H - m.b}" stroke="${done ? "#e6e1d6" : "#63605a"}" stroke-dasharray="2 3" opacity="${done ? 0.55 : 0.4}"/><text x="${an === "end" ? x + 4 : x}" y="${m.t - 6}" text-anchor="${an}" style="fill:${done ? "#e6e1d6" : "#63605a"};letter-spacing:.1em">LOOK ${l.look}</text>`;
  });
  written.forEach((l) => {
    const b = l.band, tip = `look ${l.look}: forward ${s5pct(b.forward, 2, true)} · band ${s5pct(b.p5, 2, true)} to ${s5pct(b.p95, 2, true)} · ${b.side || ""}\n${l.verdict || ""}`;
    g += `<circle data-tip="${esc(tip)}" cx="${X(l.look)}" cy="${Y(pc(b.forward))}" r="4" fill="${b.side === "inside" ? "#23d18b" : b.side === "below" ? "#ff5c5c" : "#ffa62b"}" stroke="#000"/>`;
  });
  const promo = String(d.promoted_at || "").slice(0, 10);
  g += `<text x="${X(0)}" y="${H - 8}" text-anchor="start">${s5dmy(promo)}</text>`;
  written.forEach((l) => { const p = f.find((x) => x.n === l.look); if (p) g += `<text x="${X(l.look)}" y="${H - 8}" text-anchor="middle">S${l.look} · ${s5dmy(p.s)}</text>`; });
  if (f.length && !written.some((l) => Math.abs(X(l.look) - X(f[f.length - 1].n)) < 130)) g += `<text x="${X(f[f.length - 1].n)}" y="${H - 8}" text-anchor="${f[f.length - 1].n > n * 0.85 ? "end" : "middle"}">S${f[f.length - 1].n} · ${s5dmy(f[f.length - 1].s)}</text>`;
  const bTip = BS.basis ? `${BS.basis}; ${fmt.i(BS.paths)} paths, seed ${BS.seed}; ${s5f(BS.trades_per_session, 2)} trades a session in the backtest. Drawn, never judged: verdicts come only at the looks.` : "";
  const lg = `<div class="lg"><span class="a"><i></i>FORWARD · CLOSED TRADES COMPOUNDED</span>`
    + (band.length ? `<span class="b"><i class="band"></i>BACKTEST 5–95% · ${fmt.i(BS.paths)} PATHS</span><span class="b"><i class="dash"></i>MEDIAN</span>` : `<span>NO BAND: ${esc(String(BS.reason || "none in the response").toUpperCase())}</span>`)
    + `<span>% · X = SESSIONS SINCE PROMOTION</span></div>`;
  host.innerHTML = lg + (f.length ? "" : `<div class="nd-note" style="position:absolute;top:22px;left:0">No session marked yet: RUN DUE appends the bars that arrived after ${esc(d.forward_after || "promotion")}.</div>`) + `<svg>${g}</svg>`;
  const vd = $("#fw-vd");
  if (vd) vd.dataset.tip = bTip;
}

async function fwPromote(id) {
  const c = FW.cands.find((x) => x.id === id);
  if (!c || !c.pass || FW.busy) return;
  FW.busy = true; fwPickState();
  try {
    const f = await postJSON("/api/forward/promote", { run_id: id });
    FW.sel = f.id;
    fwMsg(`promoted ${s5name(f.model)} on ${f.symbol} as ${f.id}; first forward bar: ${f.first_forward_bar}`);
  } catch (e) { fwMsg(e.message, "bad"); }
  FW.busy = false;
  await fwLoad();
}

async function fwRunDue() {
  if (FW.busy) return;
  FW.busy = true; $("#fw-due").disabled = true; fwMsg("advancing every forward run…", "busy");
  try {
    const r = await postJSON("/api/forward/run-due", {});
    const rs = r.runs || [];
    fwMsg(rs.length ? rs.map((x) => `${x.id}: ${x.error ? x.error : `${x.added} rows added${(x.looks_written || []).length ? `, look ${x.looks_written.join(", ")} written` : ""}${x.note ? ` (${x.note})` : ""}`}`).join(" · ") : "no forward runs to advance", rs.some((x) => x.error) ? "bad" : "");
  } catch (e) { fwMsg(e.message, "bad"); }
  FW.busy = false; if ($("#fw-due")) $("#fw-due").disabled = false;
  await fwLoad();
}

function fwdCommand(args) {
  const a = (args || []).map(String), verb = (a[0] || "").toLowerCase();
  if (verb === "promote" && a[1]) {
    if (state.view !== "forward") show("forward");
    postJSON("/api/forward/promote", { run_id: a[1] }).then((f) => { toast(`promoted: forward run ${f.id}`, "ok"); show("forward"); })
      .catch((e) => toast(e.message, "err"));
    return;
  }
  if (verb === "run-due" || verb === "due") {
    if (state.view !== "forward") { show("forward"); setTimeout(() => $("#fw-due") && fwRunDue(), 600); } else fwRunDue();
    return;
  }
  show("forward");
}
/* ---------- end STAGE 5 ---------- */

const RENDER = {
  pulse: renderPulse, chart: renderChart, chain: renderChain, payoff: renderPayoff,
  iv: renderIV, volume: renderVolume, news: renderNews, backtest: renderBacktest,
  tape: renderTape, screener: renderScreener, signals: renderSignals,
  fiidii: renderFiiDii, oicharts: renderOICharts, oieod: renderOIEOD, heatmap: renderHeatmap,
  calendar: renderCalendar, analyse: renderAnalyse,
  portfolio: renderPortfolio, alerts: renderAlerts,
  datastore: renderDatastore, workspace: renderWorkspace, viz: renderViz,
  mlstudio: renderMLStudio, brief: renderBrief, macro: renderMacro, lab: renderLab,
  optlab: renderOptLab, forward: renderForward,
};

/* ---------- websocket ---------- */

let ws = null;
/* THE BACKSTOP. Views are written by hand and some forget to catch; this one
   caught a view that awaited three fetches with no error path at all, so a
   single failed request left its spinner on screen forever with nothing to
   click and nothing to read.

   Any unhandled rejection replaces every visible spinner with the actual
   error. It is deliberately blunt: a wrong-looking error beats a spinner that
   lies about still working. */
function wireFailureNet() {
  const show_ = (msg) => {
    const spinners = document.querySelectorAll(".loading");
    if (!spinners.length) return;
    spinners.forEach((el) => {
      el.outerHTML = `<div class="empty load-failed" style="padding:12px 14px">
        <b class="bad">this did not load</b>
        <div style="margin-top:5px;font-size:11px">${esc(String(msg))}</div>
        <div class="faint" style="margin-top:6px;font-size:11px">
          Nothing was changed. Re-run the view to try again — if the server was
          restarted, reload the page so the app code matches it.</div></div>`;
    });
  };
  window.addEventListener("unhandledrejection", (e) => {
    show_(e.reason && e.reason.message ? e.reason.message : e.reason);
  });
  window.addEventListener("error", (e) => {
    if (e.message) show_(e.message);
  });
}

function bootChrome() {
  wireFailureNet();
  wireCmdline();
  // Raw intervals on purpose: addTimer timers die on every view switch,
  // and the header outlives views.
  paintPnlChip(); paintCommodities();
  setInterval(paintPnlChip, 30000);
  setInterval(paintCommodities, 60000);
  setInterval(paintEodChip, 600000);
}

function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  if (!window._chromeBooted) { window._chromeBooted = true; bootChrome(); }
  ws = new WebSocket(`${proto}://${location.host}/ws/ticks`);
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "hello") {
      state.feedClaim = msg.live ? "kite" : msg.feed === "none" ? "none" : "demo";
      state.feedReason = msg.reason || "";
      state.wsDown = false;
      state.autoSubs = new Set(msg.symbols || []);
      syncViewSub(true);   // reconnect: the new connection knows nothing
      paintFeed();
      updateStatusbar();
      paintEodChip();
    } else if (msg.type === "subs") {
      if (msg.unknown && msg.unknown.length) {
        // The feed cannot stream these (not on NSE, or no resolver). Saying
        // so beats a tape that just never mentions them.
        toast(`no live feed for ${msg.unknown.join(", ")}`, "alert");
      }
    } else if (msg.type === "error") {
      console.warn("tick bus:", msg.message);
    } else if (msg.type === "ticks") {
      state.tickCount += msg.data.length;
      state.lastTickAt = Date.now();
      paintFeed();
      msg.data.forEach((t) => {
        t._at = new Date(state.lastTickAt);
        const prev = state.tickStore.get(t.symbol);
        state.tickStore.set(t.symbol, t);
        // Uptick / downtick against this symbol's own previous print, which is
        // what a tape shows. Not against the previous close.
        state.tape.unshift({
          at: state.lastTickAt, symbol: t.symbol, ltp: t.ltp,
          dir: prev ? Math.sign(t.ltp - prev.ltp) : 0,
          change_pct: t.change_pct, volume: t.volume,
        });
        if (state.tape.length > state.tapeMax) state.tape.length = state.tapeMax;
        liveUpdatePulse(t);
        if (state.view === "portfolio") paintLiveDelta();
      });
      updateStatusbar();
    } else if (msg.type === "alert") {
      toast(msg.message, "alert");
    }
  };
  ws.onclose = () => {
    state.wsDown = true;
    paintFeed();
    $("#stream-dot").className = "dot down";
    $("#stream-label").textContent = "RECONNECTING";
    setTimeout(connectWS, 2500);
  };
}

// A feed with no tick for this long is not live, whatever it claimed on
// connect. Two minutes is comfortably longer than any real gap in NSE hours
// and far shorter than a session, so a dead token degrades within a screen
// refresh rather than at the closing bell.
const STALE_AFTER_MS = 120_000;

function feedState() {
  if (state.feedClaim === null) return "CONNECTING";
  if (state.feedClaim === "none") return "NONE";
  if (state.feedClaim !== "kite") return "DEMO";
  if (!state.lastTickAt) return "WAITING";
  return (Date.now() - state.lastTickAt) > STALE_AFTER_MS ? "STALE" : "LIVE";
}

const FEED_UI = {
  CONNECTING: { dot: "",      label: "CONNECTING",  cls: "" },
  WAITING:    { dot: "wait",  label: "NO TICKS YET", cls: "warn" },
  LIVE:       { dot: "live",  label: "LIVE TICKS",  cls: "ok" },
  STALE:      { dot: "stale", label: "STALE",       cls: "warn" },
  DEMO:       { dot: "demo",  label: "DEMO FEED",   cls: "warn" },
  NONE:       { dot: "wait",  label: "EOD",         cls: "warn" },
  DOWN:       { dot: "down",  label: "RECONNECTING", cls: "warn" },
};

function noTicks() {
  return state.feedClaim === "none" ? `no live ticks — ${state.feedReason}` : "waiting for ticks…";
}

function dayMove(px, prev) {
  const chg = px / prev - 1;
  return { chg, text: `${px >= prev ? "+" : ""}${fmt.n(px - prev)} ${fmt.pct(chg)}` };
}

function feedLabel(ui) {
  return ui === FEED_UI.NONE && state.eod && state.eod.date
    ? `EOD · ${state.eod.source} · ${state.eod.date}` : ui.label;
}

async function paintEodChip() {
  if (state.feedClaim !== "none") return;
  try {
    const d = await getJSON(`/api/eod/${encodeURIComponent(TICK_TO_PULSE.NIFTY)}`);
    state.eod = { source: d.source, date: d.date };
  } catch (e) { state.eod = { why: e.message }; }
  paintFeed();
}

function paintFeed() {
  const ui = FEED_UI[state.wsDown ? "DOWN" : feedState()];
  const dot = $("#stream-dot"), lab = $("#stream-label");
  if (dot) dot.className = `dot ${ui.dot}`;
  if (lab) {
    lab.textContent = feedLabel(ui) + (state.tickCount ? ` · ${fmt.compact(state.tickCount)}` : "");
    lab.className = ui.cls;
    lab.title = state.lastTickAt
      ? `last tick ${fmt.ist(new Date(state.lastTickAt))}`
      : state.feedClaim === "none"
        ? (state.eod && state.eod.why ? `${noTicks()} · no end-of-day close: ${state.eod.why}` : noTicks())
        : "no tick has arrived on this connection";
  }
  updateStatusbar();
}

/* ---------- header chrome: P&L chip + MCX strip -------------------------- */

async function paintPnlChip() {
  const el = $("#pnl-chip");
  if (!el) return;
  try {
    const d = await getJSON("/api/portfolio");
    const pnl = (d.realized_pnl || 0) + (d.unrealized_pnl || 0);
    el.innerHTML = `P&L <b class="${cls(pnl)}">${pnl >= 0 ? "+" : ""}${fmt.n(pnl)}</b>`;
    el.title = `paper book · equity ${fmt.n(d.equity)} · realized ${fmt.n(d.realized_pnl || 0)} · unrealized ${fmt.n(d.unrealized_pnl || 0)}`;
  } catch { el.textContent = "P&L —"; }
}

async function paintCommodities() {
  const el = $("#cmdty-strip");
  if (!el) return;
  try {
    const d = await getJSON("/api/commodities");
    el.hidden = false;
    el.innerHTML = d.rows.map((r) => `
      <span class="cmdty"><span class="cm-name">${esc(r.name)}</span>
        <span class="cm-px">${r.ltp != null ? fmt.n(r.ltp) : "—"}</span>
        <span class="${r.chg_pct != null ? cls(r.chg_pct) : "faint"}">${r.chg_pct != null ? fmt.pct(r.chg_pct / 100) : ""}</span></span>`
    ).join("") + `<span class="faint" style="margin-left:auto;font-size:9px">${esc(d.source)}</span>`;
  } catch {
    // No live Kite session: the strip hides rather than showing dollar
    // lookalikes labelled MCX.
    el.hidden = true;
  }
}

/* ---------- data age ----------------------------------------------------- */
/* Three different claims, never conflated:
     AS OF <t>   the source said this was true at t. Real provenance.
     FETCHED <t> we asked at t; the source published no time of its own.
     RENDERED <t> the browser drew it at t and nobody knows how old it is.
   The old stamp() printed the browser clock in every case, so a chain that
   was ninety seconds stale looked exactly as current as one a tick old. */

function ageOf(iso) {
  if (!iso) return null;
  const ms = Date.now() - Date.parse(iso);
  return Number.isFinite(ms) ? ms : null;
}

function ageClass(ms, warn = 30_000, bad = 120_000) {
  if (ms === null) return "";
  return ms > bad ? "down" : ms > warn ? "warn" : "";
}

function ageText(ms) {
  if (ms === null) return "";
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  return m < 60 ? `${m}m${String(s % 60).padStart(2, "0")}s` : `${Math.floor(m / 60)}h${m % 60}m`;
}

/* Renders the age badge for a panel. Pass the payload's as_of when it has one. */
function ageStamp(as_of, { fetched = true } = {}) {
  const ms = ageOf(as_of);
  if (ms === null) {
    return `<span class="age" title="the source published no timestamp; this is when the request was made">`
         + `${fetched ? "FETCHED" : "RENDERED"} ${fmt.ist()}</span>`;
  }
  return `<span class="age ${ageClass(ms)}" title="source timestamp ${new Date(as_of).toLocaleString()}">`
       + `AS OF ${fmt.ist(new Date(as_of))} · ${ageText(ms)} OLD</span>`;
}

const TICK_TO_PULSE = { NIFTY: "^NSEI", BANKNIFTY: "^NSEBANK" };
function liveUpdatePulse(t) {
  if (state.view !== "pulse") return;
  // Stricter than the old streamLive check: a feed that claimed kite but has
  // gone quiet must not keep painting either, because the last print it sent
  // stops being a price the moment it stops being current.
  if (feedState() !== "LIVE") return;
  const target = TICK_TO_PULSE[t.symbol] || `${t.symbol}.NS`;
  const row = document.querySelector(`tr[data-symbol="${target}"], tr[data-symbol="${t.symbol}"]`);
  if (!row) return;
  const px = row.querySelector(".px"), chg = row.querySelector(".chg");
  const old = parseFloat(px.textContent.replace(/,/g, ""));
  if (!isNaN(old) && Math.abs(old - t.ltp) > 1e-9) {
    px.textContent = fmt.n(t.ltp);
    chg.textContent = fmt.pct(t.change_pct);
    chg.className = `chg ${cls(t.change_pct)}`;
    // The flash says "this just moved", not "this is a strobe". Indices
    // print several times a second, and re-triggering the animation per
    // tick turned the board into a hazard light - one flash per symbol
    // per 2s carries the same information without the assault.
    state._flashAt = state._flashAt || new Map();
    const last = state._flashAt.get(t.symbol) || 0;
    if (Date.now() - last > 2000) {
      state._flashAt.set(t.symbol, Date.now());
      row.classList.remove("flash-up", "flash-down");
      void row.offsetWidth;
      row.classList.add(t.ltp >= old ? "flash-up" : "flash-down");
    }
  }
}

/* ---------- statusbar ---------- */

function updateStatusbar() {
  const wsEl = $("#sb-ws");
  if (wsEl) {
    const u = FEED_UI[state.wsDown ? "DOWN" : feedState()];
    wsEl.innerHTML = `WS ${u.cls ? `<span class="${u.cls}">${esc(feedLabel(u))}</span>` : u.label}`;
  }
  const ticksEl = $("#sb-ticks");
  if (ticksEl) ticksEl.textContent =
    `${state.tickCount.toLocaleString()} TICKS${state.lastTickAt ? ` · LAST ${fmt.ist(state.lastTickAt)}` : ""}`;
  const apiEl = $("#sb-api");
  if (apiEl && apiStats.calls) apiEl.textContent =
    `API ${apiStats.lastMs}ms ${apiStats.lastPath.replace("/api/", "")} · ${apiStats.calls} CALLS`;
}

/* ---------- command palette ---------- */

const PALETTE_HINTS = ["oc NIFTY", "pay NIFTY iron_condor", "iv BANKNIFTY",
  "qnt NIFTY", "lab AAPL vs QQQ", "c RELIANCE 1y", "news RELIANCE", "vol SBIN",
  "lab NIFTY golden_cross", "scr banks rsi<40", "tape", "alert NIFTY > 24000"];

function openPalette() {
  $("#palette-backdrop").hidden = false;
  const inp = $("#palette-input");
  inp.value = "";
  inp.focus();
  $("#palette-hints").innerHTML = PALETTE_HINTS.map((h) =>
    `<span class="badge" onclick="runCommand('${h}');closePalette()">${h}</span>`).join("");
}
function closePalette() { $("#palette-backdrop").hidden = true; }
window.closePalette = closePalette;

/* V3 command line: the palette's parser, always one keystroke away.
   Bare rail mnemonics (OPT/PRT/…) map onto the same handlers, so the
   muscle memory from the rail carries straight into the prompt. */
const CODE_ALIAS = { OPT: "oc", PRT: "portfolio", PLS: "pulse", ANL: "analyse",
                     CHT: "c", TPE: "tape", ALR: "alerts", DTA: "datastore",
                     ANA: "brief", BRF: "brief", QNT: "qnt", SCR: "screener",
                     SIG: "signals", FII: "fiidii", OIC: "oicharts", OIE: "oieod",
                     MAP: "heatmap", CAL: "calendar", WSP: "workspace",
                     VOL: "iv", FLW: "volume", NWS: "news", BTL: "btl", BLD: "backtest",
                     MLS: "mlstudio", PAY: "payoff", MAC: "macro", LAB: "lab",
                     OPTL: "optl", FWD: "fwd" };

/* ---------- plugins ----------
   A local edition adds screens through /api/plugins. Each module calls
   registerView; the router, command bar and ANL hub then treat it like a
   core view. */
window.shunkan = {
  registerView({ id, code, label, render, symbol = false, group = "CONTEXT", blurb = "" }) {
    RENDER[id] = render;
    if (code) CODE_ALIAS[code] = id;
    if (symbol) SYMBOL_VIEWS.add(id);
    const g = ANL_GROUPS.find(([t]) => t === group) || ANL_GROUPS[ANL_GROUPS.length - 1];
    if (!g[1].some(([v]) => v === id)) g[1].push([id, code, label, blurb]);
    ANL_VIEWS.add(id);
  },
};

async function loadPlugins() {
  let views = [];
  try { views = await getJSON("/api/plugins"); } catch { return; }
  window.__deskViews = Object.fromEntries(views.map((v) => [v.id, v]));
  for (const m of new Set(views.map((v) => v.module))) {
    try { await import(m); } catch (e) { console.error("plugin module failed", m, e); }
  }
}
/* ---------- end plugins ---------- */

function wireCmdline() {
  const inp = $("#cl-input");
  if (!inp) return;
  inp.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    const v = inp.value.trim();
    if (!v) return;
    const tok = v.split(/\s+/);
    const alias = CODE_ALIAS[tok[0].toUpperCase()];
    runCommand(alias ? [alias, ...tok.slice(1)].join(" ") : v);
    inp.value = "";
    inp.blur();
  });
  window.addEventListener("keydown", (e) => {
    if (e.key === "/" && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || "")) {
      e.preventDefault();
      inp.focus();
    }
  });
}

function runCommand(line) {
  const tok = line.trim().split(/\s+/);
  if (!tok[0]) return;
  const cmd = tok[0].toLowerCase();
  const sym = tok[1] ? tok[1].toUpperCase() : undefined;
  const replay = /^@\d{4}-\d{2}-\d{2}$/.test(tok[2] || "") ? tok[2].slice(1) : undefined;
  const route = {
    cmp: () => show("company", { symbol: sym }), des: () => show("company", { symbol: sym }),
    mf: () => show("funds", { q: tok.slice(1).join(" ") }),
    fund: () => show("funds", { q: tok.slice(1).join(" ") }),
    pulse: () => show("pulse"), p: () => show("pulse"),
    c: () => { if (tok[2]) state.chartPeriod = tok[2]; show("chart", { symbol: sym }); },
    chart: () => show("chart", { symbol: sym }), q: () => show("chart", { symbol: sym }),
    oc: () => (/^lab$/i.test(tok[1] || "") ? show("optlab", { symbol: tok[2] ? tok[2].toUpperCase() : undefined }) : show("chain", { symbol: sym, on: replay })),
    chain: () => show("chain", { symbol: sym, on: replay }),
    optl: () => show("optlab", { symbol: sym }), optlab: () => show("optlab", { symbol: sym }),
    fwd: () => fwdCommand(tok.slice(1)), forward: () => fwdCommand(tok.slice(1)),
    pay: () => show("payoff", { symbol: sym, strategy: tok[2] }),
    payoff: () => show("payoff", { symbol: sym, strategy: tok[2] }),
    iv: () => show("iv", { symbol: sym }),
    vol: () => show("volume", { symbol: sym }), volume: () => show("volume", { symbol: sym }),
    n: () => show("news", { symbol: sym }), news: () => show("news", { symbol: sym }),
    lab: () => labCommand(tok.slice(1)), robust: () => labCommand(tok.slice(1), { robust: true }),
    run: () => labRunCmd(tok.slice(1)),
    bt: () => labMoved("bt", tok.slice(1)), wf: () => labMoved("wf", tok.slice(1)),
    mc: () => labMoved("mc", tok.slice(1)), btl: () => labMoved("btl", tok.slice(1)),
    bld: () => show("backtest", { symbol: sym }),
    qnt: () => show("viz", { symbol: sym }), viz: () => show("viz", { symbol: sym }),
    ml: () => show("mlstudio", { symbol: sym }), mls: () => show("mlstudio", { symbol: sym }),
    brf: () => show("brief", { symbol: sym }), brief: () => show("brief", { symbol: sym }),
    surface: () => show("viz", { symbol: sym, tab: "surface" }),
    greeks: () => show("viz", { symbol: sym, tab: "greeks" }),
    swarm: () => labMoved("swarm", tok.slice(1)),
    tape: () => show("tape"), live: () => show("tape"),
    wsp: () => show("workspace"), work: () => show("workspace"), workspace: () => show("workspace"),
    scr: () => show("screener"), screen: () => show("screener"),
    port: () => show("portfolio"), portfolio: () => show("portfolio"),
    alerts: () => show("alerts"),
    alert: async () => {
      try {
        const res = await postJSON("/api/alerts", { rule: tok.slice(1).join(" ") });
        toast(`ARMED: ${res.text}`, "ok");
      } catch (e) { toast(e.message, "err"); }
    },
  };
  if (Object.hasOwn(route, cmd)) route[cmd]();
  else if (Object.hasOwn(RENDER, cmd)) show(cmd, sym && SYMBOL_VIEWS.has(cmd) ? { symbol: sym } : {});
  else toast(`Unknown command "${cmd}" — try oc, pay, iv, c, news, lab, tape`, "err");
}
window.runCommand = runCommand;

/* ---------- status / clock / window controls ---------- */

async function refreshStatus() {
  try {
    const s = await getJSON("/api/status");
    $("#chip-session").innerHTML =
      `NSE <b class="${s.session.open ? "ok" : ""}">${s.session.phase.replace(/_/g, " ").toUpperCase()}</b>`;
    const chip = $("#chip-broker");
    if (!s.broker) {
      // Was a dead chip that told you to go and use the CLI. A terminal that
      // cannot be connected from inside itself is not self-contained.
      chip.innerHTML = s.offline ? `<b class="warn">OFFLINE MODE</b>`
        : `BROKER <b class="warn">NONE · CONNECT</b>`;
      chip.title = s.offline ? "" : "Add your Kite api_key and api_secret";
      chip.style.cursor = s.offline ? "" : "pointer";
      chip.onclick = s.offline ? null : brokerSetup;
    } else if (s.broker_healthy === false) {
      // configured is not healthy — say so, and make the fix one click
      chip.innerHTML = `BROKER <b class="warn">${s.broker.toUpperCase()} ⚠ RECONNECT</b>`;
      chip.title = s.broker_reason || "REST probe failed";
      chip.style.cursor = "pointer";
      chip.onclick = reconnectBroker;
    } else {
      chip.innerHTML = `BROKER <b class="ok">${s.broker.toUpperCase()}</b>`;
      chip.title = ""; chip.onclick = null; chip.style.cursor = "";
    }
    // Capture health in the status bar. This archive is the only asset that
    // compounds and it used to fail silently every morning until someone
    // logged in, so a stalled capture has to be visible without being asked for.
    const cap = s.capture || {};
    const capEl = $("#sb-capture");
    if (capEl) {
      const failing = (cap.failed || 0) > 0 && !cap.last_ok;
      const stale = cap.last_ok && (Date.now() - Date.parse(cap.last_ok)) > 300000;
      capEl.innerHTML = !s.session.open
        ? `<span class="faint">CAPTURE IDLE</span>`
        : failing ? `<span class="down">CAPTURE FAILING</span>`
        : stale ? `<span class="warn">CAPTURE STALE</span>`
        : `CAPTURE <span class="ok">${(cap.ok || 0).toLocaleString()}</span>`;
      capEl.title = cap.last_error
        ? `last error: ${cap.last_error}`
        : cap.last_ok ? `last capture ${cap.last_ok} from ${cap.last_source || "?"}`
        : "no capture yet on this run";
    }
    $("#sb-version").textContent = `SHUNKAN v${s.version}`;
  } catch {}
}

function brokerSetup() {
  // One-time credential entry. The secret goes to localhost and is written
  // 0600; it is never returned by the API, so this form is the only place it
  // ever exists in the browser and it is cleared as soon as it is sent.
  const back = elv("div", "palette-backdrop");
  back.innerHTML = `
    <div class="setup">
      <div class="setup-head">CONNECT ZERODHA</div>
      <p>One time. Create a <b>Connect</b> app at
        <a href="https://developers.kite.trade" target="_blank" rel="noopener">developers.kite.trade</a>
        and set its redirect URL to exactly
        <code>http://127.0.0.1:8722/callback</code>.</p>
      <label>API KEY<input id="bs-key" autocomplete="off" spellcheck="false"></label>
      <label>API SECRET<input id="bs-secret" type="password" autocomplete="off" spellcheck="false"></label>
      <p class="setup-note">Stored on this machine at <code>~/.shunkan/credentials.json</code>,
        owner-only. Never sent anywhere except Kite. You type your Zerodha password
        on Zerodha's own page, never here.</p>
      <div class="setup-actions">
        <button class="tbtn" id="bs-cancel">CANCEL</button>
        <button class="tbtn" id="bs-save">SAVE &amp; LOG IN</button>
      </div>
    </div>`;
  document.body.appendChild(back);
  const close = () => back.remove();
  $("#bs-cancel").onclick = close;
  back.onclick = (e) => { if (e.target === back) close(); };
  $("#bs-key").focus();

  const save = async () => {
    const api_key = $("#bs-key").value.trim();
    const api_secret = $("#bs-secret").value;
    try {
      await postJSON("/api/broker/setup", { api_key, api_secret });
      $("#bs-secret").value = "";        // out of the DOM immediately
      close();
      toast("Credentials saved — opening Zerodha login", "ok");
      reconnectBroker();
    } catch (e) { toast(e.message, "err"); }
  };
  $("#bs-save").onclick = save;
  back.onkeydown = (e) => {
    if (e.key === "Escape") close();
    if (e.key === "Enter") save();
  };
}

async function reconnectBroker() {
  try {
    const r = await postJSON("/api/broker/reconnect");
    window.open(r.login_url, "_blank");
    toast("Complete the Zerodha login in the new tab — the terminal captures the token itself", "alert");
    const t0 = Date.now();
    const poll = async () => {
      if (Date.now() - t0 > 5 * 60 * 1000) return;
      try {
        const s = await getJSON("/api/broker/status");
        if (s.healthy) { toast("Kite reconnected — live REST restored", "ok"); refreshStatus(); return; }
      } catch {}
      setTimeout(poll, 3000);
    };
    setTimeout(poll, 4000);
  } catch (e) { toast(`Reconnect: ${e.message}`, "err"); }
}

function tickClock() { $("#clock").textContent = fmt.ist() + " IST"; }

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.documentElement.requestFullscreen();
}

function popOut() {
  // Standalone app-like window: no tabs/toolbar. For a permanent install,
  // use the browser's "Install app" — manifest display=standalone.
  window.open(location.origin, "shunkan-terminal",
    "popup=yes,width=1480,height=940,left=80,top=60");
}

/* ---------- boot ---------- */

buildRail();
connectWS();
refreshStatus();
setInterval(refreshStatus, 30000);
tickClock();
setInterval(tickClock, 1000);
updateStatusbar();

$("#cmd-open").onclick = openPalette;
$("#btn-fullscreen").onclick = toggleFullscreen;
$("#btn-popout").onclick = popOut;
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    $("#palette-backdrop").hidden ? openPalette() : closePalette();
  } else if (e.key === "Escape") closePalette();
});
$("#palette-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { runCommand(e.target.value); closePalette(); }
});
$("#palette-backdrop").addEventListener("click", (e) => {
  if (e.target.id === "palette-backdrop") closePalette();
});

// Deep link on cold start. No hash still means Pulse: restoring a "last view"
// from storage would change cold-start behaviour in a way that reads as a bug
// the first time it surprises you.
(async () => {
  await loadPlugins();
  const r = parseHash();
  if (r) {
    _routing = true;
    try { show(r.viewId, r.symbol ? { symbol: r.symbol } : {}); }
    finally { _routing = false; syncHash(); }
  } else {
    show("pulse");
  }
})();
