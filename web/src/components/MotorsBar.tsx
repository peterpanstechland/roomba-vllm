import { useState } from "react";

type Props = {
  disabled?: boolean;
  send: (msg: Record<string, unknown>) => void;
};

type MotorBits = {
  sideBrush: boolean;
  vacuum: boolean;
  mainBrush: boolean;
  sideBrushDir: boolean;
  mainBrushDir: boolean;
};

function bitmask(m: MotorBits): number {
  let b = 0;
  if (m.sideBrush) b |= 1;
  if (m.vacuum) b |= 2;
  if (m.mainBrush) b |= 4;
  if (m.sideBrushDir) b |= 8;
  if (m.mainBrushDir) b |= 16;
  return b;
}

export function MotorsBar({ disabled = false, send }: Props) {
  const [m, setM] = useState<MotorBits>({
    sideBrush: false,
    vacuum: false,
    mainBrush: false,
    sideBrushDir: false,
    mainBrushDir: false,
  });

  const push = (next: MotorBits) => {
    setM(next);
    send({
      type: "motors",
      side_brush: next.sideBrush,
      vacuum: next.vacuum,
      main_brush: next.mainBrush,
      side_brush_ccw: next.sideBrushDir,
      main_brush_ccw: next.mainBrushDir,
    });
  };

  const chip = `rounded-md px-3 py-2 text-xs font-bold transition-colors disabled:opacity-40 ${
    disabled ? "cursor-not-allowed" : "cursor-pointer"
  }`;

  return (
    <div className="flex flex-wrap items-center gap-2">
      {(
        [
          ["SIDE", "sideBrush"] as const,
          ["VAC", "vacuum"] as const,
          ["MAIN", "mainBrush"] as const,
        ] as const
      ).map(([label, key]) => (
        <label key={key} className={`${chip} ${m[key] ? "bg-green-500 text-gray-900" : "bg-gray-800 text-gray-200"}`}>
          <input
            type="checkbox"
            className="sr-only"
            disabled={disabled}
            checked={m[key]}
            onChange={(e) => push({ ...m, [key]: e.target.checked })}
          />
          <span>{label}</span>
        </label>
      ))}
      <label className={`${chip} ${m.sideBrushDir ? "bg-blue-500 text-gray-900" : "bg-gray-800 text-gray-200"}`}>
        <input
          type="checkbox"
          className="sr-only"
          disabled={disabled}
          checked={m.sideBrushDir}
          onChange={(e) => push({ ...m, sideBrushDir: e.target.checked })}
        />
        <span>↺S</span>
      </label>
      <label className={`${chip} ${m.mainBrushDir ? "bg-blue-500 text-gray-900" : "bg-gray-800 text-gray-200"}`}>
        <input
          type="checkbox"
          className="sr-only"
          disabled={disabled}
          checked={m.mainBrushDir}
          onChange={(e) => push({ ...m, mainBrushDir: e.target.checked })}
        />
        <span>↺M</span>
      </label>
      <button
        type="button"
        disabled={disabled}
        className="rounded-md bg-gray-800 px-3 py-2 text-xs font-bold text-cyan-200 hover:bg-gray-700 disabled:opacity-40"
        onClick={() => {
          const off: MotorBits = {
            sideBrush: false,
            vacuum: false,
            mainBrush: false,
            sideBrushDir: false,
            mainBrushDir: false,
          };
          push(off);
        }}
      >
        MOTORS OFF
      </button>
      <span className="font-mono text-xs text-cyan-700">OI bitmask: {bitmask(m)}</span>
    </div>
  );
}
