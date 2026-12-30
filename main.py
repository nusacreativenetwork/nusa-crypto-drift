"""Nusa Crypto Drift: diversified momentum crypto perps paper bot.

Entry for make.fun predicted-crypto-week-02 on predicted.gg (paper only,
no real money, no deposits). Scored by MPPM(gamma=10) with paid places
requiring MPPM > 0, so steady small risk-adjusted returns beat lottery
swings: this bot spreads tiny positions across every liquid Hyperliquid
perp instead of concentrating in BTC/ETH/SOL.

Strategy
--------
- Universe: all 11 liquid Hyperliquid perps on predicted.gg
  (BTC ETH SOL XRP DOGE ADA AAVE UNI NEAR HYPE ZEC), qty steps verified
  against /v1/instruments on 30 Dec 2026; live runs re-check the
  instrument list and skip anything not tradable.
- Signal: 0.55 * 24h + 0.45 * 72h momentum (Coinbase hourly candles),
  volatility-scaled so wild alts get smaller size than calm majors.
- Mean-reversion guard: blow-off moves (|24h| > 18%) are not chased,
  24h/72h sign disagreement (exhaustion) halves the signal, and a long
  pinned at the top of its 72h range (or short at the bottom) is capped.
- Sizing (MPPM-aware): per-symbol cap 5% of equity (3% for smaller
  alts), gross exposure cap 20% of equity, net (long-short) cap 12%,
  signal-scaled weights. Longs and shorts both allowed, and the net
  cap trims the dominant side in one-way markets, so the book stays a
  diversified drift rather than a leveraged directional bet.
- Target-position rebalance: reads /v1/account equity and
  /v1/positions, trades only the delta to target, with hysteresis
  (enter |signal| >= 0.006, exit below 0.003) and a minimum delta so
  it does not churn. At most 8 orders per run, strongest first, which
  also keeps the >=10 fills requirement reachable across runs.
- Orders are tagged mf1.<commit8>.<epoch><n> (unique per run) as the
  bounty requires (>=80% tagged). The one resting bind order in
  PREDICTED.json is the only untagged order by design.
- No network (grader sandbox): holds cash, prints the empty plan and
  exits 0. PREDICTED.json is copied to /output when present.

Dry-run by default; --live needs PREDICTED_API_KEY + COMMIT8 env.
Rebalance at most every 6 hours (enforced by the caller's schedule).
"""
import json
import math
import os
import shutil
import statistics
import sys
import time
import urllib.request
from decimal import Decimal, ROUND_DOWN

# base -> (venue symbol, qty_step, per-symbol equity cap)
# qty_step = qty_increment from predicted.gg /v1/instruments (30 Dec 2026)
UNIVERSE = {
    "BTC": ("BTC-PERP.HYPERLIQUID", Decimal("0.00001"), 0.05),
    "ETH": ("ETH-PERP.HYPERLIQUID", Decimal("0.0001"), 0.05),
    "SOL": ("SOL-PERP.HYPERLIQUID", Decimal("0.01"), 0.05),
    "XRP": ("XRP-PERP.HYPERLIQUID", Decimal("1"), 0.03),
    "DOGE": ("DOGE-PERP.HYPERLIQUID", Decimal("1"), 0.03),
    "ADA": ("ADA-PERP.HYPERLIQUID", Decimal("1"), 0.03),
    "AAVE": ("AAVE-PERP.HYPERLIQUID", Decimal("0.01"), 0.03),
    "UNI": ("UNI-PERP.HYPERLIQUID", Decimal("0.1"), 0.03),
    "NEAR": ("NEAR-PERP.HYPERLIQUID", Decimal("0.1"), 0.03),
    "HYPE": ("HYPE-PERP.HYPERLIQUID", Decimal("0.01"), 0.03),
    "ZEC": ("ZEC-PERP.HYPERLIQUID", Decimal("0.01"), 0.03),
}
GROSS_CAP = 0.20        # total |exposure| cap, fraction of equity
NET_CAP = 0.12          # |long - short| cap: limits directional bets
ENTER_SIGNAL = 0.006    # |blended momentum| needed to open
EXIT_SIGNAL = 0.003     # held position flattened below this (hysteresis)
BLOWOFF_24H = 0.18      # |24h move| above this is not chased
MIN_DELTA_USD = 200.0   # smallest rebalance delta worth an order
MAX_ORDERS = 8          # per run, strongest signals first
DEFAULT_EQUITY = 100_000.0


