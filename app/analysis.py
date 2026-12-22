from __future__ import annotations
from .market_data import Candle

def _ema(values, period):
    alpha = 2 / (period + 1)
    out, current = [], values[0]
    for value in values:
        current = alpha * value + (1 - alpha) * current
        out.append(current)
    return out

def _rsi(values, period=14):
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]
    avg_gain, avg_loss = sum(gains[:period]) / period, sum(losses[:period]) / period
    for i in range(period, len(changes)):
        avg_gain = ((period - 1) * avg_gain + gains[i]) / period
        avg_loss = ((period - 1) * avg_loss + losses[i]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    return 100 - 100 / (1 + avg_gain / avg_loss)

def _atr(candles, period=14):
    trs = []
    for i, c in enumerate(candles):
        prev = candles[i - 1].close if i else c.close
        trs.append(max(c.high - c.low, abs(c.high - prev), abs(c.low - prev)))
    return sum(trs[-period:]) / min(period, len(trs))

def _adx(candles, period=14):
    if len(candles) < period * 2 + 1:
        return None
    trs, plus_dm, minus_dm = [], [], []
    for i, c in enumerate(candles):
        if i == 0:
            trs.append(c.high - c.low); plus_dm.append(0.0); minus_dm.append(0.0)
            continue
        p = candles[i - 1]
        up, down = c.high - p.high, p.low - c.low
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
        trs.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))
    tr_s, plus_s, minus_s = sum(trs[1:period + 1]), sum(plus_dm[1:period + 1]), sum(minus_dm[1:period + 1])
    dx_values = []
    for i in range(period + 1, len(candles)):
        tr_s = tr_s - tr_s / period + trs[i]
        plus_s = plus_s - plus_s / period + plus_dm[i]
        minus_s = minus_s - minus_s / period + minus_dm[i]
        plus_di = 100 * plus_s / tr_s if tr_s else 0
        minus_di = 100 * minus_s / tr_s if tr_s else 0
        denom = plus_di + minus_di
        dx_values.append(100 * abs(plus_di - minus_di) / denom if denom else 0)
    if not dx_values:
        return None
    adx = sum(dx_values[:period]) / min(period, len(dx_values))
    for value in dx_values[period:]:
        adx = ((period - 1) * adx + value) / period
    return adx

def _pattern(candles):
    if len(candles) < 2:
        return "None detected"
    p, c = candles[-2], candles[-1]
    body, span = abs(c.close - c.open), max(c.high - c.low, 1e-12)
    lower, upper = min(c.open, c.close) - c.low, c.high - max(c.open, c.close)
    if c.close > c.open and p.close < p.open and c.open <= p.close and c.close >= p.open:
        return "Bullish engulfing"
    if c.close < c.open and p.close > p.open and c.open >= p.close and c.close <= p.open:
        return "Bearish engulfing"
    if lower >= 2 * max(body, 1e-9) and upper <= body and body / span < .35:
        return "Hammer-like candle"
    if upper >= 2 * max(body, 1e-9) and lower <= body and body / span < .35:
        return "Shooting-star-like candle"
    if body / span < .1:
        return "Doji-like candle"
    return "None detected"

