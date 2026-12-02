import type { AssetDetailResponse, SqueezeScoreBreakdown } from "../types/market";
import { formatPct, formatPrice, formatUsd, regimeBadge } from "../utils/format";

interface ScoreBreakdownCardProps {
  detail: AssetDetailResponse;
  livePrice?: number | null;
}

const FACTORS: Array<{ key: keyof SqueezeScoreBreakdown; label: string; max: number }> = [
  { key: "funding_crowding", label: "Funding", max: 26 },
  { key: "oi_buildup_pressure", label: "OI Buildup", max: 22 },
  { key: "taker_cvd_absorption", label: "Taker / CVD", max: 18 },
  { key: "cluster_proximity_fuel", label: "Cluster Fuel", max: 16 },
  { key: "orderbook_vacuum", label: "Book Vacuum", max: 10 },
  { key: "cross_venue_divergence", label: "Venue Spread", max: 8 },
];

export function ScoreBreakdownCard({ detail, livePrice = null }: ScoreBreakdownCardProps) {
  const f = detail.features;
  const displayPrice = livePrice ?? f.price;
  const badge = regimeBadge(f.regime);
  const isShortDom = detail.short_squeeze_score >= detail.long_squeeze_score;
  const activeBreakdown = isShortDom ? detail.breakdown_short : detail.breakdown_long;

  return (
    <div className="panel">
      {/* Top KPI Strip (no nested boxes — clean architectural horizontal division) */}
      <div className="px-5 py-4 flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-lg font-semibold text-[var(--text-primary)] tracking-tight">
              {detail.base}/USDT Perpetual
            </h1>
            <span
              className="text-[11px] font-medium px-2 py-0.5 rounded"
              style={{
                backgroundColor:
                  badge.tone === "bull"
                    ? "var(--bull-soft)"
                    : badge.tone === "bear"
                      ? "var(--bear-soft)"
                      : "var(--bg-subtle)",
                color:
                  badge.tone === "bull"
                    ? "var(--bull)"
                    : badge.tone === "bear"
                      ? "var(--bear)"
                      : "var(--text-secondary)",
              }}
            >
              {badge.label}
            </span>
          </div>

          <div className="mt-1.5 flex flex-wrap items-baseline gap-4 font-mono-num text-xs">
            <span className="text-2xl font-semibold text-[var(--text-primary)] tracking-tight">
              {formatPrice(displayPrice)}
            </span>
            <span
              className="font-medium"
              style={{ color: f.price_change_24h_pct >= 0 ? "var(--bull)" : "var(--bear)" }}
            >
              {formatPct(f.price_change_24h_pct)} 24h
            </span>
            <span className="text-[var(--text-muted)]">
              OI <strong className="text-[var(--text-primary)] font-medium">{formatUsd(f.oi_total_usd)}</strong>{" "}
              ({formatPct(f.oi_change_4h_pct)} 4h)
            </span>
            <span className="text-[var(--text-muted)]">
              8h Fund{" "}
              <strong
                className="font-medium"
                style={{ color: f.weighted_funding_8h_pct < 0 ? "var(--bull)" : "var(--text-primary)" }}
              >
                {f.weighted_funding_8h_pct >= 0 ? "+" : ""}
                {f.weighted_funding_8h_pct.toFixed(4)}%
              </strong>{" "}
              (Z {f.funding_zscore.toFixed(2)})
            </span>
          </div>
        </div>

        <div className="flex items-center divide-x divide-[var(--border-hairline)]">
          <div className="pr-5">
            <div className="text-[11px] text-[var(--text-muted)]">Short Squeeze Score</div>
            <div className="text-2xl font-semibold font-mono-num mt-0.5" style={{ color: "var(--bull)" }}>
              {detail.short_squeeze_score.toFixed(1)}
              <span className="text-xs font-normal text-[var(--text-muted)]"> / 100</span>
            </div>
          </div>
          <div className="pl-5">
            <div className="text-[11px] text-[var(--text-muted)]">Long Flush Score</div>
            <div className="text-2xl font-semibold font-mono-num mt-0.5" style={{ color: "var(--bear)" }}>
              {detail.long_squeeze_score.toFixed(1)}
              <span className="text-xs font-normal text-[var(--text-muted)]"> / 100</span>
            </div>
          </div>
        </div>
      </div>

      {/* Flat Factor Attribution Strip */}
      <div className="px-5 py-3 hairline-t bg-[var(--bg-subtle)] rounded-b-[7px]">
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--text-muted)] mb-2">
          <span className="font-medium text-[var(--text-secondary)]">
            {isShortDom ? "Short Squeeze" : "Long Flush"} Factor Attribution
          </span>
          <span className="font-mono-num">
            Taker B/S {f.taker_buy_sell_ratio_1h.toFixed(2)}x · Whale L/S {f.top_trader_ls_ratio.toFixed(2)} vs Retail{" "}
            {f.global_ls_ratio.toFixed(2)}
          </span>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-4">
          {FACTORS.map((fac) => {
            const val = activeBreakdown[fac.key];
            const pct = Math.min(100, (val / fac.max) * 100);
            return (
              <div key={fac.key}>
                <div className="flex justify-between text-[11px]">
                  <span className="text-[var(--text-muted)]">{fac.label}</span>
                  <span className="font-mono-num font-medium text-[var(--text-primary)]">
                    {val.toFixed(1)}/{fac.max}
                  </span>
                </div>
                <div className="mt-1.5 h-1 bg-[var(--border-hairline)] rounded-full overflow-hidden">
                  <div
                    className="h-full rounded-full"
                    style={{
                      width: `${pct}%`,
                      backgroundColor: isShortDom ? "var(--bull)" : "var(--bear)",
                    }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
