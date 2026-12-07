"""Single-reader camera acquisition with versioned, immutable frames."""

from collections import deque
from dataclasses import dataclass
import threading
import time
import uuid
from typing import Any, Callable

import numpy as np


@dataclass(frozen=True)
class FramePacket:
    frame_id: str
    sequence: int
    captured_at: float
    image: np.ndarray
    metadata: dict[str, Any]


class _CaptureJob:
    def __init__(self, capture: Callable[[], tuple[np.ndarray, dict[str, Any]]]):
        self.capture = capture
        self.done = threading.Event()
        self.packet: FramePacket | None = None
        self.error: BaseException | None = None


class FrameAcquisition:
    """Own frame reads; measurements take priority over the live preview."""

    def __init__(
        self,
        read_preview: Callable[[], tuple[np.ndarray | None, dict[str, Any]]],
        name: str,
    ) -> None:
        self._read_preview = read_preview
        self._name = name
        self._session_id = uuid.uuid4().hex
        self._condition = threading.Condition()
        self._jobs: deque[_CaptureJob] = deque()
        self._latest: FramePacket | None = None
        self._sequence = 0
        self._stopping = False
        self._measurement_active = False
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    @property
    def sequence(self) -> int:
        with self._condition:
            return self._sequence

    @property
    def measurement_active(self) -> bool:
        with self._condition:
            return self._measurement_active or bool(self._jobs)

    def latest_after(self, sequence: int, timeout: float) -> FramePacket | None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            while not self._stopping:
                packet = self._latest
                if packet is not None and packet.sequence > sequence:
                    return packet
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
        return None

    def capture_fresh(
        self,
        capture: Callable[[], tuple[np.ndarray, dict[str, Any]]],
        timeout: float,
    ) -> FramePacket:
        job = _CaptureJob(capture)
        with self._condition:
            if self._stopping:
                raise RuntimeError("Camera acquisition has stopped")
            self._jobs.append(job)
            self._condition.notify_all()
        if not job.done.wait(max(0.0, timeout)):
            raise TimeoutError("Timed out waiting for the camera acquisition thread")
        if job.error is not None:
            raise job.error
        assert job.packet is not None
        return job.packet

    def stop(self, timeout: float = 5.0) -> None:
        with self._condition:
            self._stopping = True
            self._condition.notify_all()
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive():
                raise TimeoutError("Camera acquisition thread did not stop")

    def _publish(self, image: np.ndarray, metadata: dict[str, Any]) -> FramePacket:
        owned = np.array(image, copy=True)
        owned.setflags(write=False)
        with self._condition:
            self._sequence += 1
            packet = FramePacket(
                frame_id=f"{self._session_id}:{self._sequence}",
                sequence=self._sequence,
                captured_at=time.time(),
                image=owned,
                metadata=dict(metadata),
            )
            self._latest = packet
            self._condition.notify_all()
            return packet

    def _run(self) -> None:
        while True:
            with self._condition:
                if self._stopping:
                    for job in self._jobs:
                        job.error = RuntimeError("Camera acquisition stopped before capture")
                        job.done.set()
                    self._jobs.clear()
                    return
                job = self._jobs.popleft() if self._jobs else None
                self._measurement_active = job is not None
            if job is not None:
                try:
                    image, metadata = job.capture()
                    if image is None or not getattr(image, "size", 0):
                        raise RuntimeError("Fresh camera acquisition returned no image")
                    job.packet = self._publish(image, metadata)
                except BaseException as exc:
                    job.error = exc
                finally:
                    with self._condition:
                        self._measurement_active = False
                        self._condition.notify_all()
                    job.done.set()
                continue
            try:
                image, metadata = self._read_preview()
                if image is not None and getattr(image, "size", 0):
                    self._publish(image, metadata)
                else:
                    time.sleep(0.05)
            except Exception:
                # Device failure is surfaced by explicit capture requests; the
                # preview may recover after a transient read timeout.
                time.sleep(0.05)
