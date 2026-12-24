"""Centralized configuration for AlphaDesk Trading Lab (base capital: 200 EUR)."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

MARKET_DB_PATH = DATA_DIR / "market_cache.db"
PAPER_DB_PATH = DATA_DIR / "paper_desk.db"

CORE_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
DEFAULT_SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "AVAXUSDT",
    "LINKUSDT",
]


@dataclass
class StrategyConfig:
    """Deterministic bidirectional multi-factor strategy (LONG + SHORT + ADX)."""

    name: str = "Bidirectional ADX Breakout + SmartMoney (NY 12-20 UTC)"
    timeframe: str = "1h"
    allow_shorts: bool = True
    # Capital & risk management (tuned for 200 EUR accounts)
    initial_capital: float = 200.0
    risk_per_trade_pct: float = 0.02   # 2.0% = 4 EUR max loss per trade (within AGENTS.md 1-2% rule)
    max_position_pct: float = 0.50     # Max 50% notional per position (1x-style exposure cap)
    max_open_positions: int = 3        # Avoids locking up capital
    # Realistic execution friction
    fee_pct_per_side: float = 0.0005   # 0.05% taker fee per side
    slippage_pct_per_side: float = 0.0003  # 0.03% slippage per side on liquid majors
    # Technical indicators
    ema_fast: int = 20
    ema_slow: int = 50
    ema_trend: int = 200
    donchian_period: int = 12
    atr_period: int = 14
    adx_period: int = 14
    min_adx: float = 20.0              # Filters out choppy sideways markets
    volume_ma_period: int = 20
    min_volume_ratio: float = 1.15     # Requires volume expansion on breakout
    # Exit rules (volatility-scaled ATR stops + partial TP + breakeven + trailing + time-stop)
    atr_stop_mult: float = 1.8
    partial_tp_r: float = 2.0          # Let winners run to +2.0R before taking 50% partial
    partial_tp_fraction: float = 0.50
    trailing_atr_mult: float = 2.2     # Trail remaining 50% by 2.2 * ATR from peak/trough
    time_stop_bars: int = 18           # Close stagnant trade after 18h if < +0.5R
    reentry_cooldown_bars: int = 4     # Prevent fee-bleeding rapid re-entries
    # Session filter (UTC hours inclusive start, exclusive end; None = 24/7)
    # Set to NY 12-20 UTC (best performer in 365-day real backtest: +11.20%, 156 trades)
    active_hours_utc: tuple[int, int] | None = (12, 20)
    # Circuit breakers
    max_daily_drawdown_pct: float = 0.06
    max_total_drawdown_pct: float = 0.15
    # Smart Money & News Sentinel integration (live paper trading)
    use_smart_money_filter: bool = True
    smart_money_veto_threshold: float = 0.35  # Veto longs if SM <= -0.35; veto shorts if SM >= +0.35
    use_news_sentinel: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


SESSION_WINDOWS: dict[str, tuple[int, int] | None] = {
    "24/7 (Sin filtro)": None,
    "Asia (00-08 UTC)": (0, 8),
    "Europa / Londres (07-13 UTC)": (7, 13),
    "Pre-NY + Apertura NY (12-17 UTC)": (12, 17),
    "Sesión NY Completa (12-20 UTC)": (12, 20),
    "NY Tarde / Cierre (16-22 UTC)": (16, 22),
}
