"""Publish completed image files independently of live camera frames."""

from collections import deque
import os
from pathlib import Path
import threading
import time
import uuid

import cv2
import numpy as np


class CaptureEvents:
    def __init__(self, capacity: int = 2048) -> None:
        self._condition = threading.Condition()
        self._events: deque[dict] = deque(maxlen=capacity)
        self._sequence = 0

    def publish(self, path: Path, frame_id: str | None, metadata: dict) -> dict:
        with self._condition:
            self._sequence += 1
            event = {
                "capture_id": uuid.uuid4().hex,
                "sequence": self._sequence,
                "frame_id": frame_id,
                "path": str(path),
                "bytes": path.stat().st_size,
                "committed_at": time.time(),
                "metadata": dict(metadata),
            }
            self._events.append(event)
            self._condition.notify_all()
            return dict(event)

    def after(self, sequence: int, timeout: float = 0.0) -> dict:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            while self._sequence <= sequence:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            return {
                "sequence": self._sequence,
                "events": [dict(event) for event in self._events if event["sequence"] > sequence],
            }


def save_image_atomic(
    path: str | Path,
    image: np.ndarray,
    events: CaptureEvents,
    *,
    frame_id: str | None = None,
    metadata: dict | None = None,
) -> dict:
    """Expose the final path and event only after OpenCV has finished writing."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.stem}.{uuid.uuid4().hex}.tmp{target.suffix}")
    try:
        if not cv2.imwrite(str(temporary), image):
            raise RuntimeError(f"cv2.imwrite returned false for {target}")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return events.publish(target, frame_id, metadata or {})
