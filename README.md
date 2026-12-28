# Breadth-Gated Momentum, Cash Brake (Dec 27)

[![bounty](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/renprayoga/u-bryanphan-solana-1h-bar-paper-4f6b32c7/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/renprayoga/u-bryanphan-solana-1h-bar-paper-4f6b32c7/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)

Deterministic paper-trading bot for the Solana 1H bars template
(`bars-forward-72h`, ranked by net PnL). Python standard library only;
`vendor/makefun_bars.py` is the kit's own protocol shim, vendored as
the kit instructs.

## Strategy

- **Score** every symbol by volatility-normalised multi-horizon
  momentum (6h/18h/36h log returns divided by realised vol), behind an
  EMA8 > EMA24 trend gate. Only clearly positive scores are held.
- **Hold the top 3**, sized by score, capped at 20% of equity each.
- **Pullback entry:** a name only becomes eligible when its last-3h
  return is flat-to-down, so the bot buys dips inside an uptrend
  instead of chasing hourly spikes that mean-revert.
- **Cash brake:** total exposure scales with market breadth (share of
  symbols with positive 18h returns), so a broad sell-off parks most
  capital in cash instead of catching falling knives.
- **Exits every bar:** -4.5% stop versus average cost, -4% trailing
  stop once in profit. Rebalances run every 5 bars with 5%-of-equity
  hysteresis to keep fees and pool impact from eating the edge.
- **Impact-aware sizing:** buys shrink or skip when the pool depth
  implies more than ~35 bps of price impact; slippage bounds include
  the estimated impact.
- **Drawdown governor:** exposure halves past 8% drawdown and drops
  to 20% past 14%, well inside the 25% guardrail.
- **Guardrail insurance:** if the window stays quiet, the entry bar
  relaxes late so the 8-trade minimum remains reachable.

No clock, no randomness, no memorised schedule: identical inputs give
byte-identical action logs, and corrupt or missing bars are ignored
rather than crashing the run.
