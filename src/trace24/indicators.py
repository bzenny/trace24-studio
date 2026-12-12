"""Deterministic technical indicator calculations (computed on-demand; lookback bars never stored)."""

from __future__ import annotations

import math
from typing import Any


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _stdev(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    mu = sum(values) / len(values)
    var = sum((x - mu) ** 2 for x in values) / (len(values) - 1)
    return math.sqrt(var)


def compute_rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder-smoothed RSI-14 calculated deterministically."""
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for g, l in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def compute_atr(bars: list[dict[str, Any]], period: int = 14) -> float | None:
    """Average True Range over `period` bars."""
    if len(bars) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        hi = float(bars[i]["high"])
        lo = float(bars[i]["low"])
        prev_c = float(bars[i - 1]["close"])
        tr = max(hi - lo, abs(hi - prev_c), abs(lo - prev_c))
        trs.append(tr)
    if len(trs) < period:
        return None
    return round(sum(trs[-period:]) / period, 4)


def compute_equity_indicators_from_bars(bars: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute all deterministic equity indicators from ephemeral 20-200d bars (discarded after call)."""
    if not bars:
        return {}
    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    volumes = [float(b.get("volume") or 0.0) for b in bars]
    dollar_vols = [c * v for c, v in zip(closes, volumes)]

    latest_close = closes[-1]
    latest_vol = volumes[-1]
    latest_dv = dollar_vols[-1]

    ret_1d = round(((closes[-1] - closes[-2]) / closes[-2]) * 100.0, 2) if len(closes) >= 2 and closes[-2] > 0 else None
    ret_5d = round(((closes[-1] - closes[-6]) / closes[-6]) * 100.0, 2) if len(closes) >= 6 and closes[-6] > 0 else None
    ret_20d = round(((closes[-1] - closes[-21]) / closes[-21]) * 100.0, 2) if len(closes) >= 21 and closes[-21] > 0 else None

    sma_20 = round(_mean(closes[-20:]), 4) if len(closes) >= 20 else None
    sma_50 = round(_mean(closes[-50:]), 4) if len(closes) >= 50 else None
    sma_200 = round(_mean(closes[-200:]), 4) if len(closes) >= 200 else None

    avg_vol_20 = _mean(volumes[-21:-1]) if len(volumes) >= 21 else _mean(volumes[:-1])
    rel_volume = round(latest_vol / avg_vol_20, 2) if avg_vol_20 and avg_vol_20 > 0 else None

    avg_dv_20 = _mean(dollar_vols[-20:]) if len(dollar_vols) >= 5 else latest_dv
    rsi_14 = compute_rsi(closes, 14)
    atr_14 = compute_atr(bars, 14)
    atr_pct = round((atr_14 / latest_close) * 100.0, 2) if atr_14 and latest_close > 0 else None

    # Volatility expansion: 5-day return stdev vs 20-day return stdev
    daily_rets = [
        ((closes[i] - closes[i - 1]) / closes[i - 1]) * 100.0
        for i in range(1, len(closes))
        if closes[i - 1] > 0
    ]
    vol_5d = _stdev(daily_rets[-5:]) if len(daily_rets) >= 5 else None
    vol_20d = _stdev(daily_rets[-20:]) if len(daily_rets) >= 20 else None
    vol_expansion = round(vol_5d / vol_20d, 2) if vol_5d is not None and vol_20d and vol_20d > 0 else None

    # 20-day support / resistance (excluding latest bar for breakout detection)
    prior_highs = highs[-21:-1] if len(highs) >= 21 else highs[:-1]
    prior_lows = lows[-21:-1] if len(lows) >= 21 else lows[:-1]
    resistance_20d = round(max(prior_highs), 4) if prior_highs else None
    support_20d = round(min(prior_lows), 4) if prior_lows else None

    breakout_up = bool(resistance_20d and latest_close > resistance_20d)
    breakdown_down = bool(support_20d and latest_close < support_20d)

    # Trend classification
    trend = "sideways"
    if sma_20 and sma_50:
        if latest_close > sma_20 > sma_50:
            trend = "uptrend"
        elif latest_close < sma_20 < sma_50:
            trend = "downtrend"
    elif ret_5d is not None:
        if ret_5d >= 2.0:
            trend = "uptrend"
        elif ret_5d <= -2.0:
            trend = "downtrend"

    reversal_flag = False
    if rsi_14 is not None and ret_1d is not None:
        if (rsi_14 <= 32 and ret_1d >= 1.5) or (rsi_14 >= 68 and ret_1d <= -1.5):
            reversal_flag = True

    return {
        "return_1d_pct": ret_1d,
        "return_5d_pct": ret_5d,
        "return_20d_pct": ret_20d,
        "sma_20": sma_20,
        "sma_50": sma_50,
        "sma_200": sma_200,
        "relative_volume": rel_volume,
        "latest_dollar_volume_usd": round(latest_dv, 2),
        "avg_20d_dollar_volume_usd": round(avg_dv_20, 2) if avg_dv_20 is not None else None,
        "rsi_14": rsi_14,
        "atr_14": atr_14,
        "atr_pct": atr_pct,
        "volatility_expansion": vol_expansion,
        "support_20d": support_20d,
        "resistance_20d": resistance_20d,
        "breakout_up": breakout_up,
        "breakdown_down": breakdown_down,
        "reversal_flag": reversal_flag,
        "trend": trend,
        "lookback_bars_used": len(bars),
        "lookback_stored": False,  # §3: lookback baselines are NEVER stored
    }


def compute_crypto_indicators(
    price: float,
    high_24h: float | None,
    low_24h: float | None,
    change_24h_pct: float | None,
    change_7d_pct: float | None,
    volume_24h_usd: float,
    market_cap_usd: float,
    ath_change_pct: float | None = None,
) -> dict[str, Any]:
    """Compute deterministic crypto technical & liquidity indicators."""
    range_24h_pct = None
    pos_in_range = None
    if high_24h and low_24h and low_24h > 0 and high_24h >= low_24h:
        range_24h_pct = round(((high_24h - low_24h) / low_24h) * 100.0, 2)
        if high_24h > low_24h:
            pos_in_range = round((price - low_24h) / (high_24h - low_24h), 3)

    turnover_ratio = round(volume_24h_usd / market_cap_usd, 4) if market_cap_usd > 0 else None

    trend = "sideways"
    if change_24h_pct is not None and change_7d_pct is not None:
        if change_24h_pct > 2.0 and change_7d_pct > 4.0:
            trend = "uptrend"
        elif change_24h_pct < -2.0 and change_7d_pct < -4.0:
            trend = "downtrend"
    elif change_24h_pct is not None:
        if change_24h_pct >= 3.0:
            trend = "uptrend"
        elif change_24h_pct <= -3.0:
            trend = "downtrend"

    breakout_up = bool(
        change_24h_pct is not None and change_24h_pct >= 5.0 and pos_in_range is not None and pos_in_range >= 0.80
    )
    breakdown_down = bool(
        change_24h_pct is not None and change_24h_pct <= -5.0 and pos_in_range is not None and pos_in_range <= 0.20
    )
    reversal_flag = bool(
        change_24h_pct is not None
        and change_7d_pct is not None
        and ((change_7d_pct <= -8.0 and change_24h_pct >= 4.0) or (change_7d_pct >= 12.0 and change_24h_pct <= -4.0))
    )

    return {
        "return_1d_pct": round(change_24h_pct, 2) if change_24h_pct is not None else None,
        "return_7d_pct": round(change_7d_pct, 2) if change_7d_pct is not None else None,
        "high_24h": high_24h,
        "low_24h": low_24h,
        "range_24h_pct": range_24h_pct,
        "position_in_24h_range": pos_in_range,
        "turnover_ratio": turnover_ratio,
        "ath_change_pct": round(ath_change_pct, 2) if ath_change_pct is not None else None,
        "breakout_up": breakout_up,
        "breakdown_down": breakdown_down,
        "reversal_flag": reversal_flag,
        "trend": trend,
        "relative_volume": None,  # enriched by Coinbase 30d baseline when available
        "funding_rate_annualized_pct": None,  # enriched by Hyperliquid when available
        "open_interest_usd": None,
        "lookback_stored": False,
    }


def compute_activity_score(snapshot: dict[str, Any], event_count_24h: int, target_acct_hits: int) -> float:
    """Deterministic screening score used in Step 3 to rank top-30 candidates by activity."""
    ind = snapshot.get("indicators") or {}
    abs_move = abs(float(snapshot.get("change_24h_pct") or 0.0))
    rel_vol = float(ind.get("relative_volume") or 1.0)
    turnover = float(ind.get("turnover_ratio") or 0.0)
    vol_exp = float(ind.get("volatility_expansion") or 1.0)

    move_pts = min(35.0, abs_move * (4.0 if snapshot.get("asset_class") == "equity" else 2.2))
    vol_pts = min(25.0, max(0.0, (rel_vol - 0.8) * 12.0) + min(12.0, turnover * 80.0))
    event_pts = min(25.0, event_count_24h * 8.0)
    acct_pts = min(10.0, target_acct_hits * 5.0)
    exp_pts = min(5.0, max(0.0, (vol_exp - 1.0) * 4.0))
    return round(move_pts + vol_pts + event_pts + acct_pts + exp_pts, 2)
