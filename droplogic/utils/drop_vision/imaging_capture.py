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


def _channel_frame_sample(packet, exposure_time: int) -> Optional[np.ndarray]:
    metadata = getattr(packet, "metadata", {}) or {}
    observed = float(metadata.get("frame_exposure_time_us") or 0)
    if observed > 0 and abs(observed - exposure_time) > max(10, exposure_time * 0.01):
        return None
    image = np.asarray(packet.image)
    if image.size == 0:
        return None
    stride = max(1, min(image.shape[:2]) // 64)
    sample = image[::stride, ::stride]
    if sample.ndim == 3:
        sample = sample.astype(np.float32).mean(axis=2)
    return np.asarray(sample, dtype=np.float32)


def _next_channel_frame(microscope, sequence: int, exposure_time: int,
                        deadline: float) -> tuple[int, np.ndarray]:
    while time.monotonic() < deadline:
        packet = microscope.frame_after(sequence, max(0.01, deadline - time.monotonic()))
        if packet is None:
            break
        sequence = packet.sequence
        sample = _channel_frame_sample(packet, exposure_time)
        if sample is not None:
            return sequence, sample
    raise TimeoutError("No short-exposure microscope frames arrived during filter transition")


def _short_exposure_baseline(microscope, exposure_time: int, timeout: float) -> dict:
    if not all(callable(getattr(microscope, name, None)) for name in
               ("capture_fresh_frame", "frame_after", "acquisition_status")):
        raise RuntimeError("Fresh microscope acquisition is required to verify filter movement")
    _, evidence = microscope.capture_fresh_frame(exposure_time, timeout)
    actual = float(evidence.get("exposure_time_us") or 0)
    if abs(actual - exposure_time) > max(10, exposure_time * 0.01):
        raise RuntimeError(f"Short exposure readback mismatch: requested={exposure_time} us, actual={actual} us")
    sequence = int(microscope.acquisition_status().get("sequence") or 0)
    deadline = time.monotonic() + max(2.0, timeout)
    samples = []
    differences = []
    stable_pairs = 0
    frames = 0
    while time.monotonic() < deadline:
        sequence, sample = _next_channel_frame(microscope, sequence, exposure_time, deadline)
        frames += 1
        if samples and sample.shape != samples[-1].shape:
            raise RuntimeError("Microscope frame shape changed during filter baseline")
        if samples:
            difference = float(np.mean(np.abs(sample - samples[-1])))
            stable_pairs = stable_pairs + 1 if difference <= 2.0 else 0
            differences.append(difference)
        samples.append(sample)
        if stable_pairs >= 3:
            noise = float(np.median(differences[-3:]))
            return {"sequence": sequence, "image": np.median(np.stack(samples[-4:]), axis=0),
                    "noise": noise, "frames_observed": frames}
    raise TimeoutError(f"Short-exposure baseline did not stabilize within {timeout:g}s")


def _wait_for_stable_channel_image(microscope, baseline: dict,
                                   exposure_time: int, timeout: float) -> dict:
    started = time.monotonic()
    deadline = time.monotonic() + max(2.0, timeout)
    sequence = baseline["sequence"]
    reference = baseline["image"]
    noise = baseline["noise"]
    change_limit = max(3.0, noise * 5.0)
    stable_limit = max(2.0, noise * 3.0)
    previous = None
    stable_pairs = 0
    frames = 0
    changed = False
    while time.monotonic() < deadline:
        try:
            sequence, sample = _next_channel_frame(microscope, sequence, exposure_time, deadline)
        except TimeoutError:
            break
        frames += 1
        if sample.shape != reference.shape:
            raise RuntimeError("Microscope frame shape changed during filter movement")
        distance = float(np.mean(np.abs(sample - reference)))
        if distance <= change_limit:
            previous = None
            stable_pairs = 0
            continue
        changed = True
        difference = float(np.mean(np.abs(sample - previous))) if previous is not None else float("inf")
        stable_pairs = stable_pairs + 1 if difference <= stable_limit else 0
        previous = sample
        if stable_pairs >= 3:
            return {"observed_change": True, "stable_frames": stable_pairs + 1,
                    "frames_observed": frames, "baseline_noise": round(noise, 3),
                    "change_from_baseline": round(distance, 3),
                    "settle_seconds": round(time.monotonic() - started, 3)}
    reason = "did not stabilize" if changed else "produced no observable image change"
    raise TimeoutError(f"Filter transition {reason} within {timeout:g}s at short exposure")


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
    transition_metadata: Optional[dict] = None,
) -> None:
    """Apply microscope and light settings for one imaging channel."""
    if not (hasattr(system, "microscope") and system.microscope is not None):
        return

    started_at = time.time()
    previous_channel = (getattr(system, "state", {}) or {}).get("microscope_settings", {}).get("current_channel")
    changing_channel = previous_channel != channel
    short_exposure = min(50_000, int(exposure_time))

    system.update_state("microscope_settings.auto_exposure", False)
    if changing_channel:
        # Establish the short exposure before changing any light setting.
        system.update_state("microscope_settings.exposure_time", short_exposure)
        if not _wait_for_hardware_queue(system, timeout=queue_timeout, started_at=started_at):
            raise RuntimeError("Timed out before microscope illumination change")
        if coaxial_intensity > 0 or ring_intensity > 0:
            _set_light_master(system, True)
        # Establish the destination light and gain before sampling
        # the old filter, so the only later image change is the wheel itself.
        system.update_state("microscope_settings.gain", gain)
        system.update_state("light_settings.coaxial_intensity", coaxial_intensity)
        system.update_state("light_settings.ring_intensity", ring_intensity)
        if not _wait_for_hardware_queue(system, timeout=queue_timeout, started_at=started_at):
            raise RuntimeError("Timed out before microscope channel change")
        baseline = _short_exposure_baseline(system.microscope, short_exposure, queue_timeout)
        system.update_state("microscope_settings.current_channel", channel)
        if not _wait_for_hardware_queue(system, timeout=queue_timeout, started_at=started_at):
            raise RuntimeError("Timed out while changing microscope channel")
        transition = _wait_for_stable_channel_image(
            system.microscope, baseline, short_exposure, queue_timeout,
        )
        if transition_metadata is not None:
            transition_metadata.update(transition)
    system.update_state("microscope_settings.exposure_time", exposure_time)
    if not changing_channel:
        if coaxial_intensity > 0 or ring_intensity > 0:
            _set_light_master(system, True)
        system.update_state("microscope_settings.gain", gain)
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

    stabilization_wait = 0.0
    for attempt in range(1, 11):
        transition = {}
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
            transition_metadata=transition,
        )
        try:
            frame, evidence = fresh_capture(exposure_time, timeout_per_frame)
            break
        except (RuntimeError, TimeoutError):
            if attempt == 10:
                raise
            time.sleep(min(2.0, 0.25 * attempt))
    if frame is None or getattr(frame, "size", 0) == 0:
        raise RuntimeError("Fresh microscope acquisition returned an empty image")
    if capture_metadata is not None:
        capture_metadata.update(evidence)
        if transition:
            capture_metadata["channel_transition"] = transition
        capture_metadata["attempts"] = attempt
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
