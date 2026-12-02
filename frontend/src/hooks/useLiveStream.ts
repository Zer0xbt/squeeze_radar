import { useEffect, useRef, useState } from "react";
import type { LiveLiquidationEvent, ScannerRow } from "../types/market";

interface UseLiveStreamResult {
  scanner: ScannerRow[];
  liquidations: LiveLiquidationEvent[];
  wsConnected: boolean;
  lastUpdated: number;
  refreshScanner: () => Promise<void>;
}

export function useLiveStream(): UseLiveStreamResult {
  const [scanner, setScanner] = useState<ScannerRow[]>([]);
  const [liquidations, setLiquidations] = useState<LiveLiquidationEvent[]>([]);
  const [wsConnected, setWsConnected] = useState(false);
  const [lastUpdated, setLastUpdated] = useState<number>(0);
  const retryRef = useRef<number | null>(null);

  const fetchInitial = async () => {
    try {
      const [scRes, liqRes] = await Promise.all([
        fetch("/api/scanner"),
        fetch("/api/liquidations?limit=60"),
      ]);
      if (scRes.ok) {
        const rows: ScannerRow[] = await scRes.json();
        setScanner(rows);
        if (rows[0]) setLastUpdated(rows[0].updated_at);
      }
      if (liqRes.ok) {
        setLiquidations(await liqRes.json());
      }
    } catch {
      // handled by reconnect
    }
  };

  const refreshScanner = async () => {
    try {
      const res = await fetch("/api/scanner?refresh=true");
      if (res.ok) {
        const rows: ScannerRow[] = await res.json();
        setScanner(rows);
        if (rows[0]) setLastUpdated(rows[0].updated_at);
      }
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    fetchInitial();

    let ws: WebSocket | null = null;
    let unmounted = false;

    const connect = () => {
      if (unmounted) return;
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      const wsUrl = `${proto}//${window.location.host}/api/ws/live`;
      ws = new WebSocket(wsUrl);

      ws.onopen = () => {
        if (!unmounted) setWsConnected(true);
      };

      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === "init") {
            if (Array.isArray(msg.scanner) && msg.scanner.length > 0) {
              setScanner(msg.scanner);
            }
            if (Array.isArray(msg.liquidations)) {
              setLiquidations(msg.liquidations);
            }
            if (msg.updated_at) setLastUpdated(msg.updated_at);
          } else if (msg.type === "scanner" && Array.isArray(msg.data)) {
            setScanner(msg.data);
            if (Array.isArray(msg.liquidations) && msg.liquidations.length > 0) {
              setLiquidations((prev) => (prev.length === 0 ? msg.liquidations : prev));
            }
            if (msg.updated_at) setLastUpdated(msg.updated_at);
          } else if (msg.type === "liquidation" && msg.data) {
            setLiquidations((prev) => {
              const incoming = msg.data as LiveLiquidationEvent;
              if (prev.some((e) => e.id === incoming.id)) return prev;
              return [incoming, ...prev].slice(0, 120);
            });
          }
        } catch {
          // ignore parse error
        }
      };

      ws.onclose = () => {
        if (unmounted) return;
        setWsConnected(false);
        retryRef.current = window.setTimeout(connect, 2500);
      };

      ws.onerror = () => {
        ws?.close();
      };
    };

    connect();

    return () => {
      unmounted = true;
      if (retryRef.current) window.clearTimeout(retryRef.current);
      ws?.close();
    };
  }, []);

  return { scanner, liquidations, wsConnected, lastUpdated, refreshScanner };
}
