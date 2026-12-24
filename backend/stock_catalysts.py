"""Stock Sector Supply-Chain Catalyst Radar (Chips, Batteries, Energy/AI) & News Sentinel.

Features:
1. Real-time stock quotes & 90-day trend/RSI via Yahoo Finance public chart endpoint (no key needed).
2. Live sector & company supply-chain news via Google News RSS + Yahoo Finance RSS.
3. Deterministic catalyst & demand-signal scoring cross-checked against technical extension (avoids chasing overbought spikes).
4. Fractional-share Paper Trading portfolio (200 EUR base) persisted to SQLite.
5. Crypto/Macro News Sentinel (7th agent for the Crypto Paper Desk).
"""

from __future__ import annotations

import sqlite3
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx
import numpy as np

from backend.config import PAPER_DB_PATH
from backend.strategy import rsi as calc_rsi

SECTORS: dict[str, dict[str, Any]] = {
    "CHIPS_AI": {
        "label": "Semiconductores & IA",
        "query": "semiconductor chip demand AI HBM CoWoS Nvidia TSMC shortage orders",
        "tickers": [
            {"ticker": "NVDA", "name": "NVIDIA", "role": "GPUs IA & Data Centers"},
            {"ticker": "TSM", "name": "TSMC", "role": "Fundición avanzada & CoWoS"},
            {"ticker": "ASML", "name": "ASML", "role": "Litografía EUV monopolio"},
            {"ticker": "MU", "name": "Micron", "role": "Memoria HBM para IA"},
            {"ticker": "AMD", "name": "AMD", "role": "Aceleradores IA & CPUs"},
        ],
    },
    "BATTERIES_STORAGE": {
        "label": "Baterías, Litio & Almacenamiento",
        "query": "battery storage demand lithium EV grid megafactory energy storage orders",
        "tickers": [
            {"ticker": "TSLA", "name": "Tesla", "role": "Megapack & Baterías EV"},
            {"ticker": "ALB", "name": "Albemarle", "role": "Productor global de litio"},
            {"ticker": "FLNC", "name": "Fluence Energy", "role": "Almacenamiento en red (BESS)"},
            {"ticker": "ENPH", "name": "Enphase", "role": "Inversores y baterías solares"},
        ],
    },
    "DATA_CENTER_POWER": {
        "label": "Energía & Refrigeración IA",
        "query": "data center power grid electricity demand cooling transformers nuclear AI",
        "tickers": [
            {"ticker": "VRT", "name": "Vertiv", "role": "Refrigeración líquida & energía DC"},
            {"ticker": "ETN", "name": "Eaton", "role": "Infraestructura eléctrica & red"},
            {"ticker": "CEG", "name": "Constellation Energy", "role": "Energía nuclear para data centers"},
        ],
    },
}

BULLISH_CATALYSTS = [
    "demand surge", "strong demand", "soars", "record orders", "backlog", "shortage",
    "capacity expansion", "raises guidance", "beats", "contract", "partnership",
    "ai demand", "hbm", "cowos", "gigafactory", "megapack", "grid expansion",
    "upgrade", "outperform", "breakthrough", "supply tight", "sold out", "ramp up",
]

BEARISH_CATALYSTS = [
    "cuts guidance", "misses", "export ban", "tariff", "lawsuit", "recall",
    "oversupply", "weak demand", "slowdown", "layoffs", "delay", "downgrade",
    "investigation", "ceo resigns", "probe", "crash", "warning", "slump",
]

CRYPTO_PANIC_KEYWORDS = [
    "hack", "hacked", "exploit", "insolvent", "bankrupt", "depeg", "sec sues",
    "emergency rate", "market crash", "liquidation cascade", "exchange halt",
    "war escalates", "cpi shock", "hot inflation",
]

CRYPTO_POSITIVE_KEYWORDS = [
    "etf inflow", "etf approved", "rate cut", "dovish", "institutional adoption",
    "strategic reserve", "record inflow", "upgrade live",
]

_STOCK_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_NEWS_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
CACHE_TTL = 180.0


def _fetch_rss_headlines(query: str, max_items: int = 8) -> list[dict[str, str]]:
    encoded = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded}+when:7d&hl=en-US&gl=US&ceid=US:en"
    items: list[dict[str, str]] = []
    try:
        with httpx.Client(headers={"User-Agent": "Mozilla/5.0 AlphaDesk/1.0"}, timeout=10.0) as client:
            resp = client.get(url)
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
            for item in root.findall(".//item")[:max_items]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                source_el = item.find("source")
                source = source_el.text.strip() if source_el is not None and source_el.text else "News"
                if title:
                    items.append({"title": title, "link": link, "pub_date": pub, "source": source})
    except Exception:
        pass
    return items


