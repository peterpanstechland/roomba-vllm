type Props = {
  disabled?: boolean;
  send: (msg: Record<string, unknown>) => void;
};

export function ModeBar({ disabled = false, send }: Props) {
  const btn =
    "rounded-md px-3 py-2 text-xs font-bold transition-colors disabled:cursor-not-allowed disabled:opacity-40";

  return (
    <div className="flex flex-wrap gap-2">
      <button
        type="button"
        disabled={disabled}
        className={`${btn} bg-emerald-500 text-gray-900 hover:bg-emerald-400`}
        onClick={() => send({ type: "mode", mode: "start" })}
      >
        START
      </button>
      <button
        type="button"
        disabled={disabled}
        className={`${btn} bg-yellow-500 text-gray-900 hover:bg-yellow-400`}
        onClick={() => send({ type: "mode", mode: "safe" })}
      >
        SAFE
      </button>
      <button
        type="button"
        disabled={disabled}
        className={`${btn} bg-orange-500 text-gray-900 hover:bg-orange-400`}
        onClick={() => send({ type: "mode", mode: "full" })}
      >
        FULL
      </button>
      <button
        type="button"
        disabled={disabled}
        className={`${btn} bg-indigo-500 text-gray-900 hover:bg-indigo-400`}
        onClick={() => send({ type: "request_sensors", packet_id: 0 })}
      >
        REQUEST SENSORS
      </button>
      <button
        type="button"
        disabled={disabled}
        className={`${btn} bg-fuchsia-500 text-gray-900 hover:bg-fuchsia-400`}
        onClick={() => {
          send({ type: "raw_oi", bytes: [140, 1, 2, 72, 16, 84, 16] });
          window.setTimeout(() => send({ type: "raw_oi", bytes: [141, 1] }), 50);
        }}
      >
        HONK
      </button>
      <button
        type="button"
        disabled={disabled}
        className={`${btn} bg-red-500 text-gray-900 hover:bg-red-400`}
        onClick={() => send({ type: "mode", mode: "stop" })}
      >
        STOP
      </button>
      <button
        type="button"
        disabled={disabled}
        className={`${btn} bg-red-700 text-gray-100 hover:bg-red-600`}
        onClick={() => send({ type: "mode", mode: "reboot" })}
      >
        REBOOT
      </button>
    </div>
  );
}
