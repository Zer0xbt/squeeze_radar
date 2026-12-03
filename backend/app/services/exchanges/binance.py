"""Binance Futures async REST + live liquidation WebSocket adapter."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from typing import Awaitable, Callable

import httpx
import websockets

from app.models.schemas import CandleBar, LiveLiquidationEvent, VenueSnapshot
from app.services.exchanges.symbols import base_from_venue_symbol, get_spec

logger = logging.getLogger(__name__)

BINANCE_FAPI = "https://fapi.binance.com"
BINANCE_WS = "wss://fstream.binance.com/stream?streams=!forceOrder@arr"

_liq_seq = itertools.count(1)


class BinanceFuturesClient:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self._funding_intervals: dict[str, float] = {}
        self._funding_info_ts: float = 0.0
        self._active_bases: list[str] = []
        self._exchange_info_ts: float = 0.0
        self._rate_limited_until: float = 0.0

    def _is_rate_limited(self) -> bool:
        return time.time() < self._rate_limited_until

    def _check_rate_limit(self, r: httpx.Response) -> bool:
        if r.status_code not in (418, 429):
            return False
        raw_retry = r.headers.get("Retry-After") or r.headers.get("retry-after")
        wait_s = 120.0
        if raw_retry:
            try:
                wait_s = max(30.0, min(3600.0, float(raw_retry)))
            except ValueError:
                pass
        already = self._is_rate_limited()
        self._rate_limited_until = max(self._rate_limited_until, time.time() + wait_s)
        if not already:
            logger.warning("Binance Futures HTTP %s rate limit; pausing Binance REST for %.0fs (using fallback venues)", r.status_code, wait_s)
        return True

    async def fetch_active_usdt_perps(self) -> list[str]:
        """Discover all active TRADING USDT-M perpetual contracts on Binance Futures (cached 1h)."""
        now = time.time()
        if self._active_bases and (now - self._exchange_info_ts) < 3600.0:
            return self._active_bases
        if self._is_rate_limited():
            return self._active_bases
        try:
            r = await self.client.get(f"{BINANCE_FAPI}/fapi/v1/exchangeInfo")
            if self._check_rate_limit(r):
                return self._active_bases
            if r.status_code == 200:
                bases: list[str] = []
                seen: set[str] = set()
                for sym_info in r.json().get("symbols", []):
                    if (
                        sym_info.get("contractType") == "PERPETUAL"
                        and sym_info.get("quoteAsset") == "USDT"
                        and sym_info.get("status") == "TRADING"
                    ):
                        sym = sym_info.get("symbol", "")
                        if not sym:
                            continue
                        from app.services.exchanges.symbols import register_binance_symbol

                        base = register_binance_symbol(sym)
                        if base not in seen:
                            seen.add(base)
                            bases.append(base)
                if bases:
                    self._active_bases = bases
                    self._exchange_info_ts = now
        except Exception as exc:
            logger.warning("Binance exchangeInfo fetch failed: %s", exc)
        return self._active_bases

    async def _ensure_funding_intervals(self) -> dict[str, float]:
        """Cache Binance per-symbol funding intervals (4h / 8h / etc.) for 1 hour."""
        now = time.time()
        if self._funding_intervals and (now - self._funding_info_ts) < 3600.0:
            return self._funding_intervals
        if self._is_rate_limited():
            return self._funding_intervals
        try:
            r = await self.client.get(f"{BINANCE_FAPI}/fapi/v1/fundingInfo")
            if self._check_rate_limit(r):
                return self._funding_intervals
            if r.status_code == 200:
                intervals: dict[str, float] = {}
                for item in r.json():
                    sym = item.get("symbol")
                    hrs = float(item.get("fundingIntervalHours") or 8.0)
                    if sym and hrs > 0:
                        intervals[sym] = hrs
                self._funding_intervals = intervals
                self._funding_info_ts = now
        except Exception as exc:
            logger.debug("Binance fundingInfo fetch failed: %s", exc)
        return self._funding_intervals

    def _norm_8h(self, raw_rate: float, symbol: str) -> float:
        interval_hrs = self._funding_intervals.get(symbol, 8.0)
        return raw_rate * (8.0 / interval_hrs) * 100.0

    async def fetch_all_market_snapshots(
        self,
        bases: list[str],
        deep_bases: set[str] | None = None,
    ) -> dict[str, VenueSnapshot]:
        """Fetch 24h ticker + premiumIndex + fundingInfo across all bases, and per-symbol OI only for deep_bases."""
        if self._is_rate_limited():
            return {}
        ticker_req = self.client.get(f"{BINANCE_FAPI}/fapi/v1/ticker/24hr")
        prem_req = self.client.get(f"{BINANCE_FAPI}/fapi/v1/premiumIndex")
        info_req = self._ensure_funding_intervals()
        ticker_res, prem_res, _ = await asyncio.gather(ticker_req, prem_req, info_req, return_exceptions=True)

        tickers: dict[str, dict] = {}
        prems: dict[str, dict] = {}
        if isinstance(ticker_res, httpx.Response):
            self._check_rate_limit(ticker_res)
            if ticker_res.status_code == 200:
                tickers = {item["symbol"]: item for item in ticker_res.json()}
        if isinstance(prem_res, httpx.Response):
            self._check_rate_limit(prem_res)
            if prem_res.status_code == 200:
                prems = {item["symbol"]: item for item in prem_res.json()}
        if self._is_rate_limited():
            return {}

        # Cap per-symbol /openInterest calls strictly to deep_bases (<= 25) to avoid rate limits
        target_oi_bases = list(deep_bases) if deep_bases is not None else bases[:25]
        oi_sem = asyncio.Semaphore(10)

        async def _get_oi(base: str) -> tuple[str, float | None]:
            spec = get_spec(base)
            if spec.binance not in tickers:
                return base, None
            async with oi_sem:
                try:
                    r = await self.client.get(
                        f"{BINANCE_FAPI}/fapi/v1/openInterest",
                        params={"symbol": spec.binance},
                    )
                    if r.status_code == 200:
                        return base, float(r.json()["openInterest"])
                except Exception:
                    pass
                return base, None

        oi_results = await asyncio.gather(*[_get_oi(b) for b in target_oi_bases])
        oi_map = dict(oi_results)

        out: dict[str, VenueSnapshot] = {}
        for base in bases:
            spec = get_spec(base)
            t = tickers.get(spec.binance)
            p = prems.get(spec.binance)
            if not t or not p:
                continue
            mark_raw = float(p.get("markPrice", 0) or 0)
            index_raw = float(p.get("indexPrice", 0) or 0)
            if mark_raw <= 0:
                continue
            mark = mark_raw / spec.binance_scale
            index = (index_raw / spec.binance_scale) if index_raw > 0 else mark
            raw_funding = float(p.get("lastFundingRate", 0) or 0)
            funding_8h_pct = self._norm_8h(raw_funding, spec.binance)
            oi_contracts = oi_map.get(base)
            oi_usd = (oi_contracts * mark_raw) if oi_contracts is not None else 0.0
            vol_usd = float(t.get("quoteVolume", 0) or 0)
            basis_bps = ((mark - index) / index) * 10_000.0 if index > 0 else 0.0

            out[base] = VenueSnapshot(
                venue="binance",
                symbol=spec.binance,
                mark_price=mark,
                index_price=index,
                funding_rate_8h_pct=round(funding_8h_pct, 5),
                open_interest_usd=oi_usd,
                volume_24h_usd=vol_usd,
                basis_bps=round(basis_bps, 2),
                price_change_24h_pct=float(t.get("priceChangePercent", 0) or 0),
            )
        return out

    async def fetch_open_interest_map(self, bases: list[str]) -> dict[str, float]:
        """Fetch live Open Interest contracts for a bounded list of deep-scored symbols."""
        if self._is_rate_limited():
            return {}
        sem = asyncio.Semaphore(10)

        async def _get_oi(base: str) -> tuple[str, float | None]:
            if self._is_rate_limited():
                return base, None
            spec = get_spec(base)
            async with sem:
                try:
                    r = await self.client.get(
                        f"{BINANCE_FAPI}/fapi/v1/openInterest",
                        params={"symbol": spec.binance},
                    )
                    if self._check_rate_limit(r):
                        return base, None
                    if r.status_code == 200:
                        return base, float(r.json()["openInterest"])
                except Exception:
                    pass
                return base, None

        results = await asyncio.gather(*[_get_oi(b) for b in bases])
        return {b: oi for b, oi in results if oi is not None}

    async def fetch_klines(self, base: str, interval: str = "15m", limit: int = 200) -> list[CandleBar]:
        if self._is_rate_limited():
            return []
        spec = get_spec(base)
        r = await self.client.get(
            f"{BINANCE_FAPI}/fapi/v1/klines",
            params={"symbol": spec.binance, "interval": interval, "limit": limit},
        )
        if self._check_rate_limit(r):
            return []
        r.raise_for_status()
        bars: list[CandleBar] = []
        for row in r.json():
            fields = _normalize_kline_bar(
                ts_sec=int(row[0] // 1000),
                o=float(row[1]),
                h=float(row[2]),
                l=float(row[3]),
                c=float(row[4]),
                vol=float(row[5]),
                taker_buy=float(row[9]),
                scale=spec.binance_scale,
            )
            bars.append(CandleBar(**fields))
        return bars

    async def fetch_oi_history(self, base: str, period: str = "15m", limit: int = 96) -> list[dict]:
        if self._is_rate_limited():
            return []
        spec = get_spec(base)
        r = await self.client.get(
            f"{BINANCE_FAPI}/futures/data/openInterestHist",
            params={"symbol": spec.binance, "period": period, "limit": limit},
        )
        if self._check_rate_limit(r) or r.status_code != 200:
            return []
        return [
            {
                "time": int(item["timestamp"] // 1000),
                "oi_contracts": float(item["sumOpenInterest"]),
                "oi_usd": float(item["sumOpenInterestValue"]),
            }
            for item in r.json()
        ]

    async def fetch_funding_history(self, base: str, limit: int = 60) -> list[dict]:
        if self._is_rate_limited():
            return []
        spec = get_spec(base)
        await self._ensure_funding_intervals()
        if self._is_rate_limited():
            return []

        target = max(1, min(limit, 3000))
        all_by_time: dict[int, float] = {}
        end_time_ms: int | None = None
        max_pages = max(1, (target + 999) // 1000)

        for _ in range(max_pages):
            remaining = target - len(all_by_time)
            if remaining <= 0:
                break
            page_limit = min(1000, remaining)
            params: dict[str, str | int] = {"symbol": spec.binance, "limit": page_limit}
            if end_time_ms is not None:
                params["endTime"] = end_time_ms
            r = await self.client.get(f"{BINANCE_FAPI}/fapi/v1/fundingRate", params=params)
            if self._check_rate_limit(r) or r.status_code != 200:
                break
            batch = r.json()
            if not isinstance(batch, list) or not batch:
                break
            earliest_ms: int | None = None
            for item in batch:
                ft_ms = int(item["fundingTime"])
                ts = ft_ms // 1000
                all_by_time[ts] = self._norm_8h(float(item["fundingRate"]), spec.binance)
                if earliest_ms is None or ft_ms < earliest_ms:
                    earliest_ms = ft_ms
            if len(batch) < page_limit or earliest_ms is None:
                break
            end_time_ms = earliest_ms - 1000

        return [
            {"time": ts, "funding_pct": all_by_time[ts]}
            for ts in sorted(all_by_time.keys())
        ][-target:]

    async def fetch_long_short_ratios(self, base: str, period: str = "15m", limit: int = 48) -> dict:
        if self._is_rate_limited():
            return {"top": [], "global": [], "taker": []}
        spec = get_spec(base)
        top_req = self.client.get(
            f"{BINANCE_FAPI}/futures/data/topLongShortPositionRatio",
            params={"symbol": spec.binance, "period": period, "limit": limit},
        )
        glob_req = self.client.get(
            f"{BINANCE_FAPI}/futures/data/globalLongShortAccountRatio",
            params={"symbol": spec.binance, "period": period, "limit": limit},
        )
        taker_req = self.client.get(
            f"{BINANCE_FAPI}/futures/data/takerlongshortRatio",
            params={"symbol": spec.binance, "period": period, "limit": limit},
        )
        top_r, glob_r, taker_r = await asyncio.gather(top_req, glob_req, taker_req, return_exceptions=True)

        for resp in (top_r, glob_r, taker_r):
            if isinstance(resp, httpx.Response):
                self._check_rate_limit(resp)

        top_list = top_r.json() if isinstance(top_r, httpx.Response) and top_r.status_code == 200 else []
        glob_list = glob_r.json() if isinstance(glob_r, httpx.Response) and glob_r.status_code == 200 else []
        taker_list = taker_r.json() if isinstance(taker_r, httpx.Response) and taker_r.status_code == 200 else []
        return {
            "top": top_list,
            "global": glob_list,
            "taker": taker_list,
        }

    async def fetch_orderbook(self, base: str, limit: int = 500) -> dict:
        if self._is_rate_limited():
            return {}
        spec = get_spec(base)
        r = await self.client.get(
            f"{BINANCE_FAPI}/fapi/v1/depth",
            params={"symbol": spec.binance, "limit": limit},
        )
        if self._check_rate_limit(r):
            return {}
        r.raise_for_status()
        data = r.json()
        bids = [[float(p) / spec.binance_scale, float(q) * spec.binance_scale] for p, q in data.get("bids", [])]
        asks = [[float(p) / spec.binance_scale, float(q) * spec.binance_scale] for p, q in data.get("asks", [])]
        return {"bids": bids, "asks": asks}


async def stream_binance_liquidations(
    on_event: Callable[[LiveLiquidationEvent], Awaitable[None]],
    stop_event: asyncio.Event,
) -> None:
    """Connect to Binance Futures !forceOrder@arr stream with automatic exponential backoff."""
    backoff = 1.0
    while not stop_event.is_set():
        try:
            async with websockets.connect(BINANCE_WS, ping_interval=20, ping_timeout=20) as ws:
                backoff = 1.0
                logger.info("Connected to Binance liquidation WebSocket")
                async for raw in ws:
                    if stop_event.is_set():
                        break
                    msg = json.loads(raw)
                    order = msg.get("data", {}).get("o")
                    if not order:
                        continue
                    sym = order.get("s", "")
                    base = base_from_venue_symbol(sym)
                    if not base:
                        continue
                    spec = get_spec(base)
                    price = float(order.get("ap") or order.get("p") or 0)
                    raw_qty = float(order.get("q") or 0)
                    notional = price * raw_qty
                    norm_price = price / spec.binance_scale
                    scaled_qty = raw_qty * spec.binance_scale
                    # Binance forceOrder S="BUY" means short liquidated (forced buyback)
                    liq_side = "SHORT_LIQ" if order.get("S") == "BUY" else "LONG_LIQ"
                    ts = int(order.get("T") or msg.get("data", {}).get("E") or 0)
                    evt = LiveLiquidationEvent(
                        id=f"bn-{sym}-{ts}-{next(_liq_seq)}",
                        venue="binance",
                        symbol=sym,
                        base=base,
                        side=liq_side,
                        price=norm_price,
                        qty=scaled_qty,
                        notional_usd=round(notional, 2),
                        timestamp_ms=ts,
                        is_whale=notional >= 100_000.0,
                    )
                    await on_event(evt)
        except Exception as exc:
            if stop_event.is_set():
                break
            logger.warning("Binance WS disconnected (%s), reconnecting in %.1fs", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 30.0)


def _normalize_kline_bar(
    *,
    ts_sec: int,
    o: float,
    h: float,
    l: float,
    c: float,
    vol: float,
    taker_buy: float,
    scale: float = 1.0,
) -> dict:
    """Normalize Binance kline OHLCV values using the venue scale factor."""
    eff_scale = scale if scale > 0 else 1.0
    taker_sell = max(0.0, vol - taker_buy)
    return {
        "time": ts_sec,
        "open": o / eff_scale,
        "high": h / eff_scale,
        "low": l / eff_scale,
        "close": c / eff_scale,
        "volume": vol * c,
        "taker_buy_volume": taker_buy * c,
        "cvd_delta": (taker_buy - taker_sell) * c,
    }


def parse_binance_kline_ws(payload: dict, base: str, interval: str, scale: float = 1.0) -> dict | None:
    """Normalize a Binance Futures combined @kline WebSocket frame into a live candle message."""
    data = payload.get("data", payload)
    k = data.get("k")
    if not isinstance(k, dict) or k.get("i") != interval:
        return None
    close_raw = float(k.get("c") or 0.0)
    if close_raw <= 0:
        return None
    candle = _normalize_kline_bar(
        ts_sec=int(k["t"] // 1000),
        o=float(k["o"]),
        h=float(k["h"]),
        l=float(k["l"]),
        c=close_raw,
        vol=float(k.get("v") or 0.0),
        taker_buy=float(k.get("V") or 0.0),
        scale=scale,
    )
    return {
        "type": "kline",
        "base": base,
        "interval": interval,
        "price": candle["close"],
        "is_closed": bool(k.get("x", False)),
        "candle": candle,
    }


def parse_binance_mark_ws(payload: dict, base: str, scale: float = 1.0) -> dict | None:
    """Normalize a Binance Futures combined @markPrice@1s WebSocket frame."""
    data = payload.get("data", payload)
    if data.get("e") != "markPriceUpdate":
        return None
    eff_scale = scale if scale > 0 else 1.0
    mark_raw = float(data.get("p") or 0.0)
    if mark_raw <= 0:
        return None
    index_raw = float(data.get("i") or 0.0)
    return {
        "type": "mark",
        "venue": "binance",
        "base": base,
        "mark_price": mark_raw / eff_scale,
        "index_price": (index_raw / eff_scale) if index_raw > 0 else None,
        "ts_ms": int(data.get("E") or 0),
    }


async def stream_binance_asset_feed(
    base: str,
    interval: str,
    on_message: Callable[[dict], Awaitable[None]],
    stop_event: asyncio.Event,
    first_frame_timeout: float = 3.0,
) -> bool:
    """Stream real-time kline + mark price ticks from Binance WS; return False if silent/unavailable."""
    spec = get_spec(base)
    sym_lower = spec.binance.lower()
    url = f"wss://fstream.binance.com/stream?streams={sym_lower}@kline_{interval}/{sym_lower}@markPrice@1s"
    got_any_frame = False
    try:
        async with websockets.connect(
            url, open_timeout=3.5, close_timeout=0.2, ping_interval=20, ping_timeout=20
        ) as ws:
            while not stop_event.is_set():
                timeout = first_frame_timeout if not got_any_frame else 30.0
                raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                payload = json.loads(raw)
                msg = parse_binance_kline_ws(payload, base=base, interval=interval, scale=spec.binance_scale)
                if msg is None:
                    msg = parse_binance_mark_ws(payload, base=base, scale=spec.binance_scale)
                if msg is not None:
                    got_any_frame = True
                    await on_message(msg)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("Binance asset stream ended for %s (%s): %s", base, interval, exc)
    return got_any_frame

