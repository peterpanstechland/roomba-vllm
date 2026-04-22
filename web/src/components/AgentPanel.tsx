import { useState } from "react";
import { ReadyState } from "react-use-websocket";

import { useAgentStore, type AgentStep } from "../stores/agent";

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

function fmtTime(ts: number): string {
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString([], { hour12: false });
}

function statusOf(step: AgentStep): { label: string; color: string } {
  if (step.failed) return { label: "FAILED", color: "text-red-300" };
  if (step.done) return step.done.ok
    ? { label: "OK", color: "text-green-300" }
    : { label: "INVALID", color: "text-amber-300" };
  return { label: "RUNNING", color: "text-cyan-300" };
}

export function AgentPanel({ readyState }: Props) {
  const steps = useAgentStore((s) => s.steps);
  const triggering = useAgentStore((s) => s.triggering);
  const setTriggering = useAgentStore((s) => s.setTriggering);
  const [error, setError] = useState<string | null>(null);

  const stateColor =
    readyState === ReadyState.OPEN
      ? "text-green-300"
      : readyState === ReadyState.CONNECTING
        ? "text-amber-300"
        : "text-red-300";

  async function triggerStep() {
    setError(null);
    setTriggering(true);
    try {
      const res = await fetch("/api/agent/step", { method: "POST" });
      if (!res.ok) {
        setError(`HTTP ${res.status}: ${await res.text()}`);
        setTriggering(false);
      }
    } catch (e) {
      setError(String(e));
      setTriggering(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-xs">
          AGENT: <span className={stateColor}>{readyLabel(readyState)}</span>
          <span className="text-cyan-700"> · </span>
          <span className="text-cyan-300">{steps.length} steps</span>
        </div>
        <button
          type="button"
          onClick={triggerStep}
          disabled={triggering || readyState !== ReadyState.OPEN}
          className="rounded border border-cyan-700 bg-cyan-950/40 px-3 py-1 text-xs text-cyan-100 hover:bg-cyan-900/50 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {triggering ? "stepping…" : "step now"}
        </button>
      </div>
      {error ? (
        <div className="rounded border border-red-700 bg-red-950/40 p-2 text-xs text-red-200">
          {error}
        </div>
      ) : null}

      <div className="space-y-2">
        {steps.length === 0 ? (
          <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-3 text-xs text-cyan-800">
            no agent steps yet — click "step now"
          </div>
        ) : (
          steps.map((step) => {
            const status = statusOf(step);
            return (
              <div
                key={step.stepId}
                className="rounded-md border border-cyan-900/50 bg-gray-950/60 p-3"
              >
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[10px] uppercase tracking-wider text-cyan-700">
                  <span>
                    step #{step.stepId}
                    <span className="ml-2 text-cyan-500">
                      {fmtTime(step.startedAt)} · {step.trigger}
                      {step.frameLabel ? ` · ${step.frameLabel}` : ""}
                      {step.attempts > 1 ? ` · attempt ${step.attempts}` : ""}
                    </span>
                  </span>
                  <span className={status.color}>
                    {status.label}
                    {step.done
                      ? ` · ${fmtSeconds(step.done.duration_s)} · ${step.done.model}`
                      : step.failed
                        ? ` · ${fmtSeconds(step.failed.duration_s)}`
                        : ""}
                  </span>
                </div>
                {step.failed ? (
                  <div className="rounded bg-red-950/40 p-2 text-xs text-red-200">
                    {step.failed.error}
                  </div>
                ) : null}
                {step.toolCalls.length === 0 && !step.failed ? (
                  <div className="font-mono text-xs text-cyan-800">no tool calls yet…</div>
                ) : null}
                <div className="space-y-1">
                  {step.toolCalls.map((tc, idx) => (
                    <div
                      key={idx}
                      className={`rounded p-2 text-xs ${tc.valid ? "bg-black/40" : "bg-red-950/30"}`}
                    >
                      <div className="mb-1 flex items-center justify-between font-mono">
                        <span
                          className={tc.valid ? "text-cyan-200" : "text-red-300"}
                        >
                          {tc.valid ? "✓" : "✗"} {tc.name}
                        </span>
                        {!tc.valid && (tc.validation_error || tc.parse_error) ? (
                          <span className="text-red-400">
                            {tc.parse_error ?? tc.validation_error}
                          </span>
                        ) : null}
                      </div>
                      <pre className="whitespace-pre-wrap break-words font-mono text-[11px] text-cyan-100/90">
                        {JSON.stringify(tc.arguments, null, 2)}
                      </pre>
                    </div>
                  ))}
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
