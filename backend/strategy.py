"""Technical indicators (EMA, ATR, ADX, RSI, Donchian) and bidirectional signal evaluation."""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np

from backend.config import StrategyConfig
from backend.market_data import Candle


def ema(values: np.ndarray, period: int) -> np.ndarray:
    out = np.full(len(values), np.nan, dtype=np.float64)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1.0)
    out[period - 1] = np.mean(values[:period])
    for i in range(period, len(values)):
        out[i] = alpha * values[i] + (1.0 - alpha) * out[i - 1]
    return out


def atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(closes)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period + 1:
        return out
    tr = np.zeros(n, dtype=np.float64)
    tr[0] = highs[0] - lows[0]
    for i in range(1, n):
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
    out[period] = np.mean(tr[1 : period + 1])
    for i in range(period + 1, n):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def adx(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    """Wilder's Average Directional Index (ADX) to measure trend strength vs sideways chop."""
    n = len(closes)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period * 2 + 1:
        return out

    tr = np.zeros(n, dtype=np.float64)
    plus_dm = np.zeros(n, dtype=np.float64)
    minus_dm = np.zeros(n, dtype=np.float64)

    for i in range(1, n):
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]
        plus_dm[i] = up_move if (up_move > down_move and up_move > 0) else 0.0
        minus_dm[i] = down_move if (down_move > up_move and down_move > 0) else 0.0
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )

    tr_s = np.sum(tr[1 : period + 1])
    pdm_s = np.sum(plus_dm[1 : period + 1])
    mdm_s = np.sum(minus_dm[1 : period + 1])

    dx = np.full(n, np.nan, dtype=np.float64)
    for i in range(period, n):
        if i > period:
            tr_s = tr_s - (tr_s / period) + tr[i]
            pdm_s = pdm_s - (pdm_s / period) + plus_dm[i]
            mdm_s = mdm_s - (mdm_s / period) + minus_dm[i]
        if tr_s > 0:
            pdi = 100.0 * (pdm_s / tr_s)
            mdi = 100.0 * (mdm_s / tr_s)
            denom = pdi + mdi
            dx[i] = 100.0 * abs(pdi - mdi) / denom if denom > 0 else 0.0
        else:
            dx[i] = 0.0

    start_adx = period * 2 - 1
    out[start_adx] = np.nanmean(dx[period : start_adx + 1])
    for i in range(start_adx + 1, n):
        out[i] = (out[i - 1] * (period - 1) + dx[i]) / period
    return out


def rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(closes)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period + 1:
        return out
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = np.mean(gains[:period])
    avg_loss = np.mean(losses[:period])
    out[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    for i in range(period + 1, n):
        avg_gain = (avg_gain * (period - 1) + gains[i - 1]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i - 1]) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    return out


def sma(values: np.ndarray, period: int) -> np.ndarray:
    out = np.full(len(values), np.nan, dtype=np.float64)
    if len(values) < period:
        return out
    csum = np.cumsum(values, dtype=np.float64)
    csum[period:] = csum[period:] - csum[:-period]
    out[period - 1 :] = csum[period - 1 :] / period
    return out


def compute_indicators(candles: list[Candle], cfg: StrategyConfig) -> dict[str, np.ndarray]:
    closes = np.array([c.close for c in candles], dtype=np.float64)
    highs = np.array([c.high for c in candles], dtype=np.float64)
    lows = np.array([c.low for c in candles], dtype=np.float64)
    volumes = np.array([c.volume for c in candles], dtype=np.float64)

    n = len(candles)
    donchian_high = np.full(n, np.nan, dtype=np.float64)
    donchian_low = np.full(n, np.nan, dtype=np.float64)
    for i in range(cfg.donchian_period, n):
        # Strictly previous N bars (no look-ahead bias)
        donchian_high[i] = np.max(highs[i - cfg.donchian_period : i])
        donchian_low[i] = np.min(lows[i - cfg.donchian_period : i])

    return {
        "close": closes,
        "high": highs,
        "low": lows,
        "volume": volumes,
        "ema_fast": ema(closes, cfg.ema_fast),
        "ema_slow": ema(closes, cfg.ema_slow),
        "ema_trend": ema(closes, cfg.ema_trend),
        "atr": atr(highs, lows, closes, cfg.atr_period),
        "adx": adx(highs, lows, closes, cfg.adx_period),
        "rsi": rsi(closes, 14),
        "vol_ma": sma(volumes, cfg.volume_ma_period),
        "donchian_high": donchian_high,
        "donchian_low": donchian_low,
    }


