"""Microstructure feature engineering, orderbook liquidity vacuum, and regime classification."""

from __future__ import annotations

import numpy as np

from app.models.schemas import (
    CandleBar,
    DerivativesRegime,
    LiquidationCluster,
    OrderbookWallSummary,
    QuantFeatures,
    VenueSnapshot,
)


def summarize_orderbook(orderbook: dict | None, current_price: float) -> OrderbookWallSummary:
    if not orderbook or current_price <= 0:
        return OrderbookWallSummary(
            bid_depth_1pct_usd=0.0,
            ask_depth_1pct_usd=0.0,
            bid_depth_2pct_usd=0.0,
            ask_depth_2pct_usd=0.0,
            ask_vacuum_ratio=1.0,
        )

    bids = orderbook.get("bids", [])
    asks = orderbook.get("asks", [])

    bid_1, bid_2 = 0.0, 0.0
    ask_1, ask_2 = 0.0, 0.0
    best_bid_wall = (None, 0.0)
    best_ask_wall = (None, 0.0)

    for px, qty in bids:
        if px <= 0:
            continue
        dist = (current_price - px) / current_price
        usd = px * qty
        if dist <= 0.01:
            bid_1 += usd
        if dist <= 0.02:
            bid_2 += usd
            if usd > best_bid_wall[1]:
                best_bid_wall = (px, usd)

    for px, qty in asks:
        if px <= 0:
            continue
        dist = (px - current_price) / current_price
        usd = px * qty
        if dist <= 0.01:
            ask_1 += usd
        if dist <= 0.02:
            ask_2 += usd
            if usd > best_ask_wall[1]:
                best_ask_wall = (px, usd)

    ask_vacuum_ratio = (bid_1 / ask_1) if ask_1 > 0 else 1.0

    return OrderbookWallSummary(
        bid_depth_1pct_usd=round(bid_1, 0),
        ask_depth_1pct_usd=round(ask_1, 0),
        bid_depth_2pct_usd=round(bid_2, 0),
        ask_depth_2pct_usd=round(ask_2, 0),
        ask_vacuum_ratio=round(float(np.clip(ask_vacuum_ratio, 0.2, 5.0)), 2),
        nearest_ask_wall_price=best_ask_wall[0],
        nearest_ask_wall_usd=round(best_ask_wall[1], 0),
        nearest_bid_wall_price=best_bid_wall[0],
        nearest_bid_wall_usd=round(best_bid_wall[1], 0),
    )


def _compute_atr_pct(candles: list[CandleBar], period: int = 16) -> float:
    if len(candles) < period + 1:
        return 1.5
    trs: list[float] = []
    for i in range(1, len(candles)):
        c = candles[i]
        prev_close = candles[i - 1].close
        tr = max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close))
        trs.append(tr / max(prev_close, 1e-9))
    recent = trs[-period:]
    # 15m ATR scaled roughly to 4h (sqrt(16) = 4)
    return float(np.mean(recent) * 4.0 * 100.0)


def classify_regime(
    price_4h_pct: float,
    oi_4h_pct: float,
    funding_z: float,
    weighted_funding_pct: float,
    cvd_slope: float,
) -> DerivativesRegime:
    """Classify derivatives positioning regime from OI x Price x Funding x CVD."""
    if oi_4h_pct >= 2.0:
        if (weighted_funding_pct < -0.004 or funding_z < -0.9) and price_4h_pct > -1.0 and cvd_slope >= -0.1:
            return DerivativesRegime.TRAPPED_SHORTS
        if (weighted_funding_pct > 0.015 or funding_z > 0.9) and price_4h_pct < 1.2:
            return DerivativesRegime.CROWDED_LONGS
        if price_4h_pct >= 1.2:
            return DerivativesRegime.ORGANIC_UPTREND
        if price_4h_pct <= -1.2:
            return DerivativesRegime.ORGANIC_DOWNTREND
    elif oi_4h_pct <= -2.0:
        if price_4h_pct >= 1.0:
            return DerivativesRegime.SHORT_COVER_RALLY
        if price_4h_pct <= -1.0:
            return DerivativesRegime.LONG_FLUSH

    if weighted_funding_pct < -0.01 or funding_z < -1.4:
        return DerivativesRegime.TRAPPED_SHORTS
    if weighted_funding_pct > 0.025 or funding_z > 1.4:
        return DerivativesRegime.CROWDED_LONGS

    return DerivativesRegime.BALANCED_CHOP


