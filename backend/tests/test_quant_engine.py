"""Unit tests for Liquidation Cluster Estimator, Exchange Normalization, Scoring, Backtester, and AI."""

import httpx

from app.models.schemas import CandleBar, DerivativesRegime, VenueSnapshot
from app.services.ai.strategist import _deterministic_quant_thesis
from app.services.exchanges.binance import BinanceFuturesClient
from app.services.exchanges.bybit import BybitLinearClient, parse_bybit_liq_side
from app.services.quant.backtester import run_squeeze_event_backtest
from app.services.quant.features import extract_quant_features, summarize_orderbook
from app.services.quant.liquidation import estimate_liquidation_clusters
from app.services.quant.scorer import compute_squeeze_scores


def _make_candles(n: int = 120, start_price: float = 60000.0, trend: float = 0.0) -> list[CandleBar]:
    bars: list[CandleBar] = []
    px = start_price
    base_ts = 1700000000
    for i in range(n):
        px = px * (1.0 + trend + (0.002 if i % 2 == 0 else -0.0018))
        bars.append(
            CandleBar(
                time=base_ts + i * 900,
                open=px * 0.999,
                high=px * 1.003,
                low=px * 0.997,
                close=px,
                volume=10_000_000.0,
                taker_buy_volume=6_200_000.0,
                cvd_delta=2_400_000.0,
            )
        )
    return bars


def test_liquidation_clusters_respect_sides_and_swept_decay():
    candles = _make_candles(140, start_price=60000.0, trend=0.0)
    price = candles[-1].close
    clusters = estimate_liquidation_clusters(candles, current_price=price, total_oi_usd=5_000_000_000.0)
    assert len(clusters) > 0
    for c in clusters:
        if c.side == "short_liq":
            assert c.price > price
            assert c.distance_pct > 0
        else:
            assert c.price < price
            assert c.distance_pct < 0
        assert 0.0 <= c.intensity <= 1.0
        assert c.estimated_usd > 0


def test_trapped_shorts_scores_higher_on_short_squeeze():
    candles = _make_candles(120, start_price=60000.0, trend=0.0005)
    price = candles[-1].close
    venues = [
        VenueSnapshot(
            venue="binance",
            symbol="BTCUSDT",
            mark_price=price,
            index_price=price * 1.001,
            funding_rate_8h_pct=-0.028,
            open_interest_usd=4_000_000_000,
            volume_24h_usd=12_000_000_000,
            basis_bps=-10.0,
        ),
        VenueSnapshot(
            venue="bybit",
            symbol="BTCUSDT",
            mark_price=price,
            index_price=price * 1.001,
            funding_rate_8h_pct=-0.032,
            open_interest_usd=2_500_000_000,
            volume_24h_usd=7_000_000_000,
            basis_bps=-12.0,
        ),
    ]
    oi_hist = [{"time": c.time, "oi_usd": 6_000_000_000 * (1.0 + 0.003 * max(0, i - 100))} for i, c in enumerate(candles)]
    fund_hist = [{"time": c.time, "funding_pct": 0.005} for c in candles[:40]]
    ls_ratios = {
        "top": [{"longShortRatio": "1.95"}],
        "global": [{"longShortRatio": "1.15"}],
        "taker": [{"buySellRatio": "1.18"}],
    }
    clusters = estimate_liquidation_clusters(candles, price, 6_500_000_000.0, oi_hist)
    ob = summarize_orderbook(
        {
            "bids": [[price * 0.996, 120.0], [price * 0.992, 150.0]],
            "asks": [[price * 1.004, 35.0], [price * 1.008, 40.0]],
        },
        price,
    )
    features = extract_quant_features(venues, candles, oi_hist, fund_hist, ls_ratios, clusters)
    short_score, long_score, _, _ = compute_squeeze_scores(features, ob)

    assert features.regime == DerivativesRegime.TRAPPED_SHORTS
    assert short_score > long_score + 20.0
    assert short_score >= 55.0
    assert ob.ask_vacuum_ratio > 1.5


