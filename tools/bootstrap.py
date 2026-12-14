#!/usr/bin/env python3
"""One entry point for every platform: creates the venv, installs, then runs.

The .bat files are three lines that call this, so the logic that can actually be
tested lives here instead of in cmd.exe syntax.

    python tools/bootstrap.py demo     # full demo: broker + backend + both simulators
    python tools/bootstrap.py server   # broker + backend only (hardware day)
    python tools/bootstrap.py test     # run the test suite

Flags: --speed N (demo time compression), --port N, --broker-port N, --keep
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv"
MIN_PY = (3, 9)


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def in_venv() -> bool:
    try:
        return Path(sys.executable).resolve() == venv_python().resolve()
    except OSError:
        return False


def ensure_venv() -> None:
    if sys.version_info < MIN_PY:
        sys.exit(f"Python {MIN_PY[0]}.{MIN_PY[1]}+ is required, this is {sys.version.split()[0]}")
    if not venv_python().exists():
        print(f"creating {VENV.name} (one time) ...", flush=True)
        r = subprocess.run([sys.executable, "-m", "venv", str(VENV)])
        if r.returncode != 0 or not venv_python().exists():
            sys.exit("could not create the virtual environment; is python3-venv installed?")
    print("installing requirements (quiet, ~20 s the first time) ...", flush=True)
    r = subprocess.run([str(venv_python()), "-m", "pip", "install", "-q", "--upgrade", "pip"])
    r = subprocess.run([str(venv_python()), "-m", "pip", "install", "-q", "-r",
                        str(ROOT / "requirements.txt")])
    if r.returncode != 0:
        sys.exit("pip install failed — scroll up for the first error line")


def port_free(port: int) -> bool:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick(base: int, label: str) -> int:
    for p in range(base, base + 20):
        if port_free(p):
            if p != base:
                print(f"port {base} is busy ({label}), using {p}", flush=True)
            return p
    sys.exit(f"no free port near {base} for {label}")


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["demo", "server", "test", "setup"])
    ap.add_argument("--speed", type=float, default=20.0)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--broker-port", type=int, default=0)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    if args.mode == "setup" or not in_venv():
        ensure_venv()
        if args.mode == "setup":
            print("environment ready: " + str(venv_python()))
            return 0
        cmd = [str(venv_python()), str(Path(__file__).resolve()), *sys.argv[1:]]
        return subprocess.run(cmd).returncode

    if args.mode == "test":
        return subprocess.run([sys.executable, "-m", "pytest", "tests/", "-q"], cwd=str(ROOT)).returncode

    port = args.port or pick(8080, "api")
    bport = args.broker_port or pick(1883, "mqtt broker")
    if args.mode == "demo":
        cmd = [sys.executable, "demo.py", "--speed", str(args.speed),
               "--port", str(port), "--broker-port", str(bport)]
        if args.keep:
            cmd.append("--keep")
        return subprocess.run(cmd, cwd=str(ROOT)).returncode

    # server mode: broker + backend, nothing simulated
    env = {**os.environ, "SM_PORT": str(port), "SM_MQTT_PORT": str(bport),
           "SM_MQTT_HOST": "127.0.0.1"}
    ip = lan_ip()
    print("=" * 60)
    print(" Study Mate: broker + backend")
    print(f" give the ESP32 team:  {ip}:{bport}")
    print(f" dashboard:            http://127.0.0.1:{port}/")
    print(f" api docs:             http://127.0.0.1:{port}/docs")
    print(f" device check:         python tools/check_device.py --broker {ip} --port {bport}")
    print("=" * 60, flush=True)
    broker = subprocess.Popen([sys.executable, "tools/run_broker.py", "--port", str(bport)],
                              cwd=str(ROOT))
    try:
        import time
        time.sleep(2)
        return subprocess.run([sys.executable, "-m", "studymate"], cwd=str(ROOT), env=env).returncode
    except KeyboardInterrupt:
        return 0
    finally:
        broker.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
