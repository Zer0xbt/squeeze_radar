import type { EventBacktestResult } from "../types/market";
import { formatPct, formatPrice } from "../utils/format";

interface EventBacktestCardProps {
  backtest: EventBacktestResult | null;
  loading: boolean;
  direction: "SHORT_SQUEEZE" | "LONG_SQUEEZE";
  threshold: number;
  onDirectionChange: (d: "SHORT_SQUEEZE" | "LONG_SQUEEZE") => void;
  onThresholdChange: (t: number) => void;
}

export function EventBacktestCard({
  backtest,
  loading,
  direction,
  threshold,
  onDirectionChange,
  onThresholdChange,
}: EventBacktestCardProps) {
  const pfDisplay =
    backtest && backtest.profit_factor >= 9.99 && backtest.total_signals >= 3
      ? "∞"
      : backtest
        ? backtest.profit_factor.toFixed(2)
        : "0.00";

  return (
    <div className="panel p-5 flex flex-col gap-4 h-full">
      <div className="flex flex-wrap items-center justify-between gap-2 hairline-b pb-3">
        <div>
          <h3 className="text-xs font-semibold text-[var(--text-primary)]">
            Causal 20-Day Event Study
          </h3>
          <p className="text-[11px] text-[var(--text-muted)]">
            3-Factor Causal Proxy (OI + Funding + CVD · net of 10 bps fee)
          </p>
        </div>

        <div className="flex items-center gap-3 text-[11px]">
          <div className="flex p-0.5 rounded-md panel-subtle">
            {(["SHORT_SQUEEZE", "LONG_SQUEEZE"] as const).map((d) => (
              <button
                key={d}
                onClick={() => onDirectionChange(d)}
                className={`px-2 py-0.5 rounded text-[10px] font-medium cursor-pointer transition ${
                  direction === d
                    ? "bg-[var(--bg-panel)] text-[var(--text-primary)] shadow-xs"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                }`}
              >
                {d === "SHORT_SQUEEZE" ? "Short Sq" : "Long Flush"}
              </button>
            ))}
          </div>

          <label className="flex items-center gap-1.5 text-[10px] text-[var(--text-muted)] font-mono-num">
            <span>Thr ≥ {threshold}</span>
            <input
              type="range"
              min={30}
              max={65}
              step={5}
              value={threshold}
              onChange={(e) => onThresholdChange(Number(e.target.value))}
              className="w-16 accent-[var(--text-primary)] cursor-pointer"
            />
          </label>
        </div>
      </div>

      {loading || !backtest ? (
        <div className="py-12 text-center text-xs text-[var(--text-muted)]">
          Running causal historical event study...
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-5 divide-y sm:divide-y-0 sm:divide-x divide-[var(--border-hairline)] font-mono-num">
            <div className="py-1 sm:pr-3">
              <div className="text-[10px] text-[var(--text-muted)]">Signals</div>
              <div className="text-base font-semibold text-[var(--text-primary)] mt-0.5">
                {backtest.total_signals}
              </div>
            </div>
            <div className="py-1 sm:px-3">
              <div className="text-[10px] text-[var(--text-muted)]">12h Win Rate</div>
              <div className="text-base font-semibold text-[var(--text-primary)] mt-0.5">
                {backtest.hit_rate_12h_pct}%
              </div>
            </div>
            <div className="py-1 sm:px-3">
              <div className="text-[10px] text-[var(--text-muted)]">Edge vs Base</div>
              <div
                className="text-base font-semibold mt-0.5"
                style={{
                  color: backtest.edge_over_baseline_pct >= 0 ? "var(--bull)" : "var(--bear)",
                }}
              >
                {formatPct(backtest.edge_over_baseline_pct, 1)}
              </div>
            </div>
            <div className="py-1 sm:px-3">
              <div className="text-[10px] text-[var(--text-muted)]">MFE / MAE</div>
              <div className="text-xs font-semibold mt-1">
                <span style={{ color: "var(--bull)" }}>+{backtest.avg_mfe_12h_pct}%</span>
                <span className="text-[var(--text-muted)]"> / </span>
                <span style={{ color: "var(--bear)" }}>{backtest.avg_mae_12h_pct}%</span>
              </div>
            </div>
            <div className="py-1 sm:pl-3">
              <div className="text-[10px] text-[var(--text-muted)]">Profit Factor</div>
              <div className="text-base font-semibold text-[var(--text-primary)] mt-0.5">
                {pfDisplay}
              </div>
            </div>
          </div>

          {backtest.samples.length > 0 ? (
            <div className="max-h-52 overflow-y-auto border border-[var(--border-hairline)] rounded-md">
              <table className="w-full text-left text-[11px] font-mono-num">
                <thead className="bg-[var(--bg-subtle)] text-[var(--text-muted)] sticky top-0 hairline-b">
                  <tr>
                    <th className="px-3 py-2 font-medium">Time</th>
                    <th className="px-2 py-2 font-medium text-right">Score</th>
                    <th className="px-2 py-2 font-medium text-right">Entry</th>
                    <th className="px-2 py-2 font-medium text-right">4h</th>
                    <th className="px-2 py-2 font-medium text-right">12h</th>
                    <th className="px-3 py-2 font-medium text-right">MFE</th>
                  </tr>
                </thead>
                <tbody className="hairline-divide">
                  {backtest.samples.slice(0, 10).map((s, idx) => (
                    <tr key={idx} className="hover:bg-[var(--bg-subtle)]">
                      <td className="px-3 py-1.5 text-[var(--text-secondary)]">
                        {new Date(s.timestamp * 1000).toLocaleString([], {
                          month: "short",
                          day: "2-digit",
                          hour: "2-digit",
                          minute: "2-digit",
                        })}
                      </td>
                      <td className="px-2 py-1.5 text-right text-[var(--text-primary)]">
                        {s.squeeze_score.toFixed(0)}
                      </td>
                      <td className="px-2 py-1.5 text-right text-[var(--text-secondary)]">
                        {formatPrice(s.entry_price)}
                      </td>
                      <td
                        className="px-2 py-1.5 text-right"
                        style={{ color: s.return_4h_pct >= 0 ? "var(--bull)" : "var(--bear)" }}
                      >
                        {formatPct(s.return_4h_pct)}
                      </td>
                      <td
                        className="px-2 py-1.5 text-right font-semibold"
                        style={{ color: s.return_12h_pct >= 0 ? "var(--bull)" : "var(--bear)" }}
                      >
                        {formatPct(s.return_12h_pct)}
                      </td>
                      <td className="px-3 py-1.5 text-right text-[var(--text-secondary)]">
                        +{s.max_favorable_12h_pct.toFixed(2)}%
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="panel-subtle rounded-md p-6 text-center text-xs text-[var(--text-muted)]">
              No triggers crossed threshold {threshold} in the last 20 days — lower slider to inspect samples.
            </div>
          )}
        </>
      )}
    </div>
  );
}
