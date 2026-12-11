#!/usr/bin/env python3
"""Embedded MQTT broker for demos — no Mosquitto install needed.

    python tools/run_broker.py --port 1883

On the real hardware day, replace this with Mosquitto; the contract does not care
which broker it is.
"""
from __future__ import annotations

import argparse
import asyncio
import logging

from amqtt.broker import Broker

CONFIG = {
    "listeners": {"default": {"type": "tcp", "bind": "0.0.0.0:1883", "max_connections": 100}},
    "sys_interval": 0,
    "auth": {"allow-anonymous": True, "plugins": ["auth_anonymous"]},
    "topic-check": {"enabled": False},
}


async def run(port: int) -> None:
    config = {**CONFIG, "listeners": {"default": {**CONFIG["listeners"]["default"],
                                                  "bind": f"0.0.0.0:{port}"}}}
    broker = Broker(config)
    await broker.start()
    print(f"mqtt broker listening on 0.0.0.0:{port} (anonymous)", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await broker.shutdown()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING)
    try:
        asyncio.run(run(args.port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