def extract_quant_features(
    venues: list[VenueSnapshot],
    candles: list[CandleBar],
    oi_history: list[dict],
    funding_history: list[dict],
    ls_ratios: dict,
    clusters: list[LiquidationCluster],
) -> QuantFeatures:
    total_oi = sum(v.open_interest_usd for v in venues)
    if total_oi <= 0:
        total_oi = 1.0

    # OI-weighted funding & basis across all active venues (skip venues with missing/None funding)
    valid_funding = [v for v in venues if v.funding_rate_8h_pct is not None]
    funding_oi = sum(v.open_interest_usd for v in valid_funding)
    if valid_funding and funding_oi > 0:
        weighted_funding = (
            sum((v.funding_rate_8h_pct or 0.0) * v.open_interest_usd for v in valid_funding) / funding_oi
        )
    elif valid_funding:
        weighted_funding = float(np.mean([v.funding_rate_8h_pct or 0.0 for v in valid_funding]))
    else:
        weighted_funding = 0.0

    avg_basis = sum(v.basis_bps * v.open_interest_usd for v in venues) / total_oi

    funding_vals = [v.funding_rate_8h_pct for v in valid_funding if v.funding_rate_8h_pct is not None]
    funding_disp_bps = (max(funding_vals) - min(funding_vals)) * 100.0 if len(funding_vals) >= 2 else 0.0

    # Price returns from 15m candles (4 bars = 1h, 16 bars = 4h, 96 bars = 24h)
    price = candles[-1].close if candles else venues[0].mark_price

    def _ret(bars_back: int) -> float:
        if len(candles) <= bars_back:
            return 0.0
        ref = candles[-1 - bars_back].close
        return ((price - ref) / ref) * 100.0 if ref > 0 else 0.0

    p_1h = _ret(4)
    p_4h = _ret(16)
    p_24h = _ret(96)

    # OI deltas from 15m OI history
    def _oi_ret(bars_back: int) -> float:
        if len(oi_history) <= bars_back:
            return 0.0
        cur = oi_history[-1]["oi_usd"]
        ref = oi_history[-1 - bars_back]["oi_usd"]
        return ((cur - ref) / ref) * 100.0 if ref > 0 else 0.0

    oi_1h = _oi_ret(4)
    oi_4h = _oi_ret(16)
    oi_24h = _oi_ret(min(96, len(oi_history) - 1)) if len(oi_history) > 1 else 0.0

    # Funding z-score vs trailing funding history
    hist_f = [float(x["funding_pct"]) for x in funding_history] if funding_history else [weighted_funding]
    f_mean = float(np.mean(hist_f))
    f_std = max(float(np.std(hist_f)), 0.004)
    funding_z = float(np.clip((weighted_funding - f_mean) / f_std, -4.0, 4.0))

    # Taker buy/sell & 4h CVD slope
    taker_list = ls_ratios.get("taker", [])
    if taker_list:
        recent_taker = [float(x.get("buySellRatio", 1.0)) for x in taker_list[-4:]]
        taker_ratio = float(np.mean(recent_taker))
    else:
        recent_bars = candles[-4:] if len(candles) >= 4 else candles
        buy_sum = sum(b.taker_buy_volume for b in recent_bars)
        tot_sum = sum(b.volume for b in recent_bars)
        sell_sum = max(1e-9, tot_sum - buy_sum)
        taker_ratio = buy_sum / sell_sum if tot_sum > 0 else 1.0

    cvd_bars = candles[-16:] if len(candles) >= 16 else candles
    tot_vol_4h = sum(b.volume for b in cvd_bars) or 1.0
    net_cvd_4h = sum(b.cvd_delta for b in cvd_bars)
    cvd_slope = float(np.clip(net_cvd_4h / tot_vol_4h, -1.0, 1.0))

    # Top Trader vs Global Retail L/S Divergence (symmetric log-ratio)
    top_list = ls_ratios.get("top", [])
    glob_list = ls_ratios.get("global", [])
    top_ls = float(top_list[-1].get("longShortRatio", 1.0)) if top_list else 1.0
    glob_ls = float(glob_list[-1].get("longShortRatio", 1.0)) if glob_list else 1.0
    divergence = round(float(np.log(max(top_ls, 1e-4) / max(glob_ls, 1e-4))), 3)

    # Nearest high-intensity liquidation clusters above & below
    short_clusters = [c for c in clusters if c.side == "short_liq" and c.intensity >= 0.30]
    long_clusters = [c for c in clusters if c.side == "long_liq" and c.intensity >= 0.30]
    short_clusters.sort(key=lambda c: c.distance_pct)
    long_clusters.sort(key=lambda c: abs(c.distance_pct))

    nearest_short = short_clusters[0] if short_clusters else None
    nearest_long = long_clusters[0] if long_clusters else None

    atr_4h_pct = _compute_atr_pct(candles)
    regime = classify_regime(p_4h, oi_4h, funding_z, weighted_funding, cvd_slope)

    return QuantFeatures(
        price=price,
        price_change_1h_pct=round(p_1h, 2),
        price_change_4h_pct=round(p_4h, 2),
        price_change_24h_pct=round(p_24h, 2),
        oi_total_usd=round(sum(v.open_interest_usd for v in venues), 0),
        oi_change_1h_pct=round(oi_1h, 2),
        oi_change_4h_pct=round(oi_4h, 2),
        oi_change_24h_pct=round(oi_24h, 2),
        weighted_funding_8h_pct=round(weighted_funding, 5),
        funding_zscore=round(funding_z, 2),
        funding_dispersion_bps=round(funding_disp_bps, 2),
        avg_basis_bps=round(avg_basis, 2),
        taker_buy_sell_ratio_1h=round(taker_ratio, 3),
        cvd_4h_slope=round(cvd_slope, 3),
        top_trader_ls_ratio=round(top_ls, 3),
        global_ls_ratio=round(glob_ls, 3),
        retail_vs_whale_divergence=divergence,
        nearest_short_cluster_pct=nearest_short.distance_pct if nearest_short else None,
        nearest_short_cluster_usd=nearest_short.estimated_usd if nearest_short else 0.0,
        nearest_long_cluster_pct=nearest_long.distance_pct if nearest_long else None,
        nearest_long_cluster_usd=nearest_long.estimated_usd if nearest_long else 0.0,
        atr_4h_pct=round(atr_4h_pct, 2),
        regime=regime,
    )
