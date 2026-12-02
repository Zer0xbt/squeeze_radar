"""FastAPI REST + WebSocket API routes."""

from __future__ import annotations

import asyncio
import time
import anyio
from fastapi import APIRouter, Body, HTTPException, Query, Request, WebSocket, WebSocketDisconnect

from app.models.schemas import (
    AiStrategistThesis,
    AnalyzeRequest,
    AssetDetailResponse,
    EventBacktestResult,
    LiveLiquidationEvent,
    ScannerRow,
)
from app.services.exchanges.binance import stream_binance_asset_feed
from app.services.exchanges.bybit import stream_bybit_asset_feed
from app.services.exchanges.symbols import DYNAMIC_SPECS, SPECIAL_SPECS

router = APIRouter(prefix="/api")


@router.get("/health")
async def health(request: Request) -> dict:
    agg = request.app.state.aggregator
    return {
        "status": "ok",
        "assets_tracked": len(agg.scanner_rows),
        "live_liquidations_buffered": len(agg.liq_buffer),
        "last_refresh_ts": agg.last_refresh_ts,
    }


@router.get("/scanner", response_model=list[ScannerRow])
async def get_scanner(request: Request, refresh: bool = False) -> list[ScannerRow]:
    agg = request.app.state.aggregator
    if refresh or not agg.scanner_rows:
        return await agg.refresh_scanner()
    return agg.scanner_rows


@router.get("/liquidations", response_model=list[LiveLiquidationEvent])
async def get_recent_liquidations(
    request: Request, base: str | None = None, limit: int = 80
) -> list[LiveLiquidationEvent]:
    agg = request.app.state.aggregator
    items = list(agg.liq_buffer)
    if base:
        b = base.upper().replace("USDT", "")
        items = [e for e in items if e.base == b]
    return items[:limit]


@router.get("/asset/{base}", response_model=AssetDetailResponse)
async def get_asset_detail(
    request: Request,
    base: str,
    interval: str = Query("15m", pattern="^(15m|1h|4h|1d)$"),
) -> AssetDetailResponse:
    agg = request.app.state.aggregator
    try:
        return await agg.get_asset_detail(base, interval=interval)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/backtest/{base}", response_model=EventBacktestResult)
