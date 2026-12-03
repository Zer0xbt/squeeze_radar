"""FastAPI route & scoring invariance tests."""

from collections import deque
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import router
from app.models.schemas import (
    CandleBar,
    DerivativesRegime,
    EventBacktestResult,
    LiveLiquidationEvent,
    ScannerRow,
    VenueSnapshot,
)
from app.services.quant.features import extract_quant_features, summarize_orderbook
from app.services.quant.liquidation import estimate_liquidation_clusters
from app.services.quant.scorer import compute_squeeze_scores


class _FakeAggregator:
    def __init__(self) -> None:
        self.last_refresh_ts = 1796077000
        self.ws_subscribers = set()
        self.liq_buffer = deque(
            [
                LiveLiquidationEvent(
                    id="bn-1",
                    venue="binance",
                    symbol="BTCUSDT",
                    base="BTC",
                    side="SHORT_LIQ",
                    price=60250.0,
                    qty=2.5,
                    notional_usd=150625.0,
                    timestamp_ms=1796077000000,
                    is_whale=True,
                )
            ],
            maxlen=50,
        )
        self.scanner_rows = [
            ScannerRow(
                base="BTC",
                symbol="BTCUSDT",
                price=60000.0,
                price_change_24h_pct=1.8,
                volume_24h_usd=18_500_000_000.0,
                oi_total_usd=12_000_000_000.0,
                oi_change_4h_pct=4.5,
                weighted_funding_8h_pct=-0.018,
                funding_zscore=-1.5,
                short_squeeze_score=74.2,
                long_squeeze_score=18.5,
                dominant_bias="SHORT_SQUEEZE",
                regime=DerivativesRegime.TRAPPED_SHORTS,
                nearest_magnet_pct=2.4,
                nearest_magnet_usd=85_000_000.0,
                venues_online=4,
                is_deep_scored=True,
                updated_at=1796077000,
            )
        ]

    async def refresh_scanner(self):
        return self.scanner_rows

    async def get_asset_detail(self, base: str, interval: str = "15m"):
        from app.models.schemas import AssetDetailResponse

        if base.upper() == "NONEXISTENT999":
            raise ValueError(f"Symbol {base.upper()} not found on tracked venues")

        candles_15m = [
            CandleBar(
                time=1796000000 + i * 900,
                open=59800.0,
                high=60200.0,
                low=59700.0,
                close=60000.0,
                volume=50_000_000.0,
                taker_buy_volume=30_000_000.0,
                cvd_delta=10_000_000.0,
            )
            for i in range(120)
        ]
        # Higher timeframe candles have wider price swings for display clusters
        display_candles = (
            candles_15m
            if interval == "15m"
            else [
                CandleBar(
                    time=1796000000 + i * 86400,
                    open=52000.0,
                    high=66000.0,
                    low=50000.0,
                    close=60000.0,
                    volume=500_000_000.0,
                    taker_buy_volume=300_000_000.0,
                    cvd_delta=100_000_000.0,
                )
                for i in range(120)
            ]
        )
        venues = [
            VenueSnapshot(
                venue="binance",
                symbol="BTCUSDT",
                mark_price=60000.0,
                index_price=60020.0,
                funding_rate_8h_pct=-0.018,
                open_interest_usd=6_000_000_000.0,
                volume_24h_usd=15_000_000_000.0,
                basis_bps=-3.3,
            )
        ]
        display_clusters = estimate_liquidation_clusters(display_candles, 60000.0, 6_000_000_000.0, interval=interval)
        scoring_clusters = estimate_liquidation_clusters(candles_15m, 60000.0, 6_000_000_000.0, interval="15m")
        ob = summarize_orderbook({"bids": [[59700.0, 100.0]], "asks": [[60300.0, 30.0]]}, 60000.0)
        feats = extract_quant_features(venues, candles_15m, [], [], {}, scoring_clusters)
        s_score, l_score, bs, bl = compute_squeeze_scores(feats, ob)
        return AssetDetailResponse(
            base=base.upper(),
            symbol=f"{base.upper()}USDT",
            interval=interval,  # type: ignore[arg-type]
            updated_at=1796077000,
            short_squeeze_score=s_score,
            long_squeeze_score=l_score,
            dominant_bias="SHORT_SQUEEZE",
            breakdown_short=bs,
            breakdown_long=bl,
            features=feats,
            venues=venues,
            orderbook=ob,
            clusters=display_clusters,
            candles=display_candles,
            oi_history=[],
            funding_history=[],
            recent_liquidations=list(self.liq_buffer),
        )

    async def run_backtest(self, base: str, direction: str = "SHORT_SQUEEZE", score_threshold: float = 40.0, lookback_days: int = 20):
        if base.upper() == "NONEXISTENT999":
            raise ValueError(f"Symbol {base.upper()} not found or lacks 1h history on tracked venues")
        return EventBacktestResult(
            symbol=f"{base.upper()}USDT",
            lookback_days=lookback_days,
            score_threshold=score_threshold,
            direction="SHORT_SQUEEZE",
            total_signals=12,
            hit_rate_4h_pct=66.7,
            hit_rate_12h_pct=75.0,
            avg_return_4h_pct=1.4,
            avg_return_12h_pct=2.9,
            avg_mfe_12h_pct=4.1,
            avg_mae_12h_pct=-1.1,
            profit_factor=2.8,
            baseline_win_rate_pct=51.0,
            edge_over_baseline_pct=24.0,
            samples=[],
        )


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.state.aggregator = _FakeAggregator()
    return TestClient(app)