def _score_headlines(headlines: list[dict[str, str]], pos_kw: list[str], neg_kw: list[str]) -> tuple[float, list[dict[str, Any]]]:
    total = 0.0
    annotated: list[dict[str, Any]] = []
    for h in headlines:
        low = h["title"].lower()
        pos_hits = [k for k in pos_kw if k in low]
        neg_hits = [k for k in neg_kw if k in low]
        score = len(pos_hits) - len(neg_hits) * 1.25
        total += score
        sentiment = "BULLISH" if score > 0 else ("BEARISH" if score < 0 else "NEUTRAL")
        annotated.append(
            {
                **h,
                "sentiment": sentiment,
                "matched_keywords": pos_hits + neg_hits,
            }
        )
    norm = max(-1.0, min(1.0, total / max(len(headlines) * 0.8, 1.0))) if headlines else 0.0
    return round(norm, 3), annotated


def _fetch_stock_quote(ticker: str) -> dict[str, Any] | None:
    """Fetch real daily OHLCV (3 months) from Yahoo Finance public chart API."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    try:
        with httpx.Client(headers={"User-Agent": "Mozilla/5.0 AlphaDesk/1.0"}, timeout=10.0) as client:
            resp = client.get(url, params={"range": "3mo", "interval": "1d"})
            resp.raise_for_status()
            payload = resp.json()
            res = payload["chart"]["result"][0]
            meta = res.get("meta", {})
            closes_raw = res["indicators"]["quote"][0].get("close", [])
            closes = np.array([c for c in closes_raw if c is not None], dtype=np.float64)
            if len(closes) < 20:
                return None

            price = float(meta.get("regularMarketPrice") or closes[-1])
            prev_close = float(closes[-2]) if len(closes) >= 2 else price
            day_chg = (price / prev_close - 1.0) * 100.0
            ret_20d = (price / closes[-20] - 1.0) * 100.0 if len(closes) >= 20 else 0.0
            sma20 = float(np.mean(closes[-20:]))
            sma50 = float(np.mean(closes[-50:])) if len(closes) >= 50 else sma20
            rsi_arr = calc_rsi(closes, 14)
            rsi_now = float(rsi_arr[-1]) if not np.isnan(rsi_arr[-1]) else 50.0

            trend = "UPTREND" if (price > sma50 and sma20 >= sma50 * 0.99) else (
                "DOWNTREND" if price < sma50 * 0.97 else "CONSOLIDATION"
            )
            return {
                "ticker": ticker,
                "price_usd": round(price, 2),
                "day_change_pct": round(day_chg, 2),
                "return_20d_pct": round(ret_20d, 2),
                "sma20": round(sma20, 2),
                "sma50": round(sma50, 2),
                "rsi_14": round(rsi_now, 1),
                "trend": trend,
            }
    except Exception:
        return None


def get_stock_catalyst_radar(force_refresh: bool = False) -> dict[str, Any]:
    """Scan Semiconductors, Batteries, and Data-Center Power sectors for real demand catalysts."""
    now = time.time()
    if not force_refresh and _STOCK_CACHE["data"] is not None and (now - _STOCK_CACHE["ts"]) < CACHE_TTL:
        return _STOCK_CACHE["data"]

    # Fetch all ticker quotes + sector headlines in parallel
    all_tickers = [t for sec in SECTORS.values() for t in sec["tickers"]]
    quotes: dict[str, dict[str, Any]] = {}
    sector_news: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    with ThreadPoolExecutor(max_workers=8) as pool:
        q_futs = {pool.submit(_fetch_stock_quote, t["ticker"]): t["ticker"] for t in all_tickers}
        n_futs = {pool.submit(_fetch_rss_headlines, sec["query"], 6): key for key, sec in SECTORS.items()}

        for fut in as_completed(q_futs):
            tk = q_futs[fut]
            q = fut.result()
            if q:
                quotes[tk] = q
        for fut in as_completed(n_futs):
            skey = n_futs[fut]
            raw = fut.result()
            sector_news[skey] = _score_headlines(raw, BULLISH_CATALYSTS, BEARISH_CATALYSTS)

    sectors_out = []
    opportunities = []

    for skey, sec in SECTORS.items():
        cat_score, annotated = sector_news.get(skey, (0.0, []))
        stocks_list = []
        for tmeta in sec["tickers"]:
            tk = tmeta["ticker"]
            q = quotes.get(tk)
            if not q:
                continue
            # Combine sector demand catalyst + technical regime (avoid buying parabolic RSI > 75)
            tech_bonus = 25.0 if q["trend"] == "UPTREND" else (10.0 if q["trend"] == "CONSOLIDATION" else -15.0)
            rsi_penalty = -20.0 if q["rsi_14"] > 74 else (10.0 if 42 <= q["rsi_14"] <= 64 else 0.0)
            composite = round(50.0 + cat_score * 30.0 + tech_bonus + rsi_penalty, 1)

            if q["rsi_14"] > 74:
                action = "ESPERAR RETROCESO"
            elif composite >= 68 and q["trend"] != "DOWNTREND":
                action = "CATALIZADOR + TENDENCIA"
            elif composite <= 38:
                action = "EVITAR / DEBILIDAD"
            else:
                action = "VIGILAR"

            row = {
                **tmeta,
                "sector": sec["label"],
                **q,
                "catalyst_score": cat_score,
                "composite_score": composite,
                "signal": action,
            }
            stocks_list.append(row)
            opportunities.append(row)

        sectors_out.append(
            {
                "id": skey,
                "label": sec["label"],
                "catalyst_score": cat_score,
                "status": "DEMANDA ALTA" if cat_score >= 0.25 else ("PRECAUCIÓN" if cat_score <= -0.25 else "ESTABLE"),
                "headlines": annotated[:5],
                "stocks": stocks_list,
            }
        )

    opportunities.sort(key=lambda x: x["composite_score"], reverse=True)
    result = {
        "status": "ok",
        "timestamp": int(now),
        "sectors": sectors_out,
        "top_opportunities": opportunities[:10],
        "paper_portfolio": get_stock_paper_portfolio(quotes),
    }
    _STOCK_CACHE["ts"] = now
    _STOCK_CACHE["data"] = result
    return result


def get_crypto_macro_news(force_refresh: bool = False) -> dict[str, Any]:
    """7th Agent (NEWS_SENTINEL): Real-time crypto & macro RSS risk monitor."""
    now = time.time()
    if not force_refresh and _NEWS_CACHE["data"] is not None and (now - _NEWS_CACHE["ts"]) < CACHE_TTL:
        return _NEWS_CACHE["data"]

    headlines = _fetch_rss_headlines("Bitcoin Ethereum Solana crypto Federal Reserve CPI ETF", max_items=10)
    score, annotated = _score_headlines(headlines, CRYPTO_POSITIVE_KEYWORDS, CRYPTO_PANIC_KEYWORDS)

    panic_hits = [h for h in annotated if h["sentiment"] == "BEARISH"]
    alert_level = "HIGH_RISK" if (len(panic_hits) >= 3 or score <= -0.45) else (
        "ELEVATED" if len(panic_hits) >= 1 else "NORMAL"
    )
    result = {
        "status": "ok",
        "timestamp": int(now),
        "alert_level": alert_level,
        "sentiment_score": score,
        "veto_longs": alert_level == "HIGH_RISK",
        "headlines": annotated[:8],
    }
    _NEWS_CACHE["ts"] = now
    _NEWS_CACHE["data"] = result
    return result


# --- Fractional Stock Paper Trading Portfolio (200 EUR virtual) ---

def _init_stock_paper_db() -> sqlite3.Connection:
    conn = sqlite3.connect(PAPER_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS stock_paper_account (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            initial_capital REAL NOT NULL,
            cash REAL NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS stock_paper_positions (
            ticker TEXT PRIMARY KEY,
            sector TEXT NOT NULL,
            shares REAL NOT NULL,
            avg_price_usd REAL NOT NULL,
            cost_eur REAL NOT NULL,
            thesis TEXT NOT NULL,
            opened_at INTEGER NOT NULL
        );
        """
    )
    if conn.execute("SELECT id FROM stock_paper_account WHERE id = 1").fetchone() is None:
        conn.execute(
            "INSERT INTO stock_paper_account (id, initial_capital, cash, updated_at) VALUES (1, 200.0, 200.0, ?)",
            (int(time.time()),),
        )
    conn.commit()
    return conn


