"""Leverage-weighted Liquidation Cluster & Swept-Liquidity Decay Estimator."""

from __future__ import annotations

import numpy as np

from app.models.schemas import CandleBar, LiquidationCluster, SweptLiquiditySummary


MAINT_MARGIN = 0.004

TIMEFRAME_CONFIG: dict[str, dict] = {
    "15m": {
        "lookback": 240,
        "range_pct": 0.14,
        "num_bins": 56,
        "tiers": [
            (100, 0.14, "100x"),
            (50, 0.24, "50x"),
            (25, 0.28, "25x"),
            (20, 0.20, "20x"),
            (10, 0.14, "10x"),
        ],
    },
    "1h": {
        "lookback": 420,
        "range_pct": 0.26,
        "num_bins": 64,
        "tiers": [
            (50, 0.14, "50x"),
            (25, 0.24, "25x"),
            (20, 0.24, "20x"),
            (10, 0.24, "10x"),
            (5, 0.14, "5x"),
        ],
    },
    "4h": {
        "lookback": 550,
        "range_pct": 0.45,
        "num_bins": 72,
        "tiers": [
            (25, 0.14, "25x"),
            (20, 0.22, "20x"),
            (10, 0.28, "10x"),
            (5, 0.24, "5x"),
            (3, 0.12, "3x"),
        ],
    },
    "1d": {
        "lookback": 700,
        "range_pct": 0.72,
        "num_bins": 80,
        "tiers": [
            (20, 0.12, "20x"),
            (10, 0.26, "10x"),
            (5, 0.32, "5x"),
            (3, 0.20, "3x"),
            (2, 0.10, "2x"),
        ],
    },
}


def _compute_oi_weights(oi_history: list[dict] | None) -> dict[int, float]:
    weights: dict[int, float] = {}
    if oi_history and len(oi_history) >= 2:
        for i in range(1, len(oi_history)):
            prev_oi = oi_history[i - 1].get("oi_usd", 0) or 1.0
            cur_oi = oi_history[i].get("oi_usd", 0) or prev_oi
            delta_pct = (cur_oi - prev_oi) / prev_oi
            weights[int(oi_history[i]["time"])] = float(np.clip(1.0 + delta_pct * 40.0, 0.45, 2.5))
    return weights


