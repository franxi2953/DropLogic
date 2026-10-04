"""Durable latest experiment, independent of agents, runs and browser sessions."""
import copy
import os
import threading
import time
import uuid
from pathlib import Path

from .checkpoint import read_checkpoint, write_checkpoint


class LatestExperiment:
    def __init__(self, config_file, runtime_state_owner=None):
        from droplogic.output_paths import persistent_state_path
        self._runtime_state_owner = runtime_state_owner
        self._legacy_path = persistent_state_path(config_file, ".experiment.json.gz")
        self.path = (
            runtime_state_owner._runtime_state_file
            if runtime_state_owner is not None
            else self._legacy_path
        )
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._snapshot = None
        self._summary = {}
        self.restore_required = bool(
            runtime_state_owner is not None and runtime_state_owner._runtime_experiment_snapshot()
        ) or (
            os.path.exists(self._legacy_path)
            and not (
                runtime_state_owner is not None
                and runtime_state_owner._runtime_experiment_reset_recorded()
            )
        )
        self.error = None
        self.experiment_id = uuid.uuid4().hex
        payload = None
        if runtime_state_owner is not None:
            payload = runtime_state_owner._runtime_experiment_snapshot()
        if (payload is None and os.path.exists(self._legacy_path)
                and not (runtime_state_owner is not None
                         and runtime_state_owner._runtime_experiment_reset_recorded())):
            try:
                payload = read_checkpoint(self._legacy_path)
            except Exception as exc:
                self.error = f"Saved experiment cannot be read: {exc}"
        if payload is not None:
            try:
                self._remember(payload)
                self.restore_required = True
                # Migrate a legacy compressed checkpoint into the unified
                # atomic runtime envelope before exposing it to restore.
                if (runtime_state_owner is not None
                        and runtime_state_owner._runtime_experiment_snapshot() is None):
                    runtime_state_owner._record_runtime_experiment_snapshot(payload)
                    if not runtime_state_owner.flush_state():
                        raise OSError("Legacy experiment migration could not be saved")
            except Exception as exc:
                self.error = f"Saved experiment cannot be read: {exc}"

    def _remember(self, payload):
        self.experiment_id = payload.get("experiment_id") or self.experiment_id
        self._summary = {
            "experiment_id": self.experiment_id,
            "saved_at": payload["created_at"],
            "system": payload["system_name"],
            "frame_count": (payload.get("plan") or {}).get("frame_count", 0),
            "next_frame": payload["executor"]["state"]["current_frame"],
            "droplet_count": len(payload.get("droplets") or []),
            "saved_by": payload.get("saved_by"),
        }

    def status(self):
        with self._lock:
            return {**self._summary, "available": bool(self._summary),
                    "restore_required": self.restore_required,
                    "storage": "unified_runtime_state" if self._runtime_state_owner is not None else "legacy_checkpoint",
                    "path": self.path,
                    "can_restore": bool(self._summary) and self.restore_required,
                    **({"error": self.error} if self.error else {})}

    def start(self, snapshot):
        self._snapshot = snapshot
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="DropLogicExperimentState", daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            self.flush()
            self._stop.wait(1.0)

    def flush(self):
        # The callback returns an immutable, consistent snapshot, or None while
        # a mutation is in flight. Never replace an unclaimed prior experiment
        # with the empty state of a newly initialized runtime.
        with self._lock:
            if self.restore_required or self._snapshot is None:
                return False
            try:
                payload = self._snapshot()
                if payload is None:
                    return False
                payload["experiment_id"] = self.experiment_id
                payload["saved_by"] = {"actor": "dashboard", "source": "droplogic_automatic_persistence"}
                if self._runtime_state_owner is not None:
                    self._runtime_state_owner._record_runtime_experiment_snapshot(payload)
                    if not self._runtime_state_owner.flush_state():
                        raise OSError("Unified runtime state write failed")
                else:
                    write_checkpoint(self.path, payload)
                self._remember(payload)
                self.error = None
                return True
            except Exception as exc:
                self.error = f"Automatic experiment save failed: {exc}"
                return False

    def restored(self, payload):
        with self._lock:
            self._remember(payload)
            self.restore_required = False
            self.error = None
            if self._runtime_state_owner is not None:
                self._runtime_state_owner._record_runtime_experiment_snapshot(payload)
                if not self._runtime_state_owner.flush_state():
                    raise OSError("Unified runtime state write failed after restoration")

    def start_new(self):
        with self._lock:
            previous = self._runtime_state_owner._runtime_experiment_snapshot() \
                if self._runtime_state_owner is not None else None
            if previous is None and os.path.exists(self._legacy_path):
                try:
                    previous = read_checkpoint(self._legacy_path)
                except Exception:
                    previous = None
            if previous is not None:
                # Explicit all-off initialization starts a new experiment;
                # preserve the previous one as a separate recovery artifact.
                previous_path = self._legacy_path + f".{time.time_ns()}.previous"
                write_checkpoint(previous_path, previous)
            if self._runtime_state_owner is not None:
                self._runtime_state_owner._clear_runtime_experiment_snapshot()
                if not self._runtime_state_owner.flush_state():
                    raise OSError("Unified runtime state reset could not be saved")
            self._summary = {}
            self.experiment_id = uuid.uuid4().hex
            self.restore_required = False
            self.error = None

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                raise RuntimeError("Experiment save is still finishing; retry closing the system.")
        self._thread = None


