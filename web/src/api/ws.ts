export function wsUrl(path: "/ws/control" | "/ws/telemetry"): string {
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${window.location.host}${path}`;
}