def test_health_and_scanner():
    client = _client()
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["assets_tracked"] == 1

    sc = client.get("/api/scanner")
    assert sc.status_code == 200
    assert sc.json()[0]["base"] == "BTC"
    assert sc.json()[0]["volume_24h_usd"] == 18_500_000_000.0
    assert sc.json()[0]["is_deep_scored"] is True


def test_asset_detail_backtest_and_ai_analyze():
    client = _client()
    d = client.get("/api/asset/BTC")
    assert d.status_code == 200
    assert d.json()["symbol"] == "BTCUSDT"

    bt = client.get("/api/backtest/BTC")
    assert bt.status_code == 200
    assert bt.json()["edge_over_baseline_pct"] == 24.0

    ai = client.post("/api/analyze/BTC?direction=SHORT_SQUEEZE&threshold=40")
    assert ai.status_code == 200
    assert ai.json()["engine_mode"] == "quant_reasoning_engine"
    assert ai.json()["confidence"] > 0


def test_standardized_15m_score_invariant_across_timeframes():
    client = _client()
    d_15m = client.get("/api/asset/BTC?interval=15m").json()
    d_1d = client.get("/api/asset/BTC?interval=1d").json()
    assert d_15m["interval"] == "15m"
    assert d_1d["interval"] == "1d"
    assert d_15m["short_squeeze_score"] == d_1d["short_squeeze_score"]
    assert d_15m["long_squeeze_score"] == d_1d["long_squeeze_score"]


def test_404_on_unknown_ticker():
    client = _client()
    assert client.get("/api/asset/NONEXISTENT999").status_code == 404
    assert client.get("/api/backtest/NONEXISTENT999").status_code == 404
    assert client.post("/api/analyze/NONEXISTENT999").status_code == 404


