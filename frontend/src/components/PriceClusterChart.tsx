import { useEffect, useMemo, useRef, useState } from "react";
import { Maximize2, Minimize2, RotateCcw, Ruler, X } from "lucide-react";
import {
  AreaSeries,
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type AreaData,
  type HistogramData,
  type IChartApi,
  type IPaneApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type Logical,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
  type WhitespaceData,
} from "lightweight-charts";
import type {
  CandleBar,
  LiquidationCluster,
  LiveLiquidationEvent,
  SweptLiquiditySummary,
  VenueSnapshot,
} from "../types/market";
import { formatPrice, formatUsd } from "../utils/format";
import type { ThemeMode } from "./TopNav";

export type ChartInterval = "15m" | "1h" | "4h" | "1d";
type VenueScope = "combined" | "cex" | "dex";
type OiUnit = "usd" | "coins";

export interface OiHistoryPoint {
  time: number;
  oi_contracts: number;
  oi_usd: number;
}

export interface FundingHistoryPoint {
  time: number;
  funding_pct: number;
}

interface PriceClusterChartProps {
  symbol: string;
  interval: ChartInterval;
  candlesInterval?: ChartInterval;
  onIntervalChange: (iv: ChartInterval) => void;
  candles: CandleBar[];
  oiHistory?: OiHistoryPoint[];
  fundingHistory?: FundingHistoryPoint[];
  liveCandle?: CandleBar | null;
  livePrice?: number | null;
  tickerConnected?: boolean;
  clusters: LiquidationCluster[];
  venues?: VenueSnapshot[];
  liquidations?: LiveLiquidationEvent[];
  sweptSummary?: SweptLiquiditySummary | null;
  theme: ThemeMode;
  loading?: boolean;
  expanded: boolean;
  onToggleExpand: () => void;
}

const SHORT_VENUE_NAME: Record<VenueSnapshot["venue"], string> = {
  binance: "BN",
  bybit: "BB",
  okx: "OKX",
  hyperliquid: "HL",
};

const INTERVAL_SECONDS: Record<ChartInterval, number> = {
  "15m": 900,
  "1h": 3600,
  "4h": 14400,
  "1d": 86400,
};

interface MeasurePoint {
  price: number;
  logical: number;
}

interface MeasureBox {
  a: MeasurePoint;
  b: MeasurePoint;
  locked: boolean;
}

function formatDuration(seconds: number): string {
  const abs = Math.max(0, Math.round(seconds));
  if (abs < 3600) return `${Math.round(abs / 60)}m`;
  const hrs = Math.floor(abs / 3600);
  if (hrs < 24) {
    const mins = Math.round((abs % 3600) / 60);
    return mins > 0 ? `${hrs}h ${mins}m` : `${hrs}h`;
  }
  const days = Math.floor(hrs / 24);
  const remH = hrs % 24;
  return remH > 0 ? `${days}d ${remH}h` : `${days}d`;
}

const MIN_GAP_PCT_BY_TF: Record<ChartInterval, number> = {
  "15m": 1.4,
  "1h": 2.8,
  "4h": 5.0,
  "1d": 9.0,
};

function pickSpacedClusters(
  clusters: LiquidationCluster[],
  side: "short_liq" | "long_liq",
  maxCount: number,
  minGapPct: number
): LiquidationCluster[] {
  const candidates = [...clusters]
    .filter((c) => c.side === side)
    .sort((a, b) => b.estimated_usd - a.estimated_usd);

  const picked: LiquidationCluster[] = [];
  for (const c of candidates) {
    const tooClose = picked.some(
      (p) => (Math.abs(c.price - p.price) / Math.max(p.price, 1e-12)) * 100 < minGapPct
    );
    if (!tooClose) {
      picked.push(c);
      if (picked.length >= maxCount) break;
    }
  }
  return picked;
}

interface VwapAccumState {
  prevSessionKey: number | null;
  prevCumPV: number;
  prevCumVol: number;
  lastTime: number;
  lastSessionKey: number | null;
  lastCumPV: number;
  lastCumVol: number;
}

function getVwapSessionKey(tsSeconds: number, interval: ChartInterval): number {
  if (interval === "1d") {
    const d = new Date(tsSeconds * 1000);
    return d.getUTCFullYear() * 12 + d.getUTCMonth();
  }
  return Math.floor(tsSeconds / 86400);
}

function computeVwapSeries(
  candles: CandleBar[],
  interval: ChartInterval
): { points: { time: UTCTimestamp; value: number }[]; state: VwapAccumState } {
  const points: { time: UTCTimestamp; value: number }[] = [];
  let prevSessionKey: number | null = null;
  let prevCumPV = 0;
  let prevCumVol = 0;
  let curSessionKey: number | null = null;
  let cumPV = 0;
  let cumVol = 0;
  let lastTime = 0;

  for (const bar of candles) {
    prevSessionKey = curSessionKey;
    prevCumPV = cumPV;
    prevCumVol = cumVol;

    const sk = getVwapSessionKey(bar.time, interval);
    if (sk !== curSessionKey) {
      curSessionKey = sk;
      cumPV = 0;
      cumVol = 0;
    }

    const tp = (bar.high + bar.low + bar.close) / 3;
    const vol = Math.max(bar.volume, 0);
    cumPV += tp * vol;
    cumVol += vol;
    lastTime = bar.time;

    points.push({
      time: bar.time as UTCTimestamp,
      value: cumVol > 0 ? cumPV / cumVol : tp,
    });
  }

  return {
    points,
    state: {
      prevSessionKey,
      prevCumPV,
      prevCumVol,
      lastTime,
      lastSessionKey: curSessionKey,
      lastCumPV: cumPV,
      lastCumVol: cumVol,
    },
  };
}

function applyLiveVwap(
  vwapSeries: ISeriesApi<"Line">,
  bar: CandleBar,
  interval: ChartInterval,
  state: VwapAccumState
) {
  if (state.lastTime === 0 || bar.time < state.lastTime) return;
  const sk = getVwapSessionKey(bar.time, interval);
  const tp = (bar.high + bar.low + bar.close) / 3;
  const vol = Math.max(bar.volume, 0);

  if (bar.time > state.lastTime) {
    state.prevSessionKey = state.lastSessionKey;
    state.prevCumPV = state.lastCumPV;
    state.prevCumVol = state.lastCumVol;
    state.lastTime = bar.time;
  }

  const basePV = state.prevSessionKey === sk ? state.prevCumPV : 0;
  const baseVol = state.prevSessionKey === sk ? state.prevCumVol : 0;
  const cumPV = basePV + tp * vol;
  const cumVol = baseVol + vol;

  state.lastSessionKey = sk;
  state.lastCumPV = cumPV;
  state.lastCumVol = cumVol;

  vwapSeries.update({
    time: bar.time as UTCTimestamp,
    value: cumVol > 0 ? cumPV / cumVol : tp,
  });
}

function formatCompactCoins(val: number): string {
  const abs = Math.abs(val);
  if (abs >= 1e9) return `${(val / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${(val / 1e6).toFixed(2)}M`;
  if (abs >= 1e3) return `${(val / 1e3).toFixed(2)}K`;
  if (abs >= 10) return val.toFixed(1);
  return val.toFixed(2);
}

function formatFundingRate(pct: number): string {
  return `${pct >= 0 ? "+" : ""}${pct.toFixed(4)}%`;
}

