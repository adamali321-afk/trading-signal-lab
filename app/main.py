from fastapi import FastAPI, HTTPException, Query, Header
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
import secrets
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import httpx
from .config import TWELVE_DATA_API_KEY, ALPACA_API_KEY, ALPACA_SECRET_KEY, MARKET_DATA_PROVIDER, APP_VERSION, STRATEGY_VERSION, REPORT_JOB_TOKEN
from .market_data import MarketDataRouter
from .analysis import analyse
from .backtest import run_backtest
from .db import init_db, save_signal, list_signals, list_trades, update_open_trades, performance, daily_reports

app=FastAPI(title="Trading Signal Lab",version=APP_VERSION,description="Local-first market analysis and paper-trading journal. No live order execution.")
BASE=Path(__file__).resolve().parent
app.mount('/static',StaticFiles(directory=BASE/'static'),name='static')
router=MarketDataRouter(MARKET_DATA_PROVIDER,TWELVE_DATA_API_KEY,ALPACA_API_KEY,ALPACA_SECRET_KEY)
_fx_cache={'rate':None,'date':None,'fetched_at':None}
INTERVALS={'5min','15min','1h','4h','1day'}
WATCHLIST=['NVDA','MU','AMD','INTC','MSFT','AAPL','AMZN','TSLA','IREN','CRWV','APLD','WDC','STX','TERA','RIOT','QBTS','RKLB','QQQ','SPY','DIA','IWM']

@app.on_event('startup')
def startup(): init_db()

@app.get('/',response_class=HTMLResponse)
def home(): return (BASE/'static'/'index.html').read_text(encoding='utf-8')


@app.get('/api/health')
def health(): return {'status':'ok','version':APP_VERSION,'strategy_version':STRATEGY_VERSION,'primary_provider':MARKET_DATA_PROVIDER,'yahoo_fallback_enabled':False,'twelve_data_key_configured':bool(TWELVE_DATA_API_KEY),'alpaca_configured':bool(ALPACA_API_KEY and ALPACA_SECRET_KEY),'alpaca_feed':'IEX' if ALPACA_API_KEY and ALPACA_SECRET_KEY else None,'alpaca_extended_hours_enabled':bool(ALPACA_API_KEY and ALPACA_SECRET_KEY),'live_trading_enabled':False}

@app.get('/api/watchlist')
def watchlist(): return WATCHLIST

@app.get('/api/fx/usd-eur')
async def usd_eur_rate():
    """Latest daily USD/EUR reference rate, cached in memory for six hours."""
    now=datetime.now(timezone.utc)
    cached_at=_fx_cache.get('fetched_at')
    if _fx_cache.get('rate') is not None and cached_at and now-cached_at < timedelta(hours=6):
        return {'base':'USD','quote':'EUR','rate':_fx_cache['rate'],'date':_fx_cache['date'],'source':'Frankfurter reference rates','cached':True}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response=await client.get('https://api.frankfurter.dev/v1/latest',params={'base':'USD','symbols':'EUR'})
            response.raise_for_status()
            payload=response.json()
        rate=float(payload['rates']['EUR'])
        if rate <= 0: raise ValueError('Invalid exchange rate')
        _fx_cache.update({'rate':rate,'date':payload.get('date'),'fetched_at':now})
        return {'base':'USD','quote':'EUR','rate':rate,'date':payload.get('date'),'source':'Frankfurter reference rates','cached':False}
    except Exception as exc:
        if _fx_cache.get('rate') is not None:
            return {'base':'USD','quote':'EUR','rate':_fx_cache['rate'],'date':_fx_cache['date'],'source':'Frankfurter reference rates','cached':True,'stale':True}
        raise HTTPException(502,f'USD/EUR reference rate unavailable: {str(exc)[:160]}') from exc


_twelve_quote_cache = {}


