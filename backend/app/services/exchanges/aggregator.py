"""Multi-venue derivatives aggregator, two-tier full-market scanner, and WS liquidation hub."""

from __future__ import annotations

import asyncio
from bisect import bisect_right
import hashlib
import logging
import time
from collections import deque

import httpx
import numpy as np

from app.config import settings
from app.models.schemas import (
    AiStrategistThesis,
    AssetDetailResponse,
    DerivativesRegime,
    EventBacktestResult,
    LiveLiquidationEvent,
    ScannerRow,
    VenueSnapshot,
)
from app.services.ai.strategist import generate_ai_thesis
from app.services.exchanges.binance import BinanceFuturesClient, stream_binance_liquidations
from app.services.exchanges.bybit import BybitLinearClient, stream_bybit_liquidations
from app.services.exchanges.hyperliquid import HyperliquidClient
from app.services.exchanges.okx import OkxSwapClient, stream_okx_liquidations
from app.services.exchanges.symbols import DYNAMIC_SPECS, SPECIAL_SPECS, get_spec
from app.services.quant.backtester import run_squeeze_event_backtest
from app.services.quant.features import extract_quant_features, summarize_orderbook
from app.services.quant.liquidation import estimate_liquidation_clusters, estimate_recent_swept_liquidations
from app.services.quant.scorer import compute_squeeze_scores

logger = logging.getLogger(__name__)


_INTERVAL_SECONDS: dict[str, int] = {
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}

_CHART_FUNDING_LIMITS: dict[str, int] = {
    "15m": 300,
    "1h": 1000,
    "4h": 1000,
    "1d": 3000,
}


def stitch_deep_oi_history(
    primary_oi: list[dict],
    bybit_oi: list[dict],
    candles: list,
    bybit_scale: float = 1.0,
    step_sec: int = 3600,
) -> list[dict]:
    """Re-price Bybit OI using historical candle closes and smoothly prepend pre-Binance history."""
    if not bybit_oi:
        return primary_oi

    c_times = [c.time for c in candles]
    c_closes = [c.close for c in candles]

    def _px_at(ts: int) -> float:
        if not c_times:
            return 0.0
        idx = bisect_right(c_times, ts) - 1
        if idx < 0:
            return c_closes[0]
        return c_closes[idx]

    scale = bybit_scale if bybit_scale > 0 else 1.0
    bb_repriced: list[dict] = []
    for pt in sorted(bybit_oi, key=lambda x: x["time"]):
        ct = float(pt.get("oi_contracts") or 0.0)
        px = _px_at(int(pt["time"]))
        usd = (ct * px * scale) if px > 0 else float(pt.get("oi_usd") or 0.0)
        bb_repriced.append({"time": int(pt["time"]), "oi_contracts": ct, "oi_usd": usd})

    if not primary_oi:
        return bb_repriced

    bn_sorted = sorted(primary_oi, key=lambda x: x["time"])
    bn_start = int(bn_sorted[0]["time"])
    older_bb = [p for p in bb_repriced if p["time"] < bn_start]
    if not older_bb:
        return bn_sorted

    # Compute smooth scale ratio over seam overlap so Binance & Bybit join without a step jump
    bb_by_time = {p["time"]: p for p in bb_repriced}
    usd_ratios: list[float] = []
    ct_ratios: list[float] = []
    for bn_pt in bn_sorted[:24]:
        bt = int(bn_pt["time"])
        match = bb_by_time.get(bt)
        if match is None:
            # Find nearest Bybit point within 1 bar
            best = min(bb_repriced, key=lambda p: abs(p["time"] - bt))
            if abs(best["time"] - bt) <= max(step_sec, 3600):
                match = best
        if match is not None:
            if match["oi_usd"] > 0 and bn_pt.get("oi_usd", 0) > 0:
                usd_ratios.append(float(bn_pt["oi_usd"]) / match["oi_usd"])
            if match["oi_contracts"] > 0 and bn_pt.get("oi_contracts", 0) > 0:
                ct_ratios.append(float(bn_pt["oi_contracts"]) / match["oi_contracts"])

    usd_mult = float(np.clip(np.median(usd_ratios), 0.2, 8.0)) if usd_ratios else 1.0
    ct_mult = float(np.clip(np.median(ct_ratios), 0.2, 8.0)) if ct_ratios else usd_mult

    stitched_prefix = [
        {
            "time": p["time"],
            "oi_contracts": p["oi_contracts"] * ct_mult,
            "oi_usd": p["oi_usd"] * usd_mult,
        }
        for p in older_bb
    ]
    return [*stitched_prefix, *bn_sorted]


