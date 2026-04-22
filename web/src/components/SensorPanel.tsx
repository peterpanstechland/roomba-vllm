import type { SensorPacket0 } from "../types";

function chargingLabel(state: number): string {
  switch (state) {
    case 0:
      return "Not charging";
    case 1:
      return "Reconditioning";
    case 2:
      return "Full charging";
    case 3:
      return "Trickle charging";
    case 4:
      return "Waiting";
    case 5:
      return "Charging fault";
    default:
      return "Unknown";
  }
}

export function SensorPanel({ data }: { data: SensorPacket0 | null }) {
  if (!data) {
    return (
      <div className="rounded-md border border-cyan-900/50 bg-gray-900/50 p-4 text-center font-mono text-sm text-cyan-500/60">
        NO SENSOR DATA
      </div>
    );
  }

  const cap = data.battery.capacity_mah;
  const lvl = data.battery.level_mah;
  const pct = cap > 0 ? Math.round((lvl / cap) * 100) : 0;

  return (
    <div className="grid grid-cols-1 gap-4 font-mono md:grid-cols-3">
      <div className="rounded-md border border-cyan-900/50 bg-gray-900/50 p-4">
        <h3 className="mb-2 text-xs font-bold tracking-wider text-cyan-300">CONTACT</h3>
        <div className="grid grid-cols-2 gap-2 text-sm">
          <div className={data.bump.left ? "text-red-400" : "text-cyan-600"}>Bump L: {data.bump.left ? "Hit" : "Clear"}</div>
          <div className={data.bump.right ? "text-red-400" : "text-cyan-600"}>Bump R: {data.bump.right ? "Hit" : "Clear"}</div>
          <div className={data.wheeldrop.left ? "text-red-400" : "text-cyan-600"}>Wheeldrop L: {data.wheeldrop.left ? "Lifted" : "Down"}</div>
          <div className={data.wheeldrop.right ? "text-red-400" : "text-cyan-600"}>Wheeldrop R: {data.wheeldrop.right ? "Lifted" : "Down"}</div>
          <div className={`col-span-2 ${data.wheeldrop.caster ? "text-red-400" : "text-cyan-600"}`}>
            Caster: {data.wheeldrop.caster ? "Lifted" : "Down"}
          </div>
        </div>
      </div>

      <div className="rounded-md border border-cyan-900/50 bg-gray-900/50 p-4">
        <h3 className="mb-2 text-xs font-bold tracking-wider text-cyan-300">SURFACE</h3>
        <div className="space-y-2 text-sm">
          <div className={data.wall ? "text-blue-300" : "text-cyan-600"}>Wall: {data.wall ? "Yes" : "No"}</div>
          <div className={data.virtual_wall ? "text-blue-300" : "text-cyan-600"}>Virtual wall: {data.virtual_wall ? "Yes" : "No"}</div>
          <div className="mt-2 text-xs font-semibold text-cyan-300">CLIFF</div>
          <div className="grid grid-cols-2 gap-2">
            {(["s0", "s1", "s2", "s3"] as const).map((k) => (
              <div key={k} className={data.cliff[k] ? "text-red-400" : "text-cyan-600"}>
                {k.toUpperCase()}: {data.cliff[k] ? "Cliff" : "Safe"}
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="rounded-md border border-cyan-900/50 bg-gray-900/50 p-4">
        <h3 className="mb-2 text-xs font-bold tracking-wider text-cyan-300">BATTERY</h3>
        <div className="mb-2 h-2 overflow-hidden rounded-full bg-gray-700">
          <div
            className="h-full bg-gradient-to-r from-green-500 to-green-400 transition-all"
            style={{ width: `${pct}%` }}
          />
        </div>
        <div className="grid grid-cols-2 gap-2 text-sm text-cyan-600">
          <div>Level: {pct}%</div>
          <div>V: {(data.battery.voltage_mv / 1000).toFixed(2)}V</div>
          <div>I: {data.battery.current_ma}mA</div>
          <div>Temp: {data.battery.temp_c}°C</div>
        </div>
        <div className="mt-2 text-sm text-cyan-500">State: {chargingLabel(data.battery.charging_state)}</div>
        <div className="mt-2 text-xs text-cyan-700">
          distance_mm: {data.distance_mm} angle_deg: {data.angle_deg}
        </div>
      </div>
    </div>
  );
}
