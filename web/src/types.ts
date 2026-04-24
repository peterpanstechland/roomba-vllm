export type SensorPacket0 = {
  bump: { left: boolean; right: boolean };
  wheeldrop: { left: boolean; right: boolean; caster: boolean };
  wall: boolean;
  cliff: { s0: boolean; s1: boolean; s2: boolean; s3: boolean };
  virtual_wall: boolean;
  overcurrent: {
    side_brush: boolean;
    vacuum: boolean;
    main_brush: boolean;
    drive_right: boolean;
    drive_left: boolean;
  };
  dirt: { left: number; right: number };
  remote: number;
  buttons: { max: boolean; clean: boolean; spot: boolean; power: boolean };
  distance_mm: number;
  angle_deg: number;
  battery: {
    charging_state: number;
    voltage_mv: number;
    current_ma: number;
    temp_c: number;
    level_mah: number;
    capacity_mah: number;
  };
};

export type TelemetryMsg =
  | { type: "sensor"; ts: number; data: SensorPacket0 }
  | { type: "log"; ts: number; level: string; msg: string }
  | { type: "status"; ts?: number; connected: boolean; mode: string }
  | { type: "error"; msg: string }
  | { type: "ack"; ok: boolean };

export type VisionToken = {
  type: "token";
  inference_id: number;
  text: string;
  is_reasoning: boolean;
};

export type VisionInferenceStarted = {
  type: "started";
  inference_id: number;
  frame_id: number;
  frame_label: string | null;
};

export type VisionObservation = {
  type: "observation";
  inference_id: number;
  frame_id: number;
  model: string;
  text: string;
  reasoning_text: string;
  first_token_latency_s: number | null;
  total_latency_s: number;
  chunk_count: number;
  finish_reason: string | null;
};

export type VisionStats = {
  type: "stats";
  submitted: number;
  processed: number;
  dropped: number;
  failed: number;
  drop_rate: number;
  in_flight: boolean;
  last_first_token_latency_s: number | null;
  last_total_latency_s: number | null;
  fps_target: number;
  source_kind: string;
};

export type VisionMsg =
  | VisionToken
  | VisionInferenceStarted
  | VisionObservation
  | VisionStats;

export type AgentStepStarted = {
  type: "step_started";
  step_id: number;
  ts: number;
  frame_id: number | null;
  frame_label: string | null;
  trigger: "manual" | "periodic";
  attempt: number;
};

export type AgentToolCall = {
  type: "tool_call";
  step_id: number;
  ts: number;
  name: string;
  arguments: Record<string, unknown>;
  valid: boolean;
  validation_error: string | null;
  parse_error: string | null;
};

export type AgentStepDone = {
  type: "step_done";
  step_id: number;
  ts: number;
  duration_s: number;
  model: string;
  attempts: number;
  tool_call_count: number;
  valid_tool_call_count: number;
  finish_reason: string | null;
  ok: boolean;
};

export type AgentStepFailed = {
  type: "step_failed";
  step_id: number;
  ts: number;
  duration_s: number;
  error: string;
};

export type AgentEvent =
  | AgentStepStarted
  | AgentToolCall
  | AgentStepDone
  | AgentStepFailed;

export type PairingState =
  | "idle"
  | "scanning"
  | "enrolling"
  | "success"
  | "failed";

export type PairingErrorCode =
  | "QR_NOT_JSON"
  | "QR_PROTOCOL_TOO_NEW"
  | "QR_FIELD_MISSING"
  | "QR_EXPIRED"
  | "DEVICE_RUNTIME_UNREACHABLE"
  | "DEVICE_RUNTIME_REJECTED"
  | "ENROLL_TIMEOUT"
  | "BASE_URL_UNKNOWN"
  | "FINGERPRINT_UNKNOWN"
  | "ENROLL_REJECTED"
  | "CONFIG_WRITE_FAILED"
  | "CONFIG_INVALID"
  | "UNEXPECTED_ERROR"
  | "SESSION_EXPIRED"
  | "SESSION_CANCELLED";

export type PairingErrorPayload = {
  code: PairingErrorCode;
  message: string;
};

export type PairingSuccessPayload = {
  deviceId: string;
  familyId: string;
  mqttBrokerUrl: string | null;
  mqttClientId: string | null;
  restartScheduled: boolean;
};

export type PairingStatus = {
  type: "status";
  state: PairingState;
  sessionId: string | null;
  startedAt: number | null;
  expiresAt: number | null;
  jobId: string | null;
  error: PairingErrorPayload | null;
  result: PairingSuccessPayload | null;
};

export type PairingLog = {
  type: "log";
  ts: number;
  level: "info" | "warn" | "error";
  message: string;
};

export type PairingEvent = PairingStatus | PairingLog;
