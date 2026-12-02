import { useMemo, useState } from "react";
import { ArrowRight, Search } from "lucide-react";
import type { ScannerRow } from "../types/market";
import { formatPct, formatPrice, formatUsd, regimeBadge } from "../utils/format";

interface SqueezeScannerProps {
  rows: ScannerRow[];
  selectedBase: string;
  onSelect: (base: string) => void;
  liveSelectedPrice?: number | null;
}

type SortMode = "TOP" | "GAIN" | "NEXT" | "VOL" | "SHORT" | "LONG" | "OI";

const PINNED_BASES = ["BTC", "ETH"] as const;
const DEFAULT_VISIBLE_LIMIT = 80;

function getNextGainerScore(row: ScannerRow): number {
  if (typeof row.next_gainer_score === "number") return row.next_gainer_score;
  return row.short_squeeze_score * 0.7;
}

export function SqueezeScanner({
  rows,
  selectedBase,
  onSelect,
  liveSelectedPrice = null,
}: SqueezeScannerProps) {
  const [query, setQuery] = useState("");
  const [sortMode, setSortMode] = useState<SortMode>("TOP");
  const [showAll, setShowAll] = useState(false);

  const cleanQuery = query
    .trim()
    .toUpperCase()
    .replace(/(\/USDT|-USDT-SWAP|-USDT|USDT|PERP|\/)/g, "");

  const { pinnedRows, rankedRows, totalNonPinned } = useMemo(() => {
    const sortFn = (a: ScannerRow, b: ScannerRow) => {
      if (sortMode === "GAIN") return b.price_change_24h_pct - a.price_change_24h_pct;
      if (sortMode === "NEXT") {
        return getNextGainerScore(b) - getNextGainerScore(a) || b.volume_24h_usd - a.volume_24h_usd;
      }
      if (sortMode === "VOL") return b.volume_24h_usd - a.volume_24h_usd;
      if (sortMode === "SHORT") return b.short_squeeze_score - a.short_squeeze_score;
      if (sortMode === "LONG") return b.long_squeeze_score - a.long_squeeze_score;
      if (sortMode === "OI") {
        return (
          Math.abs(b.oi_change_4h_pct) - Math.abs(a.oi_change_4h_pct) ||
          b.oi_total_usd - a.oi_total_usd
        );
      }
      return (
        Math.max(b.short_squeeze_score, b.long_squeeze_score) -
        Math.max(a.short_squeeze_score, a.long_squeeze_score)
      );
    };

    if (cleanQuery) {
      const matched = [...rows].filter((r) => r.base.includes(cleanQuery)).sort(sortFn);
      return { pinnedRows: [] as ScannerRow[], rankedRows: matched, totalNonPinned: matched.length };
    }

    if (sortMode === "GAIN") {
      const liquidGainers = rows
        .filter((r) => r.volume_24h_usd >= 500_000)
        .sort(sortFn);
      const sliced = showAll ? liquidGainers : liquidGainers.slice(0, DEFAULT_VISIBLE_LIMIT);
      return { pinnedRows: [] as ScannerRow[], rankedRows: sliced, totalNonPinned: liquidGainers.length };
    }

    if (sortMode === "NEXT") {
      // Pre-breakout watchlist: exclude thinly traded illiquid pairs and already-exhausted >22% runners
      const candidates = rows
        .filter((r) => r.volume_24h_usd >= 1_000_000 && r.price_change_24h_pct < 22)
        .sort(sortFn);
      const sliced = showAll ? candidates : candidates.slice(0, DEFAULT_VISIBLE_LIMIT);
      return { pinnedRows: [] as ScannerRow[], rankedRows: sliced, totalNonPinned: candidates.length };
    }

    const pinned: ScannerRow[] = [];
    for (const p of PINNED_BASES) {
      const match = rows.find((r) => r.base === p);
      if (match) pinned.push(match);
    }

    const rest = [...rows].filter((r) => r.base !== "BTC" && r.base !== "ETH").sort(sortFn);
    const sliced = showAll ? rest : rest.slice(0, DEFAULT_VISIBLE_LIMIT);
    return { pinnedRows: pinned, rankedRows: sliced, totalNonPinned: rest.length };
  }, [rows, cleanQuery, sortMode, showAll]);

  const exactMatchExists = rows.some((r) => r.base === cleanQuery);

  const renderRow = (row: ScannerRow, isPinned = false) => {
    const active = row.base === selectedBase;
    const badge = regimeBadge(row.regime);
    const isShort = row.short_squeeze_score >= row.long_squeeze_score;
    const domScore = Math.max(row.short_squeeze_score, row.long_squeeze_score);

    const subtitle =
      sortMode === "GAIN" || sortMode === "NEXT"
        ? `Vol ${formatUsd(row.volume_24h_usd)} · Fnd ${row.weighted_funding_8h_pct >= 0 ? "+" : ""}${row.weighted_funding_8h_pct.toFixed(3)}%`
        : row.is_deep_scored && sortMode !== "VOL"
          ? `OI ${formatUsd(row.oi_total_usd)} (${formatPct(row.oi_change_4h_pct, 1)})`
          : `Vol ${formatUsd(row.volume_24h_usd)}`;

    const rightBadge =
      sortMode === "GAIN" ? (
        <span
          className="font-semibold"
          style={{ color: row.price_change_24h_pct >= 0 ? "var(--bull)" : "var(--bear)" }}
        >
          {formatPct(row.price_change_24h_pct, 1)}
        </span>
      ) : sortMode === "NEXT" ? (
        <span className="font-semibold flex items-center gap-1.5">
          <span style={{ color: row.price_change_24h_pct >= 0 ? "var(--bull)" : "var(--text-muted)" }}>
            {formatPct(row.price_change_24h_pct, 1)}
          </span>
          <span style={{ color: "var(--bull)" }}>NX {getNextGainerScore(row).toFixed(0)}</span>
        </span>
      ) : (
        <span className="font-semibold flex items-center gap-1.5">
          <span
            className="text-[9px] font-normal"
            style={{ color: row.price_change_24h_pct >= 0 ? "var(--bull)" : "var(--bear)" }}
          >
            {formatPct(row.price_change_24h_pct, 1)}
          </span>
          <span style={{ color: isShort ? "var(--bull)" : "var(--bear)" }}>
            {isShort ? "SQ" : "FL"} {domScore.toFixed(0)}
          </span>
        </span>
      );

    return (
      <button
        key={row.base}
        onClick={() => onSelect(row.base)}
        className={`w-full text-left px-3 py-2.5 transition cursor-pointer ${
          active ? "bg-[var(--bg-hover)]" : "hover:bg-[var(--bg-subtle)]"
        }`}
        style={{
          borderLeft: active ? "2px solid var(--text-primary)" : "2px solid transparent",
        }}
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 min-w-0">
            <span className="font-semibold text-xs text-[var(--text-primary)]">{row.base}</span>
            {isPinned && (
              <span className="text-[9px] px-1 py-0 rounded panel-subtle text-[var(--text-muted)] font-mono-num">
                PIN
              </span>
            )}
            <span className="text-[10px] text-[var(--text-muted)] truncate">{badge.label}</span>
          </div>
          <span className="font-mono-num text-[11px] font-medium text-[var(--text-primary)] shrink-0">
            {formatPrice(active && liveSelectedPrice ? liveSelectedPrice : row.price)}
          </span>
        </div>

        <div className="mt-1 flex items-center justify-between text-[10px] font-mono-num">
          <span className="text-[var(--text-muted)] truncate">{subtitle}</span>
          {rightBadge}
        </div>
      </button>
    );
  };

  return (
    <aside className="panel flex flex-col overflow-hidden h-full">
      <div className="p-3 hairline-b space-y-2.5">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold text-[var(--text-primary)]">
            Markets <span className="text-[var(--text-muted)] font-mono-num ml-1">{rows.length}</span>
          </h2>
          <span className="text-[10px] text-[var(--text-muted)]">Binance USDT-M</span>
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (cleanQuery) onSelect(cleanQuery);
          }}
          className="relative"
        >
          <Search className="w-3.5 h-3.5 text-[var(--text-muted)] absolute left-2.5 top-2" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter all perps..."
            className="w-full panel-subtle rounded-md pl-8 pr-3 py-1.5 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus:border-[var(--border-strong)]"
          />
        </form>

        {cleanQuery && !exactMatchExists && (
          <button
            onClick={() => onSelect(cleanQuery)}
            className="w-full flex items-center justify-between px-2.5 py-1.5 rounded-md panel-subtle hover:bg-[var(--bg-hover)] text-xs text-[var(--text-primary)] transition cursor-pointer"
          >
            <span>Inspect {cleanQuery}USDT</span>
            <ArrowRight className="w-3.5 h-3.5" />
          </button>
        )}

        <div className="space-y-1">
          <div className="grid grid-cols-3 gap-0.5 p-0.5 rounded-md panel-subtle text-[10px]">
            {(
              [
                ["TOP", "Top"],
                ["GAIN", "Top Gainers"],
                ["NEXT", "Next Gainers"],
              ] as const
            ).map(([mode, label]) => (
              <button
                key={mode}
                onClick={() => setSortMode(mode)}
                className={`py-1 rounded font-medium transition cursor-pointer ${
                  sortMode === mode
                    ? "bg-[var(--bg-panel)] text-[var(--text-primary)] shadow-xs"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="grid grid-cols-4 gap-0.5 p-0.5 rounded-md panel-subtle text-[10px]">
            {(
              [
                ["VOL", "Vol"],
                ["SHORT", "Short"],
                ["LONG", "Flush"],
                ["OI", "OI Δ"],
              ] as const
            ).map(([mode, label]) => (
              <button
                key={mode}
                onClick={() => setSortMode(mode)}
                className={`py-0.5 rounded font-medium transition cursor-pointer ${
                  sortMode === mode
                    ? "bg-[var(--bg-panel)] text-[var(--text-primary)] shadow-xs"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto">
        {pinnedRows.length === 0 && rankedRows.length === 0 ? (
          <div className="p-6 text-center text-xs text-[var(--text-muted)]">
            {rows.length === 0
              ? "Discovering all Binance USDT-M perpetuals..."
              : `Press Enter to load ${cleanQuery}USDT`}
          </div>
        ) : (
          <>
            {pinnedRows.length > 0 && (
              <div className="hairline-divide">
                {pinnedRows.map((row) => renderRow(row, true))}
              </div>
            )}

            {pinnedRows.length > 0 && rankedRows.length > 0 && (
              <div className="px-3 py-1 bg-[var(--bg-subtle)] hairline-t hairline-b text-[9px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
                All Markets ({totalNonPinned})
              </div>
            )}

            <div className="hairline-divide">
              {rankedRows.map((row) => renderRow(row, false))}
            </div>

            {!cleanQuery && totalNonPinned > DEFAULT_VISIBLE_LIMIT && (
              <div className="p-2.5 hairline-t">
                <button
                  onClick={() => setShowAll((s) => !s)}
                  className="w-full py-1.5 rounded-md panel-subtle hover:bg-[var(--bg-hover)] text-[11px] font-medium text-[var(--text-secondary)] transition cursor-pointer"
                >
                  {showAll
                    ? `Show top ${DEFAULT_VISIBLE_LIMIT} markets`
                    : `Show all ${totalNonPinned} markets`}
                </button>
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}