def analyse(candles: list[Candle], market_context: dict | None = None) -> dict:
    if len(candles) < 60:
        raise ValueError(f"Need at least 60 candles; received {len(candles)}")
    market_context = market_context or {}
    closes, volumes = [c.close for c in candles], [c.volume for c in candles]
    ema20, ema50 = _ema(closes, 20), _ema(closes, 50)
    ema200 = _ema(closes, 200) if len(closes) >= 200 else None
    macd_line = [a - b for a, b in zip(_ema(closes, 12), _ema(closes, 26))]
    signal_line = _ema(macd_line, 9)
    rsi, atr, adx = _rsi(closes), _atr(candles), _adx(candles)
    last = closes[-1]
    volume_base = sum(volumes[-21:-1]) / 20 if sum(volumes[-21:-1]) > 0 else 0
    volume_ratio = volumes[-1] / volume_base if volume_base else None
    typical = [(c.high + c.low + c.close) / 3 for c in candles[-20:]]
    recent_volumes = volumes[-20:]
    vwap = sum(p * v for p, v in zip(typical, recent_volumes)) / sum(recent_volumes) if sum(recent_volumes) > 0 else None
    macd_bull = macd_line[-1] > signal_line[-1]
    trend_bull = last > ema20[-1] > ema50[-1] and (ema200 is None or last > ema200[-1])
    trend_bear = last < ema20[-1] < ema50[-1] and (ema200 is None or last < ema200[-1])
    resistance, support = max(c.high for c in candles[-21:-1]), min(c.low for c in candles[-21:-1])
    breakout_bull, breakout_bear = last > resistance, last < support
    vwap_bull, vwap_bear = (last > vwap, last < vwap) if vwap is not None else (False, False)
    market_bias = market_context.get("market_bias", "NEUTRAL")
    relative = market_context.get("relative_strength")
    long_parts = {
        "Trend structure": 20 if trend_bull else 0,
        "MACD momentum": 15 if macd_bull else 0,
        "RSI momentum": 10 if rsi is not None and 50 < rsi < 70 else 0,
        "ADX trend strength": 10 if adx is not None and adx >= 20 and trend_bull else 0,
        "VWAP position": 10 if vwap_bull else 0,
        "Volume confirmation": 10 if volume_ratio is not None and volume_ratio >= 1.2 else 0,
        "Price structure": 10 if breakout_bull else 0,
        "Market regime": 10 if market_bias == "BULLISH" else 5 if market_bias == "NEUTRAL" else 0,
        "Relative strength": 5 if relative is not None and relative > 0 else 0,
    }
    short_parts = {
        "Trend structure": 20 if trend_bear else 0,
        "MACD momentum": 15 if not macd_bull else 0,
        "RSI momentum": 10 if rsi is not None and 30 < rsi < 50 else 0,
        "ADX trend strength": 10 if adx is not None and adx >= 20 and trend_bear else 0,
        "VWAP position": 10 if vwap_bear else 0,
        "Volume confirmation": 10 if volume_ratio is not None and volume_ratio >= 1.2 else 0,
        "Price structure": 10 if breakout_bear else 0,
        "Market regime": 10 if market_bias == "BEARISH" else 5 if market_bias == "NEUTRAL" else 0,
        "Relative strength": 5 if relative is not None and relative < 0 else 0,
    }
    long_score, short_score = sum(long_parts.values()), sum(short_parts.values())
    risk_pct = atr / last * 100 if last else 100
    risk_score = 100
    risk_score -= min(45, max(0, (risk_pct - 1.5) * 9))
    if adx is not None and adx < 15: risk_score -= 10
    if volume_ratio is None: risk_score -= 10
    elif volume_ratio < .5: risk_score -= 10
    risk_score = max(0, min(100, round(risk_score)))
    direction = "LONG" if long_score >= 65 and long_score - short_score >= 10 else "SHORT" if short_score >= 65 and short_score - long_score >= 10 else "WAIT"
    risk_distance = max(1.5 * atr, last * .002)
    if risk_score < 35:
        direction = "WAIT"
    entry = last
    stop = entry - risk_distance if direction == "LONG" else entry + risk_distance if direction == "SHORT" else None
    target = entry + 2 * risk_distance if direction == "LONG" else entry - 2 * risk_distance if direction == "SHORT" else None
    reasons = [
        "EMA trend " + ("bullish" if trend_bull else "bearish" if trend_bear else "mixed"),
        "MACD " + ("bullish" if macd_bull else "bearish"),
        f"RSI(14) {rsi:.1f}" if rsi is not None else "RSI unavailable",
        f"ADX(14) {adx:.1f}" if adx is not None else "ADX unavailable",
        f"Volume {volume_ratio:.2f}x 20-candle average" if volume_ratio is not None else "Volume unavailable",
        f"Market regime {market_context.get('market_regime', 'unavailable').lower()}",
    ]
    return {
        "direction": direction, "probability": None,
        "probability_status": "Not available: no out-of-sample probability calibration yet.",
        "last_close": round(last, 6), "ema20": round(ema20[-1], 6), "ema50": round(ema50[-1], 6),
        "ema200": round(ema200[-1], 6) if ema200 else None,
        "rsi14": round(rsi, 2) if rsi is not None else None,
        "macd": round(macd_line[-1], 6), "macd_signal": round(signal_line[-1], 6),
        "atr14": round(atr, 6), "atr_pct": round(risk_pct, 2),
        "adx14": round(adx, 2) if adx is not None else None,
        "vwap20": round(vwap, 6) if vwap is not None else None,
        "support20": round(support, 6), "resistance20": round(resistance, 6),
        "volume_ratio": round(volume_ratio, 2) if volume_ratio is not None else None,
        "candlestick_pattern": _pattern(candles),
        "long_score": int(long_score), "short_score": int(short_score),
        "setup_score": int(max(long_score, short_score)), "risk_score": risk_score,
        "score_breakdown": {"LONG": long_parts, "SHORT": short_parts},
        "market_regime": market_context.get("market_regime", "Unavailable"),
        "market_bias": market_bias,
        "relative_strength_pct": round(relative, 2) if relative is not None else None,
        "market_context_status": market_context.get("status", "Benchmark context unavailable"),
        "event_risk_status": "Not checked: no reliable earnings/economic calendar is configured.",
        "entry_reference": round(entry, 6) if direction != "WAIT" else None,
        "stop_loss": round(stop, 6) if stop is not None else None,
        "take_profit": round(target, 6) if target is not None else None,
        "risk_reward": "1:2" if direction != "WAIT" else None,
        "rationale": "; ".join(reasons),
        "candles_used": len(candles), "last_candle_time": candles[-1].datetime,
        "warning": "Rule-based research signal only. Scores are evidence summaries, not success probabilities. Market data, spread, slippage, fees, short-borrow costs and event risk can affect outcomes. Paper trading only."
    }
