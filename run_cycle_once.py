"""One-shot Paper Trading cycle runner for GitHub Actions (24/7 without PC).

Runs one 7-agent decision cycle against live public market data,
updates `data/paper_desk.db`, exports `data/live_state.json` (for the web dashboard),
and writes a mobile-friendly `STATUS.md`.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from backend.config import DATA_DIR, ROOT_DIR
from backend.paper_desk import PaperTradingDesk
from backend.smart_money import get_smart_money_consensus
from backend.stock_catalysts import get_crypto_macro_news, get_stock_catalyst_radar, get_stock_paper_portfolio

CHALLENGE_START_ISO = "2026-12-24T18:20:00Z"
CHALLENGE_DAYS = 30


def _fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _challenge_day() -> int:
    start = datetime.fromisoformat(CHALLENGE_START_ISO.replace("Z", "+00:00"))
    now = datetime.now(tz=timezone.utc)
    return max(1, (now - start).days + 1)


def write_status_markdown(state: dict, stock_pf: dict) -> Path:
    acct = state["account"]
    cfg = state["config"]
    day_num = _challenge_day()
    now_str = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    lines = [
        f"# AlphaDesk · Reto 30 Días (Día {day_num}/{CHALLENGE_DAYS})",
        "",
        f"> Última actualización automática: **{now_str}**  ",
        f"> Modo: **Paper Trading (sin dinero real)** · Ventana activa UTC: `{cfg['active_hours_utc']}`",
        "",
        "## Cripto Multi-Agente (Base 200€)",
        "",
        "| Métrica | Valor |",
        "| :--- | :--- |",
        f"| Capital Virtual (Equity) | **{acct['equity']:.2f} €** |",
        f"| Caja Libre | {acct['cash']:.2f} € |",
        f"| PnL Neto | {acct['net_pnl_eur']:+.2f} € ({acct['return_pct']:+.2f}%) |",
        f"| Drawdown Actual | -{acct['drawdown_pct']:.2f}% |",
        f"| Circuit Breaker | {'PAUSADO' if (acct['daily_halted'] or acct['total_halted']) else 'Operativo'} |",
        f"| Ciclos Ejecutados | {acct['cycles_run']} |",
        f"| Trades Cerrados | {acct['closed_trades_count']} (Win Rate {acct['win_rate_pct']:.1f}%) |",
        f"| Comisiones Simuladas | {acct['total_fees']:.2f} € |",
        "",
    ]

    open_pos = state.get("open_positions", [])
    lines.append(f"### Posiciones Cripto Abiertas ({len(open_pos)} / {cfg['max_open_positions']})")
    lines.append("")
    if not open_pos:
        lines.append("_Sin posiciones abiertas en este momento._")
    else:
        lines.append("| Activo | Lado | Entrada | Actual | Stop ATR | PnL |")
        lines.append("| :--- | :--- | ---: | ---: | ---: | ---: |")
        for p in open_pos:
            lines.append(
                f"| {p['symbol']} | {p['side']} | ${p['entry_price']:.2f} | "
                f"${p['live_price']:.2f} | ${p['stop_price']:.2f} | "
                f"{p['unrealized_pnl_eur']:+.2f} € ({p['unrealized_pct']:+.2f}%) |"
            )
    lines.append("")

    lines.append("## Acciones Fraccionadas Paper (Base 200€)")
    lines.append("")
    lines.append(
        f"- **Equity:** {stock_pf['equity']:.2f} € ({stock_pf['net_pnl_eur']:+.2f} € / {stock_pf['return_pct']:+.2f}%)  "
    )
    lines.append(f"- **Caja Libre:** {stock_pf['cash']:.2f} € · **Posiciones:** {len(stock_pf['positions'])}")
    lines.append("")

    lines.append("## Últimas Decisiones de los 7 Agentes")
    lines.append("")
    for log in state.get("agent_logs", [])[:12]:
        lines.append(f"- `[{_fmt_ts(log['ts'])}]` **{log['agent']}** ({log['level']}): {log['message']}")
    lines.append("")

    out_path = ROOT_DIR / "STATUS.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def write_live_state_json(state: dict, stock_pf: dict) -> Path:
    """Export full snapshot so the web dashboard works statically on GitHub Pages."""
    coins = ["BTC", "ETH", "SOL", "XRP", "DOGE", "LINK"]
    smart_money = get_smart_money_consensus(coins, max_traders=15)
    news = get_crypto_macro_news()
    try:
        stocks = get_stock_catalyst_radar()
    except Exception:
        stocks = {"status": "degraded", "sectors": [], "top_opportunities": [], "paper_portfolio": stock_pf}

    bt_path = DATA_DIR / "latest_backtest.json"
    backtest = json.loads(bt_path.read_text(encoding="utf-8")) if bt_path.exists() else {"status": "empty"}

    snapshot = {
        "generated_at": int(datetime.now(tz=timezone.utc).timestamp()),
        "challenge": {
            "start_iso": CHALLENGE_START_ISO,
            "day": _challenge_day(),
            "total_days": CHALLENGE_DAYS,
        },
        "desk": state,
        "smart_money": smart_money,
        "news": news,
        "stocks": stocks,
        "backtest": backtest,
    }
    out_path = DATA_DIR / "live_state.json"
    out_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def export_static_dashboard(json_path: Path) -> Path:
    """Build static GitHub Pages bundle in `docs/` using the exact same fintech UI."""
    docs_dir = ROOT_DIR / "docs"
    docs_data_dir = docs_dir / "data"
    docs_data_dir.mkdir(parents=True, exist_ok=True)
    front_dir = ROOT_DIR / "frontend"

    html = (front_dir / "index.html").read_text(encoding="utf-8")
    html = html.replace('href="/static/styles.css"', 'href="./styles.css"')
    html = html.replace('src="/static/app.js"', 'src="./app.js"')
    (docs_dir / "index.html").write_text(html, encoding="utf-8")
    (docs_dir / "styles.css").write_text((front_dir / "styles.css").read_text(encoding="utf-8"), encoding="utf-8")
    (docs_dir / "app.js").write_text((front_dir / "app.js").read_text(encoding="utf-8"), encoding="utf-8")
    (docs_data_dir / "live_state.json").write_text(json_path.read_text(encoding="utf-8"), encoding="utf-8")
    return docs_dir


def main() -> None:
    desk = PaperTradingDesk()
    state = desk.run_cycle()
    stock_pf = get_stock_paper_portfolio()
    status_path = write_status_markdown(state, stock_pf)
    json_path = write_live_state_json(state, stock_pf)
    docs_dir = export_static_dashboard(json_path)
    a = state["account"]
    print(
        f"[AlphaDesk] Día {_challenge_day()}/{CHALLENGE_DAYS} | Ciclo #{a['cycles_run']} | "
        f"Equity: {a['equity']:.2f} EUR ({a['return_pct']:+.2f}%) | "
        f"Abiertas: {len(state['open_positions'])} | Exports: {status_path.name}, {json_path.name}, {docs_dir.name}/"
    )


if __name__ == "__main__":
    main()
