"""Composite Short-Squeeze and Long-Squeeze Probability Scoring Engine."""

from __future__ import annotations

import numpy as np

from app.models.schemas import OrderbookWallSummary, QuantFeatures, SqueezeScoreBreakdown


def compute_squeeze_scores(
    features: QuantFeatures,
    orderbook: OrderbookWallSummary,
) -> tuple[float, float, SqueezeScoreBreakdown, SqueezeScoreBreakdown]:
    """Compute transparent 0-100 Short Squeeze (upside) & Long Squeeze (downside) scores.

    Component Weights (total max = 100):
      1. Funding Crowding (0..26)       : Negative funding & negative Z-score fuel short squeezes.
      2. OI Buildup Pressure (0..22)    : Surging OI without resolving direction stores kinetic energy.
      3. Taker / CVD Absorption (0..18) : Buyers absorbing passive shorts (or sellers absorbing longs).
      4. Cluster Proximity Fuel (0..16) : Fresh liquidation clusters sitting within 1-2.5x ATR (OI-normalized).
      5. Orderbook Vacuum (0..10)       : Thin opposing liquidity makes squeezes violent.
      6. Cross-Venue Divergence (0..8)  : Funding dispersion + whale vs retail positioning gap.
    """
    oi_denom = max(features.oi_total_usd, 1.0)

    # --- SHORT SQUEEZE (Upside Cascade) ---
    neg_fund_mag = max(0.0, -features.weighted_funding_8h_pct) / 0.030
    neg_z = max(0.0, -features.funding_zscore) / 2.2
    short_funding = float(np.clip((0.55 * neg_fund_mag + 0.45 * neg_z) * 26.0, 0.0, 26.0))

    oi_surge = max(0.0, features.oi_change_4h_pct) / 6.0
    oi_1h_boost = max(0.0, features.oi_change_1h_pct) / 2.5
    price_resilience = 1.0 if features.price_change_4h_pct > -1.5 else 0.45
    short_oi = float(np.clip((0.65 * oi_surge + 0.35 * oi_1h_boost) * price_resilience * 22.0, 0.0, 22.0))

    taker_bull = max(0.0, features.taker_buy_sell_ratio_1h - 0.92) / 0.30
    cvd_bull = max(0.0, features.cvd_4h_slope + 0.03) / 0.25
    short_cvd = float(np.clip((0.6 * taker_bull + 0.4 * cvd_bull) * 18.0, 0.0, 18.0))

    if features.nearest_short_cluster_pct is not None:
        atr = max(features.atr_4h_pct, 0.8)
        prox_ratio = max(0.0, 1.0 - (abs(features.nearest_short_cluster_pct) / (atr * 2.5)))
        oi_share = features.nearest_short_cluster_usd / oi_denom
        size_bonus = float(np.clip(oi_share / 0.035, 0.25, 1.0))
        short_cluster = float(np.clip(prox_ratio * size_bonus * 16.0, 0.0, 16.0))
    else:
        short_cluster = 0.0

    short_ob = float(np.clip((orderbook.ask_vacuum_ratio - 0.85) / 1.35 * 10.0, 0.0, 10.0))

    disp_norm = float(np.clip(features.funding_dispersion_bps / 2.5, 0.0, 1.0))
    whale_bull = float(np.clip(max(0.0, features.retail_vs_whale_divergence) / 0.45, 0.0, 1.0))
    short_div = float(np.clip((0.55 * disp_norm + 0.45 * whale_bull) * 8.0, 0.0, 8.0))

    short_total = round(short_funding + short_oi + short_cvd + short_cluster + short_ob + short_div, 1)

    # --- LONG SQUEEZE (Downside Flush) ---
    pos_fund_mag = max(0.0, features.weighted_funding_8h_pct - 0.008) / 0.035
    pos_z = max(0.0, features.funding_zscore) / 2.2
    long_funding = float(np.clip((0.55 * pos_fund_mag + 0.45 * pos_z) * 26.0, 0.0, 26.0))

    price_stall = 1.0 if features.price_change_4h_pct < 1.5 else 0.50
    long_oi = float(np.clip((0.65 * oi_surge + 0.35 * oi_1h_boost) * price_stall * 22.0, 0.0, 22.0))

    taker_bear = max(0.0, 1.08 - features.taker_buy_sell_ratio_1h) / 0.30
    cvd_bear = max(0.0, -features.cvd_4h_slope + 0.03) / 0.25
    long_cvd = float(np.clip((0.6 * taker_bear + 0.4 * cvd_bear) * 18.0, 0.0, 18.0))

    if features.nearest_long_cluster_pct is not None:
        atr = max(features.atr_4h_pct, 0.8)
        prox_ratio = max(0.0, 1.0 - (abs(features.nearest_long_cluster_pct) / (atr * 2.5)))
        oi_share = features.nearest_long_cluster_usd / oi_denom
        size_bonus = float(np.clip(oi_share / 0.035, 0.25, 1.0))
        long_cluster = float(np.clip(prox_ratio * size_bonus * 16.0, 0.0, 16.0))
    else:
        long_cluster = 0.0

    bid_vacuum = 1.0 / max(orderbook.ask_vacuum_ratio, 0.2)
    long_ob = float(np.clip((bid_vacuum - 0.85) / 1.35 * 10.0, 0.0, 10.0))

    whale_bear = float(np.clip(max(0.0, -features.retail_vs_whale_divergence) / 0.45, 0.0, 1.0))
    long_div = float(np.clip((0.55 * disp_norm + 0.45 * whale_bear) * 8.0, 0.0, 8.0))

    long_total = round(long_funding + long_oi + long_cvd + long_cluster + long_ob + long_div, 1)

    return (
        min(100.0, short_total),
        min(100.0, long_total),
        SqueezeScoreBreakdown(
            funding_crowding=round(short_funding, 1),
            oi_buildup_pressure=round(short_oi, 1),
            taker_cvd_absorption=round(short_cvd, 1),
            cluster_proximity_fuel=round(short_cluster, 1),
            orderbook_vacuum=round(short_ob, 1),
            cross_venue_divergence=round(short_div, 1),
        ),
        SqueezeScoreBreakdown(
            funding_crowding=round(long_funding, 1),
            oi_buildup_pressure=round(long_oi, 1),
            taker_cvd_absorption=round(long_cvd, 1),
            cluster_proximity_fuel=round(long_cluster, 1),
            orderbook_vacuum=round(long_ob, 1),
            cross_venue_divergence=round(long_div, 1),
        ),
    )