function alignOiToCandles(
  candles: CandleBar[],
  oiHistory: OiHistoryPoint[],
  unit: OiUnit
): { data: Array<AreaData<UTCTimestamp> | WhitespaceData<UTCTimestamp>>; latest: number | null } {
  if (candles.length === 0 || oiHistory.length === 0) {
    return { data: [], latest: null };
  }
  const sorted = [...oiHistory].sort((a, b) => a.time - b.time);
  const firstOiTime = sorted[0].time;
  const out: Array<AreaData<UTCTimestamp> | WhitespaceData<UTCTimestamp>> = [];
  let j = 0;
  let lastVal: number | null = null;

  for (const bar of candles) {
    while (j + 1 < sorted.length && sorted[j + 1].time <= bar.time + 60) {
      j += 1;
    }
    if (bar.time + 60 < firstOiTime) {
      out.push({ time: bar.time as UTCTimestamp });
      continue;
    }
    const pt = sorted[j];
    const v = unit === "usd" ? pt.oi_usd : pt.oi_contracts;
    if (Number.isFinite(v) && v > 0) {
      lastVal = v;
      out.push({ time: bar.time as UTCTimestamp, value: v });
    } else if (lastVal !== null) {
      out.push({ time: bar.time as UTCTimestamp, value: lastVal });
    } else {
      out.push({ time: bar.time as UTCTimestamp });
    }
  }
  return { data: out, latest: lastVal };
}

function alignFundingToCandles(
  candles: CandleBar[],
  fundingHistory: FundingHistoryPoint[],
  isLight: boolean
): { data: Array<HistogramData<UTCTimestamp> | WhitespaceData<UTCTimestamp>>; latest: number | null } {
  if (candles.length === 0 || fundingHistory.length === 0) {
    return { data: [], latest: null };
  }
  const sorted = [...fundingHistory].sort((a, b) => a.time - b.time);
  const firstFundTime = sorted[0].time;
  const posColor = isLight ? "rgba(5, 150, 105, 0.85)" : "rgba(16, 185, 129, 0.88)";
  const negColor = isLight ? "rgba(225, 29, 72, 0.85)" : "rgba(244, 63, 94, 0.88)";
  const out: Array<HistogramData<UTCTimestamp> | WhitespaceData<UTCTimestamp>> = [];

  let j = 0;
  let lastVal: number | null = null;

  for (let i = 0; i < candles.length; i++) {
    const bar = candles[i];
    if (bar.time + 60 < firstFundTime) {
      out.push({ time: bar.time as UTCTimestamp });
      continue;
    }
    const prevTime = i > 0 ? candles[i - 1].time : -Infinity;
    let sum = 0;
    let count = 0;
    while (j < sorted.length && sorted[j].time <= bar.time + 60) {
      if (sorted[j].time > prevTime + 60) {
        sum += sorted[j].funding_pct;
        count += 1;
      } else {
        lastVal = sorted[j].funding_pct;
      }
      j += 1;
    }
    if (count > 0) {
      lastVal = sum / count;
    }
    if (lastVal !== null && Number.isFinite(lastVal)) {
      out.push({
        time: bar.time as UTCTimestamp,
        value: lastVal,
        color: lastVal >= 0 ? posColor : negColor,
      });
    } else {
      out.push({ time: bar.time as UTCTimestamp });
    }
  }
  return { data: out, latest: lastVal };
}

function applyLiveBar(
  candleSeries: ISeriesApi<"Candlestick">,
  cvdSeries: ISeriesApi<"Histogram">,
  bar: CandleBar,
  isLight: boolean
) {
  candleSeries.update({
    time: bar.time as UTCTimestamp,
    open: bar.open,
    high: bar.high,
    low: bar.low,
    close: bar.close,
  });
  cvdSeries.update({
    time: bar.time as UTCTimestamp,
    value: Math.abs(bar.cvd_delta),
    color:
      bar.cvd_delta >= 0
        ? isLight
          ? "rgba(5, 150, 105, 0.25)"
          : "rgba(16, 185, 129, 0.3)"
        : isLight
          ? "rgba(225, 29, 72, 0.24)"
          : "rgba(244, 63, 94, 0.3)",
  });
}

