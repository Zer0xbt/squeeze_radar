import { Moon, RefreshCw, Sun } from "lucide-react";
import type { LiveLiquidationEvent, ScannerRow } from "../types/market";
import { formatUsd } from "../utils/format";

export type WorkspaceTab = "overview" | "intelligence" | "orderflow";
export type ThemeMode = "light" | "dark";

interface TopNavProps {
  scanner: ScannerRow[];
  liquidations: LiveLiquidationEvent[];
  wsConnected: boolean;
  activeTab: WorkspaceTab;
  onTabChange: (tab: WorkspaceTab) => void;
  theme: ThemeMode;
  onToggleTheme: () => void;
  onSelectBase: (base: string) => void;
  onRefresh: () => void;
  refreshing: boolean;
}

export function TopNav({
  scanner,
  liquidations,
  wsConnected,
  activeTab,
  onTabChange,
  theme,
  onToggleTheme,
  onSelectBase,
  onRefresh,
  refreshing,
}: TopNavProps) {
  const totalOi = scanner.reduce((acc, r) => acc + r.oi_total_usd, 0);
  const topShort = [...scanner].sort((a, b) => b.short_squeeze_score - a.short_squeeze_score)[0];
  const topLong = [...scanner].sort((a, b) => b.long_squeeze_score - a.long_squeeze_score)[0];
  const topGainer = [...scanner]
    .filter((r) => r.volume_24h_usd >= 500_000)
    .sort((a, b) => b.price_change_24h_pct - a.price_change_24h_pct)[0];
  const nextGainer = [...scanner]
    .filter((r) => r.volume_24h_usd >= 1_000_000 && r.price_change_24h_pct < 22)
    .sort(
      (a, b) =>
        (b.next_gainer_score ?? b.short_squeeze_score * 0.7) -
        (a.next_gainer_score ?? a.short_squeeze_score * 0.7)
    )[0];
  const tapeTotal = liquidations.reduce((a, b) => a + b.notional_usd, 0);

  return (
    <header
      className="sticky top-0 z-30 h-12 px-4 lg:px-5 flex items-center justify-between gap-4 hairline-b"
      style={{ backgroundColor: "var(--bg-panel)" }}
    >
      <div className="flex items-center gap-6">
        <div className="flex items-center gap-2.5">
          <svg viewBox="0 0 24 24" className="w-5 h-5 shrink-0" fill="none">
            <rect width="24" height="24" rx="5" fill={theme === "light" ? "#0f172a" : "#fafafa"} />
            <path
              d="M13.5 4.5L7 13h4.5l-1 6.5L17 11h-4.5l1-6.5z"
              fill={theme === "light" ? "#10b981" : "#059669"}
            />
          </svg>
          <span className="font-semibold tracking-tight text-sm text-[var(--text-primary)]">
            SqueezeRadar
          </span>
          <span className="hidden sm:inline-flex items-center gap-1.5 text-[11px] text-[var(--text-muted)] pl-2 border-l border-[var(--border-hairline)]">
            <span
              className="h-1.5 w-1.5 rounded-full"
              style={{ backgroundColor: wsConnected ? "var(--bull)" : "#f59e0b" }}
            />
            {wsConnected ? "4 Venues Live" : "Reconnecting"}
          </span>
        </div>

        <nav className="hidden md:flex items-center gap-1 text-xs">
          {(
            [
              ["overview", "Overview"],
              ["intelligence", "AI & Backtest"],
              ["orderflow", "Venues & Tape"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              onClick={() => onTabChange(id)}
              className={`px-2.5 py-1 rounded-md font-medium transition cursor-pointer ${
                activeTab === id
                  ? "bg-[var(--bg-hover)] text-[var(--text-primary)]"
                  : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
              }`}
            >
              {label}
            </button>
          ))}
        </nav>
      </div>

      <div className="flex items-center gap-2 text-xs">
        <div className="hidden xl:flex items-center gap-4 text-[11px] text-[var(--text-muted)] pr-2 border-r border-[var(--border-hairline)] font-mono-num">
          <span>
            OI <strong className="text-[var(--text-primary)] font-semibold">{formatUsd(totalOi)}</strong>
          </span>
          <span>
            Tape ({liquidations.length}){" "}
            <strong className="text-[var(--text-primary)] font-semibold">{formatUsd(tapeTotal)}</strong>
          </span>
        </div>

        {topGainer && (
          <button
            onClick={() => onSelectBase(topGainer.base)}
            className="hidden 2xl:flex items-center gap-1.5 px-2.5 py-1 rounded-md panel-subtle hover:bg-[var(--bg-hover)] transition cursor-pointer text-[11px] font-mono-num"
            title="Top 24h Gainer"
          >
            <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: "var(--bull)" }} />
            <span className="text-[var(--text-muted)] font-sans">Gainer</span>
            <span className="font-semibold" style={{ color: "var(--bull)" }}>
              {topGainer.base} +{topGainer.price_change_24h_pct.toFixed(1)}%
            </span>
          </button>
        )}

        {nextGainer && (
          <button
            onClick={() => onSelectBase(nextGainer.base)}
            className="hidden 2xl:flex items-center gap-1.5 px-2.5 py-1 rounded-md panel-subtle hover:bg-[var(--bg-hover)] transition cursor-pointer text-[11px] font-mono-num"
            title="Top Pre-Breakout Next Gainer Candidate"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
            <span className="text-[var(--text-muted)] font-sans">Next</span>
            <span className="font-semibold text-[var(--text-primary)]">
              {nextGainer.base} {(nextGainer.next_gainer_score ?? nextGainer.short_squeeze_score * 0.7).toFixed(0)}
            </span>
          </button>
        )}

        {topShort && (
          <button
            onClick={() => onSelectBase(topShort.base)}
            className="hidden sm:flex items-center gap-1.5 px-2.5 py-1 rounded-md panel-subtle hover:bg-[var(--bg-hover)] transition cursor-pointer text-[11px] font-mono-num"
          >
            <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: "var(--bull)" }} />
            <span className="text-[var(--text-muted)] font-sans">Top Short</span>
            <span className="font-semibold text-[var(--text-primary)]">
              {topShort.base} {topShort.short_squeeze_score.toFixed(0)}
            </span>
          </button>
        )}

        {topLong && (
          <button
            onClick={() => onSelectBase(topLong.base)}
            className="hidden sm:flex items-center gap-1.5 px-2.5 py-1 rounded-md panel-subtle hover:bg-[var(--bg-hover)] transition cursor-pointer text-[11px] font-mono-num"
          >
            <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: "var(--bear)" }} />
            <span className="text-[var(--text-muted)] font-sans">Top Flush</span>
            <span className="font-semibold text-[var(--text-primary)]">
              {topLong.base} {topLong.long_squeeze_score.toFixed(0)}
            </span>
          </button>
        )}

        <button
          onClick={onRefresh}
          disabled={refreshing}
          className="p-1.5 rounded-md panel-subtle hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] transition cursor-pointer disabled:opacity-50"
          title="Refresh scanner & active asset"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? "animate-spin" : ""}`} />
        </button>

        <button
          onClick={onToggleTheme}
          className="flex items-center gap-1.5 px-2.5 py-1 rounded-md panel-subtle hover:bg-[var(--bg-hover)] text-[var(--text-primary)] transition cursor-pointer text-[11px] font-medium"
          title={`Switch to ${theme === "light" ? "dark" : "light"} mode`}
        >
          {theme === "light" ? <Moon className="w-3.5 h-3.5" /> : <Sun className="w-3.5 h-3.5" />}
          <span className="hidden sm:inline">{theme === "light" ? "Dark" : "Light"}</span>
        </button>
      </div>
    </header>
  );
}
