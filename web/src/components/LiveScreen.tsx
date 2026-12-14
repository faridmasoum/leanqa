import { useEffect, useRef, useState } from "react";
import { MonitorOff, MonitorPlay } from "lucide-react";
import { wsUrl } from "../live";
import { cx } from "./ui";

/** Draws the JPEG frames streamed from WS /ws/runs/{id}/screen onto a canvas. */
export default function LiveScreen({ runId, active, url }: { runId: string; active: boolean; url?: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [frames, setFrames] = useState(0);
  const [connected, setConnected] = useState(false);
  const activeRef = useRef(active);
  activeRef.current = active;

  useEffect(() => {
    if (!active) return;
    let socket: WebSocket | null = null;
    let timer: number | undefined;
    let stopped = false;
    let drawing = false;
    let pending: Blob | null = null;

    const draw = async (blob: Blob) => {
      if (drawing) {
        pending = blob; // keep only the newest frame while one is being decoded
        return;
      }
      drawing = true;
      try {
        const bitmap = await createImageBitmap(blob);
        const canvas = canvasRef.current;
        if (canvas && !stopped) {
          if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
            canvas.width = bitmap.width;
            canvas.height = bitmap.height;
          }
          canvas.getContext("2d")?.drawImage(bitmap, 0, 0);
          setFrames((n) => n + 1);
        }
        bitmap.close();
      } catch {
        /* a broken frame is simply skipped */
      } finally {
        drawing = false;
        if (pending) {
          const next = pending;
          pending = null;
          void draw(next);
        }
      }
    };

    const connect = () => {
      socket = new WebSocket(wsUrl(`/ws/runs/${encodeURIComponent(runId)}/screen`));
      socket.binaryType = "blob";
      socket.onopen = () => setConnected(true);
      socket.onmessage = (message) => {
        if (message.data instanceof Blob) void draw(message.data);
      };
      socket.onclose = () => {
        setConnected(false);
        socket = null;
        if (!stopped && activeRef.current) timer = window.setTimeout(connect, 1500);
      };
      socket.onerror = () => socket?.close();
    };
    connect();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      socket?.close();
    };
  }, [runId, active]);

  return (
    <div className="overflow-hidden rounded-lg border border-line bg-surface shadow-card">
      <div className="flex items-center gap-2 border-b border-line bg-raised px-3 py-1.5">
        <span className="flex gap-1" aria-hidden="true">
          <span className="h-2.5 w-2.5 rounded-full bg-red-400" />
          <span className="h-2.5 w-2.5 rounded-full bg-amber-400" />
          <span className="h-2.5 w-2.5 rounded-full bg-emerald-400" />
        </span>
        <div className="min-w-0 flex-1 truncate rounded bg-surface px-2 py-0.5 font-mono text-xs text-muted" dir="ltr" title={url}>
          {url || (active ? "waiting for the first page…" : "")}
        </div>
        <span className={cx("flex items-center gap-1 text-xs", active && connected ? "text-emerald-700 dark:text-emerald-400" : "text-faint")}>
          <span className={cx("h-1.5 w-1.5 rounded-full", active && connected ? "animate-pulse bg-emerald-500" : "bg-gray-400")} aria-hidden="true" />
          {active ? (connected ? "Live" : "Connecting") : "Ended"}
        </span>
      </div>
      <div className="relative aspect-[1280/800] w-full bg-black/90">
        <canvas
          ref={canvasRef}
          className={cx("absolute inset-0 h-full w-full object-contain", !active && "opacity-30")}
          data-testid="live-canvas"
          data-frames={frames}
          role="img"
          aria-label="Live view of the browser under test"
        />
        {frames === 0 && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-center text-sm text-gray-300">
            {active ? (
              <>
                <MonitorPlay className="h-8 w-8 animate-pulse" aria-hidden="true" />
                The browser view appears here as soon as a page opens.
              </>
            ) : (
              <>
                <MonitorOff className="h-8 w-8" aria-hidden="true" />
                This run is over. Screenshots of every issue are in the list below.
              </>
            )}
          </div>
        )}
        {frames > 0 && !active && (
          <div className="absolute inset-0 flex items-center justify-center">
            <span className="rounded bg-black/70 px-3 py-1.5 text-sm text-white">Run finished · last frame shown</span>
          </div>
        )}
      </div>
    </div>
  );
}
