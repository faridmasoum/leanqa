// One shared WebSocket to /ws for every live event, with automatic reconnection.

import { useEffect, useRef, useSyncExternalStore } from "react";
import type { LiveEvent } from "./api";

export type ConnectionState = "connecting" | "open" | "closed";
type Listener = (event: LiveEvent) => void;

export function wsUrl(path: string): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}${path}`;
}

class LiveConnection {
  private socket: WebSocket | null = null;
  private listeners = new Set<Listener>();
  private stateListeners = new Set<() => void>();
  private reconnectListeners = new Set<() => void>();
  private retry = 0;
  private timer: number | undefined;
  private everOpened = false;
  state: ConnectionState = "closed";

  private setState(state: ConnectionState): void {
    if (this.state === state) return;
    this.state = state;
    this.stateListeners.forEach((fn) => fn());
  }

  private connect(): void {
    if (this.socket) return;
    window.clearTimeout(this.timer);
    this.setState("connecting");
    const socket = new WebSocket(wsUrl("/ws"));
    this.socket = socket;
    socket.onopen = () => {
      this.retry = 0;
      this.setState("open");
      if (this.everOpened) this.reconnectListeners.forEach((fn) => fn());
      this.everOpened = true;
    };
    socket.onmessage = (message) => {
      if (typeof message.data !== "string") return;
      let event: LiveEvent;
      try {
        event = JSON.parse(message.data) as LiveEvent;
      } catch {
        return;
      }
      this.listeners.forEach((fn) => {
        try {
          fn(event);
        } catch (error) {
          console.error(error);
        }
      });
    };
    socket.onclose = () => {
      this.socket = null;
      this.setState("closed");
      const delay = Math.min(15000, 500 * 2 ** this.retry);
      this.retry += 1;
      this.timer = window.setTimeout(() => this.connect(), delay);
    };
    socket.onerror = () => socket.close();
  }

  ensure(): void {
    if (!this.socket) this.connect();
  }

  subscribe(fn: Listener): () => void {
    this.ensure();
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  onState(fn: () => void): () => void {
    this.ensure();
    this.stateListeners.add(fn);
    return () => this.stateListeners.delete(fn);
  }

  /** Called after the socket comes back, so views can reload whatever they missed. */
  onReconnect(fn: () => void): () => void {
    this.reconnectListeners.add(fn);
    return () => this.reconnectListeners.delete(fn);
  }
}

export const live = new LiveConnection();

/** Receive every live event (optionally only those of one run). The handler may change between renders. */
export function useLiveEvents(handler: Listener, runId?: string): void {
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(
    () =>
      live.subscribe((event) => {
        if (runId && event.run_id !== runId) return;
        ref.current(event);
      }),
    [runId],
  );
}

/** Run a callback whenever the live connection is re-established after a drop. */
export function useOnReconnect(handler: () => void): void {
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(() => live.onReconnect(() => ref.current()), []);
}

export function useConnectionState(): ConnectionState {
  return useSyncExternalStore(
    (fn) => live.onState(fn),
    () => live.state,
  );
}
