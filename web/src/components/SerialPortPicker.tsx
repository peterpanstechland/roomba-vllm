import { useCallback, useEffect, useState } from "react";

import { useRobotStore } from "../stores/robot";

type PortRow = { device: string; description: string };

function formatDetail(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((x) => JSON.stringify(x)).join("; ");
  return "Request failed";
}

async function readJson(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

export function SerialPortPicker() {
  const pushLog = useRobotStore((s) => s.pushLog);

  const [ports, setPorts] = useState<PortRow[]>([]);
  const [selected, setSelected] = useState("");
  const [configured, setConfigured] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [persist, setPersist] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refreshPorts = useCallback(async () => {
    setError(null);
    setBusy(true);
    try {
      const res = await fetch("/api/serial/ports");
      const body = (await readJson(res)) as PortRow[] | { detail?: unknown };
      if (!res.ok) {
        const d = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : body;
        throw new Error(formatDetail(d));
      }
      setPorts(Array.isArray(body) ? body : []);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, []);

  const refreshStatus = useCallback(async () => {
    try {
      const res = await fetch("/api/serial/status");
      const body = (await readJson(res)) as { serial_port?: string | null } | null;
      if (!res.ok) return;
      if (body && typeof body === "object") {
        setConfigured(typeof body.serial_port === "string" ? body.serial_port : null);
      }
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    void refreshPorts();
    void refreshStatus();
  }, [refreshPorts, refreshStatus]);

  useEffect(() => {
    if (!configured) return;
    if (!ports.some((p) => p.device === configured)) return;
    setSelected(configured);
  }, [configured, ports]);

  const postConnect = async (port: string | null) => {
    setError(null);
    setBusy(true);
    try {
      const res = await fetch("/api/serial/connect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ port, persist }),
      });
      const body = (await readJson(res)) as { detail?: unknown; ok?: boolean; serial_port?: string | null };
      if (!res.ok) {
        throw new Error(formatDetail(body?.detail ?? body));
      }
      const p = body && typeof body === "object" ? body.serial_port : null;
      setConfigured(typeof p === "string" ? p : null);
      if (typeof p === "string" && p) setSelected(p);
      pushLog({ ts: Date.now() / 1000, level: "info", msg: `serial: connected ${p ?? "(cleared)"}` });
      if (persist && port) {
        pushLog({ ts: Date.now() / 1000, level: "info", msg: "serial: ROOMBA_SERIAL_PORT saved to .env" });
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      pushLog({ ts: Date.now() / 1000, level: "error", msg: `serial: ${msg}` });
    } finally {
      setBusy(false);
    }
  };

  const onDisconnect = async () => {
    setError(null);
    setBusy(true);
    try {
      const res = await fetch("/api/serial/disconnect", { method: "POST" });
      const body = (await readJson(res)) as { detail?: unknown };
      if (!res.ok) throw new Error(formatDetail(body?.detail ?? body));
      setConfigured(null);
      pushLog({ ts: Date.now() / 1000, level: "info", msg: "serial: disconnected" });
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      pushLog({ ts: Date.now() / 1000, level: "error", msg: `serial: ${msg}` });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-4">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs font-bold tracking-wider text-cyan-300">SERIAL</div>
        <button
          type="button"
          disabled={busy}
          className="rounded-md border border-cyan-900/50 bg-gray-800 px-2 py-1 text-[11px] font-bold text-cyan-200 hover:bg-gray-700 disabled:opacity-40"
          onClick={() => void refreshPorts()}
        >
          REFRESH PORTS
        </button>
      </div>

      <div className="flex flex-wrap items-end gap-2">
        <label className="flex min-w-[220px] flex-1 flex-col gap-1 text-[11px] text-cyan-600">
          <span>Port</span>
          <select
            className="rounded-md border border-cyan-900/50 bg-gray-900 px-2 py-2 text-sm text-cyan-100"
            value={selected}
            disabled={busy}
            onChange={(e) => setSelected(e.target.value)}
          >
            <option value="">-- choose --</option>
            {ports.map((p) => (
              <option key={p.device} value={p.device}>
                {p.device}
                {p.description ? ` — ${p.description}` : ""}
              </option>
            ))}
          </select>
        </label>

        <button
          type="button"
          disabled={busy || !selected}
          className="rounded-md bg-emerald-600 px-3 py-2 text-xs font-bold text-gray-950 hover:bg-emerald-500 disabled:opacity-40"
          onClick={() => void postConnect(selected)}
        >
          CONNECT
        </button>

        <button
          type="button"
          disabled={busy}
          className="rounded-md bg-red-600 px-3 py-2 text-xs font-bold text-gray-50 hover:bg-red-500 disabled:opacity-40"
          onClick={() => void onDisconnect()}
        >
          DISCONNECT
        </button>

        <label className="flex items-center gap-2 text-[11px] text-cyan-600">
          <input type="checkbox" checked={persist} disabled={busy} onChange={(e) => setPersist(e.target.checked)} />
          Save to .env
        </label>
      </div>

      <div className="mt-2 text-[11px] text-cyan-700">
        Configured: <span className="text-cyan-300">{configured ?? "(none)"}</span>
      </div>

      {error ? <div className="mt-2 text-xs text-red-400">{error}</div> : null}
    </div>
  );
}
