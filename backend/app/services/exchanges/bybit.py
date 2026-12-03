"""Bybit v5 Linear Perpetuals async REST + live liquidation WebSocket adapter."""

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

BYBIT_API = "https://api.bybit.com"
BYBIT_WS = "wss://stream.bybit.com/v5/public/linear"

_liq_seq = itertools.count(1)

BYBIT_INTERVAL_MAP = {
    "15m": "15",
    "1h": "60",
    "4h": "240",
    "1d": "D",
}

BYBIT_OI_INTERVAL_MAP = {
    "15m": "15min",
    "1h": "1h",
    "4h": "4h",
    "1d": "1d",
}


def parse_bybit_liq_side(raw_side: str | None) -> str:
    # Bybit v5 allLiquidation S is the liquidated position side ("Buy" = Long liquidated)
    return "LONG_LIQ" if raw_side == "Buy" else "SHORT_LIQ"


def _normalize_bybit_kline_bar(
    *,
    ts_sec: int,
    o: float,
    h: float,
    l: float,
    c: float,
    turnover: float,
    scale: float = 1.0,
) -> dict:
    """Normalize a Bybit v5 OHLC + turnover bar and estimate taker CVD delta."""
    eff_scale = scale if scale > 0 else 1.0
    o_n, h_n, l_n, c_n = o / eff_scale, h / eff_scale, l / eff_scale, c / eff_scale
    rng = max(h_n - l_n, 1e-12)
    buy_share = max(0.2, min(0.8, 0.5 + 0.35 * ((c_n - o_n) / rng)))
    taker_buy_usd = turnover * buy_share
    return {
        "time": ts_sec,
        "open": o_n,
        "high": h_n,
        "low": l_n,
        "close": c_n,
        "volume": turnover,
        "taker_buy_volume": taker_buy_usd,
        "cvd_delta": taker_buy_usd - (turnover - taker_buy_usd),
    }


