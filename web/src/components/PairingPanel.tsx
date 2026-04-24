import { useCallback, useEffect, useMemo, useState } from "react";
import { ReadyState } from "react-use-websocket";

import { usePairingStore } from "../stores/pairing";
import type { PairingErrorCode, PairingState, PairingStatus } from "../types";

type Props = {
  readyState: ReadyState;
};

function readyLabel(state: ReadyState): string {
  switch (state) {
    case ReadyState.OPEN:
      return "CONNECTED";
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

function stateLabel(s: PairingState): string {
  switch (s) {
    case "idle":
      return "待机";
    case "scanning":
      return "扫码中";
    case "enrolling":
      return "绑定中";
    case "success":
      return "已配对";
    case "failed":
      return "失败";
  }
}

function stateDot(s: PairingState): string {
  switch (s) {
    case "idle":
      return "bg-gray-600";
    case "scanning":
      return "bg-amber-300 shadow-amber-400/60";
    case "enrolling":
      return "bg-cyan-300 shadow-cyan-400/60";
    case "success":
      return "bg-green-400 shadow-green-500/50";
    case "failed":
      return "bg-red-400 shadow-red-500/50";
  }
}

function errorHint(code: PairingErrorCode | undefined): string | null {
  switch (code) {
    case "QR_NOT_JSON":
      return "这不是 Frostoria 的配对二维码，请让家人重新生成";
    case "QR_PROTOCOL_TOO_NEW":
      return "配对协议版本过新，请升级 device_runtime";
    case "QR_FIELD_MISSING":
      return "二维码不完整，可能被遮挡或截断";
    case "QR_EXPIRED":
      return "配对码已过期（5 分钟 TTL），请让家人重新生成";
    case "DEVICE_RUNTIME_UNREACHABLE":
      return "无法访问 device_runtime，检查 127.0.0.1:18080 是否在监听";
    case "DEVICE_RUNTIME_REJECTED":
    case "ENROLL_REJECTED":
      return "后端拒绝了配对请求，多半是配对码已被消费";
    case "ENROLL_TIMEOUT":
      return "device_runtime 响应超时，可能网络或后端卡住";
    case "BASE_URL_UNKNOWN":
      return "device_runtime 不知道 Frostoria 的地址，请检查 device.toml";
    case "FINGERPRINT_UNKNOWN":
      return "无法读取 /etc/machine-id 作为设备指纹";
    case "CONFIG_WRITE_FAILED":
      return "写入 device.toml 失败，检查 /opt/roomba-edge/config 目录权限";
    case "CONFIG_INVALID":
      return "写入的 device.toml 校验失败，这是严重 bug";
    case "SESSION_EXPIRED":
      return "配对窗口超时，请重新开始";
    default:
      return null;
  }
}

function useRemainingSeconds(status: PairingStatus): number | null {
  const [tick, setTick] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (status.state !== "scanning" || status.expiresAt === null) return;
    const id = window.setInterval(() => setTick(Date.now() / 1000), 500);
    return () => window.clearInterval(id);
  }, [status.state, status.expiresAt]);
  if (status.state !== "scanning" || status.expiresAt === null) return null;
  return Math.max(0, Math.round(status.expiresAt - tick));
}

function fmtMmSs(s: number): string {
  const mm = Math.floor(s / 60).toString();
  const ss = (s % 60).toString().padStart(2, "0");
  return `${mm}:${ss}`;
}

async function postJson(path: string): Promise<Response> {
  return fetch(path, { method: "POST", headers: { "Content-Type": "application/json" } });
}