def test_event_backtester_produces_valid_metrics():
    candles = _make_candles(200, start_price=100.0, trend=0.001)
    oi_hist = [{"time": c.time, "oi_usd": 100_000_000 * (1.0 + 0.002 * i)} for i, c in enumerate(candles)]
    fund_hist = [{"time": c.time, "funding_pct": -0.02 if i % 15 == 0 else 0.002} for i, c in enumerate(candles)]
    res = run_squeeze_event_backtest(
        symbol="TESTUSDT",
        candles_1h=candles,
        oi_hist_1h=oi_hist,
        funding_hist=fund_hist,
        direction="SHORT_SQUEEZE",
        score_threshold=35.0,
        lookback_days=8,
    )
    assert res.symbol == "TESTUSDT"
    assert res.total_signals >= 1
    assert 0.0 <= res.hit_rate_12h_pct <= 100.0


def test_bybit_liquidation_side_mapping():
    # Bybit v5 allLiquidation S="Buy" is a liquidated LONG position; S="Sell" is a liquidated SHORT position
    assert parse_bybit_liq_side("Buy") == "LONG_LIQ"
    assert parse_bybit_liq_side("Sell") == "SHORT_LIQ"


def test_4h_and_1h_funding_interval_normalization():
    client = httpx.AsyncClient()
    bn = BinanceFuturesClient(client)
    bn._funding_intervals = {"ALT4HUSDT": 4.0, "ALT1HUSDT": 1.0}
    assert round(bn._norm_8h(0.0001, "ALT4HUSDT"), 6) == 0.02  # 0.01% * 2 = 0.02% per 8h
    assert round(bn._norm_8h(0.0001, "ALT1HUSDT"), 6) == 0.08  # 0.01% * 8 = 0.08% per 8h

    bb = BybitLinearClient(client)
    bb._funding_intervals = {"ALT4HUSDT": 4.0}
    assert round(bb._norm_8h(-0.0002, "ALT4HUSDT"), 6) == -0.04


def test_okx_missing_funding_excluded_from_averages_and_dispersion():
    candles = _make_candles(100, start_price=100.0)
    price = candles[-1].close
    venues = [
        VenueSnapshot(
            venue="binance",
            symbol="SOLUSDT",
            mark_price=price,
            index_price=price,
            funding_rate_8h_pct=0.02,
            open_interest_usd=1_000_000_000,
            volume_24h_usd=2_000_000_000,
            basis_bps=0.0,
        ),
        VenueSnapshot(
            venue="okx",
            symbol="SOL-USDT-SWAP",
            mark_price=price,
            index_price=price,
            funding_rate_8h_pct=None,  # Missing/failed funding fetch must NOT be treated as 0.0
            open_interest_usd=1_000_000_000,
            volume_24h_usd=1_000_000_000,
            basis_bps=0.0,
        ),
    ]
    clusters = estimate_liquidation_clusters(candles, price, 2_000_000_000.0)
    feats = extract_quant_features(venues, candles, [], [], {}, clusters)
    assert feats.weighted_funding_8h_pct == 0.02
    assert feats.funding_dispersion_bps == 0.0