def test_analyze_force_flag_bypasses_ai_cache(monkeypatch):
    import asyncio
    from app.services.exchanges.aggregator import MarketAggregator

    agg = MarketAggregator()
    agg.venue_map["TEST"] = [
        VenueSnapshot(
            venue="binance",
            symbol="TESTUSDT",
            mark_price=10.0,
            index_price=10.0,
            funding_rate_8h_pct=-0.02,
            open_interest_usd=0.0,  # Tier-1 unpopulated OI -> must be enriched on-demand
            volume_24h_usd=50_000_000.0,
            basis_bps=0.0,
        ),
        VenueSnapshot(
            venue="okx",
            symbol="TEST-USDT-SWAP",
            mark_price=10.0,
            index_price=10.0,
            funding_rate_8h_pct=None,  # Tier-1 missing OKX funding -> must be enriched on-demand
            open_interest_usd=20_000_000.0,
            volume_24h_usd=25_000_000.0,
            basis_bps=0.0,
        ),
    ]

    candles = [
        CandleBar(
            time=1796000000 + i * 900,
            open=9.9,
            high=10.1,
            low=9.8,
            close=10.0,
            volume=1_000_000.0,
            taker_buy_volume=600_000.0,
            cvd_delta=200_000.0,
        )
        for i in range(60)
    ]

    async def _fake_klines(*args, **kwargs):
        return candles

    async def _fake_oi_hist(*args, **kwargs):
        return [{"time": candles[-1].time, "oi_contracts": 5_000_000.0, "oi_usd": 50_000_000.0}]

    async def _fake_fund_hist(*args, **kwargs):
        return [{"time": candles[-1].time, "funding_pct": -0.01}]

    async def _fake_ls(*args, **kwargs):
        return {}

    async def _fake_ob(*args, **kwargs):
        return {"bids": [[9.95, 1000.0]], "asks": [[10.05, 500.0]]}

    async def _fake_bn_oi(bases):
        return {"TEST": 4_000_000.0}  # 4M * $10 = $40M

    async def _fake_okx_fund(bases):
        return {"TEST": -0.015}

    async def _fake_perps():
        return ["TEST"]

    monkeypatch.setattr(agg.binance, "fetch_active_usdt_perps", _fake_perps)
    monkeypatch.setattr(agg, "_fetch_klines_with_fallback", _fake_klines)
    monkeypatch.setattr(agg.binance, "fetch_oi_history", _fake_oi_hist)
    monkeypatch.setattr(agg, "_get_cached_funding_history", _fake_fund_hist)
    monkeypatch.setattr(agg, "_get_cached_ls_ratios", _fake_ls)
    monkeypatch.setattr(agg, "_fetch_orderbook_with_fallback", _fake_ob)
    monkeypatch.setattr(agg.binance, "fetch_open_interest_map", _fake_bn_oi)
    monkeypatch.setattr(agg.okx, "fetch_funding_map", _fake_okx_fund)

    detail = asyncio.run(agg.get_asset_detail("TEST", interval="15m"))
    bn_v = next(v for v in detail.venues if v.venue == "binance")
    okx_v = next(v for v in detail.venues if v.venue == "okx")
    assert bn_v.open_interest_usd == 40_000_000.0
    assert okx_v.funding_rate_8h_pct == -0.015

    calls = 0

    async def _fake_ai(d, bt, **kwargs):
        nonlocal calls
        calls += 1
        from app.models.schemas import AiStrategistThesis

        return AiStrategistThesis(
            symbol=d.symbol,
            generated_at=1796077000 + calls,
            engine_mode="quant_reasoning_engine",
            headline=f"Thesis #{calls}",
            bias="SHORT_SQUEEZE",
            confidence=70,
            regime_diagnosis="diag",
            trigger_zone="trig",
            magnet_targets=["t1"],
            invalidation_level="inv",
            trap_warnings=["warn"],
            execution_playbook=["step1"],
            cited_metrics={},
        )

    monkeypatch.setattr("app.services.exchanges.aggregator.generate_ai_thesis", _fake_ai)

    app = FastAPI()
    app.include_router(router)
    app.state.aggregator = agg
    client = TestClient(app)

    r1 = client.post("/api/analyze/TEST?direction=SHORT_SQUEEZE&threshold=40")
    r2 = client.post("/api/analyze/TEST?direction=SHORT_SQUEEZE&threshold=40")
    r3 = client.post("/api/analyze/TEST?direction=SHORT_SQUEEZE&threshold=40&force=true")
    assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200
    assert r1.json()["headline"] == "Thesis #1"
    assert r2.json()["headline"] == "Thesis #1"  # Cached
    assert r3.json()["headline"] == "Thesis #2"  # Force bypassed cache


