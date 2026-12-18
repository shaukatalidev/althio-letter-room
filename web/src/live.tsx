// Live updates: one EventSource for the whole desk. Each message names a letter and what
// happened; we refetch the queries it touches instead of patching data by hand. The
// browser resends Last-Event-ID when it reconnects, and the API replays what we missed.

import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";

export interface LiveMessage {
  id?: number;
  case_ref?: string | null;
  type: string;
}

export interface LiveState {
  connected: boolean;
  since: number; // when `connected` last changed
  lastMessageAt: number | null;
}

const LiveContext = createContext<LiveState>({ connected: false, since: Date.now(), lastMessageAt: null });

export const useLive = () => useContext(LiveContext);

/** Which queries a message makes stale. Exported for tests. */
export function keysFor(m: LiveMessage): (readonly unknown[])[] | "all" {
  if (["hello", "resync", "listener.reconnected"].includes(m.type)) return "all";
  const keys: (readonly unknown[])[] = [["letters"]];
  if (m.case_ref) keys.push(["letter", m.case_ref]);
  if (m.type.startsWith("approval.")) keys.push(["approvals"], ["approval"]);
  if (m.type.startsWith("tool_call.")) keys.push(["faults"]);
  return keys;
}

function invalidate(qc: QueryClient, batch: LiveMessage[]) {
  const seen = new Set<string>();
  for (const m of batch) {
    const keys = keysFor(m);
    if (keys === "all") {
      void qc.invalidateQueries();
      return;
    }
    for (const k of keys) {
      const id = JSON.stringify(k);
      if (seen.has(id)) continue;
      seen.add(id);
      void qc.invalidateQueries({ queryKey: k });
    }
  }
}

export function LiveProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [state, setState] = useState<LiveState>({ connected: false, since: Date.now(), lastMessageAt: null });
  const pending = useRef<LiveMessage[]>([]);
  const timer = useRef<number | null>(null);

  useEffect(() => {
    const es = new EventSource("/api/stream");
    const setConnected = (connected: boolean) =>
      setState((s) => (s.connected === connected ? s : { ...s, connected, since: Date.now() }));
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false); // the browser retries by itself
    es.onmessage = (e) => {
      setState((s) => ({ ...s, connected: true, lastMessageAt: Date.now() }));
      pending.current.push(JSON.parse(e.data) as LiveMessage);
      // A busy letter sends several events a second; refetch once per burst.
      if (timer.current === null) {
        timer.current = window.setTimeout(() => {
          timer.current = null;
          const batch = pending.current;
          pending.current = [];
          invalidate(qc, batch);
        }, 250);
      }
    };
    return () => {
      es.close();
      if (timer.current !== null) clearTimeout(timer.current);
    };
  }, [qc]);

  return <LiveContext.Provider value={state}>{children}</LiveContext.Provider>;
}
