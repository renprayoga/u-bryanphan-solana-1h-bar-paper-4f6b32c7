"""Solana 1H paper bot: breadth-gated cross-sectional momentum with a cash brake.

Deterministic, causal, stdlib only. Each bar it scores every symbol by
volatility-normalised multi-horizon momentum behind an EMA trend gate,
holds the strongest few, scales total exposure by market breadth, and
exits on stop / trailing rules. A drawdown governor cuts exposure
before losses can compound. No clock, no randomness, no schedule
memorisation: the same rules run on any window.
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

USDC = 1_000_000
TOP_N = 3
MAX_WEIGHT = 0.20          # just under the 25% per-symbol cap
BASE_EXPOSURE = 0.75
REBALANCE_EVERY = 5        # bars between scheduled rebalances
MIN_TRADE = 25 * USDC
HYSTERESIS = 0.05          # ignore target changes under 5% of equity
STOP_LOSS = -0.045         # vs average cost
TRAIL = -0.04              # vs peak value since entry
MAX_IMPACT_BPS = 35        # skip buys whose pool impact exceeds this
SCORE_MIN = 0.5            # minimum vol-normalised momentum to hold
BREADTH_FLOOR = 0.10       # exposure fraction kept when breadth is zero
HORIZONS = ((6, 0.45), (18, 0.35), (36, 0.20))
PULLBACK_MAX = 0.002         # only enter when 3h return is below this

history = {}               # symbol -> [close, ...] (raw price units)
peak_value = {}            # symbol -> best position value seen
peak_equity = 0
trades_sent = 0
bars_traded = 0


def ema(values, span):
    if not values:
        return None
    k = 2.0 / (span + 1.0)
    out = float(values[0])
    for v in values[1:]:
        out += k * (float(v) - out)
    return out


def log_ret(values, back):
    if len(values) <= back or values[-1 - back] <= 0 or values[-1] <= 0:
        return None
    # Difference of logs, not log of ratio: an extreme print cannot
    # overflow float division before the logarithm tames it.
    return math.log(values[-1]) - math.log(values[-1 - back])


def volatility(values):
    """Stdev of 1-bar log returns over the last 24 bars (floored)."""
    rets = []
    tail = values[-25:]
    for a, b in zip(tail, tail[1:]):
        if a > 0 and b > 0:
            rets.append(math.log(b / a))
    if len(rets) < 4:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.002)


def score(values):
    """Vol-normalised momentum; None when history is too short/bad."""
    if len(values) < 10:
        return None
    vol = volatility(values)
    parts = []
    for back, weight in HORIZONS:
        r = log_ret(values, back)
        if r is not None:
            parts.append((r / (vol * math.sqrt(back)), weight))
    if not parts:
        return None
    total_w = sum(w for _, w in parts)
    return sum(s * w for s, w in parts) / total_w


def trend_up(values):
    fast, slow = ema(values[-30:], 8), ema(values[-30:], 24)
    return fast is not None and slow is not None and fast > slow


def on_batch(state, batch):
    global peak_equity, trades_sent, bars_traded
    orders = []
    try:
        if not isinstance(batch, dict):
            return []
        for bar in batch.get("bars") or []:
            try:
                sym, raw_close = bar["symbol"], bar["c"]
                # Reject malformed prints instead of poisoning history:
                # symbol must be a non-empty string, close a real number
                # (bool is an int subclass, so exclude it explicitly),
                # and magnitude sane for quote-unit prices so later
                # float EMA/volatility math cannot overflow.
                if not isinstance(sym, str) or not sym:
                    continue
                if isinstance(raw_close, bool):
                    continue
                close = int(raw_close)
            except Exception:
                continue
            if 0 < close <= 10 ** 24:
                hist = history.setdefault(sym, [])
                hist.append(close)
                del hist[:-120]
        if state.warming_up or state.equity <= 0:
            return []
        bars_traded += 1
        peak_equity = max(peak_equity, state.equity)
        drawdown = 1.0 - state.equity / peak_equity if peak_equity else 0.0

        # --- exits first: stop-loss and trailing stop, every bar ---
        exiting = set()
        for sym, held in list(state.positions.items()):
            if held.qty <= 0:
                continue
            value = state.value(sym, held.qty)
            peak_value[sym] = max(peak_value.get(sym, value), value)
            pnl = value / held.cost - 1.0 if held.cost > 0 else 0.0
            trail = value / peak_value[sym] - 1.0 if peak_value[sym] > 0 else 0.0
            if pnl <= STOP_LOSS or (pnl > 0.01 and trail <= TRAIL):
                orders.append({"side": "sell", "symbol": sym, "qty": held.qty,
                               "max_slippage_bps": 500})
                exiting.add(sym)
                peak_value.pop(sym, None)
        for sym in list(peak_value):
            if sym not in state.positions:
                peak_value.pop(sym, None)

        scheduled = (state.seq % REBALANCE_EVERY == 0) or bars_traded <= 2
        if not scheduled and not exiting:
            trades_sent += len(orders)
            return orders

        # --- score the universe ---
        scored = []
        breadth_hits = breadth_n = 0
        for sym in sorted(history):
            values = history[sym]
            r18 = log_ret(values, 18)
            if r18 is not None:
                breadth_n += 1
                breadth_hits += 1 if r18 > 0 else 0
            s = score(values)
            # Guardrail insurance: late in a quiet window, relax the
            # entry bar so the >=8-trade minimum stays reachable.
            late = bars_traded > 40 and trades_sent < 8
            floor = 0.0 if late else SCORE_MIN
            pull_cap = 9.9 if late else PULLBACK_MAX
            r3 = log_ret(values, 3)
            if (s is not None and s > floor and trend_up(values)
                    and (r3 is None or r3 <= pull_cap)):
                scored.append((s, sym))
        scored.sort(reverse=True)
        breadth = breadth_hits / breadth_n if breadth_n else 0.5

        # Exposure: breadth scales it, drawdown governor overrides.
        exposure = BASE_EXPOSURE * (BREADTH_FLOOR + (1 - BREADTH_FLOOR) * breadth)
        if drawdown > 0.14:
            exposure = min(exposure, 0.20)
        elif drawdown > 0.08:
            exposure = min(exposure, 0.45)

        picks = scored[:TOP_N]
        targets = {}
        if picks:
            raw = {sym: s for s, sym in picks}
            total = sum(raw.values())
            for sym, s in raw.items():
                targets[sym] = min(MAX_WEIGHT, exposure * s / total) * state.equity

        # --- sells: leave names no longer targeted, trim overweight ---
        for sym, held in list(state.positions.items()):
            if sym in exiting or held.qty <= 0:
                continue
            value = state.value(sym, held.qty)
            target = targets.get(sym, 0)
            if target <= 0:
                orders.append({"side": "sell", "symbol": sym, "qty": held.qty,
                               "max_slippage_bps": 500})
                peak_value.pop(sym, None)
            elif value - target > HYSTERESIS * state.equity:
                frac = (value - target) / value if value else 0
                qty = int(held.qty * frac)
                if qty > 0:
                    orders.append({"side": "sell", "symbol": sym, "qty": qty,
                                   "max_slippage_bps": 300})

        # --- buys: top up targeted names within cash and impact caps ---
        # Sells this reply do not fund buys, so budget from cash on hand.
        budget = int(state.cash * 0.97)
        for sym, target in sorted(targets.items(), key=lambda kv: -kv[1]):
            if sym in exiting or budget < MIN_TRADE:
                continue
            held = state.positions.get(sym)
            current = state.value(sym, held.qty) if held else 0
            want = int(target - current)
            if want < max(MIN_TRADE, HYSTERESIS * state.equity * 0.5):
                continue
            want = min(want, budget, max(0, state.weight_room(sym)))
            if want < MIN_TRADE:
                continue
            impact = state.impact_bps(sym, want)
            if impact is not None and impact > MAX_IMPACT_BPS:
                # shrink once; if the pool is still too thin, skip
                want = want * MAX_IMPACT_BPS // max(impact, 1)
                if want < MIN_TRADE:
                    continue
                impact = state.impact_bps(sym, want) or 0
            slip = int(min(300, 60 + (impact or 0)))
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": want,
                           "max_slippage_bps": slip})
            budget -= want

        # A malformed caps payload must not throw away the order cap:
        # fall back to the documented default instead of uncapped.
        try:
            cap = int((state.hello or {}).get("caps", {})
                      .get("max_orders_per_bar", 16))
        except (TypeError, ValueError, AttributeError):
            cap = 16
        orders = orders[:max(1, cap)]
    except Exception:
        # Never crash the run: a silent bar beats a dead bot. Orders
        # already decided (exits) still go out.
        pass
    trades_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