def compute_next_gainer_score(
    *,
    short_score: float,
    price_change_24h_pct: float,
    weighted_funding_8h_pct: float,
    oi_change_4h_pct: float,
    avg_basis_bps: float,
    volume_24h_usd: float,
    taker_ratio: float = 1.0,
    cvd_slope: float = 0.0,
) -> float:
    """Score pre-breakout candidates likely to enter Top Gainers next (0..100)."""
    # Prefer early ignition (-5%..+10% 24h) and taper off once already extended >+20%
    if price_change_24h_pct >= 25.0:
        stage_mult = 0.28
        ignition_pts = 0.0
    elif price_change_24h_pct >= 12.0:
        stage_mult = float(np.interp(price_change_24h_pct, [12.0, 25.0], [0.85, 0.35]))
        ignition_pts = 2.0
    elif price_change_24h_pct >= 0.0:
        stage_mult = 1.0
        ignition_pts = 7.0 if 1.0 <= price_change_24h_pct <= 9.0 else 3.0
    elif price_change_24h_pct >= -8.0:
        stage_mult = 0.90
        ignition_pts = 1.0
    else:
        stage_mult = 0.65
        ignition_pts = 0.0

    squeeze_pts = short_score * 0.52
    funding_pts = float(np.clip(max(0.0, -weighted_funding_8h_pct) / 0.03 * 16.0, 0.0, 16.0))
    oi_pts = float(np.clip(max(0.0, oi_change_4h_pct) / 5.0 * 12.0, 0.0, 12.0))
    basis_pts = float(np.clip(max(0.0, -avg_basis_bps) / 12.0 * 7.0, 0.0, 7.0))
    liq_pts = float(np.clip((np.log10(max(volume_24h_usd, 1.0)) - 6.0) * 3.5, 0.0, 10.0))
    flow_pts = float(np.clip(max(0.0, taker_ratio - 1.0) * 14.0 + max(0.0, cvd_slope) * 8.0, 0.0, 8.0))

    raw = float(np.clip(squeeze_pts + funding_pts + oi_pts + basis_pts + liq_pts + flow_pts + ignition_pts, 0.0, 100.0))
    return round(float(np.clip(raw * stage_mult, 0.0, 100.0)), 1)


def _tier1_fast_score(venues: list[VenueSnapshot], base: str, now_ts: int) -> ScannerRow:
    """Compute a rate-limit-free Tier-1 squeeze estimate from batch venue snapshots."""
    total_oi = sum(v.open_interest_usd for v in venues)
    total_vol = sum(v.volume_24h_usd for v in venues)
    bn_v = next((v for v in venues if v.venue == "binance"), None)
    price = bn_v.mark_price if bn_v else venues[0].mark_price
    p_24h = next((v.price_change_24h_pct for v in venues if v.price_change_24h_pct is not None), 0.0)

    valid_f = [v for v in venues if v.funding_rate_8h_pct is not None]
    f_oi = sum(v.open_interest_usd for v in valid_f)
    if valid_f and f_oi > 0:
        w_fund = sum((v.funding_rate_8h_pct or 0.0) * v.open_interest_usd for v in valid_f) / f_oi
    elif valid_f:
        w_fund = float(np.mean([v.funding_rate_8h_pct or 0.0 for v in valid_f]))
    else:
        w_fund = 0.0

    f_vals = [v.funding_rate_8h_pct for v in valid_f if v.funding_rate_8h_pct is not None]
    disp_bps = (max(f_vals) - min(f_vals)) * 100.0 if len(f_vals) >= 2 else 0.0
    avg_basis = (sum(v.basis_bps * v.open_interest_usd for v in venues) / total_oi) if total_oi > 0 else venues[0].basis_bps

    # Fast Tier-1 crowding + basis + dispersion heuristic (0..65 scale until deep-scored)
    disp_pts = float(np.clip(disp_bps / 3.0 * 8.0, 0.0, 8.0))
    neg_basis_pts = float(np.clip(max(0.0, -avg_basis) / 15.0 * 10.0, 0.0, 10.0))
    pos_basis_pts = float(np.clip(max(0.0, avg_basis) / 15.0 * 10.0, 0.0, 10.0))

    short_score = round(float(np.clip(max(0.0, -w_fund) / 0.04 * 42.0 + disp_pts + neg_basis_pts, 0.0, 68.0)), 1)
    long_score = round(float(np.clip(max(0.0, w_fund - 0.008) / 0.045 * 42.0 + disp_pts + pos_basis_pts, 0.0, 68.0)), 1)

    if w_fund <= -0.012:
        regime = DerivativesRegime.TRAPPED_SHORTS
    elif w_fund >= 0.022:
        regime = DerivativesRegime.CROWDED_LONGS
    elif p_24h >= 4.0:
        regime = DerivativesRegime.ORGANIC_UPTREND
    elif p_24h <= -4.0:
        regime = DerivativesRegime.ORGANIC_DOWNTREND
    else:
        regime = DerivativesRegime.BALANCED_CHOP

    if short_score >= long_score + 6.0 and short_score >= 28.0:
        bias = "SHORT_SQUEEZE"
    elif long_score >= short_score + 6.0 and long_score >= 28.0:
        bias = "LONG_SQUEEZE"
    else:
        bias = "NEUTRAL"

    next_gainer = compute_next_gainer_score(
        short_score=short_score,
        price_change_24h_pct=p_24h,
        weighted_funding_8h_pct=w_fund,
        oi_change_4h_pct=0.0,
        avg_basis_bps=avg_basis,
        volume_24h_usd=total_vol,
    )

    return ScannerRow(
        base=base,
        symbol=get_spec(base).binance,
        price=price,
        price_change_24h_pct=round(p_24h, 2),
        volume_24h_usd=round(total_vol, 0),
        oi_total_usd=round(total_oi, 0),
        oi_change_4h_pct=0.0,
        weighted_funding_8h_pct=round(w_fund, 5),
        funding_zscore=0.0,
        short_squeeze_score=short_score,
        long_squeeze_score=long_score,
        next_gainer_score=next_gainer,
        dominant_bias=bias,
        regime=regime,
        nearest_magnet_pct=None,
        nearest_magnet_usd=0.0,
        venues_online=len(venues),
        is_deep_scored=False,
        updated_at=now_ts,
    )


