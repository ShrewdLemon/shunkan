# Shunkan 瞬間

[![tests](https://github.com/ShrewdLemon/shunkan/actions/workflows/tests.yml/badge.svg)](https://github.com/ShrewdLemon/shunkan/actions/workflows/tests.yml)
[![pypi](https://img.shields.io/pypi/v/shunkan)](https://pypi.org/project/shunkan/)
[![python](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org/)
[![licence](https://img.shields.io/badge/licence-MIT-green)](https://github.com/ShrewdLemon/shunkan/blob/main/LICENSE)

A local derivatives and quant terminal. You pick the market; India and the US
are first-class. Built for people who already know what they're looking at:
option chains with real open interest, a position book that can actually go
short, net Greeks across the whole book, exchange priced margin instead of a
guess, and a model lab whose gate counts every trial.

Runs locally. `shunkan serve` opens a web terminal on 127.0.0.1. Your broker
credentials never leave your machine.

## Quickstart

```
pipx install shunkan        # or: uv tool install shunkan
shunkan serve               # prints the URL, http://127.0.0.1:8720
```

Open the URL. In the command line at the top, type `LAB` and press Enter: the
Lab opens with six example models. Pick one and RUN it on the default symbols,
or type `LAB US:AAPL vs US:QQQ` to test on another market. Every result carries
its gate verdict and the number of trials it was judged at.

No broker is needed for any of that: it runs on public end-of-day data and says
so. To wire a live broker (India, Zerodha Kite Connect):

```
shunkan connect zerodha     # one browser login, once per trading day
```

`shunkan --version` prints the installed version; `pipx upgrade shunkan`
updates it. From a clone: `pip install -e .`.

### Or run it in Docker

If you would rather not start it from a terminal every day:

```
SHUNKAN_UID=$(id -u) SHUNKAN_GID=$(id -g) docker compose up -d
```

Then open http://127.0.0.1:8720. It restarts on boot and after a crash.

Use `docker compose`, not `docker run` and not Docker Desktop's Run button.
Those start the image without applying the compose file, so the ports are
*exposed* but never *published*: the container reports healthy (its healthcheck
runs inside itself and passes) while nothing on your machine can reach it. The
symptom is a terminal that renders but shows WS OFFLINE, `API —` and spinners
that never resolve.

`~/.shunkan` is bind-mounted, so the container shares one state directory with
a bare `shunkan serve` on the host: same credentials, same paper book, same
archive, no drift between them. That is also why it runs as your uid, which is
what the two variables above are for.

Two things about the compose file worth not changing casually. The ports are
published to `127.0.0.1` only, because Shunkan has no accounts and a wider
bind hands a live broker session to your network (and, under Zerodha's terms,
their market data with it). And port 8722 is published because Kite redirects
the login to `127.0.0.1:8722/callback` on the host; without it
`shunkan connect` waits forever for a request that can never arrive.

The daily token still needs you once each morning. In the container the login
URL is printed rather than opened, so copy it into a browser:

```
docker compose exec shunkan shunkan connect zerodha
```

*Shunkan (瞬間) means "the instant". Hot paths are pure numpy vector code, and
latency budget tests hold them to it (see [How it's tested](#how-its-tested)).*

## The one rule that shapes everything

**No fabricated number ever renders as real.**

This sounds obvious and almost nothing gets it right. The usual failure is
subtle: a terminal can't reach the exchange, quietly falls back to a model, and
draws the model in the same font as the truth. You end up reading max pain off
simulated open interest and sizing a trade on it.

Shunkan refuses instead. If the chain can't be sourced you get a card naming
every source it tried and why each one failed, not a stand in book. Concretely:

- Can't reach a chain? Refuse, with the source trail. No synthetic fallback on
  the live path.
- No lot size from the instruments dump? `lot_size` is `None`, money is shown
  per unit, and the UI says why. It never assumes 50, or 75, or anything.
- No previous-day open interest to difference against? The ΔOI column shows
  dashes and the header says "no stored snapshot yet", rather than zeros that
  look like "no change".
- Can't price margin for every leg? `margin_used` is `null`. A total that
  silently omits a leg reads as complete and understates your risk.
- A position with no chain to mark against? It gets named and excluded from net
  Greeks, never counted as zero.

If you find somewhere this rule is broken, that's a bug worth filing.

## Who it's for

Traders and quants working across equity, index and commodity derivatives,
who don't need theta explained to them. Dense tables, tabular numerals,
keyboard first, no chrome.

The Lab tests models on NSE, BSE, US, crypto, FX and futures. India and the US
carry dated costs and calendars; other markets are charged a stated bps cost,
named on every run. The live broker path is India only for now (Zerodha);
elsewhere it runs on public end-of-day data, and the Pulse board carries US,
European and Asian indices for cues.

**What it isn't.** A sub-second trading platform. Research runs on end-of-day
and minute bars, orders are paper only, a broker round trip from a desk takes
50 to 120 milliseconds, and SEBI's retail algo rules cap an unregistered
client at 10 orders a second. Strategies that live on microseconds need
exchange co-location, not this.

## Setup

The short way, from PyPI:

```
pip install shunkan
shunkan serve          # web terminal at http://127.0.0.1:8720
shunkan                # or the TUI
shunkan connect zerodha   # wire a live broker (token needed daily)
```

Without a broker it runs on public end-of-day and delayed data with no tick
stream, and says so; `SHUNKAN_OFFLINE=1` gives a labelled synthetic demo. It
goes live when a broker is connected. Everything it stores lives under
`~/.shunkan`.

From source, or for the Docker route:

### Requirements

Python 3.12+ and a Zerodha account with a Kite Connect subscription. It has to
be the paid Connect app, not the free Personal one, which returns
`PermissionException` on market data calls.

### Broker

1. Create an app at [developers.kite.trade](https://developers.kite.trade),
   type **Connect**.
2. Set the redirect URL to exactly `http://127.0.0.1:8722/callback`. This is
   hardcoded in `data/brokers.py` and a mismatch fails silently, which is a
   miserable thing to debug.
3. Open the terminal and click the broker chip in the top bar. Paste the
   api_key and api_secret once; it saves them and takes you straight to the
   Zerodha login. (`shunkan connect zerodha` does the same from a shell if you
   prefer.)

Kite invalidates the access token every morning around 07:30 IST. The chip
turns amber and says RECONNECT; clicking it opens the Zerodha login and
hot-swaps the new token into the running session, no restart. Zerodha's terms
say automating that login isn't allowed, so Shunkan doesn't try.

You type your Zerodha password on Zerodha's own page. Shunkan never sees it.

Credentials go to `~/.shunkan/credentials.json` with mode 0600. Nothing is sent
anywhere except Kite.

### Without a broker

Most of it still works. The NFO instruments dump is served unauthenticated, so
correct lot sizes and expiry ladders are available to everyone. Chains fall back
to the last F&O bhavcopy session on disk, badged "NSE F&O bhavcopy close" with
its date and "not live": the exchange's own close of that session, enough for
positioning, IV, greeks, SABR and payoffs, never a quote to trade on. `OPT NIFTY @2024-06-04` or
`shunkan chain NIFTY --on 2024-06-04` replays any stored session. With nothing
on disk you get the refusal card, which names `shunkan fetch fo`.
`--live` on `chain`, `iv` and `payoff`, or `SHUNKAN_LIVE_CHAIN=1` for every
view, also asks NSE's public chain at www.nseindia.in: one request per 10 s,
one redirect at most, and a 30-minute stop after a block.
`shunkan payoff NIFTY short_straddle --spot 25800 --iv 12 --days 7` needs no
chain at all and says it is hypothetical.

`SHUNKAN_OFFLINE=1` gives you a fully synthetic demo. Everything is labelled
`MODELLED` in amber, ΔOI is withheld, and the store refuses to persist any of it.
Every backtest, script, swarm and model result opens with a red "Synthetic
prices" banner, because a random walk says nothing about any market.

### Bring your own data

Shunkan ships no market data. Every real number is fetched to your machine
from a public source or your own broker key, and its badge says which.

- **Your Kite key.** The live path: chains, ticks and exchange priced margin,
  all off your own Connect app (see Broker above).
- **`shunkan demo`.** For an empty store. Pulls daily history for NIFTY,
  BANKNIFTY and India VIX, plus about 60 sessions of NSE's participant-wise
  OI, so ANA and the charts have real public end-of-day numbers to draw,
  and the 40 most recent F&O bhavcopies (about 50 MB, said before it
  starts), so option history with IV and greeks loads.
  `--days` sets how far back the participant archive goes. It needs the
  network, so it refuses under `SHUNKAN_OFFLINE=1`, and it exits non-zero
  when a fetch comes back short rather than calling a partial store done.
- **Plugins.** Any installed package that declares a `shunkan.plugins` entry
  point gets a `register(host)` call at startup and can add API routes,
  background loops and screens without touching this repo.

## What's in it

**OPT, the option chain.** The screen the product exists for. Live chain off
Kite, or the last stored bhavcopy close without one, correct contract lot, an expiry selector, ATM held in view, OI
build-up measured against a real previous-session basis, and a source badge
saying where every number came from. It repaints in place rather than
rebuilding, so it never blanks and never loses your scroll position.

**Order ticket.** Click a premium in the chain. Opens on SELL because that's the
default intent on an option, `S`/`B` flip side, digits set lots, Enter books, Esc
closes. It books at the premium you clicked, never a market order.

**PRT, the book.** Net delta, gamma, theta and vega across every position, plus
a per-underlying breakdown. A short straddle shows up as delta flat, short gamma,
earning theta, short vega, which is what you actually need to see. A
position with no chain to mark against is named and left out of the totals,
never counted as zero.

**Exchange priced margin.** The whole basket goes to Kite's SPAN calculator
(`POST /margins/basket`), so hedges get netted the way the exchange nets them.
Verified live in [docs/STATUS.md](https://github.com/ShrewdLemon/shunkan/blob/main/docs/STATUS.md):
a naked short call at 1,76,265, a short straddle at 2,00,583 and an iron condor
at 71,387. If any leg can't be priced, margin shows as unknown rather than a
total that quietly skips it.

**Vol surface calibration.** SABR fitted to the smile a live chain is actually
quoting, via Hagan's closed form, about 2.5ms per expiry. Fits alpha, rho and
nu by weighted least squares on the OTM wing of each strike, weighted by open
interest, because a vol solved off a contract nobody holds is a number rather
than a quote. beta is an input, not a fitted output: beta and rho are close to
degenerate on a single smile, so fitting both finds noise and reports it as
structure.

Every fit carries its residuals and a quality grade. A smile the model cannot
represent shows up as "poor" with visible errors rather than as a smooth curve,
and calibrating a modelled chain is refused outright, since that would recover
the generator's own parameters and render them as market structure.

**ANA, the daily analysis.** Root first, then derivatives: what the underlying
did, standardised against its own trailing vol, whether today counts as an
event, VIX percentile against the 2008+ series, then chain positioning (PCR,
max pain, implied move), NSE's participant-wise table with the day's change,
and named news mapped to companies by title. Every section carries its source
and the panel draws no verdict by design. The event engine behind it studies
shocks at fixed horizons with a baseline beside every conditional stat.

**The news archive.** Headlines persist to parquet with real timestamps, mapped
to NIFTY 50 and BANKNIFTY companies by name in the title (alias table that
knows Kotak Mahindra Bank is not Mahindra and L&T is not LT). A year of
history backfilled per company through Google News date operators, origin
tagged so research can separate the unbiased live channel from the sampled
backfill. This is what makes "did the stock react to the news" answerable.

**Live tick routing.** One websocket, subscriptions per view. The watchlist
streams always; open a chart on anything else and its ticks start, leave and
they stop, refcounts driving real subscribe/unsubscribe on the exchange
socket. Slow consumers get bounded queues with counted drops in /api/status.
Backpressure loses frames visibly or not at all.

**Commodities and currency, in rupees.** MCX and CDS quote per unit but order
in lots, and Kite's dump says lot_size=1 there. The economic multipliers live
in a sourced table (contract_specs.py) with the verification attached: every
row priced through the exchange's own SPAN calculator. GOLD is 100, NICKEL is
250 now not the folklore 1500, and a name outside the table refuses rupee
math with the reason spelled out.

**QNT, the quant lab.** WebGL surfaces for IV, Greeks, Monte Carlo, Heston,
correlation, VaR, the efficient frontier, Kalman, attention, and PSO
optimisation over real backtests.

**LAB, the model lab.** Write a model, test it on any market, and face a gate
that counts every trial. Deflated Sharpe, timing test, parameter map in 2D or
3D, walk-forward, probability of overfitting, dated India and US costs, and
the tradable future or ETF beside every index. `LAB US:AAPL vs US:QQQ`.

Plus a chart with drawings and indicators, a payoff builder, IV rank and cones,
volume profile, a news feed with sentiment scoring, a screener, alerts, an ML
studio, and a local data store browser.

## Validators that can say no

A backtest is a hypothesis, and most tooling only knows how to agree with it.
Shunkan runs two tests that can reject, and the gate needs both:

**Permutation.** Keep the market's own bar returns and shuffle *when* the
strategy was in the market, in blocks so holding periods survive. If the true
ordering does not beat random placements of the same exposure, the strategy was
harvesting drift, not timing anything.

**Deflated Sharpe.** The best of N trials scores well even when every trial is
noise, because the maximum of N draws grows with N. This corrects the observed
Sharpe for how many things were tried, plus skew and fat tails.

The trial count comes from the search, not from whoever is reporting the
result. `grid_search` knows it ran 19 combos and `swarm_optimize` knows how many
unique candidates it evaluated, so both report it themselves. That matters more
than it sounds: the same returns score DSR 0.497 against an honest 19 trials and
0.845 if quoted as a single hypothesis, which is the difference between rejected
and arguable. An unrecognised search object raises rather than defaulting to 1,
because a silent default turns an integration mistake into a passing grade.

Variants tried by hand count too. Every configuration run on a symbol in the
app (a preset with its parameters, a builder rule, a script, each combo of a
walk-forward grid) goes into a per-symbol ledger, and VALIDATE deflates by all
of them. Re-running one doesn't add a trial, and the ledger survives restarts.

Fills are honest about time. The vector engine decides on a bar's close and
fills at the next bar's close; the builder fills at the next bar's open. The
model studio purges training rows whose forward labels reach into the test
window, then embargoes 1% more.

They are required together because each is blind where the other sees. Measured
on synthetic cases:

```
long-only drift          permutation p=1.000   rejected
unselected random        permutation p=0.771   rejected
genuine 60% hit rate     permutation p=0.002   accepted
best-of-800 on noise     permutation p=0.002   ACCEPTED  <- blind spot
                         deflated    DSR=0.000 rejected  <- caught here
```

The Monte Carlo is still there and still useful, but it now says what it
actually measures. It resamples the strategy's own realised returns, so it
describes how variable the path could have been. It cannot speak to whether
the edge is real, and it used to claim it could.

None of this substitutes for out-of-sample data. It is what you run before you
have any.

## Architecture

```
src/shunkan/
  data/         providers, NSE + Kite clients, chain resolution, caching
  derivatives/  chain model, Black-Scholes greeks, IV solving, payoffs
  portfolio/    instrument identity, sided ledger, book risk
  backtest/     engine, walk-forward, Monte Carlo, optimisation
  analytics/    indicators, stats, models, visualisation data
  store/        parquet archive for chains, history and instruments
  server/       FastAPI app and the web terminal
  ui/           Textual TUI (the original interface, still works)
```

A few decisions worth knowing if you're reading the code:

**Positions are keyed by venue.** `NFO:NIFTY|2026-08-18|24500|CE`, not `NIFTY`.
SENSEX options list on BFO while NIFTY's are on NFO, so without the venue in the
key a book long one and short the other would net to flat. Same underlying,
different contract.

**Quantities are in units, not lots.** Lots are the trading unit and get
converted at the boundary. Storing lots would silently produce nonsense the day
NSE revises a lot size, which they do.

**Every lot records the side it opened on.** A sell first offsets opposing lots
FIFO, then opens whatever's left short. That's how a broker's book behaves, and
it means "sell 2 while long 1" needs no intent flag from the caller.

**Time to expiry is seconds to 15:30 IST**, not whole days. On expiry day the
difference is the whole position: a flat 12 hours versus the 40 minutes you
actually have left.

**The instruments dump gets archived daily.** Exchanges flush F&O instrument
tokens at every expiry and Kite can't serve expired ones afterwards. A day you
didn't archive is options history that nothing can reconstruct later. It's about
3MB a day and it's the only path to a self owned options history.

## Data and storage

Everything lives under `~/.shunkan`:

```
credentials.json          broker tokens, mode 0600
store/history/            daily OHLCV per symbol, parquet
store/chains/             option chain snapshots with solved IVs and mids
store/bars/               1-minute bars built from the live tick stream
store/contracts/          full traded lives of option contracts, plus
                          settlement sessions harvested on expiry evenings
store/participant/        NSE participant-wise OI, backfillable years deep
store/fo_bhav/raw/        NSE F&O bhavcopies, one zip per session, the source;
                          `shunkan fetch fo --sessions N` (or `--since DATE`)
                          downloads them one a second, `--from DIR` takes
                          zips you saved yourself
store/fo_bhav/typed/      the same rows as typed parquet, one file per month;
                          `shunkan fo-store` builds it, the evening refresh
                          keeps it current, any day it can't vouch for is
                          read from the zip instead
store/fo_bhav/iv/         forward, IV and the code for every traded option,
                          one file per month, derived from typed/ by the
                          same `shunkan fo-store`; greeks come on read
store/news/               the headline archive, one parquet per writer
store/instruments/        daily contract master per venue
cache/                    instruments dump, short lived
```

The chain store refuses to persist a modelled chain. That's enforced on an
`is_model` flag rather than by string matching a source name, because
relabelling a synthetic chain used to walk straight past the old check.

## How it's tested

```
pip install -e ".[dev]"
pytest tests -q
```

About 1,700 tests. CI runs them on Linux, macOS and Windows with Python 3.12,
3.13 and 3.14, against the synthetic chain, so they need no broker credentials.
It also syntax-checks the web terminal's JavaScript.

A good share of them pin down honesty properties rather than features, like
`test_store_refuses_model_chain_with_real_source`,
`test_margin_goes_unknown_when_only_the_SIZE_changes`, or
`test_an_unreadable_file_is_quarantined_never_overwritten`.

Speed is tested too. `tests/test_perf.py` sets latency budgets with wide
headroom so CI noise doesn't flake them: full chain Greeks under 5ms, a full
chain IV solve under 25ms, a 10 year daily backtest under 25ms.

There is also a research log, `research/DECISIONS.md`, where every trade and
no-trade call gets written down with the numbers that made it. So far it
mostly records ideas being killed, which is the point.

## Terms, and please read this one

Zerodha's Kite Connect terms prohibit displaying live market data "to the public
at large" and forbid building redistributable caches of it. Running
`shunkan serve` bound to localhost for yourself is fine. Putting it on a shared
host, a VPS with a public port, or in front of other users is a licence
violation and can get your API access terminated.

Shunkan has no accounts. `shunkan serve` refuses to bind a non-loopback
address unless you pass `--i-understand-the-risk`, and when you do it prints a
per-run token that every API call and the tick socket require. Treat that as a
guard rail rather than a security model: it is one shared secret, the licence
problem above does not go away, and you are still exposing a live broker
session.

## How the data gets in

Each document covers one source and the specific ways it goes wrong:

| doc | covers |
|---|---|
| [docs/MACRO.md](https://github.com/ShrewdLemon/shunkan/blob/main/docs/MACRO.md) | RBI policy corridor and World Bank series — scraping discipline, why a refusal is never cached |

## Status and limitations

Alpha, and actively being built. The option chain and the position book are the
parts that have had the most work and the most tests. Known rough edges are
tracked in [docs/STATUS.md](https://github.com/ShrewdLemon/shunkan/blob/main/docs/STATUS.md), which is kept honest on purpose. What's
next is in [ROADMAP.md](https://github.com/ShrewdLemon/shunkan/blob/main/ROADMAP.md).

- **Paper trading only.** There is no code path that places a real order.
- **The live broker path is India only**, and needs Zerodha's paid Kite Connect
  app. Everything else runs on public end-of-day and delayed data.
- **The Kite token expires every morning** and has to be renewed by hand in a
  browser. Zerodha's terms don't allow automating that login.
- **Single user, localhost.** No accounts, by design. See the terms above.

## Disclaimers

Paper trading only. Shunkan never places a real order and there's no code path
that could. The book is a local ledger.

Nothing here is investment advice. Backtest results aren't predictions, and the
Monte Carlo and walk-forward tooling exists specifically to make you more
sceptical of your own results, not less.

## Licence

MIT. See [LICENSE](https://github.com/ShrewdLemon/shunkan/blob/main/LICENSE).

## Contact

Built by [ShrewdLemon](https://github.com/ShrewdLemon). Bugs and questions go
in [issues](https://github.com/ShrewdLemon/shunkan/issues). If you find a place
where a made-up number renders as real, that's the bug I most want to hear
about.
