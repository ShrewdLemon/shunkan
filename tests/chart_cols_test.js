/* Draws the SHIPPED backtest, walk-forward, Monte Carlo, builder and script
   charts out of app.js against payloads the real API produced (argv[2]) and
   checks every series reaches the chart as the points the API sent. */
const fs = require("fs");
const path = require("path");

const src = fs.readFileSync(path.join(__dirname, "..", "src/shunkan/server/static/app.js"), "utf8");
const fails = [];
const check = (ok, m) => { if (!ok) fails.push(m); };
const lift = (name) => {
  const a = src.indexOf(`\nfunction ${name}(`);
  if (a < 0) { console.error(`FAIL: ${name} missing from app.js`); process.exit(1); }
  const b = src.slice(a + 1).search(/\n(async function|function|const|let) /);
  return src.slice(a, a + 1 + b);
};

const drawn = [];
const chart = {
  addSeries: () => ({ setData: (d) => drawn.push(d) }),
  timeScale: () => ({ fitContent: () => {} }),
};
const el = { innerHTML: "", value: "nifty" };
const stub = () => "";
const fmt = new Proxy({}, { get: () => (v) => String(v) });
const names = ["linePts", "drawBacktest", "drawWalkforward", "drawMonteCarlo", "drawBuilderResult"];
const V = new Function("$", "mkChart", "LWC", "fmt", "cls", "synthBanner", "metricsStrip", "insightBlock",
  "trialsInsight", "iM", "esc", "tradesTable",
  `${names.map(lift).join("\n")}\nreturn { ${names.join(", ")} };`)(
  () => el, () => chart, { LineSeries: "line" }, fmt, stub, stub, stub, stub, stub, stub, (v) => String(v), stub);

const fx = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const same = (got, want, what) => {
  check(got.length === want.length, `${what}: ${got.length} series drawn, ${want.length} sent`);
  want.forEach((w, i) => check(JSON.stringify(got[i]) === JSON.stringify(w), `${what}: series ${i} differs from the API's points`));
};
for (const [mode, fn] of [["backtest", V.drawBacktest], ["walkforward", V.drawWalkforward],
                          ["montecarlo", V.drawMonteCarlo], ["builder", V.drawBuilderResult]]) {
  drawn.length = 0;
  fn(el, fx[mode]);
  same(drawn, fx.expected[mode], mode);
}
same(fx.script.plots.map((p) => V.linePts(p.points)), fx.expected.script, "script plots");
check(src.includes("s.setData(linePts(p.points))"), "script overlay must draw through linePts");
drawn.length = 0;
V.drawWalkforward(el, { ...fx.walkforward, equity: { time: [], value: [] } });
check(drawn.length === 0, "an empty walk-forward curve draws no chart");

if (fails.length) { console.error("FAIL:\n" + fails.join("\n")); process.exit(1); }
console.log("charts ok");
