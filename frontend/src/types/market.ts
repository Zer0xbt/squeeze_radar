export type DerivativesRegime =
  | "TRAPPED_SHORTS"
  | "SHORT_COVER_RALLY"
  | "CROWDED_LONGS"
  | "LONG_FLUSH"
  | "ORGANIC_UPTREND"
  | "ORGANIC_DOWNTREND"
  | "BALANCED_CHOP";

export interface VenueSnapshot {
  venue: "binance" | "bybit" | "okx" | "hyperliquid";
  symbol: string;
  mark_price: number;
  index_price: number | null;
  funding_rate_8h_pct: number | null;
  open_interest_usd: number;
  volume_24h_usd: number;
  basis_bps: number;
  long_short_ratio?: number | null;
}

export interface CandleBar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  taker_buy_volume: number;
  cvd_delta: number;
}

export interface LiquidationCluster {
  price: number;
  side: "short_liq" | "long_liq";
  estimated_usd: number;
  intensity: number;
  dominant_leverage: string;
  distance_pct: number;
  swept_decay: number;
}

export interface OrderbookWallSummary {
  bid_depth_1pct_usd: number;
  ask_depth_1pct_usd: number;
  bid_depth_2pct_usd: number;
  ask_depth_2pct_usd: number;
  ask_vacuum_ratio: number;
  nearest_ask_wall_price: number | null;
  nearest_ask_wall_usd: number;
  nearest_bid_wall_price: number | null;
  nearest_bid_wall_usd: number;
}

export interface QuantFeatures {
  price: number;
  price_change_1h_pct: number;
  price_change_4h_pct: number;
  price_change_24h_pct: number;
  oi_total_usd: number;
  oi_change_1h_pct: number;
  oi_change_4h_pct: number;
  oi_change_24h_pct: number;
  weighted_funding_8h_pct: number;
  funding_zscore: number;
  funding_dispersion_bps: number;
  avg_basis_bps: number;
  taker_buy_sell_ratio_1h: number;
  cvd_4h_slope: number;
  top_trader_ls_ratio: number;
  global_ls_ratio: number;
  retail_vs_whale_divergence: number;
  nearest_short_cluster_pct: number | null;
  nearest_short_cluster_usd: number;
  nearest_long_cluster_pct: number | null;
  nearest_long_cluster_usd: number;
  atr_4h_pct: number;
  regime: DerivativesRegime;
}

export interface SqueezeScoreBreakdown {
  funding_crowding: number;
  oi_buildup_pressure: number;
  taker_cvd_absorption: number;
  cluster_proximity_fuel: number;
  orderbook_vacuum: number;
  cross_venue_divergence: number;
}

export interface ScannerRow {
  base: string;
  symbol: string;
  price: number;
  price_change_24h_pct: number;
  volume_24h_usd: number;
  oi_total_usd: number;
  oi_change_4h_pct: number;
  weighted_funding_8h_pct: number;
  funding_zscore: number;
  short_squeeze_score: number;
  long_squeeze_score: number;
  next_gainer_score?: number;
  dominant_bias: "SHORT_SQUEEZE" | "LONG_SQUEEZE" | "NEUTRAL";
  regime: DerivativesRegime;
  nearest_magnet_pct: number | null;
  nearest_magnet_usd: number;
  venues_online: number;
  is_deep_scored: boolean;
  updated_at: number;
}

export interface LiveLiquidationEvent {
  id: string;
  venue: "binance" | "bybit" | "okx";
  symbol: string;
  base: string;
  side: "SHORT_LIQ" | "LONG_LIQ";
  price: number;
  qty: number;
  notional_usd: number;
  timestamp_ms: number;
  is_whale: boolean;
}

export interface SweptLiquiditySummary {
  window_bars: number;
  swept_short_usd: number;
  swept_long_usd: number;
  peak_short_swept_price: number | null;
  peak_long_swept_price: number | null;
}

export interface AssetDetailResponse {
  base: string;
  symbol: string;
  interval?: "15m" | "1h" | "4h" | "1d";
  updated_at: number;
  short_squeeze_score: number;
  long_squeeze_score: number;
  next_gainer_score?: number;
  dominant_bias: "SHORT_SQUEEZE" | "LONG_SQUEEZE" | "NEUTRAL";
  breakdown_short: SqueezeScoreBreakdown;
  breakdown_long: SqueezeScoreBreakdown;
  features: QuantFeatures;
  venues: VenueSnapshot[];
  orderbook: OrderbookWallSummary;
  clusters: LiquidationCluster[];
  candles: CandleBar[];
  oi_history: Array<{ time: number; oi_contracts: number; oi_usd: number }>;
  funding_history: Array<{ time: number; funding_pct: number }>;
  recent_liquidations: LiveLiquidationEvent[];
  swept_summary?: SweptLiquiditySummary;
}

export interface BacktestTradeSample {
  timestamp: number;
  entry_price: number;
  squeeze_score: number;
  direction: "SHORT_SQUEEZE" | "LONG_SQUEEZE";
  return_4h_pct: number;
  return_12h_pct: number;
  max_favorable_12h_pct: number;
  max_adverse_12h_pct: number;
  hit: boolean;
}

export interface EventBacktestResult {
  symbol: string;
  lookback_days: number;
  score_threshold: number;
  direction: "SHORT_SQUEEZE" | "LONG_SQUEEZE";
  total_signals: number;
  hit_rate_4h_pct: number;
  hit_rate_12h_pct: number;
  avg_return_4h_pct: number;
  avg_return_12h_pct: number;
  avg_mfe_12h_pct: number;
  avg_mae_12h_pct: number;
  profit_factor: number;
  baseline_win_rate_pct: number;
  edge_over_baseline_pct: number;
  samples: BacktestTradeSample[];
}

export type AiProviderChoice =
  | "auto"
  | "openrouter"
  | "deepseek"
  | "groq"
  | "gemini"
  | "openai"
  | "ollama"
  | "quant_reasoning_engine";

export interface UserAiConfig {
  provider: AiProviderChoice;
  apiKey: string;
  model: string;
}

export interface AiStrategistThesis {
  symbol: string;
  generated_at: number;
  engine_mode:
    | "deepseek"
    | "openrouter"
    | "groq"
    | "gemini"
    | "openai"
    | "ollama"
    | "quant_reasoning_engine";
  headline: string;
  bias: "SHORT_SQUEEZE" | "LONG_SQUEEZE" | "NEUTRAL";
  confidence: number;
  regime_diagnosis: string;
  trigger_zone: string;
  magnet_targets: string[];
  invalidation_level: string;
  trap_warnings: string[];
  execution_playbook: string[];
  cited_metrics: Record<string, string>;
  fallback_note?: string | null;
}
