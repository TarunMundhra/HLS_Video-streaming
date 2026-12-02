"""Server-Sent Events (SSE) broadcaster for live job progress and telemetry."""

from __future__ import annotations

import asyncio
import json
from typing import AsyncGenerator, Dict, Set


class EventBroadcaster:
    """In-memory async broadcast manager for job events."""

    def __init__(self) -> None:
        self._listeners: Dict[str, Set[asyncio.Queue]] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, job_id: str) -> AsyncGenerator[dict, None]:
        """Subscribes an SSE connection to a specific job ID."""
        queue: asyncio.Queue = asyncio.Queue()
        async with self._lock:
            if job_id not in self._listeners:
                self._listeners[job_id] = set()
            self._listeners[job_id].add(queue)

        try:
            # Yield initial connection message
            yield {"event": "connected", "data": json.dumps({"job_id": job_id, "status": "listening"})}
            while True:
                message = await queue.get()
                yield message
                if message.get("event") in ("job_completed", "job_failed"):
                    break
        finally:
            async with self._lock:
                if job_id in self._listeners and queue in self._listeners[job_id]:
                    self._listeners[job_id].remove(queue)
                    if not self._listeners[job_id]:
                        del self._listeners[job_id]

    async def publish(self, job_id: str, event_type: str, data: dict) -> None:
        """Publishes an event to all subscribers of a job ID."""
        message = {"event": event_type, "data": json.dumps(data)}
        async with self._lock:
            queues = list(self._listeners.get(job_id, []))
        for q in queues:
            await q.put(message)


# Global broadcaster instance
events_hub = EventBroadcaster()
