import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AiStrategistPanel } from "./components/AiStrategistPanel";
import { CrossVenueMatrix } from "./components/CrossVenueMatrix";
import { EventBacktestCard } from "./components/EventBacktestCard";
import { LiquidationHeatmapPanel } from "./components/LiquidationHeatmapPanel";
import { LiveLiqTape } from "./components/LiveLiqTape";
import { PriceClusterChart, type ChartInterval } from "./components/PriceClusterChart";
import { ScoreBreakdownCard } from "./components/ScoreBreakdownCard";
import { SqueezeScanner } from "./components/SqueezeScanner";
import { TopNav, type ThemeMode, type WorkspaceTab } from "./components/TopNav";
import { useLiveAssetTicker } from "./hooks/useLiveAssetTicker";
import { useLiveStream } from "./hooks/useLiveStream";
import type {
  AiStrategistThesis,
  AssetDetailResponse,
  EventBacktestResult,
  UserAiConfig,
} from "./types/market";

const DEFAULT_AI_CONFIG: UserAiConfig = { provider: "auto", apiKey: "", model: "" };

export default function App() {
  const { scanner, liquidations, wsConnected, refreshScanner } = useLiveStream();
  const [theme, setTheme] = useState<ThemeMode>(() => {
    const saved = localStorage.getItem("sr_theme");
    return saved === "dark" ? "dark" : "light";
  });
  const [selectedBase, setSelectedBase] = useState<string>("BTC");
  const [interval, setInterval] = useState<ChartInterval>("1h");
  const { liveCandle, livePrice, liveMarkPrice, liveMarkVenue, tickerConnected } = useLiveAssetTicker(
    selectedBase,
    interval
  );
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("overview");
  const [chartExpanded, setChartExpanded] = useState(false);

  const [detail, setDetail] = useState<AssetDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [detailTick, setDetailTick] = useState(0);
  const [silentRefresh, setSilentRefresh] = useState(false);

  const [btDir, setBtDir] = useState<"SHORT_SQUEEZE" | "LONG_SQUEEZE">("SHORT_SQUEEZE");
  const [btThreshold, setBtThreshold] = useState<number>(40);
  const [backtest, setBacktest] = useState<EventBacktestResult | null>(null);
  const [btLoading, setBtLoading] = useState(false);

  const [thesis, setThesis] = useState<AiStrategistThesis | null>(null);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiConfig, setAiConfig] = useState<UserAiConfig>(() => {
    try {
      const raw = localStorage.getItem("sr_ai_config");
      if (raw) {
        return { ...DEFAULT_AI_CONFIG, ...JSON.parse(raw) };
      }
    } catch {
      // ignore invalid storage
    }
    return DEFAULT_AI_CONFIG;
  });
  const aiConfigRef = useRef<UserAiConfig>(aiConfig);
  aiConfigRef.current = aiConfig;
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    localStorage.setItem("sr_theme", theme);
  }, [theme]);

  const [didAutoSelect, setDidAutoSelect] = useState(false);
  useEffect(() => {
    if (!didAutoSelect && scanner.length > 0) {
      setDidAutoSelect(true);
      const top = scanner[0];
      setSelectedBase(top.base);
      setBtDir(top.long_squeeze_score > top.short_squeeze_score ? "LONG_SQUEEZE" : "SHORT_SQUEEZE");
    }
  }, [scanner, didAutoSelect]);

  // Auto-refresh active asset detail every 30s silently without flashing loading overlay
  useEffect(() => {
    const id = window.setInterval(() => {
      setSilentRefresh(true);
      setDetailTick((t) => t + 1);
    }, 30_000);
    return () => window.clearInterval(id);
  }, []);

  // Fetch deep asset detail with AbortController
  useEffect(() => {
    const controller = new AbortController();
    const loadDetail = async () => {
      if (!silentRefresh) {
        setDetailLoading(true);
      }
      setDetailError(null);
      try {
        const res = await fetch(`/api/asset/${selectedBase}?interval=${interval}`, {
          signal: controller.signal,
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          setDetailError(err.detail || `Failed to load ${selectedBase} (${res.status})`);
          setDetail(null);
          return;
        }
        const data: AssetDetailResponse = await res.json();
        if (!controller.signal.aborted) {
          setDetail(data);
        }
      } catch (err) {
        if ((err as Error).name !== "AbortError") {
          setDetailError(`Network error loading ${selectedBase}`);
          setDetail(null);
        }
      } finally {
        if (!controller.signal.aborted) {
          setDetailLoading(false);
          setSilentRefresh(false);
        }
      }
    };
    loadDetail();
    return () => controller.abort();
  }, [selectedBase, interval, detailTick]);

  // Fetch event backtest with AbortController
  useEffect(() => {
    const controller = new AbortController();
    const loadBt = async () => {
      setBtLoading(true);
      try {
        const res = await fetch(
          `/api/backtest/${selectedBase}?direction=${btDir}&threshold=${btThreshold}&lookback_days=20`,
          { signal: controller.signal }
        );
        if (!res.ok) {
          if (!controller.signal.aborted) setBacktest(null);
          return;
        }
        const data: EventBacktestResult = await res.json();
        if (!controller.signal.aborted) setBacktest(data);
      } catch (err) {
        if ((err as Error).name !== "AbortError") setBacktest(null);
      } finally {
        if (!controller.signal.aborted) setBtLoading(false);
      }
    };
    loadBt();
    return () => controller.abort();
  }, [selectedBase, btDir, btThreshold]);

  // Fetch AI thesis locked to exact direction, threshold, and optional UI key override
  const fetchAiThesis = useCallback(
    async (
      base: string,
      dir: "SHORT_SQUEEZE" | "LONG_SQUEEZE",
      thr: number,
      signal?: AbortSignal,
      force = false,
      cfgOverride?: UserAiConfig
    ) => {
      const activeCfg = cfgOverride ?? aiConfigRef.current;
      setAiLoading(true);
      try {
        const res = await fetch(
          `/api/analyze/${base}?direction=${dir}&threshold=${thr}&force=${force}`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              provider: activeCfg.provider,
              model: activeCfg.model || null,
              api_key: activeCfg.apiKey || null,
            }),
            signal,
          }
        );
        if (!res.ok) {
          if (!signal?.aborted) setThesis(null);
          return;
        }
        const data: AiStrategistThesis = await res.json();
        if (!signal?.aborted) setThesis(data);
      } catch (err) {
        if ((err as Error).name !== "AbortError") setThesis(null);
      } finally {
        if (!signal?.aborted) setAiLoading(false);
      }
    },
    []
  );

  const prevAiKeyRef = useRef<{ base: string; dir: "SHORT_SQUEEZE" | "LONG_SQUEEZE" } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const prev = prevAiKeyRef.current;
    const keyChanged = !prev || prev.base !== selectedBase || prev.dir !== btDir;
    prevAiKeyRef.current = { base: selectedBase, dir: btDir };

    if (keyChanged) {
      fetchAiThesis(selectedBase, btDir, btThreshold, controller.signal);
      return () => controller.abort();
    }

    const timer = window.setTimeout(() => {
      fetchAiThesis(selectedBase, btDir, btThreshold, controller.signal);
    }, 500);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [selectedBase, btDir, btThreshold, fetchAiThesis]);

  const handleSaveAiConfig = (nextCfg: UserAiConfig) => {
    setAiConfig(nextCfg);
    try {
      localStorage.setItem("sr_ai_config", JSON.stringify(nextCfg));
    } catch {
      // ignore storage quota errors
    }
    fetchAiThesis(selectedBase, btDir, btThreshold, undefined, true, nextCfg);
  };

  const handleSelectBase = (base: string) => {
    setSilentRefresh(false);
    setSelectedBase(base);
    const match = scanner.find((r) => r.base === base);
    if (match) {
      setBtDir(match.long_squeeze_score > match.short_squeeze_score ? "LONG_SQUEEZE" : "SHORT_SQUEEZE");
    }
  };

  const handleForceRefresh = async () => {
    setRefreshing(true);
    setSilentRefresh(false);
    await refreshScanner();
    setDetailTick((t) => t + 1);
    setRefreshing(false);
  };

  const tickerMatchesDetail = detail?.base === selectedBase;
  const activeScannerLivePrice = livePrice ?? liveMarkPrice ?? null;
  const activeDetailLivePrice = tickerMatchesDetail
    ? (livePrice ?? liveMarkPrice ?? detail?.features.price ?? null)
    : (detail?.features.price ?? null);

  const coinLiquidations = useMemo(() => {
    if (!detail) return [];
    const seen = new Set<string>();
    const merged = [];
    for (const ev of liquidations) {
      if (ev.base === detail.base && !seen.has(ev.id)) {
        seen.add(ev.id);
        merged.push(ev);
      }
    }
    for (const ev of detail.recent_liquidations) {
      if (!seen.has(ev.id)) {
        seen.add(ev.id);
        merged.push(ev);
      }
    }
    return merged;
  }, [detail, liquidations]);

  return (
    <div className="min-h-screen flex flex-col">
      <TopNav
        scanner={scanner}
        liquidations={liquidations}
        wsConnected={wsConnected}
        activeTab={activeTab}
        onTabChange={setActiveTab}
        theme={theme}
        onToggleTheme={() => setTheme((t) => (t === "light" ? "dark" : "light"))}
        onSelectBase={handleSelectBase}
        onRefresh={handleForceRefresh}
        refreshing={refreshing}
      />

      <main className="flex-1 p-3 lg:p-4 grid grid-cols-1 lg:grid-cols-12 gap-3.5 max-w-[1920px] w-full mx-auto">
        <div className="lg:col-span-3 xl:col-span-2 lg:h-[calc(100vh-76px)] lg:sticky lg:top-[62px]">
          <SqueezeScanner
            rows={scanner}
            selectedBase={selectedBase}
            onSelect={handleSelectBase}
            liveSelectedPrice={activeScannerLivePrice}
          />
        </div>

        <div className="lg:col-span-9 xl:col-span-10 space-y-3.5">
          {detailError && (
            <div
              className="panel px-4 py-3 text-xs flex items-center justify-between"
              style={{ borderColor: "var(--bear)", color: "var(--bear)" }}
            >
              <span>{detailError}</span>
              <button
                onClick={() => handleSelectBase("BTC")}
                className="underline font-medium cursor-pointer"
              >
                Return to BTC
              </button>
            </div>
          )}

          {detail ? (
            <>
              <ScoreBreakdownCard detail={detail} livePrice={activeDetailLivePrice} />

              <div className="flex md:hidden items-center p-1 panel text-xs">
                {(
                  [
                    ["overview", "Overview"],
                    ["intelligence", "AI & Backtest"],
                    ["orderflow", "Venues & Tape"],
                  ] as const
                ).map(([id, label]) => (
                  <button
                    key={id}
                    onClick={() => setActiveTab(id)}
                    className={`flex-1 py-1.5 rounded font-medium transition cursor-pointer ${
                      activeTab === id
                        ? "bg-[var(--bg-hover)] text-[var(--text-primary)]"
                        : "text-[var(--text-muted)]"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {activeTab === "overview" && (
                <>
                  <div className="grid grid-cols-1 xl:grid-cols-12 gap-3.5">
                    <div className={chartExpanded ? "xl:col-span-12" : "xl:col-span-8 2xl:col-span-9"}>
                      <PriceClusterChart
                        symbol={detail.symbol}
                        interval={interval}
                        candlesInterval={detail.interval}
                        onIntervalChange={(iv) => {
                          setSilentRefresh(false);
                          setInterval(iv);
                        }}
                        candles={detail.candles}
                        oiHistory={detail.oi_history}
                        fundingHistory={detail.funding_history}
                        liveCandle={tickerMatchesDetail ? liveCandle : null}
                        livePrice={activeDetailLivePrice}
                        tickerConnected={tickerMatchesDetail ? tickerConnected : false}
                        clusters={detail.clusters}
                        venues={detail.venues}
                        liquidations={coinLiquidations}
                        sweptSummary={detail.swept_summary}
                        theme={theme}
                        loading={detailLoading}
                        expanded={chartExpanded}
                        onToggleExpand={() => setChartExpanded((v) => !v)}
                      />
                    </div>
                    <div className={chartExpanded ? "xl:col-span-12" : "xl:col-span-4 2xl:col-span-3"}>
                      <LiquidationHeatmapPanel
                        currentPrice={activeDetailLivePrice ?? detail.features.price}
                        interval={interval}
                        clusters={detail.clusters}
                        orderbook={detail.orderbook}
                      />
                    </div>
                  </div>

                  <div className="grid grid-cols-1 xl:grid-cols-12 gap-3.5">
                    <div className="xl:col-span-6">
                      <AiStrategistPanel
                        thesis={thesis}
                        loading={aiLoading}
                        aiConfig={aiConfig}
                        onSaveAiConfig={handleSaveAiConfig}
                        onRunAnalysis={() => fetchAiThesis(selectedBase, btDir, btThreshold, undefined, true)}
                      />
                    </div>
                    <div className="xl:col-span-6">
                      <EventBacktestCard
                        backtest={backtest}
                        loading={btLoading}
                        direction={btDir}
                        threshold={btThreshold}
                        onDirectionChange={setBtDir}
                        onThresholdChange={setBtThreshold}
                      />
                    </div>
                  </div>
                </>
              )}

              {activeTab === "intelligence" && (
                <div className="grid grid-cols-1 xl:grid-cols-12 gap-3.5">
                  <div className="xl:col-span-6">
                    <AiStrategistPanel
                      thesis={thesis}
                      loading={aiLoading}
                      aiConfig={aiConfig}
                      onSaveAiConfig={handleSaveAiConfig}
                      onRunAnalysis={() => fetchAiThesis(selectedBase, btDir, btThreshold, undefined, true)}
                    />
                  </div>
                  <div className="xl:col-span-6">
                    <EventBacktestCard
                      backtest={backtest}
                      loading={btLoading}
                      direction={btDir}
                      threshold={btThreshold}
                      onDirectionChange={setBtDir}
                      onThresholdChange={setBtThreshold}
                    />
                  </div>
                </div>
              )}

              {(activeTab === "orderflow" || activeTab === "overview") && (
                <div className="grid grid-cols-1 xl:grid-cols-12 gap-3.5">
                  <div className="xl:col-span-7">
                    <CrossVenueMatrix
                      venues={detail.venues}
                      dispersionBps={detail.features.funding_dispersion_bps}
                      avgBasisBps={detail.features.avg_basis_bps}
                      liveMarkPrice={tickerMatchesDetail ? liveMarkPrice : null}
                      liveMarkVenue={tickerMatchesDetail ? liveMarkVenue : null}
                    />
                  </div>
                  <div className="xl:col-span-5">
                    <LiveLiqTape
                      events={liquidations}
                      selectedBase={selectedBase}
                      onSelectBase={handleSelectBase}
                    />
                  </div>
                </div>
              )}
            </>
          ) : !detailError ? (
            <div className="panel p-14 text-center text-sm text-[var(--text-muted)]">
              {detailLoading
                ? `Loading 4-venue microstructure for ${selectedBase}...`
                : "Initializing SqueezeRadar..."}
            </div>
          ) : null}
        </div>
      </main>
    </div>
  );
}
