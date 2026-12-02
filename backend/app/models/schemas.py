"""Strict Pydantic schemas for market snapshots, liquidation clusters, backtests, and AI theses."""

from enum import Enum
from typing import Literal
from pydantic import BaseModel, Field


class DerivativesRegime(str, Enum):
    TRAPPED_SHORTS = "TRAPPED_SHORTS"
    SHORT_COVER_RALLY = "SHORT_COVER_RALLY"
    CROWDED_LONGS = "CROWDED_LONGS"
    LONG_FLUSH = "LONG_FLUSH"
    ORGANIC_UPTREND = "ORGANIC_UPTREND"
    ORGANIC_DOWNTREND = "ORGANIC_DOWNTREND"
    BALANCED_CHOP = "BALANCED_CHOP"


class VenueSnapshot(BaseModel):
    venue: Literal["binance", "bybit", "okx", "hyperliquid"]
    symbol: str
    mark_price: float
    index_price: float | None = None
    funding_rate_8h_pct: float | None = None  # Normalized to 8h %; None if exchange fetch failed
    open_interest_usd: float
    volume_24h_usd: float
    basis_bps: float  # (mark - index) / index * 10000
    long_short_ratio: float | None = None
    price_change_24h_pct: float | None = None


class CandleBar(BaseModel):
    time: int  # Unix seconds
    open: float
    high: float
    low: float
    close: float
    volume: float
    taker_buy_volume: float = 0.0
    cvd_delta: float = 0.0


class LiquidationCluster(BaseModel):
    price: float
    side: Literal["short_liq", "long_liq"]  # short_liq = above current price; long_liq = below
    estimated_usd: float
    intensity: float = Field(ge=0.0, le=1.0)
    dominant_leverage: str  # e.g. "25x / 50x"
    distance_pct: float  # signed % from current price
    swept_decay: float = 1.0  # 1.0 = fresh untouched liquidity; lower = partially swept


class OrderbookWallSummary(BaseModel):
    bid_depth_1pct_usd: float
    ask_depth_1pct_usd: float
    bid_depth_2pct_usd: float
    ask_depth_2pct_usd: float
    ask_vacuum_ratio: float  # > 1 means asks are thinner than bids (easier upside squeeze)
    nearest_ask_wall_price: float | None = None
    nearest_ask_wall_usd: float = 0.0
    nearest_bid_wall_price: float | None = None
    nearest_bid_wall_usd: float = 0.0


class QuantFeatures(BaseModel):
    price: float
    price_change_1h_pct: float
    price_change_4h_pct: float
    price_change_24h_pct: float
    oi_total_usd: float
    oi_change_1h_pct: float
    oi_change_4h_pct: float
    oi_change_24h_pct: float
    weighted_funding_8h_pct: float
    funding_zscore: float
    funding_dispersion_bps: float  # max - min across venues in bps
    avg_basis_bps: float
    taker_buy_sell_ratio_1h: float
    cvd_4h_slope: float  # normalized -1 to +1
    top_trader_ls_ratio: float
    global_ls_ratio: float
    retail_vs_whale_divergence: float
    nearest_short_cluster_pct: float | None = None
    nearest_short_cluster_usd: float = 0.0
    nearest_long_cluster_pct: float | None = None
    nearest_long_cluster_usd: float = 0.0
    atr_4h_pct: float
    regime: DerivativesRegime


class SqueezeScoreBreakdown(BaseModel):
    funding_crowding: float
    oi_buildup_pressure: float
    taker_cvd_absorption: float
    cluster_proximity_fuel: float
    orderbook_vacuum: float
    cross_venue_divergence: float


