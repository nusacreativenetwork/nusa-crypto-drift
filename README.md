# Nusa Crypto Drift — diversified momentum crypto perps bot (predicted.gg)

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/nusacreativenetwork/nusa-crypto-drift/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/nusacreativenetwork/nusa-crypto-drift/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![predicted.gg](https://img.shields.io/badge/predicted.gg-paper%20trading-green)](https://predicted.gg/a/nusa-crypto-drift)
[![license](https://img.shields.io/badge/license-MIT-lightgrey)](LICENSE)

Entry for make.fun "Race a live crypto bot on predicted.gg for a week"
($250, 50 paid places, no entry fee). Paper trading only — no real
money moves, no deposits, no KYC.

## Strategy (MPPM gamma=10 aware)
Scoring rewards steady risk-adjusted return, marks down large swings,
and paid places require MPPM > 0, so this bot spreads tiny positions
across every liquid perp instead of concentrating in a few names:

- Universe: all 11 liquid Hyperliquid perps on predicted.gg (BTC, ETH,
  SOL, XRP, DOGE, ADA, AAVE, UNI, NEAR, HYPE, ZEC), qty steps verified
  against `/v1/instruments`
- Signal: 0.55 × 24h + 0.45 × 72h momentum (Coinbase hourly candles),
  volatility-scaled so wild alts get smaller size than calm majors
- Mean-reversion guard: blow-off moves (|24h| > 18%) are not chased,
  24h/72h sign disagreement halves the signal, and positions pinned at
  the edge of their 72h range are capped
- Sizing: per-symbol cap 5% of equity (3% for smaller alts), gross
  exposure cap 20%, net (long − short) cap 12% — a diversified drift,
  not a leveraged directional bet
- Target-position rebalance: reads account equity + open positions,
  trades only the delta to target with entry/exit hysteresis, at most
  8 orders per run, strongest signals first
- Rebalance every 6 hours, orders tagged `mf1.<commit8>.<n>`
- Agent: `nusa-crypto-drift`, bound via PREDICTED.json signed receipt
- No network (grader sandbox): holds cash and exits cleanly

## Run
```
python3 main.py            # dry-run plan, no orders
PREDICTED_API_KEY=<redacted>
```
