import type { VenueSnapshot } from "../types/market";
import { formatPrice, formatUsd } from "../utils/format";

interface CrossVenueMatrixProps {
  venues: VenueSnapshot[];
  dispersionBps: number;
  avgBasisBps: number;
  liveMarkPrice?: number | null;
  liveMarkVenue?: VenueSnapshot["venue"] | null;
}

const VENUE_LABELS: Record<VenueSnapshot["venue"], { name: string; tag: string }> = {
  binance: { name: "Binance Futures", tag: "CEX" },
  bybit: { name: "Bybit Linear", tag: "CEX" },
  okx: { name: "OKX Swap", tag: "CEX" },
  hyperliquid: { name: "Hyperliquid", tag: "DEX" },
};

export function CrossVenueMatrix({
  venues,
  dispersionBps,
  avgBasisBps,
  liveMarkPrice = null,
  liveMarkVenue = null,
}: CrossVenueMatrixProps) {
  const totalOi = venues.reduce((a, b) => a + b.open_interest_usd, 0) || 1;

  return (
    <div className="panel p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
        <div>
          <h3 className="text-xs font-semibold text-[var(--text-primary)]">
            Cross-Venue Microstructure
          </h3>
          <p className="text-[11px] text-[var(--text-muted)]">
            8h-normalized funding · Mark vs Index basis
          </p>
        </div>
        <div className="flex items-center gap-3 text-[11px] font-mono-num text-[var(--text-muted)]">
          <span>
            Spread <strong className="text-[var(--text-primary)] font-medium">{dispersionBps.toFixed(2)} bps</strong>
          </span>
          <span>
            Basis{" "}
            <strong className="text-[var(--text-primary)] font-medium">
              {avgBasisBps >= 0 ? "+" : ""}
              {avgBasisBps.toFixed(2)} bps
            </strong>
          </span>
        </div>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full text-left text-[11px] font-mono-num">
          <thead>
            <tr className="text-[var(--text-muted)] hairline-b">
              <th className="py-2 font-medium">Venue</th>
              <th className="py-2 font-medium text-right">Mark</th>
              <th className="py-2 font-medium text-right">8h Funding</th>
              <th className="py-2 font-medium text-right">OI (Share)</th>
              <th className="py-2 font-medium text-right">24h Vol</th>
              <th className="py-2 font-medium text-right">Basis</th>
            </tr>
          </thead>
          <tbody className="hairline-divide">
            {venues.map((v) => {
              const meta = VENUE_LABELS[v.venue];
              const share = (v.open_interest_usd / totalOi) * 100;
              return (
                <tr key={v.venue} className="hover:bg-[var(--bg-subtle)]">
                  <td className="py-2.5 pr-2">
                    <div className="flex items-center gap-2">
                      <span className="font-sans font-medium text-[var(--text-primary)]">
                        {meta.name}
                      </span>
                      <span className="text-[9px] px-1.5 py-0.5 rounded panel-subtle text-[var(--text-muted)]">
                        {meta.tag}
                      </span>
                    </div>
                  </td>
                  <td className="py-2.5 text-right text-[var(--text-primary)]">
                    {formatPrice(liveMarkVenue === v.venue && liveMarkPrice ? liveMarkPrice : v.mark_price)}
                  </td>
                  <td
                    className="py-2.5 text-right font-semibold"
                    style={{
                      color:
                        v.funding_rate_8h_pct === null
                          ? "var(--text-muted)"
                          : v.funding_rate_8h_pct < 0
                            ? "var(--bull)"
                            : v.funding_rate_8h_pct > 0.015
                              ? "var(--bear)"
                              : "var(--text-secondary)",
                    }}
                  >
                    {v.funding_rate_8h_pct === null
                      ? "—"
                      : `${v.funding_rate_8h_pct >= 0 ? "+" : ""}${v.funding_rate_8h_pct.toFixed(4)}%`}
                  </td>
                  <td className="py-2.5 text-right text-[var(--text-primary)]">
                    {formatUsd(v.open_interest_usd)}{" "}
                    <span className="text-[var(--text-muted)]">({share.toFixed(0)}%)</span>
                  </td>
                  <td className="py-2.5 text-right text-[var(--text-secondary)]">
                    {formatUsd(v.volume_24h_usd)}
                  </td>
                  <td className="py-2.5 text-right text-[var(--text-secondary)]">
                    {v.basis_bps >= 0 ? "+" : ""}
                    {v.basis_bps.toFixed(2)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