async def get_event_backtest(
    request: Request,
    base: str,
    direction: str = Query("SHORT_SQUEEZE", pattern="^(SHORT_SQUEEZE|LONG_SQUEEZE)$"),
    threshold: float = Query(40.0, ge=20.0, le=85.0),
    lookback_days: int = Query(20, ge=7, le=20),
) -> EventBacktestResult:
    agg = request.app.state.aggregator
    try:
        return await agg.run_backtest(
            base, direction=direction, score_threshold=threshold, lookback_days=lookback_days
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/analyze/{base}", response_model=AiStrategistThesis)
async def analyze_asset(
    request: Request,
    base: str,
    direction: str | None = Query(None, pattern="^(SHORT_SQUEEZE|LONG_SQUEEZE)$"),
    threshold: float = Query(40.0, ge=20.0, le=85.0),
    force: bool = Query(False),
    body: AnalyzeRequest | None = Body(default=None),
) -> AiStrategistThesis:
    agg = request.app.state.aggregator
    cfg = body or AnalyzeRequest()
    try:
        if hasattr(agg, "analyze_asset"):
            return await agg.analyze_asset(
                base,
                direction=direction,
                threshold=threshold,
                force=force,
                provider=cfg.provider,
                model=cfg.model,
                api_key=cfg.api_key,
                ollama_base_url=cfg.ollama_base_url,
            )
        # Compatibility path for test doubles implementing get_asset_detail + run_backtest
        from app.services.ai.strategist import generate_ai_thesis

        detail = await agg.get_asset_detail(base, interval="15m")
        bt_dir = direction or (
            "SHORT_SQUEEZE" if detail.short_squeeze_score >= detail.long_squeeze_score else "LONG_SQUEEZE"
        )
        backtest = await agg.run_backtest(base, direction=bt_dir, score_threshold=threshold, lookback_days=20)
        return await generate_ai_thesis(detail, backtest)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.websocket("/ws/live")
async def live_stream(websocket: WebSocket) -> None:
    await websocket.accept()
    agg = websocket.app.state.aggregator
    q: asyncio.Queue = asyncio.Queue(maxsize=100)
    agg.ws_subscribers.add(q)
    try:
        await websocket.send_json(
            {
                "type": "init",
                "scanner": [r.model_dump() for r in agg.scanner_rows],
                "liquidations": [e.model_dump() for e in list(agg.liq_buffer)[:50]],
                "updated_at": agg.last_refresh_ts,
            }
        )
        while True:
            msg = await q.get()
            if msg is None:
                break
            await websocket.send_json(msg)
    except WebSocketDisconnect:
        pass
    finally:
        agg.ws_subscribers.discard(q)


_binance_ws_cooldown_until: float = 0.0


async def stream_live_asset_feed(
    agg,
    base: str,
    interval: str,
    on_message,
    stop_event: asyncio.Event,
) -> None:
    """Relay real-time candle + price ticks via Binance WS -> Bybit WS -> REST micro-poll."""
    global _binance_ws_cooldown_until
    backoff = 1.0
    while not stop_event.is_set():
        # 1. Prefer native Binance Futures WebSocket unless currently in cooldown
        if time.time() >= _binance_ws_cooldown_until:
            if await stream_binance_asset_feed(
                base, interval, on_message, stop_event, first_frame_timeout=3.0
            ):
                backoff = 1.0
                continue
            if stop_event.is_set():
                break
            _binance_ws_cooldown_until = time.time() + 120.0
        if stop_event.is_set():
            break

        # 2. Seamless Bybit Linear WebSocket fallback (works on networks throttling fstream WS)
        if await stream_bybit_asset_feed(
            base, interval, on_message, stop_event, first_frame_timeout=2.5
        ):
            backoff = 1.0
            continue
        if stop_event.is_set():
            break

        # 3. Lightweight REST kline polling fallback for Binance-only listings
        if hasattr(agg, "_fetch_klines_with_fallback"):
            try:
                bars = await agg._fetch_klines_with_fallback(base, interval=interval, limit=2)
                if bars:
                    latest = bars[-1]
                    await on_message(
                        {
                            "type": "kline",
                            "base": base,
                            "interval": interval,
                            "price": latest.close,
                            "is_closed": False,
                            "candle": latest.model_dump(),
                        }
                    )
                    backoff = 1.5
            except Exception:
                pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=backoff)
        except asyncio.TimeoutError:
            pass
        backoff = min(backoff * 1.5, 5.0)


@router.websocket("/ws/ticker/{base}")
async def asset_ticker_stream(
    websocket: WebSocket,
    base: str,
    interval: str = Query("15m", pattern="^(15m|1h|4h|1d)$"),
) -> None:
    """Relay real-time kline + mark/last price ticks for the currently viewed chart."""
    b = base.upper().replace("USDT", "").replace("-SWAP", "").strip("/")
    if not b:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    agg = websocket.app.state.aggregator
    if b not in SPECIAL_SPECS and b not in DYNAMIC_SPECS and hasattr(agg, "binance"):
        try:
            await agg.binance.fetch_active_usdt_perps()
        except Exception:
            pass

    stop_event = asyncio.Event()

    async def _send_msg(msg: dict) -> None:
        if not stop_event.is_set():
            await websocket.send_json(msg)

    async def _watch_disconnect() -> None:
        try:
            while True:
                await websocket.receive_text()
        except Exception:
            pass

    relay_task = asyncio.create_task(
        stream_live_asset_feed(agg, b, interval, _send_msg, stop_event),
        name=f"ws-ticker-{b}-{interval}",
    )
    recv_task = asyncio.create_task(_watch_disconnect(), name=f"ws-ticker-recv-{b}")
    stop_task = (
        asyncio.create_task(agg.stop_event.wait(), name="ws-ticker-stop")
        if hasattr(agg, "stop_event")
        else None
    )
    wait_tasks = [t for t in (relay_task, recv_task, stop_task) if t is not None]
    try:
        await asyncio.wait(wait_tasks, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        stop_event.set()
        for t in wait_tasks:
            if not t.done():
                t.cancel()
        with anyio.CancelScope(shield=True):
            try:
                await asyncio.wait_for(asyncio.gather(*wait_tasks, return_exceptions=True), timeout=1.0)
            except (asyncio.TimeoutError, Exception):
                pass
