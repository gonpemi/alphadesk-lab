"""CLI runner for real historical bidirectional backtests, 24h session sweep & walk-forward."""

from __future__ import annotations

import argparse
import json

from tabulate import tabulate

from backend.backtester import run_full_backtest_suite
from backend.config import DATA_DIR, DEFAULT_SYMBOLS


def main() -> None:
    parser = argparse.ArgumentParser(description="AlphaDesk Real Bidirectional Backtester & Optimizer")
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS), help="Comma-separated symbols")
    parser.add_argument("--days", type=int, default=365, help="Historical lookback in days")
    parser.add_argument("--capital", type=float, default=200.0, help="Initial capital in EUR")
    args = parser.parse_args()

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    print(f"\n[AlphaDesk] Descargando datos reales ({args.days} dias, 1h) para {', '.join(symbols)}...")
    report = run_full_backtest_suite(symbols=symbols, days=args.days, initial_capital=args.capital)

    out_path = DATA_DIR / "latest_backtest.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    p = report["primary"]
    print(f"\n=== RESULTADO PRINCIPAL ({p['strategy']}) ===")
    print(
        f"Capital: {p['initial_capital']:.2f} EUR -> {p['final_capital']:.2f} EUR "
        f"({p['total_return_pct']:+.2f}% | Buy & Hold medio: {p['buy_and_hold_avg_pct']:+.2f}%)"
    )
    print(
        f"Max Drawdown: -{p['max_drawdown_pct']:.2f}% | Trades: {p['total_trades']} "
        f"(L:{p['long_trades']} / S:{p['short_trades']}) | "
        f"Win Rate: {p['win_rate_pct']:.1f}% | Profit Factor: {p['profit_factor']:.2f} | "
        f"Comisiones: {p['total_fees_eur']:.2f} EUR"
    )

    print("\n=== BARRIDO DE FRANJAS HORARIAS (UTC · LONG + SHORT + ADX) ===")
    rows = [
        [
            r["session"],
            f"{r['final_capital']:.2f} EUR",
            f"{r['total_return_pct']:+.2f}%",
            f"-{r['max_drawdown_pct']:.2f}%",
            f"{r['total_trades']} ({r['long_trades']}L/{r['short_trades']}S)",
            f"{r['win_rate_pct']:.1f}%",
            f"{r['profit_factor']:.2f}",
            f"{r['total_fees_eur']:.2f} EUR",
        ]
        for r in report["session_sweep"]
    ]
    print(
        tabulate(
            rows,
            headers=["Franja UTC", "Capital Final", "Retorno", "Max DD", "Trades (L/S)", "Win%", "PF", "Fees"],
            tablefmt="github",
        )
    )

    wf = report["walk_forward"]
    print("\n=== VALIDACION WALK-FORWARD (Anti-Overfitting) ===")
    print(f"Mejor franja en In-Sample (65%): {wf['selected_in_sample_session']}")
    print(
        f"  In-Sample     : {wf['in_sample']['final_capital']:.2f} EUR ({wf['in_sample']['total_return_pct']:+.2f}% | "
        f"Max DD -{wf['in_sample']['max_drawdown_pct']:.2f}% | PF {wf['in_sample']['profit_factor']:.2f} | "
        f"B&H {wf['in_sample']['buy_and_hold_avg_pct']:+.2f}%)"
    )
    print(
        f"  Out-of-Sample : {wf['out_of_sample']['final_capital']:.2f} EUR ({wf['out_of_sample']['total_return_pct']:+.2f}% | "
        f"Max DD -{wf['out_of_sample']['max_drawdown_pct']:.2f}% | PF {wf['out_of_sample']['profit_factor']:.2f} | "
        f"B&H {wf['out_of_sample']['buy_and_hold_avg_pct']:+.2f}%)"
    )
    print(f"\nReporte guardado en: {out_path}")


if __name__ == "__main__":
    main()
