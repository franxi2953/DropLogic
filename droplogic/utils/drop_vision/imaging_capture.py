"""
Shared imaging capture utilities for drop_vision workflows.

This module centralizes microscope/camera capture behavior used by condensate
analysis and protocol imaging, including channel configuration, warmup/discard,
and retry/valid-frame logic.
"""

import time
from typing import Optional

import numpy as np


def _get_streamer(system):
    if hasattr(system, "visualizers") and hasattr(system.visualizers, "streamer"):
        return system.visualizers.streamer
    return None


def _ensure_streamer_started(streamer, frame_wait: float = 0.2) -> None:
    if streamer is None:
        return
    if hasattr(streamer, "capture_thread"):
        th = streamer.capture_thread
        if th is None or not th.is_alive():
            streamer.start()
            time.sleep(frame_wait)


def _capture_direct_frame(system) -> Optional[np.ndarray]:
    """Fallback frame capture directly from microscope/camera modules."""
    for dev_name in ("microscope", "camera"):
        dev = getattr(system, dev_name, None)
        if dev is None:
            continue
        try:
            if hasattr(dev, "capture_image"):
                frame = dev.capture_image()
            elif hasattr(dev, "capture_frame"):
                frame = dev.capture_frame()
            else:
                frame = None
            if frame is not None and getattr(frame, "size", 0) > 0:
                return frame
        except Exception:
            continue
    return None


def _set_light_master(system, on: bool) -> bool:
    """Best-effort master light switch for systems that expose one."""
    try:
        update_state = getattr(system, "update_state", None)
        if update_state is not None:
            update_state("light_settings.light_on", bool(on))
        else:
            light = getattr(system, "light", None)
            if light is None or not hasattr(light, "switch_light"):
                return False
            light.switch_light(bool(on))
        return True
    except Exception:
        return False


def _wait_for_hardware_queue(
    system,
    timeout: float = 10.0,
    poll: float = 0.05,
    started_at=None,
) -> bool:
    """Wait until queued hardware commands have had time to land."""
    get_queue_status = getattr(system, "get_queue_status", None)
    if get_queue_status is None:
        time.sleep(min(max(timeout, 0.0), 0.2))
        return True

    deadline = time.monotonic() + max(0.0, float(timeout))
    started_at = time.time() if started_at is None else started_at
    while True:
        try:
            status = get_queue_status()
            pending = 0
            for item in status.values():
                if isinstance(item, dict):
                    pending += int(item.get("unfinished_tasks", item.get("queue_size", 0)) or 0)
                    last_error = item.get("last_command_error")
                    if (
                        isinstance(last_error, dict)
                        and (
                            last_error.get("processed_at") is None
                            or float(last_error.get("processed_at")) >= started_at
                        )
                    ):
                        return False
            if pending <= 0:
                return True
        except Exception:
            time.sleep(min(max(timeout, 0.0), 0.2))
            return False

        if time.monotonic() >= deadline:
            return False
        time.sleep(max(0.01, float(poll)))


def _grab_valid_frame_from_streamer(streamer, mode: str = "brightfield") -> Optional[np.ndarray]:
    if streamer is None or not hasattr(streamer, "get_raw_frame"):
        return None

    frame = streamer.get_raw_frame()
    if frame is None:
        return None

    total_px = frame.shape[0] * frame.shape[1]
    if frame.ndim == 3:
        non_black = np.sum(np.any(frame != 0, axis=-1))
    else:
        non_black = np.sum(frame != 0)

    if mode == "fluorescence":
        return frame if (non_black / total_px) * 100 > 0.001 else None
    return frame if non_black >= 100 else None


def _wait_for_new_frames(
    streamer,
    previous_frame,
    n: int = 1,
    timeout_per_frame: float = 6.0,
    poll: float = 0.05,
    mode: str = "brightfield",
):
    if streamer is None or not hasattr(streamer, "get_raw_frame"):
        return None

    last = previous_frame
    for _ in range(n):
        t0 = time.time()
        while time.time() - t0 < timeout_per_frame:
            frame = streamer.get_raw_frame()
            if frame is not None and (last is None or not np.array_equal(frame, last)):
                total_px = frame.shape[0] * frame.shape[1]
                if frame.ndim == 3:
                    non_black = np.sum(np.any(frame != 0, axis=-1))
                else:
                    non_black = np.sum(frame != 0)
                pct = (non_black / total_px) * 100

                if mode == "fluorescence":
                    if pct > 0.001:
                        last = frame
                        break
                else:
                    if non_black >= 100:
                        last = frame
                        break
            time.sleep(poll)
        else:
            return None
    return last


def configure_capture_channel(
    system,
    channel: str,
    exposure_time: int,
    gain: int = 0,
    coaxial_intensity: int = 30,
    ring_intensity: int = 0,
    frame_wait: float = 0.2,
    stabilization_wait: float = 0.2,
    queue_timeout: float = 10.0,
) -> None:
    """Apply microscope and light settings for one imaging channel."""
    if not (hasattr(system, "microscope") and system.microscope is not None):
        return

    started_at = time.time()
    if coaxial_intensity > 0 or ring_intensity > 0:
        _set_light_master(system, True)

    system.update_state("microscope_settings.current_channel", channel)
    time.sleep(frame_wait)
    system.update_state("microscope_settings.auto_exposure", False)
    time.sleep(frame_wait)
    system.update_state("microscope_settings.exposure_time", exposure_time)
    time.sleep(frame_wait)
    system.update_state("microscope_settings.gain", gain)
    time.sleep(frame_wait)
    system.update_state("light_settings.coaxial_intensity", coaxial_intensity)
    system.update_state("light_settings.ring_intensity", ring_intensity)
    if not _wait_for_hardware_queue(
        system, timeout=queue_timeout, started_at=started_at
    ):
        raise RuntimeError(
            "Timed out or failed while applying microscope/light capture settings"
        )
    time.sleep(stabilization_wait)