def snapshot_experiment(runtime, *, encode=True):
    """Copy application state at a boundary protected by its mutation locks.

    Keep measured values separate from the settings that restoration reapplies.
    Planning positions and last physically applied positions are kept separately.
    """
    from dataclasses import asdict

    advanced = runtime.require_advanced_drop()
    executor = runtime.require_executor()
    streamer = runtime._get_visualizer_instance(runtime.system, "streamer")
    matrix_driver = getattr(getattr(runtime.system, "electrode_matrix", None), "matrix", None)
    # The legacy state voltage may hold only channel 1. Preserve the effective
    # complete profile instead of expanding that scalar to all nine channels.
    voltage = getattr(matrix_driver, "initialized_voltages", None)
    if voltage is None:
        voltage = runtime.system.state["electrode_matrix"].get("voltage")
    melting = copy.deepcopy(getattr(runtime, "_melting_curve_status", None))
    resume_spec = copy.deepcopy(getattr(runtime, "_melting_curve_resume_spec", None))
    if isinstance(melting, dict) and resume_spec is not None:
        melting["resume_spec"] = resume_spec
    payload = copy.deepcopy({
        "format": "droplogic-runtime", "version": 1, "created_at": time.time(),
        "system_name": runtime.system_name,
        "source_session_id": runtime.session_id,
        "matrix": runtime.system.state["electrode_matrix"]["matrix"],
        "matrix_voltage": runtime.to_jsonable(voltage),
        "plan": advanced.plan,
        "droplets": list(advanced.droplets),
        "timeline_state": runtime.to_jsonable(getattr(advanced, "timeline_state", {})),
        "executor": {
            "state": asdict(executor.state), "frame_delay": executor.frame_delay,
            "verify_positions": executor.verify_positions,
            "stage_tracking_mode": executor.stage_tracking_mode,
            "fixed_stage_position": executor.fixed_stage_position,
            "breakpoints": sorted(executor.breakpoints),
            "last_applied_frame_index": executor.last_applied_frame_index,
            "last_applied_frame_at": executor.last_applied_frame_at,
            "last_applied_frame_matrix": executor.last_applied_frame_matrix,
            "last_applied_frame_plan": executor.last_applied_frame_plan,
            "last_applied_frame_active_droplet_ids": executor.last_applied_frame_active_droplet_ids,
            "last_applied_frame_droplets": executor.last_applied_frame_droplets,
        },
        "melting": melting,
        "view": ({"streamer_source": runtime._streamer_source_name(runtime.system, streamer),
                  "electrode_overlay": bool(getattr(streamer, "electrode_overlay", False))}
                 if streamer is not None else {}),
        "hardware_settings": {key: runtime.to_jsonable(runtime.system.state.get(key))
                              for key in ("temperature", "xy_stage", "microscope_settings", "camera_settings", "light_settings")},
    })
    return encode_experiment(payload) if encode else payload


