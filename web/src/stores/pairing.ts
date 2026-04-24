import { create } from "zustand";

import type { PairingEvent, PairingStatus } from "../types";

const MAX_LOGS = 32;

export type PairingLogEntry = {
  ts: number;
  level: "info" | "warn" | "error";
  message: string;
};

type PairingState = {
  status: PairingStatus;
  logs: PairingLogEntry[];
  ingest: (msg: PairingEvent) => void;
  clearLogs: () => void;
};

const initialStatus: PairingStatus = {
  type: "status",
  state: "idle",
  sessionId: null,
  startedAt: null,
  expiresAt: null,
  jobId: null,
  error: null,
  result: null,
};

export const usePairingStore = create<PairingState>((set) => ({
  status: initialStatus,
  logs: [],
  clearLogs: () => set({ logs: [] }),
  ingest: (msg) => {
    if (msg.type === "status") {
      set({ status: msg });
      return;
    }
    if (msg.type === "log") {
      set((s) => {
        const next = s.logs.concat({ ts: msg.ts, level: msg.level, message: msg.message });
        if (next.length > MAX_LOGS) {
          next.splice(0, next.length - MAX_LOGS);
        }
        return { logs: next };
      });
    }
  },
}));