def test_in_ui_byok_provider_override(monkeypatch):
    from app.services.exchanges.aggregator import MarketAggregator

    agg = MarketAggregator()
    agg.venue_map["BTC"] = [
        VenueSnapshot(
            venue="binance",
            symbol="BTCUSDT",
            mark_price=60000.0,
            index_price=60000.0,
            funding_rate_8h_pct=-0.02,
            open_interest_usd=5_000_000_000.0,
            volume_24h_usd=10_000_000_000.0,
            basis_bps=0.0,
        )
    ]
    candles = [
        CandleBar(
            time=1796000000 + i * 900,
            open=59900.0,
            high=60100.0,
            low=59800.0,
            close=60000.0,
            volume=10_000_000.0,
            taker_buy_volume=6_000_000.0,
            cvd_delta=2_000_000.0,
        )
        for i in range(60)
    ]

    async def _fake_perps():
        return ["BTC"]

    async def _fake_klines(*args, **kwargs):
        return candles

    async def _fake_oi_hist(*args, **kwargs):
        return [{"time": candles[-1].time, "oi_contracts": 80_000.0, "oi_usd": 5_000_000_000.0}]

    async def _fake_fund_hist(*args, **kwargs):
        return [{"time": candles[-1].time, "funding_pct": -0.01}]

    async def _fake_ls(*args, **kwargs):
        return {}

    async def _fake_ob(*args, **kwargs):
        return {"bids": [[59900.0, 50.0]], "asks": [[60100.0, 20.0]]}

    captured: dict = {}

    async def _fake_openai_compat(**kwargs):
        captured.update(kwargs)
        from app.models.schemas import AiStrategistThesis

        return (
            AiStrategistThesis(
                symbol="BTCUSDT",
                generated_at=1796077000,
                engine_mode=kwargs["mode"],
                headline="DeepSeek UI Override Thesis",
                bias="SHORT_SQUEEZE",
                confidence=82,
                regime_diagnosis="diag",
                trigger_zone="trig",
                magnet_targets=["t1"],
                invalidation_level="inv",
                trap_warnings=["warn"],
                execution_playbook=["step1"],
                cited_metrics={},
            ),
            None,
        )

    monkeypatch.setattr(agg.binance, "fetch_active_usdt_perps", _fake_perps)
    monkeypatch.setattr(agg, "_fetch_klines_with_fallback", _fake_klines)
    monkeypatch.setattr(agg.binance, "fetch_oi_history", _fake_oi_hist)
    monkeypatch.setattr(agg, "_get_cached_funding_history", _fake_fund_hist)
    monkeypatch.setattr(agg, "_get_cached_ls_ratios", _fake_ls)
    monkeypatch.setattr(agg, "_fetch_orderbook_with_fallback", _fake_ob)
    monkeypatch.setattr("app.services.ai.strategist._call_openai_compatible", _fake_openai_compat)

    app = FastAPI()
    app.include_router(router)
    app.state.aggregator = agg
    client = TestClient(app)

    res = client.post(
        "/api/analyze/BTC?direction=SHORT_SQUEEZE&threshold=40",
        json={"provider": "deepseek", "model": "deepseek-reasoner", "api_key": "sk-user-ui-key"},
    )
    assert res.status_code == 200
    assert res.json()["engine_mode"] == "deepseek"
    assert res.json()["headline"] == "DeepSeek UI Override Thesis"
    assert captured["api_key"] == "sk-user-ui-key"
    assert captured["model"] == "deepseek-reasoner"

    # Non-forced repeated BYOK call with same config hits 60s cache; force=true bypasses it
    call_count = 0

    async def _counting_openai_compat(**kwargs):
        nonlocal call_count
        call_count += 1
        res_thesis, err = await _fake_openai_compat(**kwargs)
        res_thesis.headline = f"BYOK Cached Run #{call_count}"
        return res_thesis, err

    monkeypatch.setattr("app.services.ai.strategist._call_openai_compatible", _counting_openai_compat)
    r_cached = client.post(
        "/api/analyze/BTC?direction=SHORT_SQUEEZE&threshold=40",
        json={"provider": "deepseek", "model": "deepseek-reasoner", "api_key": "sk-user-ui-key"},
    )
    assert r_cached.status_code == 200
    assert r_cached.json()["headline"] == "DeepSeek UI Override Thesis"
    assert call_count == 0

    r_forced = client.post(
        "/api/analyze/BTC?direction=SHORT_SQUEEZE&threshold=40&force=true",
        json={"provider": "deepseek", "model": "deepseek-reasoner", "api_key": "sk-user-ui-key"},
    )
    assert r_forced.status_code == 200
    assert r_forced.json()["headline"] == "BYOK Cached Run #1"
    assert call_count == 1


def test_parse_live_kline_and_mark_ws_scaling():
    from app.services.exchanges.binance import parse_binance_kline_ws, parse_binance_mark_ws

    kline_payload = {
        "stream": "1000pepeusdt@kline_15m",
        "data": {
            "e": "kline",
            "k": {
                "t": 1796000000000,
                "i": "15m",
                "o": "0.012000",
                "h": "0.012500",
                "l": "0.011900",
                "c": "0.012300",
                "v": "1000000",
                "V": "650000",
                "x": False,
            },
        },
    }
    parsed = parse_binance_kline_ws(kline_payload, base="PEPE", interval="15m", scale=1000.0)
    assert parsed is not None
    assert parsed["type"] == "kline"
    assert abs(parsed["price"] - 0.0000123) < 1e-12
    assert parsed["candle"]["time"] == 1796000000
    assert abs(parsed["candle"]["open"] - 0.0000120) < 1e-12
    assert abs(parsed["candle"]["close"] - 0.0000123) < 1e-12
    assert parsed["candle"]["cvd_delta"] > 0

    mark_payload = {
        "stream": "1000pepeusdt@markPrice@1s",
        "data": {"e": "markPriceUpdate", "E": 1796000001000, "p": "0.012400", "i": "0.012350"},
    }
    mark = parse_binance_mark_ws(mark_payload, base="PEPE", scale=1000.0)
    assert mark is not None
    assert mark["type"] == "mark"
    assert mark["venue"] == "binance"
    assert abs(mark["mark_price"] - 0.0000124) < 1e-12
    assert abs(mark["index_price"] - 0.00001235) < 1e-12

    from app.services.exchanges.bybit import parse_bybit_kline_ws, parse_bybit_ticker_ws

    bb_kline = parse_bybit_kline_ws(
        {
            "topic": "kline.15.1000PEPEUSDT",
            "data": [
                {
                    "start": 1796000000000,
                    "open": "0.012000",
                    "high": "0.012500",
                    "low": "0.011900",
                    "close": "0.012300",
                    "turnover": "500000",
                    "confirm": False,
                }
            ],
        },
        base="PEPE",
        interval="15m",
        scale=1000.0,
    )
    assert bb_kline is not None
    assert abs(bb_kline["price"] - 0.0000123) < 1e-12
    assert abs(bb_kline["candle"]["open"] - 0.0000120) < 1e-12

    bb_tick = parse_bybit_ticker_ws(
        {
            "topic": "tickers.1000PEPEUSDT",
            "ts": 1796000001000,
            "data": {"lastPrice": "0.012350", "markPrice": "0.012400"},
        },
        base="PEPE",
        scale=1000.0,
    )
    assert bb_tick is not None
    assert bb_tick["venue"] == "bybit"
    assert abs(bb_tick["last_price"] - 0.00001235) < 1e-12
    assert abs(bb_tick["mark_price"] - 0.0000124) < 1e-12


