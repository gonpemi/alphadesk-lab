"""Real historical and live OHLCV market data fetcher with SQLite caching.

Primary source: Binance Public REST API (no API key needed).
Fallbacks: Bybit Public API and Coinbase Exchange Public API.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from typing import Any

import httpx

from backend.config import MARKET_DB_PATH

INTERVAL_MS = {
    "5m": 5 * 60 * 1000,
    "15m": 15 * 60 * 1000,
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}

BYBIT_INTERVAL = {
    "5m": "5",
    "15m": "15",
    "1h": "60",
    "4h": "240",
    "1d": "D",
}

COINBASE_GRANULARITY = {
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,  # Note: Coinbase supports 3600 / 21600; 1h is standard
    "1d": 86400,
}


@dataclass(slots=True)
class Candle:
    timestamp_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float


def _init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(MARKET_DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS candles (
            symbol TEXT NOT NULL,
            interval TEXT NOT NULL,
            timestamp_ms INTEGER NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            PRIMARY KEY (symbol, interval, timestamp_ms)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_candles_lookup ON candles(symbol, interval, timestamp_ms)"
    )
    conn.commit()
    return conn


def _fetch_binance_klines(
    client: httpx.Client,
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
) -> list[Candle]:
    candles: list[Candle] = []
    cursor = start_ms
    step = INTERVAL_MS[interval]
    while cursor < end_ms:
        resp = client.get(
            "https://api.binance.com/api/v3/klines",
            params={
                "symbol": symbol,
                "interval": interval,
                "startTime": cursor,
                "endTime": end_ms,
                "limit": 1000,
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        rows = resp.json()
        if not rows:
            break
        for r in rows:
            candles.append(
                Candle(
                    timestamp_ms=int(r[0]),
                    open=float(r[1]),
                    high=float(r[2]),
                    low=float(r[3]),
                    close=float(r[4]),
                    volume=float(r[5]),
                )
            )
        last_ts = int(rows[-1][0])
        if last_ts <= cursor:
            break
        cursor = last_ts + step
        if len(rows) < 1000:
            break
        time.sleep(0.05)
    return candles


def _fetch_bybit_klines(
    client: httpx.Client,
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
) -> list[Candle]:
    candles: list[Candle] = []
    cursor_end = end_ms
    bybit_iv = BYBIT_INTERVAL[interval]
    step = INTERVAL_MS[interval]
    while cursor_end > start_ms:
        resp = client.get(
            "https://api.bybit.com/v5/market/kline",
            params={
                "category": "spot",
                "symbol": symbol,
                "interval": bybit_iv,
                "start": start_ms,
                "end": cursor_end,
                "limit": 1000,
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        rows = payload.get("result", {}).get("list", [])
        if not rows:
            break
        batch = []
        for r in rows:
            batch.append(
                Candle(
                    timestamp_ms=int(r[0]),
                    open=float(r[1]),
                    high=float(r[2]),
                    low=float(r[3]),
                    close=float(r[4]),
                    volume=float(r[5]),
                )
            )
        candles.extend(batch)
        oldest_ts = min(c.timestamp_ms for c in batch)
        if oldest_ts <= start_ms or len(rows) < 200:
            break
        cursor_end = oldest_ts - step
        time.sleep(0.05)
    candles.sort(key=lambda c: c.timestamp_ms)
    return candles


def _fetch_coinbase_klines(
    client: httpx.Client,
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
) -> list[Candle]:
    base = symbol.replace("USDT", "").replace("USD", "")
    product = f"{base}-USD"
    gran = COINBASE_GRANULARITY.get(interval, 3600)
    step_ms = gran * 1000
    max_chunk_ms = 290 * step_ms
    candles: list[Candle] = []
    cursor = start_ms
    while cursor < end_ms:
        chunk_end = min(cursor + max_chunk_ms, end_ms)
        resp = client.get(
            f"https://api.exchange.coinbase.com/products/{product}/candles",
            params={
                "granularity": gran,
                "start": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cursor / 1000)),
                "end": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(chunk_end / 1000)),
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        rows = resp.json()
        for r in rows:
            # Coinbase returns [time_sec, low, high, open, close, volume]
            candles.append(
                Candle(
                    timestamp_ms=int(r[0]) * 1000,
                    open=float(r[3]),
                    high=float(r[2]),
                    low=float(r[1]),
                    close=float(r[4]),
                    volume=float(r[5]),
                )
            )
        cursor = chunk_end + step_ms
        time.sleep(0.08)
    dedup = {c.timestamp_ms: c for c in candles}
    return [dedup[k] for k in sorted(dedup)]


def fetch_ohlcv(
    symbol: str,
    interval: str = "1h",
    days: int = 180,
    force_refresh: bool = False,
) -> tuple[list[Candle], str]:
    """Fetch real OHLCV candles with SQLite caching. Returns (candles, source_name)."""
    if interval not in INTERVAL_MS:
        raise ValueError(f"Unsupported interval: {interval}")

    now_ms = int(time.time() * 1000)
    step = INTERVAL_MS[interval]
    end_ms = (now_ms // step) * step
    start_ms = end_ms - days * 24 * 60 * 60 * 1000

    conn = _init_db()
    try:
        if not force_refresh:
            cur = conn.execute(
                """
                SELECT timestamp_ms, open, high, low, close, volume
                FROM candles
                WHERE symbol = ? AND interval = ? AND timestamp_ms >= ? AND timestamp_ms <= ?
                ORDER BY timestamp_ms ASC
                """,
                (symbol, interval, start_ms, end_ms),
            )
            cached = [Candle(*row) for row in cur.fetchall()]
            expected_bars = int((end_ms - start_ms) / step)
            # Use cache if >= 94% coverage and the latest COMPLETED candle is already cached
            last_closed_open_ms = end_ms - step
            if cached and len(cached) >= expected_bars * 0.94 and cached[-1].timestamp_ms >= last_closed_open_ms:
                return cached, "sqlite-cache"

        # Fetch missing/fresh data from real public exchanges
        providers = [
            ("binance", _fetch_binance_klines),
            ("bybit", _fetch_bybit_klines),
            ("coinbase", _fetch_coinbase_klines),
        ]
        last_err: Exception | None = None
        fetched: list[Candle] = []
        source_used = "unknown"

        with httpx.Client(headers={"User-Agent": "AlphaDesk-TradingLab/1.0"}) as client:
            for name, fn in providers:
                try:
                    fetched = fn(client, symbol, interval, start_ms, end_ms)
                    if len(fetched) >= 50:
                        source_used = name
                        break
                except Exception as exc:
                    last_err = exc
                    continue

        if not fetched:
            # Fallback to whatever is already in cache
            cur = conn.execute(
                """
                SELECT timestamp_ms, open, high, low, close, volume
                FROM candles
                WHERE symbol = ? AND interval = ?
                ORDER BY timestamp_ms ASC
                """,
                (symbol, interval),
            )
            cached = [Candle(*row) for row in cur.fetchall()]
            if cached:
                return cached, "sqlite-cache-stale"
            raise RuntimeError(f"Failed to fetch OHLCV for {symbol} from all exchanges: {last_err}")

        conn.executemany(
            """
            INSERT OR REPLACE INTO candles
            (symbol, interval, timestamp_ms, open, high, low, close, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (symbol, interval, c.timestamp_ms, c.open, c.high, c.low, c.close, c.volume)
                for c in fetched
            ],
        )
        conn.commit()
        return fetched, source_used
    finally:
        conn.close()


