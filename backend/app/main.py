"""FastAPI application entrypoint with lifespan-managed multi-exchange streams."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.config import settings
from app.services.exchanges.aggregator import MarketAggregator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    aggregator = MarketAggregator()
    app.state.aggregator = aggregator
    await aggregator.start()
    try:
        yield
    finally:
        await aggregator.stop()


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="Multi-Venue Derivatives Microstructure, Liquidation Cluster & Short-Squeeze Intelligence Engine",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<rect width="32" height="32" rx="8" fill="#0b0f17"/>'
            '<path d="M18 4L8 18h7l-1 10 10-14h-7l1-10z" fill="#34d399"/>'
            "</svg>"
        )
        return Response(content=svg, media_type="image/svg+xml")

    @app.get("/", include_in_schema=False)
    async def serve_spa_root() -> FileResponse:
        return FileResponse(str(FRONTEND_DIST / "index.html"))
else:
    @app.get("/", include_in_schema=False)
    async def root_fallback() -> dict:
        return {
            "app": settings.app_name,
            "frontend_dev_url": "http://localhost:5173",
            "api_docs": "/docs",
        }
