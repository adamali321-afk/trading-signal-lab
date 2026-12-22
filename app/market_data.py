from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Protocol
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import httpx
import math


@dataclass
class Candle:
    datetime: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    def to_dict(self): return asdict(self)


class MarketDataProvider(Protocol):
    name: str
    async def candles(self, symbol: str, interval: str, outputsize: int = 300) -> list[Candle]: ...


class TwelveDataProvider:
    name = "Twelve Data"
    BASE_URL = "https://api.twelvedata.com/time_series"

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.extended_hours_notice = None

    async def candles(self, symbol: str, interval: str, outputsize: int = 300) -> list[Candle]:
        if not self.api_key:
            raise RuntimeError("Twelve Data API key is not configured")
        params = {"symbol": symbol, "interval": interval, "outputsize": outputsize,
                  "apikey": self.api_key, "format": "JSON", "order": "ASC", "timezone": "UTC"}
        # Basic subscriptions do not include extended-hours candles.
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.get(self.BASE_URL, params=params)
            if response.status_code >= 400:
                try:
                    detail = response.json().get("message", response.text[:240])
                except Exception:
                    detail = response.text[:240]
                raise RuntimeError(f"Twelve Data {response.status_code} for {symbol} ({interval}): {detail}")
            payload = response.json()
        if payload.get("status") == "error" or "values" not in payload:
            raise RuntimeError(payload.get("message", payload.get("code", "Twelve Data returned no candle values")))
        rows = [Candle(str(item["datetime"]), float(item["open"]), float(item["high"]),
                       float(item["low"]), float(item["close"]), float(item.get("volume") or 0))
                for item in payload["values"]]
        return _clean(rows)[-outputsize:]


class AlpacaProvider:
    """Alpaca Basic IEX market data. IEX bars include eligible pre/post-market trades."""
    name = "Alpaca IEX"
    BASE_URL = "https://data.alpaca.markets/v2"

    TIMEFRAMES = {
        "5min": "5Min",
        "15min": "15Min",
        "1h": "1Hour",
        "4h": "4Hour",
        "1day": "1Day",
    }

    def __init__(self, key_id: str, secret_key: str):
        self.key_id = key_id
        self.secret_key = secret_key

    @property
    def headers(self):
        return {"APCA-API-KEY-ID": self.key_id, "APCA-API-SECRET-KEY": self.secret_key}

    async def candles(self, symbol: str, interval: str, outputsize: int = 300) -> list[Candle]:
        if not self.key_id or not self.secret_key:
            raise RuntimeError("Alpaca API credentials are not configured")
        timeframe = self.TIMEFRAMES.get(interval)
        if not timeframe:
            raise ValueError(f"Unsupported Alpaca timeframe: {interval}")
        now = datetime.now(timezone.utc)
        # A generous calendar window accommodates weekends, holidays and extended-hours bars.
        days = max(30, outputsize * (3 if interval != "1day" else 2))
        start = (now - timedelta(days=days)).isoformat(timespec="seconds").replace("+00:00", "Z")
        params = {"timeframe": timeframe, "start": start,
                  "end": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
                  "limit": 10000, "adjustment": "split", "feed": "iex", "sort": "asc"}
        async with httpx.AsyncClient(timeout=30, headers=self.headers) as client:
            response = await client.get(f"{self.BASE_URL}/stocks/{symbol}/bars", params=params)
            if response.status_code >= 400:
                try:
                    detail = response.json().get("message", response.text[:240])
                except Exception:
                    detail = response.text[:240]
                raise RuntimeError(f"Alpaca {response.status_code} for {symbol} ({interval}): {detail}")
            payload = response.json()
        raw = payload.get("bars") or []
        rows = [Candle(str(item["t"]), float(item["o"]), float(item["h"]),
                       float(item["l"]), float(item["c"]), float(item.get("v") or 0))
                for item in raw]
        rows = _clean(rows)
        if len(rows) < min(30, outputsize):
            raise RuntimeError(f"Alpaca IEX returned only {len(rows)} candles for {symbol} ({interval})")
        return rows[-outputsize:]

    async def quote(self, symbol: str) -> dict:
        if not self.key_id or not self.secret_key:
            raise RuntimeError("Alpaca API credentials are not configured")
        async with httpx.AsyncClient(timeout=12, headers=self.headers) as client:
            response = await client.get(f"{self.BASE_URL}/stocks/{symbol}/snapshot", params={"feed": "iex"})
            if response.status_code >= 400:
                try:
                    detail = response.json().get("message", response.text[:200])
                except Exception:
                    detail = response.text[:200]
                raise RuntimeError(f"Alpaca {response.status_code} quote for {symbol}: {detail}")
            payload = response.json()
        trade = payload.get("latestTrade") or {}
        previous = payload.get("prevDailyBar") or {}
        price = trade.get("p")
        stamp_text = trade.get("t")
        stamp = None
        quote_time = None
        if stamp_text:
            quote_time = datetime.fromisoformat(str(stamp_text).replace("Z", "+00:00"))
            if quote_time.tzinfo is None:
                quote_time = quote_time.replace(tzinfo=timezone.utc)
            stamp = int(quote_time.timestamp())
        now = datetime.now(timezone.utc)
        age = (now - quote_time).total_seconds() if quote_time else None
        ny = now.astimezone(ZoneInfo("America/New_York"))
        minute_of_day = ny.hour * 60 + ny.minute
        weekday = ny.weekday() < 5
        if age is not None and -60 <= age <= 300 and weekday:
            if 4 * 60 <= minute_of_day < 9 * 60 + 30:
                session = "PRE-MARKET"
            elif 9 * 60 + 30 <= minute_of_day < 16 * 60:
                session = "REGULAR SESSION"
            elif 16 * 60 <= minute_of_day < 20 * 60:
                session = "AFTER-HOURS"
            else:
                session = "STALE / OUTSIDE SUPPORTED SESSION"
        else:
            session = "PREVIOUS CLOSE"
        return {
            "symbol": symbol, "price": float(price) if price is not None else float(previous.get("c") or 0),
            "currency": "USD", "session": session, "timestamp": stamp,
            "quote_datetime": stamp_text, "previous_close": float(previous.get("c") or 0),
            "is_live_session_price": session in ("PRE-MARKET", "REGULAR SESSION", "AFTER-HOURS"),
            "source": "Alpaca IEX snapshot", "exchange": trade.get("x", "IEX"),
            "age_seconds": round(age, 1) if age is not None else None,
            "feed": "IEX", "market_coverage": "IEX exchange only"
        }