def encode_experiment(payload):
    """Serialize an isolated copy without holding hardware/planner locks."""
    from .checkpoint import matrix_to_data, plan_to_data, droplet_to_data
    payload["matrix"] = matrix_to_data(payload["matrix"])
    payload["plan"] = plan_to_data(payload["plan"])
    payload["droplets"] = [droplet_to_data(d) for d in payload["droplets"]]
    executor = payload["executor"]
    executor["last_applied_frame_matrix"] = matrix_to_data(executor["last_applied_frame_matrix"])
    executor["last_applied_frame_plan"] = plan_to_data(executor["last_applied_frame_plan"])
    executor["last_applied_frame_droplets"] = [droplet_to_data(d) for d in executor["last_applied_frame_droplets"]]
    return payload


def apply_saved_hardware(runtime, payload):
    """Replay settings through the same command queue used by MCP operations.

    Never assign saved readings (e.g. current temperature) to live hardware state.
    A failed command leaves the snapshot intact and restoration incomplete.
    """
    from .checkpoint import matrix_from_data
    from droplogic.utils.drop_vision.imaging_capture import _wait_for_hardware_queue
    import numpy as np

    system = runtime.require_system()
    settings = payload.get("hardware_settings") or {}

    def command(path, value):
        started = time.time()
        result = system.update_state(path, value)
        if result is False or (isinstance(result, dict) and (
                result.get("ok") is False or result.get("success") is False)):
            raise RuntimeError(f"Could not restore {path}: command rejected. Retry restore_latest_experiment after correcting the hardware error.")
        if not _wait_for_hardware_queue(system, timeout=35, started_at=started):
            raise RuntimeError(f"Could not restore {path}: command failed or timed out. Retry restore_latest_experiment after correcting the hardware error.")

    # Keep illumination off while changing filters/position, then restore it last.
    light = settings.get("light_settings") or {}
    if light:
        command("light_settings.light_on", False)
    voltage = payload.get("matrix_voltage")
    if voltage is not None:
        if runtime.system_name in {"boxmini", "dmlite"}:
            from droplogic.hardware.modules.electrode_matrix.voltage_profiles import with_v3_v4_off
            voltage = with_v3_v4_off(voltage)
        command("electrode_matrix.voltage", voltage)
    command("electrode_matrix.matrix", matrix_from_data(payload["matrix"]))
    target = (settings.get("temperature") or {}).get("target")
    if target is not None and float(target) >= 0:
        command("temperature.target", target)
    for section, fields in (
        ("microscope_settings", ("current_channel", "auto_exposure", "exposure_time", "gain")),
        ("camera_settings", ("auto_exposure", "exposure_time", "gain")),
    ):
        for field in fields:
            if field in (settings.get(section) or {}):
                command(f"{section}.{field}", settings[section][field])
    stage = settings.get("xy_stage") or {}
    motion = stage.get("motion_params")
    if motion:
        command("xy_stage.motion_params", {**motion, "position_mode": 0})
    if stage.get("position"):
        result = runtime.move_stage(position=stage["position"], wait_for_completion=True)
        if result.get("ok") is False:
            raise RuntimeError("Could not restore stage position. Check the stage and retry restore_latest_experiment.")
    if motion and motion.get("position_mode", 0) != 0:
        command("xy_stage.motion_params", motion)
    for field in ("coaxial_intensity", "ring_intensity", "light_on"):
        if field in light:
            command(f"light_settings.{field}", light[field])
    view = payload.get("view") or {}
    if view.get("streamer_source"):
        result = runtime.set_streamer_source(source=view["streamer_source"],
                                             electrode_overlay=view.get("electrode_overlay"),
                                             bring_to_front=False)
        if result.get("ok") is False:
            raise RuntimeError("Could not restore the saved camera view. Retry restore_latest_experiment.")
    if not np.array_equal(np.asarray(system.state["electrode_matrix"]["matrix"]),
                          matrix_from_data(payload["matrix"])):
        raise RuntimeError("Electrode state did not match after restoration. Check the matrix controller and retry restore_latest_experiment.")
