import type { DerivativesRegime } from "../types/market";

export function formatPrice(px: number | null | undefined): string {
  if (px === null || px === undefined || Number.isNaN(px)) return "—";
  if (px === 0) return "$0.00";
  if (px < 0.0001) return `$${px.toFixed(8)}`;
  if (px < 0.1) return `$${px.toFixed(5)}`;
  if (px < 10) return `$${px.toFixed(4)}`;
  if (px < 1000) return `$${px.toFixed(2)}`;
  return `$${px.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function formatUsd(usd: number | null | undefined): string {
  if (usd === null || usd === undefined || Number.isNaN(usd)) return "—";
  const abs = Math.abs(usd);
  const sign = usd < 0 ? "-" : "";
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
  if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
  return `${sign}$${abs.toFixed(0)}`;
}

export function formatPct(val: number | null | undefined, digits = 2): string {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  return `${val > 0 ? "+" : ""}${val.toFixed(digits)}%`;
}

export function regimeBadge(regime: DerivativesRegime): { label: string; tone: "bull" | "bear" | "neutral" } {
  switch (regime) {
    case "TRAPPED_SHORTS":
      return { label: "Trapped Shorts", tone: "bull" };
    case "SHORT_COVER_RALLY":
      return { label: "Short Covering", tone: "bull" };
    case "CROWDED_LONGS":
      return { label: "Crowded Longs", tone: "bear" };
    case "LONG_FLUSH":
      return { label: "Long Flush", tone: "bear" };
    case "ORGANIC_UPTREND":
      return { label: "Organic Up", tone: "bull" };
    case "ORGANIC_DOWNTREND":
      return { label: "Organic Down", tone: "bear" };
    default:
      return { label: "Balanced", tone: "neutral" };
  }
}