def estimate_liquidation_clusters(
    candles: list[CandleBar],
    current_price: float,
    total_oi_usd: float,
    oi_history: list[dict] | None = None,
    price_range_pct: float | None = None,
    num_bins: int | None = None,
    interval: str = "15m",
) -> list[LiquidationCluster]:
    """Estimate active untouched liquidation clusters above (shorts) and below (longs) price.

    Adapts lookback window, leverage tier distribution, and price envelope to the selected
    timeframe (`15m`, `1h`, `4h`, `1d`) so higher timeframes capture swing-anchored 3x-25x
    structural liquidity pools while intraday timeframes capture 10x-100x tactical pockets.
    """
    if not candles or current_price <= 0 or total_oi_usd <= 0:
        return []

    cfg = TIMEFRAME_CONFIG.get(interval, TIMEFRAME_CONFIG["15m"])
    bars = candles[-cfg["lookback"] :]
    n = len(bars)
    if n < 3:
        return []

    eff_range = price_range_pct if price_range_pct is not None else cfg["range_pct"]
    eff_bins = num_bins if num_bins is not None else cfg["num_bins"]
    tiers = cfg["tiers"]

    oi_weight_by_ts = _compute_oi_weights(oi_history)

    vols = np.array([max(b.volume, 1.0) for b in bars], dtype=float)
    median_vol = float(np.median(vols)) or 1.0

    future_max_high = np.zeros(n, dtype=float)
    future_min_low = np.zeros(n, dtype=float)
    running_high = -1.0
    running_low = float("inf")
    for idx in range(n - 1, -1, -1):
        running_high = max(running_high, bars[idx].high)
        running_low = min(running_low, bars[idx].low)
        future_max_high[idx] = running_high
        future_min_low[idx] = running_low

    min_px = max(current_price * (1.0 - eff_range), 1e-12)
    max_px = current_price * (1.0 + eff_range)
    bin_edges = np.linspace(min_px, max_px, eff_bins + 1)
    bin_centers = 0.5 * (bin_edges[:-1] + bin_edges[1:])

    short_bins = np.zeros(eff_bins, dtype=float)
    long_bins = np.zeros(eff_bins, dtype=float)
    short_fresh_num = np.zeros(eff_bins, dtype=float)
    long_fresh_num = np.zeros(eff_bins, dtype=float)
    short_lev_votes: list[dict[str, float]] = [{} for _ in range(eff_bins)]
    long_lev_votes: list[dict[str, float]] = [{} for _ in range(eff_bins)]

    # Gentler recency decay on higher timeframes so swing pivots keep meaningful weight
    recency_low = 0.35 if interval == "15m" else 0.55
    recency_weights = np.linspace(recency_low, 1.35, n)
    unswept_raw_total = 0.0

    for i, bar in enumerate(bars[:-1]):
        entry_px = (bar.high + bar.low + 2.0 * bar.close) / 4.0
        vol_factor = float(np.clip(bar.volume / median_vol, 0.3, 3.0))
        oi_factor = oi_weight_by_ts.get(bar.time, 1.0)
        buy_ratio = (bar.taker_buy_volume / bar.volume) if bar.volume > 0 else 0.5
        long_tilt = float(np.clip(0.75 + buy_ratio * 0.5, 0.65, 1.35))
        short_tilt = float(np.clip(1.25 - buy_ratio * 0.5, 0.65, 1.35))

        base_w = vol_factor * oi_factor * float(recency_weights[i])
        post_max_high = future_max_high[i + 1]
        post_min_low = future_min_low[i + 1]

        for lev, lev_w, lev_label in tiers:
            move = max(0.005, (1.0 / lev) - MAINT_MARGIN)

            short_liq_px = entry_px * (1.0 + move)
            if current_price < short_liq_px <= max_px:
                swept = post_max_high >= short_liq_px
                decay = 0.10 if swept else 1.0
                raw_w = base_w * lev_w * short_tilt
                unswept_raw_total += raw_w
                w = raw_w * decay
                b_idx = int(np.searchsorted(bin_edges, short_liq_px, side="right") - 1)
                if 0 <= b_idx < eff_bins:
                    short_bins[b_idx] += w
                    short_fresh_num[b_idx] += w * (0.10 if swept else 1.0)
                    short_lev_votes[b_idx][lev_label] = short_lev_votes[b_idx].get(lev_label, 0.0) + w

            long_liq_px = entry_px * (1.0 - move)
            if min_px <= long_liq_px < current_price:
                swept = post_min_low <= long_liq_px
                decay = 0.10 if swept else 1.0
                raw_w = base_w * lev_w * long_tilt
                unswept_raw_total += raw_w
                w = raw_w * decay
                b_idx = int(np.searchsorted(bin_edges, long_liq_px, side="right") - 1)
                if 0 <= b_idx < eff_bins:
                    long_bins[b_idx] += w
                    long_fresh_num[b_idx] += w * (0.10 if swept else 1.0)
                    long_lev_votes[b_idx][lev_label] = long_lev_votes[b_idx].get(lev_label, 0.0) + w

    raw_total = float(short_bins.sum() + long_bins.sum())
    if raw_total <= 0:
        return []

    fresh_ratio = float(np.clip(raw_total / max(unswept_raw_total, 1e-9), 0.25, 1.0))
    effective_liq_pool_usd = total_oi_usd * (0.36 if interval == "15m" else 0.48) * fresh_ratio
    max_bin = max(float(short_bins.max()), float(long_bins.max()), 1e-9)

    clusters: list[LiquidationCluster] = []
    for idx in range(eff_bins):
        px = float(bin_centers[idx])
        dist_pct = ((px - current_price) / current_price) * 100.0

        if short_bins[idx] > 0:
            w = float(short_bins[idx])
            usd = (w / raw_total) * effective_liq_pool_usd
            intensity = float(np.clip(w / max_bin, 0.0, 1.0))
            if intensity >= 0.07:
                top_levs = sorted(short_lev_votes[idx].items(), key=lambda x: x[1], reverse=True)[:2]
                lev_str = " / ".join(k for k, _ in top_levs)
                clusters.append(
                    LiquidationCluster(
                        price=round(px, 8 if px < 0.01 else 6 if px < 1 else 4 if px < 100 else 2),
                        side="short_liq",
                        estimated_usd=round(usd, 0),
                        intensity=round(intensity, 3),
                        dominant_leverage=lev_str or "25x",
                        distance_pct=round(dist_pct, 2),
                        swept_decay=round(float(np.clip(short_fresh_num[idx] / w, 0.1, 1.0)), 2),
                    )
                )

        if long_bins[idx] > 0:
            w = float(long_bins[idx])
            usd = (w / raw_total) * effective_liq_pool_usd
            intensity = float(np.clip(w / max_bin, 0.0, 1.0))
            if intensity >= 0.07:
                top_levs = sorted(long_lev_votes[idx].items(), key=lambda x: x[1], reverse=True)[:2]
                lev_str = " / ".join(k for k, _ in top_levs)
                clusters.append(
                    LiquidationCluster(
                        price=round(px, 8 if px < 0.01 else 6 if px < 1 else 4 if px < 100 else 2),
                        side="long_liq",
                        estimated_usd=round(usd, 0),
                        intensity=round(intensity, 3),
                        dominant_leverage=lev_str or "25x",
                        distance_pct=round(dist_pct, 2),
                        swept_decay=round(float(np.clip(long_fresh_num[idx] / w, 0.1, 1.0)), 2),
                    )
                )

    clusters.sort(key=lambda c: c.price)
    return clusters