def test_neutral_ai_playbook_has_no_broken_neutral_side_copy():
    from app.models.schemas import AssetDetailResponse

    candles = _make_candles(100, start_price=50000.0)
    price = candles[-1].close
    venues = [
        VenueSnapshot(
            venue="binance",
            symbol="BTCUSDT",
            mark_price=price,
            index_price=price,
            funding_rate_8h_pct=0.005,
            open_interest_usd=5_000_000_000,
            volume_24h_usd=10_000_000_000,
            basis_bps=0.0,
        )
    ]
    clusters = estimate_liquidation_clusters(candles, price, 5_000_000_000.0)
    ob = summarize_orderbook({"bids": [[price * 0.995, 50.0]], "asks": [[price * 1.005, 50.0]]}, price)
    feats = extract_quant_features(venues, candles, [], [], {}, clusters)
    s_score, l_score, bs, bl = compute_squeeze_scores(feats, ob)

    detail = AssetDetailResponse(
        base="BTC",
        symbol="BTCUSDT",
        updated_at=1700000000,
        short_squeeze_score=s_score,
        long_squeeze_score=l_score,
        dominant_bias="NEUTRAL",
        breakdown_short=bs,
        breakdown_long=bl,
        features=feats,
        venues=venues,
        orderbook=ob,
        clusters=clusters,
        candles=candles,
        oi_history=[],
        funding_history=[],
        recent_liquidations=[],
    )
    thesis = _deterministic_quant_thesis(detail, None)
    joined = " ".join(thesis.execution_playbook).lower()
    assert "neutral side" not in joined
    assert "stand aside" in joined


def test_dynamic_scaled_symbol_registration_and_tier1_volume():
    from app.services.exchanges.aggregator import _tier1_fast_score
    from app.services.exchanges.symbols import base_from_venue_symbol, get_spec, register_binance_symbol

    b1 = register_binance_symbol("1000SATSUSDT")
    assert b1 == "SATS"
    spec1 = get_spec("SATS")
    assert spec1.binance == "1000SATSUSDT"
    assert spec1.binance_scale == 1000.0
    assert base_from_venue_symbol("1000SATSUSDT") == "SATS"

    b2 = register_binance_symbol("1000000MOGUSDT")
    assert b2 == "MOG"
    spec2 = get_spec("MOG")
    assert spec2.binance == "1000000MOGUSDT"
    assert spec2.binance_scale == 1_000_000.0
    assert base_from_venue_symbol("1000000MOGUSDT") == "MOG"

    row_a = _tier1_fast_score(
        [
            VenueSnapshot(
                venue="binance",
                symbol="1000SATSUSDT",
                mark_price=0.00025,
                index_price=0.00025,
                funding_rate_8h_pct=-0.02,
                open_interest_usd=10_000_000,
                volume_24h_usd=85_000_000,
                basis_bps=-4.0,
            )
        ],
        "SATS",
        1796000000,
    )
    row_b = _tier1_fast_score(
        [
            VenueSnapshot(
                venue="binance",
                symbol="BTCUSDT",
                mark_price=60000.0,
                index_price=60000.0,
                funding_rate_8h_pct=0.01,
                open_interest_usd=5_000_000_000,
                volume_24h_usd=12_000_000_000,
                basis_bps=1.0,
            )
        ],
        "BTC",
        1796000000,
    )
    assert row_a.is_deep_scored is False
    assert row_a.volume_24h_usd == 85_000_000
    ranked_by_vol = sorted([row_a, row_b], key=lambda r: r.volume_24h_usd, reverse=True)
    assert [r.base for r in ranked_by_vol] == ["BTC", "SATS"]


def test_strip_think_and_markdown_fences_for_deepseek_models():
    from app.services.ai.strategist import _strip_json_fences

    raw = '<think>internal chain of thought</think>\n```json\n{"headline": "Test"}\n```'
    assert _strip_json_fences(raw) == '{"headline": "Test"}'


def test_okx_funding_interval_normalization():
    from app.services.exchanges.okx import normalize_okx_funding_8h_pct

    # 8h settlement (28800000 ms) -> 1x
    assert round(normalize_okx_funding_8h_pct({
        "fundingRate": "0.0001",
        "fundingTime": "1796000000000",
        "nextFundingTime": "1796028800000",
    }), 6) == 0.01
    # 4h settlement (14400000 ms) -> 2x
    assert round(normalize_okx_funding_8h_pct({
        "fundingRate": "0.0001",
        "fundingTime": "1796000000000",
        "nextFundingTime": "1796014400000",
    }), 6) == 0.02
    # 1h settlement (3600000 ms) -> 8x
    assert round(normalize_okx_funding_8h_pct({
        "fundingRate": "0.0001",
        "fundingTime": "1796000000000",
        "nextFundingTime": "1796003600000",
    }), 6) == 0.08
    # Missing nextFundingTime defaults to 8h
    assert round(normalize_okx_funding_8h_pct({"fundingRate": "0.0001"}), 6) == 0.01


