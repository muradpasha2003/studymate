"""WebSocket fan-out. One queue per connection so a slow dashboard cannot block the engine."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

log = logging.getLogger("studymate.hub")


class LiveHub:
    def __init__(self) -> None:
        self._conns: dict[str, set[asyncio.Queue]] = {}

    def register(self, student_id: str | None) -> asyncio.Queue:
        key = student_id or "*"
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._conns.setdefault(key, set()).add(q)
        return q

    def unregister(self, student_id: str | None, q: asyncio.Queue) -> None:
        key = student_id or "*"
        conns = self._conns.get(key)
        if conns:
            conns.discard(q)
            if not conns:
                self._conns.pop(key, None)

    def broadcast(self, student_id: str | None, msg: dict[str, Any]) -> None:
        for key in {student_id or "*", "*"}:
            for q in list(self._conns.get(key, ())):
                try:
                    q.put_nowait(msg)
                except asyncio.QueueFull:
                    log.warning("dropping ws message for %s (queue full)", key)

    @property
    def count(self) -> int:
        return sum(len(v) for v in self._conns.values())
