import { useCallback, useEffect, useRef, useState } from "react";

type PeerStateLabel =
  | "idle"
  | "negotiating"
  | "connecting"
  | "connected"
  | "disconnected"
  | "failed"
  | "closed";

type CameraStatus = {
  enabled: boolean;
  started: boolean;
  kind: string;
  width: number;
  height: number;
  framerate: number;
  vlm_fps: number;
  peers: number;
  delivered: number;
  dropped: number;
};

type AnswerResponse = {
  sdp: string;
  type: string;
};

const STATUS_POLL_MS = 2000;

async function fetchStatus(): Promise<CameraStatus | null> {
  try {
    const r = await fetch("/api/webrtc/status");
    if (!r.ok) return null;
    return (await r.json()) as CameraStatus;
  } catch {
    return null;
  }
}

async function negotiate(pc: RTCPeerConnection): Promise<AnswerResponse> {
  pc.addTransceiver("video", { direction: "recvonly" });
  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);

  const resp = await fetch("/api/webrtc/offer", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      sdp: pc.localDescription?.sdp ?? "",
      type: pc.localDescription?.type ?? "offer",
    }),
  });
  if (!resp.ok) {
    throw new Error(`offer rejected: ${resp.status} ${await resp.text()}`);
  }
  return (await resp.json()) as AnswerResponse;
}

export function VideoPanel() {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const pcRef = useRef<RTCPeerConnection | null>(null);
  const [peerState, setPeerState] = useState<PeerStateLabel>("idle");
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<CameraStatus | null>(null);
  const [reconnectTick, setReconnectTick] = useState(0);

  const close = useCallback(() => {
    const pc = pcRef.current;
    if (pc) {
      try {
        pc.close();
      } catch {
        // ignore
      }
      pcRef.current = null;
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    setPeerState("negotiating");

    const pc = new RTCPeerConnection({ iceServers: [] });
    pcRef.current = pc;

    pc.addEventListener("track", (evt) => {
      if (cancelled) return;
      const stream = evt.streams[0];
      const vid = videoRef.current;
      if (vid && stream && vid.srcObject !== stream) {
        vid.srcObject = stream;
      }
    });

    pc.addEventListener("connectionstatechange", () => {
      if (cancelled) return;
      const state = pc.connectionState as PeerStateLabel;
      setPeerState(state);
    });

    (async () => {
      try {
        const ans = await negotiate(pc);
        if (cancelled) return;
        await pc.setRemoteDescription(new RTCSessionDescription({ sdp: ans.sdp, type: ans.type as RTCSdpType }));
      } catch (e) {
        if (cancelled) return;
        setError(e instanceof Error ? e.message : String(e));
        setPeerState("failed");
      }
    })();

    return () => {
      cancelled = true;
      close();
    };
  }, [close, reconnectTick]);

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      const s = await fetchStatus();
      if (alive) setStatus(s);
    };
    void tick();
    const id = window.setInterval(tick, STATUS_POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  const reconnect = () => setReconnectTick((n) => n + 1);

  const stateColor =
    peerState === "connected"
      ? "text-green-300"
      : peerState === "connecting" || peerState === "negotiating"
        ? "text-amber-300"
        : peerState === "failed" || peerState === "disconnected"
          ? "text-red-300"
          : "text-cyan-500";

  return (
    <div className="space-y-3">
      <div className="relative overflow-hidden rounded-md border border-cyan-900/50 bg-black/80">
        <video
          ref={videoRef}
          className="block aspect-video w-full bg-black object-contain"
          autoPlay
          playsInline
          muted
        />
        {peerState !== "connected" && (
          <div className="absolute inset-0 flex items-center justify-center bg-black/60 text-xs uppercase tracking-widest text-cyan-400">
            {peerState === "failed" ? "stream failed" : "connecting…"}
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 text-[11px] text-cyan-500">
        <div className="flex flex-wrap items-center gap-3">
          <span>
            peer: <span className={stateColor}>{peerState}</span>
          </span>
          {status && (
            <>
              <span>
                src: <span className="text-cyan-300">{status.kind}</span>
              </span>
              <span>
                {status.width}×{status.height}@{status.framerate}fps
              </span>
              <span>
                vlm: <span className="text-cyan-300">{status.vlm_fps.toFixed(1)} fps</span>
              </span>
              <span>
                peers: <span className="text-cyan-300">{status.peers}</span>
              </span>
              <span>
                delivered: <span className="text-cyan-300">{status.delivered}</span>
              </span>
              <span>
                dropped: <span className="text-cyan-300">{status.dropped}</span>
              </span>
            </>
          )}
        </div>
        <button
          type="button"
          className="rounded border border-cyan-700/60 px-2 py-0.5 text-cyan-300 transition hover:bg-cyan-900/40 disabled:cursor-not-allowed disabled:opacity-50"
          onClick={reconnect}
          disabled={peerState === "negotiating" || peerState === "connecting"}
        >
          reconnect
        </button>
      </div>

      {error && (
        <div className="rounded border border-red-700/40 bg-red-900/20 px-2 py-1 text-[11px] text-red-300">
          {error}
        </div>
      )}
    </div>
  );
}
