from app.analysis import analyse
from app.market_data import Candle

def test_analysis_returns_no_fake_probability():
    candles=[]
    price=100.0
    for i in range(100):
        op=price; price*=1.002 if i%7 else 0.999
        cl=price
        candles.append(Candle(f"2026-01-{(i%28)+1:02d}T00:00:00+00:00",op,max(op,cl)*1.002,min(op,cl)*.998,cl,1000+i))
    result=analyse(candles)
    assert result['direction'] in {'LONG','SHORT','WAIT'}
    assert result['probability'] is None
    assert 0 <= result['setup_score'] <= 100
    assert 0 <= result['risk_score'] <= 100
    assert set(result['score_breakdown']) == {'LONG', 'SHORT'}
    assert result['event_risk_status'].startswith('Not checked')
    assert result['stop_loss'] is None or result['take_profit'] is not None

def test_backtest_returns_metrics_and_trade_log():
    from app.backtest import run_backtest
    candles=[]
    price=100.0
    for i in range(260):
        op=price
        price *= 1.003
        cl=price
        candles.append(Candle(f"2026-02-{(i%28)+1:02d}T{i:04d}:00+00:00",op,max(op,cl)*1.001,min(op,cl)*.999,cl,2000))
    result=run_backtest(candles, max_holding=10)
    assert result['candles_tested']==260
    assert 'win_rate_pct' in result
    assert isinstance(result['trade_log'],list)
    assert 'warning' in result

def test_signal_is_not_opened_twice_for_same_candle(monkeypatch, tmp_path):
    import app.db as db
    monkeypatch.setattr(db, 'DATABASE_PATH', str(tmp_path / 'test.db'))
    db.init_db()
    analysis = {'direction':'LONG','entry_reference':100.0,'stop_loss':98.0,'take_profit':104.0,'last_candle_time':'2026-11-22T10:00:00+00:00'}
    first_id, first_opened = db.save_signal('NVDA','15min',analysis,'test-provider')
    second_id, second_opened = db.save_signal('NVDA','15min',analysis,'test-provider')
    assert first_id != second_id
    assert first_opened is True
    assert second_opened is False
    assert len(db.list_trades('OPEN')) == 1


def test_market_context_is_included_in_setup_score():
    candles = []
    price = 100.0
    for i in range(240):
        op = price
        price *= 1.002
        cl = price
        candles.append(Candle(f"2026-03-{(i % 28) + 1:02d}T00:00:00+00:00", op, cl * 1.002, op * .998, cl, 2500))
    result = analyse(candles, {
        "market_regime": "Bullish",
        "market_bias": "BULLISH",
        "relative_strength": 1.8,
        "status": "SPY and QQQ checked"
    })
    assert result["market_regime"] == "Bullish"
    assert result["market_bias"] == "BULLISH"
    assert result["relative_strength_pct"] == 1.8
    assert result["score_breakdown"]["LONG"]["Market regime"] == 10
    assert result["score_breakdown"]["LONG"]["Relative strength"] == 5
    assert result["ema200"] is not None


def test_backtest_can_use_historical_benchmark_context():
    from app.backtest import run_backtest
    candles = []
    price = 100.0
    for i in range(260):
        op = price
        price *= 1.002
        cl = price
        candles.append(Candle(f"2026-04-{(i % 28) + 1:02d}T{i:04d}:00+00:00", op, cl * 1.002, op * .998, cl, 3000))
    result = run_backtest(candles, max_holding=10, benchmark_candles={"SPY": candles, "QQQ": candles})
    assert result["market_context_included"] is True
    assert "aligned to each signal candle" in result["warning"]


def test_intraday_signal_uses_only_completed_candles():
    from datetime import datetime, timezone
    from app.main import _completed_signal_candles
    now = datetime(2026, 12, 22, 15, 42, tzinfo=timezone.utc)
    rows = [
        Candle("2026-12-22T15:00:00+00:00", 100, 102, 99, 101, 1000),
        Candle("2026-12-22T15:15:00+00:00", 101, 103, 100, 102, 1000),
        Candle("2026-12-22T15:30:00+00:00", 102, 104, 101, 103, 1000),
        Candle("2026-12-22T15:45:00+00:00", 103, 105, 102, 104, 1000),
    ]
    completed = _completed_signal_candles(rows, "15min", now)
    assert [row.datetime for row in completed] == [
        "2026-12-22T15:00:00+00:00",
        "2026-12-22T15:15:00+00:00",
        "2026-12-22T15:30:00+00:00",
    ]


def test_daily_signal_excludes_current_new_york_session_day():
    from datetime import datetime, timezone
    from app.main import _completed_signal_candles
    now = datetime(2026, 12, 22, 15, 42, tzinfo=timezone.utc)
    rows = [
        Candle("2026-12-19T00:00:00+00:00", 100, 102, 99, 101, 1000),
        Candle("2026-12-22T00:00:00+00:00", 101, 103, 100, 102, 1000),
    ]
    completed = _completed_signal_candles(rows, "1day", now)
    assert [row.datetime for row in completed] == ["2026-12-19T00:00:00+00:00"]