def snapshot_capture_settings(system) -> dict:
    """Return requested state plus best-effort microscope hardware readback."""
    state = getattr(system, "state", {}) or {}
    microscope_settings = state.get("microscope_settings", {}) or {}
    light_settings = state.get("light_settings", {}) or {}
    snapshot = {
        "state": {
            "channel": microscope_settings.get("current_channel"),
            "auto_exposure": microscope_settings.get("auto_exposure"),
            "exposure_time": microscope_settings.get("exposure_time"),
            "gain": microscope_settings.get("gain"),
            "light_on": light_settings.get("light_on"),
            "coaxial_intensity": light_settings.get("coaxial_intensity"),
            "ring_intensity": light_settings.get("ring_intensity"),
        },
        "hardware_readback": {},
    }

    microscope = getattr(system, "microscope", None)
    get_parameter = getattr(microscope, "get_parameter", None)
    if get_parameter is not None:
        for label, node in (("exposure_time", "ExposureTime"), ("gain", "Gain")):
            try:
                snapshot["hardware_readback"][label] = get_parameter("float_value", node)
            except Exception as exc:
                snapshot["hardware_readback"][label] = f"error: {exc}"

    return snapshot


def capture_channel_frame(
    system,
    channel: str,
    exposure_time: int,
    gain: int = 0,
    coaxial_intensity: int = 30,
    ring_intensity: int = 0,
    frame_wait: float = 0.2,
    timeout_per_frame: float = 10.0,
    mode: str = "brightfield",
    use_streamer: bool = True,
    queue_timeout: float = 10.0,
    capture_metadata: Optional[dict] = None,
) -> Optional[np.ndarray]:
    """
    Capture one valid frame using a channel profile.

    mode="brightfield" follows step6 brightfield behavior.
    mode="fluorescence" follows step6 FAM behavior.
    """
    if mode not in ("brightfield", "fluorescence"):
        raise ValueError(f"Unsupported capture mode: {mode}")

    microscope = getattr(system, "microscope", None)
    fresh_capture = getattr(microscope, "capture_fresh_frame", None)
    if not callable(fresh_capture):
        raise RuntimeError(
            "Microscope does not support fresh acquisition. Update its camera "
            "adapter before retrying; no preview/fallback image was saved."
        )

    stabilization_wait = 1.0 if mode == "fluorescence" else frame_wait
    configure_capture_channel(
        system,
        channel=channel,
        exposure_time=exposure_time,
        gain=gain,
        coaxial_intensity=coaxial_intensity,
        ring_intensity=ring_intensity,
        frame_wait=frame_wait,
        stabilization_wait=stabilization_wait,
        queue_timeout=queue_timeout,
    )

    frame, evidence = fresh_capture(exposure_time, timeout_per_frame)
    if frame is None or getattr(frame, "size", 0) == 0:
        raise RuntimeError("Fresh microscope acquisition returned an empty image")
    if capture_metadata is not None:
        capture_metadata.update(evidence)
    return frame


def move_stage_for_capture(
    system,
    target,
    timeout=30.0,
    settle_seconds=0.5,
    initial_delay=0.0,
):
    """Acknowledge a stage command, then require verified settled arrival."""
    stage = getattr(system, "xy_stage", None)
    if stage is None or not callable(getattr(stage, "get_position", None)):
        raise RuntimeError(
            "Cannot verify stage arrival: hardware position readback is unavailable"
        )
    if not callable(getattr(system, "get_queue_status", None)):
        raise RuntimeError(
            "Cannot acknowledge stage command: hardware queue status is unavailable"
        )
    started = time.time()
    deadline = time.monotonic() + max(0.0, float(timeout))
    if system.update_state("xy_stage.position", target) is False:
        raise RuntimeError(f"Stage rejected capture position {target}")
    if not _wait_for_hardware_queue(
        system, timeout=timeout, started_at=started
    ):
        raise RuntimeError(
            f"Stage command failed or timed out for capture position {target}; "
            "no photo taken"
        )
    time.sleep(max(0.0, initial_delay))
    settled_since = None
    actual = {}
    while time.monotonic() < deadline:
        actual = {axis: stage.get_position(axis) for axis in target}
        arrived = all(
            stage.is_motion_complete(axis)
            and actual[axis] is not None
            and abs(float(actual[axis]) - float(position)) <= 2
            for axis, position in target.items()
        )
        if arrived:
            if settled_since is None:
                settled_since = time.monotonic()
            if time.monotonic() - settled_since >= max(0.0, settle_seconds):
                return {
                    "target": target,
                    "actual": actual,
                    "settled_unix": time.time(),
                }
        else:
            settled_since = None
        time.sleep(0.05)
    raise TimeoutError(
        f"Stage did not settle at {target}; actual={actual}. No photo taken. "
        "Check stage motion, then retry capture."
    )
