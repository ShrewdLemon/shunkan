# Roadmap

Shunkan is a universal derivatives and quant terminal. You pick the market. Every result says what it was tested against and how many things were tried.

## Shipped

- **Lab** (`LAB`, or `LAB US:AAPL vs US:QQQ`): write a model, test it on any symbol, and get judged by a gate that can say no.
  - **Gate:** deflated Sharpe at the true trial count, plus a timing test.
  - **Robustness:** parameter map (2D/3D), walk-forward, trade Monte Carlo, random entries, jitter, probability of overfitting, survival funnel.
  - **Markets:** NSE, BSE, US, crypto, FX and futures, with dated costs, expiry calendars and lot sizes for India and the US, each rule sourced.
  - **Tradable side:** NSE index futures (roll-adjusted from the exchange's files) or an ETF, beside each index result.
  - **Data audit:** bad prints and holiday rows are never scored.
- **Options lab:** volatility surfaces, option strategies on end-of-day closes with dated costs and spreads, a spot × IV × time grid. Strategy tests and surface history: NSE F&O; US: a live-chain surface only.
- **Intraday Lab:** minute-bar models with stops and session filters, under the same gate. Runs on stored minute bars: NSE/BSE indices and streamed NSE/BSE symbols and futures; US and crypto need a longer minute history than the provider's 7 days.
- **Paper forward runs:** gated models run forward on paper, with verdicts only at fixed looks.
- **Speed:** 1-minute robustness runs 3× faster on under a third of the memory.

## Next

1. **Release.** Tagged builds on PyPI, one-command quickstart, Windows CI.
2. **Live.** After paper, behind risk limits, a kill switch and per-order confirmation.
3. **Agents.** `--json` on every CLI command, plus an AGENTS.md.

## On hold

- **Trade mirror:** import your own broker records to find the habits that cost you, with a pre-trade break-even card and a paper-mode guard.

## Not planned

- Automated broker login, invented numbers, profit forecasts.

Ideas and bug reports: open an issue.