def is_in_session(timestamp_ms: int, active_hours_utc: tuple[int, int] | None) -> bool:
    if active_hours_utc is None:
        return True
    hour = datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc).hour
    start_h, end_h = active_hours_utc
    if start_h < end_h:
        return start_h <= hour < end_h
    return hour >= start_h or hour < end_h


def evaluate_entry_signal(
    idx: int,
    candle: Candle,
    ind: dict[str, np.ndarray],
    cfg: StrategyConfig,
) -> tuple[str | None, float, str]:
    """Evaluate deterministic LONG or SHORT entry at bar `idx`.

    Returns (side: 'LONG' | 'SHORT' | None, score, reason).
    """
    ema_f = ind["ema_fast"][idx]
    ema_s = ind["ema_slow"][idx]
    ema_t = ind["ema_trend"][idx]
    atr_v = ind["atr"][idx]
    adx_v = ind["adx"][idx]
    rsi_v = ind["rsi"][idx]
    vol_ma = ind["vol_ma"][idx]
    d_high = ind["donchian_high"][idx]
    d_low = ind["donchian_low"][idx]

    if (
        np.isnan(ema_t)
        or np.isnan(atr_v)
        or np.isnan(adx_v)
        or np.isnan(vol_ma)
        or np.isnan(d_high)
        or atr_v <= 0
    ):
        return None, 0.0, "Warmup insuficiente de indicadores"

    if not is_in_session(candle.timestamp_ms, cfg.active_hours_utc):
        return None, 0.0, "Fuera de ventana horaria UTC configurada"

    if adx_v < cfg.min_adx:
        return None, 0.0, f"Mercado lateral (ADX {adx_v:.1f} < {cfg.min_adx:.0f})"

    vol_ratio = candle.volume / vol_ma if vol_ma > 0 else 0.0
    if vol_ratio < cfg.min_volume_ratio:
        return None, 0.0, f"Volumen insuficiente ({vol_ratio:.2f}x < {cfg.min_volume_ratio:.2f}x)"

    candle_range = candle.high - candle.low
    if candle_range > 3.2 * atr_v:
        return None, 0.0, "Vela demasiado extendida (riesgo de persecución)"

    # LONG setup
    if candle.close > ema_t and ema_f > ema_s and candle.close > d_high:
        if rsi_v > 78.0:
            return None, 0.0, f"Sobrecompra extrema LONG (RSI {rsi_v:.1f} > 78)"
        trend_strength = (ema_f - ema_s) / candle.close * 100.0
        score = round(vol_ratio * 22.0 + adx_v * 0.8 + trend_strength * 14.0, 2)
        return "LONG", score, f"LONG ruptura Donchian + ADX {adx_v:.1f} + vol {vol_ratio:.2f}x"

    # SHORT setup (downtrend breakout)
    if cfg.allow_shorts and candle.close < ema_t and ema_f < ema_s and candle.close < d_low:
        if rsi_v < 22.0:
            return None, 0.0, f"Sobreventa extrema SHORT (RSI {rsi_v:.1f} < 22)"
        trend_strength = (ema_s - ema_f) / candle.close * 100.0
        score = round(vol_ratio * 22.0 + adx_v * 0.8 + trend_strength * 14.0, 2)
        return "SHORT", score, f"SHORT ruptura bajista Donchian + ADX {adx_v:.1f} + vol {vol_ratio:.2f}x"

    return None, 0.0, "Sin ruptura alineada con tendencia EMA200/EMA20/EMA50"
