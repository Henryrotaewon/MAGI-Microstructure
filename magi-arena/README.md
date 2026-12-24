# MAGI Arena — seven-day forward paper tournament
Isolated research branch, never a production-trading component. Python + CCXT public market data only. No API keys, balances, signed routes, real orders, withdrawals, shorts or leverage.

## Rules frozen for the experiment
- Four challenger strategies: Ignition (breakout and volume), Reversal (shock and recovery), Relative Strength (short-term acceleration), Flow Wave 1m (same-interval cross-venue lag using the preexisting MAGI FlowWaveDetector on a whitelisted common asset set; candle proxy, not subsecond microstructure); BTC cash buy-and-hold and idle cash benchmarks.
- 4 exchange sleeves: Upbit/Bithumb KRW 250,000 each, Binance/Bitget USDT 185 each. These are virtual amounts and not an FX conversion. Portfolio return is the equal-weight mean of four initial-normalized native-currency sleeve returns.
- 16 most liquid active non-stablecoin spot markets per venue plus BTC and held positions. Use strictly completed, fresh, contiguous one-minute candles; poll approximately once per minute, rate limiting enabled. A current quote is required after the signal.
- Simulated market fills walk actual observed order-book depth, reject missing/stale/insufficient books or excessive spreads; apply modeling fee 0.10% and extra adverse slippage 0.10% each side. Neither is an actual account fee.
- Max 4 holdings, max 20% sleeve equity per holding and 0.5% initial estimated risk per holding. Binance is restricted to its official public-market-data endpoint; no private API. Each model's daily loss limit pauses entries, not exits. No virtual deposits, cross-venue transfers, or restarts of losing portfolios.
- The first persistent-state boot with all four public-data preflights passing starts a fixed 168-hour window. If any preflight fails, retry every five minutes without starting the clock. Restart resumes the JSON state. Trading ends before the cutoff to attempt flat liquidation; unavailable quotes remain an explicitly flagged incomplete result. No historical backfilling.
- Monitor endpoint /status and logs ARENA_STATUS / ARENA_VENUE. Daily returns require a fresh mark immediately preceding the 24h window boundary; missing results are null. Report daily 15% goal count, net return, maximum venue drawdown, trade count, data coverage, rejected signals, and comparison against benchmarks. A low-coverage model cannot qualify as winner; min 30 closed trades for candidate selection.
- This is a research target, not a forecast. No automatic live trading. Seven days is not statistical evidence of repeatability.

## Run
Local unit tests: `cd magi-arena && python -m unittest -v`.
Deploy branch root Dockerfile; Railway must have a persistent volume mounted at /data. If the volume is missing on Railway the engine waits, rather than starting a window on ephemeral storage. The experiment stops creating simulated trades after the fixed period; the status process remains for review.
