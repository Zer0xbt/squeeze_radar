import { useEffect, useMemo, useRef, useState } from "react";
import { Maximize2, Minimize2, RotateCcw, Ruler, X } from "lucide-react";
import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type Logical,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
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

interface PriceClusterChartProps {
  symbol: string;
  interval: ChartInterval;
  candlesInterval?: ChartInterval;
  onIntervalChange: (iv: ChartInterval) => void;
  candles: CandleBar[];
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
  const [measureMode, setMeasureMode] = useState(false);
  const measureModeRef = useRef(measureMode);
  measureModeRef.current = measureMode;
  const [measureBox, setMeasureBox] = useState<MeasureBox | null>(null);
  const measureBoxRef = useRef<MeasureBox | null>(measureBox);
  measureBoxRef.current = measureBox;
  const dragOriginRef = useRef<{ x: number; y: number } | null>(null);
  const [layoutTick, setLayoutTick] = useState(0);

  const clientToMeasurePoint = (clientX: number, clientY: number): MeasurePoint | null => {
    const el = containerRef.current;
    const chart = chartRef.current;
    const series = candleSeriesRef.current;
    if (!el || !chart || !series) return null;
    const rect = el.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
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
      if (measureBoxRef.current) setLayoutTick((t) => t + 1);
    });
    ro.observe(el);

    const onRangeChange = () => {
      if (measureBoxRef.current) setLayoutTick((t) => t + 1);
    };

    chart.timeScale().subscribeVisibleLogicalRangeChange(onRangeChange);

    return () => {
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(onRangeChange);
      ro.disconnect();
      markersApi.detach();
      markersApiRef.current = null;
      priceLinesRef.current = [];
      candleSeriesRef.current = null;
      cvdSeriesRef.current = null;
      vwapSeriesRef.current = null;
      vwapStateRef.current = null;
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

    applyLiveBar(candleSeries, cvdSeries, liveCandle, theme === "light");
    if (vwapSeriesRef.current && vwapStateRef.current) {
      applyLiveVwap(vwapSeriesRef.current, liveCandle, interval, vwapStateRef.current);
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
    const pillLeft = Math.max(8, Math.min(left + width / 2 - 90, maxW - 190));
    const pillTop = isUp
      ? Math.max(8, top - 34)
      : Math.min(Math.max(8, el.clientHeight - 54), top + height + 8);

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

      <div className="relative">
        <div
          ref={containerRef}
          className={`w-full transition-all ${expanded ? "h-[600px]" : "h-[490px]"}`}
        />
        {measureMode && (
          <div
            className="absolute inset-0 z-10 cursor-crosshair touch-none"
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
          <div className="absolute inset-0 z-20 pointer-events-none overflow-hidden">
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