def test_swept_liquidity_shrinks_effective_pool_usd():
    # Identical entry bars in tight range
    base_bars = [
        CandleBar(
            time=1700000000 + i * 900,
            open=100.0,
            high=100.2,
            low=99.8,
            close=100.0,
            volume=1_000_000.0,
            taker_buy_volume=500_000.0,
            cvd_delta=0.0,
        )
        for i in range(40)
    ]
    # Unswept market vs wide-wick sweep bars before final bar
    fresh_bars = [*base_bars, base_bars[-1]]
    swept_prefix = [*base_bars[:-1], CandleBar(
        time=1700000000 + 39 * 900,
        open=100.0,
        high=118.0,
        low=82.0,
        close=100.0,
        volume=1_000_000.0,
        taker_buy_volume=500_000.0,
        cvd_delta=0.0,
    )]
    swept_bars = [*swept_prefix, base_bars[-1]]

    fresh_clusters = estimate_liquidation_clusters(fresh_bars, current_price=100.0, total_oi_usd=100_000_000.0)
    swept_clusters = estimate_liquidation_clusters(swept_bars, current_price=100.0, total_oi_usd=100_000_000.0)

    fresh_total = sum(c.estimated_usd for c in fresh_clusters)
    swept_total = sum(c.estimated_usd for c in swept_clusters)
    assert fresh_total > 0 and swept_total > 0
    assert swept_total < fresh_total * 0.5


def test_estimate_recent_swept_liquidations_detects_breakout_squeeze():
    from app.services.quant.liquidation import estimate_recent_swept_liquidations

    # Sideways base around $0.024 followed by an upside squeeze blast through $0.02617 -> $0.02811
    bars = [
        CandleBar(
            time=1700000000 + i * 900,
            open=0.0240,
            high=0.0241,
            low=0.02395,
            close=0.0240,
            volume=500_000.0,
            taker_buy_volume=250_000.0,
            cvd_delta=0.0,
        )
        for i in range(40)
    ]
    bars.append(
        CandleBar(
            time=1700000000 + 40 * 900,
            open=0.0241,
            high=0.0285,
            low=0.0240,
            close=0.0281,
            volume=4_000_000.0,
            taker_buy_volume=3_200_000.0,
            cvd_delta=2_400_000.0,
        )
    )
    summary = estimate_recent_swept_liquidations(
        bars, current_price=0.0281, total_oi_usd=10_000_000.0, interval="15m", recent_bars=4
    )
    assert summary.swept_short_usd > 0
    assert summary.peak_short_swept_price is not None
    assert 0.0241 < summary.peak_short_swept_price <= 0.0285
    assert summary.swept_long_usd == 0.0


def test_next_gainer_score_favors_pre_breakout_over_exhausted_pump():
    from app.services.exchanges.aggregator import compute_next_gainer_score

    coiled = compute_next_gainer_score(
        short_score=74.0,
        price_change_24h_pct=4.5,
        weighted_funding_8h_pct=-0.025,
        oi_change_4h_pct=4.0,
        avg_basis_bps=-8.0,
        volume_24h_usd=80_000_000.0,
        taker_ratio=1.25,
        cvd_slope=0.3,
    )
    already_pumped = compute_next_gainer_score(
        short_score=74.0,
        price_change_24h_pct=35.0,
        weighted_funding_8h_pct=-0.025,
        oi_change_4h_pct=4.0,
        avg_basis_bps=-8.0,
        volume_24h_usd=80_000_000.0,
        taker_ratio=1.25,
        cvd_slope=0.3,
    )
    assert coiled > 65.0
    assert already_pumped < coiled * 0.5
