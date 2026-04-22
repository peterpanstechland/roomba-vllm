import { create } from "zustand";

import type { VisionMsg, VisionObservation, VisionStats } from "../types";

const MAX_CHUNKS = 4096;

export type VisionChunk = { text: string; reasoning: boolean };

type CurrentInference = {
  inferenceId: number;
  frameId: number;
  frameLabel: string | null;
  chunks: VisionChunk[];
  startedAt: number;
};

type VisionState = {
  stats: VisionStats | null;
  current: CurrentInference | null;
  lastObservation: VisionObservation | null;
  ingest: (msg: VisionMsg) => void;
  reset: () => void;
};

export const useVisionStore = create<VisionState>((set) => ({
  stats: null,
  current: null,
  lastObservation: null,
  reset: () => set({ stats: null, current: null, lastObservation: null }),
  ingest: (msg) => {
    switch (msg.type) {
      case "stats":
        set({ stats: msg });
        return;
      case "started":
        set({
          current: {
            inferenceId: msg.inference_id,
            frameId: msg.frame_id,
            frameLabel: msg.frame_label,
            chunks: [],
            startedAt: performance.now() / 1000,
          },
        });
        return;
      case "token":
        set((s) => {
          if (!s.current || s.current.inferenceId !== msg.inference_id) {
            return s;
          }
          const chunks = s.current.chunks.concat({
            text: msg.text,
            reasoning: msg.is_reasoning,
          });
          if (chunks.length > MAX_CHUNKS) {
            chunks.splice(0, chunks.length - MAX_CHUNKS);
          }
          return { current: { ...s.current, chunks } };
        });
        return;
      case "observation":
        set((s) => ({
          lastObservation: msg,
          current:
            s.current && s.current.inferenceId === msg.inference_id ? null : s.current,
        }));
        return;
    }
  },
}));
