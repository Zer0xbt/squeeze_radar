"""Historical Event-Study Backtester for SqueezeRadar signal validation."""

from __future__ import annotations

from bisect import bisect_right
import numpy as np

from app.models.schemas import BacktestTradeSample, CandleBar, EventBacktestResult

ROUND_TRIP_FEE_PCT = 0.10  # 10 bps round-trip taker fee + slippage estimate


def run_squeeze_event_backtest(
    symbol: str,
    candles_1h: list[CandleBar],
    oi_hist_1h: list[dict],
    funding_hist: list[dict],
    direction: str = "SHORT_SQUEEZE",
    score_threshold: float = 40.0,
    lookback_days: int = 20,
) -> EventBacktestResult:
    """Run a strictly causal historical event study over 1h bars (net of 10 bps fees).

    At each bar t (with trailing history and non-overlapping 12h forward window):
    - Compute causal 3-factor proxy score using ONLY data <= t:
      trailing 24-settlement funding z-score, 4h OI delta, and 4h taker CVD imbalance.
    - Enforce 12-bar cooldown so forward 12h evaluation windows never overlap.
    - Compare against unconditional baseline return probability over the exact same window.
    """
    if len(candles_1h) < 60:
        return EventBacktestResult(
            symbol=symbol,
            lookback_days=lookback_days,
            score_threshold=score_threshold,
            direction="SHORT_SQUEEZE" if direction == "SHORT_SQUEEZE" else "LONG_SQUEEZE",
            total_signals=0,
            hit_rate_4h_pct=0.0,
            hit_rate_12h_pct=0.0,
            avg_return_4h_pct=0.0,
            avg_return_12h_pct=0.0,
            avg_mfe_12h_pct=0.0,
            avg_mae_12h_pct=0.0,
            profit_factor=0.0,
            baseline_win_rate_pct=50.0,
            edge_over_baseline_pct=0.0,
            samples=[],
        )

    oi_sorted = sorted(oi_hist_1h, key=lambda x: x["time"])
    oi_times = [int(x["time"]) for x in oi_sorted]

    fund_sorted = sorted(funding_hist, key=lambda x: x["time"])
    fund_times = [int(x["time"]) for x in fund_sorted]

    def _oi_at(ts: int) -> float:
        idx = bisect_right(oi_times, ts) - 1
        return float(oi_sorted[idx]["oi_usd"]) if idx >= 0 else 0.0

    oi_series = [_oi_at(b.time) for b in candles_1h]

    is_short = direction == "SHORT_SQUEEZE"
    samples: list[BacktestTradeSample] = []
    baseline_hits = 0
    baseline_total = 0
    last_signal_idx = -99

    start_idx = 24
    end_idx = len(candles_1h) - 13

    for t in range(start_idx, end_idx):
        entry = candles_1h[t].close
        ret_12h_raw = ((candles_1h[t + 12].close - entry) / entry) * 100.0
        dir_ret_12h = (ret_12h_raw if is_short else -ret_12h_raw) - ROUND_TRIP_FEE_PCT
        baseline_total += 1
        if dir_ret_12h > 0:
            baseline_hits += 1

        # Look up trailing 24 distinct funding settlements <= bar timestamp
        f_idx = bisect_right(fund_times, candles_1h[t].time)
        f_slice = [float(x["funding_pct"]) for x in fund_sorted[max(0, f_idx - 24) : f_idx]]
        f_cur = f_slice[-1] if f_slice else 0.0
        f_mean = float(np.mean(f_slice)) if f_slice else 0.0
        f_std = max(float(np.std(f_slice)), 0.004) if len(f_slice) >= 2 else 0.004
        f_z = (f_cur - f_mean) / f_std

        oi_now = oi_series[t]
        oi_4h_ago = oi_series[t - 4]
        oi_4h_pct = ((oi_now - oi_4h_ago) / oi_4h_ago * 100.0) if oi_4h_ago > 0 else 0.0

        recent_4 = candles_1h[t - 3 : t + 1]
        tot_v = sum(b.volume for b in recent_4) or 1.0
        cvd_4 = sum(b.cvd_delta for b in recent_4) / tot_v

        p_4h = ((entry - candles_1h[t - 4].close) / candles_1h[t - 4].close) * 100.0

        if is_short:
            f_pts = np.clip((max(0.0, -f_cur) / 0.025 * 0.55 + max(0.0, -f_z) / 2.0 * 0.45) * 38.0, 0.0, 38.0)
            oi_pts = np.clip((max(0.0, oi_4h_pct) / 4.5) * (1.0 if p_4h > -2.0 else 0.5) * 32.0, 0.0, 32.0)
            cvd_pts = np.clip(((cvd_4 + 0.05) / 0.25) * 30.0, 0.0, 30.0)
        else:
            f_pts = np.clip((max(0.0, f_cur - 0.006) / 0.03 * 0.55 + max(0.0, f_z) / 2.0 * 0.45) * 38.0, 0.0, 38.0)
            oi_pts = np.clip((max(0.0, oi_4h_pct) / 4.5) * (1.0 if p_4h < 2.0 else 0.5) * 32.0, 0.0, 32.0)
            cvd_pts = np.clip(((-cvd_4 + 0.05) / 0.25) * 30.0, 0.0, 30.0)

        score = float(round(f_pts + oi_pts + cvd_pts, 1))
        # 12-bar cooldown prevents overlapping 12h evaluation windows
        if score >= score_threshold and (t - last_signal_idx) >= 12:
            last_signal_idx = t
            fwd_4 = candles_1h[t + 4].close
            fwd_12 = candles_1h[t + 12].close
            ret_4 = ((fwd_4 - entry) / entry) * 100.0
            ret_12 = ((fwd_12 - entry) / entry) * 100.0
            fwd_bars = candles_1h[t + 1 : t + 13]
            max_h = max(b.high for b in fwd_bars)
            min_l = min(b.low for b in fwd_bars)

            if is_short:
                mfe = max(0.0, ((max_h - entry) / entry) * 100.0 - ROUND_TRIP_FEE_PCT)
                mae = ((min_l - entry) / entry) * 100.0 - ROUND_TRIP_FEE_PCT
                dir_4 = ret_4 - ROUND_TRIP_FEE_PCT
                dir_12 = ret_12 - ROUND_TRIP_FEE_PCT
            else:
                mfe = max(0.0, ((entry - min_l) / entry) * 100.0 - ROUND_TRIP_FEE_PCT)
                mae = ((entry - max_h) / entry) * 100.0 - ROUND_TRIP_FEE_PCT
                dir_4 = -ret_4 - ROUND_TRIP_FEE_PCT
                dir_12 = -ret_12 - ROUND_TRIP_FEE_PCT

            samples.append(
                BacktestTradeSample(
                    timestamp=candles_1h[t].time,
                    entry_price=round(entry, 8 if entry < 0.01 else 6 if entry < 1 else 2),
                    squeeze_score=score,
                    direction="SHORT_SQUEEZE" if is_short else "LONG_SQUEEZE",
                    return_4h_pct=round(dir_4, 2),
                    return_12h_pct=round(dir_12, 2),
                    max_favorable_12h_pct=round(mfe, 2),
                    max_adverse_12h_pct=round(mae, 2),
                    hit=dir_12 > 0,
                )
            )

    baseline_win = (baseline_hits / baseline_total * 100.0) if baseline_total > 0 else 50.0
    if not samples:
        return EventBacktestResult(
            symbol=symbol,
            lookback_days=lookback_days,
            score_threshold=score_threshold,
            direction="SHORT_SQUEEZE" if is_short else "LONG_SQUEEZE",
            total_signals=0,
            hit_rate_4h_pct=0.0,
            hit_rate_12h_pct=0.0,
            avg_return_4h_pct=0.0,
            avg_return_12h_pct=0.0,
            avg_mfe_12h_pct=0.0,
            avg_mae_12h_pct=0.0,
            profit_factor=0.0,
            baseline_win_rate_pct=round(baseline_win, 1),
            edge_over_baseline_pct=0.0,
            samples=[],
        )

    hit_4 = sum(1 for s in samples if s.return_4h_pct > 0) / len(samples) * 100.0
    hit_12 = sum(1 for s in samples if s.return_12h_pct > 0) / len(samples) * 100.0
    gross_win = sum(s.return_12h_pct for s in samples if s.return_12h_pct > 0)
    gross_loss = abs(sum(s.return_12h_pct for s in samples if s.return_12h_pct < 0))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (9.99 if gross_win > 0 else 0.0)

    return EventBacktestResult(
        symbol=symbol,
        lookback_days=lookback_days,
        score_threshold=score_threshold,
        direction="SHORT_SQUEEZE" if is_short else "LONG_SQUEEZE",
        total_signals=len(samples),
        hit_rate_4h_pct=round(hit_4, 1),
        hit_rate_12h_pct=round(hit_12, 1),
        avg_return_4h_pct=round(float(np.mean([s.return_4h_pct for s in samples])), 2),
        avg_return_12h_pct=round(float(np.mean([s.return_12h_pct for s in samples])), 2),
        avg_mfe_12h_pct=round(float(np.mean([s.max_favorable_12h_pct for s in samples])), 2),
        avg_mae_12h_pct=round(float(np.mean([s.max_adverse_12h_pct for s in samples])), 2),
        profit_factor=round(float(min(pf, 9.99)), 2),
        baseline_win_rate_pct=round(baseline_win, 1),
        edge_over_baseline_pct=round(hit_12 - baseline_win, 1),
        samples=list(reversed(samples[-15:])),
    )
