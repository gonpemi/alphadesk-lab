"""Multi-Agent Paper Trading Desk (7-Agent Pipeline, Bidirectional LONG+SHORT, 200 EUR virtual).

Agents:
1. SCOUT         - Fetches real-time prices & latest 1h candles for 8 liquid majors.
2. FILTER        - Applies session window, EMA trend, ADX, Donchian breakout & volume filters.
3. SMART_MONEY   - Queries Hyperliquid top consistent traders consensus (confirm / veto).
4. NEWS_SENTINEL - Monitors live crypto/macro RSS headlines for panic / high-risk events.
5. ANALYST       - Scores & ranks passing LONG/SHORT candidates by multi-factor confluence.
6. EXECUTOR      - Sizes paper entries at 2% risk, max 3 open positions, fees + slippage.
7. RISK/LOGGER   - Enforces ATR stop-loss, partial TP (+2R), breakeven, trailing, time-stop,
                   daily/total circuit breakers, and persists all audit logs to SQLite.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

from backend.config import DEFAULT_SYMBOLS, PAPER_DB_PATH, StrategyConfig
from backend.market_data import fetch_ohlcv, get_latest_prices
from backend.smart_money import get_smart_money_consensus
from backend.stock_catalysts import get_crypto_macro_news
from backend.strategy import compute_indicators, evaluate_entry_signal


class PaperTradingDesk:
    def __init__(self, cfg: StrategyConfig | None = None, symbols: list[str] | None = None):
        self.cfg = cfg or StrategyConfig()
        self.symbols = symbols or list(DEFAULT_SYMBOLS)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(PAPER_DB_PATH)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS account_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initial_capital REAL NOT NULL,
                    cash REAL NOT NULL,
                    peak_equity REAL NOT NULL,
                    day_key TEXT NOT NULL,
                    day_start_equity REAL NOT NULL,
                    daily_halted INTEGER NOT NULL DEFAULT 0,
                    total_halted INTEGER NOT NULL DEFAULT 0,
                    total_fees REAL NOT NULL DEFAULT 0.0,
                    cycles_run INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS open_positions (
                    symbol TEXT PRIMARY KEY,
                    side TEXT NOT NULL DEFAULT 'LONG',
                    entry_ts INTEGER NOT NULL,
                    entry_price REAL NOT NULL,
                    qty REAL NOT NULL,
                    margin_locked REAL NOT NULL DEFAULT 0.0,
                    stop_price REAL NOT NULL,
                    initial_risk REAL NOT NULL,
                    atr_at_entry REAL NOT NULL,
                    highest_price REAL NOT NULL,
                    partial_taken INTEGER NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trade_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL DEFAULT 'LONG',
                    entry_ts INTEGER NOT NULL,
                    exit_ts INTEGER NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL NOT NULL,
                    pnl_eur REAL NOT NULL,
                    return_pct REAL NOT NULL,
                    exit_reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    agent TEXT NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS equity_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    equity REAL NOT NULL
                );
                """
            )
            # Lightweight schema migration for existing v1 databases
            pos_cols = {r["name"] for r in conn.execute("PRAGMA table_info(open_positions)").fetchall()}
            if "side" not in pos_cols:
                conn.execute("ALTER TABLE open_positions ADD COLUMN side TEXT NOT NULL DEFAULT 'LONG'")
            if "margin_locked" not in pos_cols:
                conn.execute("ALTER TABLE open_positions ADD COLUMN margin_locked REAL NOT NULL DEFAULT 0.0")
            tr_cols = {r["name"] for r in conn.execute("PRAGMA table_info(trade_history)").fetchall()}
            if "side" not in tr_cols:
                conn.execute("ALTER TABLE trade_history ADD COLUMN side TEXT NOT NULL DEFAULT 'LONG'")

            if conn.execute("SELECT id FROM account_state WHERE id = 1").fetchone() is None:
                now = int(time.time())
                day_key = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
                conn.execute(
                    """
                    INSERT INTO account_state
                    (id, initial_capital, cash, peak_equity, day_key, day_start_equity, updated_at)
                    VALUES (1, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        self.cfg.initial_capital,
                        self.cfg.initial_capital,
                        self.cfg.initial_capital,
                        day_key,
                        self.cfg.initial_capital,
                        now,
                    ),
                )
                conn.execute(
                    "INSERT INTO equity_history (ts, equity) VALUES (?, ?)",
                    (now * 1000, self.cfg.initial_capital),
                )
                self._log(
                    conn,
                    "LOGGER",
                    "INFO",
                    f"Escritorio Paper Trading v2 (LONG+SHORT+ADX+News) iniciado con {self.cfg.initial_capital:.2f} EUR virtuales.",
                )

    def _log(self, conn: sqlite3.Connection, agent: str, level: str, message: str) -> None:
        conn.execute(
            "INSERT INTO agent_logs (ts, agent, level, message) VALUES (?, ?, ?, ?)",
            (int(time.time()), agent, level, message),
        )

    def reset_account(self, initial_capital: float | None = None) -> dict[str, Any]:
        cap = initial_capital or self.cfg.initial_capital
        now = int(time.time())
        day_key = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
        with self._conn() as conn:
            conn.execute("DELETE FROM open_positions")
            conn.execute("DELETE FROM trade_history")
            conn.execute("DELETE FROM agent_logs")
            conn.execute("DELETE FROM equity_history")
            conn.execute(
                """
                UPDATE account_state
                SET initial_capital = ?, cash = ?, peak_equity = ?, day_key = ?,
                    day_start_equity = ?, daily_halted = 0, total_halted = 0,
                    total_fees = 0.0, cycles_run = 0, updated_at = ?
                WHERE id = 1
                """,
                (cap, cap, cap, day_key, cap, now),
            )
            conn.execute("INSERT INTO equity_history (ts, equity) VALUES (?, ?)", (now * 1000, cap))
            self._log(conn, "LOGGER", "INFO", f"Cuenta Paper Trading reiniciada a {cap:.2f} EUR.")
        return self.get_state()

    def _pos_equity(self, p: dict[str, Any], live_px: float) -> float:
        margin = p["margin_locked"] if p["margin_locked"] > 0 else p["qty"] * p["entry_price"]
        pnl = (live_px - p["entry_price"]) * p["qty"] if p["side"] == "LONG" else (p["entry_price"] - live_px) * p["qty"]
        return margin + pnl

    def run_cycle(self) -> dict[str, Any]:
        """Run one complete 7-agent decision cycle on live market data."""
        now = int(time.time())
        day_key = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")

        prices = get_latest_prices(self.symbols)
        candles_map = {}
        for sym in self.symbols:
            try:
                candles, _src = fetch_ohlcv(sym, interval="1h", days=14, force_refresh=True)
                candles_map[sym] = candles
            except Exception:
                continue

        coins = [s.replace("USDT", "").replace("USD", "") for s in self.symbols]
        smart_money = get_smart_money_consensus(coins, max_traders=15)
        news_sentinel = get_crypto_macro_news()

        with self._conn() as conn:
            acct = dict(conn.execute("SELECT * FROM account_state WHERE id = 1").fetchone())
            open_pos = [dict(r) for r in conn.execute("SELECT * FROM open_positions").fetchall()]

            self._log(
                conn,
                "SCOUT",
                "INFO",
                f"Escaneados {len(prices)} activos líquidos ({', '.join(s.replace('USDT','') for s in self.symbols)}).",
            )
            self._log(
                conn,
                "NEWS_SENTINEL",
                "WARN" if news_sentinel["veto_longs"] else "INFO",
                f"Alerta macro/cripto: {news_sentinel['alert_level']} (sentimiento {news_sentinel['sentiment_score']:+.2f}, {len(news_sentinel['headlines'])} titulares).",
            )

            equity = acct["cash"] + sum(
                self._pos_equity(p, prices.get(p["symbol"], {}).get("price", p["entry_price"])) for p in open_pos
            )

            if acct["day_key"] != day_key:
                acct["day_key"] = day_key
                acct["day_start_equity"] = equity
                acct["daily_halted"] = 0

            if equity > acct["peak_equity"]:
                acct["peak_equity"] = equity

            dd_total = (acct["peak_equity"] - equity) / acct["peak_equity"] if acct["peak_equity"] > 0 else 0.0
            dd_daily = (acct["day_start_equity"] - equity) / acct["day_start_equity"] if acct["day_start_equity"] > 0 else 0.0

            if not acct["daily_halted"] and dd_daily >= self.cfg.max_daily_drawdown_pct:
                acct["daily_halted"] = 1
                self._log(conn, "RISK", "WARN", f"CIRCUIT BREAKER DIARIO activado (-{dd_daily*100:.2f}%).")
            if not acct["total_halted"] and dd_total >= self.cfg.max_total_drawdown_pct:
                acct["total_halted"] = 1
                self._log(conn, "RISK", "WARN", f"CIRCUIT BREAKER TOTAL activado (-{dd_total*100:.2f}%).")

            # Manage open positions (LONG or SHORT)
            for p in list(open_pos):
                sym = p["symbol"]
                is_long = p["side"] == "LONG"
                live_px = prices.get(sym, {}).get("price")
                if not live_px:
                    continue
                margin = p["margin_locked"] if p["margin_locked"] > 0 else p["qty"] * p["entry_price"]
                extreme = max(p["highest_price"], live_px) if is_long else min(p["highest_price"], live_px)
                stop_px = p["stop_price"]
                partial_taken = bool(p["partial_taken"])
                hours_held = (now - p["entry_ts"]) / 3600.0

                stop_hit = (live_px <= stop_px) if is_long else (live_px >= stop_px)
                if stop_hit:
                    exit_px = live_px * (1.0 - self.cfg.slippage_pct_per_side) if is_long else live_px * (1.0 + self.cfg.slippage_pct_per_side)
                    pnl_gross = (exit_px - p["entry_price"]) * p["qty"] if is_long else (p["entry_price"] - exit_px) * p["qty"]
                    fee = abs(p["qty"] * exit_px) * self.cfg.fee_pct_per_side
                    pnl = pnl_gross - fee
                    acct["cash"] += margin + pnl
                    acct["total_fees"] += fee
                    ret = ((exit_px / p["entry_price"] - 1.0) if is_long else (1.0 - exit_px / p["entry_price"])) * 100.0
                    reason = "TRAILING_STOP" if partial_taken else "STOP_LOSS"
                    conn.execute(
                        """
                        INSERT INTO trade_history
                        (symbol, side, entry_ts, exit_ts, entry_price, exit_price, pnl_eur, return_pct, exit_reason)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (sym, p["side"], p["entry_ts"], now, p["entry_price"], exit_px, round(pnl, 4), round(ret, 2), reason),
                    )
                    conn.execute("DELETE FROM open_positions WHERE symbol = ?", (sym,))
                    self._log(conn, "RISK", "ACTION", f"Cerrado {p['side']} {sym} ({reason}) @ {exit_px:.2f} | PnL {pnl:+.2f} EUR.")
                    open_pos = [x for x in open_pos if x["symbol"] != sym]
                    continue

                tp_px = (
                    p["entry_price"] + self.cfg.partial_tp_r * p["initial_risk"]
                    if is_long
                    else p["entry_price"] - self.cfg.partial_tp_r * p["initial_risk"]
                )
                tp_hit = (live_px >= tp_px) if is_long else (live_px <= tp_px)
                if not partial_taken and tp_hit:
                    close_qty = p["qty"] * self.cfg.partial_tp_fraction
                    rel_margin = margin * self.cfg.partial_tp_fraction
                    exit_px = live_px * (1.0 - self.cfg.slippage_pct_per_side) if is_long else live_px * (1.0 + self.cfg.slippage_pct_per_side)
                    pnl_gross = (exit_px - p["entry_price"]) * close_qty if is_long else (p["entry_price"] - exit_px) * close_qty
                    fee = abs(close_qty * exit_px) * self.cfg.fee_pct_per_side
                    pnl = pnl_gross - fee
                    acct["cash"] += rel_margin + pnl
                    acct["total_fees"] += fee
                    ret = ((exit_px / p["entry_price"] - 1.0) if is_long else (1.0 - exit_px / p["entry_price"])) * 100.0
                    new_stop = (
                        max(stop_px, p["entry_price"] * (1.0 + 2 * self.cfg.fee_pct_per_side))
                        if is_long
                        else min(stop_px, p["entry_price"] * (1.0 - 2 * self.cfg.fee_pct_per_side))
                    )
                    conn.execute(
                        "UPDATE open_positions SET qty = ?, margin_locked = ?, stop_price = ?, highest_price = ?, partial_taken = 1 WHERE symbol = ?",
                        (p["qty"] - close_qty, margin - rel_margin, new_stop, extreme, sym),
                    )
                    conn.execute(
                        """
                        INSERT INTO trade_history
                        (symbol, side, entry_ts, exit_ts, entry_price, exit_price, pnl_eur, return_pct, exit_reason)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (sym, p["side"], p["entry_ts"], now, p["entry_price"], exit_px, round(pnl, 4), round(ret, 2), "PARTIAL_TP"),
                    )
                    self._log(conn, "RISK", "ACTION", f"Toma parcial 50% en {p['side']} {sym} (+{pnl:.2f} EUR). Stop a breakeven.")
                    continue

                if partial_taken:
                    trail = (
                        extreme - self.cfg.trailing_atr_mult * p["atr_at_entry"]
                        if is_long
                        else extreme + self.cfg.trailing_atr_mult * p["atr_at_entry"]
                    )
                    if (is_long and trail > stop_px) or ((not is_long) and trail < stop_px):
                        stop_px = trail

                r_now = (
                    (live_px - p["entry_price"]) / p["initial_risk"]
                    if is_long
                    else (p["entry_price"] - live_px) / p["initial_risk"]
                )
                if not partial_taken and hours_held >= self.cfg.time_stop_bars and r_now < 0.5:
                    exit_px = live_px * (1.0 - self.cfg.slippage_pct_per_side) if is_long else live_px * (1.0 + self.cfg.slippage_pct_per_side)
                    pnl_gross = (exit_px - p["entry_price"]) * p["qty"] if is_long else (p["entry_price"] - exit_px) * p["qty"]
                    fee = abs(p["qty"] * exit_px) * self.cfg.fee_pct_per_side
                    pnl = pnl_gross - fee
                    acct["cash"] += margin + pnl
                    acct["total_fees"] += fee
                    ret = ((exit_px / p["entry_price"] - 1.0) if is_long else (1.0 - exit_px / p["entry_price"])) * 100.0
                    conn.execute(
                        """
                        INSERT INTO trade_history
                        (symbol, side, entry_ts, exit_ts, entry_price, exit_price, pnl_eur, return_pct, exit_reason)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (sym, p["side"], p["entry_ts"], now, p["entry_price"], exit_px, round(pnl, 4), round(ret, 2), "TIME_STOP"),
                    )
                    conn.execute("DELETE FROM open_positions WHERE symbol = ?", (sym,))
                    self._log(conn, "RISK", "INFO", f"TIME-STOP en {p['side']} {sym} tras {hours_held:.1f}h (PnL {pnl:+.2f} EUR).")
                    open_pos = [x for x in open_pos if x["symbol"] != sym]
                    continue

                conn.execute(
                    "UPDATE open_positions SET highest_price = ?, stop_price = ? WHERE symbol = ?",
                    (extreme, stop_px, sym),
                )

            # Evaluate new LONG / SHORT candidates
            open_syms = {p["symbol"] for p in open_pos}
            candidates: list[dict[str, Any]] = []

            for sym in self.symbols:
                if sym in open_syms:
                    continue
                candles = candles_map.get(sym, [])
                if len(candles) < self.cfg.ema_trend + 5:
                    continue
                ind = compute_indicators(candles, self.cfg)
                now_ms = int(time.time() * 1000)
                idx = len(candles) - 1
                # Always evaluate the last COMPLETED 1h candle so volume matches the 20-bar MA
                # and live execution matches the backtester 1:1 (no partial-hour volume distortion).
                if idx >= 1 and (candles[idx].timestamp_ms + 3_600_000) > now_ms:
                    idx -= 1
                side, tech_score, reason = evaluate_entry_signal(idx, candles[idx], ind, self.cfg)

                if side is None:
                    self._log(conn, "FILTER", "REJECT", f"{sym} descartado: {reason}")
                    continue

                if self.cfg.use_news_sentinel and side == "LONG" and news_sentinel["veto_longs"]:
                    self._log(conn, "NEWS_SENTINEL", "VETO", f"LONG {sym} vetado por alerta de noticias de alto riesgo.")
                    continue

                coin = sym.replace("USDT", "").replace("USD", "")
                sm_info = smart_money.get("assets", {}).get(coin, {})
                sm_score = float(sm_info.get("consensus_score", 0.0))
                sm_bias = sm_info.get("bias", "NEUTRAL")

                if self.cfg.use_smart_money_filter:
                    if side == "LONG" and sm_score <= -self.cfg.smart_money_veto_threshold:
                        self._log(conn, "SMART_MONEY", "VETO", f"LONG {sym} vetado: Hyperliquid BEARISH ({sm_score:+.2f}).")
                        continue
                    if side == "SHORT" and sm_score >= self.cfg.smart_money_veto_threshold:
                        self._log(conn, "SMART_MONEY", "VETO", f"SHORT {sym} vetado: Hyperliquid BULLISH ({sm_score:+.2f}).")
                        continue

                sm_align = sm_score if side == "LONG" else -sm_score
                total_score = round(tech_score + sm_align * 20.0, 2)
                candidates.append(
                    {
                        "symbol": sym,
                        "side": side,
                        "score": total_score,
                        "atr": float(ind["atr"][idx]),
                        "price": prices.get(sym, {}).get("price", candles[idx].close),
                        "reason": f"{reason} | SmartMoney: {sm_bias} ({sm_score:+.2f})",
                    }
                )

            if candidates:
                candidates.sort(key=lambda x: x["score"], reverse=True)
                top = candidates[0]
                self._log(
                    conn,
                    "ANALYST",
                    "INFO",
                    f"{len(candidates)} candidato(s) aprobado(s). Top: {top['side']} {top['symbol']} (score {top['score']}).",
                )
            else:
                self._log(conn, "ANALYST", "INFO", "Sin señales con confluencia completa (técnica + ADX + horario + SmartMoney).")

            if not acct["daily_halted"] and not acct["total_halted"]:
                for cand in candidates:
                    if len(open_syms) >= self.cfg.max_open_positions:
                        break
                    sym = cand["symbol"]
                    is_long = cand["side"] == "LONG"
                    entry_px = (
                        cand["price"] * (1.0 + self.cfg.slippage_pct_per_side)
                        if is_long
                        else cand["price"] * (1.0 - self.cfg.slippage_pct_per_side)
                    )
                    stop_dist = self.cfg.atr_stop_mult * cand["atr"]
                    stop_px = (entry_px - stop_dist) if is_long else (entry_px + stop_dist)
                    if stop_dist <= 0 or stop_px <= 0:
                        continue
                    risk_eur = equity * self.cfg.risk_per_trade_pct
                    notional = (risk_eur / stop_dist) * entry_px
                    max_notional = min(equity * self.cfg.max_position_pct, acct["cash"] / (1.0 + self.cfg.fee_pct_per_side))
                    notional = min(notional, max_notional)
                    if notional < 10.0:
                        continue
                    fee = notional * self.cfg.fee_pct_per_side
                    if acct["cash"] < notional + fee:
                        continue
                    qty = notional / entry_px
                    acct["cash"] -= notional + fee
                    acct["total_fees"] += fee
                    conn.execute(
                        """
                        INSERT INTO open_positions
                        (symbol, side, entry_ts, entry_price, qty, margin_locked, stop_price, initial_risk, atr_at_entry, highest_price, partial_taken, reason)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                        """,
                        (sym, cand["side"], now, entry_px, qty, notional, stop_px, stop_dist, cand["atr"], entry_px, cand["reason"]),
                    )
                    open_syms.add(sym)
                    self._log(
                        conn,
                        "EXECUTOR",
                        "ACTION",
                        f"PAPER {cand['side']} {sym} @ {entry_px:.2f} | Tamaño {notional:.2f} EUR | Stop {stop_px:.2f} (riesgo ~{risk_eur:.2f} EUR).",
                    )

            acct["cycles_run"] += 1
            acct["updated_at"] = now
            new_open = [dict(r) for r in conn.execute("SELECT * FROM open_positions").fetchall()]
            final_eq = acct["cash"] + sum(
                self._pos_equity(p, prices.get(p["symbol"], {}).get("price", p["entry_price"])) for p in new_open
            )
            conn.execute(
                """
                UPDATE account_state
                SET cash = ?, peak_equity = ?, day_key = ?, day_start_equity = ?,
                    daily_halted = ?, total_halted = ?, total_fees = ?, cycles_run = ?, updated_at = ?
                WHERE id = 1
                """,
                (
                    acct["cash"],
                    max(acct["peak_equity"], final_eq),
                    acct["day_key"],
                    acct["day_start_equity"],
                    acct["daily_halted"],
                    acct["total_halted"],
                    acct["total_fees"],
                    acct["cycles_run"],
                    acct["updated_at"],
                ),
            )
            conn.execute("INSERT INTO equity_history (ts, equity) VALUES (?, ?)", (now * 1000, round(final_eq, 2)))

        return self.get_state()

    def get_state(self) -> dict[str, Any]:
        prices = get_latest_prices(self.symbols)
        with self._conn() as conn:
            acct = dict(conn.execute("SELECT * FROM account_state WHERE id = 1").fetchone())
            open_pos = [dict(r) for r in conn.execute("SELECT * FROM open_positions").fetchall()]
            trades = [
                dict(r)
                for r in conn.execute("SELECT * FROM trade_history ORDER BY id DESC LIMIT 50").fetchall()
            ]
            logs = [
                dict(r)
                for r in conn.execute("SELECT * FROM agent_logs ORDER BY id DESC LIMIT 60").fetchall()
            ]
            eq_rows = [
                dict(r)
                for r in conn.execute("SELECT ts, equity FROM equity_history ORDER BY id ASC LIMIT 500").fetchall()
            ]

        enriched_pos = []
        open_eq = 0.0
        for p in open_pos:
            live_px = prices.get(p["symbol"], {}).get("price", p["entry_price"])
            margin = p["margin_locked"] if p["margin_locked"] > 0 else p["qty"] * p["entry_price"]
            is_long = p["side"] == "LONG"
            upnl = (live_px - p["entry_price"]) * p["qty"] if is_long else (p["entry_price"] - live_px) * p["qty"]
            ret = ((live_px / p["entry_price"] - 1.0) if is_long else (1.0 - live_px / p["entry_price"])) * 100.0
            open_eq += margin + upnl
            enriched_pos.append(
                {
                    **p,
                    "live_price": round(live_px, 4),
                    "position_value_eur": round(margin + upnl, 2),
                    "unrealized_pnl_eur": round(upnl, 2),
                    "unrealized_pct": round(ret, 2),
                }
            )

        equity = acct["cash"] + open_eq
        dd_pct = ((acct["peak_equity"] - equity) / acct["peak_equity"] * 100.0) if acct["peak_equity"] > 0 else 0.0
        wins = [t for t in trades if t["pnl_eur"] > 0]
        win_rate = (len(wins) / len(trades) * 100.0) if trades else 0.0

        return {
            "mode": "PAPER_TRADING",
            "config": self.cfg.to_dict(),
            "account": {
                "initial_capital": round(acct["initial_capital"], 2),
                "cash": round(acct["cash"], 2),
                "equity": round(equity, 2),
                "net_pnl_eur": round(equity - acct["initial_capital"], 2),
                "return_pct": round((equity / acct["initial_capital"] - 1.0) * 100.0, 2),
                "drawdown_pct": round(dd_pct, 2),
                "total_fees": round(acct["total_fees"], 4),
                "daily_halted": bool(acct["daily_halted"]),
                "total_halted": bool(acct["total_halted"]),
                "cycles_run": acct["cycles_run"],
                "win_rate_pct": round(win_rate, 2),
                "closed_trades_count": len(trades),
                "updated_at": acct["updated_at"],
            },
            "prices": prices,
            "open_positions": enriched_pos,
            "trade_history": trades,
            "agent_logs": logs,
            "equity_history": eq_rows,
        }