def _clean(rows: list[Candle]) -> list[Candle]:
    by_time = {}
    for c in rows:
        if c.high < max(c.open, c.close, c.low) or c.low > min(c.open, c.close, c.high):
            continue
        if not all(math.isfinite(x) for x in (c.open, c.high, c.low, c.close, c.volume)):
            continue
        if min(c.open, c.high, c.low, c.close) <= 0:
            continue
        by_time[c.datetime] = c
    return [by_time[k] for k in sorted(by_time)]


class MarketDataRouter:
    def __init__(self, primary: str, api_key: str, alpaca_key: str = "", alpaca_secret: str = ""):
        self.primary_name = "alpaca_iex" if alpaca_key and alpaca_secret else "twelvedata"
        self.api_key = api_key
        self.alpaca = AlpacaProvider(alpaca_key, alpaca_secret) if alpaca_key and alpaca_secret else None
        self.twelve = TwelveDataProvider(api_key)

    async def candles(self, symbol: str, interval: str, outputsize: int = 300):
        errors = []
        # Alpaca IEX is preferred for intraday bars so eligible extended-hours trades are included.
        if self.alpaca and interval in {"5min", "15min", "1h", "4h"}:
            try:
                rows = await self.alpaca.candles(symbol, interval, outputsize)
                return rows, self.alpaca.name, errors
            except Exception as exc:
                errors.append(f"Alpaca IEX unavailable: {str(exc)[:180]}")
        rows = await self.twelve.candles(symbol, interval, outputsize)
        if len(rows) < 30:
            raise RuntimeError(f"Only {len(rows)} candles returned; at least 30 are required")
        if errors:
            errors.append("Fell back to Twelve Data; extended-hours coverage may be unavailable.")
        return rows, self.twelve.name, errors