export function PairingPanel({ readyState }: Props) {
  const status = usePairingStore((s) => s.status);
  const logs = usePairingStore((s) => s.logs);
  const [pending, setPending] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const remaining = useRemainingSeconds(status);

  const canStart = status.state === "idle" || status.state === "failed" || status.state === "success";
  const canStop = status.state === "scanning" || status.state === "enrolling";

  const onStart = useCallback(async () => {
    setPending(true);
    setActionError(null);
    try {
      const resp = await postJson("/api/pair/start");
      if (!resp.ok) {
        setActionError(`start 失败 (${resp.status})`);
      }
    } catch (err) {
      setActionError(`start 请求异常: ${String(err)}`);
    } finally {
      setPending(false);
    }
  }, []);

  const onStop = useCallback(async () => {
    setPending(true);
    setActionError(null);
    try {
      const resp = await postJson("/api/pair/stop");
      if (!resp.ok) {
        setActionError(`stop 失败 (${resp.status})`);
      }
    } catch (err) {
      setActionError(`stop 请求异常: ${String(err)}`);
    } finally {
      setPending(false);
    }
  }, []);

  const stateColor =
    readyState === ReadyState.OPEN
      ? "text-green-300"
      : readyState === ReadyState.CONNECTING
        ? "text-amber-300"
        : "text-red-300";

  const hint = useMemo(() => errorHint(status.error?.code), [status.error?.code]);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <div className={`h-2 w-2 rounded-full shadow ${stateDot(status.state)}`} />
          <div className="text-xs">
            <span className="font-bold text-cyan-200">{stateLabel(status.state)}</span>
            <span className="text-cyan-700"> · PAIR: </span>
            <span className={stateColor}>{readyLabel(readyState)}</span>
            {remaining !== null ? (
              <>
                <span className="text-cyan-700"> · 剩余 </span>
                <span className="text-amber-200">{fmtMmSs(remaining)}</span>
              </>
            ) : null}
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={!canStart || pending}
            onClick={onStart}
            className="rounded border border-cyan-700 bg-cyan-900/40 px-3 py-1 text-xs font-bold uppercase tracking-wider text-cyan-100 shadow hover:bg-cyan-800/60 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {status.state === "failed" || status.state === "success" ? "重新配对" : "开始配对"}
          </button>
          <button
            type="button"
            disabled={!canStop || pending}
            onClick={onStop}
            className="rounded border border-red-700 bg-red-900/30 px-3 py-1 text-xs font-bold uppercase tracking-wider text-red-100 shadow hover:bg-red-800/50 disabled:cursor-not-allowed disabled:opacity-40"
          >
            取消
          </button>
        </div>
      </div>

      {actionError ? (
        <div className="rounded border border-red-800/70 bg-red-950/40 px-3 py-2 text-xs text-red-200">
          {actionError}
        </div>
      ) : null}

      {status.state === "scanning" ? (
        <div className="rounded border border-amber-800/60 bg-amber-950/30 px-3 py-2 text-xs text-amber-100">
          把家人手机/笔记本上 Frostoria 生成的二维码举到摄像头前（距离 15-30 cm，保持稳定）。
        </div>
      ) : null}

      {status.state === "enrolling" ? (
        <div className="rounded border border-cyan-800/60 bg-cyan-950/30 px-3 py-2 text-xs text-cyan-100">
          已识别二维码，正在向 device_runtime 提交注册请求（jobId:{" "}
          <span className="font-mono text-cyan-300">{status.jobId ?? "—"}</span>）。
        </div>
      ) : null}

      {status.state === "success" && status.result ? (
        <div className="rounded border border-green-800/60 bg-green-950/30 px-3 py-2 text-xs text-green-100">
          <div className="font-bold">✓ 配对成功</div>
          <div className="mt-1 space-y-0.5 font-mono text-[10px] text-green-200/80">
            <div>
              deviceId: <span className="text-green-200">{status.result.deviceId || "—"}</span>
            </div>
            <div>
              familyId: <span className="text-green-200">{status.result.familyId || "—"}</span>
            </div>
            {status.result.mqttClientId ? (
              <div>
                mqttClientId: <span className="text-green-200">{status.result.mqttClientId}</span>
              </div>
            ) : null}
          </div>
          {status.result.restartScheduled ? (
            <div className="mt-2 text-[10px] text-green-300/80">
              device_runtime 即将重启，约 1-2 秒后会以新凭证重新上线。
            </div>
          ) : null}
        </div>
      ) : null}

      {status.state === "failed" && status.error ? (
        <div className="rounded border border-red-800/60 bg-red-950/30 px-3 py-2 text-xs text-red-100">
          <div className="font-bold">✗ {status.error.message}</div>
          <div className="mt-1 font-mono text-[10px] text-red-300/80">
            code: <span className="text-red-200">{status.error.code}</span>
          </div>
          {hint ? <div className="mt-2 text-[10px] text-red-200/80">{hint}</div> : null}
        </div>
      ) : null}

      {logs.length > 0 ? (
        <details className="rounded border border-cyan-900/50 bg-black/30">
          <summary className="cursor-pointer px-2 py-1 text-[10px] uppercase tracking-wider text-cyan-700">
            log ({logs.length})
          </summary>
          <div className="max-h-32 overflow-auto p-2 font-mono text-[10px]">
            {logs
              .slice()
              .reverse()
              .map((l, idx) => (
                <div
                  key={`${l.ts}-${idx}`}
                  className={
                    l.level === "error"
                      ? "text-red-300"
                      : l.level === "warn"
                        ? "text-amber-300"
                        : "text-cyan-300"
                  }
                >
                  {new Date(l.ts * 1000).toLocaleTimeString("zh-CN", { hour12: false })} {l.message}
                </div>
              ))}
          </div>
        </details>
      ) : null}
    </div>
  );
}