class MarketAggregator:
    def __init__(self) -> None:
        self.http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.http_timeout_seconds),
            headers={"User-Agent": "SqueezeRadarAI/1.0"},
        )
        self.binance = BinanceFuturesClient(self.http_client)
        self.bybit = BybitLinearClient(self.http_client)
        self.okx = OkxSwapClient(self.http_client)
        self.hyperliquid = HyperliquidClient(self.http_client)

        self.discovered_bases: set[str] = set(settings.universe)
        self.scanner_rows: list[ScannerRow] = []
        self.venue_map: dict[str, list[VenueSnapshot]] = {}
        self.liq_buffer: deque[LiveLiquidationEvent] = deque(maxlen=250)
        self._liq_by_base: dict[str, deque[LiveLiquidationEvent]] = {}
        self._liq_seen_ids: set[str] = set()
        self._bybit_liq_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=500)
        self._bybit_sub_queued: set[str] = set(settings.universe)
        self._liq_backfill_attempted: set[str] = set()
        self.ws_subscribers: set[asyncio.Queue] = set()
        self.last_refresh_ts: int = 0
        self.stop_event = asyncio.Event()
        self._bg_tasks: list[asyncio.Task] = []
        self._refresh_lock = asyncio.Lock()

        self._asset_cache: dict[str, tuple[float, AssetDetailResponse]] = {}
        self._backtest_cache: dict[tuple[str, str, float, int], tuple[float, EventBacktestResult]] = {}
        self._ai_cache: dict[tuple[str, str, float, str], tuple[float, AiStrategistThesis]] = {}
        self._funding_cache: dict[str, tuple[float, int, list[dict]]] = {}
        self._bybit_oi_cache: dict[tuple[str, str], tuple[float, int, list[dict]]] = {}
        self._ls_cache: dict[str, tuple[float, dict]] = {}

    async def start(self) -> None:
        self._bg_tasks = [
            asyncio.create_task(self._initial_warmup(), name="initial-warmup"),
            asyncio.create_task(self._scanner_loop(), name="scanner-loop"),
            asyncio.create_task(stream_binance_liquidations(self._on_liquidation, self.stop_event), name="ws-binance"),
            asyncio.create_task(
                stream_bybit_liquidations(
                    settings.universe,
                    self._on_liquidation,
                    self.stop_event,
                    dynamic_queue=self._bybit_liq_queue,
                ),
                name="ws-bybit",
            ),
            asyncio.create_task(
                stream_okx_liquidations(self._on_liquidation, self.stop_event, self.okx),
                name="ws-okx",
            ),
        ]

    def _queue_bybit_sub(self, base: str) -> None:
        if base in self._bybit_sub_queued:
            return
        self._bybit_sub_queued.add(base)
        try:
            self._bybit_liq_queue.put_nowait(base)
        except asyncio.QueueFull:
            pass

    async def _backfill_recent_liquidations(self, bases: list[str], per_base: int = 8) -> None:
        results = await asyncio.gather(
            *[self.okx.fetch_recent_liquidations(b, limit=per_base) for b in bases],
            return_exceptions=True,
        )
        batch: list[LiveLiquidationEvent] = []
        for res in results:
            if isinstance(res, list):
                batch.extend(res)
        batch.sort(key=lambda e: e.timestamp_ms)
        for evt in batch:
            await self._on_liquidation(evt)

    async def _initial_warmup(self) -> None:
        try:
            await self.refresh_scanner()
            # Subscribe Bybit WS to top ~140 liquid/gainer/squeeze contracts beyond the initial 24
            top_by_vol = sorted(self.scanner_rows, key=lambda r: r.volume_24h_usd, reverse=True)[:100]
            top_by_move = sorted(self.scanner_rows, key=lambda r: abs(r.price_change_24h_pct), reverse=True)[:40]
            for r in (*top_by_vol, *top_by_move):
                self._queue_bybit_sub(r.base)
            # Immediately backfill recent OKX liquidations so the Live Tape is never empty on launch
            await self._backfill_recent_liquidations(
                ["BTC", "ETH", "SOL", "XRP", "DOGE", "SUI", "PEPE", "BNB", "AVAX", "LINK"],
                per_base=6,
            )
            await self._broadcast_scanner()
        except Exception as exc:
            logger.warning("Initial scanner warmup error: %s", exc)

    async def stop(self) -> None:
        self.stop_event.set()
        for q in list(self.ws_subscribers):
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass
        for t in self._bg_tasks:
            t.cancel()
        try:
            await asyncio.wait_for(
                asyncio.gather(*self._bg_tasks, return_exceptions=True),
                timeout=2.0,
            )
        except asyncio.TimeoutError:
            pass
        try:
            await asyncio.wait_for(self.http_client.aclose(), timeout=1.5)
        except Exception:
            pass

    async def _on_liquidation(self, evt: LiveLiquidationEvent) -> None:
        if self.discovered_bases and evt.base not in self.discovered_bases:
            return
        if evt.id in self._liq_seen_ids:
            return
        self._liq_seen_ids.add(evt.id)
        if len(self._liq_seen_ids) > 2000:
            self._liq_seen_ids.clear()
        self.liq_buffer.appendleft(evt)
        per_coin = self._liq_by_base.get(evt.base)
        if per_coin is None:
            per_coin = deque(maxlen=40)
            self._liq_by_base[evt.base] = per_coin
        per_coin.appendleft(evt)
        payload = {"type": "liquidation", "data": evt.model_dump()}
        dead: list[asyncio.Queue] = []
        for q in self.ws_subscribers:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self.ws_subscribers.discard(q)

    async def _broadcast_scanner(self) -> None:
        payload = {
            "type": "scanner",
            "data": [r.model_dump() for r in self.scanner_rows],
            "liquidations": [e.model_dump() for e in list(self.liq_buffer)[:50]],
            "updated_at": self.last_refresh_ts,
        }
        for q in list(self.ws_subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def _scanner_loop(self) -> None:
        while not self.stop_event.is_set():
            await asyncio.sleep(settings.scanner_refresh_seconds)
            if self.stop_event.is_set():
                break
            try:
                await self.refresh_scanner()
                await self._broadcast_scanner()
            except Exception as exc:
                logger.warning("Scanner refresh loop error: %s", exc)

    async def _get_cached_funding_history(self, base: str, limit: int = 80) -> list[dict]:
        now = time.time()
        if base in self._funding_cache:
            ts, cached_req_limit, cached = self._funding_cache[base]
            if (now - ts) < 600.0 and cached_req_limit >= limit:
                return cached
        data: list[dict] = []
        try:
            data = await self.binance.fetch_funding_history(base, limit=min(3000, limit))
        except Exception:
            data = []
        if not data:
            try:
                data = await self.bybit.fetch_funding_history(base, limit=min(limit, 1000))
            except Exception:
                data = []
        if data:
            self._funding_cache[base] = (now, limit, data)
            return data
        return self._funding_cache.get(base, (0.0, 0, []))[2]

    async def _get_cached_bybit_oi_history(
        self,
        base: str,
        period: str,
        limit: int,
        ref_price: float | None = None,
    ) -> list[dict]:
        now = time.time()
        key = (base, period)
        if key in self._bybit_oi_cache:
            ts, cached_limit, cached = self._bybit_oi_cache[key]
            if (now - ts) < 180.0 and cached_limit >= limit:
                return cached
        try:
            data = await self.bybit.fetch_oi_history(
                base, period=period, limit=limit, ref_price=ref_price
            )
            if data:
                self._bybit_oi_cache[key] = (now, limit, data)
                return data
        except Exception as exc:
            logger.debug("Bybit deep OI history fetch failed for %s (%s): %s", base, period, exc)
        return self._bybit_oi_cache.get(key, (0.0, 0, []))[2]

    async def _fetch_oi_history_with_fallback(
        self,
        base: str,
        period: str = "15m",
        limit: int = 96,
        ref_price: float | None = None,
    ) -> list[dict]:
        try:
            hist = await self.binance.fetch_oi_history(base, period=period, limit=limit)
            if hist:
                return hist
        except Exception as exc:
            logger.debug("Binance OI history fallback to Bybit for %s (%s): %s", base, period, exc)
        try:
            return await self.bybit.fetch_oi_history(
                base, period=period, limit=limit, ref_price=ref_price
            )
        except Exception:
            return []

    async def _get_cached_ls_ratios(self, base: str, limit: int = 48) -> dict:
        now = time.time()
        if base in self._ls_cache:
            ts, cached = self._ls_cache[base]
            if (now - ts) < 180.0:
                return cached
        try:
            data = await self.binance.fetch_long_short_ratios(base, period="15m", limit=limit)
            if data:
                self._ls_cache[base] = (now, data)
                return data
        except Exception:
            pass
        return self._ls_cache.get(base, (0.0, {}))[1]

    async def _fetch_klines_with_fallback(self, base: str, interval: str, limit: int):
        try:
            bars = await self.binance.fetch_klines(base, interval=interval, limit=limit)
            if bars:
                return bars
        except Exception as exc:
            logger.debug("Binance klines fallback to Bybit for %s (%s): %s", base, interval, exc)
        try:
            return await self.bybit.fetch_klines(base, interval=interval, limit=limit)
        except Exception:
            return []

    async def _fetch_orderbook_with_fallback(self, base: str, limit: int = 500) -> dict | None:
        try:
            ob = await self.binance.fetch_orderbook(base, limit=limit)
            if ob and (ob.get("bids") or ob.get("asks")):
                return ob
        except Exception:
            pass
        try:
            return await self.bybit.fetch_orderbook(base, limit=min(limit, 200))
        except Exception:
            return None

    async def refresh_scanner(self) -> list[ScannerRow]:
        async with self._refresh_lock:
            discovered = await self.binance.fetch_active_usdt_perps()
            if not discovered:
                discovered = await self.bybit.discover_active_usdt_perps()
            all_bases = list(dict.fromkeys([*settings.universe, *discovered]))
            self.discovered_bases = set(all_bases)

            # Tier 1: Batch snapshots across ALL discovered contracts with zero per-symbol loops
            bn_res, bb_res, okx_res, hl_res = await asyncio.gather(
                self.binance.fetch_all_market_snapshots(all_bases, deep_bases=set()),
                self.bybit.fetch_all_market_snapshots(all_bases),
                self.okx.fetch_all_market_snapshots(all_bases, funding_bases=set()),
                self.hyperliquid.fetch_all_market_snapshots(all_bases),
                return_exceptions=True,
            )

            bn = bn_res if isinstance(bn_res, dict) else {}
            bb = bb_res if isinstance(bb_res, dict) else {}
            okx = okx_res if isinstance(okx_res, dict) else {}
            hl = hl_res if isinstance(hl_res, dict) else {}

            tier1_venues: dict[str, list[VenueSnapshot]] = {}
            tier1_rank_scores: list[tuple[str, float]] = []
            for base in all_bases:
                v_list = [src[base] for src in (bn, bb, okx, hl) if base in src]
                if not v_list:
                    continue
                tier1_venues[base] = v_list
                self.venue_map[base] = v_list

                total_vol = sum(v.volume_24h_usd for v in v_list)
                max_abs_f = max((abs(v.funding_rate_8h_pct or 0.0) for v in v_list), default=0.0)
                # Rank Tier-2 candidates by log10(volume) + extreme funding boost
                vol_rank = float(np.log10(max(total_vol, 1.0)))
                fund_boost = float(np.clip(max_abs_f / 0.02, 0.0, 2.5))
                tier1_rank_scores.append((base, vol_rank + fund_boost))

            # Pick top 16 Tier-2 deep symbols: always BTC + ETH + top 14 by volume & extreme |funding|
            tier1_rank_scores.sort(key=lambda x: x[1], reverse=True)
            deep_list: list[str] = [b for b in ("BTC", "ETH") if b in tier1_venues]
            for b, _ in tier1_rank_scores:
                if b not in deep_list:
                    deep_list.append(b)
                if len(deep_list) >= 16:
                    break
            deep_set = set(deep_list)

            # Fetch live Binance OI contracts + throttled OKX funding strictly for Tier-2 (25 symbols)
            bn_oi_map, okx_fund_map = await asyncio.gather(
                self.binance.fetch_open_interest_map(deep_list),
                self.okx.fetch_funding_map(deep_list),
            )
            for b in deep_list:
                for v in tier1_venues.get(b, []):
                    if v.venue == "binance" and b in bn_oi_map:
                        spec = get_spec(b)
                        v.open_interest_usd = bn_oi_map[b] * (v.mark_price * spec.binance_scale)
                    elif v.venue == "okx" and b in okx_fund_map:
                        v.funding_rate_8h_pct = okx_fund_map[b]

            sem = asyncio.Semaphore(8)

            async def _deep_score(base: str) -> ScannerRow:
                venues = tier1_venues[base]
                ref_px = next((v.mark_price for v in venues if v.mark_price > 0), None)
                async with sem:
                    c_res, oi_res, f_res, ls_res, ob_res = await asyncio.gather(
                        self._fetch_klines_with_fallback(base, interval="15m", limit=240),
                        self._fetch_oi_history_with_fallback(base, period="15m", limit=96, ref_price=ref_px),
                        self._get_cached_funding_history(base, limit=150),
                        self._get_cached_ls_ratios(base, limit=12),
                        self.bybit.fetch_orderbook(base, limit=200),
                        return_exceptions=True,
                    )

                candles = c_res if isinstance(c_res, list) else []
                oi_hist = oi_res if isinstance(oi_res, list) else []
                fund_hist = f_res if isinstance(f_res, list) else []
                ls_ratios = ls_res if isinstance(ls_res, dict) else {}
                orderbook_raw = ob_res if isinstance(ob_res, dict) else None

                price = candles[-1].close if candles else venues[0].mark_price
                total_oi = sum(v.open_interest_usd for v in venues)
                clusters = estimate_liquidation_clusters(candles, price, total_oi, oi_hist, interval="15m")
                ob_summary = summarize_orderbook(orderbook_raw, price)
                features = extract_quant_features(venues, candles, oi_hist, fund_hist, ls_ratios, clusters)
                short_score, long_score, _, _ = compute_squeeze_scores(features, ob_summary)

                if short_score >= long_score + 6.0 and short_score >= 32.0:
                    bias = "SHORT_SQUEEZE"
                    mag_pct = features.nearest_short_cluster_pct
                    mag_usd = features.nearest_short_cluster_usd
                elif long_score >= short_score + 6.0 and long_score >= 32.0:
                    bias = "LONG_SQUEEZE"
                    mag_pct = features.nearest_long_cluster_pct
                    mag_usd = features.nearest_long_cluster_usd
                else:
                    bias = "NEUTRAL"
                    mag_pct = features.nearest_short_cluster_pct
                    mag_usd = features.nearest_short_cluster_usd

                total_vol = round(sum(v.volume_24h_usd for v in venues), 0)
                next_gainer = compute_next_gainer_score(
                    short_score=short_score,
                    price_change_24h_pct=features.price_change_24h_pct,
                    weighted_funding_8h_pct=features.weighted_funding_8h_pct,
                    oi_change_4h_pct=features.oi_change_4h_pct,
                    avg_basis_bps=features.avg_basis_bps,
                    volume_24h_usd=total_vol,
                    taker_ratio=features.taker_buy_sell_ratio_1h,
                    cvd_slope=features.cvd_4h_slope,
                )

                return ScannerRow(
                    base=base,
                    symbol=get_spec(base).binance,
                    price=price,
                    price_change_24h_pct=features.price_change_24h_pct,
                    volume_24h_usd=total_vol,
                    oi_total_usd=features.oi_total_usd,
                    oi_change_4h_pct=features.oi_change_4h_pct,
                    weighted_funding_8h_pct=features.weighted_funding_8h_pct,
                    funding_zscore=features.funding_zscore,
                    short_squeeze_score=short_score,
                    long_squeeze_score=long_score,
                    next_gainer_score=next_gainer,
                    dominant_bias=bias,
                    regime=features.regime,
                    nearest_magnet_pct=mag_pct,
                    nearest_magnet_usd=mag_usd,
                    venues_online=len(venues),
                    is_deep_scored=True,
                    updated_at=int(time.time()),
                )

            deep_rows = await asyncio.gather(*[_deep_score(b) for b in deep_list])
            now_ts = int(time.time())
            tier1_rows = [
                _tier1_fast_score(venues, base, now_ts)
                for base, venues in tier1_venues.items()
                if base not in deep_set
            ]

            rows = [*deep_rows, *tier1_rows]
            rows.sort(
                key=lambda r: (r.is_deep_scored, max(r.short_squeeze_score, r.long_squeeze_score), r.volume_24h_usd),
                reverse=True,
            )
            self.scanner_rows = rows
            self.last_refresh_ts = now_ts
            return rows

    async def get_asset_detail(self, base: str, interval: str = "15m") -> AssetDetailResponse:
        b = base.upper().replace("USDT", "").replace("-SWAP", "").strip("/")
        if not b:
            raise ValueError("Empty symbol")

        self._queue_bybit_sub(b)

        # Ensure dynamic registry is populated if an unlisted/scaled ticker is requested early
        if b not in SPECIAL_SPECS and b not in DYNAMIC_SPECS:
            await self.binance.fetch_active_usdt_perps()

        now = time.time()
        cache_key = f"{b}:{interval}"
        if cache_key in self._asset_cache:
            ts, cached = self._asset_cache[cache_key]
            if now - ts < 12.0:
                return cached

        venues = [v.model_copy() for v in self.venue_map.get(b, [])]
        if not venues:
            bn, bb, okx, hl = await asyncio.gather(
                self.binance.fetch_all_market_snapshots([b], deep_bases={b}),
                self.bybit.fetch_all_market_snapshots([b]),
                self.okx.fetch_all_market_snapshots([b], funding_bases={b}),
                self.hyperliquid.fetch_all_market_snapshots([b]),
                return_exceptions=True,
            )
            for src in (bn, bb, okx, hl):
                if isinstance(src, dict) and b in src:
                    venues.append(src[b])

        need_bn_oi = any(v.venue == "binance" and v.open_interest_usd <= 0 for v in venues)
        need_okx_fund = any(v.venue == "okx" and v.funding_rate_8h_pct is None for v in venues)
        ref_px = next((v.mark_price for v in venues if v.mark_price > 0), None)

        chart_req = self._fetch_klines_with_fallback(b, interval=interval, limit=1000)
        chart_oi_req = self._fetch_oi_history_with_fallback(
            b, period=interval, limit=500, ref_price=ref_px
        )
        feat_candles_req = (
            self._fetch_klines_with_fallback(b, interval="15m", limit=240)
            if interval != "15m"
            else asyncio.sleep(0, result=None)
        )
        feat_oi_req = (
            self._fetch_oi_history_with_fallback(b, period="15m", limit=96, ref_price=ref_px)
            if interval != "15m"
            else asyncio.sleep(0, result=None)
        )
        bn_oi_req = (
            self.binance.fetch_open_interest_map([b])
            if need_bn_oi
            else asyncio.sleep(0, result={})
        )
        okx_fund_req = (
            self.okx.fetch_funding_map([b])
            if need_okx_fund
            else asyncio.sleep(0, result={})
        )
        fund_limit = _CHART_FUNDING_LIMITS.get(interval, 1000)
        (
            candles_res,
            chart_oi_res,
            feat_candles_res,
            feat_oi_res,
            fund_res,
            ls_res,
            ob_res,
            bn_oi_res,
            okx_fund_res,
        ) = await asyncio.gather(
            chart_req,
            chart_oi_req,
            feat_candles_req,
            feat_oi_req,
            self._get_cached_funding_history(b, limit=fund_limit),
            self._get_cached_ls_ratios(b, limit=48),
            self._fetch_orderbook_with_fallback(b, limit=500),
            bn_oi_req,
            okx_fund_req,
            return_exceptions=True,
        )

        candles = candles_res if isinstance(candles_res, list) else []
        chart_oi_hist = chart_oi_res if isinstance(chart_oi_res, list) else []

        if not venues and not candles:
            raise ValueError(f"Symbol {b} not found on tracked venues")

        feat_candles = (
            feat_candles_res if isinstance(feat_candles_res, list) and feat_candles_res else candles[-240:]
        )
        oi_hist = feat_oi_res if isinstance(feat_oi_res, list) and feat_oi_res else chart_oi_hist[-96:]
        fund_hist = fund_res if isinstance(fund_res, list) else []
        ls_ratios = ls_res if isinstance(ls_res, dict) else {}
        ob_raw = ob_res if isinstance(ob_res, dict) else None
        bn_oi_map = bn_oi_res if isinstance(bn_oi_res, dict) else {}
        okx_fund_map = okx_fund_res if isinstance(okx_fund_res, dict) else {}

        # Extend Binance's 30-day OI cap using paginated Bybit OI (re-priced at historical candle closes)
        spec = get_spec(b)
        step_sec = _INTERVAL_SECONDS.get(interval, 3600)
        if len(candles) >= 120 and (
            not chart_oi_hist or int(chart_oi_hist[0]["time"]) > candles[0].time + step_sec * 12
        ):
            bb_deep_oi = await self._get_cached_bybit_oi_history(
                b, period=interval, limit=min(len(candles), 1000), ref_price=ref_px
            )
            if bb_deep_oi:
                chart_oi_hist = stitch_deep_oi_history(
                    chart_oi_hist, bb_deep_oi, candles, bybit_scale=spec.bybit_scale, step_sec=step_sec
                )

        # Enrich Tier-1 Binance OI and OKX funding on-demand before scoring & caching
        for v in venues:
            if v.venue == "binance" and v.open_interest_usd <= 0:
                if b in bn_oi_map and v.mark_price > 0:
                    v.open_interest_usd = bn_oi_map[b] * (v.mark_price * spec.binance_scale)
                elif oi_hist:
                    v.open_interest_usd = float(oi_hist[-1].get("oi_usd") or 0.0)
            elif v.venue == "okx" and v.funding_rate_8h_pct is None and b in okx_fund_map:
                v.funding_rate_8h_pct = okx_fund_map[b]

        if venues:
            self.venue_map[b] = venues

        price = feat_candles[-1].close if feat_candles else (venues[0].mark_price if venues else 0.0)
        total_oi = sum(v.open_interest_usd for v in venues) or (oi_hist[-1]["oi_usd"] if oi_hist else 1.0)

        display_clusters = estimate_liquidation_clusters(
            candles, price, total_oi, chart_oi_hist, interval=interval
        )
        scoring_clusters = estimate_liquidation_clusters(
            feat_candles, price, total_oi, oi_hist, interval="15m"
        )

        ob_summary = summarize_orderbook(ob_raw, price)
        # Keep scoring funding window standardized to trailing 80 settlements across all chart timeframes
        features = extract_quant_features(
            venues, feat_candles, oi_hist, fund_hist[-80:], ls_ratios, scoring_clusters
        )
        short_score, long_score, brk_short, brk_long = compute_squeeze_scores(features, ob_summary)

        if short_score >= long_score + 6.0 and short_score >= 32.0:
            bias = "SHORT_SQUEEZE"
        elif long_score >= short_score + 6.0 and long_score >= 32.0:
            bias = "LONG_SQUEEZE"
        else:
            bias = "NEUTRAL"

        if (
            not self._liq_by_base.get(b)
            and b not in self._liq_backfill_attempted
            and any(v.venue == "okx" for v in venues)
        ):
            self._liq_backfill_attempted.add(b)
            await self._backfill_recent_liquidations([b], per_base=12)

        recent_liqs = list(self._liq_by_base.get(b) or [e for e in self.liq_buffer if e.base == b])[:40]
        swept_summary = estimate_recent_swept_liquidations(
            candles, price, total_oi, chart_oi_hist, interval=interval, recent_bars=8
        )
        detail = AssetDetailResponse(
            base=b,
            symbol=get_spec(b).binance,
            interval=interval,  # type: ignore[arg-type]
            updated_at=int(now),
            short_squeeze_score=short_score,
            long_squeeze_score=long_score,
            dominant_bias=bias,
            breakdown_short=brk_short,
            breakdown_long=brk_long,
            features=features,
            venues=venues,
            orderbook=ob_summary,
            clusters=display_clusters,
            candles=candles,
            oi_history=chart_oi_hist,
            funding_history=fund_hist,
            recent_liquidations=recent_liqs,
            swept_summary=swept_summary,
        )
        self._asset_cache[cache_key] = (now, detail)
        return detail

    async def run_backtest(
        self,
        base: str,
        direction: str = "SHORT_SQUEEZE",
        score_threshold: float = 40.0,
        lookback_days: int = 20,
    ) -> EventBacktestResult:
        b = base.upper().replace("USDT", "").replace("-SWAP", "").strip("/")
        if not b:
            raise ValueError("Empty symbol")

        self._queue_bybit_sub(b)

        if b not in SPECIAL_SPECS and b not in DYNAMIC_SPECS:
            await self.binance.fetch_active_usdt_perps()

        eff_days = min(20, max(7, lookback_days))
        key = (b, direction, score_threshold, eff_days)
        now = time.time()
        if key in self._backtest_cache:
            ts, cached = self._backtest_cache[key]
            if now - ts < 120.0:
                return cached

        await self.binance._ensure_funding_intervals()
        interval_hrs = self.binance._funding_intervals.get(get_spec(b).binance, 8.0)
        fund_limit = min(1000, int(eff_days * (24.0 / max(interval_hrs, 1.0)) + 30))
        ref_px = next((v.mark_price for v in self.venue_map.get(b, []) if v.mark_price > 0), None)

        limit_bars = min(500, eff_days * 24)
        c_res, oi_res, f_res = await asyncio.gather(
            self._fetch_klines_with_fallback(b, interval="1h", limit=limit_bars),
            self._fetch_oi_history_with_fallback(b, period="1h", limit=limit_bars, ref_price=ref_px),
            self._get_cached_funding_history(b, limit=fund_limit),
            return_exceptions=True,
        )
        candles_1h = c_res if isinstance(c_res, list) else []
        oi_1h = oi_res if isinstance(oi_res, list) else []
        fund_hist = f_res if isinstance(f_res, list) else []

        if not candles_1h:
            raise ValueError(f"Symbol {b} not found or lacks 1h history on tracked venues")

        res = run_squeeze_event_backtest(
            symbol=get_spec(b).binance,
            candles_1h=candles_1h,
            oi_hist_1h=oi_1h,
            funding_hist=fund_hist,
            direction=direction,
            score_threshold=score_threshold,
            lookback_days=eff_days,
        )
        self._backtest_cache[key] = (now, res)
        return res

    async def analyze_asset(
        self,
        base: str,
        direction: str | None = None,
        threshold: float = 40.0,
        force: bool = False,
        provider: str = "auto",
        model: str | None = None,
        api_key: str | None = None,
        ollama_base_url: str | None = None,
    ) -> AiStrategistThesis:
        b = base.upper().replace("USDT", "").replace("-SWAP", "").strip("/")
        detail = await self.get_asset_detail(b, interval="15m")
        bt_dir = direction or (
            "SHORT_SQUEEZE" if detail.short_squeeze_score >= detail.long_squeeze_score else "LONG_SQUEEZE"
        )
        cfg_digest = hashlib.sha256(
            f"{provider}|{model or ''}|{(api_key or '').strip()}".encode("utf-8")
        ).hexdigest()[:16]
        key = (b, bt_dir, threshold, cfg_digest)
        now = time.time()
        if not force and key in self._ai_cache:
            ts, cached = self._ai_cache[key]
            if now - ts < 60.0:
                return cached

        backtest = await self.run_backtest(b, direction=bt_dir, score_threshold=threshold, lookback_days=20)
        thesis = await generate_ai_thesis(
            detail,
            backtest,
            provider=provider,
            model_override=model,
            api_key_override=api_key,
            ollama_base_url_override=ollama_base_url,
        )
        self._ai_cache[key] = (now, thesis)
        return thesis
