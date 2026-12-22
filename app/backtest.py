from __future__ import annotations
from bisect import bisect_right
from .analysis import analyse
from .market_data import Candle

def _historical_context(index, candles, benchmark_index):
    if not benchmark_index:
        return {}
    stamp = candles[index].datetime
    benchmark_rows = {}
    for symbol, (times, rows) in benchmark_index.items():
        j = bisect_right(times, stamp) - 1
        if j < 50:
            return {}
        closes = [row.close for row in rows[:j + 1]]
        ema20 = sum(closes[-20:]) / 20
        ema50 = sum(closes[-50:]) / 50
        bias = "BULLISH" if closes[-1] > ema20 > ema50 else "BEARISH" if closes[-1] < ema20 < ema50 else "NEUTRAL"
        benchmark_rows[symbol] = {"bias": bias, "return20": (closes[-1] / closes[-21] - 1) * 100}
    if "SPY" not in benchmark_rows or "QQQ" not in benchmark_rows or index < 20:
        return {}
    spy, qqq = benchmark_rows["SPY"], benchmark_rows["QQQ"]
    market_bias = spy["bias"] if spy["bias"] == qqq["bias"] and spy["bias"] in ("BULLISH", "BEARISH") else "NEUTRAL"
    stock_return = (candles[index].close / candles[index - 20].close - 1) * 100
    return {"market_regime": market_bias.title() if market_bias != "NEUTRAL" else "Mixed / sideways",
            "market_bias": market_bias, "relative_strength": stock_return - qqq["return20"],
            "status": "Historical SPY/QQQ context aligned to signal candle"}

def run_backtest(candles: list[Candle], max_holding: int = 20, benchmark_candles: dict | None = None) -> dict:
    if len(candles) < 100:
        raise ValueError(f"At least 100 candles are required for a useful basic backtest; received {len(candles)}")
    benchmark_index = {}
    for symbol, rows in (benchmark_candles or {}).items():
        ordered = sorted(rows, key=lambda row: row.datetime)
        benchmark_index[symbol] = ([row.datetime for row in ordered], ordered)
    has_benchmarks = "SPY" in benchmark_index and "QQQ" in benchmark_index
    trades = []
    i = 59
    while i < len(candles) - 1:
        context = _historical_context(i, candles, benchmark_index) if has_benchmarks else {}
        snapshot = analyse(candles[:i + 1], context)
        direction = snapshot["direction"]
        if direction == "WAIT":
            i += 1
            continue
        entry_bar = candles[i + 1]
        entry = entry_bar.open
        risk = max(1.5 * snapshot["atr14"], entry * .002)
        if direction == "LONG":
            stop, target = entry - risk, entry + 2 * risk
        else:
            stop, target = entry + risk, entry - 2 * risk
        exit_price = exit_time = reason = exit_index = None
        end = min(len(candles), i + 1 + max_holding)
        for j in range(i + 1, end):
            bar = candles[j]
            if direction == "LONG":
                stop_hit, target_hit = bar.low <= stop, bar.high >= target
                if stop_hit:
                    exit_price, reason = (min(bar.open, stop) if bar.open < stop else stop), "STOP_LOSS"
                elif target_hit:
                    exit_price, reason = target, "TAKE_PROFIT"
            else:
                stop_hit, target_hit = bar.high >= stop, bar.low <= target
                if stop_hit:
                    exit_price, reason = (max(bar.open, stop) if bar.open > stop else stop), "STOP_LOSS"
                elif target_hit:
                    exit_price, reason = target, "TAKE_PROFIT"
            if exit_price is not None:
                exit_time, exit_index = bar.datetime, j
                break
        if exit_price is None:
            exit_index = end - 1
            exit_bar = candles[exit_index]
            exit_price, exit_time, reason = exit_bar.close, exit_bar.datetime, "TIME_EXIT"
        result_r = (exit_price - entry) / risk if direction == "LONG" else (entry - exit_price) / risk
        trades.append({"direction": direction, "signal_time": candles[i].datetime, "entry_time": entry_bar.datetime,
                       "exit_time": exit_time, "entry": round(entry, 6), "stop_loss": round(stop, 6),
                       "take_profit": round(target, 6), "exit": round(exit_price, 6), "exit_reason": reason,
                       "result_r": round(result_r, 3)})
        i = max(i + 1, exit_index + 1)
    rs = [trade["result_r"] for trade in trades]
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r < 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    equity = peak = drawdown = 0.0
    for value in rs:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    warning = "Historical simulation, not a forecast. It uses next-candle-open entries and ignores spread, fees, slippage, borrow costs and event risk. Same-candle stop/target ambiguity is resolved in favour of the stop. Results are not proof of future performance or a calibrated probability."
    if has_benchmarks:
        warning += " Historical SPY/QQQ market regime and QQQ-relative strength are aligned to each signal candle."
    else:
        warning += " SPY/QQQ benchmark history was unavailable, so market context was neutral/unavailable in this backtest."
    return {"candles_tested": len(candles), "trades": len(trades), "wins": len(wins), "losses": len(losses),
            "win_rate_pct": round(len(wins) / len(rs) * 100, 2) if rs else None, "net_r": round(sum(rs), 2),
            "expectancy_r": round(sum(rs) / len(rs), 3) if rs else None,
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else (None if not gross_win else "infinite"),
            "max_drawdown_r": round(drawdown, 2), "max_holding_candles": max_holding,
            "market_context_included": has_benchmarks, "trade_log": trades[-100:], "warning": warning}
