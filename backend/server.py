"""FastAPI server exposing AlphaDesk Crypto Paper Desk, Stock Catalyst Radar, News Sentinel & Backtester."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.backtester import run_full_backtest_suite
from backend.config import DATA_DIR, DEFAULT_SYMBOLS, ROOT_DIR
from backend.paper_desk import PaperTradingDesk
from backend.smart_money import get_smart_money_consensus
from backend.stock_catalysts import (
    get_crypto_macro_news,
    get_stock_catalyst_radar,
    paper_buy_fractional_stock,
    paper_sell_fractional_stock,
)

FRONTEND_DIR = ROOT_DIR / "frontend"
BACKTEST_CACHE = DATA_DIR / "latest_backtest.json"

desk = PaperTradingDesk()
_auto_task: asyncio.Task[None] | None = None


async def _background_paper_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(desk.run_cycle)
        except Exception:
            pass
        await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _auto_task
    _auto_task = asyncio.create_task(_background_paper_loop())
    try:
        yield
    finally:
        if _auto_task:
            _auto_task.cancel()


app = FastAPI(title="AlphaDesk Trading Lab v2", version="2.0.0", lifespan=lifespan)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


class BacktestRequest(BaseModel):
    days: int = 365
    initial_capital: float = 200.0
    symbols: list[str] = DEFAULT_SYMBOLS


class ResetRequest(BaseModel):
    initial_capital: float = 200.0


class StockOrderRequest(BaseModel):
    ticker: str
    amount_eur: float = 40.0
    thesis: str = "Catalizador sectorial"


@app.get("/")
def index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/api/state")
def api_state() -> dict[str, Any]:
    return desk.get_state()


@app.post("/api/cycle")
async def api_cycle() -> dict[str, Any]:
    return await asyncio.to_thread(desk.run_cycle)


@app.post("/api/reset")
def api_reset(req: ResetRequest) -> dict[str, Any]:
    if req.initial_capital < 20 or req.initial_capital > 1_000_000:
        raise HTTPException(status_code=400, detail="Capital inicial fuera de rango.")
    return desk.reset_account(req.initial_capital)


@app.get("/api/smart-money")
async def api_smart_money(refresh: bool = False) -> dict[str, Any]:
    coins = ["BTC", "ETH", "SOL", "XRP", "DOGE", "LINK"]
    return await asyncio.to_thread(get_smart_money_consensus, coins, 15, refresh)


@app.get("/api/news")
async def api_news(refresh: bool = False) -> dict[str, Any]:
    return await asyncio.to_thread(get_crypto_macro_news, refresh)


@app.get("/api/stocks")
async def api_stocks(refresh: bool = False) -> dict[str, Any]:
    return await asyncio.to_thread(get_stock_catalyst_radar, refresh)


@app.post("/api/stocks/buy")
async def api_stocks_buy(req: StockOrderRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(paper_buy_fractional_stock, req.ticker, req.amount_eur, req.thesis)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/stocks/sell/{ticker}")
async def api_stocks_sell(ticker: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(paper_sell_fractional_stock, ticker)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/backtest")
def api_get_backtest() -> dict[str, Any]:
    if BACKTEST_CACHE.exists():
        return json.loads(BACKTEST_CACHE.read_text(encoding="utf-8"))
    return {"status": "empty"}


@app.post("/api/backtest")
async def api_run_backtest(req: BacktestRequest) -> dict[str, Any]:
    if req.days < 30 or req.days > 730:
        raise HTTPException(status_code=400, detail="days debe estar entre 30 y 730")
    res = await asyncio.to_thread(
        run_full_backtest_suite,
        req.symbols,
        req.days,
        req.initial_capital,
    )
    BACKTEST_CACHE.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return res
