"""Pure-Python Stdio MCP Server (JSON-RPC 2.0) for Antigravity `trading-lab` plugin."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.backtester import run_full_backtest_suite
from backend.config import DEFAULT_SYMBOLS
from backend.market_data import get_latest_prices
from backend.paper_desk import PaperTradingDesk
from backend.smart_money import get_smart_money_consensus
from backend.stock_catalysts import (
    get_crypto_macro_news,
    get_stock_catalyst_radar,
    paper_buy_fractional_stock,
)

SERVER_INFO = {"name": "trading-lab", "version": "2.0.0"}

TOOLS = [
    {
        "name": "get_paper_desk_status",
        "description": "Estado actual del escritorio de Paper Trading cripto (LONG+SHORT, saldo virtual 200 EUR, posiciones abiertas, circuit breakers y logs de los 7 agentes).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_paper_desk_cycle",
        "description": "Ejecuta un ciclo del pipeline de 7 agentes (Scout, Filter, SmartMoney, NewsSentinel, Analyst, Executor, Risk) en Paper Trading.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_smart_money_consensus",
        "description": "Analiza en tiempo real a los top traders consistentes de Hyperliquid y devuelve su consenso direccional por activo.",
        "inputSchema": {
            "type": "object",
            "properties": {"coins": {"type": "array", "items": {"type": "string"}}},
        },
    },
    {
        "name": "get_crypto_macro_news",
        "description": "Consulta el agente NEWS_SENTINEL (noticias cripto y macro en tiempo real) para detectar alertas de alto riesgo.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_stock_catalyst_radar",
        "description": "Escanea catalizadores de demanda y cadena de suministro en Semiconductores/IA, Baterías/Litio y Energía Data Centers con precios reales y cartera Paper fraccionada.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "paper_buy_fractional_stock",
        "description": "Simula una compra fraccionada en Paper Trading de una acción EEUU (ej. NVDA, TSM, VRT, ALB) con la cuenta virtual de 200 EUR.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "amount_eur": {"type": "number"},
                "thesis": {"type": "string"},
            },
            "required": ["ticker", "amount_eur"],
        },
    },
    {
        "name": "run_backtest_suite",
        "description": "Ejecuta un backtest bidireccional (LONG+SHORT+ADX) sobre datos reales, barrido horario UTC y validación Walk-Forward Out-of-Sample.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "default": 365},
                "initial_capital": {"type": "number", "default": 200.0},
            },
        },
    },
    {
        "name": "get_live_prices",
        "description": "Precios spot en tiempo real para los 8 activos cripto líquidos.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _call_tool(name: str, arguments: dict[str, Any]) -> Any:
    desk = PaperTradingDesk()
    if name == "get_paper_desk_status":
        return desk.get_state()
    if name == "run_paper_desk_cycle":
        return desk.run_cycle()
    if name == "get_smart_money_consensus":
        coins = arguments.get("coins") or ["BTC", "ETH", "SOL"]
        return get_smart_money_consensus(coins)
    if name == "get_crypto_macro_news":
        return get_crypto_macro_news()
    if name == "get_stock_catalyst_radar":
        return get_stock_catalyst_radar()
    if name == "paper_buy_fractional_stock":
        return paper_buy_fractional_stock(
            arguments["ticker"],
            float(arguments["amount_eur"]),
            arguments.get("thesis", "Catalizador sectorial"),
        )
    if name == "run_backtest_suite":
        days = int(arguments.get("days", 365))
        cap = float(arguments.get("initial_capital", 200.0))
        res = run_full_backtest_suite(DEFAULT_SYMBOLS, days=days, initial_capital=cap)
        res["primary"]["equity_curve"] = res["primary"]["equity_curve"][-30:]
        res["primary"]["recent_trades"] = res["primary"]["recent_trades"][-15:]
        return res
    if name == "get_live_prices":
        return get_latest_prices(DEFAULT_SYMBOLS)
    raise ValueError(f"Unknown tool: {name}")


def _send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if method == "initialize":
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": SERVER_INFO,
                    },
                }
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            try:
                result = _call_tool(tool_name, tool_args)
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}]
                        },
                    }
                )
            except Exception as exc:
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "isError": True,
                            "content": [{"type": "text", "text": f"Error executing {tool_name}: {exc}"}],
                        },
                    }
                )
        elif req_id is not None:
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            )


if __name__ == "__main__":
    main()
