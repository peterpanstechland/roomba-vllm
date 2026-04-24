type WsPath =
  | "/ws/control"
  | "/ws/telemetry"
  | "/ws/vision/stream"
  | "/ws/agent/events"
  | "/ws/pair/events";

export function wsUrl(path: WsPath): string {
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${window.location.host}${path}`;
}
