import { useEffect, useMemo, useRef } from "react";
import { ReadyState } from "react-use-websocket";

import { useVisionStore } from "../stores/vision";

type Props = {
  readyState: ReadyState;
};

function readyLabel(state: ReadyState): string {
  switch (state) {
    case ReadyState.OPEN:
      return "STREAMING";
    case ReadyState.CONNECTING:
      return "CONNECTING";
    case ReadyState.CLOSING:
      return "CLOSING";
    case ReadyState.CLOSED:
      return "DISCONNECTED";
    default:
      return "UNKNOWN";
  }
}

function fmtSeconds(n: number | null | undefined, digits = 2): string {
  if (n === null || n === undefined) return "—";
  return `${n.toFixed(digits)}s`;
}

function fmtPct(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  return `${(n * 100).toFixed(1)}%`;
}

export function VisionPanel({ readyState }: Props) {
  const stats = useVisionStore((s) => s.stats);
  const current = useVisionStore((s) => s.current);
  const lastObservation = useVisionStore((s) => s.lastObservation);

  const liveText = useMemo(() => {
    if (!current) return "";
    return current.chunks.map((c) => c.text).join("");
  }, [current]);

  const hasReasoning = useMemo(
    () => Boolean(current?.chunks.some((c) => c.reasoning)),
    [current],
  );

  const liveRef = useRef<HTMLPreElement | null>(null);
  useEffect(() => {
    if (liveRef.current) {
      liveRef.current.scrollTop = liveRef.current.scrollHeight;
    }
  }, [liveText]);

  const stateColor =
    readyState === ReadyState.OPEN
      ? "text-green-300"
      : readyState === ReadyState.CONNECTING
        ? "text-amber-300"
        : "text-red-300";

  const inFlightDot = stats?.in_flight ? "bg-cyan-300 shadow-cyan-400/60" : "bg-gray-600";

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <div className={`h-2 w-2 rounded-full shadow ${inFlightDot}`} />
          <div className="text-xs">
            VISION: <span className={stateColor}>{readyLabel(readyState)}</span>
            {stats ? (
              <>
                <span className="text-cyan-700"> · </span>
                <span className="text-cyan-300">
                  {stats.source_kind}@{stats.fps_target.toFixed(1)}fps
                </span>
              </>
            ) : null}
          </div>
        </div>
        <div className="text-xs text-cyan-600">
          {stats ? (
            <>
              sub <span className="text-cyan-300">{stats.submitted}</span> · proc{" "}
              <span className="text-cyan-300">{stats.processed}</span> · drop{" "}
              <span className="text-cyan-300">
                {stats.dropped} ({fmtPct(stats.drop_rate)})
              </span>
              {stats.failed > 0 ? (
                <>
                  {" "}
                  · fail <span className="text-red-300">{stats.failed}</span>
                </>
              ) : null}
              <span className="text-cyan-700"> · </span>
              FTL <span className="text-cyan-300">{fmtSeconds(stats.last_first_token_latency_s)}</span>
              {" / total "}
              <span className="text-cyan-300">{fmtSeconds(stats.last_total_latency_s)}</span>
            </>
          ) : (
            <span className="text-cyan-700">no stats yet</span>
          )}
        </div>
      </div>

      <div className="rounded-md border border-cyan-900/50 bg-gray-950/60 p-3">
        <div className="mb-2 flex items-center justify-between text-[10px] uppercase tracking-wider text-cyan-700">
          <span>
            live stream
            {current ? (
              <span className="ml-2 text-cyan-500">
                #{current.inferenceId} · frame {current.frameId}
                {current.frameLabel ? ` · ${current.frameLabel}` : ""}
              </span>
            ) : null}
          </span>
          {hasReasoning ? <span className="text-amber-400">[reasoning]</span> : null}
        </div>
        <pre
          ref={liveRef}
          className="h-40 w-full overflow-auto whitespace-pre-wrap break-words rounded bg-black/40 p-2 font-mono text-xs text-cyan-100"
        >
          {liveText || (
            <span className="text-cyan-800">
              {readyState === ReadyState.OPEN
                ? "waiting for next frame…"
                : "vision stream not connected"}
            </span>
          )}
        </pre>
      </div>

      <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-3">
        <div className="mb-2 flex items-center justify-between text-[10px] uppercase tracking-wider text-cyan-700">
          <span>
            last observation
            {lastObservation ? (
              <span className="ml-2 text-cyan-500">
                #{lastObservation.inference_id} · {lastObservation.model}
                {" · "}
                FTL {fmtSeconds(lastObservation.first_token_latency_s)} / total{" "}
                {fmtSeconds(lastObservation.total_latency_s)} · {lastObservation.chunk_count} chunks
                {lastObservation.finish_reason
                  ? ` · finish=${lastObservation.finish_reason}`
                  : ""}
              </span>
            ) : null}
          </span>
        </div>
        {lastObservation ? (
          <div className="space-y-2 text-xs">
            {lastObservation.text ? (
              <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-words rounded bg-black/40 p-2 font-mono text-cyan-100">
                {lastObservation.text}
              </pre>
            ) : null}
            {lastObservation.reasoning_text ? (
              <details className="rounded bg-black/30">
                <summary className="cursor-pointer px-2 py-1 text-[10px] uppercase tracking-wider text-amber-300/80">
                  reasoning trace
                </summary>
                <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-black/40 p-2 font-mono text-amber-200/80">
                  {lastObservation.reasoning_text}
                </pre>
              </details>
            ) : null}
          </div>
        ) : (
          <div className="font-mono text-xs text-cyan-800">no completed observation yet</div>
        )}
      </div>
    </div>
  );
}
