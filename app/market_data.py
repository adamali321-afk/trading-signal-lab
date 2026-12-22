from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Protocol
import asyncio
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
        if not self.api_key: raise RuntimeError("Twelve Data API key is not configured")
        params = {"symbol": symbol, "interval": interval, "outputsize": outputsize, "apikey": self.api_key, "format": "JSON", "order": "ASC", "timezone": "UTC"}
        # Extended-hours candles are supported only at 1m, 5m, 15m and 30m.
        if interval in {"1min", "5min", "15min", "30min"}:
            params["prepost"] = "true"
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.get(self.BASE_URL, params=params)
            if response.status_code == 403 and params.get("prepost") == "true":
                # Basic subscriptions cannot access extended-hours candles. Retry standard session data.
                self.extended_hours_notice = "Extended-hours candles are not included in your Twelve Data plan; standard-session candles are being used."
                params.pop("prepost", None)
                response = await client.get(self.BASE_URL, params=params)
            if response.status_code >= 400:
                try:
                    error_payload = response.json()
                    detail = error_payload.get("message", str(error_payload))
                except Exception:
                    detail = response.text[:240]
                raise RuntimeError(f"Twelve Data {response.status_code} for {symbol} ({interval}): {detail}")
            payload = response.json()
            if payload.get("status") == "error" or "values" not in payload:
                message = payload.get("message", payload.get("code", "Twelve Data returned no candle values"))
                if params.get("prepost") == "true" and str(payload.get("code", "")) == "403":
                    self.extended_hours_notice = "Extended-hours candles are not included in your Twelve Data plan; standard-session candles are being used."
                    params.pop("prepost", None)
                    response = await client.get(self.BASE_URL, params=params)
                    response.raise_for_status()
                    payload = response.json()
                else:
                    raise RuntimeError(message)
        if "values" not in payload:
            raise RuntimeError(payload.get("message", payload.get("code", "Twelve Data returned no candle values")))
        rows=[]
        for item in payload["values"]:
            rows.append(Candle(str(item["datetime"]), float(item["open"]), float(item["high"]), float(item["low"]), float(item["close"]), float(item.get("volume") or 0)))
        return _clean(rows)[-outputsize:]

def _clean(rows: list[Candle]) -> list[Candle]:
    by_time={}
    for c in rows:
        if c.high < max(c.open,c.close,c.low) or c.low > min(c.open,c.close,c.high): continue
        if not all(math.isfinite(x) for x in (c.open,c.high,c.low,c.close,c.volume)): continue
        if min(c.open,c.high,c.low,c.close) <= 0: continue
        by_time[c.datetime]=c
    return [by_time[k] for k in sorted(by_time)]

class MarketDataRouter:
    def __init__(self, primary: str, api_key: str, yahoo_fallback: bool = False):
        self.primary_name = "twelvedata"
        self.api_key = api_key

    async def candles(self, symbol: str, interval: str, outputsize: int = 300):
        provider = TwelveDataProvider(self.api_key)
        rows = await provider.candles(symbol, interval, outputsize)
        if len(rows) < 30:
            raise RuntimeError(f"Only {len(rows)} candles returned; at least 30 are required")
        return rows, provider.name, ([provider.extended_hours_notice] if provider.extended_hours_notice else [])