def test_ws_ticker_route_streams_messages(monkeypatch):
    async def _fake_stream(agg, base, interval, on_message, stop_event):
        await on_message(
            {
                "type": "kline",
                "base": base,
                "interval": interval,
                "price": 60123.5,
                "is_closed": False,
                "candle": {
                    "time": 1796000000,
                    "open": 60000.0,
                    "high": 60200.0,
                    "low": 59950.0,
                    "close": 60123.5,
                    "volume": 1000000.0,
                    "taker_buy_volume": 600000.0,
                    "cvd_delta": 200000.0,
                },
            }
        )
        await stop_event.wait()

    monkeypatch.setattr("app.api.routes.stream_live_asset_feed", _fake_stream)
    client = _client()
    with client.websocket_connect("/api/ws/ticker/BTC?interval=15m") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "kline"
        assert msg["base"] == "BTC"
        assert msg["interval"] == "15m"
        assert msg["price"] == 60123.5


def test_funding_cache_no_thrash_and_1h_backtest_limit(monkeypatch):
    import asyncio
    from app.services.exchanges.aggregator import MarketAggregator

    agg = MarketAggregator()
    agg.binance._funding_intervals = {"NEWCOINUSDT": 1.0}
    agg.binance._funding_info_ts = 9e12  # Avoid live HTTP call

    requested_limits: list[int] = []

    async def _short_funding_hist(base: str, limit: int = 60):
        requested_limits.append(limit)
        # Fewer records than requested (new listing)
        return [{"time": 1796000000 + i * 3600, "funding_pct": 0.01} for i in range(10)]

    monkeypatch.setattr(agg.binance, "fetch_funding_history", _short_funding_hist)
    monkeypatch.setattr(agg.binance, "fetch_active_usdt_perps", lambda: asyncio.sleep(0, result=["NEWCOIN"]))
    monkeypatch.setattr(
        agg,
        "_fetch_klines_with_fallback",
        lambda base, interval="1h", limit=480: asyncio.sleep(
            0,
            result=[
                CandleBar(
                    time=1796000000 + i * 3600,
                    open=10.0,
                    high=10.2,
                    low=9.8,
                    close=10.1,
                    volume=1_000_000.0,
                )
                for i in range(120)
            ],
        ),
    )
    monkeypatch.setattr(
        agg,
        "_fetch_oi_history_with_fallback",
        lambda base, period="1h", limit=480, ref_price=None: asyncio.sleep(0, result=[]),
    )

    # Cached limit check prevents repeated refetches even when len(data) < requested limit
    res1 = asyncio.run(agg._get_cached_funding_history("NEWCOIN", limit=510))
    res2 = asyncio.run(agg._get_cached_funding_history("NEWCOIN", limit=510))
    assert len(res1) == 10 and len(res2) == 10
    assert requested_limits == [510]

    # Bust cache to verify run_backtest computes 20d * 24 + 30 = 510 for 1h-funding coin
    agg._funding_cache.clear()
    asyncio.run(agg.run_backtest("NEWCOIN", lookback_days=20))
    assert requested_limits == [510, 510]


