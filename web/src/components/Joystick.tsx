type Props = {
  size?: number;
  maxMmS: number;
  disabled?: boolean;
  onMove: (leftMmS: number, rightMmS: number) => void;
};

/**
 * Joystick math adapted from wesbos/roomba (circular clamp + differential drive).
 */
export function Joystick({ size = 280, maxMmS, disabled = false, onMove }: Props) {
  const k = size / 2;

  const handlePointer = (clientX: number, clientY: number, rect: DOMRect) => {
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    let x = clientX - cx;
    let y = clientY - cy;
    const len = Math.hypot(x, y);
    if (len > k && len > 0) {
      x = (x / len) * k;
      y = (y / len) * k;
    }
    const ge = Math.round((x / k) * 255);
    const m = Math.round((-y / k) * 255);
    const c = m + ge;
    const b = m - ge;
    const left255 = Math.max(-255, Math.min(255, b));
    const right255 = Math.max(-255, Math.min(255, c));
    const scale = maxMmS / 255;
    onMove(Math.round(left255 * scale), Math.round(right255 * scale));
  };

  return (
    <div
      className={`relative rounded-full touch-none select-none ${
        disabled ? "opacity-40 pointer-events-none" : ""
      }`}
      style={{ width: size, height: size, touchAction: "none" }}
      onPointerDown={(e) => {
        if (disabled) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        const r = e.currentTarget.getBoundingClientRect();
        handlePointer(e.clientX, e.clientY, r);
      }}
      onPointerMove={(e) => {
        if (disabled) return;
        if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
        const r = e.currentTarget.getBoundingClientRect();
        handlePointer(e.clientX, e.clientY, r);
      }}
      onPointerUp={(e) => {
        if (disabled) return;
        e.currentTarget.releasePointerCapture(e.pointerId);
        onMove(0, 0);
      }}
      onPointerCancel={(e) => {
        if (disabled) return;
        try {
          e.currentTarget.releasePointerCapture(e.pointerId);
        } catch {
          // ignore
        }
        onMove(0, 0);
      }}
    >
      <div className="absolute inset-0 rounded-full bg-gradient-to-br from-gray-700 to-gray-900 shadow-lg border border-cyan-500/30" />
      <div className="absolute inset-2 rounded-full bg-gradient-to-br from-gray-800 to-gray-900 shadow-[inset_0_1px_8px_rgba(0,0,0,0.6)]" />
      <div className="absolute inset-0 rounded-full pointer-events-none">
        <div className="absolute left-1/2 top-0 bottom-0 w-px bg-gradient-to-b from-transparent via-cyan-500/20 to-transparent -translate-x-1/2" />
        <div className="absolute top-1/2 left-0 right-0 h-px bg-gradient-to-r from-transparent via-cyan-500/20 to-transparent -translate-y-1/2" />
      </div>
      <div className="absolute left-1/2 top-1/2 w-4 h-4 -translate-x-1/2 -translate-y-1/2 rounded-full bg-cyan-400 shadow-[0_0_20px_rgba(34,211,238,0.8)]" />
    </div>
  );
}
