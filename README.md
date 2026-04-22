# roomba-vllm — Roomba test web controller (PC + USB-TTL)

Minimal stack to validate **Roomba Open Interface (OI)** over a **USB-TTL (5V)** adapter from a Windows PC: **FastAPI + WebSockets** backend and a **React** UI (joystick, sensors, motors, raw OI console).

This repo is structured so the same `roomba_driver` / `gateway` / `web` pieces can later move to Jetson without rework.

## Wiring (mini-DIN 7-pin)

**Do not** connect Roomba **VPWR** (~14–17V) to your USB-TTL or PC.

| USB-TTL | Roomba mini-DIN 7-pin |
|----------|------------------------|
| GND      | GND (pins 6/7)         |
| TX       | RX (pin 4, Roomba receives) |
| RX       | TX (pin 3, Roomba transmits) |

Set the USB-TTL jumper to **5V TTL** (not RS-232 ±12V, not 3.3V-only if it cannot tolerate Roomba TX).

## Quick start (Windows)

### 1) Python backend

Install [uv](https://github.com/astral-sh/uv) (recommended) or use your own venv + pip.

```powershell
cd roomba-vllm
copy .env.example .env
# Edit .env: set ROOMBA_SERIAL_PORT=COMx

uv sync
uv run python -m roomba_driver list-ports
uv run python -m roomba_driver beep
uv run uvicorn gateway.main:app --reload --host 127.0.0.1 --port 8000
```

For non-`--reload` runs (i.e. anything that opens a real V4L2 camera via the
perception subsystem), pass a finite graceful-shutdown timeout so SIGTERM
actually releases the camera even when a browser is still polling:

```powershell
uv run uvicorn gateway.main:app --host 127.0.0.1 --port 8000 \
    --timeout-graceful-shutdown 5
```

Without it uvicorn waits indefinitely for keep-alive HTTP connections to
drain and the lifespan teardown never runs.

### 2) Web UI

```powershell
cd web
npm install
npm run dev
```

Open `http://localhost:5173` (Vite proxies `/ws/*`, `/api/*`, and `/health` to `http://127.0.0.1:8000`).

### Serial port selection (web UI)

You can pick the COM port directly in the browser:

- Use the **SERIAL** panel: **REFRESH PORTS** → choose a port → **CONNECT**
- Optional **Save to .env** writes `ROOMBA_SERIAL_PORT` into the project `.env` (requires `.env` to exist)

REST endpoints (same origin via Vite proxy):

- `GET /api/serial/ports`
- `GET /api/serial/status`
- `POST /api/serial/connect` with JSON `{ "port": "COM5", "persist": false }`
- `POST /api/serial/disconnect`

### 3) Verification checklist

1. `list-ports` shows your USB-TTL COM port.
2. `beep` makes a short tone (proves TX path + SAFE mode).
3. `uv run python -m roomba_driver drive 120 120 1.5` moves forward briefly then stops.
4. `uv run python -m roomba_driver stream` prints JSON sensor lines; bump the bumper and watch flags change.
5. Web UI telemetry dot is green; battery voltage updates.
6. Joystick moves the robot; releasing stops (`drive_direct` zeros).

## Environment variables

See [.env.example](.env.example). Important:

- `ROOMBA_SERIAL_PORT` — required for auto-connect at gateway startup (optional for `list-ports` only).
- `ROOMBA_USE_DRIVE_PWM_OPCODE` — set `true` if your stack expects opcode **146** instead of **145** for differential drive (wesbos/ESP32 style).

## WebSocket protocol

- **`/ws/telemetry`** — JSON lines: `sensor`, `log`, `status`.
- **`/ws/control`** — JSON commands: `drive_direct`, `mode`, `motors`, `song`, `leds`, `request_sensors`, `raw_oi` (see `packages/shared/schemas/command.py`).

## HTTP

- `GET /health` — `{ ok, roomba_connected, mode }`

## Troubleshooting

- **No COM port**: reinstall USB-TTL driver (FTDI/CP2102/CH340).
- **Connect fails / timeout on sensors**: wrong port, wrong baud (must be **115200**), or TX/RX swapped.
- **Roomba doesn’t move on joystick**: try `ROOMBA_USE_DRIVE_PWM_OPCODE=true` or `FULL` mode (cliffs/wheeldrops can hold SAFE mode still).
- **Garbage sensor data**: stop any other app using the same COM port; power-cycle Roomba.

## License

MIT (project code). Roomba is a trademark of iRobot; this project is not affiliated.
