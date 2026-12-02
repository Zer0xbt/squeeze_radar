import { useEffect, useRef, useState } from "react";
import type { ChartInterval } from "../components/PriceClusterChart";
import type { CandleBar, VenueSnapshot } from "../types/market";

interface UseLiveAssetTickerResult {
  liveCandle: CandleBar | null;
  livePrice: number | null;
  liveMarkPrice: number | null;
  liveMarkVenue: VenueSnapshot["venue"] | null;
  tickerConnected: boolean;
}

export function useLiveAssetTicker(
  base: string,
  interval: ChartInterval
): UseLiveAssetTickerResult {
  const [liveCandle, setLiveCandle] = useState<CandleBar | null>(null);
  const [livePrice, setLivePrice] = useState<number | null>(null);
  const [liveMarkPrice, setLiveMarkPrice] = useState<number | null>(null);
  const [liveMarkVenue, setLiveMarkVenue] = useState<VenueSnapshot["venue"] | null>(null);
  const [tickerConnected, setTickerConnected] = useState(false);
  const prevBaseRef = useRef(base);

  useEffect(() => {
    const cleanBase = base.trim().toUpperCase();
    if (!cleanBase) return;

    if (prevBaseRef.current !== cleanBase) {
      prevBaseRef.current = cleanBase;
      setLivePrice(null);
      setLiveMarkPrice(null);
      setLiveMarkVenue(null);
    }
    setLiveCandle(null);
    setTickerConnected(false);

    let ws: WebSocket | null = null;
    let retryTimer: number | null = null;
    let disposed = false;

    const connect = () => {
      if (disposed) return;
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      const wsUrl = `${proto}//${window.location.host}/api/ws/ticker/${encodeURIComponent(cleanBase)}?interval=${interval}`;
      ws = new WebSocket(wsUrl);

      ws.onopen = () => {
        if (!disposed) setTickerConnected(true);
      };

      ws.onmessage = (event) => {
        if (disposed) return;
        try {
          const msg = JSON.parse(event.data);
          if (
            msg.type === "kline" &&
            msg.base === cleanBase &&
            msg.interval === interval &&
            msg.candle
          ) {
            setLiveCandle(msg.candle as CandleBar);
            if (typeof msg.price === "number" && msg.price > 0) {
              setLivePrice(msg.price);
            }
          } else if (msg.type === "mark" && msg.base === cleanBase) {
            if (typeof msg.mark_price === "number" && msg.mark_price > 0) {
              setLiveMarkPrice(msg.mark_price);
              if (msg.venue === "binance" || msg.venue === "bybit") {
                setLiveMarkVenue(msg.venue);
              }
            }
            if (typeof msg.last_price === "number" && msg.last_price > 0) {
              setLivePrice(msg.last_price);
            }
          }
        } catch {
          // ignore malformed tick frames
        }
      };

      ws.onclose = () => {
        if (disposed) return;
        setTickerConnected(false);
        retryTimer = window.setTimeout(connect, 2000);
      };

      ws.onerror = () => {
        ws?.close();
      };
    };

    connect();

    return () => {
      disposed = true;
      if (retryTimer !== null) window.clearTimeout(retryTimer);
      ws?.close();
    };
  }, [base, interval]);

  return { liveCandle, livePrice, liveMarkPrice, liveMarkVenue, tickerConnected };
}