def fetch_json(url, key=None, timeout=20):
    headers = {"User-Agent": "nusa-crypto-drift"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def market(base):
    """Price, blended signal and 24h vol for one base asset, or None."""
    url = ("https://api.exchange.coinbase.com/products/"
           f"{base}-USD/candles?granularity=3600")
    rows = fetch_json(url, timeout=15)[:73]
    if len(rows) < 73:
        return None
    closes = [float(r[4]) for r in reversed(rows)]  # oldest first
    price = closes[-1]
    m24 = price / closes[-25] - 1
    m72 = price / closes[0] - 1
    signal = 0.55 * m24 + 0.45 * m72
    # Mean-reversion guard 1: exhaustion - fast move against the trend.
    if m24 * m72 < 0 and abs(m24) > 0.06:
        signal *= 0.5
    # Mean-reversion guard 2: pinned at the edge of the 72h range.
    lo, hi = min(closes), max(closes)
    range_pos = (price - lo) / (hi - lo) if hi > lo else 0.5
    if (signal > 0 and range_pos > 0.92) or (signal < 0 and range_pos < 0.08):
        signal *= 0.6
    hourly = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    vol24 = statistics.pstdev(hourly) * math.sqrt(24) if len(hourly) > 2 else 0.02
    return {"price": price, "m24": m24, "m72": m72,
            "signal": signal, "vol24": max(vol24, 0.002)}


def account_state(key):
    """(equity, {venue symbol: signed qty}); defaults when unreachable."""
    equity, held = DEFAULT_EQUITY, {}
    if not key:
        return equity, held
    try:
        equity = float(fetch_json("https://predicted.gg/v1/account", key)["equity"])
    except Exception:
        pass
    try:
        items = fetch_json("https://predicted.gg/v1/positions", key).get("items", [])
        for p in items:
            if p.get("asset_class") == "crypto" and float(p.get("qty") or 0) != 0:
                held[p["symbol"]] = float(p["qty"])
    except Exception:
        pass
    return equity, held


def tradable_symbols(key):
    """Venue symbols currently tradable; None when the check is unavailable."""
    if not key:
        return None
    try:
        data = fetch_json(
            "https://predicted.gg/v1/instruments?asset_class=crypto&limit=200", key)
        return {i["symbol"] for i in data.get("items", [])
                if i.get("tradable") and not i.get("close_only")}
    except Exception:
        return None


def targets(key=None):
    """Signed target notional per venue symbol plus diagnostics rows."""
    equity, held = account_state(key)
    tradable = tradable_symbols(key)
    rows = []
    for base, (venue, _step, cap) in UNIVERSE.items():
        try:
            m = market(base)
        except Exception:
            m = None  # no network / bad data: symbol simply not traded
        if m is None:
            continue
        rows.append({"base": base, "symbol": venue, "cap": cap, **m,
                     "held_qty": held.get(venue, 0.0)})
    if not rows:
        return equity, []  # offline: hold cash
    # Rank by risk-adjusted signal, keep the strongest MAX_ORDERS names
    # plus anything already held (so exits are never crowded out).
    for r in rows:
        r["score"] = abs(r["signal"]) / r["vol24"]
    ranked = sorted(rows, key=lambda r: -r["score"])
    keep = {r["symbol"] for r in ranked[:MAX_ORDERS]}
    keep |= {r["symbol"] for r in rows if r["held_qty"] != 0}
    gross = 0.0
    for r in rows:
        sig = r["signal"]
        threshold = EXIT_SIGNAL if r["held_qty"] != 0 else ENTER_SIGNAL
        weight = 0.0
        if (r["symbol"] in keep and abs(sig) >= threshold
                and abs(r["m24"]) <= BLOWOFF_24H
                and (tradable is None or r["symbol"] in tradable)):
            vol_scale = min(1.15, max(0.5, 0.02 / r["vol24"]))
            weight = min(r["cap"], (0.012 + abs(sig) * 0.55) * vol_scale)
        r["weight"] = weight if sig > 0 else -weight
        gross += weight
    if gross > GROSS_CAP:  # scale the whole book down, keep proportions
        for r in rows:
            r["weight"] *= GROSS_CAP / gross
    # Net cap: in a one-way market every signal points the same way, so
    # trim the dominant side until |net| <= NET_CAP. The book stays a
    # diversified drift, not a leveraged bet on one direction.
    pos = sum(r["weight"] for r in rows if r["weight"] > 0)
    neg = -sum(r["weight"] for r in rows if r["weight"] < 0)
    if pos - neg > NET_CAP and pos > 0:
        factor = (neg + NET_CAP) / pos
        for r in rows:
            if r["weight"] > 0:
                r["weight"] *= factor
    elif neg - pos > NET_CAP and neg > 0:
        factor = (pos + NET_CAP) / neg
        for r in rows:
            if r["weight"] < 0:
                r["weight"] *= factor
    for r in rows:
        r["target_usd"] = round(equity * r["weight"], 2)
        r["held_usd"] = round(r["held_qty"] * r["price"], 2)
        r["delta_usd"] = round(r["target_usd"] - r["held_usd"], 2)
    return equity, rows


def plan(key=None):
    """Rebalance orders: only deltas big enough to be worth a fill."""
    equity, rows = targets(key)
    steps = []
    for r in sorted(rows, key=lambda r: -abs(r["delta_usd"])):
        delta = r["delta_usd"]
        # Hysteresis on size too: ignore deltas under $200 or under 15%
        # of the target, unless flattening a held position entirely.
        flattening = r["target_usd"] == 0 and r["held_qty"] != 0
        if not flattening and abs(delta) < max(MIN_DELTA_USD,
                                               0.15 * abs(r["target_usd"])):
            continue
        step = UNIVERSE[r["base"]][1]
        qty = (Decimal(str(abs(delta))) / Decimal(str(r["price"]))).quantize(
            step, rounding=ROUND_DOWN)
        if qty < step:
            continue
        steps.append({
            "symbol": r["symbol"], "side": "buy" if delta > 0 else "sell",
            "qty": format(qty.normalize(), "f"),
            "price": round(r["price"], 6), "signal": round(r["signal"], 5),
            "m24": round(r["m24"], 5), "vol24": round(r["vol24"], 4),
            "target_usd": r["target_usd"], "held_usd": r["held_usd"],
            "delta_usd": delta,
        })
        if len(steps) >= MAX_ORDERS:
            break
    return {"equity": equity,
            "gross_target_pct": round(
                100 * sum(abs(r["weight"]) for r in rows), 2),
            "net_target_pct": round(
                100 * sum(r["weight"] for r in rows), 2),
            "orders": steps}


def place(order, key):
    req = urllib.request.Request(
        "https://predicted.gg/v1/orders", data=json.dumps(order).encode(),
        method="POST", headers={"Authorization": "Bearer " + key,
                                "Content-Type": "application/json",
                                "User-Agent": "nusa-crypto-drift"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def main():
    try:
        os.makedirs("/output", exist_ok=True)
        if os.path.exists("PREDICTED.json"):
            shutil.copy("PREDICTED.json", "/output/PREDICTED.json")
    except Exception:
        pass  # /output is a grader convenience, never a reason to crash
    key = os.environ.get("PREDICTED_API_KEY")
    result = plan(key)
    print(json.dumps(result, indent=2))
    if "--live" not in sys.argv:
        print("dry-run: no orders placed")
        return
    commit8 = os.environ["COMMIT8"]
    run_id = int(time.time())  # unique per run: client_order_id never repeats
    for n, s in enumerate(result["orders"], 1):
        try:
            resp = place({"client_order_id": f"mf1.{commit8}.{run_id}{n}",
                          "symbol": s["symbol"], "asset_class": "crypto",
                          "side": s["side"], "qty": s["qty"], "type": "market",
                          "time_in_force": "gtc"}, key)
            order = resp.get("order", {})
            print(s["symbol"], s["side"], s["qty"],
                  order.get("status"), order.get("filled_qty"))
        except Exception as exc:  # one refused order must not kill the run
            print(s["symbol"], "refused", exc)


if __name__ == "__main__":
    main()
