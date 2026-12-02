"""Hyperliquid on-chain perpetual DEX async REST adapter."""

from __future__ import annotations

import httpx

from app.models.schemas import VenueSnapshot
from app.services.exchanges.symbols import get_spec

HL_INFO_URL = "https://api.hyperliquid.xyz/info"


class HyperliquidClient:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def fetch_all_market_snapshots(self, bases: list[str]) -> dict[str, VenueSnapshot]:
        """Fetch all Hyperliquid perp contexts in a single POST call.
        Note: Hyperliquid funding is 1-hour rate; we normalize to 8h (* 8 * 100) for apples-to-apples comparison.
        """
        r = await self.client.post(HL_INFO_URL, json={"type": "metaAndAssetCtxs"})
        if r.status_code != 200:
            return {}
        data = r.json()
        if not isinstance(data, list) or len(data) < 2:
            return {}
        universe = data[0].get("universe", [])
        ctxs = data[1]

        by_coin: dict[str, dict] = {}
        for meta, ctx in zip(universe, ctxs):
            by_coin[meta["name"]] = ctx

        out: dict[str, VenueSnapshot] = {}
        for base in bases:
            spec = get_spec(base)
            ctx = by_coin.get(spec.hyperliquid)
            if not ctx:
                continue
            mark_raw = float(ctx.get("markPx") or 0)
            oracle_raw = float(ctx.get("oraclePx") or 0)
            if mark_raw <= 0:
                continue
            mark = mark_raw / spec.hl_scale
            oracle = (oracle_raw / spec.hl_scale) if oracle_raw > 0 else mark
            # HL funding is 1h rate -> * 8 * 100 for 8h percentage
            funding_1h = float(ctx.get("funding") or 0)
            funding_8h_pct = funding_1h * 8.0 * 100.0
            oi_contracts = float(ctx.get("openInterest") or 0)
            oi_usd = oi_contracts * mark_raw
            vol_usd = float(ctx.get("dayNtlVlm") or 0)
            basis_bps = ((mark - oracle) / oracle) * 10_000.0 if oracle > 0 else 0.0

            out[base] = VenueSnapshot(
                venue="hyperliquid",
                symbol=spec.hyperliquid,
                mark_price=mark,
                index_price=oracle,
                funding_rate_8h_pct=round(funding_8h_pct, 5),
                open_interest_usd=oi_usd,
                volume_24h_usd=vol_usd,
                basis_bps=round(basis_bps, 2),
            )
        return out