class ScannerRow(BaseModel):
    base: str
    symbol: str
    price: float
    price_change_24h_pct: float
    volume_24h_usd: float = 0.0
    oi_total_usd: float
    oi_change_4h_pct: float
    weighted_funding_8h_pct: float
    funding_zscore: float
    short_squeeze_score: float = Field(ge=0.0, le=100.0)
    long_squeeze_score: float = Field(ge=0.0, le=100.0)
    next_gainer_score: float = Field(default=0.0, ge=0.0, le=100.0)
    dominant_bias: Literal["SHORT_SQUEEZE", "LONG_SQUEEZE", "NEUTRAL"]
    regime: DerivativesRegime
    nearest_magnet_pct: float | None = None
    nearest_magnet_usd: float = 0.0
    venues_online: int
    is_deep_scored: bool = False
    updated_at: int


class LiveLiquidationEvent(BaseModel):
    id: str
    venue: Literal["binance", "bybit", "okx"]
    symbol: str
    base: str
    side: Literal["SHORT_LIQ", "LONG_LIQ"]  # SHORT_LIQ = forced buyback; LONG_LIQ = forced sell
    price: float
    qty: float
    notional_usd: float
    timestamp_ms: int
    is_whale: bool = False


class SweptLiquiditySummary(BaseModel):
    window_bars: int = 8
    swept_short_usd: float = 0.0
    swept_long_usd: float = 0.0
    peak_short_swept_price: float | None = None
    peak_long_swept_price: float | None = None


class AssetDetailResponse(BaseModel):
    base: str
    symbol: str
    interval: Literal["15m", "1h", "4h", "1d"] = "15m"
    updated_at: int
    short_squeeze_score: float
    long_squeeze_score: float
    dominant_bias: Literal["SHORT_SQUEEZE", "LONG_SQUEEZE", "NEUTRAL"]
    breakdown_short: SqueezeScoreBreakdown
    breakdown_long: SqueezeScoreBreakdown
    features: QuantFeatures
    venues: list[VenueSnapshot]
    orderbook: OrderbookWallSummary
    clusters: list[LiquidationCluster]
    candles: list[CandleBar]
    oi_history: list[dict]
    funding_history: list[dict]
    recent_liquidations: list[LiveLiquidationEvent]
    swept_summary: SweptLiquiditySummary = Field(default_factory=SweptLiquiditySummary)


class BacktestTradeSample(BaseModel):
    timestamp: int
    entry_price: float
    squeeze_score: float
    direction: Literal["SHORT_SQUEEZE", "LONG_SQUEEZE"]
    return_4h_pct: float
    return_12h_pct: float
    max_favorable_12h_pct: float
    max_adverse_12h_pct: float
    hit: bool


class EventBacktestResult(BaseModel):
    symbol: str
    lookback_days: int
    score_threshold: float
    direction: Literal["SHORT_SQUEEZE", "LONG_SQUEEZE"]
    total_signals: int
    hit_rate_4h_pct: float
    hit_rate_12h_pct: float
    avg_return_4h_pct: float
    avg_return_12h_pct: float
    avg_mfe_12h_pct: float  # Max Favorable Excursion
    avg_mae_12h_pct: float  # Max Adverse Excursion
    profit_factor: float
    baseline_win_rate_pct: float  # Random/unconditional baseline for edge comparison
    edge_over_baseline_pct: float
    samples: list[BacktestTradeSample]


class AnalyzeRequest(BaseModel):
    provider: Literal[
        "auto",
        "deepseek",
        "openrouter",
        "groq",
        "gemini",
        "openai",
        "ollama",
        "quant_reasoning_engine",
    ] = "auto"
    model: str | None = None
    api_key: str | None = None
    ollama_base_url: str | None = None


class AiStrategistThesis(BaseModel):
    symbol: str
    generated_at: int
    engine_mode: Literal[
        "deepseek",
        "openrouter",
        "groq",
        "gemini",
        "openai",
        "ollama",
        "quant_reasoning_engine",
    ]
    headline: str
    bias: Literal["SHORT_SQUEEZE", "LONG_SQUEEZE", "NEUTRAL"]
    confidence: int = Field(ge=0, le=100)
    regime_diagnosis: str
    trigger_zone: str
    magnet_targets: list[str]
    invalidation_level: str
    trap_warnings: list[str]
    execution_playbook: list[str]
    cited_metrics: dict[str, str]
    fallback_note: str | None = None