export function PriceClusterChart({
  symbol,
  interval,
  candlesInterval,
  onIntervalChange,
  candles,
  oiHistory = [],
  fundingHistory = [],
  liveCandle = null,
  livePrice = null,
  tickerConnected = false,
  clusters,
  venues = [],
  liquidations = [],
  sweptSummary = null,
  theme,
  loading = false,
  expanded,
  onToggleExpand,
}: PriceClusterChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const cvdSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const vwapSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const vwapStateRef = useRef<VwapAccumState | null>(null);
  const oiPaneRef = useRef<IPaneApi<Time> | null>(null);
  const oiSeriesRef = useRef<ISeriesApi<"Area"> | null>(null);
  const fundingPaneRef = useRef<IPaneApi<Time> | null>(null);
  const fundingSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const latestOiValRef = useRef<number | null>(null);
  const latestFundingValRef = useRef<number | null>(null);
  const markersApiRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const didInitialZoomRef = useRef(false);
  const lastCandleTimeRef = useRef<number>(0);
  const liveCandleRef = useRef<CandleBar | null>(liveCandle);
  liveCandleRef.current = liveCandle;
  const [venueScope, setVenueScope] = useState<VenueScope>("combined");
  const [showVwap, setShowVwap] = useState<boolean>(() => {
    try {
      return localStorage.getItem("sr_show_vwap") !== "false";
    } catch {
      return true;
    }
  });
  const showVwapRef = useRef(showVwap);
  showVwapRef.current = showVwap;
  const [showOi, setShowOi] = useState<boolean>(() => {
    try {
      return localStorage.getItem("sr_show_oi") !== "false";
    } catch {
      return true;
    }
  });
  const [showFunding, setShowFunding] = useState<boolean>(() => {
    try {
      return localStorage.getItem("sr_show_funding") !== "false";
    } catch {
      return true;
    }
  });
  const [oiUnit, setOiUnit] = useState<OiUnit>(() => {
    try {
      return localStorage.getItem("sr_oi_unit") === "coins" ? "coins" : "usd";
    } catch {
      return "usd";
    }
  });
  const [paneMetrics, setPaneMetrics] = useState<{
    mainHeight: number;
    oiTop: number | null;
    fundingTop: number | null;
  }>({ mainHeight: 490, oiTop: null, fundingTop: null });
  const [hoverValues, setHoverValues] = useState<{
    oi: number | null;
    funding: number | null;
  }>({ oi: null, funding: null });
  const [latestIndicators, setLatestIndicators] = useState<{
    oi: number | null;
    funding: number | null;
  }>({ oi: null, funding: null });
  const [measureMode, setMeasureMode] = useState(false);
  const measureModeRef = useRef(measureMode);
  measureModeRef.current = measureMode;
  const [measureBox, setMeasureBox] = useState<MeasureBox | null>(null);
  const measureBoxRef = useRef<MeasureBox | null>(measureBox);
  measureBoxRef.current = measureBox;
  const dragOriginRef = useRef<{ x: number; y: number } | null>(null);
  const [layoutTick, setLayoutTick] = useState(0);

  const syncPaneMetrics = () => {
    const chart = chartRef.current;
    const el = containerRef.current;
    if (!chart || !el) return;
    const panes = chart.panes();
    if (panes.length === 0) return;
    const containerTop = el.getBoundingClientRect().top;
    const mainH = panes[0].getHeight();
    let oiTop: number | null = null;
    let fundingTop: number | null = null;
    let yAcc = 0;
    for (let idx = 0; idx < panes.length; idx++) {
      const p = panes[idx];
      const paneEl = p.getHTMLElement();
      const topPos = paneEl
        ? Math.round(paneEl.getBoundingClientRect().top - containerTop)
        : yAcc;
      if (oiPaneRef.current && p === oiPaneRef.current) {
        oiTop = topPos;
      } else if (fundingPaneRef.current && p === fundingPaneRef.current) {
        fundingTop = topPos;
      }
      yAcc += p.getHeight();
    }
    setPaneMetrics((prev) =>
      prev.mainHeight === mainH && prev.oiTop === oiTop && prev.fundingTop === fundingTop
        ? prev
        : { mainHeight: mainH, oiTop, fundingTop }
    );
  };

  const clientToMeasurePoint = (clientX: number, clientY: number): MeasurePoint | null => {
    const el = containerRef.current;
    const chart = chartRef.current;
    const series = candleSeriesRef.current;
    if (!el || !chart || !series) return null;
    const rect = el.getBoundingClientRect();
    const x = clientX - rect.left;
    const mainH = chart.panes()[0]?.getHeight() ?? rect.height;
    const y = Math.max(0, Math.min(clientY - rect.top, mainH));
    const logical = chart.timeScale().coordinateToLogical(x);
    const price = series.coordinateToPrice(y);
    if (logical === null || price === null) return null;
    return { price: Number(price), logical: Number(logical) };
  };

  useEffect(() => {
    setMeasureBox(null);
  }, [symbol, interval]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && (measureBoxRef.current || measureModeRef.current)) {
        setMeasureBox(null);
        setMeasureMode(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const venueStats = useMemo(() => {
    const cexVenues = venues.filter((v) => v.venue !== "hyperliquid");
    const dexVenues = venues.filter((v) => v.venue === "hyperliquid");
    const cexOi = cexVenues.reduce((s, v) => s + v.open_interest_usd, 0);
    const dexOi = dexVenues.reduce((s, v) => s + v.open_interest_usd, 0);
    const totalOi = cexOi + dexOi;
    const cexPct = totalOi > 0 ? (cexOi / totalOi) * 100 : cexVenues.length > 0 ? 100 : 0;
    const dexPct = totalOi > 0 ? (dexOi / totalOi) * 100 : 0;
    const activeScope: VenueScope =
      venueScope === "dex" && dexVenues.length === 0 ? "combined" : venueScope;
    const scopeScale =
      activeScope === "combined"
        ? 1.0
        : activeScope === "cex"
          ? totalOi > 0
            ? cexOi / totalOi
            : 1.0
          : totalOi > 0
            ? dexOi / totalOi
            : 0.0;
    return { cexVenues, dexVenues, cexOi, dexOi, totalOi, cexPct, dexPct, activeScope, scopeScale };
  }, [venues, venueScope]);

  const filteredLiquidations = useMemo(() => {
    if (venueStats.activeScope === "dex") return [];
    return liquidations;
  }, [liquidations, venueStats.activeScope]);

  const hitStats = useMemo(() => {
    let shortUsd = 0;
    let shortCount = 0;
    let longUsd = 0;
    let longCount = 0;
    for (const ev of filteredLiquidations) {
      if (ev.side === "SHORT_LIQ") {
        shortUsd += ev.notional_usd;
        shortCount += 1;
      } else {
        longUsd += ev.notional_usd;
        longCount += 1;
      }
    }
    const sweptShortUsd = (sweptSummary?.swept_short_usd ?? 0) * venueStats.scopeScale;
    const sweptLongUsd = (sweptSummary?.swept_long_usd ?? 0) * venueStats.scopeScale;
    return {
      shortUsd,
      shortCount,
      longUsd,
      longCount,
      sweptShortUsd,
      sweptLongUsd,
      peakShortSweptPx: sweptSummary?.peak_short_swept_price ?? null,
      peakLongSweptPx: sweptSummary?.peak_long_swept_price ?? null,
    };
  }, [filteredLiquidations, sweptSummary, venueStats.scopeScale]);

  const historyDays = useMemo(() => {
    if (candles.length < 2) return "0d";
    const days = (candles[candles.length - 1].time - candles[0].time) / 86400;
    return days >= 365 ? `${(days / 365).toFixed(1)}y` : `${days.toFixed(1)}d`;
  }, [candles]);

  const zoomBars = (bars: number | "ALL") => {
    const chart = chartRef.current;
    if (!chart || candles.length === 0) return;
    if (bars === "ALL") {
      chart.timeScale().fitContent();
    } else {
      chart.timeScale().setVisibleLogicalRange({
        from: Math.max(0, candles.length - bars),
        to: candles.length + 4,
      });
    }
  };

  // Create chart instance only when symbol, interval, or theme changes
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const isLight = theme === "light";
    const bgColor = isLight ? "#ffffff" : "#111114";
    const textColor = isLight ? "#64748b" : "#71717a";
    const gridColor = isLight ? "rgba(15, 23, 42, 0.05)" : "rgba(255, 255, 255, 0.04)";
    const borderColor = isLight ? "#e2e5ea" : "#27272a";
    const upColor = isLight ? "#059669" : "#10b981";
    const downColor = isLight ? "#e11d48" : "#f43f5e";

    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: bgColor },
        textColor,
        fontFamily: "'JetBrains Mono', monospace",
        fontSize: 11,
        panes: {
          enableResize: true,
          separatorColor: borderColor,
          separatorHoverColor: isLight ? "rgba(15, 23, 42, 0.14)" : "rgba(255, 255, 255, 0.14)",
        },
      },
      grid: {
        vertLines: { color: gridColor },
        horzLines: { color: gridColor },
      },
      crosshair: {
        vertLine: { color: isLight ? "#94a3b8" : "#52525b", width: 1, style: LineStyle.Dashed },
        horzLine: { color: isLight ? "#94a3b8" : "#52525b", width: 1, style: LineStyle.Dashed },
      },
      rightPriceScale: {
        borderColor,
        scaleMargins: { top: 0.08, bottom: 0.18 },
      },
      timeScale: {
        borderColor,
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 4,
        barSpacing: 7,
      },
      width: el.clientWidth,
      height: el.clientHeight,
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor,
      downColor,
      borderVisible: false,
      wickUpColor: upColor,
      wickDownColor: downColor,
    });

    const cvdSeries = chart.addSeries(HistogramSeries, {
      priceScaleId: "",
      priceFormat: { type: "volume" },
    });
    cvdSeries.priceScale().applyOptions({
      scaleMargins: { top: 0.85, bottom: 0.0 },
    });

    const vwapColor = isLight ? "#d97706" : "#f59e0b";
    const vwapSeries = chart.addSeries(LineSeries, {
      color: vwapColor,
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: true,
      crosshairMarkerVisible: true,
      title: "VWAP",
      visible: showVwapRef.current,
    });

    const markersApi = createSeriesMarkers(candleSeries, []);

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    cvdSeriesRef.current = cvdSeries;
    vwapSeriesRef.current = vwapSeries;
    vwapStateRef.current = null;
    markersApiRef.current = markersApi;
    priceLinesRef.current = [];
    didInitialZoomRef.current = false;
    lastCandleTimeRef.current = 0;

    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        chart.applyOptions({
          width: entry.contentRect.width,
          height: entry.contentRect.height,
        });
      }
      requestAnimationFrame(syncPaneMetrics);
      if (measureBoxRef.current) setLayoutTick((t) => t + 1);
    });
    ro.observe(el);

    const onRangeChange = () => {
      if (measureBoxRef.current) setLayoutTick((t) => t + 1);
    };

    const onCrosshairMove = (param: { seriesData: Map<unknown, unknown> }) => {
      const oiS = oiSeriesRef.current;
      const fundS = fundingSeriesRef.current;
      let nextOi: number | null = null;
      let nextFund: number | null = null;
      if (oiS) {
        const d = param.seriesData.get(oiS) as { value?: unknown } | undefined;
        if (d && typeof d.value === "number") nextOi = d.value;
      }
      if (fundS) {
        const d = param.seriesData.get(fundS) as { value?: unknown } | undefined;
        if (d && typeof d.value === "number") nextFund = d.value;
      }
      setHoverValues((prev) =>
        prev.oi === nextOi && prev.funding === nextFund ? prev : { oi: nextOi, funding: nextFund }
      );
    };

    chart.timeScale().subscribeVisibleLogicalRangeChange(onRangeChange);
    chart.subscribeCrosshairMove(onCrosshairMove);

    return () => {
      chart.unsubscribeCrosshairMove(onCrosshairMove);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(onRangeChange);
      ro.disconnect();
      markersApi.detach();
      markersApiRef.current = null;
      priceLinesRef.current = [];
      candleSeriesRef.current = null;
      cvdSeriesRef.current = null;
      vwapSeriesRef.current = null;
      vwapStateRef.current = null;
      oiPaneRef.current = null;
      oiSeriesRef.current = null;
      fundingPaneRef.current = null;
      fundingSeriesRef.current = null;
      latestOiValRef.current = null;
      latestFundingValRef.current = null;
      chartRef.current = null;
      chart.remove();
    };
  }, [symbol, interval, theme]);

  // Update candles & liquidation lines in-place to preserve user pan/zoom on auto-refresh
  useEffect(() => {
    const chart = chartRef.current;
    const candleSeries = candleSeriesRef.current;
    const cvdSeries = cvdSeriesRef.current;
    const vwapSeries = vwapSeriesRef.current;
    if (!chart || !candleSeries || !cvdSeries || !vwapSeries || candles.length === 0) return;

    // Guard against stale candles from the previous timeframe during async transitions
    if (candlesInterval && candlesInterval !== interval) return;

    const isLight = theme === "light";
    const upColor = isLight ? "#059669" : "#10b981";
    const downColor = isLight ? "#e11d48" : "#f43f5e";

    const lastPx = candles[candles.length - 1].close;
    const precision = lastPx < 0.0001 ? 8 : lastPx < 0.01 ? 6 : lastPx < 1 ? 5 : lastPx < 100 ? 4 : 2;
    const minMove = Math.pow(10, -precision);

    candleSeries.applyOptions({
      priceFormat: { type: "price", precision, minMove },
    });
    vwapSeries.applyOptions({
      priceFormat: { type: "price", precision, minMove },
    });

    candleSeries.setData(
      candles.map((c) => ({
        time: c.time as UTCTimestamp,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }))
    );

    const { points: vwapPoints, state: vwapState } = computeVwapSeries(candles, interval);
    vwapSeries.setData(vwapPoints);
    vwapStateRef.current = vwapState;

    cvdSeries.setData(
      candles.map((c) => ({
        time: c.time as UTCTimestamp,
        value: Math.abs(c.cvd_delta),
        color:
          c.cvd_delta >= 0
            ? isLight
              ? "rgba(5, 150, 105, 0.25)"
              : "rgba(16, 185, 129, 0.3)"
            : isLight
              ? "rgba(225, 29, 72, 0.24)"
              : "rgba(244, 63, 94, 0.3)",
      }))
    );

    const restLastTime = candles[candles.length - 1].time;
    lastCandleTimeRef.current = restLastTime;
    const latestLive = liveCandleRef.current;
    if (latestLive && latestLive.time >= restLastTime) {
      applyLiveBar(candleSeries, cvdSeries, latestLive, isLight);
      applyLiveVwap(vwapSeries, latestLive, interval, vwapState);
      lastCandleTimeRef.current = latestLive.time;
    }

    // Clear previous price lines before drawing new spaced clusters
    for (const line of priceLinesRef.current) {
      candleSeries.removePriceLine(line);
    }
    priceLinesRef.current = [];

    const minGap = MIN_GAP_PCT_BY_TF[interval] ?? 2.5;
    const topShort = pickSpacedClusters(clusters, "short_liq", 3, minGap);
    const topLong = pickSpacedClusters(clusters, "long_liq", 3, minGap);
    const scopePrefix =
      venueStats.activeScope === "combined" ? "" : `${venueStats.activeScope.toUpperCase()} `;

    topShort.forEach((c, idx) => {
      const scaledUsd = c.estimated_usd * venueStats.scopeScale;
      if (scaledUsd <= 0) return;
      const line = candleSeries.createPriceLine({
        price: c.price,
        color: idx === 0 ? upColor : isLight ? "rgba(5, 150, 105, 0.5)" : "rgba(16, 185, 129, 0.5)",
        lineWidth: idx === 0 ? 2 : 1,
        lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
        title: `${scopePrefix}S-LIQ ${formatUsd(scaledUsd)} · ${c.dominant_leverage.split(" ")[0]}`,
      });
      priceLinesRef.current.push(line);
    });

    topLong.forEach((c, idx) => {
      const scaledUsd = c.estimated_usd * venueStats.scopeScale;
      if (scaledUsd <= 0) return;
      const line = candleSeries.createPriceLine({
        price: c.price,
        color: idx === 0 ? downColor : isLight ? "rgba(225, 29, 72, 0.5)" : "rgba(244, 63, 94, 0.5)",
        lineWidth: idx === 0 ? 2 : 1,
        lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
        title: `${scopePrefix}L-LIQ ${formatUsd(scaledUsd)} · ${c.dominant_leverage.split(" ")[0]}`,
      });
      priceLinesRef.current.push(line);
    });

    if (hitStats.peakShortSweptPx !== null && hitStats.sweptShortUsd > 0) {
      const line = candleSeries.createPriceLine({
        price: hitStats.peakShortSweptPx,
        color: isLight ? "rgba(5, 150, 105, 0.45)" : "rgba(52, 211, 153, 0.55)",
        lineWidth: 1,
        lineStyle: LineStyle.Dotted,
        axisLabelVisible: true,
        title: `HIT S-LIQ ~${formatUsd(hitStats.sweptShortUsd)}`,
      });
      priceLinesRef.current.push(line);
    }

    if (hitStats.peakLongSweptPx !== null && hitStats.sweptLongUsd > 0) {
      const line = candleSeries.createPriceLine({
        price: hitStats.peakLongSweptPx,
        color: isLight ? "rgba(225, 29, 72, 0.45)" : "rgba(251, 113, 133, 0.55)",
        lineWidth: 1,
        lineStyle: LineStyle.Dotted,
        axisLabelVisible: true,
        title: `HIT L-LIQ ~${formatUsd(hitStats.sweptLongUsd)}`,
      });
      priceLinesRef.current.push(line);
    }

    if (!didInitialZoomRef.current) {
      didInitialZoomRef.current = true;
      chart.timeScale().setVisibleLogicalRange({
        from: Math.max(0, candles.length - 160),
        to: candles.length + 4,
      });
    }
  }, [candles, candlesInterval, clusters, interval, symbol, theme, venueStats.activeScope, venueStats.scopeScale, hitStats.peakShortSweptPx, hitStats.peakLongSweptPx, hitStats.sweptShortUsd, hitStats.sweptLongUsd]);

  // Render real-time exchange liquidation hits onto matching candles
  useEffect(() => {
    const markersApi = markersApiRef.current;
    if (!markersApi) return;
    if (candles.length === 0 || (candlesInterval && candlesInterval !== interval)) {
      markersApi.setMarkers([]);
      return;
    }

    const isLight = theme === "light";
    const upColor = isLight ? "#059669" : "#10b981";
    const downColor = isLight ? "#e11d48" : "#f43f5e";
    const stepSec = INTERVAL_SECONDS[interval];
    const firstBarTime = candles[0].time;
    const lastBarTime = candles[candles.length - 1].time;

    const bucketMap = new Map<number, { shortUsd: number; shortCnt: number; longUsd: number; longCnt: number }>();
    for (const ev of filteredLiquidations) {
      const evSec = Math.floor(ev.timestamp_ms / 1000);
      const rawBucket = Math.floor(evSec / stepSec) * stepSec;
      const barTime = Math.max(firstBarTime, Math.min(lastBarTime, rawBucket));
      if (barTime < firstBarTime) continue;
      const entry = bucketMap.get(barTime) ?? { shortUsd: 0, shortCnt: 0, longUsd: 0, longCnt: 0 };
      if (ev.side === "SHORT_LIQ") {
        entry.shortUsd += ev.notional_usd;
        entry.shortCnt += 1;
      } else {
        entry.longUsd += ev.notional_usd;
        entry.longCnt += 1;
      }
      bucketMap.set(barTime, entry);
    }

    const markers: SeriesMarker<Time>[] = [];
    const sortedTimes = [...bucketMap.keys()].sort((a, b) => a - b);
    for (const t of sortedTimes) {
      const b = bucketMap.get(t)!;
      if (b.shortUsd > 0) {
        markers.push({
          time: t as UTCTimestamp,
          position: "aboveBar",
          shape: "arrowUp",
          color: upColor,
          text: `S-LIQ ${formatUsd(b.shortUsd)}${b.shortCnt > 1 ? ` (${b.shortCnt})` : ""}`,
        });
      }
      if (b.longUsd > 0) {
        markers.push({
          time: t as UTCTimestamp,
          position: "belowBar",
          shape: "arrowDown",
          color: downColor,
          text: `L-LIQ ${formatUsd(b.longUsd)}${b.longCnt > 1 ? ` (${b.longCnt})` : ""}`,
        });
      }
    }
    markersApi.setMarkers(markers);
  }, [candles, candlesInterval, filteredLiquidations, interval, theme]);

  // Persist OI & Funding pane toggles and OI unit preference
  useEffect(() => {
    try {
      localStorage.setItem("sr_show_oi", String(showOi));
      localStorage.setItem("sr_show_funding", String(showFunding));
      localStorage.setItem("sr_oi_unit", oiUnit);
    } catch {
      // ignore storage errors
    }
  }, [showOi, showFunding, oiUnit]);

  // Manage synced Coinglass-style Open Interest & Funding Rate sub-panes in-place
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    if (candlesInterval && candlesInterval !== interval) return;

    const isLight = theme === "light";
    const borderColor = isLight ? "#e2e5ea" : "#27272a";

    // 1. Open Interest Pane (Blue filled area)
    if (showOi) {
      if (!oiPaneRef.current || !oiSeriesRef.current) {
        const oiPane = chart.addPane();
        const oiSeries = oiPane.addSeries(AreaSeries, {
          lineColor: isLight ? "#2563eb" : "#3b82f6",
          topColor: isLight ? "rgba(37, 99, 235, 0.55)" : "rgba(59, 130, 246, 0.78)",
          bottomColor: isLight ? "rgba(37, 99, 235, 0.14)" : "rgba(37, 99, 235, 0.45)",
          lineWidth: 2,
          priceLineVisible: false,
          lastValueVisible: true,
          crosshairMarkerVisible: true,
          priceFormat: {
            type: "custom",
            minMove: 0.01,
            formatter: (v: number) => (oiUnit === "usd" ? formatUsd(v) : formatCompactCoins(v)),
          },
        });
        oiPane.priceScale("right").applyOptions({
          borderColor,
          scaleMargins: { top: 0.18, bottom: 0.04 },
        });
        oiPaneRef.current = oiPane;
        oiSeriesRef.current = oiSeries;
      } else {
        oiSeriesRef.current.applyOptions({
          priceFormat: {
            type: "custom",
            minMove: 0.01,
            formatter: (v: number) => (oiUnit === "usd" ? formatUsd(v) : formatCompactCoins(v)),
          },
        });
      }
      // Keep OI ordered directly below Price (pane 1) when Funding is also open
      if (oiPaneRef.current.paneIndex() !== 1) {
        oiPaneRef.current.moveTo(1);
      }
      const { data: oiData, latest: oiLatest } = alignOiToCandles(candles, oiHistory, oiUnit);
      oiSeriesRef.current.setData(oiData);
      latestOiValRef.current = oiLatest;
    } else if (oiPaneRef.current) {
      const idx = oiPaneRef.current.paneIndex();
      if (idx > 0 && idx < chart.panes().length) {
        chart.removePane(idx);
      }
      oiPaneRef.current = null;
      oiSeriesRef.current = null;
      latestOiValRef.current = null;
    }

    // 2. Funding Rate Pane (Green positive / Red negative zero-baseline histogram)
    if (showFunding) {
      if (!fundingPaneRef.current || !fundingSeriesRef.current) {
        const fundPane = chart.addPane();
        const fundSeries = fundPane.addSeries(HistogramSeries, {
          base: 0,
          priceLineVisible: false,
          lastValueVisible: true,
          priceFormat: {
            type: "custom",
            minMove: 0.0001,
            formatter: (v: number) => formatFundingRate(v),
          },
        });
        fundSeries.createPriceLine({
          price: 0,
          color: isLight ? "rgba(100, 116, 139, 0.35)" : "rgba(161, 161, 170, 0.3)",
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: false,
          title: "",
        });
        fundPane.priceScale("right").applyOptions({
          borderColor,
          scaleMargins: { top: 0.18, bottom: 0.1 },
        });
        fundingPaneRef.current = fundPane;
        fundingSeriesRef.current = fundSeries;
      }
      const { data: fundData, latest: fundLatest } = alignFundingToCandles(
        candles,
        fundingHistory,
        isLight
      );
      fundingSeriesRef.current.setData(fundData);
      latestFundingValRef.current = fundLatest;
    } else if (fundingPaneRef.current) {
      const idx = fundingPaneRef.current.paneIndex();
      if (idx > 0 && idx < chart.panes().length) {
        chart.removePane(idx);
      }
      fundingPaneRef.current = null;
      fundingSeriesRef.current = null;
      latestFundingValRef.current = null;
    }

    // Rebalance pane proportions so price stays dominant and sub-panes stay crisp
    const panes = chart.panes();
    if (panes[0]) {
      panes[0].setStretchFactor(showOi || showFunding ? 3.4 : 1.0);
    }
    if (oiPaneRef.current) {
      oiPaneRef.current.setStretchFactor(1.0);
    }
    if (fundingPaneRef.current) {
      fundingPaneRef.current.setStretchFactor(0.95);
    }

    setLatestIndicators({
      oi: latestOiValRef.current,
      funding: latestFundingValRef.current,
    });
    const rafId = requestAnimationFrame(syncPaneMetrics);
    return () => cancelAnimationFrame(rafId);
  }, [showOi, showFunding, oiUnit, oiHistory, fundingHistory, candles, candlesInterval, interval, symbol, theme]);

  // Toggle VWAP visibility in-place without recreating chart or resetting zoom
  useEffect(() => {
    try {
      localStorage.setItem("sr_show_vwap", String(showVwap));
    } catch {
      // ignore storage errors
    }
    vwapSeriesRef.current?.applyOptions({ visible: showVwap });
  }, [showVwap]);

  // Apply live tick updates in-place via series.update() without resetting zoom or price lines
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    const cvdSeries = cvdSeriesRef.current;
    if (!liveCandle || !candleSeries || !cvdSeries) return;
    if (lastCandleTimeRef.current === 0 || liveCandle.time < lastCandleTimeRef.current) return;

    const isLight = theme === "light";
    applyLiveBar(candleSeries, cvdSeries, liveCandle, isLight);
    if (vwapSeriesRef.current && vwapStateRef.current) {
      applyLiveVwap(vwapSeriesRef.current, liveCandle, interval, vwapStateRef.current);
    }
    if (liveCandle.time > lastCandleTimeRef.current) {
      if (oiSeriesRef.current && latestOiValRef.current !== null) {
        oiSeriesRef.current.update({
          time: liveCandle.time as UTCTimestamp,
          value: latestOiValRef.current,
        });
      }
      if (fundingSeriesRef.current && latestFundingValRef.current !== null) {
        const fVal = latestFundingValRef.current;
        fundingSeriesRef.current.update({
          time: liveCandle.time as UTCTimestamp,
          value: fVal,
          color:
            fVal >= 0
              ? isLight
                ? "rgba(5, 150, 105, 0.85)"
                : "rgba(16, 185, 129, 0.88)"
              : isLight
                ? "rgba(225, 29, 72, 0.85)"
                : "rgba(244, 63, 94, 0.88)",
        });
      }
    }
    lastCandleTimeRef.current = liveCandle.time;
  }, [liveCandle, interval, symbol, theme]);

  const headerPrice = livePrice ?? liveCandle?.close ?? (candles.length > 0 ? candles[candles.length - 1].close : null);

  const measureOverlay = useMemo(() => {
    void layoutTick;
    if (!measureBox) return null;
    const chart = chartRef.current;
    const series = candleSeriesRef.current;
    const el = containerRef.current;
    if (!chart || !series || !el) return null;

    const x1 = chart.timeScale().logicalToCoordinate(measureBox.a.logical as Logical);
    const x2 = chart.timeScale().logicalToCoordinate(measureBox.b.logical as Logical);
    const y1 = series.priceToCoordinate(measureBox.a.price);
    const y2 = series.priceToCoordinate(measureBox.b.price);
    if (x1 === null || x2 === null || y1 === null || y2 === null) return null;

    const left = Math.min(x1, x2);
    const top = Math.min(y1, y2);
    const width = Math.max(2, Math.abs(x2 - x1));
    const height = Math.max(2, Math.abs(y2 - y1));
    const delta = measureBox.b.price - measureBox.a.price;
    const pct = measureBox.a.price > 0 ? (delta / measureBox.a.price) * 100 : 0;
    const barsCount = Math.round(Math.abs(measureBox.b.logical - measureBox.a.logical));
    const duration = formatDuration(barsCount * INTERVAL_SECONDS[interval]);
    const isUp = delta >= 0;

    const maxW = Math.max(220, el.clientWidth - 90);
    const maxMainH = chart.panes()[0]?.getHeight() ?? el.clientHeight;
    const pillLeft = Math.max(8, Math.min(left + width / 2 - 90, maxW - 190));
    const pillTop = isUp
      ? Math.max(8, top - 34)
      : Math.min(Math.max(8, maxMainH - 54), top + height + 8);

    return {
      left,
      top,
      width,
      height,
      x1,
      y1,
      x2,
      y2,
      delta,
      pct,
      barsCount,
      duration,
      isUp,
      locked: measureBox.locked,
      pillLeft,
      pillTop,
    };
  }, [measureBox, layoutTick, interval, theme]);

  return (
    <div className="panel overflow-hidden flex flex-col">
      <div className="px-4 py-2.5 hairline-b flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-xs font-semibold text-[var(--text-primary)]">{symbol}</span>
          {headerPrice !== null && (
            <span className="inline-flex items-center gap-1.5 text-xs font-mono-num font-semibold text-[var(--text-primary)]">
              <span
                className={`h-1.5 w-1.5 rounded-full ${tickerConnected ? "animate-pulse" : ""}`}
                style={{ backgroundColor: tickerConnected ? "var(--bull)" : "var(--text-muted)" }}
                title={tickerConnected ? "Real-time Binance WS stream" : "Connecting live stream"}
              />
              {formatPrice(headerPrice)}
            </span>
          )}
          <span className="text-[11px] font-mono-num text-[var(--text-muted)]">
            {candles.length} bars · {historyDays}
          </span>

          <div className="flex items-center p-0.5 rounded-md panel-subtle">
            {(["15m", "1h", "4h", "1d"] as const).map((tf) => (
              <button
                key={tf}
                onClick={() => onIntervalChange(tf)}
                className={`px-2 py-0.5 text-[11px] font-mono-num rounded transition cursor-pointer ${
                  interval === tf
                    ? "bg-[var(--bg-panel)] text-[var(--text-primary)] font-semibold shadow-xs"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                }`}
              >
                {tf}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-2 text-[11px]">
          <div className="flex items-center p-0.5 rounded-md panel-subtle font-mono-num text-[10px]">
            {(
              [
                ["combined", "Combined"],
                ["cex", `CEX${venueStats.cexVenues.length ? ` (${venueStats.cexVenues.length})` : ""}`],
                ["dex", `DEX${venueStats.dexVenues.length ? ` (${venueStats.dexVenues.length})` : ""}`],
              ] as const
            ).map(([scopeKey, label]) => {
              const disabled = scopeKey === "dex" && venueStats.dexVenues.length === 0;
              const active = venueStats.activeScope === scopeKey;
              return (
                <button
                  key={scopeKey}
                  disabled={disabled}
                  onClick={() => setVenueScope(scopeKey)}
                  title={
                    disabled
                      ? "No DEX perpetual tracked for this token"
                      : `Show ${label} liquidation levels`
                  }
                  className={`px-2 py-0.5 rounded transition ${
                    disabled
                      ? "text-[var(--text-muted)] opacity-40 cursor-not-allowed"
                      : active
                        ? "bg-[var(--bg-panel)] text-[var(--text-primary)] font-semibold shadow-xs cursor-pointer"
                        : "text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                  }`}
                >
                  {label}
                </button>
              );
            })}
          </div>

          <div className="hidden xl:flex items-center gap-3 mr-1 text-[var(--text-muted)]">
            <span className="flex items-center gap-1.5">
              <span className="w-2.5 h-0.5 inline-block" style={{ backgroundColor: "var(--bull)" }} />
              Short Liq
            </span>
            <span className="flex items-center gap-1.5">
              <span className="w-2.5 h-0.5 inline-block" style={{ backgroundColor: "var(--bear)" }} />
              Long Liq
            </span>
          </div>

          <div className="flex items-center p-0.5 rounded-md panel-subtle font-mono-num text-[10px]">
            <button
              onClick={() => zoomBars(100)}
              title="Zoom to last 100 candles"
              className="px-2 py-0.5 text-[var(--text-muted)] hover:text-[var(--text-primary)] rounded cursor-pointer"
            >
              100 bars
            </button>
            <button
              onClick={() => zoomBars(300)}
              title="Zoom to last 300 candles"
              className="px-2 py-0.5 text-[var(--text-muted)] hover:text-[var(--text-primary)] rounded cursor-pointer"
            >
              300 bars
            </button>
            <button
              onClick={() => zoomBars("ALL")}
              title="Fit all loaded candles"
              className="px-2 py-0.5 text-[var(--text-muted)] hover:text-[var(--text-primary)] rounded cursor-pointer"
            >
              All
            </button>
          </div>

          <button
            type="button"
            onClick={() => setShowVwap((v) => !v)}
            className={`panel-subtle flex items-center gap-1.5 px-2 py-1 rounded-md text-[11px] font-mono-num transition cursor-pointer ${
              showVwap
                ? "hover:bg-[var(--bg-hover)] text-[var(--text-primary)] font-medium"
                : "text-[var(--text-muted)] opacity-60 hover:opacity-100"
            }`}
            title={
              showVwap
                ? `Click to hide ${interval === "1d" ? "Monthly" : "Daily"} VWAP`
                : `Click to show ${interval === "1d" ? "Monthly" : "Daily"} VWAP`
            }
          >
            <span
              className="w-2.5 h-0.5 rounded-full inline-block"
              style={{
                backgroundColor: showVwap
                  ? theme === "light"
                    ? "#d97706"
                    : "#f59e0b"
                  : "var(--text-muted)",
              }}
            />
            <span className={showVwap ? "" : "line-through"}>VWAP</span>
          </button>

          <div className="flex items-center p-0.5 rounded-md panel-subtle font-mono-num text-[11px]">
            <button
              type="button"
              onClick={() => setShowOi((v) => !v)}
              className={`flex items-center gap-1.5 px-2 py-0.5 rounded transition cursor-pointer ${
                showOi
                  ? "bg-[var(--bg-panel)] text-[var(--text-primary)] font-medium shadow-xs"
                  : "text-[var(--text-muted)] opacity-60 hover:opacity-100"
              }`}
              title={showOi ? "Click to hide Open Interest pane" : "Click to show Open Interest pane"}
            >
              <span
                className="w-2 h-2 rounded-xs inline-block"
                style={{
                  backgroundColor: showOi
                    ? theme === "light"
                      ? "#2563eb"
                      : "#3b82f6"
                    : "var(--text-muted)",
                }}
              />
              <span className={showOi ? "" : "line-through"}>OI</span>
            </button>
            {showOi && (
              <button
                type="button"
                onClick={() => setOiUnit((u) => (u === "usd" ? "coins" : "usd"))}
                className="px-1.5 py-0.5 text-[10px] text-[var(--text-muted)] hover:text-[var(--text-primary)] transition cursor-pointer border-l border-[var(--border-hairline)] ml-0.5"
                title="Switch Open Interest unit between USD and Coins"
              >
                {oiUnit === "usd" ? "USD" : "Coins"}
              </button>
            )}
          </div>

          <button
            type="button"
            onClick={() => setShowFunding((v) => !v)}
            className={`panel-subtle flex items-center gap-1.5 px-2 py-1 rounded-md text-[11px] font-mono-num transition cursor-pointer ${
              showFunding
                ? "hover:bg-[var(--bg-hover)] text-[var(--text-primary)] font-medium"
                : "text-[var(--text-muted)] opacity-60 hover:opacity-100"
            }`}
            title={showFunding ? "Click to hide Funding Rate pane" : "Click to show Funding Rate pane"}
          >
            <span
              className="w-2 h-2 rounded-xs inline-block"
              style={{
                backgroundColor: showFunding ? "var(--bull)" : "var(--text-muted)",
              }}
            />
            <span className={showFunding ? "" : "line-through"}>Funding</span>
          </button>

          <button
            onClick={() => {
              setMeasureMode((m) => {
                const next = !m;
                if (next) {
                  setMeasureBox(null);
                  dragOriginRef.current = null;
                } else if (measureBoxRef.current && !measureBoxRef.current.locked) {
                  setMeasureBox(null);
                }
                return next;
              });
            }}
            className={`panel-subtle flex items-center gap-1 px-2 py-1 rounded-md text-[11px] transition cursor-pointer ${
              measureMode
                ? "bg-[var(--text-primary)] text-[var(--bg-panel)] font-medium"
                : "hover:bg-[var(--bg-hover)] text-[var(--text-secondary)]"
            }`}
            title="Click & drag (or click 2 points) to measure price, %, and bars (Esc to clear)"
          >
            <Ruler className="w-3 h-3" />
            <span>Measure</span>
          </button>

          <button
            onClick={() => zoomBars(160)}
            className="panel-subtle hover:bg-[var(--bg-hover)] p-1.5 rounded-md text-[var(--text-secondary)] cursor-pointer"
            title="Reset zoom"
          >
            <RotateCcw className="w-3 h-3" />
          </button>

          <button
            onClick={onToggleExpand}
            className="panel-subtle hover:bg-[var(--bg-hover)] flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[var(--text-secondary)] cursor-pointer text-[11px]"
          >
            {expanded ? <Minimize2 className="w-3 h-3" /> : <Maximize2 className="w-3 h-3" />}
            <span>{expanded ? "Split" : "Expand"}</span>
          </button>
        </div>
      </div>

      {/* Compact CEX / DEX / Combined Venue & Triggered Liquidation HUD Strip */}
      <div className="px-4 py-1.5 hairline-b bg-[var(--bg-subtle)] flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono-num">
        <div className="flex flex-wrap items-center gap-2 text-[var(--text-muted)]">
          <span>
            Combined OI <strong className="text-[var(--text-primary)] font-semibold">{formatUsd(venueStats.totalOi)}</strong>
          </span>
          <span className="text-[var(--border-hairline)]">|</span>
          <span>
            CEX <strong className="text-[var(--text-primary)]">{venueStats.cexPct.toFixed(0)}%</strong>{" "}
            ({venueStats.cexVenues.map((v) => `${SHORT_VENUE_NAME[v.venue]} ${formatUsd(v.open_interest_usd)}`).join(" · ") || "—"})
          </span>
          <span className="text-[var(--border-hairline)]">|</span>
          <span>
            DEX{" "}
            {venueStats.dexVenues.length > 0 ? (
              <>
                <strong className="text-[var(--text-primary)]">{venueStats.dexPct.toFixed(0)}%</strong> (HL{" "}
                {formatUsd(venueStats.dexOi)})
              </>
            ) : (
              <span>None</span>
            )}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <span style={{ color: "var(--bull)" }}>
            Shorts Liq&apos;d: <strong>{formatUsd(hitStats.shortUsd)}</strong> ({hitStats.shortCount})
            {hitStats.sweptShortUsd > 0 && hitStats.peakShortSweptPx !== null && (
              <span className="text-[var(--text-muted)] ml-1">
                · Swept ~{formatUsd(hitStats.sweptShortUsd)} @ {formatPrice(hitStats.peakShortSweptPx)}
              </span>
            )}
          </span>
          <span style={{ color: "var(--bear)" }}>
            Longs Liq&apos;d: <strong>{formatUsd(hitStats.longUsd)}</strong> ({hitStats.longCount})
            {hitStats.sweptLongUsd > 0 && hitStats.peakLongSweptPx !== null && (
              <span className="text-[var(--text-muted)] ml-1">
                · Swept ~{formatUsd(hitStats.sweptLongUsd)} @ {formatPrice(hitStats.peakLongSweptPx)}
              </span>
            )}
          </span>
        </div>
      </div>

      <div className="relative" onPointerUp={() => requestAnimationFrame(syncPaneMetrics)}>
        <div
          ref={containerRef}
          className={`w-full ${
            showOi && showFunding
              ? expanded
                ? "h-[850px]"
                : "h-[730px]"
              : showOi || showFunding
                ? expanded
                  ? "h-[730px]"
                  : "h-[615px]"
                : expanded
                  ? "h-[600px]"
                  : "h-[490px]"
          }`}
        />
        {showOi && paneMetrics.oiTop !== null && (
          <div
            className="absolute left-3 z-10 pointer-events-none flex items-center gap-2 text-[10px] font-mono-num px-1.5 py-0.5 rounded"
            style={{
              top: paneMetrics.oiTop + 6,
              backgroundColor: theme === "light" ? "rgba(255,255,255,0.82)" : "rgba(17,17,20,0.82)",
            }}
          >
            <span className="text-[var(--text-muted)]">
              Open Interest ({oiUnit === "usd" ? "USD" : "Coins"})
            </span>
            {(hoverValues.oi ?? latestIndicators.oi) !== null ? (
              <span
                className="font-semibold"
                style={{ color: theme === "light" ? "#2563eb" : "#60a5fa" }}
              >
                {oiUnit === "usd"
                  ? formatUsd((hoverValues.oi ?? latestIndicators.oi)!)
                  : formatCompactCoins((hoverValues.oi ?? latestIndicators.oi)!)}
              </span>
            ) : (
              <span className="text-[var(--text-muted)]">No history</span>
            )}
          </div>
        )}
        {showFunding && paneMetrics.fundingTop !== null && (
          <div
            className="absolute left-3 z-10 pointer-events-none flex items-center gap-2 text-[10px] font-mono-num px-1.5 py-0.5 rounded"
            style={{
              top: paneMetrics.fundingTop + 6,
              backgroundColor: theme === "light" ? "rgba(255,255,255,0.82)" : "rgba(17,17,20,0.82)",
            }}
          >
            <span className="text-[var(--text-muted)]">Funding Rate (8h)</span>
            {(hoverValues.funding ?? latestIndicators.funding) !== null ? (
              <span
                className="font-semibold"
                style={{
                  color:
                    (hoverValues.funding ?? latestIndicators.funding)! >= 0
                      ? "var(--bull)"
                      : "var(--bear)",
                }}
              >
                {formatFundingRate((hoverValues.funding ?? latestIndicators.funding)!)}
              </span>
            ) : (
              <span className="text-[var(--text-muted)]">No history</span>
            )}
          </div>
        )}
        {measureMode && (
          <div
            className="absolute left-0 right-0 top-0 z-10 cursor-crosshair touch-none"
            style={{ height: paneMetrics.mainHeight }}
            onPointerDown={(e) => {
              if (e.button !== 0) return;
              const pt = clientToMeasurePoint(e.clientX, e.clientY);
              if (!pt) return;
              dragOriginRef.current = { x: e.clientX, y: e.clientY };
              if (!measureBoxRef.current || measureBoxRef.current.locked) {
                setMeasureBox({ a: pt, b: pt, locked: false });
              } else {
                setMeasureBox({ a: measureBoxRef.current.a, b: pt, locked: true });
                setMeasureMode(false);
                dragOriginRef.current = null;
              }
            }}
            onPointerMove={(e) => {
              const cur = measureBoxRef.current;
              if (!cur || cur.locked) return;
              const pt = clientToMeasurePoint(e.clientX, e.clientY);
              if (!pt) return;
              setMeasureBox({ a: cur.a, b: pt, locked: false });
            }}
            onPointerUp={(e) => {
              const origin = dragOriginRef.current;
              const cur = measureBoxRef.current;
              dragOriginRef.current = null;
              if (!origin || !cur || cur.locked) return;
              const dist = Math.hypot(e.clientX - origin.x, e.clientY - origin.y);
              if (dist >= 6) {
                const pt = clientToMeasurePoint(e.clientX, e.clientY) ?? cur.b;
                setMeasureBox({ a: cur.a, b: pt, locked: true });
                setMeasureMode(false);
              }
            }}
          />
        )}
        {measureOverlay && (
          <div
            className="absolute left-0 right-0 top-0 z-20 pointer-events-none overflow-hidden"
            style={{ height: paneMetrics.mainHeight }}
          >
            <div
              className="absolute border"
              style={{
                left: measureOverlay.left,
                top: measureOverlay.top,
                width: measureOverlay.width,
                height: measureOverlay.height,
                backgroundColor: measureOverlay.isUp
                  ? "rgba(16, 185, 129, 0.14)"
                  : "rgba(244, 63, 94, 0.14)",
                borderColor: measureOverlay.isUp ? "var(--bull)" : "var(--bear)",
              }}
            />
            <div
              className="absolute w-2 h-2 rounded-full -translate-x-1 -translate-y-1"
              style={{
                left: measureOverlay.x1,
                top: measureOverlay.y1,
                backgroundColor: measureOverlay.isUp ? "var(--bull)" : "var(--bear)",
              }}
            />
            <div
              className="absolute w-2 h-2 rounded-full -translate-x-1 -translate-y-1"
              style={{
                left: measureOverlay.x2,
                top: measureOverlay.y2,
                backgroundColor: measureOverlay.isUp ? "var(--bull)" : "var(--bear)",
              }}
            />
            <div
              className="absolute pointer-events-auto flex items-center gap-2 px-2.5 py-1 rounded-md shadow-md text-[11px] font-mono-num border"
              style={{
                left: measureOverlay.pillLeft,
                top: measureOverlay.pillTop,
                backgroundColor: "var(--bg-panel)",
                borderColor: measureOverlay.isUp ? "var(--bull)" : "var(--bear)",
                color: "var(--text-primary)",
              }}
            >
              <span
                className="font-semibold"
                style={{ color: measureOverlay.isUp ? "var(--bull)" : "var(--bear)" }}
              >
                {measureOverlay.delta >= 0 ? "+" : "-"}
                {formatPrice(Math.abs(measureOverlay.delta))} ({measureOverlay.pct >= 0 ? "+" : ""}
                {measureOverlay.pct.toFixed(2)}%)
              </span>
              <span className="text-[var(--text-muted)]">
                · {measureOverlay.barsCount} bars · {measureOverlay.duration}
              </span>
              {measureOverlay.locked && (
                <button
                  type="button"
                  onClick={() => setMeasureBox(null)}
                  className="text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer ml-0.5"
                  title="Clear measurement (Esc)"
                >
                  <X className="w-3 h-3" />
                </button>
              )}
            </div>
          </div>
        )}
        {candles.length === 0 && !loading && (
          <div className="absolute inset-0 flex items-center justify-center text-xs text-[var(--text-muted)]">
            No OHLCV feed available for this symbol
          </div>
        )}
        {loading && (
          <div className="absolute inset-0 bg-[var(--bg-panel)]/70 flex items-center justify-center pointer-events-none">
            <div className="panel px-3 py-1.5 text-xs text-[var(--text-secondary)] font-mono-num">
              Loading {interval} levels...
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
