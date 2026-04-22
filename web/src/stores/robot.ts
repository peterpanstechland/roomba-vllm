import { create } from "zustand";

import type { SensorPacket0 } from "../types";

export type LogLine = { ts: number; level: string; msg: string };

type RobotState = {
  sensor: SensorPacket0 | null;
  status: { connected: boolean; mode: string } | null;
  logs: LogLine[];
  setSensor: (s: SensorPacket0) => void;
  setStatus: (s: { connected: boolean; mode: string }) => void;
  pushLog: (l: LogLine) => void;
  clearLogs: () => void;
};

export const useRobotStore = create<RobotState>((set) => ({
  sensor: null,
  status: null,
  logs: [],
  setSensor: (sensor) => set({ sensor }),
  setStatus: (status) => set({ status }),
  pushLog: (line) =>
    set((s) => ({
      logs: [...s.logs, line].slice(-500),
    })),
  clearLogs: () => set({ logs: [] }),
}));