def get_latest_prices(symbols: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch live spot prices and 24h changes for symbols."""
    result: dict[str, dict[str, Any]] = {}
    with httpx.Client(headers={"User-Agent": "AlphaDesk-TradingLab/1.0"}, timeout=10.0) as client:
        try:
            resp = client.get("https://api.binance.com/api/v3/ticker/24hr")
            resp.raise_for_status()
            by_sym = {item["symbol"]: item for item in resp.json()}
            for s in symbols:
                if s in by_sym:
                    item = by_sym[s]
                    result[s] = {
                        "price": float(item["lastPrice"]),
                        "change_24h_pct": float(item["priceChangePercent"]),
                        "volume_24h_usd": float(item["quoteVolume"]),
                        "source": "binance",
                    }
            if len(result) == len(symbols):
                return result
        except Exception:
            pass

        # Fallback: Hyperliquid allMids
        try:
            resp = client.post("https://api.hyperliquid.xyz/info", json={"type": "allMids"})
            resp.raise_for_status()
            mids = resp.json()
            for s in symbols:
                coin = s.replace("USDT", "").replace("USD", "")
                if coin in mids and s not in result:
                    result[s] = {
                        "price": float(mids[coin]),
                        "change_24h_pct": 0.0,
                        "volume_24h_usd": 0.0,
                        "source": "hyperliquid",
                    }
        except Exception:
            pass
    return result


if __name__ == "__main__":
    candles, src = fetch_ohlcv("BTCUSDT", "1h", days=7)
    print(f"Fetched {len(candles)} BTCUSDT 1h candles from {src}. Latest close: {candles[-1].close}")
