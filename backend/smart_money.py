"""Hyperliquid Smart Money & Top Traders Consensus Analyzer.

Fetches public leaderboard / top consistent traders from Hyperliquid,
filters out one-hit gamblers using multi-timeframe consistency (week + month + all-time ROI),
inspects their real-time open positions via Hyperliquid's public Info API,
and computes a directional consensus score per asset (BTC, ETH, SOL, etc.).
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict
from typing import Any

import httpx

HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"
HYPERLIQUID_LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"

_CACHE: dict[str, Any] = {"timestamp": 0.0, "data": None}
CACHE_TTL_SECONDS = 90.0


@dataclass
class ConsistentTrader:
    address: str
    display_name: str
    account_value: float
    month_roi: float
    month_pnl: float
    week_roi: float
    all_time_roi: float
    consistency_score: float


def _parse_window_perf(window_performances: list[Any], key: str) -> tuple[float, float]:
    """Return (pnl, roi) for a given Hyperliquid window key ('week', 'month', 'allTime')."""
    for item in window_performances:
        if isinstance(item, list) and len(item) == 2 and item[0] == key:
            stats = item[1]
            return float(stats.get("pnl", 0.0)), float(stats.get("roi", 0.0))
    return 0.0, 0.0


def _fetch_consistent_traders(client: httpx.Client, max_traders: int = 20) -> list[ConsistentTrader]:
    """Fetch public Hyperliquid leaderboard and keep only consistent, non-gambler accounts."""
    resp = client.get(HYPERLIQUID_LEADERBOARD_URL, timeout=15.0)
    resp.raise_for_status()
    payload = resp.json()
    rows = payload.get("leaderboardRows", [])

    candidates: list[ConsistentTrader] = []
    for row in rows:
        try:
            acct_val = float(row.get("accountValue", 0.0))
            if acct_val < 50_000:
                continue  # Ignore tiny/throwaway accounts
            wp = row.get("windowPerformances", [])
            week_pnl, week_roi = _parse_window_perf(wp, "week")
            month_pnl, month_roi = _parse_window_perf(wp, "month")
            all_pnl, all_roi = _parse_window_perf(wp, "allTime")

            # Consistency filter: profitable across month AND allTime, not blowing up this week
            if month_pnl <= 0 or all_pnl <= 0:
                continue
            if month_roi < 0.03 or all_roi < 0.10:
                continue
            if week_roi < -0.15:
                continue
            # Filter out extreme lucky spikes (e.g. >1000% in a week on tiny base)
            if month_roi > 15.0:
                continue

            # Weighted consistency score favoring steady multi-period returns & size
            score = (
                min(month_roi, 2.0) * 40.0
                + min(all_roi, 5.0) * 15.0
                + max(min(week_roi, 0.5), -0.15) * 30.0
                + min(acct_val / 1_000_000.0, 5.0) * 6.0
            )
            addr = row.get("ethAddress", "")
            if not addr:
                continue
            name = row.get("displayName") or f"{addr[:6]}...{addr[-4:]}"
            candidates.append(
                ConsistentTrader(
                    address=addr,
                    display_name=name,
                    account_value=round(acct_val, 2),
                    month_roi=round(month_roi * 100.0, 2),
                    month_pnl=round(month_pnl, 2),
                    week_roi=round(week_roi * 100.0, 2),
                    all_time_roi=round(all_roi * 100.0, 2),
                    consistency_score=round(score, 2),
                )
            )
        except Exception:
            continue

    candidates.sort(key=lambda t: t.consistency_score, reverse=True)
    return candidates[:max_traders]


def _fetch_trader_positions(address: str) -> list[dict[str, Any]]:
    """Query live open perp positions for a single Hyperliquid address."""
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.post(
                HYPERLIQUID_INFO_URL,
                json={"type": "clearinghouseState", "user": address},
            )
            resp.raise_for_status()
            data = resp.json()
            positions = []
            for ap in data.get("assetPositions", []):
                pos = ap.get("position", {})
                szi = float(pos.get("szi", 0.0))
                if abs(szi) == 0:
                    continue
                coin = pos.get("coin", "")
                pos_val = abs(float(pos.get("positionValue", 0.0)))
                entry_px = float(pos.get("entryPx", 0.0))
                upnl = float(pos.get("unrealizedPnl", 0.0))
                lev = pos.get("leverage", {})
                lev_val = float(lev.get("value", 1.0)) if isinstance(lev, dict) else 1.0
                positions.append(
                    {
                        "coin": coin,
                        "side": "LONG" if szi > 0 else "SHORT",
                        "size": abs(szi),
                        "notional_usd": round(pos_val, 2),
                        "entry_px": entry_px,
                        "unrealized_pnl": round(upnl, 2),
                        "leverage": lev_val,
                    }
                )
            return positions
    except Exception:
        return []


def get_smart_money_consensus(
    target_coins: list[str] | None = None,
    max_traders: int = 18,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Return real-time Smart Money consensus across top consistent Hyperliquid traders."""
    now = time.time()
    if not force_refresh and _CACHE["data"] is not None and (now - _CACHE["timestamp"]) < CACHE_TTL_SECONDS:
        return _CACHE["data"]

    coins = target_coins or ["BTC", "ETH", "SOL"]
    try:
        with httpx.Client(headers={"User-Agent": "AlphaDesk-TradingLab/1.0"}) as client:
            traders = _fetch_consistent_traders(client, max_traders=max_traders)
    except Exception as exc:
        return {
            "status": "degraded",
            "error": str(exc),
            "timestamp": int(now),
            "traders_scanned": 0,
            "assets": {
                c: {
                    "bias": "NEUTRAL",
                    "consensus_score": 0.0,
                    "long_traders": 0,
                    "short_traders": 0,
                    "long_notional_usd": 0.0,
                    "short_notional_usd": 0.0,
                    "conviction": "LOW",
                }
                for c in coins
            },
            "top_traders": [],
            "notable_positions": [],
        }

    # Fetch live positions in parallel
    trader_positions: dict[str, list[dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(_fetch_trader_positions, t.address): t for t in traders}
        for fut in as_completed(futures):
            t = futures[fut]
            trader_positions[t.address] = fut.result()

    # Aggregate consensus per coin (weighted by trader consistency_score, capped notional weight)
    assets_summary: dict[str, dict[str, Any]] = {}
    notable_positions: list[dict[str, Any]] = []

    for coin in coins:
        long_traders = 0
        short_traders = 0
        long_notional = 0.0
        short_notional = 0.0
        weighted_long = 0.0
        weighted_short = 0.0

        for t in traders:
            for pos in trader_positions.get(t.address, []):
                if pos["coin"].upper() != coin.upper():
                    continue
                if pos["notional_usd"] < 5_000:
                    continue
                weight = max(t.consistency_score, 1.0)
                if pos["side"] == "LONG":
                    long_traders += 1
                    long_notional += pos["notional_usd"]
                    weighted_long += weight
                else:
                    short_traders += 1
                    short_notional += pos["notional_usd"]
                    weighted_short += weight

                notable_positions.append(
                    {
                        "trader": t.display_name,
                        "month_roi_pct": t.month_roi,
                        "coin": coin,
                        "side": pos["side"],
                        "notional_usd": pos["notional_usd"],
                        "entry_px": pos["entry_px"],
                        "unrealized_pnl": pos["unrealized_pnl"],
                        "leverage": pos["leverage"],
                    }
                )

        total_w = weighted_long + weighted_short
        score = ((weighted_long - weighted_short) / total_w) if total_w > 0 else 0.0
        total_traders_in_coin = long_traders + short_traders

        if total_traders_in_coin >= 3 and score >= 0.25:
            bias = "BULLISH"
        elif total_traders_in_coin >= 3 and score <= -0.25:
            bias = "BEARISH"
        else:
            bias = "NEUTRAL"

        if total_traders_in_coin >= 5 and abs(score) >= 0.45:
            conviction = "HIGH"
        elif total_traders_in_coin >= 3 and abs(score) >= 0.25:
            conviction = "MEDIUM"
        else:
            conviction = "LOW"

        assets_summary[coin] = {
            "bias": bias,
            "consensus_score": round(score, 3),
            "long_traders": long_traders,
            "short_traders": short_traders,
            "long_notional_usd": round(long_notional, 2),
            "short_notional_usd": round(short_notional, 2),
            "conviction": conviction,
        }

    notable_positions.sort(key=lambda x: x["notional_usd"], reverse=True)

    result = {
        "status": "ok",
        "source": "hyperliquid-mainnet",
        "timestamp": int(now),
        "traders_scanned": len(traders),
        "assets": assets_summary,
        "top_traders": [asdict(t) for t in traders[:10]],
        "notable_positions": notable_positions[:15],
    }
    _CACHE["timestamp"] = now
    _CACHE["data"] = result
    return result


if __name__ == "__main__":
    import json

    summary = get_smart_money_consensus(["BTC", "ETH", "SOL"], max_traders=15)
    print(json.dumps(summary["assets"], indent=2))
    print(f"Scanned {summary['traders_scanned']} consistent traders, {len(summary['notable_positions'])} notable positions.")
