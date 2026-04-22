import { create } from "zustand";

import type {
  AgentEvent,
  AgentStepDone,
  AgentStepFailed,
  AgentStepStarted,
  AgentToolCall,
} from "../types";

const MAX_STEPS = 32;

export type AgentStep = {
  stepId: number;
  startedAt: number;
  trigger: AgentStepStarted["trigger"];
  attempts: number;
  frameLabel: string | null;
  toolCalls: AgentToolCall[];
  done: AgentStepDone | null;
  failed: AgentStepFailed | null;
};

type AgentState = {
  steps: AgentStep[];
  triggering: boolean;
  setTriggering: (v: boolean) => void;
  ingest: (event: AgentEvent) => void;
  reset: () => void;
};

function upsert(steps: AgentStep[], stepId: number, mut: (s: AgentStep) => AgentStep): AgentStep[] {
  const idx = steps.findIndex((s) => s.stepId === stepId);
  if (idx === -1) {
    return steps;
  }
  const next = steps.slice();
  next[idx] = mut(next[idx]);
  return next;
}

export const useAgentStore = create<AgentState>((set) => ({
  steps: [],
  triggering: false,
  setTriggering: (v) => set({ triggering: v }),
  reset: () => set({ steps: [], triggering: false }),
  ingest: (event) => {
    switch (event.type) {
      case "step_started": {
        set((s) => {
          const existing = s.steps.find((x) => x.stepId === event.step_id);
          if (existing) {
            return {
              steps: upsert(s.steps, event.step_id, (st) => ({
                ...st,
                attempts: event.attempt,
                trigger: event.trigger,
                frameLabel: event.frame_label,
              })),
            };
          }
          const fresh: AgentStep = {
            stepId: event.step_id,
            startedAt: event.ts,
            trigger: event.trigger,
            attempts: event.attempt,
            frameLabel: event.frame_label,
            toolCalls: [],
            done: null,
            failed: null,
          };
          const steps = [fresh, ...s.steps].slice(0, MAX_STEPS);
          return { steps };
        });
        return;
      }
      case "tool_call":
        set((s) => ({
          steps: upsert(s.steps, event.step_id, (st) => ({
            ...st,
            toolCalls: st.toolCalls.concat(event),
          })),
        }));
        return;
      case "step_done":
        set((s) => ({
          steps: upsert(s.steps, event.step_id, (st) => ({ ...st, done: event })),
          triggering: false,
        }));
        return;
      case "step_failed":
        set((s) => ({
          steps: upsert(s.steps, event.step_id, (st) => ({ ...st, failed: event })),
          triggering: false,
        }));
        return;
    }
  },
}));