def _completed_signal_candles(rows, interval, now=None):
    """Exclude the still-forming candle from indicator calculations."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if interval == '1day':
        ny_date = now.astimezone(ZoneInfo('America/New_York')).date()
        completed = []
        for candle in rows:
            stamp = datetime.fromisoformat(candle.datetime.replace('Z', '+00:00'))
            if stamp.date() < ny_date:
                completed.append(candle)
        return completed
    durations = {'5min': timedelta(minutes=5), '15min': timedelta(minutes=15),
                 '1h': timedelta(hours=1), '4h': timedelta(hours=4)}
    duration = durations[interval]
    completed = []
    for candle in rows:
        stamp = datetime.fromisoformat(candle.datetime.replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if stamp + duration <= now:
            completed.append(candle)
    return completed

@app.get('/api/quote/{symbol}')
async def live_quote(symbol: str):
    """Prefer Alpaca Basic IEX snapshot; never label a stale trade as live."""
    symbol = symbol.upper().strip()
    if not symbol or len(symbol) > 30 or not symbol.replace('-', '').replace('.', '').isalnum():
        raise HTTPException(400, 'Invalid symbol')
    now = datetime.now(timezone.utc)
    cached = _twelve_quote_cache.get(symbol)
    if cached and now - cached['fetched_at'] < timedelta(seconds=15):
        return {**cached['payload'], 'cached': True}
    try:
        if router.alpaca:
            result = await router.alpaca.quote(symbol)
        else:
            # Keep the existing dashboard usable until Alpaca keys are configured.
            # Twelve Data Basic is treated as regular-session/previous-close data only.
            if not TWELVE_DATA_API_KEY:
                raise RuntimeError("Add ALPACA_API_KEY and ALPACA_SECRET_KEY in Render to enable Alpaca IEX quotes.")
            async with httpx.AsyncClient(timeout=12) as client:
                response = await client.get("https://api.twelvedata.com/quote", params={
                    "symbol": symbol, "apikey": TWELVE_DATA_API_KEY, "format": "JSON"
                })
                response.raise_for_status()
                payload = response.json()
            if payload.get("status") == "error":
                raise RuntimeError(payload.get("message", "Twelve Data quote unavailable"))
            value = float(payload.get("close") or 0)
            stamp = int(payload.get("timestamp")) if payload.get("timestamp") else None
            quote_time = datetime.fromtimestamp(stamp, timezone.utc) if stamp else None
            age = (now - quote_time).total_seconds() if quote_time else None
            fresh = age is not None and -60 <= age <= 300
            ny = now.astimezone(ZoneInfo("America/New_York"))
            minute_of_day = ny.hour * 60 + ny.minute
            regular_clock = ny.weekday() < 5 and 9 * 60 + 30 <= minute_of_day < 16 * 60
            session = "REGULAR SESSION" if fresh and regular_clock else "PREVIOUS CLOSE"
            result = {
                "symbol": symbol, "price": value, "currency": payload.get("currency", "USD"),
                "session": session, "timestamp": stamp, "quote_datetime": payload.get("datetime"),
                "previous_close": float(payload.get("previous_close") or value),
                "is_live_session_price": session == "REGULAR SESSION",
                "source": "Twelve Data Basic (temporary fallback; no extended-hours entitlement)",
                "exchange": payload.get("exchange"), "age_seconds": round(age, 1) if age is not None else None,
                "market_coverage": "Limited venue coverage; not consolidated"
            }
        if not result.get('price') or result['price'] <= 0:
            raise RuntimeError("Market-data provider did not return a valid latest trade or previous close.")
        result['session_state'] = result.get('session')
        result['cached'] = False
        _twelve_quote_cache[symbol] = {'payload': result, 'fetched_at': now}
        return result
    except Exception as exc:
        raise HTTPException(502, f'Alpaca quote unavailable: {str(exc)[:180]}') from exc

@app.get('/api/candles/{symbol}')
async def candles(symbol:str,interval:str=Query('15min'),outputsize:int=Query(300,ge=60,le=5000)):
    if interval not in INTERVALS: raise HTTPException(400,'Unsupported interval')
    try:
        data,provider,errors=await router.candles(symbol.upper(),interval,outputsize)
        return {'symbol':symbol.upper(),'interval':interval,'provider':provider,'provider_fallbacks':errors,'candles':[c.to_dict() for c in data]}
    except Exception as e: raise HTTPException(502,str(e)) from e


async def _build_market_context(symbol, interval, candles):
    """Compare broad-market regime and 20-candle relative strength; fail safely if benchmarks are unavailable."""
    import asyncio
    async def fetch_benchmark(ticker):
        rows, provider, errors = await router.candles(ticker, interval, 220)
        rows = _completed_signal_candles(rows, interval)
        closes = [row.close for row in rows]
        ema20 = sum(closes[-20:]) / 20
        ema50 = sum(closes[-50:]) / 50
        bias = "BULLISH" if closes[-1] > ema20 > ema50 else "BEARISH" if closes[-1] < ema20 < ema50 else "NEUTRAL"
        return {"bias": bias, "return20": (closes[-1] / closes[-21] - 1) * 100, "provider": provider}
    try:
        spy, qqq = await asyncio.gather(fetch_benchmark("SPY"), fetch_benchmark("QQQ"))
        if spy["bias"] == qqq["bias"] and spy["bias"] in ("BULLISH", "BEARISH"):
            regime = spy["bias"].title()
            bias = spy["bias"]
        else:
            regime, bias = "Mixed / sideways", "NEUTRAL"
        stock_return = (candles[-1].close / candles[-21].close - 1) * 100
        relative = stock_return - qqq["return20"]
        return {"market_regime": regime, "market_bias": bias, "relative_strength": relative,
                "status": f"SPY and QQQ checked ({spy['provider']}; {qqq['provider']})"}
    except Exception as exc:
        return {"market_regime": "Unavailable", "market_bias": "NEUTRAL", "relative_strength": None,
                "status": f"Benchmark context unavailable: {str(exc)[:120]}"}

@app.get('/api/analyse/{symbol}')
async def analyse_symbol(symbol:str,interval:str=Query('15min')):
    if interval not in INTERVALS: raise HTTPException(400,'Unsupported interval')
    symbol=symbol.upper().strip()
    if not symbol or len(symbol)>30: raise HTTPException(400,'Invalid symbol')
    try:
        data,provider,errors=await router.candles(symbol,interval,300)
        data = _completed_signal_candles(data, interval)
        if len(data) < 60:
            raise ValueError(f'Not enough completed {interval} candles yet; received {len(data)}')
        benchmark_context = await _build_market_context(symbol, interval, data)
        result=analyse(data, benchmark_context)
        # Keep pre/post-market quotes separate from completed-candle indicators.
        # Intraday directional signals are actionable only during the US regular session.
        try:
            quote = await live_quote(symbol)
            result['live_quote_price'] = quote['price']
            result['live_quote_is_live'] = quote['is_live_session_price']
            result['live_quote_currency'] = quote['currency']
            result['live_quote_session'] = quote['session']
            result['live_quote_timestamp'] = quote['timestamp']
            result['extended_hours_available'] = quote.get('extended_hours_available', True)
            session = quote['session']
            extended_allowed = interval in ('5min', '15min') and session in ('PRE-MARKET', 'AFTER-HOURS')
            if session != 'REGULAR SESSION' and not extended_allowed:
                result['direction'] = 'WAIT'
                result['entry_reference'] = None; result['stop_loss'] = None
                result['take_profit'] = None; result['risk_reward'] = None
                result['session_gate'] = f"Signal paused: {session}. Pre-/after-hours signals are enabled only on 5m and 15m intervals with a fresh Alpaca IEX quote."
            else:
                result['session_gate'] = f"{session} confirmed by Alpaca IEX. Coverage is IEX only, not consolidated US market data."
        except Exception as quote_error:
            result['session_gate'] = f"Session could not be verified ({str(quote_error)[:100]}). No fresh quote is available; intraday signal paused."
            result['direction'] = 'WAIT'
            result['entry_reference'] = None; result['stop_loss'] = None
            result['take_profit'] = None; result['risk_reward'] = None
        confirmation_interval={'5min':'1h','15min':'4h','1h':'4h','4h':'1day'}.get(interval)
        if confirmation_interval and result['direction'] in ('LONG','SHORT'):
            try:
                higher_data,higher_provider,higher_errors=await router.candles(symbol,confirmation_interval,200)
                higher_data = _completed_signal_candles(higher_data, confirmation_interval)
                higher=analyse(higher_data, benchmark_context)
                result['base_direction']=result['direction']
                result['higher_timeframe']=confirmation_interval
                result['higher_timeframe_direction']=higher['direction']
                result['higher_timeframe_provider']=higher_provider
                errors.extend(higher_errors)
                if higher['direction'] != result['direction']:
                    result['direction']='WAIT'
                    result['entry_reference']=None; result['stop_loss']=None; result['take_profit']=None; result['risk_reward']=None
                    result['rationale'] += f"; higher timeframe ({confirmation_interval}) is {higher['direction']}, so the signal is downgraded to WAIT"
                    result['mtf_status']='Not confirmed; conflicting or neutral higher-timeframe signal'
                else:
                    result['mtf_status']='Confirmed by higher timeframe'
            except Exception as confirm_error:
                result['base_direction']=result['direction']
                result['higher_timeframe']=confirmation_interval
                result['higher_timeframe_direction']='UNAVAILABLE'
                result['direction']='WAIT'
                result['entry_reference']=None; result['stop_loss']=None; result['take_profit']=None; result['risk_reward']=None
                result['mtf_status']='Confirmation data unavailable; fail-safe WAIT'
                result['rationale'] += f"; higher-timeframe confirmation unavailable ({str(confirm_error)[:120]}), so no trade is opened"
        else:
            result['mtf_status']='Not applied to daily timeframe' if interval=='1day' else 'No directional signal to confirm'
        closed_ids=update_open_trades(symbol,interval,data)
        signal_id,trade_opened=save_signal(symbol,interval,result,provider)
        return {'signal_id':signal_id,'symbol':symbol,'timeframe':interval,'provider':provider,'provider_fallbacks':errors,**result,'paper_trade_opened':trade_opened,'closed_paper_trade_ids':closed_ids,'tradingview_url':f'https://www.tradingview.com/chart/?symbol={symbol}'}
    except ValueError as e: raise HTTPException(422,str(e)) from e
    except Exception as e: raise HTTPException(502,str(e)) from e

@app.get('/api/signals')
def signals(limit:int=Query(100,ge=1,le=500)): return list_signals(limit)

@app.get('/api/paper-trades')
def paper_trades(status:str|None=None,limit:int=Query(200,ge=1,le=1000)):
    if status not in (None,'OPEN','CLOSED'): raise HTTPException(400,'status must be OPEN or CLOSED')
    return list_trades(status,limit)


@app.get('/api/daily-reports')
def daily_report_data(days:int=Query(30,ge=1,le=365)):
    return daily_reports(days)


@app.post('/api/jobs/evaluate-open-trades')
async def evaluate_open_paper_trades(x_job_token:str|None=Header(default=None)):
    if not REPORT_JOB_TOKEN:
        raise HTTPException(503, 'Scheduled evaluation is not configured. Set REPORT_JOB_TOKEN on the service.')
    if not x_job_token or not secrets.compare_digest(x_job_token, REPORT_JOB_TOKEN):
        raise HTTPException(401, 'Invalid job token')
    open_trades = list_trades('OPEN', 1000)
    groups = sorted({(trade['symbol'], trade['timeframe']) for trade in open_trades})
    closed_ids, errors = [], []
    for symbol, timeframe in groups:
        try:
            data, provider, _ = await router.candles(symbol, timeframe, 5000)
            closed_ids.extend(update_open_trades(symbol, timeframe, data))
        except Exception as exc:
            errors.append({"symbol": symbol, "timeframe": timeframe, "error": str(exc)[:200]})
    return {"groups_checked": len(groups), "open_trades_seen": len(open_trades), "trades_closed": len(closed_ids), "closed_trade_ids": closed_ids, "errors": errors}

@app.get('/api/performance')
def stats(): return performance()

@app.get('/api/backtest/{symbol}')
async def backtest_symbol(symbol:str,interval:str=Query('1day'),outputsize:int=Query(500,ge=100,le=2000),max_holding:int=Query(20,ge=1,le=100)):
    if interval not in INTERVALS: raise HTTPException(400,'Unsupported interval')
    try:
        data,provider,errors=await router.candles(symbol.upper(),interval,outputsize)
        benchmark_candles = {}
        benchmark_errors = []
        for benchmark in ("SPY", "QQQ"):
            try:
                rows, benchmark_provider, fallback_errors = await router.candles(benchmark, interval, outputsize)
                benchmark_candles[benchmark] = rows
                benchmark_errors.extend(fallback_errors)
            except Exception as benchmark_error:
                benchmark_errors.append(f"{benchmark}: {str(benchmark_error)[:120]}")
        result=run_backtest(data,max_holding,benchmark_candles if len(benchmark_candles)==2 else None)
        return {'symbol':symbol.upper(),'interval':interval,'provider':provider,'provider_fallbacks':errors+benchmark_errors,**result}
    except ValueError as e: raise HTTPException(422,str(e)) from e
    except Exception as e: raise HTTPException(502,str(e)) from e