def test_bybit_oi_and_funding_fallback_scaling(monkeypatch):
    import asyncio
    import httpx
    from app.services.exchanges.aggregator import MarketAggregator

    agg = MarketAggregator()
    agg.bybit._funding_intervals = {"1000PEPEUSDT": 4.0}
    agg.bybit._info_ts = 9e12

    seen_urls: list[tuple[str, dict]] = []

    async def _mock_get(url: str, params=None):
        seen_urls.append((url, dict(params or {})))
        req = httpx.Request("GET", url, params=params)
        if url.endswith("/v5/market/open-interest"):
            return httpx.Response(
                200,
                request=req,
                json={
                    "retCode": 0,
                    "result": {
                        "list": [
                            {"timestamp": "1796000900000", "openInterest": "2000"},
                            {"timestamp": "1796000000000", "openInterest": "1000"},
                        ]
                    },
                },
            )
        if url.endswith("/v5/market/tickers"):
            return httpx.Response(
                200,
                request=req,
                json={
                    "retCode": 0,
                    "result": {"list": [{"symbol": "1000PEPEUSDT", "markPrice": "0.012"}]},
                },
            )
        if url.endswith("/v5/market/funding/history"):
            return httpx.Response(
                200,
                request=req,
                json={
                    "retCode": 0,
                    "result": {
                        "list": [
                            {"fundingRateTimestamp": "1796014400000", "fundingRate": "0.0002"},
                            {"fundingRateTimestamp": "1796000000000", "fundingRate": "0.0001"},
                        ]
                    },
                },
            )
        raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(agg.bybit.client, "get", _mock_get)

    # With ref_price (normalized per-1 token price): scales once by bybit_scale (1000.0) without /tickers call
    oi_with_ref = asyncio.run(
        agg.bybit.fetch_oi_history("PEPE", period="15m", limit=96, ref_price=0.000012)
    )
    assert [x["time"] for x in oi_with_ref] == [1796000000, 1796000900]
    assert abs(oi_with_ref[0]["oi_usd"] - 12.0) < 1e-9  # 1000 * (0.000012 * 1000)
    assert not any("/v5/market/tickers" in u for u, _ in seen_urls)

    # Without ref_price: reads raw markPrice from /v5/market/tickers without double-multiplying by 1000
    oi_no_ref = asyncio.run(agg.bybit.fetch_oi_history("PEPE", period="15m", limit=96))
    assert any("/v5/market/tickers" in u for u, _ in seen_urls)
    assert abs(oi_no_ref[1]["oi_usd"] - 24.0) < 1e-9  # 2000 * 0.012

    # Funding history reverses order and normalizes 4h interval (x2) to 8h %
    bb_fund = asyncio.run(agg.bybit.fetch_funding_history("PEPE", limit=50))
    assert [x["time"] for x in bb_fund] == [1796000000, 1796014400]
    assert round(bb_fund[0]["funding_pct"], 6) == 0.02
    assert round(bb_fund[1]["funding_pct"], 6) == 0.04

    # Aggregator falls back to Bybit when Binance returns empty
    monkeypatch.setattr(agg.binance, "fetch_oi_history", lambda *a, **kw: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(agg.binance, "fetch_funding_history", lambda *a, **kw: asyncio.sleep(0, result=[]))
    fallback_oi = asyncio.run(
        agg._fetch_oi_history_with_fallback("PEPE", period="15m", limit=96, ref_price=0.000012)
    )
    fallback_fund = asyncio.run(agg._get_cached_funding_history("PEPE", limit=50))
    assert len(fallback_oi) == 2 and abs(fallback_oi[0]["oi_usd"] - 12.0) < 1e-9
    assert len(fallback_fund) == 2 and round(fallback_fund[1]["funding_pct"], 6) == 0.04


def test_scanner_falls_back_to_bybit_discovery_on_binance_418(monkeypatch):
    import asyncio
    from app.services.exchanges.aggregator import MarketAggregator

    agg = MarketAggregator()
    extra_bases = ["ZRO", "BERA", "IP", "KAITO", "OM", "MOVE"]

    monkeypatch.setattr(agg.binance, "fetch_active_usdt_perps", lambda: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(agg.bybit, "discover_active_usdt_perps", lambda: asyncio.sleep(0, result=extra_bases))
    monkeypatch.setattr(agg.binance, "fetch_all_market_snapshots", lambda *a, **kw: asyncio.sleep(0, result={}))
    monkeypatch.setattr(
        agg.bybit,
        "fetch_all_market_snapshots",
        lambda bases: asyncio.sleep(
            0,
            result={
                b: VenueSnapshot(
                    venue="bybit",
                    symbol=f"{b}USDT",
                    mark_price=10.0,
                    index_price=10.0,
                    funding_rate_8h_pct=-0.01,
                    open_interest_usd=50_000_000.0,
                    volume_24h_usd=100_000_000.0,
                    basis_bps=0.0,
                )
                for b in bases
            },
        ),
    )
    monkeypatch.setattr(agg.okx, "fetch_all_market_snapshots", lambda *a, **kw: asyncio.sleep(0, result={}))
    monkeypatch.setattr(agg.hyperliquid, "fetch_all_market_snapshots", lambda *a, **kw: asyncio.sleep(0, result={}))
    monkeypatch.setattr(agg.binance, "fetch_open_interest_map", lambda bases: asyncio.sleep(0, result={}))
    monkeypatch.setattr(agg.okx, "fetch_funding_map", lambda bases: asyncio.sleep(0, result={}))
    monkeypatch.setattr(agg, "_fetch_klines_with_fallback", lambda *a, **kw: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(agg, "_fetch_oi_history_with_fallback", lambda *a, **kw: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(agg, "_get_cached_funding_history", lambda *a, **kw: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(agg, "_get_cached_ls_ratios", lambda *a, **kw: asyncio.sleep(0, result={}))
    monkeypatch.setattr(agg, "_fetch_orderbook_with_fallback", lambda *a, **kw: asyncio.sleep(0, result=None))

    rows = asyncio.run(agg.refresh_scanner())
    returned = {r.base for r in rows}
    assert all(b in returned for b in extra_bases)
    assert len(rows) > 24


def test_binance_rate_limit_honors_long_retry_after():
    import httpx
    import time as _t
    from app.services.exchanges.binance import BinanceFuturesClient

    bn = BinanceFuturesClient(httpx.AsyncClient())
    resp = httpx.Response(
        418,
        headers={"Retry-After": "1800"},
        request=httpx.Request("GET", "https://fapi.binance.com/fapi/v1/exchangeInfo"),
    )
    before = _t.time()
    assert bn._check_rate_limit(resp) is True
    assert bn._is_rate_limited() is True
    assert bn._rate_limited_until >= before + 1795.0


def test_per_base_liquidation_retention_survives_global_buffer_eviction():
    import asyncio
    from app.services.exchanges.aggregator import MarketAggregator

    agg = MarketAggregator()
    agg.discovered_bases = {"FIGHT", "OTHER"}
    fight_evt = LiveLiquidationEvent(
        id="bb-fight-1",
        venue="bybit",
        symbol="FIGHTUSDT",
        base="FIGHT",
        side="SHORT_LIQ",
        price=0.02617,
        qty=500000.0,
        notional_usd=13085.0,
        timestamp_ms=1796163000000,
        is_whale=False,
    )
    asyncio.run(agg._on_liquidation(fight_evt))
    # Evict global 250-item deque with OTHER events
    for i in range(260):
        asyncio.run(
            agg._on_liquidation(
                LiveLiquidationEvent(
                    id=f"other-{i}",
                    venue="binance",
                    symbol="OTHERUSDT",
                    base="OTHER",
                    side="LONG_LIQ",
                    price=1.0,
                    qty=100.0,
                    notional_usd=100.0,
                    timestamp_ms=1796163001000 + i,
                    is_whale=False,
                )
            )
        )
    assert all(e.base != "FIGHT" for e in agg.liq_buffer)
    assert len(agg._liq_by_base["FIGHT"]) == 1
    assert agg._liq_by_base["FIGHT"][0].id == "bb-fight-1"


def test_okx_recent_liquidation_backfill_and_dedup(monkeypatch):
    import asyncio
    import httpx
    from app.services.exchanges.aggregator import MarketAggregator

    agg = MarketAggregator()
    agg.discovered_bases = {"BTC"}
    agg.okx._ct_multipliers = {"BTC-USDT-SWAP": 0.01}
    agg.okx._ct_ts = 9e12

    async def _mock_get(url: str, params=None):
        req = httpx.Request("GET", url, params=params)
        return httpx.Response(
            200,
            request=req,
            json={
                "code": "0",
                "data": [
                    {
                        "instId": "BTC-USDT-SWAP",
                        "details": [
                            {"bkPx": "60000", "sz": "10", "posSide": "short", "side": "buy", "ts": "1796168000000"},
                            {"bkPx": "59500", "sz": "5", "posSide": "long", "side": "sell", "ts": "1796167900000"},
                        ],
                    }
                ],
            },
        )

    monkeypatch.setattr(agg.okx.client, "get", _mock_get)
    asyncio.run(agg._backfill_recent_liquidations(["BTC"], per_base=10))
    # Running backfill again skips duplicate IDs cleanly
    asyncio.run(agg._backfill_recent_liquidations(["BTC"], per_base=10))

    assert len(agg.liq_buffer) == 2
    assert agg.liq_buffer[0].side == "SHORT_LIQ"
    assert abs(agg.liq_buffer[0].qty - 0.1) < 1e-9  # 10 * 0.01 ctVal
    assert agg.liq_buffer[0].notional_usd == 6000.0
    assert agg.liq_buffer[1].side == "LONG_LIQ"

    # Dynamic Bybit subscription queue deduplicates bases
    agg._queue_bybit_sub("FIGHT")
    agg._queue_bybit_sub("FIGHT")
    assert agg._bybit_liq_queue.qsize() == 1
    assert agg._bybit_liq_queue.get_nowait() == "FIGHT"


def test_paginated_deep_oi_and_funding_history_and_stitching(monkeypatch):
    import asyncio
    import httpx
    from app.services.exchanges.aggregator import MarketAggregator, stitch_deep_oi_history

    agg = MarketAggregator()
    agg.binance._funding_intervals = {"BTCUSDT": 8.0}
    agg.binance._funding_info_ts = 9e12

    # 1. Paginated Binance funding history (2200 requested -> 3 pages via endTime)
    bn_calls: list[dict] = []

    async def _mock_bn_get(url: str, params=None):
        p = dict(params or {})
        bn_calls.append(p)
        req = httpx.Request("GET", url, params=p)
        lim = int(p["limit"])
        end_ms = int(p.get("endTime", 1796000000000))
        step_ms = 28_800_000  # 8h
        # Oldest-first batch ending at end_ms
        start_ms = end_ms - (lim - 1) * step_ms
        payload = [
            {"fundingTime": start_ms + i * step_ms, "fundingRate": "0.0001"}
            for i in range(lim)
        ]
        return httpx.Response(200, request=req, json=payload)

    monkeypatch.setattr(agg.binance.client, "get", _mock_bn_get)
    fund_2200 = asyncio.run(agg.binance.fetch_funding_history("BTC", limit=2200))
    assert len(bn_calls) == 3
    assert len(fund_2200) == 2200
    assert fund_2200[0]["time"] < fund_2200[-1]["time"]

    # 2. Paginated Bybit OI history (450 requested -> 3 pages via cursor)
    bb_calls: list[dict] = []

    async def _mock_bb_get(url: str, params=None):
        p = dict(params or {})
        bb_calls.append(p)
        req = httpx.Request("GET", url, params=p)
        page_idx = len(bb_calls) - 1
        lim = int(p["limit"])
        base_sec = 1796000000 - page_idx * 200 * 86400
        # Bybit returns newest-first
        rows = [
            {"timestamp": str((base_sec - i * 86400) * 1000), "openInterest": "50000"}
            for i in range(lim)
        ]
        return httpx.Response(
            200,
            request=req,
            json={
                "retCode": 0,
                "result": {
                    "list": rows,
                    "nextPageCursor": f"cursor-{page_idx + 1}" if page_idx < 2 else "",
                },
            },
        )

    monkeypatch.setattr(agg.bybit.client, "get", _mock_bb_get)
    bb_oi = asyncio.run(agg.bybit.fetch_oi_history("BTC", period="1d", limit=450, ref_price=55000.0))
    assert len(bb_calls) == 3
    assert len(bb_oi) == 450
    assert bb_oi[0]["time"] < bb_oi[-1]["time"]

    # 3. Stitching re-prices historical Bybit contracts at historical candle closes & joins cleanly
    candles = [
        CandleBar(
            time=1700000000 + i * 86400,
            open=100000.0 if i < 5 else 50000.0,
            high=100000.0 if i < 5 else 50000.0,
            low=100000.0 if i < 5 else 50000.0,
            close=100000.0 if i < 5 else 50000.0,
            volume=1e9,
        )
        for i in range(10)
    ]
    # Bybit covers all 10 days with 100k BTC contracts (raw oi_usd computed at today's 50k)
    bybit_10d = [
        {"time": c.time, "oi_contracts": 100_000.0, "oi_usd": 100_000.0 * 50000.0}
        for c in candles
    ]
    # Binance only has the latest 5 days with 200k BTC contracts (2x Bybit scale)
    binance_5d = [
        {"time": c.time, "oi_contracts": 200_000.0, "oi_usd": 200_000.0 * 50000.0}
        for c in candles[5:]
    ]
    stitched = stitch_deep_oi_history(binance_5d, bybit_10d, candles, bybit_scale=1.0, step_sec=86400)
    assert len(stitched) == 10
    # Day 0 had $100k BTC price -> 100k * $100k * 2.0 (Binance/Bybit seam ratio) = $20B
    assert abs(stitched[0]["oi_usd"] - 20_000_000_000.0) < 1e-3
    # Day 5 (seam) preserves exact Binance $10B value
    assert abs(stitched[5]["oi_usd"] - 10_000_000_000.0) < 1e-3
