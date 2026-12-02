"""OKX v5 Perpetual Swap async REST + live liquidation WebSocket adapter."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from typing import Awaitable, Callable

import httpx
import websockets

from app.models.schemas import LiveLiquidationEvent, VenueSnapshot
from app.services.exchanges.symbols import base_from_venue_symbol, get_spec

logger = logging.getLogger(__name__)

OKX_API = "https://www.okx.com"
OKX_WS = "wss://ws.okx.com/ws/v5/public"

_liq_seq = itertools.count(1)


def parse_okx_liq_block(
    block: dict,
    ct_mult: float,
    base: str,
    *,
    deterministic_id: bool = False,
) -> list[LiveLiquidationEvent]:
    """Parse an OKX SWAP liquidation-orders block (shared by WS and REST backfill)."""
    inst_id = block.get("instId", "")
    if ct_mult <= 0:
        return []
    events: list[LiveLiquidationEvent] = []
    for d in block.get("details", []):
        px = float(d.get("bkPx") or 0)
        sz = float(d.get("sz") or 0)
        pos_side = d.get("posSide", "")
        side_raw = d.get("side", "")
        is_short = pos_side == "short" or (pos_side == "net" and side_raw == "buy")
        liq_side = "SHORT_LIQ" if is_short else "LONG_LIQ"
        ts = int(d.get("ts") or 0)
        qty_base = sz * ct_mult
        notional = px * qty_base
        if notional <= 0:
            continue
        evt_id = (
            f"okx-{inst_id}-{ts}-{sz}-{pos_side}-{side_raw}"
            if deterministic_id
            else f"okx-{inst_id}-{ts}-{next(_liq_seq)}"
        )
        events.append(
            LiveLiquidationEvent(
                id=evt_id,
                venue="okx",
                symbol=inst_id,
                base=base,
                side=liq_side,
                price=px,
                qty=qty_base,
                notional_usd=round(notional, 2),
                timestamp_ms=ts,
                is_whale=notional >= 100_000.0,
            )
        )
    return events


def normalize_okx_funding_8h_pct(item: dict) -> float:
    """Normalize an OKX funding-rate payload item to an 8-hour percentage."""
    raw_rate = float(item.get("fundingRate") or 0.0)
    ft = item.get("fundingTime")
    next_ft = item.get("nextFundingTime")
    interval_hrs = 8.0
    if ft is not None and next_ft is not None:
        try:
            diff_hrs = (int(next_ft) - int(ft)) / 3_600_000.0
            if 0 < diff_hrs <= 24.0:
                interval_hrs = diff_hrs
        except (TypeError, ValueError):
            pass
    return raw_rate * (8.0 / interval_hrs) * 100.0


class OkxSwapClient:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self._sem = asyncio.Semaphore(4)
        self._ct_multipliers: dict[str, float] = {}
        self._ct_ts: float = 0.0

    async def fetch_contract_multipliers(self, force: bool = False) -> dict[str, float]:
        """Fetch and cache exact contract size (ctVal in base coin) for SWAP instruments."""
        now = time.time()
        if not force and self._ct_multipliers and (now - self._ct_ts) < 3600.0:
            return self._ct_multipliers
        try:
            r = await self.client.get(f"{OKX_API}/api/v5/public/instruments", params={"instType": "SWAP"})
            if r.status_code == 200:
                parsed = {
                    x["instId"]: float(x.get("ctVal") or 0)
                    for x in r.json().get("data", [])
                    if x.get("instId", "").endswith("-USDT-SWAP") and float(x.get("ctVal") or 0) > 0
                }
                if parsed:
                    self._ct_multipliers = parsed
                    self._ct_ts = now
        except Exception as exc:
            logger.warning("OKX contract multipliers fetch failed: %s", exc)
        return self._ct_multipliers

    async def fetch_all_market_snapshots(
        self,
        bases: list[str],
        funding_bases: set[str] | None = None,
    ) -> dict[str, VenueSnapshot]:
        t_req = self.client.get(f"{OKX_API}/api/v5/market/tickers", params={"instType": "SWAP"})
        oi_req = self.client.get(f"{OKX_API}/api/v5/public/open-interest", params={"instType": "SWAP"})
        mp_req = self.client.get(f"{OKX_API}/api/v5/public/mark-price", params={"instType": "SWAP"})
        idx_req = self.client.get(f"{OKX_API}/api/v5/market/index-tickers", params={"quoteCcy": "USDT"})
        t_res, oi_res, mp_res, idx_res = await asyncio.gather(
            t_req, oi_req, mp_req, idx_req, return_exceptions=True
        )

        tickers: dict[str, dict] = {}
        ois: dict[str, dict] = {}
        marks: dict[str, float] = {}
        indices: dict[str, float] = {}

        if isinstance(t_res, httpx.Response) and t_res.status_code == 200:
            tickers = {x["instId"]: x for x in t_res.json().get("data", [])}
        if isinstance(oi_res, httpx.Response) and oi_res.status_code == 200:
            ois = {x["instId"]: x for x in oi_res.json().get("data", [])}
        if isinstance(mp_res, httpx.Response) and mp_res.status_code == 200:
            marks = {x["instId"]: float(x.get("markPx") or 0) for x in mp_res.json().get("data", [])}
        if isinstance(idx_res, httpx.Response) and idx_res.status_code == 200:
            indices = {x["instId"]: float(x.get("idxPx") or 0) for x in idx_res.json().get("data", [])}

        # Only fetch per-symbol /funding-rate for Tier-2 funding_bases (<= 25) to avoid OKX 20 req / 2s cap
        target_funding = list(funding_bases) if funding_bases is not None else (bases if len(bases) <= 30 else bases[:25])

        async def _get_funding(base: str) -> tuple[str, float | None]:
            spec = get_spec(base)
            if spec.okx not in tickers:
                return base, None
            return base, await self._fetch_single_funding(base)

        funding_results = await asyncio.gather(*[_get_funding(b) for b in target_funding])
        funding_map = dict(funding_results)

        out: dict[str, VenueSnapshot] = {}
        for base in bases:
            spec = get_spec(base)
            t = tickers.get(spec.okx)
            if not t:
                continue
            last_px = float(t.get("last") or 0)
            mark_px = marks.get(spec.okx) or last_px
            if mark_px <= 0:
                continue
            idx_key = spec.okx.removesuffix("-SWAP")
            index_px = indices.get(idx_key) or mark_px

            oi_item = ois.get(spec.okx, {})
            oi_ccy = float(oi_item.get("oiCcy") or 0)
            oi_usd = oi_ccy * mark_px
            vol_usd = float(t.get("volCcy24h") or 0) * mark_px
            funding_pct = funding_map.get(base)
            basis_bps = ((mark_px - index_px) / index_px) * 10_000.0 if index_px > 0 else 0.0

            out[base] = VenueSnapshot(
                venue="okx",
                symbol=spec.okx,
                mark_price=mark_px / spec.okx_scale,
                index_price=index_px / spec.okx_scale,
                funding_rate_8h_pct=round(funding_pct, 5) if funding_pct is not None else None,
                open_interest_usd=oi_usd,
                volume_24h_usd=vol_usd,
                basis_bps=round(basis_bps, 2),
            )
        return out

    async def _fetch_single_funding(self, base: str) -> float | None:
        spec = get_spec(base)
        async with self._sem:
            try:
                r = await self.client.get(
                    f"{OKX_API}/api/v5/public/funding-rate",
                    params={"instId": spec.okx},
                )
                if r.status_code == 200:
                    data = r.json().get("data", [])
                    if data:
                        return normalize_okx_funding_8h_pct(data[0])
            except Exception:
                pass
            finally:
                await asyncio.sleep(0.25)
        return None

    async def fetch_funding_map(self, bases: list[str]) -> dict[str, float]:
        """Fetch throttled OKX funding rates for a bounded list of Tier-2 symbols."""
        async def _get_funding(base: str) -> tuple[str, float | None]:
            return base, await self._fetch_single_funding(base)

        results = await asyncio.gather(*[_get_funding(b) for b in bases])
        return {b: round(f, 5) for b, f in results if f is not None}

    async def fetch_recent_liquidations(self, base: str, limit: int = 12) -> list[LiveLiquidationEvent]:
        """Backfill recent filled SWAP liquidation orders from OKX REST for immediate tape coverage."""
        spec = get_spec(base)
        inst_family = spec.okx.removesuffix("-SWAP")
        ct_multipliers = await self.fetch_contract_multipliers()
        ct_mult = ct_multipliers.get(spec.okx)
        if ct_mult is None or ct_mult <= 0:
            return []
        try:
            r = await self.client.get(
                f"{OKX_API}/api/v5/public/liquidation-orders",
                params={"instType": "SWAP", "state": "filled", "instFamily": inst_family, "limit": min(limit, 50)},
            )
            if r.status_code != 200 or r.json().get("code") != "0":
                return []
            events: list[LiveLiquidationEvent] = []
            for block in r.json().get("data", []):
                blk = {"instId": block.get("instId") or spec.okx, "details": block.get("details", [])}
                events.extend(parse_okx_liq_block(blk, ct_mult, base, deterministic_id=True))
            events.sort(key=lambda e: e.timestamp_ms, reverse=True)
            return events[:limit]
        except Exception:
            return []


async def stream_okx_liquidations(
    on_event: Callable[[LiveLiquidationEvent], Awaitable[None]],
    stop_event: asyncio.Event,
    okx_client: OkxSwapClient,
) -> None:
    """Subscribe to OKX public SWAP liquidation-orders stream with text 'ping' heartbeat."""
    backoff = 1.0
    while not stop_event.is_set():
        hb_task: asyncio.Task | None = None
        try:
            ct_multipliers = await okx_client.fetch_contract_multipliers()
            async with websockets.connect(OKX_WS, ping_interval=None) as ws:
                backoff = 1.0
                await ws.send(
                    json.dumps(
                        {
                            "op": "subscribe",
                            "args": [{"channel": "liquidation-orders", "instType": "SWAP"}],
                        }
                    )
                )
                logger.info("Connected to OKX liquidation-orders WebSocket")

                async def _heartbeat() -> None:
                    while not stop_event.is_set():
                        await asyncio.sleep(24.0)
                        await ws.send("ping")

                hb_task = asyncio.create_task(_heartbeat())
                while not stop_event.is_set():
                    raw = await asyncio.wait_for(ws.recv(), timeout=60.0)
                    if raw == "pong":
                        continue
                    msg = json.loads(raw)
                    # Refresh contract multipliers lazily if missing or stale
                    ct_multipliers = await okx_client.fetch_contract_multipliers()
                    for block in msg.get("data", []):
                        inst_id = block.get("instId", "")
                        if not inst_id.endswith("-USDT-SWAP"):
                            continue
                        ct_mult = ct_multipliers.get(inst_id)
                        if ct_mult is None or ct_mult <= 0:
                            # Never guess 1.0 on missing ctVal (prevents phantom whale liquidations)
                            continue
                        base = base_from_venue_symbol(inst_id)
                        if not base:
                            continue
                        for evt in parse_okx_liq_block(block, ct_mult, base):
                            await on_event(evt)
        except Exception as exc:
            if stop_event.is_set():
                break
            logger.warning("OKX WS disconnected (%s), reconnecting in %.1fs", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 30.0)
        finally:
            if hb_task:
                hb_task.cancel()
