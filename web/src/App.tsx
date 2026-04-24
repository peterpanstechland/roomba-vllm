import { useCallback, useMemo, useState } from "react";
import useWebSocket, { ReadyState } from "react-use-websocket";

import { wsUrl } from "./api/ws";
import { AgentPanel } from "./components/AgentPanel";
import { Console } from "./components/Console";
import { Joystick } from "./components/Joystick";
import { ModeBar } from "./components/ModeBar";
import { MotorsBar } from "./components/MotorsBar";
import { PairingPanel } from "./components/PairingPanel";
import { SensorPanel } from "./components/SensorPanel";
import { SerialPortPicker } from "./components/SerialPortPicker";
import { VideoPanel } from "./components/VideoPanel";
import { VisionPanel } from "./components/VisionPanel";
import { useAgentStore } from "./stores/agent";
import { usePairingStore } from "./stores/pairing";
import { useRobotStore } from "./stores/robot";
import { useVisionStore } from "./stores/vision";
import type { AgentEvent, PairingEvent, TelemetryMsg, VisionMsg } from "./types";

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
    case ReadyState.UNINSTANTIATED:
      return "UNINSTANTIATED";
    default:
      return String(state);
  }
}

export default function App() {
  const sensor = useRobotStore((s) => s.sensor);
  const status = useRobotStore((s) => s.status);
  const logs = useRobotStore((s) => s.logs);
  const setSensor = useRobotStore((s) => s.setSensor);
  const setStatus = useRobotStore((s) => s.setStatus);
  const pushLog = useRobotStore((s) => s.pushLog);
  const clearLogs = useRobotStore((s) => s.clearLogs);
  const ingestVision = useVisionStore((s) => s.ingest);
  const ingestAgent = useAgentStore((s) => s.ingest);
  const setAgentTriggering = useAgentStore((s) => s.setTriggering);
  const ingestPairing = usePairingStore((s) => s.ingest);

  const [maxMmS, setMaxMmS] = useState(350);

  const onTelemetryMessage = useCallback(
    (evt: MessageEvent) => {
      try {
        const msg = JSON.parse(String(evt.data)) as TelemetryMsg;
        if (msg.type === "sensor") {
          setSensor(msg.data);
          return;
        }
        if (msg.type === "status") {
          setStatus({ connected: msg.connected, mode: msg.mode });
          return;
        }
        if (msg.type === "log") {
          pushLog({ ts: msg.ts, level: msg.level, msg: msg.msg });
        }
      } catch {
        pushLog({ ts: Date.now() / 1000, level: "warning", msg: "bad telemetry JSON" });
      }
    },
    [pushLog, setSensor, setStatus],
  );

  const onControlMessage = useCallback(
    (evt: MessageEvent) => {
      try {
        const msg = JSON.parse(String(evt.data)) as Record<string, unknown>;
        if (msg.type === "error") {
          pushLog({ ts: Date.now() / 1000, level: "error", msg: String(msg.msg ?? "error") });
          return;
        }
        if (msg.type === "ack" && msg.ok) {
          pushLog({ ts: Date.now() / 1000, level: "info", msg: "ack" });
        }
      } catch {
        pushLog({ ts: Date.now() / 1000, level: "warning", msg: "bad control JSON" });
      }
    },
    [pushLog],
  );

  const { sendMessage: sendControlRaw, readyState: controlReady } = useWebSocket(wsUrl("/ws/control"), {
    shouldReconnect: () => true,
    reconnectInterval: 1000,
    onMessage: onControlMessage,
  });

  const { readyState: telemetryReady } = useWebSocket(wsUrl("/ws/telemetry"), {
    shouldReconnect: () => true,
    reconnectInterval: 1000,
    onMessage: onTelemetryMessage,
  });

  const onVisionMessage = useCallback(
    (evt: MessageEvent) => {
      try {
        const msg = JSON.parse(String(evt.data)) as VisionMsg;
        ingestVision(msg);
      } catch {
        // ignore malformed
      }
    },
    [ingestVision],
  );

  const { readyState: visionReady } = useWebSocket(wsUrl("/ws/vision/stream"), {
    shouldReconnect: () => true,
    reconnectInterval: 1000,
    onMessage: onVisionMessage,
  });

  const onAgentMessage = useCallback(
    (evt: MessageEvent) => {
      try {
        const msg = JSON.parse(String(evt.data)) as AgentEvent;
        ingestAgent(msg);
        if (msg.type === "step_started") {
          setAgentTriggering(true);
        }
      } catch {
        // ignore malformed
      }
    },
    [ingestAgent, setAgentTriggering],
  );

  const { readyState: agentReady } = useWebSocket(wsUrl("/ws/agent/events"), {
    shouldReconnect: () => true,
    reconnectInterval: 1000,
    onMessage: onAgentMessage,
  });

  const onPairingMessage = useCallback(
    (evt: MessageEvent) => {
      try {
        const msg = JSON.parse(String(evt.data)) as PairingEvent;
        ingestPairing(msg);
      } catch {
        // ignore malformed
      }
    },
    [ingestPairing],
  );

  const { readyState: pairingReady } = useWebSocket(wsUrl("/ws/pair/events"), {
    shouldReconnect: () => true,
    reconnectInterval: 1000,
    onMessage: onPairingMessage,
  });

  const sendControl = useCallback(
    (msg: Record<string, unknown>) => {
      sendControlRaw(JSON.stringify(msg));
    },
    [sendControlRaw],
  );

  const wsReady = controlReady === ReadyState.OPEN && telemetryReady === ReadyState.OPEN;
  const roombaSerialOk = Boolean(status?.connected);
  const hardwareDisabled = !wsReady || !roombaSerialOk;

  const dot = useMemo(() => {
    const ok = wsReady && roombaSerialOk;
    return ok ? "bg-green-400 shadow-green-500/50" : "bg-red-400 shadow-red-500/50";
  }, [roombaSerialOk, wsReady]);

  return (
    <div className="min-h-full bg-gradient-to-b from-gray-900 via-blue-950/30 to-gray-900 p-4 font-mono text-cyan-200">
      <div className="mx-auto max-w-7xl space-y-4 rounded-lg border border-cyan-500/40 bg-gray-900/70 p-4 shadow-xl backdrop-blur">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <div className={`h-2 w-2 rounded-full shadow ${dot}`} />
            <div className="text-xs">
              CTRL: <span className="text-cyan-300">{readyLabel(controlReady)}</span> · TEL:{" "}
              <span className="text-cyan-300">{readyLabel(telemetryReady)}</span>
            </div>
          </div>
          <div className="text-xs text-cyan-600">
            Roomba:{" "}
            <span className="text-cyan-300">
              {status ? `${status.mode} (${status.connected ? "serial OK" : "no serial"})` : "unknown"}
            </span>
          </div>
        </div>

        <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-4">
          <div className="mb-2 text-xs font-bold tracking-wider text-cyan-300">PAIRING</div>
          <PairingPanel readyState={pairingReady} />
        </div>

        <SerialPortPicker />

        <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-4">
          <div className="mb-2 text-xs font-bold tracking-wider text-cyan-300">CAMERA</div>
          <VideoPanel />
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-4">
            <div className="mb-2 text-xs font-bold tracking-wider text-cyan-300">VISION</div>
            <VisionPanel readyState={visionReady} />
          </div>
          <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-4">
            <div className="mb-2 text-xs font-bold tracking-wider text-cyan-300">AGENT</div>
            <AgentPanel readyState={agentReady} />
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <div className="space-y-4">
            <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
                <div className="text-xs font-bold tracking-wider text-cyan-300">DRIVE</div>
                <label className="flex items-center gap-2 text-xs text-cyan-600">
                  <span>max mm/s ({maxMmS})</span>
                  <input
                    type="range"
                    min={100}
                    max={500}
                    value={maxMmS}
                    onChange={(e) => setMaxMmS(Number(e.target.value))}
                  />
                </label>
              </div>
              <div className="flex justify-center">
                <Joystick
                  maxMmS={maxMmS}
                  disabled={hardwareDisabled}
                  onMove={(left, right) => {
                    sendControl({ type: "drive_direct", left, right });
                  }}
                />
              </div>
            </div>

            <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-4">
              <div className="mb-2 text-xs font-bold tracking-wider text-cyan-300">MOTORS</div>
              <MotorsBar disabled={hardwareDisabled} send={sendControl} />
            </div>
          </div>

          <div className="space-y-4">
            <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-4">
              <div className="mb-2 text-xs font-bold tracking-wider text-cyan-300">MODES</div>
              <ModeBar disabled={hardwareDisabled} send={sendControl} />
            </div>
            <SensorPanel data={sensor} />
          </div>
        </div>

        <div className="rounded-md border border-cyan-900/50 bg-gray-950/40 p-4">
          <div className="mb-2 text-xs font-bold tracking-wider text-cyan-300">CONSOLE</div>
          <Console disabled={hardwareDisabled} logs={logs} send={sendControl} onClear={clearLogs} />
        </div>
      </div>
    </div>
  );
}