def parse_bybit_kline_ws(payload: dict, base: str, interval: str, scale: float = 1.0) -> dict | None:
    """Normalize a Bybit v5 kline WebSocket frame into a live candle message."""
    topic = payload.get("topic", "")
    bb_iv = BYBIT_INTERVAL_MAP.get(interval)
    if not bb_iv or not topic.startswith(f"kline.{bb_iv}."):
        return None
    rows = payload.get("data") or []
    if not rows:
        return None
    k = rows[-1]
    c = float(k.get("close") or 0.0)
    if c <= 0:
        return None
    candle = _normalize_bybit_kline_bar(
        ts_sec=int(int(k["start"]) // 1000),
        o=float(k["open"]),
        h=float(k["high"]),
        l=float(k["low"]),
        c=c,
        turnover=float(k.get("turnover") or 0.0),
        scale=scale,
    )
    return {
        "type": "kline",
        "base": base,
        "interval": interval,
        "price": candle["close"],
        "is_closed": bool(k.get("confirm", False)),
        "candle": candle,
    }


def parse_bybit_ticker_ws(payload: dict, base: str, scale: float = 1.0) -> dict | None:
    """Normalize a Bybit v5 tickers WebSocket snapshot/delta frame."""
    topic = payload.get("topic", "")
    if not topic.startswith("tickers."):
        return None
    data = payload.get("data") or {}
    if not isinstance(data, dict):
        return None
    eff_scale = scale if scale > 0 else 1.0
    last_raw = float(data.get("lastPrice") or 0.0)
    mark_raw = float(data.get("markPrice") or 0.0)
    index_raw = float(data.get("indexPrice") or 0.0)
    if last_raw <= 0 and mark_raw <= 0:
        return None
    return {
        "type": "mark",
        "venue": "bybit",
        "base": base,
        "last_price": (last_raw / eff_scale) if last_raw > 0 else None,
        "mark_price": (mark_raw / eff_scale) if mark_raw > 0 else (last_raw / eff_scale),
        "index_price": (index_raw / eff_scale) if index_raw > 0 else None,
        "ts_ms": int(payload.get("ts") or 0),
    }


class BybitLinearClient:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self._funding_intervals: dict[str, float] = {}
        self._active_bases: list[str] = []
        self._info_ts: float = 0.0

    async def _ensure_funding_intervals(self) -> dict[str, float]:
        """Cache Bybit per-symbol funding intervals and active USDT linear bases for 1 hour."""
        now = time.time()
        if self._funding_intervals and (now - self._info_ts) < 3600.0:
            return self._funding_intervals
        try:
            r = await self.client.get(
                f"{BYBIT_API}/v5/market/instruments-info",
                params={"category": "linear", "limit": 1000},
            )
            if r.status_code == 200 and r.json().get("retCode") == 0:
                from app.services.exchanges.symbols import register_binance_symbol

                intervals: dict[str, float] = {}
                bases: list[str] = []
                seen: set[str] = set()
                for item in r.json().get("result", {}).get("list", []):
                    sym = item.get("symbol", "")
                    mins = float(item.get("fundingInterval") or 480.0)
                    if sym and mins > 0:
                        intervals[sym] = mins / 60.0
                    if (
                        sym
                        and item.get("contractType") == "LinearPerpetual"
                        and item.get("quoteCoin") == "USDT"
                        and item.get("status") == "Trading"
                    ):
                        base = register_binance_symbol(sym)
                        if base not in seen:
                            seen.add(base)
                            bases.append(base)
                self._funding_intervals = intervals
                if bases:
                    self._active_bases = bases
                self._info_ts = now
        except Exception as exc:
            logger.debug("Bybit instruments-info fetch failed: %s", exc)
        return self._funding_intervals

    async def discover_active_usdt_perps(self) -> list[str]:
        """Discover active Bybit USDT linear perps as a fallback when Binance exchangeInfo is unavailable."""
        await self._ensure_funding_intervals()
        return self._active_bases

    def _norm_8h(self, raw_rate: float, symbol: str) -> float:
        interval_hrs = self._funding_intervals.get(symbol, 8.0)
        return raw_rate * (8.0 / interval_hrs) * 100.0

    async def fetch_all_market_snapshots(self, bases: list[str]) -> dict[str, VenueSnapshot]:
        t_req = self.client.get(f"{BYBIT_API}/v5/market/tickers", params={"category": "linear"})
        info_req = self._ensure_funding_intervals()
        r, _ = await asyncio.gather(t_req, info_req, return_exceptions=True)

        if not isinstance(r, httpx.Response) or r.status_code != 200:
            return {}
        payload = r.json()
        if payload.get("retCode") != 0:
            return {}
        tickers = {item["symbol"]: item for item in payload.get("result", {}).get("list", [])}

        out: dict[str, VenueSnapshot] = {}
        for base in bases:
            spec = get_spec(base)
            t = tickers.get(spec.bybit)
            if not t:
                continue
            mark_raw = float(t.get("markPrice") or 0)
            index_raw = float(t.get("indexPrice") or 0)
            if mark_raw <= 0:
                continue
            mark = mark_raw / spec.bybit_scale
            index = (index_raw / spec.bybit_scale) if index_raw > 0 else mark
            raw_funding = float(t.get("fundingRate") or 0)
            funding_8h_pct = self._norm_8h(raw_funding, spec.bybit)
            oi_usd = float(t.get("openInterestValue") or 0)
            vol_usd = float(t.get("turnover24h") or 0)
            basis_bps = ((mark - index) / index) * 10_000.0 if index > 0 else 0.0

            out[base] = VenueSnapshot(
                venue="bybit",
                symbol=spec.bybit,
                mark_price=mark,
                index_price=index,
                funding_rate_8h_pct=round(funding_8h_pct, 5),
                open_interest_usd=oi_usd,
                volume_24h_usd=vol_usd,
                basis_bps=round(basis_bps, 2),
                price_change_24h_pct=round(float(t.get("price24hPcnt") or 0) * 100.0, 2),
            )
        return out

    async def fetch_klines(self, base: str, interval: str = "15m", limit: int = 200) -> list[CandleBar]:
        """Fallback klines from Bybit v5 linear market when Binance is unavailable or unlisted."""
        spec = get_spec(base)
        bb_iv = BYBIT_INTERVAL_MAP.get(interval, "15")
        r = await self.client.get(
            f"{BYBIT_API}/v5/market/kline",
            params={"category": "linear", "symbol": spec.bybit, "interval": bb_iv, "limit": min(limit, 1000)},
        )
        r.raise_for_status()
        payload = r.json()
        if payload.get("retCode") != 0:
            return []
        rows = list(reversed(payload.get("result", {}).get("list", [])))
        bars: list[CandleBar] = []
        for row in rows:
            fields = _normalize_bybit_kline_bar(
                ts_sec=int(int(row[0]) // 1000),
                o=float(row[1]),
                h=float(row[2]),
                l=float(row[3]),
                c=float(row[4]),
                turnover=float(row[6] or 0),
                scale=spec.bybit_scale,
            )
            bars.append(CandleBar(**fields))
        return bars

    async def fetch_orderbook(self, base: str, limit: int = 200) -> dict:
        spec = get_spec(base)
        r = await self.client.get(
            f"{BYBIT_API}/v5/market/orderbook",
            params={"category": "linear", "symbol": spec.bybit, "limit": min(limit, 200)},
        )
        r.raise_for_status()
        res = r.json().get("result", {})
        bids = [[float(p) / spec.bybit_scale, float(q) * spec.bybit_scale] for p, q in res.get("b", [])]
        asks = [[float(p) / spec.bybit_scale, float(q) * spec.bybit_scale] for p, q in res.get("a", [])]
        return {"bids": bids, "asks": asks}

    async def fetch_oi_history(
        self,
        base: str,
        period: str = "15m",
        limit: int = 96,
        ref_price: float | None = None,
    ) -> list[dict]:
        """Fetch historical Open Interest from Bybit v5 linear market with pagination & contract scaling."""
        spec = get_spec(base)
        bb_period = BYBIT_OI_INTERVAL_MAP.get(period, "15min")
        target = max(1, min(limit, 1000))
        max_pages = max(1, (target + 199) // 200)

        rows_by_ts: dict[int, float] = {}
        cursor: str | None = None
        for _ in range(max_pages):
            remaining = target - len(rows_by_ts)
            if remaining <= 0:
                break
            page_limit = min(200, remaining)
            params: dict[str, str | int] = {
                "category": "linear",
                "symbol": spec.bybit,
                "intervalTime": bb_period,
                "limit": page_limit,
            }
            if cursor:
                params["cursor"] = cursor
            r = await self.client.get(f"{BYBIT_API}/v5/market/open-interest", params=params)
            if r.status_code != 200 or r.json().get("retCode") != 0:
                break
            res = r.json().get("result", {})
            batch = res.get("list", [])
            if not batch:
                break
            prev_count = len(rows_by_ts)
            for item in batch:
                ts = int(int(item["timestamp"]) // 1000)
                rows_by_ts[ts] = float(item.get("openInterest") or 0.0)
            next_cursor = res.get("nextPageCursor") or ""
            if not next_cursor or next_cursor == cursor or len(rows_by_ts) == prev_count or len(batch) < page_limit:
                break
            cursor = next_cursor

        if not rows_by_ts:
            return []

        if ref_price is not None and ref_price > 0:
            raw_contract_price = ref_price * spec.bybit_scale
        else:
            t_res = await self.client.get(
                f"{BYBIT_API}/v5/market/tickers",
                params={"category": "linear", "symbol": spec.bybit},
            )
            if t_res.status_code != 200 or t_res.json().get("retCode") != 0:
                return []
            t_list = t_res.json().get("result", {}).get("list", [])
            if not t_list:
                return []
            raw_contract_price = float(t_list[0].get("markPrice") or t_list[0].get("lastPrice") or 0.0)

        if raw_contract_price <= 0:
            return []

        sorted_ts = sorted(rows_by_ts.keys())[-target:]
        return [
            {
                "time": ts,
                "oi_contracts": rows_by_ts[ts],
                "oi_usd": rows_by_ts[ts] * raw_contract_price,
            }
            for ts in sorted_ts
        ]

    async def fetch_funding_history(self, base: str, limit: int = 60) -> list[dict]:
        """Fetch historical funding rates from Bybit v5 linear market normalized to 8h %."""
        spec = get_spec(base)
        await self._ensure_funding_intervals()
        target = max(1, min(limit, 1000))
        max_pages = max(1, (target + 199) // 200)
        all_by_ts: dict[int, float] = {}
        end_time_ms: int | None = None

        for _ in range(max_pages):
            remaining = target - len(all_by_ts)
            if remaining <= 0:
                break
            page_limit = min(200, remaining)
            params: dict[str, str | int] = {
                "category": "linear",
                "symbol": spec.bybit,
                "limit": page_limit,
            }
            if end_time_ms is not None:
                params["endTime"] = end_time_ms
            r = await self.client.get(f"{BYBIT_API}/v5/market/funding/history", params=params)
            if r.status_code != 200 or r.json().get("retCode") != 0:
                break
            batch = r.json().get("result", {}).get("list", [])
            if not batch:
                break
            earliest_ms: int | None = None
            for item in batch:
                ft_ms = int(item["fundingRateTimestamp"])
                ts = ft_ms // 1000
                all_by_ts[ts] = self._norm_8h(float(item.get("fundingRate") or 0.0), spec.bybit)
                if earliest_ms is None or ft_ms < earliest_ms:
                    earliest_ms = ft_ms
            if len(batch) < page_limit or earliest_ms is None:
                break
            end_time_ms = earliest_ms - 1000

        return [
            {"time": ts, "funding_pct": all_by_ts[ts]}
            for ts in sorted(all_by_ts.keys())
        ][-target:]


async def stream_bybit_liquidations(
    bases: list[str],
    on_event: Callable[[LiveLiquidationEvent], Awaitable[None]],
    stop_event: asyncio.Event,
    dynamic_queue: asyncio.Queue[str] | None = None,
) -> None:
    """Subscribe to Bybit allLiquidation.<symbol> channels (initial + dynamically queued bases)."""
    subscribed_args: list[str] = [f"allLiquidation.{get_spec(b).bybit}" for b in bases]
    subscribed_set: set[str] = set(subscribed_args)
    backoff = 1.0
    while not stop_event.is_set():
        hb_task: asyncio.Task | None = None
        sub_task: asyncio.Task | None = None
        try:
            async with websockets.connect(BYBIT_WS, ping_interval=None) as ws:
                backoff = 1.0
                for i in range(0, len(subscribed_args), 10):
                    await ws.send(json.dumps({"op": "subscribe", "args": subscribed_args[i : i + 10]}))
                logger.info("Connected to Bybit allLiquidation WebSocket (%d symbols)", len(subscribed_args))

                async def _heartbeat() -> None:
                    while not stop_event.is_set():
                        await asyncio.sleep(20.0)
                        await ws.send(json.dumps({"op": "ping"}))

                async def _watch_dynamic_subs() -> None:
                    if dynamic_queue is None:
                        return
                    while not stop_event.is_set():
                        first = await dynamic_queue.get()
                        pending: list[str] = [first]
                        while len(pending) < 50:
                            try:
                                pending.append(dynamic_queue.get_nowait())
                            except asyncio.QueueEmpty:
                                break
                        new_topics: list[str] = []
                        for b in pending:
                            topic = f"allLiquidation.{get_spec(b).bybit}"
                            if topic not in subscribed_set:
                                subscribed_set.add(topic)
                                subscribed_args.append(topic)
                                new_topics.append(topic)
                        for i in range(0, len(new_topics), 10):
                            await ws.send(json.dumps({"op": "subscribe", "args": new_topics[i : i + 10]}))

                hb_task = asyncio.create_task(_heartbeat())
                if dynamic_queue is not None:
                    sub_task = asyncio.create_task(_watch_dynamic_subs())
                while not stop_event.is_set():
                    raw = await asyncio.wait_for(ws.recv(), timeout=60.0)
                    msg = json.loads(raw)
                    topic = msg.get("topic", "")
                    if not topic.startswith("allLiquidation."):
                        continue
                    items = msg.get("data", [])
                    if isinstance(items, dict):
                        items = [items]
                    for item in items:
                        sym = item.get("s") or topic.split(".", 1)[1]
                        base = base_from_venue_symbol(sym)
                        if not base:
                            continue
                        spec = get_spec(base)
                        price = float(item.get("p") or 0)
                        raw_qty = float(item.get("v") or 0)
                        notional = price * raw_qty
                        liq_side = parse_bybit_liq_side(item.get("S"))
                        ts = int(item.get("T") or msg.get("ts") or 0)
                        evt = LiveLiquidationEvent(
                            id=f"bb-{sym}-{ts}-{next(_liq_seq)}",
                            venue="bybit",
                            symbol=sym,
                            base=base,
                            side=liq_side,  # type: ignore[arg-type]
                            price=price / spec.bybit_scale,
                            qty=raw_qty * spec.bybit_scale,
                            notional_usd=round(notional, 2),
                            timestamp_ms=ts,
                            is_whale=notional >= 100_000.0,
                        )
                        await on_event(evt)
        except Exception as exc:
            if stop_event.is_set():
                break
            logger.warning("Bybit WS disconnected (%s), reconnecting in %.1fs", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 30.0)
        finally:
            if hb_task:
                hb_task.cancel()
            if sub_task:
                sub_task.cancel()


async def stream_bybit_asset_feed(
    base: str,
    interval: str,
    on_message: Callable[[dict], Awaitable[None]],
    stop_event: asyncio.Event,
    first_frame_timeout: float = 3.0,
) -> bool:
    """Stream real-time kline + ticker updates from Bybit Linear WS; return False if unlisted/unavailable."""
    spec = get_spec(base)
    bb_iv = BYBIT_INTERVAL_MAP.get(interval, "15")
    args = [f"kline.{bb_iv}.{spec.bybit}", f"tickers.{spec.bybit}"]
    got_any_frame = False
    hb_task: asyncio.Task | None = None
    try:
        async with websockets.connect(
            BYBIT_WS, open_timeout=4.0, close_timeout=0.5, ping_interval=None
        ) as ws:
            await ws.send(json.dumps({"op": "subscribe", "args": args}))

            async def _heartbeat() -> None:
                while not stop_event.is_set():
                    await asyncio.sleep(20.0)
                    await ws.send(json.dumps({"op": "ping"}))

            hb_task = asyncio.create_task(_heartbeat())
            while not stop_event.is_set():
                timeout = first_frame_timeout if not got_any_frame else 30.0
                raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                payload = json.loads(raw)
                if payload.get("op") == "subscribe" and payload.get("success") is False:
                    logger.debug("Bybit subscribe rejected for %s: %s", base, payload.get("ret_msg"))
                    return False
                msg = parse_bybit_kline_ws(payload, base=base, interval=interval, scale=spec.bybit_scale)
                if msg is None:
                    msg = parse_bybit_ticker_ws(payload, base=base, scale=spec.bybit_scale)
                if msg is not None:
                    got_any_frame = True
                    await on_message(msg)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("Bybit asset stream ended for %s (%s): %s", base, interval, exc)
    finally:
        if hb_task:
            hb_task.cancel()
    return got_any_frame