def estimate_recent_swept_liquidations(
    candles: list[CandleBar],
    current_price: float,
    total_oi_usd: float,
    oi_history: list[dict] | None = None,
    interval: str = "15m",
    recent_bars: int = 8,
) -> SweptLiquiditySummary:
    """Estimate untouched liquidation pockets that were pierced during the most recent `recent_bars` candles."""
    if not candles or current_price <= 0 or total_oi_usd <= 0:
        return SweptLiquiditySummary(window_bars=recent_bars)

    cfg = TIMEFRAME_CONFIG.get(interval, TIMEFRAME_CONFIG["15m"])
    bars = candles[-cfg["lookback"] :]
    n = len(bars)
    w_bars = min(recent_bars, max(1, n - 3))
    win_start = n - w_bars
    if win_start < 2:
        return SweptLiquiditySummary(window_bars=w_bars)

    oi_weight_by_ts = _compute_oi_weights(oi_history)

    vols = np.array([max(b.volume, 1.0) for b in bars], dtype=float)
    median_vol = float(np.median(vols)) or 1.0
    eff_range = cfg["range_pct"]
    eff_bins = cfg["num_bins"]
    tiers = cfg["tiers"]

    highs = [b.high for b in bars]
    lows = [b.low for b in bars]
    win_high = max(highs[win_start:])
    win_low = min(lows[win_start:])
    recency_low = 0.35 if interval == "15m" else 0.55
    recency_weights = np.linspace(recency_low, 1.35, n)

    min_px = max(current_price * (1.0 - eff_range * 1.35), 1e-12)
    max_px = current_price * (1.0 + eff_range * 1.35)
    bin_edges = np.linspace(min_px, max_px, eff_bins + 1)
    bin_centers = 0.5 * (bin_edges[:-1] + bin_edges[1:])
    swept_short_bins = np.zeros(eff_bins, dtype=float)
    swept_long_bins = np.zeros(eff_bins, dtype=float)

    unswept_ref_total = 0.0
    pre_max_after = -1.0
    pre_min_after = float("inf")
    in_win_high_after = [0.0] * n
    in_win_low_after = [float("inf")] * n
    cur_h = -1.0
    cur_l = float("inf")
    for idx in range(n - 1, -1, -1):
        in_win_high_after[idx] = cur_h
        in_win_low_after[idx] = cur_l
        if idx >= win_start:
            cur_h = max(cur_h, highs[idx])
            cur_l = min(cur_l, lows[idx])

    pre_win_high_after = [-1.0] * n
    pre_win_low_after = [float("inf")] * n
    cur_ph = -1.0
    cur_pl = float("inf")
    for idx in range(win_start - 1, -1, -1):
        pre_win_high_after[idx] = cur_ph
        pre_win_low_after[idx] = cur_pl
        cur_ph = max(cur_ph, highs[idx])
        cur_pl = min(cur_pl, lows[idx])

    for i, bar in enumerate(bars[:-1]):
        entry_px = (bar.high + bar.low + 2.0 * bar.close) / 4.0
        vol_factor = float(np.clip(bar.volume / median_vol, 0.3, 3.0))
        oi_factor = oi_weight_by_ts.get(bar.time, 1.0)
        buy_ratio = (bar.taker_buy_volume / bar.volume) if bar.volume > 0 else 0.5
        long_tilt = float(np.clip(0.75 + buy_ratio * 0.5, 0.65, 1.35))
        short_tilt = float(np.clip(1.25 - buy_ratio * 0.5, 0.65, 1.35))
        base_w = vol_factor * oi_factor * float(recency_weights[i])

        pre_max_after = pre_win_high_after[i]
        pre_min_after = pre_win_low_after[i]
        post_win_h = win_high if i < win_start else in_win_high_after[i]
        post_win_l = win_low if i < win_start else in_win_low_after[i]

        for lev, lev_w, _ in tiers:
            move = max(0.005, (1.0 / lev) - MAINT_MARGIN)

            short_liq_px = entry_px * (1.0 + move)
            if min_px <= short_liq_px <= max_px:
                raw_w = base_w * lev_w * short_tilt
                unswept_ref_total += raw_w
                # Fresh before recent window AND pierced inside recent window
                if pre_max_after < short_liq_px <= post_win_h:
                    b_idx = int(np.searchsorted(bin_edges, short_liq_px, side="right") - 1)
                    if 0 <= b_idx < eff_bins:
                        swept_short_bins[b_idx] += raw_w

            long_liq_px = entry_px * (1.0 - move)
            if min_px <= long_liq_px <= max_px:
                raw_w = base_w * lev_w * long_tilt
                unswept_ref_total += raw_w
                if post_win_l <= long_liq_px < pre_min_after:
                    b_idx = int(np.searchsorted(bin_edges, long_liq_px, side="right") - 1)
                    if 0 <= b_idx < eff_bins:
                        swept_long_bins[b_idx] += raw_w

    swept_short_w = float(swept_short_bins.sum())
    swept_long_w = float(swept_long_bins.sum())
    if unswept_ref_total <= 0 or (swept_short_w <= 0 and swept_long_w <= 0):
        return SweptLiquiditySummary(window_bars=w_bars)

    effective_pool = total_oi_usd * (0.36 if interval == "15m" else 0.48)
    round_dp = 8 if current_price < 0.01 else 6 if current_price < 1 else 4 if current_price < 100 else 2
    peak_short_px = (
        round(float(bin_centers[int(np.argmax(swept_short_bins))]), round_dp)
        if swept_short_w > 0
        else None
    )
    peak_long_px = (
        round(float(bin_centers[int(np.argmax(swept_long_bins))]), round_dp)
        if swept_long_w > 0
        else None
    )
    return SweptLiquiditySummary(
        window_bars=w_bars,
        swept_short_usd=round((swept_short_w / unswept_ref_total) * effective_pool, 0),
        swept_long_usd=round((swept_long_w / unswept_ref_total) * effective_pool, 0),
        peak_short_swept_price=peak_short_px,
        peak_long_swept_price=peak_long_px,
    )
