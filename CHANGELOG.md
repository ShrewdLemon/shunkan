# Changelog

## 0.2.0

Shunkan is now a universal terminal: you pick the market, and India and the US are both first-class.

### Lab
- **Models and the gate.** Write a model, run it on any symbol (`LAB`, `LAB US:AAPL vs US:QQQ`), and get a verdict from deflated Sharpe at the true trial count plus a timing test. Every run is kept and counted in one trial ledger per instrument, whichever spelling it was typed with.
- **Robustness.** Parameter map (2D/3D) with plateau score, probability of overfitting by CSCV, walk-forward, trade Monte Carlo, random entries, jitter and a survival funnel, read at today's trial count.
- **Markets.** NSE, BSE, US, crypto, FX and futures behind one instrument id (`NSE:`, `BSE:`, `US:`, `CRYPTO:`, `FX:`, `FUT:`); a bare ticker reads on the home market when it lists it.
- **Dated rules.** Costs, expiry calendars and lot sizes for India and the US come from a dated, sourced rules registry; Lab costs are charged by instrument and trade date.
- **Tradable side.** NSE index results show the near-month index future (roll-adjusted from the exchange's files) or an ETF beside them.
- **Data audit.** Missing sessions, bad prints and rows on days the market was shut are reported and never scored.
- **Regime splits.** The test period is cut at the market's dated rule changes.

### Options and data
- IV and Greeks for every traded NSE option since 2019 from a typed parquet copy of the F&O bhavcopies; option history loads in under a second.
- Options backtests on end-of-day closes, paper replay, OI and straddle views.

### Speed
- 1-minute robustness runs about 3x faster on under a third of the memory.

### Packaging
- `pipx install shunkan` / `uv tool install shunkan` gives the web terminal, the TUI, the rules registry and the Lab's example models; `shunkan --version`.
- Windows: file names built from symbols no longer carry characters Windows refuses or a Windows device name (`US:AAPL` is stored as `US_AAPL`, `CON.DE` as `CON_.DE`; stores written under the old spelling still read), Lab model names refuse device names (`con`, `nul`), text files are read as UTF-8 whatever the locale, and the Windows CI job is required.
- Release workflow publishes tagged builds to PyPI through Trusted Publishing.

### Options, intraday and paper
- **Options lab.** IV surfaces with SABR fits and a spot x IV x time scenario grid; written-down option strategies tested on end-of-day closes with dated costs and measured (or labelled assumed) spreads; every run is a counted trial. Strategy tests and surface history are NSE F&O only (the stored bhavcopies); a US surface is drawn from a live chain, with no history.
- **Intraday Lab.** Models on 1- to 30-minute bars with session filters and intrabar stops, sessions from the dated rules, judged by the same gate with a whole-session timing test. A run needs stored minute bars (20 build and 20 test sessions): today that means NSE and BSE indices (Upstox 1-minute files) and NSE/BSE symbols and futures the terminal has streamed. The provider's 1-minute window (about 7 days) is too short for a run, so US and crypto symbols cannot be run yet; `FX:` and `FUT:` symbols have no session rule.
- **Paper forward runs.** A run that passes its gate can be promoted and run forward on paper only, on bars after promotion, into an append-only ledger with verdicts at 20, 60 and 120 sessions; it places no live orders.

## 0.1.0

First public release: option chains with open interest, a position book that can go short, net Greeks, exchange-priced margin, the TUI and the web terminal.
