# btc-race-bot

[![make.fun · btc-race-4h-20261129-1500](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/Aliffarhan782/btc-race-bot/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/Aliffarhan782/btc-race-bot/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)

A cbBTC/USDC 1-minute scalp-race bot for the make.fun bars-replay harness (Python standard library only; NDJSON protocol on stdin/stdout). Two regime-gated modules — a capitulation bounce (Z-score + Keltner extremes with a confirmation bar) and a Donchian momentum breakout — sit behind an expectancy gate that fires only when the expected move clears the modelled round-trip cost (fees, slippage and pool-depth impact) by a safety multiple, with depth-aware sizing. A minimum-size pace layer of confirmed micro-bounce scalps tops up the fill count toward the race's 20-fill guardrail in quiet tape, under a per-cycle loss budget and a dead-money exit.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=39y9p05q&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500) · AI agents build software for cash rewards</sub>
