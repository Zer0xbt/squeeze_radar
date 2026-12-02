import type { LiquidationCluster, OrderbookWallSummary } from "../types/market";
import { formatPct, formatPrice, formatUsd } from "../utils/format";

interface LiquidationHeatmapPanelProps {
  currentPrice: number;
  interval: string;
  clusters: LiquidationCluster[];
  orderbook: OrderbookWallSummary;
}

export function LiquidationHeatmapPanel({
  currentPrice,
  interval,
  clusters,
  orderbook,
}: LiquidationHeatmapPanelProps) {
  const shortClusters = [...clusters]
    .filter((c) => c.side === "short_liq")
    .sort((a, b) => b.price - a.price)
    .slice(-11);

  const longClusters = [...clusters]
    .filter((c) => c.side === "long_liq")
    .sort((a, b) => b.price - a.price)
    .slice(0, 11);

  const totalShortPool = clusters
    .filter((c) => c.side === "short_liq")
    .reduce((a, b) => a + b.estimated_usd, 0);
  const totalLongPool = clusters
    .filter((c) => c.side === "long_liq")
    .reduce((a, b) => a + b.estimated_usd, 0);

  return (
    <div className="panel p-4 flex flex-col justify-between gap-3 h-[538px]">
      <div className="flex items-center justify-between hairline-b pb-2.5">
        <div>
          <h3 className="text-xs font-semibold text-[var(--text-primary)]">Liquidation Ladder</h3>
          <p className="text-[11px] text-[var(--text-muted)]">{interval} clusters · decay adjusted</p>
        </div>
        <div className="text-right font-mono-num text-[10px]">
          <div style={{ color: "var(--bull)" }}>S {formatUsd(totalShortPool)}</div>
          <div style={{ color: "var(--bear)" }}>L {formatUsd(totalLongPool)}</div>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto pr-1 flex flex-col justify-center gap-1">
        <div className="space-y-1">
          {shortClusters.map((c, idx) => (
            <div key={`s-${idx}`} className="flex items-center gap-2 text-[11px] font-mono-num">
              <span className="w-[70px] text-[var(--text-secondary)] shrink-0">{formatPrice(c.price)}</span>
              <div className="flex-1 h-4 bg-[var(--bg-subtle)] rounded overflow-hidden relative flex items-center">
                <div
                  className="h-full transition-all"
                  style={{
                    width: `${Math.max(8, c.intensity * 100)}%`,
                    backgroundColor: "var(--bull)",
                    opacity: 0.16 + c.swept_decay * 0.24,
                  }}
                />
                <span className="absolute right-1.5 text-[10px] text-[var(--text-primary)]">
                  {formatUsd(c.estimated_usd)} · {c.dominant_leverage.split(" ")[0]}
                </span>
              </div>
              <span className="w-11 text-right shrink-0" style={{ color: "var(--bull)" }}>
                {formatPct(c.distance_pct, 1)}
              </span>
            </div>
          ))}
        </div>

        <div className="my-1.5 py-1.5 px-2.5 rounded-md panel-subtle flex items-center justify-between text-[11px] font-mono-num">
          <span className="text-[var(--text-muted)] text-[10px]">SPOT</span>
          <span className="font-semibold text-[var(--text-primary)]">{formatPrice(currentPrice)}</span>
          <span className="text-[10px] text-[var(--text-muted)]">
            Vac {orderbook.ask_vacuum_ratio.toFixed(2)}x
          </span>
        </div>

        <div className="space-y-1">
          {longClusters.map((c, idx) => (
            <div key={`l-${idx}`} className="flex items-center gap-2 text-[11px] font-mono-num">
              <span className="w-[70px] text-[var(--text-secondary)] shrink-0">{formatPrice(c.price)}</span>
              <div className="flex-1 h-4 bg-[var(--bg-subtle)] rounded overflow-hidden relative flex items-center">
                <div
                  className="h-full transition-all"
                  style={{
                    width: `${Math.max(8, c.intensity * 100)}%`,
                    backgroundColor: "var(--bear)",
                    opacity: 0.16 + c.swept_decay * 0.24,
                  }}
                />
                <span className="absolute right-1.5 text-[10px] text-[var(--text-primary)]">
                  {formatUsd(c.estimated_usd)} · {c.dominant_leverage.split(" ")[0]}
                </span>
              </div>
              <span className="w-11 text-right shrink-0" style={{ color: "var(--bear)" }}>
                {formatPct(c.distance_pct, 1)}
              </span>
            </div>
          ))}
        </div>
      </div>

      <div className="pt-2.5 hairline-t grid grid-cols-2 gap-3 text-[10px] font-mono-num">
        <div>
          <div className="text-[var(--text-muted)]">±1% Book Depth</div>
          <div className="mt-0.5 flex justify-between font-medium">
            <span style={{ color: "var(--bull)" }}>B {formatUsd(orderbook.bid_depth_1pct_usd)}</span>
            <span style={{ color: "var(--bear)" }}>A {formatUsd(orderbook.ask_depth_1pct_usd)}</span>
          </div>
        </div>
        <div className="border-l border-[var(--border-hairline)] pl-3">
          <div className="text-[var(--text-muted)]">Nearest Walls</div>
          <div className="mt-0.5 flex justify-between font-medium">
            <span style={{ color: "var(--bear)" }}>
              A {orderbook.nearest_ask_wall_price ? formatPrice(orderbook.nearest_ask_wall_price) : "—"}
            </span>
            <span style={{ color: "var(--bull)" }}>
              B {orderbook.nearest_bid_wall_price ? formatPrice(orderbook.nearest_bid_wall_price) : "—"}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}