def get_stock_paper_portfolio(quotes: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    conn = _init_stock_paper_db()
    try:
        acct = dict(conn.execute("SELECT * FROM stock_paper_account WHERE id = 1").fetchone())
        rows = [dict(r) for r in conn.execute("SELECT * FROM stock_paper_positions").fetchall()]
    finally:
        conn.close()

    qmap = quotes or {}
    positions = []
    holdings_val = 0.0
    for r in rows:
        tk = r["ticker"]
        q = qmap.get(tk) or _fetch_stock_quote(tk)
        live_px = q["price_usd"] if q else r["avg_price_usd"]
        ratio = live_px / r["avg_price_usd"] if r["avg_price_usd"] > 0 else 1.0
        cur_val = r["cost_eur"] * ratio
        pnl = cur_val - r["cost_eur"]
        holdings_val += cur_val
        positions.append(
            {
                **r,
                "live_price_usd": round(live_px, 2),
                "current_value_eur": round(cur_val, 2),
                "pnl_eur": round(pnl, 2),
                "return_pct": round((ratio - 1.0) * 100.0, 2),
            }
        )

    equity = acct["cash"] + holdings_val
    return {
        "initial_capital": round(acct["initial_capital"], 2),
        "cash": round(acct["cash"], 2),
        "equity": round(equity, 2),
        "net_pnl_eur": round(equity - acct["initial_capital"], 2),
        "return_pct": round((equity / acct["initial_capital"] - 1.0) * 100.0, 2),
        "positions": positions,
    }


def paper_buy_fractional_stock(ticker: str, amount_eur: float, thesis: str = "Catalizador sectorial") -> dict[str, Any]:
    ticker = ticker.upper().strip()
    if amount_eur < 5.0 or amount_eur > 200.0:
        raise ValueError("El importe fraccionado debe estar entre 5€ y 200€.")
    q = _fetch_stock_quote(ticker)
    if not q:
        raise ValueError(f"No se pudo obtener cotización real para {ticker}.")

    fee = amount_eur * 0.001  # 0.10% simulated fractional commission/FX spread
    conn = _init_stock_paper_db()
    try:
        acct = dict(conn.execute("SELECT * FROM stock_paper_account WHERE id = 1").fetchone())
        if acct["cash"] < amount_eur + fee:
            raise ValueError(f"Caja insuficiente ({acct['cash']:.2f} € disponibles).")

        sec_label = "Acciones EEUU"
        for sec in SECTORS.values():
            if any(t["ticker"] == ticker for t in sec["tickers"]):
                sec_label = sec["label"]
                break

        existing = conn.execute("SELECT * FROM stock_paper_positions WHERE ticker = ?", (ticker,)).fetchone()
        new_shares = amount_eur / q["price_usd"]
        now = int(time.time())
        if existing:
            ex = dict(existing)
            total_cost = ex["cost_eur"] + amount_eur
            total_shares = ex["shares"] + new_shares
            avg_px = (ex["avg_price_usd"] * ex["shares"] + q["price_usd"] * new_shares) / total_shares
            conn.execute(
                "UPDATE stock_paper_positions SET shares = ?, avg_price_usd = ?, cost_eur = ?, thesis = ? WHERE ticker = ?",
                (total_shares, avg_px, total_cost, thesis, ticker),
            )
        else:
            conn.execute(
                """
                INSERT INTO stock_paper_positions (ticker, sector, shares, avg_price_usd, cost_eur, thesis, opened_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (ticker, sec_label, new_shares, q["price_usd"], amount_eur, thesis, now),
            )

        conn.execute(
            "UPDATE stock_paper_account SET cash = ?, updated_at = ? WHERE id = 1",
            (acct["cash"] - amount_eur - fee, now),
        )
        conn.commit()
    finally:
        conn.close()
    return get_stock_paper_portfolio({ticker: q})


def paper_sell_fractional_stock(ticker: str) -> dict[str, Any]:
    ticker = ticker.upper().strip()
    q = _fetch_stock_quote(ticker)
    conn = _init_stock_paper_db()
    try:
        pos = conn.execute("SELECT * FROM stock_paper_positions WHERE ticker = ?", (ticker,)).fetchone()
        if not pos:
            raise ValueError(f"No tienes posición abierta en {ticker}.")
        p = dict(pos)
        live_px = q["price_usd"] if q else p["avg_price_usd"]
        gross_eur = p["cost_eur"] * (live_px / p["avg_price_usd"])
        fee = gross_eur * 0.001
        acct = dict(conn.execute("SELECT * FROM stock_paper_account WHERE id = 1").fetchone())
        conn.execute("DELETE FROM stock_paper_positions WHERE ticker = ?", (ticker,))
        conn.execute(
            "UPDATE stock_paper_account SET cash = ?, updated_at = ? WHERE id = 1",
            (acct["cash"] + gross_eur - fee, int(time.time())),
        )
        conn.commit()
    finally:
        conn.close()
    return get_stock_paper_portfolio({ticker: q} if q else None)
