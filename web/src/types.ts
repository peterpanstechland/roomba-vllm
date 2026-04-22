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
