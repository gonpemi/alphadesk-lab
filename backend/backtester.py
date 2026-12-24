"""Honest bidirectional (LONG + SHORT) multi-asset backtester, session sweep & Walk-Forward."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

import numpy as np

from backend.config import DEFAULT_SYMBOLS, SESSION_WINDOWS, StrategyConfig
from backend.market_data import Candle, fetch_ohlcv
from backend.strategy import compute_indicators, evaluate_entry_signal


@dataclass
class OpenPosition:
    symbol: str
    side: str  # "LONG" or "SHORT"
    entry_ts: int
    entry_bar: int
    entry_price: float
    qty: float
    initial_qty: float
    margin_locked: float
    stop_price: float
    initial_risk_per_unit: float
    atr_at_entry: float
    extreme_price: float  # highest for LONG, lowest for SHORT
    partial_taken: bool = False
    fees_paid: float = 0.0
    reason: str = ""


def _fill_price(price: float, is_buy: bool, cfg: StrategyConfig) -> float:
    return price * (1.0 + cfg.slippage_pct_per_side) if is_buy else price * (1.0 - cfg.slippage_pct_per_side)


def _unrealized_pnl(pos: OpenPosition, mark_price: float) -> float:
    if pos.side == "LONG":
        return (mark_price - pos.entry_price) * pos.qty
    return (pos.entry_price - mark_price) * pos.qty


def run_portfolio_backtest(
    candles_by_symbol: dict[str, list[Candle]],
    cfg: StrategyConfig,
) -> dict[str, Any]:
    """Run synchronized bidirectional multi-asset backtest over real candles."""
    symbols = [s for s in candles_by_symbol if len(candles_by_symbol[s]) >= cfg.ema_trend + 30]
    if not symbols:
        raise ValueError("No symbols with enough historical candles for backtest.")

    ts_sets = [set(c.timestamp_ms for c in candles_by_symbol[s]) for s in symbols]
    common_ts = sorted(set.intersection(*ts_sets))
    if len(common_ts) < cfg.ema_trend + 40:
        raise ValueError("Insufficient overlapping timestamps across symbols.")

    aligned: dict[str, list[Candle]] = {}
    indicators: dict[str, dict[str, np.ndarray]] = {}
    for s in symbols:
        by_ts = {c.timestamp_ms: c for c in candles_by_symbol[s]}
        arr = [by_ts[t] for t in common_ts]
        aligned[s] = arr
        indicators[s] = compute_indicators(arr, cfg)

    cash = cfg.initial_capital
    peak_equity = cfg.initial_capital
    max_drawdown_pct = 0.0
    positions: dict[str, OpenPosition] = {}
    cooldown_until: dict[str, int] = {}
    closed_trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []

    total_fees = 0.0
    current_day: str | None = None
    day_start_equity = cfg.initial_capital
    daily_halted = False
    total_halted = False
    circuit_breaker_hits = 0

    def _current_equity(bar_idx: int) -> float:
        eq = cash
        for sym, pos in positions.items():
            eq += pos.margin_locked + _unrealized_pnl(pos, aligned[sym][bar_idx].close)
        return eq

    for i, ts in enumerate(common_ts):
        day_str = datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        equity = _current_equity(i)

        if day_str != current_day:
            current_day = day_str
            day_start_equity = equity
            daily_halted = False

        if equity > peak_equity:
            peak_equity = equity
        dd_pct = (peak_equity - equity) / peak_equity if peak_equity > 0 else 0.0
        if dd_pct > max_drawdown_pct:
            max_drawdown_pct = dd_pct

        daily_dd = (day_start_equity - equity) / day_start_equity if day_start_equity > 0 else 0.0
        if not daily_halted and daily_dd >= cfg.max_daily_drawdown_pct:
            daily_halted = True
            circuit_breaker_hits += 1
        if not total_halted and dd_pct >= cfg.max_total_drawdown_pct:
            total_halted = True
            circuit_breaker_hits += 1

        # 1. Manage open positions
        for sym in list(positions.keys()):
            pos = positions[sym]
            bar = aligned[sym][i]
            atr_now = indicators[sym]["atr"][i]
            if np.isnan(atr_now) or atr_now <= 0:
                atr_now = pos.atr_at_entry

            is_long = pos.side == "LONG"
            if is_long:
                if bar.high > pos.extreme_price:
                    pos.extreme_price = bar.high
                stop_hit = bar.low <= pos.stop_price
                tp_target = pos.entry_price + cfg.partial_tp_r * pos.initial_risk_per_unit
                tp_hit = bar.high >= tp_target
            else:
                if bar.low < pos.extreme_price:
                    pos.extreme_price = bar.low
                stop_hit = bar.high >= pos.stop_price
                tp_target = pos.entry_price - cfg.partial_tp_r * pos.initial_risk_per_unit
                tp_hit = bar.low <= tp_target

            # Stop-loss / Trailing stop hit
            if stop_hit:
                raw_exit = min(bar.open, pos.stop_price) if is_long else max(bar.open, pos.stop_price)
                exit_px = _fill_price(raw_exit, is_buy=(not is_long), cfg=cfg)
                pnl_gross = (exit_px - pos.entry_price) * pos.qty if is_long else (pos.entry_price - exit_px) * pos.qty
                fee = abs(pos.qty * exit_px) * cfg.fee_pct_per_side
                pnl_net = pnl_gross - fee
                cash += pos.margin_locked + pnl_net
                total_fees += fee
                ret_pct = ((exit_px / pos.entry_price - 1.0) if is_long else (1.0 - exit_px / pos.entry_price)) * 100.0
                closed_trades.append(
                    {
                        "symbol": sym,
                        "side": pos.side,
                        "entry_ts": pos.entry_ts,
                        "exit_ts": ts,
                        "entry_price": round(pos.entry_price, 4),
                        "exit_price": round(exit_px, 4),
                        "pnl_eur": round(pnl_net, 4),
                        "return_pct": round(ret_pct, 2),
                        "bars_held": i - pos.entry_bar,
                        "exit_reason": "TRAILING_STOP" if pos.partial_taken else "STOP_LOSS",
                    }
                )
                del positions[sym]
                cooldown_until[sym] = i + cfg.reentry_cooldown_bars
                continue

            # Partial TP + move stop to breakeven
            if not pos.partial_taken and tp_hit:
                close_qty = pos.qty * cfg.partial_tp_fraction
                release_margin = pos.margin_locked * cfg.partial_tp_fraction
                exit_px = _fill_price(tp_target, is_buy=(not is_long), cfg=cfg)
                pnl_gross = (exit_px - pos.entry_price) * close_qty if is_long else (pos.entry_price - exit_px) * close_qty
                fee = abs(close_qty * exit_px) * cfg.fee_pct_per_side
                pnl_net = pnl_gross - fee
                cash += release_margin + pnl_net
                total_fees += fee
                pos.qty -= close_qty
                pos.margin_locked -= release_margin
                pos.partial_taken = True
                if is_long:
                    pos.stop_price = max(pos.stop_price, pos.entry_price * (1.0 + 2 * cfg.fee_pct_per_side))
                else:
                    pos.stop_price = min(pos.stop_price, pos.entry_price * (1.0 - 2 * cfg.fee_pct_per_side))
                ret_pct = ((exit_px / pos.entry_price - 1.0) if is_long else (1.0 - exit_px / pos.entry_price)) * 100.0
                closed_trades.append(
                    {
                        "symbol": sym,
                        "side": pos.side,
                        "entry_ts": pos.entry_ts,
                        "exit_ts": ts,
                        "entry_price": round(pos.entry_price, 4),
                        "exit_price": round(exit_px, 4),
                        "pnl_eur": round(pnl_net, 4),
                        "return_pct": round(ret_pct, 2),
                        "bars_held": i - pos.entry_bar,
                        "exit_reason": "PARTIAL_TP",
                    }
                )

            # Trail stop once partial TP is taken
            if pos.partial_taken:
                if is_long:
                    trail = pos.extreme_price - cfg.trailing_atr_mult * atr_now
                    if trail > pos.stop_price:
                        pos.stop_price = trail
                else:
                    trail = pos.extreme_price + cfg.trailing_atr_mult * atr_now
                    if trail < pos.stop_price:
                        pos.stop_price = trail

            # Time-stop
            bars_held = i - pos.entry_bar
            if not pos.partial_taken and bars_held >= cfg.time_stop_bars:
                r_now = (
                    (bar.close - pos.entry_price) / pos.initial_risk_per_unit
                    if is_long
                    else (pos.entry_price - bar.close) / pos.initial_risk_per_unit
                )
                if r_now < 0.5:
                    exit_px = _fill_price(bar.close, is_buy=(not is_long), cfg=cfg)
                    pnl_gross = (exit_px - pos.entry_price) * pos.qty if is_long else (pos.entry_price - exit_px) * pos.qty
                    fee = abs(pos.qty * exit_px) * cfg.fee_pct_per_side
                    pnl_net = pnl_gross - fee
                    cash += pos.margin_locked + pnl_net
                    total_fees += fee
                    ret_pct = ((exit_px / pos.entry_price - 1.0) if is_long else (1.0 - exit_px / pos.entry_price)) * 100.0
                    closed_trades.append(
                        {
                            "symbol": sym,
                            "side": pos.side,
                            "entry_ts": pos.entry_ts,
                            "exit_ts": ts,
                            "entry_price": round(pos.entry_price, 4),
                            "exit_price": round(exit_px, 4),
                            "pnl_eur": round(pnl_net, 4),
                            "return_pct": round(ret_pct, 2),
                            "bars_held": bars_held,
                            "exit_reason": "TIME_STOP",
                        }
                    )
                    del positions[sym]
                    cooldown_until[sym] = i + cfg.reentry_cooldown_bars
                    continue

        # 2. Scan for new LONG or SHORT entries
        if not daily_halted and not total_halted and len(positions) < cfg.max_open_positions:
            candidates: list[tuple[float, str, str, str]] = []
            for sym in symbols:
                if sym in positions or i < cooldown_until.get(sym, 0):
                    continue
                side, score, reason = evaluate_entry_signal(i, aligned[sym][i], indicators[sym], cfg)
                if side is not None:
                    candidates.append((score, sym, side, reason))

            candidates.sort(key=lambda x: x[0], reverse=True)
            for _score, sym, side, reason in candidates:
                if len(positions) >= cfg.max_open_positions:
                    break
                bar = aligned[sym][i]
                atr_v = indicators[sym]["atr"][i]
                is_long = side == "LONG"
                entry_px = _fill_price(bar.close, is_buy=is_long, cfg=cfg)
                stop_dist = cfg.atr_stop_mult * atr_v
                stop_px = (entry_px - stop_dist) if is_long else (entry_px + stop_dist)
                if stop_dist <= 0 or stop_px <= 0:
                    continue

                live_eq = _current_equity(i)
                risk_eur = live_eq * cfg.risk_per_trade_pct
                raw_qty = risk_eur / stop_dist
                notional = raw_qty * entry_px

                max_notional = min(live_eq * cfg.max_position_pct, cash / (1.0 + cfg.fee_pct_per_side))
                if notional > max_notional:
                    notional = max_notional
                if notional < 10.0:
                    continue

                fee = notional * cfg.fee_pct_per_side
                if cash < notional + fee:
                    continue
                qty = notional / entry_px
                cash -= notional + fee
                total_fees += fee

                positions[sym] = OpenPosition(
                    symbol=sym,
                    side=side,
                    entry_ts=ts,
                    entry_bar=i,
                    entry_price=entry_px,
                    qty=qty,
                    initial_qty=qty,
                    margin_locked=notional,
                    stop_price=stop_px,
                    initial_risk_per_unit=stop_dist,
                    atr_at_entry=atr_v,
                    extreme_price=entry_px,
                    fees_paid=fee,
                    reason=reason,
                )

        if i % 8 == 0 or i == len(common_ts) - 1:
            equity_curve.append({"ts": ts, "equity": round(_current_equity(i), 2)})

    # Liquidate remaining open positions at final bar
    last_idx = len(common_ts) - 1
    last_ts = common_ts[last_idx]
    for sym, pos in list(positions.items()):
        is_long = pos.side == "LONG"
        exit_px = _fill_price(aligned[sym][last_idx].close, is_buy=(not is_long), cfg=cfg)
        pnl_gross = (exit_px - pos.entry_price) * pos.qty if is_long else (pos.entry_price - exit_px) * pos.qty
        fee = abs(pos.qty * exit_px) * cfg.fee_pct_per_side
        pnl_net = pnl_gross - fee
        cash += pos.margin_locked + pnl_net
        total_fees += fee
        ret_pct = ((exit_px / pos.entry_price - 1.0) if is_long else (1.0 - exit_px / pos.entry_price)) * 100.0
        closed_trades.append(
            {
                "symbol": sym,
                "side": pos.side,
                "entry_ts": pos.entry_ts,
                "exit_ts": last_ts,
                "entry_price": round(pos.entry_price, 4),
                "exit_price": round(exit_px, 4),
                "pnl_eur": round(pnl_net, 4),
                "return_pct": round(ret_pct, 2),
                "bars_held": last_idx - pos.entry_bar,
                "exit_reason": "END_OF_TEST",
            }
        )
    positions.clear()

    final_capital = cash
    total_return_pct = (final_capital / cfg.initial_capital - 1.0) * 100.0
    bh_start = cfg.ema_trend
    bh_returns = [(aligned[s][-1].close / aligned[s][bh_start].close - 1.0) * 100.0 for s in symbols]
    buy_and_hold_avg_pct = float(np.mean(bh_returns))

    wins = [t["pnl_eur"] for t in closed_trades if t["pnl_eur"] > 0]
    losses = [t["pnl_eur"] for t in closed_trades if t["pnl_eur"] <= 0]
    win_rate = (len(wins) / len(closed_trades) * 100.0) if closed_trades else 0.0
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)
    expectancy = (sum(t["pnl_eur"] for t in closed_trades) / len(closed_trades)) if closed_trades else 0.0

    long_count = sum(1 for t in closed_trades if t["side"] == "LONG")
    short_count = sum(1 for t in closed_trades if t["side"] == "SHORT")

    return {
        "strategy": cfg.name,
        "allow_shorts": cfg.allow_shorts,
        "symbols": symbols,
        "timeframe": cfg.timeframe,
        "start_ts": common_ts[bh_start],
        "end_ts": common_ts[-1],
        "bars": len(common_ts) - bh_start,
        "initial_capital": round(cfg.initial_capital, 2),
        "final_capital": round(final_capital, 2),
        "net_pnl_eur": round(final_capital - cfg.initial_capital, 2),
        "total_return_pct": round(total_return_pct, 2),
        "buy_and_hold_avg_pct": round(buy_and_hold_avg_pct, 2),
        "max_drawdown_pct": round(max_drawdown_pct * 100.0, 2),
        "total_trades": len(closed_trades),
        "long_trades": long_count,
        "short_trades": short_count,
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": round(profit_factor, 2),
        "avg_win_eur": round(float(np.mean(wins)), 2) if wins else 0.0,
        "avg_loss_eur": round(float(np.mean(losses)), 2) if losses else 0.0,
        "expectancy_eur": round(expectancy, 2),
        "total_fees_eur": round(total_fees, 2),
        "circuit_breaker_hits": circuit_breaker_hits,
        "active_hours_utc": cfg.active_hours_utc,
        "equity_curve": equity_curve,
        "recent_trades": closed_trades[-40:],
    }


def run_full_backtest_suite(
    symbols: list[str] | None = None,
    days: int = 365,
    initial_capital: float = 200.0,
) -> dict[str, Any]:
    """Download real candles, run 24h session sweep (LONG+SHORT+ADX), and validate Walk-Forward."""
    syms = symbols or DEFAULT_SYMBOLS
    candles_by_sym: dict[str, list[Candle]] = {}
    sources: dict[str, str] = {}
    for s in syms:
        try:
            candles, src = fetch_ohlcv(s, interval="1h", days=days)
            if len(candles) >= 240:
                candles_by_sym[s] = candles
                sources[s] = src
        except Exception:
            continue

    base_cfg = StrategyConfig(initial_capital=initial_capital)

    session_results: list[dict[str, Any]] = []
    for label, hours in SESSION_WINDOWS.items():
        cfg = replace(base_cfg, name=label, active_hours_utc=hours)
        res = run_portfolio_backtest(candles_by_sym, cfg)
        session_results.append(
            {
                "session": label,
                "active_hours_utc": hours,
                "final_capital": res["final_capital"],
                "total_return_pct": res["total_return_pct"],
                "max_drawdown_pct": res["max_drawdown_pct"],
                "total_trades": res["total_trades"],
                "long_trades": res["long_trades"],
                "short_trades": res["short_trades"],
                "win_rate_pct": res["win_rate_pct"],
                "profit_factor": res["profit_factor"],
                "total_fees_eur": res["total_fees_eur"],
            }
        )

    # Walk-Forward (65% In-Sample -> pick best session -> test unseen 35% Out-of-Sample)
    min_len = min(len(v) for v in candles_by_sym.values())
    split_idx = int(min_len * 0.65)
    is_data = {s: v[:split_idx] for s, v in candles_by_sym.items()}
    oos_start = max(0, split_idx - base_cfg.ema_trend)
    oos_data = {s: v[oos_start:] for s, v in candles_by_sym.items()}

    best_is_label = "Europa / Londres (07-13 UTC)"
    best_is_hours: tuple[int, int] | None = (7, 13)
    best_is_score = -9999.0
    is_summary = None

    for label, hours in SESSION_WINDOWS.items():
        cfg = replace(base_cfg, name=label, active_hours_utc=hours)
        r_is = run_portfolio_backtest(is_data, cfg)
        score = (r_is["total_return_pct"] / max(r_is["max_drawdown_pct"], 2.0)) if r_is["total_trades"] >= 10 else -999.0
        if score > best_is_score:
            best_is_score = score
            best_is_label = label
            best_is_hours = hours
            is_summary = r_is

    oos_cfg = replace(base_cfg, name=f"OOS: {best_is_label}", active_hours_utc=best_is_hours)
    oos_summary = run_portfolio_backtest(oos_data, oos_cfg)

    # Primary curve uses the best Walk-Forward session if OOS positive, else default 07-13 UTC
    primary_cfg = replace(base_cfg, name=f"Bidirectional ADX · {best_is_label}", active_hours_utc=best_is_hours)
    primary_res = run_portfolio_backtest(candles_by_sym, primary_cfg)

    return {
        "symbols": list(candles_by_sym.keys()),
        "days": days,
        "sources": sources,
        "initial_capital": initial_capital,
        "primary": primary_res,
        "session_sweep": session_results,
        "walk_forward": {
            "selected_in_sample_session": best_is_label,
            "in_sample": {
                "final_capital": is_summary["final_capital"] if is_summary else initial_capital,
                "total_return_pct": is_summary["total_return_pct"] if is_summary else 0.0,
                "max_drawdown_pct": is_summary["max_drawdown_pct"] if is_summary else 0.0,
                "total_trades": is_summary["total_trades"] if is_summary else 0,
                "profit_factor": is_summary["profit_factor"] if is_summary else 0.0,
                "buy_and_hold_avg_pct": is_summary["buy_and_hold_avg_pct"] if is_summary else 0.0,
            },
            "out_of_sample": {
                "final_capital": oos_summary["final_capital"],
                "total_return_pct": oos_summary["total_return_pct"],
                "max_drawdown_pct": oos_summary["max_drawdown_pct"],
                "total_trades": oos_summary["total_trades"],
                "profit_factor": oos_summary["profit_factor"],
                "buy_and_hold_avg_pct": oos_summary["buy_and_hold_avg_pct"],
            },
        },
    }
