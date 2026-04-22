import { useMemo, useState } from "react";

import type { LogLine } from "../stores/robot";

type Props = {
  disabled?: boolean;
  logs: LogLine[];
  send: (msg: Record<string, unknown>) => void;
  onClear: () => void;
};

export function Console({ disabled = false, logs, send, onClear }: Props) {
  const [custom, setCustom] = useState("");

  const text = useMemo(() => logs.map((l) => `[${l.level}] ${l.msg}`).join("\n"), [logs]);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <input
          value={custom}
          onChange={(e) => setCustom(e.target.value)}
          placeholder="Comma-separated OI bytes (e.g. 142, 0)"
          disabled={disabled}
          className="min-w-[240px] flex-1 rounded-md border border-cyan-900/50 bg-gray-900 px-3 py-2 font-mono text-sm text-cyan-200 placeholder:text-cyan-800 focus:border-cyan-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/40 disabled:opacity-40"
        />
        <button
          type="button"
          disabled={disabled}
          className="rounded-md bg-cyan-500 px-4 py-2 text-xs font-bold text-gray-900 hover:bg-cyan-400 disabled:opacity-40"
          onClick={() => {
            const nums = custom
              .split(",")
              .map((x) => Number.parseInt(x.trim(), 10))
              .filter((n) => Number.isFinite(n));
            if (nums.length === 0) return;
            send({ type: "raw_oi", bytes: nums });
            setCustom("");
          }}
        >
          SEND RAW
        </button>
        <button
          type="button"
          className="rounded-md border border-cyan-900/50 bg-gray-800 px-4 py-2 text-xs font-bold text-cyan-200 hover:bg-gray-700"
          onClick={onClear}
        >
          CLEAR LOG
        </button>
      </div>
      <textarea
        readOnly
        value={text}
        className="h-48 w-full resize-y rounded-md border border-cyan-900/50 bg-gray-950 p-3 font-mono text-xs text-cyan-200"
      />
    </div>
  );
}
