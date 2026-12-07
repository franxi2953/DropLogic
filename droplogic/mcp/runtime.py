"""Runtime layer for the DropLogic MCP server.

This module owns the live DropSystem instance and exposes a JSON-safe API for
MCP tools. The MCP transport stays thin; hardware ownership, safety gates and
serialization live here.
"""

import base64
import copy
import hashlib
import http.server
import inspect
import json
import logging
import math
import os
import pickle
import socket
import tempfile
import threading
import time
import urllib.parse
import uuid
from dataclasses import asdict, is_dataclass
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import cv2
import numpy as np

from .context_store import DropLogicMCPContextStore
from droplogic.hardware.modules.front_panel import FrontPanelModule
from droplogic.hardware.modules.electrode_matrix.voltage_profiles import (
    EXECUTION_VOLTAGE_TOLERANCE,
    VOLTAGE_TOLERANCE,
    enforce_voltage_profile,
    preset_voltage_values,
)
from droplogic.utils.advanced_drop.validation import (
    merge_failure_recommendation,
    validate_droplet_target_layout,
    validate_merge_target_layout,
)
from droplogic.utils.advanced_drop.common import (
    check_vital_space_conflict,
    create_droplet as make_advanced_droplet,
    get_droplet_positions,
)
from droplogic.utils.advanced_drop.checkpoint import (
    droplet_from_data,
    matrix_from_data,
    plan_from_data,
    read_checkpoint,
    write_checkpoint,
)
from droplogic.utils.advanced_drop.experiment_state import (
    LatestExperiment,
    apply_saved_hardware,
    snapshot_experiment,
)
from droplogic.utils.drop_vision.imaging_capture import (
    capture_channel_frame,
    move_stage_for_capture,
    snapshot_capture_settings,
)
from droplogic.utils.drop_vision.capture_events import CaptureEvents, save_image_atomic
from droplogic.utils.drop_vision.droplet_volume import (
    measure_visible_droplets,
    positive_number,
)
from droplogic.utils.hardware_utils.utils import DEFAULT_DROPLET_GAP_MICRONS
from droplogic.utils.window_manager import get_window_status


class DropLogicMCPError(RuntimeError):
    """Raised for user-facing MCP runtime errors."""

    def __init__(self, message: str, *, payload: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        # Keep a machine-readable copy for background jobs and hosts that know
        # how to inspect exceptions, while preserving the normal MCP error text.
        self.payload = payload


class DropLogicMCPRuntime:
    """Own a single DropLogic system for MCP-controlled sessions."""

    CALIBRATION_SPEEDS = {
        "1": ("fine", 200.0, 2000.0),
        "2": ("medium", 1000.0, 10000.0),
        "3": ("fast", 5000.0, 100000.0),
    }
    # Long routes are only rejected for narrow, one-dimensional footprints.
    # Those droplets have little lateral stability and must be observed in
    # short cardinal segments unless the operator explicitly overrides it.
    LONG_NARROW_MOVE_DISTANCE = 10
    STAGE_MOTION_SPEEDS = {
        "slow": ("slow", 1000.0, 10000.0),
        "medium": ("medium", 5000.0, 100000.0),
        "fast": ("fast", 10000.0, 1000000.0),
        "standard": ("fast", 10000.0, 1000000.0),
    }
    CALIBRATION_TRAVEL_VELOCITY = 10000.0
    CALIBRATION_TRAVEL_ACCELERATION = 1000000.0

    SYSTEM_METHODS = {
        "get_queue_status",
        "get_simulated_matrix",
        "get_simulated_voltage",
        "get_active_electrode_count",
        "get_electrode_state",
        "set_electrode_state",
        "activate_electrode_pattern",
        "print_matrix_summary",
    }

    ADVANCED_DROP_METHODS = {
        "remove_duplicates",
        "move",
        "reservoir_extraction",
        "isometric_split",
        "mix",
        "merge",
        "verify_droplets",
        "detect_condensates",
        "correct_droplet_position",
        "move_to_droplet_center",
        "clear",
        "get_droplet_position",
        "merge_sequential_events",
        "push_frame",
        "trim_plan_tail",
        "recover_transport_checkpoint",
        "timeline_status",
        "pause_timeline",
        "resume_timeline",
    }

    PLAN_MOVE_OPTION_KEYS = {
        "max_frames",
        "planning_timeout",
        "debug_visualization",
        "max_threads",
        "max_iterations",
        "retry_attempts",
        "ignore_vital_space_pairs",
        "all_active_droplets",
        "reserve_final_positions",
        "merge_hub",
        "hub_ignore_pairs",
        "hub_ignore_from_frame",
        "reservation_horizon",
        "max_path_frames",
        "add_events",
        "merge_on_failure",
        "return_full_result",
    }

    PLAN_PRIMITIVE_METHODS = {
        "move",
        "reservoir_extraction",
        "isometric_split",
        "mix",
        "merge",
    }

    MODULE_METHODS = {
        "capacitive_feedback": {
            "read_feedback",
        },
        "camera": {
            "enum_devices",
            "open_camera",
            "capture_image",
            "set_parameter",
            "set_exposure",
            "set_exposure_auto",
            "get_parameter",
            "get_exposure",
        },
        "electrode_matrix": {
            "set_voltage",
            "deactivate_all",
            "set_electrode",
            "set_chip",
            "set_droplet",
            "set_droplets",
        },
        "light": {
            "switch_light",
            "set_coaxial_light",
            "set_ring_light",
            "get_state",
        },
        "microscope": {
            "enum_devices",
            "capture_image",
            "set_parameter",
            "set_exposure",
            "set_exposure_auto",
            "set_channel",
            "get_parameter",
            "get_exposure",
        },
        "temperature": {
            "set_temperature",
            "get_temperature",
            "get_target_temperature",
            "set_default_pid",
            "get_all_temperatures",
            "get_mapping",
            "set_mapping",
            "set_per_channel_targets",
            "get_targets",
            "get_pid_and_regression_params",
        },
        "xy_stage": {
            "set_params",
            "move_axis_to_position",
            "home_axis",
            "is_homing_complete",
            "is_motion_complete",
            "get_position",
            "get_raw_position",
            "get_axis_error_reason",
            "clear_axis_error",
            "stop_and_clear_axis",
            "stop_motion",
            "get_home_switch",
            "get_positive_limit",
            "get_negative_limit",
            "start_continuous_movement",
            "stop_continuous_movement",
        },
    }

    UNSAFE_MODULE_METHODS = {
        ("electrode_matrix", "set_electrode"),
        ("electrode_matrix", "set_chip"),
        ("electrode_matrix", "set_droplet"),
        ("electrode_matrix", "set_droplets"),
        ("xy_stage", "start_continuous_movement"),
    }

    EXECUTOR_OWNED_MODULES = {
        "electrode_matrix",
        "xy_stage",
        "camera",
        "microscope",
    }

    SYSTEM_METHOD_MODULES = {
        "get_simulated_matrix": "electrode_matrix",
        "get_simulated_voltage": "electrode_matrix",
        "get_active_electrode_count": "electrode_matrix",
        "get_electrode_state": "electrode_matrix",
        "set_electrode_state": "electrode_matrix",
        "activate_electrode_pattern": "electrode_matrix",
        "print_matrix_summary": "electrode_matrix",
    }

    SYSTEM_BUSY_GATED_METHODS = {
        "set_electrode_state",
        "activate_electrode_pattern",
    }

    VISUALIZER_METHODS = {
        "matrix": {
            "bring_to_front",
            "is_running",
            "requires_main_thread_window",
            "set_matrix_rotation",
            "clear_paths",
            "save_snapshot",
        },
        "streamer": {
            "bring_to_front",
            "is_running",
            "requires_main_thread_window",
            "get_electrodes_in_fov",
            "enable_droplet_detection",
            "disable_droplet_detection",
            "enable_condensate_detection",
            "disable_condensate_detection",
            "set_detection_style",
            "set_condensate_detection_style",
        },
    }

    REAL_SYSTEMS = {"dmlite", "boxmini", "box_mini", "box_mini1"}
    ADVANCED_DROP_SYNC_MOVE_MAX_ACTIVE = 5
    ADVANCED_DROP_SYNC_MOVE_MAX_TIMEOUT = 45.0
    ADVANCED_DROP_HARDWARE_MOVE_MAX_ACTIVE = 10
    EXECUTE_SEGMENT_INLINE_WAIT_MAX_SECONDS = 75.0
    EXECUTE_SEGMENT_INLINE_WAIT_MARGIN_SECONDS = 8.0
    EXECUTION_WAIT_STATUS_MAX_WAIT_SECONDS = 30.0
    EXECUTION_WAIT_STATUS_MIN_WAIT_SECONDS = 2.0
    PLANNING_JOB_STATUS_MAX_WAIT_SECONDS = 15.0
    PLANNING_JOB_STATUS_MIN_WAIT_SECONDS = 3.0
    LARGE_STATE_PATHS = {
        "electrode_matrix.matrix",
    }

    def __init__(
        self,
        config_file: str = "config.json",
        log_level: str = "INFO",
        allow_real_hardware: bool = False,
        allow_unsafe_tools: bool = False,
        allow_large_state_tools: bool = False,
        snapshots_dir: Optional[str] = None,
        context_dir: Optional[str] = None,
    ):
        self.config_file = config_file
        self.log_level = log_level
        self.allow_real_hardware = allow_real_hardware
        self.allow_unsafe_tools = allow_unsafe_tools
        self.allow_large_state_tools = allow_large_state_tools
        self.capture_root = self._default_capture_root()
        self._snapshots_dir_explicit = bool(snapshots_dir)
        if snapshots_dir:
            self.snapshots_dir = self._resolve_capture_directory(
                snapshots_dir,
                "visualizer_snapshots",
            )
        else:
            self.snapshots_dir = os.path.join(self.capture_root, "visualizer_snapshots")
            os.makedirs(self.snapshots_dir, exist_ok=True)
        self.session_id = uuid.uuid4().hex[:12]
        self.capture_events = CaptureEvents()
        self._lock = threading.RLock()
        self._matrix_voltage_observation_lock = threading.RLock()
        self._matrix_voltage_observation_cache = None
        self.context_dir = context_dir
        self.context = DropLogicMCPContextStore(system_name="boxmini", context_dir=context_dir)
        self.system = None
        self.system_name = None
        self.loaded_at = None
        self.last_error = None
        self.last_visualizer_prepare_result = None
        self._experiment_state: Optional[LatestExperiment] = None
        self._experiment_restore_error: Optional[str] = None
        self._temperature_routine_lock = threading.RLock()
        self._temperature_routine_status: Optional[Dict[str, Any]] = None
        self._temperature_routine_thread: Optional[threading.Thread] = None
        self._temperature_routine_stop_event = threading.Event()
        self._melting_curve_lock = threading.RLock()
        self._melting_curve_status: Optional[Dict[str, Any]] = None
        self._melting_curve_thread: Optional[threading.Thread] = None
        self._melting_curve_stop_event = threading.Event()
        self._melting_curve_resume_spec: Optional[Dict[str, Any]] = None
        self._advanced_drop_job_lock = threading.RLock()
        self._advanced_drop_job_status: Optional[Dict[str, Any]] = None
        self._advanced_drop_job_thread: Optional[threading.Thread] = None
        self._advanced_drop_job_cancel_event = threading.Event()
        self._execution_wait_lock = threading.RLock()
        self._execution_wait_status: Optional[Dict[str, Any]] = None
        self._execution_wait_thread: Optional[threading.Thread] = None
        self._execution_wait_cancel_event = threading.Event()
        self._real_hardware_lock_handle = None
        self._real_hardware_lock_path: Optional[str] = None
        self._real_hardware_lock_system: Optional[str] = None
        self.dashboard_scene_path = (os.environ.get("DROPLOGIC_HARNESS_SCENE_PATH") or os.environ.get("DROPLOGIC_DASHBOARD_SCENE_PATH"))
        self.dashboard_stage_path = (
            os.path.join(os.path.dirname(self.dashboard_scene_path), "stage_readback.json")
            if self.dashboard_scene_path else None
        )
        self._dashboard_stage_writer_thread: Optional[threading.Thread] = None
        self._dashboard_stage_writer_stop_event = threading.Event()
        self._dashboard_scene_write_lock = threading.RLock()
        self._dashboard_scene_writer_thread: Optional[threading.Thread] = None
        self._dashboard_scene_writer_stop_event = threading.Event()
        self._dashboard_scene_last_publish_key: Optional[Tuple[Any, ...]] = None
        self._dashboard_scene_last_published_at = 0.0
        self._dashboard_scene_interval_seconds = self._dashboard_scene_interval()
        self._dashboard_state_interval_seconds = self._dashboard_state_interval()
        self._dashboard_live_state_lock = threading.RLock()
        self._dashboard_live_state_cache: Optional[Dict[str, Any]] = None
        self._dashboard_live_state_cached_at = 0.0
        self._dashboard_timeline_cache_key: Optional[Tuple[Any, ...]] = None
        self._dashboard_timeline_cache: Optional[Dict[str, Any]] = None
        self._mjpeg_server = None
        self._mjpeg_thread: Optional[threading.Thread] = None
        self._mjpeg_host: Optional[str] = None
        self._mjpeg_port: Optional[int] = None
        self._mjpeg_lock = threading.RLock()
        self._mjpeg_encoded_cache_lock = threading.RLock()
        self._mjpeg_encoded_cache: Dict[Tuple[Any, ...], Tuple[int, bytes]] = {}
        self.front_panel = self._build_front_panel_service(config_file)
        self._front_panel_owner = "mcp" if self.front_panel is not None else None
        self._front_panel_error_hold_until = 0.0
        self._front_panel_error_restore_expression = "sleep"
        self._front_panel_last_requested_expression: Optional[str] = None
        self._front_panel_last_requested_at = 0.0
        self._front_panel_passive_throttle_seconds = 1.5
        if self.front_panel is not None and os.name == "nt":
            self._front_panel_claim(
                "mcp",
                expression="sleep",
                immediate=True,
                start_animation=True,
            )

    @staticmethod
    def _default_capture_root() -> str:
        from droplogic.output_paths import get_output_paths
        return str(get_output_paths()["captures"])

    def configure_run_output(self, captures: str, logs: str) -> Dict[str, Any]:
        """Switch generated files for the next MCP operation without touching hardware."""
        if not os.path.isabs(captures) or not os.path.isabs(logs):
            raise DropLogicMCPError("Run capture and log destinations must be absolute paths.")
        from droplogic import output_paths
        from droplogic.output_paths import configure_output_paths, get_output_paths
        # Harness switches the selected run without restarting physical hardware.
        # Adopt its run root while keeping persistent hardware state in its
        # original location; a new run must not create a new recovery store.
        capture_parent = os.path.dirname(os.path.normpath(captures))
        log_parent = os.path.dirname(os.path.normpath(logs))
        managed_runtime = bool(
            {"root", "runtime"} & output_paths._overrides.keys()
            or os.environ.get("DROPLOGIC_OUTPUT_ROOT")
            or os.environ.get("DROPLOGIC_RUNTIME_DIR")
        )
        if capture_parent == log_parent and managed_runtime:
            paths = configure_output_paths(
                root=capture_parent, captures=captures, logs=logs,
                runtime=get_output_paths()["runtime"],
            )
        else:
            paths = configure_output_paths(captures=captures, logs=logs)
        self.capture_root = str(paths["captures"])
        os.makedirs(self.capture_root, exist_ok=True)
        if not self._snapshots_dir_explicit:
            self.snapshots_dir = os.path.join(self.capture_root, "visualizer_snapshots")
            os.makedirs(self.snapshots_dir, exist_ok=True)
        return {"ok": True, "captures": self.capture_root, "logs": str(paths["logs"])}

    @staticmethod
    def _dashboard_scene_interval() -> float:
        raw = os.environ.get("DROPLOGIC_HARNESS_SCENE_INTERVAL_SECONDS") or os.environ.get("DROPLOGIC_DASHBOARD_SCENE_INTERVAL_SECONDS", "0.05")
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 0.05
        return max(0.05, min(5.0, value))

    @staticmethod
    def _dashboard_state_interval() -> float:
        raw = os.environ.get("DROPLOGIC_HARNESS_STATE_INTERVAL_SECONDS") or os.environ.get("DROPLOGIC_DASHBOARD_STATE_INTERVAL_SECONDS", "1.0")
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 1.0
        return max(0.1, min(10.0, value))

    @staticmethod
    def _safe_capture_segment(value: Any, default: str = "capture") -> str:
        text = str(value or default).strip()
        safe = "".join(
            char if char.isalnum() or char in ("-", "_", ".") else "_"
            for char in text
        ).strip("._")
        return safe or default

    def _resolve_capture_path(self, path: str, category: str) -> str:
        path_text = os.path.expandvars(os.path.expanduser(os.fspath(path)))
        if os.path.isabs(path_text):
            return os.path.abspath(path_text)
        base = os.path.abspath(
            os.path.join(self.capture_root, self._safe_capture_segment(category))
        )
        resolved = os.path.abspath(os.path.join(base, path_text))
        if os.path.commonpath([base, resolved]) != base:
            raise DropLogicMCPError(
                "Relative capture paths must stay inside the managed DropLogic "
                f"capture directory: {base}"
            )
        return resolved

    def _resolve_capture_directory(self, path: str, category: str) -> str:
        directory = self._resolve_capture_path(path, category)
        os.makedirs(directory, exist_ok=True)
        return directory

    def _resolve_capture_file(self, path: str, category: str) -> str:
        output_path = self._resolve_capture_path(path, category)
        output_dir = os.path.dirname(output_path)
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
        return output_path

    def _new_capture_directory(self, category: str, prefix: Optional[str] = None) -> str:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = f"{self._safe_capture_segment(prefix or category)}_{stamp}"
        directory = os.path.join(
            self.capture_root,
            self._safe_capture_segment(category),
            name,
        )
        os.makedirs(directory, exist_ok=True)
        return directory

    def _resolve_module_capture_arguments(
        self,
        module_key: str,
        method: str,
        arguments: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        call_arguments = dict(arguments or {})
        if module_key not in {"camera", "microscope"} or method != "capture_image":
            return call_arguments

        category = f"{module_key}_captures"
        path_keys = ("save_path", "output_path", "path", "filename")
        has_explicit_path = False
        for key in path_keys:
            value = call_arguments.get(key)
            if value:
                call_arguments[key] = self._resolve_capture_file(value, category)
                has_explicit_path = True

        wants_default_path = module_key == "microscope" or bool(call_arguments.get("save"))
        if not has_explicit_path and wants_default_path:
            filename = (
                f"{module_key}_capture_"
                f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.bmp"
            )
            call_arguments["save_path"] = self._resolve_capture_file(
                filename,
                category,
            )
        return call_arguments

    def _runtime_mode(self) -> Dict[str, Any]:
        cockpit_mode = str(os.environ.get("DROPLOGIC_COCKPIT_MODE", "")).strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        visualizer_headless = str(os.environ.get("DROPLOGIC_VISUALIZER_HEADLESS", "")).strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        return {
            "cockpit": cockpit_mode,
            "visualizer_windows": not (cockpit_mode or visualizer_headless),
            "visualizer_delivery": "cockpit_frames" if cockpit_mode else "opencv_windows",
            "agent_note": (
                "Cockpit mode is active: the browser renders matrix and streamer frames. "
                "Do not bring OpenCV visualizer windows to front unless the user explicitly asks."
                if cockpit_mode
                else None
            ),
        }

    def _build_front_panel_service(self, config_file: Optional[str]) -> Optional[FrontPanelModule]:
        config_path = os.path.abspath(os.path.expandvars(os.path.expanduser(config_file or self.config_file)))
        try:
            with open(config_path, "r", encoding="utf-8") as handle:
                config = json.load(handle)
        except Exception:
            return None

        front_panel_config = dict((config or {}).get("front_panel", {}) or {})
        if not front_panel_config.get("enabled", False):
            return None

        try:
            return FrontPanelModule.from_config(front_panel_config, parent=None)
        except Exception:
            return None

    def _front_panel_claim(
        self,
        owner: str,
        *,
        expression: Optional[str] = None,
        immediate: bool = False,
        start_animation: Optional[bool] = None,
    ) -> None:
        if self.front_panel is None:
            return
        try:
            self.front_panel.claim_control(
                owner,
                expression=expression,
                immediate=immediate,
                start_animation=start_animation,
            )
            self._front_panel_owner = owner
        except Exception:
            pass

    def _front_panel_release_to_mcp(self, expression: str = "sleep") -> None:
        if self.front_panel is None:
            return
        try:
            current_owner = self._front_panel_owner or "boxmini"
            self.front_panel.release_control(
                current_owner,
                fallback_owner="mcp",
                expression=expression,
                immediate=True,
                start_animation=True,
            )
            self._front_panel_owner = "mcp"
        except Exception:
            pass

    def _front_panel_blackout(self) -> None:
        if self.front_panel is None:
            return
        try:
            self.front_panel.blackout()
        except Exception:
            pass

    def _front_panel_current_expression(self) -> Optional[str]:
        if self.front_panel is None:
            return None
        try:
            controller = getattr(self.front_panel, "front_panel", None)
            expression = getattr(controller, "_expression", None)
            if expression:
                return str(expression)
            default_expression = getattr(controller, "default_expression", None)
            if default_expression:
                return str(default_expression)
        except Exception:
            return None
        return None

    def _front_panel_should_skip_expression_update(
        self,
        expression: Optional[str],
        *,
        tool_name: Optional[str] = None,
        passive: bool = False,
    ) -> bool:
        normalized = str(expression or "").strip().lower()
        if not normalized:
            return True
        now = time.monotonic()
        current_expression = (self._front_panel_current_expression() or "").strip().lower()
        last_expression = (self._front_panel_last_requested_expression or "").strip().lower()

        if normalized == current_expression and normalized == last_expression:
            if not passive:
                return True
            if now - self._front_panel_last_requested_at < self._front_panel_passive_throttle_seconds:
                controller = getattr(self.front_panel, "front_panel", None)
                if controller is not None and hasattr(controller, "_trace_event"):
                    controller._trace_event(
                        "mcp_expression_skip",
                        cause=tool_name,
                        expression=normalized,
                        reason="same_expression_throttled",
                    )
                return True

        if passive and normalized == current_expression:
            if now - self._front_panel_last_requested_at < self._front_panel_passive_throttle_seconds:
                controller = getattr(self.front_panel, "front_panel", None)
                if controller is not None and hasattr(controller, "_trace_event"):
                    controller._trace_event(
                        "mcp_expression_skip",
                        cause=tool_name,
                        expression=normalized,
                        reason="passive_throttled",
                    )
                return True

        self._front_panel_last_requested_expression = normalized
        self._front_panel_last_requested_at = now
        return False

    def _front_panel_flush_error_hold_if_needed(self) -> bool:
        if self.front_panel is None:
            return False
        hold_until = float(getattr(self, "_front_panel_error_hold_until", 0.0) or 0.0)
        if hold_until <= 0:
            return False
        now = time.monotonic()
        if now < hold_until:
            return True

        restore_expression = str(
            getattr(self, "_front_panel_error_restore_expression", None)
            or ("idle" if self.system is not None else "sleep")
        )
        self._front_panel_error_hold_until = 0.0
        self._front_panel_error_restore_expression = restore_expression
        try:
            controller = getattr(self.front_panel, "front_panel", None)
            if controller is not None:
                controller.default_expression = restore_expression
            self.front_panel.claim_control(
                "mcp",
                expression=restore_expression,
                immediate=False,
                start_animation=True,
            )
            self._front_panel_owner = "mcp"
        except Exception:
            pass
        return False

    def _front_panel_error_recovery(
        self,
        *,
        owner: str = "mcp",
        error_expression: str = "sad",
        error_duration: float = 60.0,
        fallback_expression: Optional[str] = None,
        cause: Optional[str] = None,
    ) -> None:
        if self.front_panel is None:
            return
        try:
            now = time.monotonic()
            active_hold_until = float(getattr(self, "_front_panel_error_hold_until", 0.0) or 0.0)
            fallback = str(
                fallback_expression
                or self._front_panel_current_expression()
                or ("idle" if self.system is not None else "sleep")
            )
            duration = max(0.1, float(error_duration))
            if active_hold_until > now and self._front_panel_current_expression() == error_expression:
                self._front_panel_error_hold_until = max(active_hold_until, now + duration)
                self._front_panel_error_restore_expression = fallback
                controller = getattr(self.front_panel, "front_panel", None)
                if controller is not None and hasattr(controller, "_trace_event"):
                    controller._trace_event(
                        "mcp_error_recovery_extend",
                        cause=cause,
                        fallback=fallback,
                        hold_until=self._front_panel_error_hold_until,
                    )
                return
            self._front_panel_error_hold_until = now + duration
            self._front_panel_error_restore_expression = fallback
            self.front_panel.claim_control(owner, start_animation=True)
            self._front_panel_owner = owner
            controller = getattr(self.front_panel, "front_panel", None)
            if controller is not None and hasattr(controller, "_trace_event"):
                controller._trace_event(
                    "mcp_error_recovery_begin",
                    cause=cause,
                    fallback=fallback,
                    hold_until=self._front_panel_error_hold_until,
                )
            self.front_panel.set_expression(
                error_expression,
                duration=duration,
                immediate=True,
                source="mcp_error_recovery",
                reason=f"fallback={fallback};cause={cause}",
            )
            self.front_panel.front_panel.default_expression = fallback
        except Exception:
            pass

    def _front_panel_expression_for_tool(self, tool_name: str) -> Optional[str]:
        name = str(tool_name or "").lower()
        if not name:
            return None
        if self._front_panel_is_passive_tool(name):
            return None
        if "error" in name or name == "emergency_stop":
            return "sad"
        if "visualizer" in name or "capture" in name or "camera" in name or "microscope" in name:
            return "looking"
        if "temperature" in name or "melting" in name:
            return "heating"
        if "light" in name:
            return "light"
        if name.startswith("plan_") or name.startswith("execute_") or "droplet" in name or "matrix" in name:
            return "working"
        if name in {"load_system", "restart_system"}:
            return "thinking"
        if name == "close_system":
            return "sleep"
        return "thinking"

    @staticmethod
    def _front_panel_is_passive_tool(tool_name: str) -> bool:
        name = str(tool_name or "").lower()
        return name in {
            "status",
            "runtime_status",
            "state_summary",
            "matrix_summary",
            "matrix_voltage_status",
            "execution_status_summary",
            "context_status",
            "list_context_files",
            "read_context_file",
            "select_guide_context",
            "health_check",
            "capabilities",
            "read_state",
            "visualizer_frame",
            "visualizer_status",
            "start_visualizer",
            "stop_visualizer",
            "bring_visualizer_to_front",
            "prepare_visualizers",
            "set_streamer_source",
            "set_execution_view_mode",
            "execution_scene",
        }

    def on_tool_start(self, tool_name: str) -> None:
        expression = self._front_panel_expression_for_tool(tool_name)
        if expression is None or self.front_panel is None:
            return
        if self._front_panel_flush_error_hold_if_needed():
            return
        passive = self._front_panel_is_passive_tool(tool_name)
        if self._front_panel_should_skip_expression_update(
            expression,
            tool_name=tool_name,
            passive=passive,
        ):
            return
        owner = self._front_panel_owner or "mcp"
        try:
            self.front_panel.set_expression(
                expression,
                immediate=False,
                source="mcp_tool_start",
                reason=tool_name,
            )
            self._front_panel_owner = owner
        except Exception:
            pass

    def on_tool_success(self, tool_name: str) -> None:
        if self.front_panel is None:
            return
        if self._front_panel_flush_error_hold_if_needed():
            return
        passive = self._front_panel_is_passive_tool(tool_name)
        if self.system is None and passive:
            return
        expression = "idle" if self.system is not None else "sleep"
        if self._front_panel_should_skip_expression_update(
            expression,
            tool_name=tool_name,
            passive=passive,
        ):
            return
        start_animation = bool(self.system is None or self.system_name != "boxmini" or self.front_panel.owner == "mcp")
        try:
            self.front_panel.set_expression(
                expression,
                immediate=False,
                source="mcp_tool_success",
                reason=tool_name,
            )
            if start_animation:
                self.front_panel.start_animation(
                    expression,
                    source="mcp_tool_success",
                    reason=tool_name,
                )
        except Exception:
            pass

    def on_tool_error(self, tool_name: str) -> None:
        if self.front_panel is None:
            return
        try:
            benign_without_system = {
                "close_system",
            }
            if self.system is None:
                if tool_name in benign_without_system or self._front_panel_is_passive_tool(tool_name):
                    controller = getattr(self.front_panel, "front_panel", None)
                    if controller is not None and hasattr(controller, "_trace_event"):
                        controller._trace_event(
                            "mcp_error_ignored",
                            cause=tool_name,
                            reason="benign_without_system",
                        )
                    return
                self._front_panel_error_recovery(cause=tool_name)
            else:
                if self._front_panel_flush_error_hold_if_needed():
                    return
                self.front_panel.set_expression(
                    "sad",
                    immediate=False,
                    source="mcp_tool_error",
                    reason=tool_name,
                )
        except Exception:
            pass

    # ---------------------------------------------------------------------
    # System lifecycle

    def load_system(
        self,
        system: str = "simulator",
        config_file: Optional[str] = None,
        log_level: Optional[str] = None,
        reset_matrix: bool = False,
    ) -> Dict[str, Any]:
        """Instantiate a DropLogic system under this runtime."""
        system_key = (system or "simulator").lower()
        config_file = config_file or self.config_file
        log_level = log_level or self.log_level

        if system_key in self.REAL_SYSTEMS and not self.allow_real_hardware:
            raise DropLogicMCPError(
                "Real hardware is disabled for this MCP server. Restart with "
                "--allow-real-hardware before loading DMLite or BOXMini."
            )

        with self._lock:
            if self.system is not None:
                self.close_system()

            self._acquire_real_hardware_lock(system_key)
            try:
                if system_key == "simulator":
                    from droplogic.hardware.simulator import Simulator

                    self.system = Simulator(
                        config_file=config_file,
                        log_level=log_level,
                        reset_matrix=reset_matrix,
                    )
                    self.system_name = "simulator"
                elif system_key == "dmlite":
                    from droplogic.hardware.DMLite import DMLite

                    self.system = DMLite(
                        config_file=config_file,
                        log_level=log_level,
                        reset_matrix=reset_matrix,
                    )
                    self.system_name = "dmlite"
                elif system_key in {"boxmini", "box_mini", "box_mini1"}:
                    from droplogic.hardware.box_mini1 import BOXMini

                    self._front_panel_claim(
                        "mcp",
                        expression="thinking",
                        immediate=True,
                        start_animation=True,
                    )
                    self.system = BOXMini(
                        config_file=config_file,
                        log_level=log_level,
                        reset_matrix=reset_matrix,
                        front_panel_service=self.front_panel,
                    )
                    self.system_name = "boxmini"
                else:
                    raise DropLogicMCPError(
                        f"Unknown system '{system}'. Use simulator, dmlite, or boxmini."
                    )
            except Exception:
                self.system = None
                self.system_name = None
                self.loaded_at = None
                self._front_panel_error_recovery()
                self._release_real_hardware_lock()
                raise

            self._namespace_visualizer_windows(self.system)
            self._attach_dashboard_scene_writer(self.system)
            self._set_context_system(self.system_name)
            self.config_file = config_file
            self.log_level = log_level
            self.loaded_at = time.time()
            if self.system_name != "boxmini":
                self._front_panel_claim("mcp", expression="idle", immediate=True, start_animation=True)
            self._initialize_experiment_persistence()
            if reset_matrix:
                self._experiment_state.start_new()
            elif self._experiment_state.restore_required:
                try:
                    self.restore_latest_experiment()
                except Exception as exc:
                    self._experiment_restore_error = str(exc)
                    self._record_error("restore_latest_experiment", exc)
            if not self._experiment_state.restore_required:
                self._experiment_state.start(self._automatic_experiment_snapshot)
            self.last_visualizer_prepare_result = None
            if self.system_name == "boxmini":
                try:
                    self.last_visualizer_prepare_result = self.prepare_visualizers(
                        start_matrix=True,
                        start_streamer=True,
                        streamer_source="microscope",
                        streamer_coordinates=False,
                        streamer_electrode_overlay=True,
                        bring_to_front=False,
                        warmup_seconds=1.0,
                    )
                except Exception as exc:
                    self._record_error("auto_prepare_visualizers", exc)
                    self.last_visualizer_prepare_result = {
                        "ok": False,
                        "error": self.to_jsonable(self.last_error),
                    }
            return self.status()

    def close_system(self) -> Dict[str, Any]:
        """Close the current DropSystem, if any."""
        with self._lock:
            if self._experiment_state is not None:
                try:
                    self._experiment_state.flush()
                    self._experiment_state.stop()
                except Exception as exc:
                    self._record_error("experiment_state_stop", exc)
            self._temperature_routine_stop_event.set()
            self._melting_curve_stop_event.set()
            self._execution_wait_cancel_event.set()
            temperature_thread = self._temperature_routine_thread
            if temperature_thread is not None and temperature_thread.is_alive():
                temperature_thread.join(timeout=2.0)
            melting_curve_thread = self._melting_curve_thread
            if melting_curve_thread is not None and melting_curve_thread.is_alive():
                melting_curve_thread.join(timeout=2.0)
            execution_wait_thread = self._execution_wait_thread
            if execution_wait_thread is not None and execution_wait_thread.is_alive():
                execution_wait_thread.join(timeout=2.0)

            system = self.system
            if system is not None:
                self._stop_mjpeg_server()
                self._detach_dashboard_scene_writer(system)
                for visualizer_name in ("streamer", "matrix"):
                    instance = self._get_visualizer_instance(system, visualizer_name)
                    stop = getattr(instance, "stop", None)
                    if stop is None:
                        continue
                    try:
                        stop()
                    except Exception as exc:
                        self._record_error(f"stop_visualizer:{visualizer_name}", exc)
                if hasattr(system, "close"):
                    system.close()
            self.system = None
            self.system_name = None
            self.loaded_at = None
            self._experiment_state = None
            self._experiment_restore_error = None
            self.last_visualizer_prepare_result = None
            self._dashboard_live_state_cache = None
            self._dashboard_live_state_cached_at = 0.0
            self._front_panel_release_to_mcp("sleep")
            self._release_real_hardware_lock()
            return self.status()

    def shutdown(self) -> Dict[str, Any]:
        """Close the loaded system and blank the front panel for MCP shutdown."""
        status = self.close_system()
        self._front_panel_blackout()
        return status

    def _initialize_experiment_persistence(self) -> None:
        """Create the durable experiment store for the currently selected config."""
        if self._experiment_state is not None:
            try:
                self._experiment_state.stop()
            except Exception:
                pass
        self._experiment_state = LatestExperiment(self.config_file)
        self._experiment_restore_error = None

    def _automatic_experiment_snapshot(self):
        """Return a consistent checkpoint, or None while runtime state is mutating."""
        if self.system is None:
            return None
        acquired = self._lock.acquire(blocking=False)
        if not acquired:
            return None
        try:
            executor = getattr(getattr(self.system, "advanced_drop", None), "executor", None)
            if executor is not None and getattr(executor, "state", None) is not None:
                if bool(getattr(executor.state, "is_executing", False)):
                    # The executor callback can be in the middle of applying a frame.
                    return None
                if (
                    int(getattr(executor.state, "current_frame", 0) or 0) == 0
                    and getattr(executor, "last_applied_frame_index", None) is not None
                ):
                    return None
            return snapshot_experiment(self, encode=True)
        except Exception as exc:
            self._record_error("experiment_snapshot", exc)
            return None
        finally:
            self._lock.release()

    def experiment_state_status(self) -> Dict[str, Any]:
        state = self._experiment_state
        if state is None:
            return {"available": False, "restore_required": False, "can_restore": False}
        result = state.status()
        if self._experiment_restore_error:
            result["restore_error"] = self._experiment_restore_error
        return self.to_jsonable(result)

    def _restore_checkpoint_payload(self, payload: Dict[str, Any], *, restore_hardware: bool) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise DropLogicMCPError("Saved experiment checkpoint is not an object.")
        if payload.get("system_name") and self.system_name and str(payload["system_name"]).lower() != str(self.system_name).lower():
            raise DropLogicMCPError(
                f"Checkpoint belongs to system {payload['system_name']!r}, not {self.system_name!r}."
            )
        advanced = self.require_system().advanced_drop
        executor = getattr(advanced, "executor", None)
        if executor is None:
            raise DropLogicMCPError("Loaded system does not expose a PlanExecutor.")
        plan_data = payload.get("plan")
        plan = plan_from_data(plan_data) if plan_data is not None else None
        droplets_data = payload.get("droplets") or []
        droplets = [droplet_from_data(item) for item in droplets_data]
        matrix = matrix_from_data(payload.get("matrix"))
        executor_state = payload.get("executor") or {}
        state_data = executor_state.get("state") or {}
        saved_cursor = int(state_data.get("current_frame", 0) or 0)
        saved_applied = executor_state.get("last_applied_frame_index")
        if saved_applied is not None and saved_cursor != int(saved_applied) + 1:
            raise DropLogicMCPError(
                "Checkpoint cursor/applied-frame mismatch; refusing to restore ambiguous execution state."
            )
        if plan is not None and matrix is not None and plan.frames:
            expected = np.asarray(plan.frames[min(len(plan.frames) - 1, saved_cursor)])
            if expected.shape != matrix.shape:
                raise DropLogicMCPError("Checkpoint plan and matrix dimensions differ.")
        if not restore_hardware:
            current_matrix = np.asarray(self.require_system().state["electrode_matrix"]["matrix"])
            if matrix is not None and not np.array_equal(current_matrix, matrix):
                raise DropLogicMCPError(
                    "Checkpoint matrix differs from the live matrix; restore_hardware=true is required."
                )

        if restore_hardware:
            apply_saved_hardware(self, payload)

        advanced.droplets.clear()
        advanced.droplets.extend(droplets)
        if plan is not None:
            advanced.plan = plan
            # Transport warnings are advisory output from the planning policy
            # in force when the snapshot was written. Do not expose stale
            # cadence text after loading a checkpoint; a fresh schedule call
            # computes the current policy from the restored trajectories.
            if hasattr(advanced.plan, "transport_warnings"):
                advanced.plan.transport_warnings = []
        executor.current_plan = plan
        executor.state.is_executing = False
        for key, value in state_data.items():
            if hasattr(executor.state, key):
                setattr(executor.state, key, value)
        executor.state.is_executing = False
        executor.current_plan = plan
        executor.last_applied_frame_index = executor_state.get("last_applied_frame_index")
        executor.last_applied_frame_at = executor_state.get("last_applied_frame_at")
        executor.last_applied_frame_active_droplet_ids = list(executor_state.get("last_applied_frame_active_droplet_ids") or [])
        executor.last_applied_frame_matrix = matrix_from_data(executor_state.get("last_applied_frame_matrix"))
        last_plan = executor_state.get("last_applied_frame_plan")
        executor.last_applied_frame_plan = plan_from_data(last_plan) if last_plan else None
        executor.last_applied_frame_droplets = [droplet_from_data(item) for item in executor_state.get("last_applied_frame_droplets") or []]
        executor.stage_tracking_mode = executor_state.get("stage_tracking_mode", executor.stage_tracking_mode)
        executor.fixed_stage_position = executor_state.get("fixed_stage_position")
        executor.breakpoints = set(executor_state.get("breakpoints") or [])
        executor.frame_delay = executor_state.get("frame_delay", executor.frame_delay)
        executor.verify_positions = bool(executor_state.get("verify_positions", executor.verify_positions))
        if hasattr(advanced, "timeline_state"):
            advanced.timeline_state = copy.deepcopy(payload.get("timeline_state") or advanced.timeline_state)
        restored_melting = copy.deepcopy(payload.get("melting"))
        self._melting_curve_resume_spec = (
            restored_melting.pop("resume_spec", None)
            if isinstance(restored_melting, dict)
            else None
        )
        self._melting_curve_status = restored_melting
        if isinstance(self._melting_curve_status, dict):
            self._melting_curve_status["running"] = False
            self._melting_curve_status["paused"] = True
            self._melting_curve_thread = None
        if self._experiment_state is not None:
            self._experiment_state.restored(payload)
        self._experiment_restore_error = None
        return {
            "ok": True,
            "experiment_id": payload.get("experiment_id"),
            "next_frame": int(getattr(executor.state, "current_frame", 0) or 0),
            "frame_count": len(getattr(plan, "frames", []) or []) if plan is not None else 0,
            "droplet_count": len(droplets),
            "paused": True,
        }

    def restore_latest_experiment(self) -> Dict[str, Any]:
        """Restore the durable plan and droplets into the live AdvancedDrop runtime."""
        self.require_system()
        state = self._experiment_state or LatestExperiment(self.config_file)
        self._experiment_state = state
        if not state.restore_required:
            return {"ok": False, "reason": "no_saved_experiment", "experiment_state": self.experiment_state_status()}
        payload = read_checkpoint(state.path)
        return self._restore_checkpoint_payload(payload, restore_hardware=True)

    def save_runtime_checkpoint(self, output_path: str) -> Dict[str, Any]:
        """Write a separate versioned checkpoint of the loaded runtime."""
        self.require_system()
        for label, thread in (
            ("temperature routine", self._temperature_routine_thread),
            ("melting-curve capture", self._melting_curve_thread),
            ("planning job", self._advanced_drop_job_thread),
        ):
            if thread is not None and thread.is_alive():
                raise DropLogicMCPError(f"Cannot save checkpoint while {label} is still active.")
        if getattr(self.require_executor().state, "is_executing", False):
            raise DropLogicMCPError("Pause execution before saving a runtime checkpoint.")
        payload = snapshot_experiment(self, encode=True)
        path = write_checkpoint(output_path, payload)
        return {"ok": True, "path": str(path), "next_frame": payload["executor"]["state"]["current_frame"]}

    def restore_runtime_checkpoint(self, input_path: str, restore_hardware: bool = True) -> Dict[str, Any]:
        """Restore a caller-selected checkpoint into the live runtime."""
        self.require_system()
        if getattr(self.require_executor().state, "is_executing", False):
            raise DropLogicMCPError("Pause execution before restoring a runtime checkpoint.")
        payload = read_checkpoint(input_path)
        return self._restore_checkpoint_payload(payload, restore_hardware=restore_hardware)

    def require_system(self):
        if self.system is None:
            raise DropLogicMCPError("No system loaded. Call load_system() first.")
        return self.system

    def _ensure_experiment_restored(self) -> None:
        state = self._experiment_state
        if state is not None and state.restore_required:
            raise DropLogicMCPError(
                "The latest experiment has not finished restoring. "
                "Call restore_latest_experiment() before planning or executing."
            )

    def _set_context_system(self, system_name: Optional[str]) -> None:
        self.context = DropLogicMCPContextStore(
            system_name=system_name or "boxmini",
            context_dir=self.context_dir,
        )

    def require_advanced_drop(self):
        system = self.require_system()
        advanced_drop = getattr(system, "advanced_drop", None)
        if advanced_drop is None:
            raise DropLogicMCPError("Loaded system does not expose advanced_drop.")
        return advanced_drop

    def require_executor(self):
        self._ensure_experiment_restored()
        advanced_drop = self.require_advanced_drop()
        executor = getattr(advanced_drop, "executor", None)
        if executor is None:
            raise DropLogicMCPError("Loaded system does not expose a PlanExecutor.")
        return executor

    def _attach_dashboard_scene_writer(self, system: Any) -> None:
        executor = getattr(getattr(system, "advanced_drop", None), "executor", None)
        if executor is not None:
            from droplogic.mcp.execution_trace import AppliedFrameRecorder
            previous = getattr(executor, "on_frame_applied", None)
            if not isinstance(previous, AppliedFrameRecorder):
                executor.on_frame_applied = AppliedFrameRecorder(self, executor, previous)
        if not self.dashboard_scene_path:
            return
        self._start_dashboard_scene_writer_thread()
        self._start_dashboard_stage_writer_thread()

    def _detach_dashboard_scene_writer(self, system: Any) -> None:
        self._stop_dashboard_stage_writer_thread()
        executor = getattr(getattr(system, "advanced_drop", None), "executor", None)
        if executor is None:
            self._stop_dashboard_scene_writer_thread()
            return
        try:
            if getattr(executor, "on_frame_applied", None) is not None:
                executor.on_frame_applied = None
        except Exception:
            pass
        self._stop_dashboard_scene_writer_thread()

    def request_dashboard_scene_snapshot(self) -> None:
        if not self.dashboard_scene_path:
            return
        self._start_dashboard_scene_writer_thread()

    def _start_dashboard_scene_writer_thread(self) -> None:
        if not self.dashboard_scene_path:
            return
        thread = self._dashboard_scene_writer_thread
        if thread is not None and thread.is_alive():
            return
        self._dashboard_scene_writer_stop_event.clear()
        self._dashboard_scene_writer_thread = threading.Thread(
            target=self._dashboard_scene_writer_loop,
            name=f"DropLogicHarnessSceneWriter-{self.session_id}",
            daemon=True,
        )
        self._dashboard_scene_writer_thread.start()

    def _stop_dashboard_scene_writer_thread(self) -> None:
        self._dashboard_scene_writer_stop_event.set()
        thread = self._dashboard_scene_writer_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self._dashboard_scene_writer_thread = None

    def _stop_mjpeg_server(self) -> None:
        with self._mjpeg_lock:
            server = self._mjpeg_server
            thread = self._mjpeg_thread
            self._mjpeg_server = None
            self._mjpeg_thread = None
            self._mjpeg_host = None
            self._mjpeg_port = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=1.0)

    def _dashboard_scene_writer_loop(self) -> None:
        while not self._dashboard_scene_writer_stop_event.is_set():
            try:
                self.write_dashboard_scene_snapshot()
            except Exception:
                pass
            interval = max(0.05, float(getattr(self, "_dashboard_scene_interval_seconds", 0.05)))
            if self._dashboard_scene_writer_stop_event.wait(interval):
                break

    def _start_dashboard_stage_writer_thread(self) -> None:
        if not self.dashboard_stage_path:
            return
        thread = self._dashboard_stage_writer_thread
        if thread is not None and thread.is_alive():
            return
        self._dashboard_stage_writer_stop_event.clear()
        self._dashboard_stage_writer_thread = threading.Thread(
            target=self._dashboard_stage_writer_loop,
            name=f"DropLogicStageReadback-{self.session_id}",
            daemon=True,
        )
        self._dashboard_stage_writer_thread.start()

    def _stop_dashboard_stage_writer_thread(self) -> None:
        self._dashboard_stage_writer_stop_event.set()
        thread = self._dashboard_stage_writer_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self._dashboard_stage_writer_thread = None

    def _dashboard_stage_writer_loop(self) -> None:
        path = self.dashboard_stage_path
        if not path:
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        while not self._dashboard_stage_writer_stop_event.is_set():
            started = time.monotonic()
            read_started_at = time.time()
            try:
                position = self._read_stage_live_position()
                if position is not None:
                    observed_at = time.time()
                    payload = {
                        "session_id": self.session_id,
                        "read_started_at": read_started_at,
                        "observed_at": observed_at,
                        "read_duration_ms": round((time.monotonic() - started) * 1000.0, 3),
                        "position": position,
                    }
                    temp_path = f"{path}.{self.session_id}.tmp"
                    with open(temp_path, "w", encoding="utf-8") as handle:
                        json.dump(payload, handle, separators=(",", ":"))
                    os.replace(temp_path, path)
            except Exception:
                pass
            self._dashboard_stage_writer_stop_event.wait(max(0.001, 0.02 - (time.monotonic() - started)))

    # ---------------------------------------------------------------------
    # Read/observe

    def status(self, detail: str = "compact") -> Dict[str, Any]:
        """Return lightweight runtime status without starting the MJPEG server.

        Queue-capable systems always include ``system.queue_summary``. Full
        detail additionally includes the raw per-queue diagnostics.
        """
        detail = str(detail or "compact").lower()
        system = self.system
        system_status = {
            "loaded": system is not None,
            "system": self.system_name,
            "loaded_at": self.loaded_at,
        }
        if system is not None:
            system_status.update(
                {
                    "name": getattr(system, "name", None),
                    "host_os": getattr(system, "host_os", None),
                    "host_platform": self.to_jsonable(
                        getattr(system, "host_platform", None)
                    ),
                }
            )
            if hasattr(system, "get_queue_status"):
                queue_status = self.to_jsonable(system.get_queue_status())
                system_status["queue_summary"] = self._compact_hardware_queue_status(queue_status)
                if detail == "full":
                    system_status["queues"] = queue_status

        visualizer_status = None
        if system is not None:
            try:
                visualizer_status = self.visualizer_status(
                    start_stream_server=False,
                    system=system,
                )
            except Exception as exc:
                visualizer_status = {"error": str(exc)}

        executor_status = None
        plan_summary = None
        droplet_summary = None
        timeline_control = (
            self._no_system_timeline_status()
            if system is None
            else self._no_advanced_drop_timeline_status()
        )
        if system is not None and hasattr(system, "advanced_drop"):
            advanced_drop = system.advanced_drop
            executor = getattr(advanced_drop, "executor", None)
            if executor is not None:
                executor_status = self.to_jsonable(executor.status())
            plan_summary = self.plan_summary(getattr(advanced_drop, "plan", None))
            timeline_control = self._advanced_drop_timeline_status(advanced_drop)
            droplets = getattr(advanced_drop, "droplets", None)
            if droplets is not None and hasattr(droplets, "get_droplets_summary"):
                droplet_summary = self.to_jsonable(droplets.get_droplets_summary())

        status = {
            "session_id": self.session_id,
            "runtime_mode": self._runtime_mode(),
            "allow_real_hardware": self.allow_real_hardware,
            "allow_unsafe_tools": self.allow_unsafe_tools,
            "config_file": self.config_file,
            "experiment_state": self.experiment_state_status(),
            "context": self.context_status(),
            "capture": {
                "root": self.capture_root,
                "snapshots_dir": self.snapshots_dir,
            },
            "last_error": self.to_jsonable(self.last_error),
            "front_panel": {
                "enabled": self.front_panel is not None,
                "owner": self._front_panel_owner,
            },
            "system": system_status,
            "executor": executor_status,
            "plan": plan_summary,
            "droplets": droplet_summary,
            "timeline_control": timeline_control,
            "visualizers": visualizer_status,
            "last_visualizer_prepare_result": self.to_jsonable(
                self.last_visualizer_prepare_result
            ),
        }
        if detail != "full":
            status["executor"] = self._compact_executor_status(executor_status)
            status["plan"] = self._compact_plan_status(plan_summary)
            status["droplets"] = self._compact_droplets_status(droplet_summary)
            status["visualizers"] = self._compact_visualizer_status(visualizer_status)
            status.pop("last_visualizer_prepare_result", None)
        status["state_views"] = self._state_views_from_status(status)
        if system is not None and hasattr(system, "advanced_drop"):
            status["state_views"]["executed"] = self._executed_droplet_state(system.advanced_drop)
        return status

    def _executed_droplet_state(self, advanced_drop: Any) -> Dict[str, Any]:
        """Describe applied footprints, never the registry's future plan state.

        Applied positions are the digital twin's predictions. Camera evidence
        is separate and scoped to the position/shape where it was acquired.
        """
        executor = getattr(advanced_drop, "executor", None)
        with getattr(executor, "execution_lock", None) or nullcontext():
            index = getattr(executor, "last_applied_frame_index", None)
            applied_plan = getattr(executor, "last_applied_frame_plan", None)
            snapshot = getattr(executor, "last_applied_frame_droplets", None)
            active_ids = getattr(executor, "last_applied_frame_active_droplet_ids", None)
            view = {
                "source": "executor.last_applied_frame",
                "position_semantics": "applied_plan_prediction_not_camera_detection",
                "frame_index": index,
                "active_droplet_ids": self.to_jsonable(active_ids),
                "droplets": [],
                "inventory_available": index is not None and applied_plan is not None and snapshot is not None,
            }
            if not view["inventory_available"]:
                return view
            scenes = self._execution_scene_droplets(
                advanced_drop, applied_plan, index, True, 0, 0, False, False,
                frame_matrix=getattr(executor, "last_applied_frame_matrix", None),
                current_event=self._execution_scene_current_event(applied_plan, index),
                droplet_snapshot=snapshot,
            )
            by_id = {int(d.id): d for d in snapshot}
            planned = getattr(advanced_drop, "plan", None)
            planned_paths = getattr(planned, "droplet_trajectories", {}) or {}
            planned_active = getattr(planned, "active_droplets_per_frame", []) or []
            final_ids = set(planned_active[-1]) if planned_active else set()
            checkpoints = getattr(applied_plan, "transport_checkpoints", {}) or {}
            batch = checkpoints.get("last_verification") or {}
            for scene in scenes:
                did = scene["id"]
                if active_ids is not None and did not in active_ids:
                    continue
                applied_path = self._execution_scene_trajectory(getattr(applied_plan, "droplet_trajectories", {}) or {}, did)
                if index >= len(applied_path) or applied_path[index] is None:
                    continue
                record = {
                    "id": did, "active": True,
                    "executed_position": scene["position"],
                    "shape": scene["shape"], "shape_size": scene["shape_size"],
                    "planned_target": self._execution_scene_target(
                        self._execution_scene_trajectory(planned_paths, did), None),
                    "planned_active": did in final_ids,
                    "verified_at_executed_position": None,
                }
                droplet = by_id[did]
                for key in ("name", "description", "parent", "parent_ids", "vital_space"):
                    value = getattr(droplet, key, None)
                    if value is not None:
                        record[key] = self.to_jsonable(value)
                key = str(did)
                confirmed = (checkpoints.get("confirmed") or {}).get(key) or {}
                observation = (checkpoints.get("observations") or {}).get(key)
                if observation is not None:
                    evidence = dict(observation)
                elif key in (batch.get("results") or {}):
                    evidence = {
                        "result": batch["results"][key],
                        "frame_index": batch.get("frame_idx"),
                        "position": (batch.get("positions") or {}).get(key),
                        "shape": (batch.get("shapes") or {}).get(key),
                        "simulated": bool(batch.get("simulated")),
                    }
                    if evidence["shape"] is None and confirmed.get("frame_idx") == evidence["frame_index"]:
                        evidence["shape"] = confirmed.get("shape")
                elif confirmed:
                    evidence = {
                        "result": True, "frame_index": confirmed.get("frame_idx"),
                        "position": confirmed.get("position"), "shape": confirmed.get("shape"),
                        "simulated": bool(confirmed.get("simulated")),
                    }
                else:
                    evidence = None
                if evidence is not None:
                    evidence = self.to_jsonable(evidence)
                    verified_index = evidence["frame_index"]
                    unchanged_since_verification = (
                        isinstance(verified_index, int) and 0 <= verified_index <= index
                        and all(point is not None and list(point) == evidence["position"]
                                for point in applied_path[verified_index:index + 1]))
                    verification_still_current = (
                        verified_index == index or
                        (evidence["result"] is not None and getattr(droplet, "verified", None) is evidence["result"]))
                    evidence["matches_executed_state"] = (
                        unchanged_since_verification
                        and verification_still_current
                        and evidence["position"] == record["executed_position"]
                        and evidence["shape"] == record["shape"])
                    record["last_verification"] = evidence
                    if evidence["matches_executed_state"] and not evidence["simulated"]:
                        record["verified_at_executed_position"] = evidence["result"]
                    evidence.pop("shape", None)
                shape = record["shape"]
                if shape:
                    record["height"] = max(row for row, _ in shape) - min(row for row, _ in shape) + 1
                    record["width"] = max(col for _, col in shape) - min(col for _, col in shape) + 1
                if len(shape) > 64:
                    record.pop("shape")
                view["droplets"].append(record)
            if active_ids is not None:
                found = {d["id"] for d in view["droplets"]}
                view["inventory_omitted_ids"] = [did for did in active_ids if did not in found]
            return view

    def _compact_hardware_queue_status(self, queues: Any) -> Dict[str, Any]:
        priority_names = {"CRITICAL", "HIGH", "MEDIUM", "LOW"}
        compact = {}
        pending_commands = 0
        for name, queue_status in (queues or {}).items():
            if str(name).upper() not in priority_names or not isinstance(queue_status, dict):
                continue
            pending = queue_status.get("unfinished_tasks", queue_status.get("queue_size", queue_status.get("pending_commands", 0)))
            try:
                pending = max(0, int(pending or 0))
            except (TypeError, ValueError):
                pending = 0
            compact[str(name).upper()] = {
                "pending_commands": pending,
                "worker_alive": bool(queue_status.get("worker_alive")),
                "interval_ms": queue_status.get("interval_ms"),
            }
            pending_commands += pending
        return {"pending_commands": pending_commands, "queues": compact}

    def _compact_executor_status(self, status: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not isinstance(status, dict):
            return status
        last_frame = status.get("last_frame") if isinstance(status.get("last_frame"), dict) else {}
        last_applied = (
            status.get("last_applied_frame")
            if isinstance(status.get("last_applied_frame"), dict)
            else {}
        )
        return {
            "execution_id": status.get("execution_id"),
            "is_executing": status.get("is_executing"),
            "current_frame": status.get("current_frame"),
            "total_frames": status.get("total_frames"),
            "frames_executed": status.get("frames_executed"),
            "frame_delay": status.get("frame_delay"),
            "progress": status.get("progress"),
            "breakpoints": status.get("breakpoints"),
            "breakpoint_reached": status.get("breakpoint_reached"),
            **{key: status[key] for key in (
                "stage_tracking_mode", "fixed_stage_position", "verify_positions",
                "last_stage_target_position", "execution_time", "last_update",
                "frame_history_count", "already_stopped", "was_executing",
            ) if key in status},
            "last_frame": {
                "index": last_frame.get("index"),
                "error": last_frame.get("error"),
                "duration_seconds": last_frame.get("duration_seconds"),
                "matrix_queue_wait": self._compact_matrix_queue_result(last_frame.get("matrix_queue_wait")),
            },
            "last_applied_frame": {
                "index": last_applied.get("index"),
                "plan_frame_count": last_applied.get("plan_frame_count"),
                "active_droplet_ids": last_applied.get("active_droplet_ids"),
                "plan_id": last_applied.get("plan_id"),
                "applied_at": last_applied.get("applied_at"),
            },
        }

    def _compact_execution_wait_status(self, status: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not isinstance(status, dict):
            return status
        compact = {
            "wait_id": status.get("wait_id"),
            "execution_id": status.get("execution_id"),
            "wait_scope": status.get("wait_scope", "background_job"),
            "previous_wait": status.get("previous_wait"),
            "running": status.get("running"),
            "completed": status.get("completed"),
            "ok": status.get("ok"),
            "thread_alive": status.get("thread_alive"),
            "cancel_requested": status.get("cancel_requested"),
            "timeout_seconds": status.get("timeout_seconds"),
            "poll_interval_seconds": status.get("poll_interval_seconds"),
            "target_frame": status.get("target_frame"),
            "resume_if_paused": status.get("resume_if_paused"),
            "wait_mode": status.get("wait_mode"),
            "timed_out": status.get("timed_out"),
            "reason": status.get("reason"),
            "error": status.get("error"),
            "elapsed_seconds": status.get("elapsed_seconds"),
            "remaining_timeout_seconds": status.get("remaining_timeout_seconds"),
            "recommended_wait_seconds": status.get("recommended_wait_seconds"),
            "next_check_after_seconds": status.get("next_check_after_seconds"),
            "recommended_status_call": status.get("recommended_status_call"),
            "status_wait": status.get("status_wait"),
        }
        if compact.get("running"):
            recommended_wait_seconds = compact.get("recommended_wait_seconds")
            if recommended_wait_seconds is None:
                recommended_wait_seconds = self._execution_wait_recommended_wait_seconds(
                    status=compact
                )
            compact["recommended_wait_seconds"] = recommended_wait_seconds
            compact["next_check_after_seconds"] = recommended_wait_seconds
            compact["recommended_status_call"] = {
                "tool": "execution_wait_status",
                "arguments": {"wait_seconds": recommended_wait_seconds},
            }
        if "executor_status" in status:
            compact["executor_status"] = self._compact_executor_status(
                status.get("executor_status")
            )
        if "executor_status_error" in status:
            compact["executor_status_error"] = status.get("executor_status_error")
        return compact

    def _compact_plan_status(self, plan: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return self._compact_plan_for_status_summary(plan)

    def _compact_droplets_status(self, droplets: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return self._compact_droplets_for_status_summary(droplets)

    def _compact_visualizer_status(self, visualizers: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not isinstance(visualizers, dict):
            return visualizers
        compact: Dict[str, Any] = {}
        for name, entry in visualizers.items():
            if not isinstance(entry, dict):
                compact[name] = entry
                continue
            compact[name] = {
                "available": entry.get("available"),
                "is_running": entry.get("is_running"),
                "window_enabled": entry.get("window_enabled"),
                "window_mode": entry.get("window_mode"),
                "headless_active": entry.get("headless_active"),
                "display_active": entry.get("display_active"),
                "source": entry.get("source"),
                "electrode_overlay": entry.get("electrode_overlay"),
                "coordinates": entry.get("coordinates"),
                "frame_sources": entry.get("frame_sources"),
                "last_exit_reason": entry.get("last_exit_reason"),
                "last_display_error": entry.get("last_display_error"),
            }
            if name == "streamer":
                compact[name]["stream"] = entry.get("stream")
                compact[name]["frame_metrics"] = entry.get("frame_metrics")
                for key in (
                    "frame_shape", "electrode_width_px", "electrode_height_px",
                    "electrode_spacing_x_px", "electrode_spacing_y_px",
                ):
                    compact[name][key] = entry.get(key)
        return compact

    def _compact_update_result(self, result: Any) -> Optional[Dict[str, Any]]:
        """Keep the acknowledgement fields from a state update only."""
        if not isinstance(result, dict):
            return None
        keys = (
            "success", "ok", "key", "cached_only", "enqueued_at", "priority",
            "queue", "queued", "changed", "error",
        )
        return {key: self.to_jsonable(result[key]) for key in keys if key in result}

    def _compact_matrix_queue_result(self, result: Any) -> Any:
        if not isinstance(result, dict):
            return result
        wait = result.get("queue_wait") or {}
        return {
            **{key: self.to_jsonable(result[key]) for key in (
                "ok", "error", "successful_attempt", "attempts_count",
                "pending_commands", "timed_out", "hardware_errors_count", "high_queue",
            ) if key in result},
            **({"attempts_count": len(result["attempts"])} if "attempts" in result else {}),
            **({"queue_wait": self._compact_queue_wait(wait)} if wait else {}),
        }

    def _compact_queue_wait(self, result: Any) -> Any:
        if not isinstance(result, dict):
            return result
        compact = {key: self.to_jsonable(result[key]) for key in (
            "ok", "error", "timed_out", "pending_commands", "elapsed_seconds",
            "timeout_seconds", "hardware_errors", "queue_errors",
        ) if key in result}
        if isinstance(result.get("queues"), dict):
            compact["queues"] = self._compact_hardware_queue_status(result["queues"])["queues"]
            for name, queue in result["queues"].items():
                command = queue.get("last_command") if isinstance(queue, dict) else None
                if name in compact["queues"] and isinstance(command, dict):
                    compact["queues"][name]["last_command"] = {
                        key: self.to_jsonable(command[key]) for key in (
                            "path", "ok", "queued_at", "processed_at", "error", "priority",
                        ) if key in command
                    }
        return compact

    def _compact_hardware_actions(self, actions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        projected = []
        for action in actions:
            item = dict(action)
            if "result" in item:
                item["result"] = self._compact_update_result(item["result"])
            if "wait_for_hardware_queue" in item:
                item["wait_for_hardware_queue"] = self._compact_queue_wait(item["wait_for_hardware_queue"])
            for key in ("set_streamer_source", "start_visualizer", "restart_streamer"):
                if isinstance(item.get(key), dict):
                    item[key] = {field: self.to_jsonable(item[key][field]) for field in (
                        "ok", "error", "reason", "source", "visualizer", "already_running",
                    ) if field in item[key]}
            projected.append(self.to_jsonable(item))
        return projected

    def _compact_plan_result(self, plan: Any = None) -> Dict[str, Any]:
        """Stable plan projection for mutation/job responses."""
        summary = self.plan_summary(plan)
        trajectories = summary.get("trajectories") or {}
        return {
            "available": summary.get("available"),
            "planning_success": summary.get("planning_success"),
            "frame_count": summary.get("frame_count"),
            "active_droplet_ids": summary.get("active_droplet_ids", []),
            "targets_reached": summary.get("targets_reached", {}),
            "trajectory_count": len(trajectories) if isinstance(trajectories, dict) else 0,
            "event_count": len(summary.get("events") or []),
            "transport_warnings": summary.get("transport_warnings", []),
        }

    def _compact_droplet_result(self, droplets: Any) -> Dict[str, Any]:
        """Return counts and ids instead of the complete droplet registry."""
        if not isinstance(droplets, dict):
            return {"available": False}
        active_ids = droplets.get("active_droplet_ids")
        if not isinstance(active_ids, list):
            active_ids = [
                item.get("id") for item in droplets.get("droplets") or []
                if isinstance(item, dict) and item.get("active")
            ]
        total = droplets.get("total_droplets")
        if total is None:
            total = len(droplets.get("droplets") or [])
        return {
            "total_droplets": total,
            "active_droplet_ids": active_ids,
            "active_count": len(active_ids),
            "has_plan": droplets.get("has_plan"),
        }

    def _compact_droplet_record(self, droplet: Any) -> Dict[str, Any]:
        """Keep the fields needed for the next decision from one droplet."""
        value = self.to_jsonable(droplet)
        if not isinstance(value, dict):
            return {"value": self._summarize_state_value(value)}
        keys = (
            "id", "active", "origin", "origin_corner", "current_position",
            "registered_position", "position",
            "target", "target_position", "shape_size", "name", "description",
            "parent", "parent_ids", "verified", "at_target", "priority", "vital_space",
        )
        compact = {key: value[key] for key in keys if key in value}
        shape = value.get("shape")
        if "shape_size" not in compact and isinstance(shape, (list, tuple, set, dict)):
            compact["shape_size"] = len(shape)
        return compact

    def _compact_melting_curve_status(self, status: Dict[str, Any]) -> Dict[str, Any]:
        """Expose current capture state without replaying every sample/image."""
        def capture_ref(value: Any) -> Any:
            if not isinstance(value, dict):
                return self._summarize_state_value(value)
            return {
                key: self.to_jsonable(value[key])
                for key in (
                    "path", "metadata_path", "output_dir", "mime_type", "format",
                    "shape", "visualizer", "frame_source", "temperature_label",
                    "ok", "image_count", "error_count", "errors_sample", "error",
                    "source", "capture_mode", "paths_sample",
                ) if key in value
            }
        keys = (
            "ok", "protocol", "routine_id", "running", "completed", "paused",
            "cancel_requested", "started_at", "finished_at", "current_step_index",
            "active_step", "completed_steps", "requested_steps", "expected_capture_count",
            "completed_capture_count", "error",
            "metadata_path", "capture_mode", "frame_source", "visualizer",
            "channels", "droplet_ids", "last_sample", "last_capture",
            "thread_alive", "recommended_wait_seconds", "next_check_after_seconds",
            "output_dir", "path", "mime_type",
            "schedule_duration_seconds", "schedule_interval_seconds", "phase",
            "elapsed_incubation_seconds", "remaining_incubation_seconds",
        )
        compact = {key: self.to_jsonable(status[key]) for key in keys if key in status}
        if "last_capture" in compact:
            compact["last_capture"] = capture_ref(compact["last_capture"])
        results = status.get("results")
        if isinstance(results, list):
            compact["result_count"] = len(results)
            if results:
                last = results[-1]
                if isinstance(last, dict):
                    compact["last_result"] = {
                        key: self.to_jsonable(last[key])
                        for key in (
                            "index", "step_index", "target_c", "actual_c", "hold_seconds",
                            "scheduled_elapsed_seconds", "capture_started_elapsed_seconds",
                            "actual_elapsed_seconds",
                            "cycle_elapsed_seconds", "final_cycle", "samples_count", "sample_count",
                            "capture_path", "ok", "error",
                        ) if key in last
                    }
                    if "capture" in last:
                        compact["last_result"]["capture"] = capture_ref(last["capture"])
                    if isinstance(last.get("hold"), dict):
                        compact["last_result"]["hold"] = {
                            key: self.to_jsonable(value) for key, value in last["hold"].items()
                            if key != "samples"
                        }
                    compact["last_result"]["sample_count"] = len(last.get("samples") or [])
        return compact

    def health_check(self, detail: str = "guard") -> Dict[str, Any]:
        """Return a health snapshot for agent supervision."""
        system = self.system
        queue_workers = {}
        if system is not None:
            workers = getattr(system, "_queue_workers", {}) or {}
            for priority, worker in workers.items():
                queue_workers[getattr(priority, "name", str(priority))] = {
                    "alive": bool(worker and worker.is_alive()),
                }

        workers_ok = all(item["alive"] for item in queue_workers.values()) if queue_workers else True
        health = {
            "ok": system is not None and workers_ok,
            "session_id": self.session_id,
            "system": self.system_name,
            "system_loaded": system is not None,
            "queue_workers": queue_workers,
            "last_error": self.to_jsonable(self.last_error),
            "recommended_action": None
            if system is not None and workers_ok
            else "restart_system",
        }
        if detail == "guard":
            return health
        health.update({
            "executor": self.to_jsonable(
                getattr(getattr(system, "advanced_drop", None), "executor", None).status()
                if system is not None
                and hasattr(system, "advanced_drop")
                and getattr(system.advanced_drop, "executor", None) is not None
                else None
            ),
            "modules": self.module_busy_status() if system is not None else {},
        })
        return health

    def restart_system(
        self,
        system: Optional[str] = None,
        config_file: Optional[str] = None,
        log_level: Optional[str] = None,
        reset_matrix: bool = False,
    ) -> Dict[str, Any]:
        """Close and re-load a system after an agent-observed failure."""
        target_system = system or self.system_name
        if not target_system:
            raise DropLogicMCPError("No system is loaded. Pass system='simulator', 'dmlite', or 'boxmini'.")

        with self._lock:
            self.close_system()
            return self.load_system(
                target_system,
                config_file=config_file or self.config_file,
                log_level=log_level or self.log_level,
                reset_matrix=reset_matrix,
            )

    def reload_presets(self) -> Dict[str, Any]:
        """Reload saved presets only; preserve live hardware and experiment state."""
        presets = self.require_system().refresh_presets()
        return {
            "ok": True,
            "categories": sorted(presets),
            "message": (
                "Saved presets reloaded. Future preset-based operations use these "
                "values; current hardware settings and running operations are unchanged."
            ),
        }


    def read_state(
        self,
        path: Optional[str] = None,
        include_large_values: bool = False,
    ) -> Dict[str, Any]:
        """Read a DropSystem state path, guarding raw large values by default."""
        system = self.require_system()
        state = system.state
        if not path:
            return {
                "path": None,
                "value": self._safe_state_for_agents(state),
                "large_values_omitted": True,
                "message": (
                    "Full raw state is guarded because it can include very large values "
                    "such as the 128 x 128 electrode matrix. Use state_summary(), "
                    "matrix_summary(), or read_state(path=...) for exact small paths."
                ),
            }

        normalized_path = self._normalize_state_path(path)
        if self._is_large_state_path(normalized_path) and not include_large_values:
            return {
                "path": path,
                "large_value_guarded": True,
                "message": (
                    f"Raw state path '{path}' is large and guarded for agent context safety. "
                    "Use matrix_summary() for exact compact active ranges, "
                    "state_summary(path='electrode_matrix.matrix') for a summary, or "
                    "read_large_state(path='electrode_matrix.matrix') only with large-state access enabled."
                ),
                "summary": self.matrix_summary(source="state", include_ranges=True),
            }
        if self._is_large_state_path(normalized_path):
            self._require_large_state_access(path)

        current = self._resolve_state_path(state, path)
        return {"path": path, "value": self.to_jsonable(current)}

    def state_summary(self, path: Optional[str] = None) -> Dict[str, Any]:
        """Read DropSystem state with large arrays/lists summarized."""
        system = self.require_system()
        state = system.state
        current = state
        if path:
            current = self._resolve_state_path(state, path)

        return {
            "path": path,
            "value": self._summarize_state_value(current),
        }

    def read_large_state(self, path: str) -> Dict[str, Any]:
        """Read an explicitly large state value when large-state tools are enabled."""
        normalized_path = self._normalize_state_path(path)
        if not self._is_large_state_path(normalized_path):
            raise DropLogicMCPError(
                f"read_large_state is only for guarded large paths. Use read_state(path='{path}') instead."
            )
        self._require_large_state_access(path)
        system = self.require_system()
        current = self._resolve_state_path(system.state, path)
        return {
            "path": path,
            "large_state_access": True,
            "warning": (
                "This raw value can be very large and should not be sent back to an LLM context "
                "unless the user explicitly requested the literal data."
            ),
            "value": self.to_jsonable(current),
        }

    def matrix_summary(
        self,
        source: str = "state",
        include_ranges: bool = True,
        include_active_cells: bool = False,
        active_cells_limit: int = 512,
        include_hash: bool = True,
    ) -> Dict[str, Any]:
        """Return an exact compact representation of the latest electrode matrix."""
        matrix = self._get_matrix_for_summary(source)
        return self._matrix_compact_representation(
            matrix,
            source=source,
            include_ranges=include_ranges,
            include_active_cells=include_active_cells,
            active_cells_limit=active_cells_limit,
            include_hash=include_hash,
        )

    def matrix_voltage_status(self, fresh: bool = True) -> Dict[str, Any]:
        """Read hardware, or share a measured telemetry sample for at most 1 s.

        Execution/measurement guards keep the default fresh read. Dashboard and
        CURRENT_STATE share bounded telemetry, never commanded fallback values.
        """
        with self._matrix_voltage_observation_lock:
            system = self.require_system()
            matrix_state = (getattr(system, "state", {}) or {}).get("electrode_matrix") or {}
            driver = getattr(getattr(system, "electrode_matrix", None), "matrix", None)
            command_key = (
                id(system),
                repr(matrix_state.get("voltage")),
                repr(matrix_state.get("initial_voltages")),
                repr(getattr(driver, "initialized_voltages", None)),
            )
            cached = self._matrix_voltage_observation_cache
            if not fresh and cached is not None:
                age = time.monotonic() - cached[0]
                if cached[1] == command_key and 0 <= age < 1.0:
                    result = copy.deepcopy(cached[2])
                    result.update(cached=True, cache_age_seconds=round(age, 3))
                    return result
            for attempt in range(1 if fresh else 3):
                result = self._read_matrix_voltage_status()
                if result.get("ok") and result.get("source") == "hardware_query":
                    result.update(measured_at=time.time(), cached=False, cache_age_seconds=0.0)
                    self._matrix_voltage_observation_cache = (
                        time.monotonic(), command_key, copy.deepcopy(result),
                    )
                    return result
                if fresh or attempt == 2 or not result.get("error"):
                    break
                time.sleep((0.05, 0.1)[attempt])
            # A failed read must never resurrect an older successful sample.
            self._matrix_voltage_observation_cache = None
            return result

    def _read_matrix_voltage_status(self) -> Dict[str, Any]:
        """Perform one native voltage read, preserving its failure status."""
        system = self.require_system()
        state = getattr(system, "state", {}) or {}
        matrix_state = state.get("electrode_matrix") if isinstance(state, dict) else {}
        matrix_state = matrix_state if isinstance(matrix_state, dict) else {}
        state_voltage = matrix_state.get("voltage")
        state_initial = matrix_state.get("initial_voltages")
        fallback_values = self._normalize_voltage_values(
            state_initial if state_initial is not None else state_voltage
        )

        module = getattr(system, "electrode_matrix", None)
        try:
            raw_values = None
            if module is not None and hasattr(module, "_query_voltage_once"):
                raw_values = module._query_voltage_once()
            elif module is not None and hasattr(module, "_query_voltage"):
                raw_values = module._query_voltage()
            elif module is not None and hasattr(getattr(module, "matrix", None), "_query_voltage"):
                raw_values = module.matrix._query_voltage()
            elif module is not None and hasattr(getattr(module, "matrix", None), "initialized_voltages"):
                raw_values = module.matrix.initialized_voltages
            elif module is not None and hasattr(getattr(module, "matrix", None), "voltage"):
                raw_values = [module.matrix.voltage]
            values = self._normalize_voltage_values(raw_values)
            if not values:
                values = fallback_values
            return self._matrix_voltage_payload(
                values,
                ok=True,
                source="hardware_query" if raw_values is not None else "state",
                state_voltage=state_voltage,
            )
        except Exception as exc:
            payload = self._matrix_voltage_payload(
                fallback_values,
                ok=False,
                source="state_fallback",
                state_voltage=state_voltage,
            )
            payload["error"] = str(exc)
            return payload

    def set_matrix_voltage(self, values: List[int]) -> Dict[str, Any]:
        """Set the electrode matrix voltage profile with one, four, or nine channel values."""
        voltage_values = self._normalize_voltage_values(values)
        if len(voltage_values) == 1:
            voltage_values = voltage_values * 9
        elif len(voltage_values) == 4:
            voltage_values = voltage_values + [0] * 5
        elif len(voltage_values) != 9:
            raise DropLogicMCPError("values must contain 1, 4, or 9 voltage values.")
        voltage_values = [max(0, min(255, int(value))) for value in voltage_values]

        system = self.require_system()
        result = system.update_state("electrode_matrix.voltage", voltage_values)
        if hasattr(system, "set_cached_state"):
            try:
                system.set_cached_state("electrode_matrix.initial_voltages", voltage_values)
            except Exception:
                pass
        return {
            "ok": True,
            "values": voltage_values,
            "update_state": self._compact_update_result(result),
            "status": self.matrix_voltage_status(),
        }

    def set_matrix_cells(
        self,
        value: int,
        cells: Optional[List[List[int]]] = None,
        rectangles: Optional[List[Dict[str, int]]] = None,
        row_min: Optional[int] = None,
        row_max: Optional[int] = None,
        col_min: Optional[int] = None,
        col_max: Optional[int] = None,
        wait_for_queue: bool = False,
        queue_timeout_seconds: float = 5.0,
    ) -> Dict[str, Any]:
        """Set logical electrode matrix cells for planning/UI overlays.

        Values are -1 forbidden/not allowed, 0 clean/off, and 1 permanent ON.
        Hardware drivers receive their normal binary projection, where -1 stays off.
        """
        matrix_value = int(value)
        if matrix_value not in {-1, 0, 1}:
            raise DropLogicMCPError("value must be -1 (forbidden), 0 (clean), or 1 (active).")

        system = self.require_system()
        state = system.state
        matrix = (state.get("electrode_matrix") or {}).get("matrix")
        if matrix is None:
            raise DropLogicMCPError("No electrode_matrix.matrix found in system.state.")

        array = np.asarray(matrix).astype(int).copy()
        if array.ndim != 2:
            raise DropLogicMCPError("electrode_matrix.matrix must be 2-dimensional.")
        before = array.copy()
        rows, cols = array.shape

        normalized_rectangles: List[Dict[str, int]] = []
        raw_rectangles = list(rectangles or [])
        if None not in (row_min, row_max, col_min, col_max):
            raw_rectangles.append(
                {
                    "row_min": int(row_min),
                    "row_max": int(row_max),
                    "col_min": int(col_min),
                    "col_max": int(col_max),
                }
            )

        for rect in raw_rectangles:
            if not isinstance(rect, dict):
                continue
            r0 = int(rect.get("row_min", rect.get("row0", rect.get("r0", 0))))
            r1 = int(rect.get("row_max", rect.get("row1", rect.get("r1", r0))))
            c0 = int(rect.get("col_min", rect.get("col0", rect.get("c0", 0))))
            c1 = int(rect.get("col_max", rect.get("col1", rect.get("c1", c0))))
            r_start = max(0, min(rows - 1, min(r0, r1)))
            r_end = max(0, min(rows - 1, max(r0, r1)))
            c_start = max(0, min(cols - 1, min(c0, c1)))
            c_end = max(0, min(cols - 1, max(c0, c1)))
            if r_start > r_end or c_start > c_end:
                continue
            array[r_start : r_end + 1, c_start : c_end + 1] = matrix_value
            normalized_rectangles.append(
                {
                    "row_min": int(r_start),
                    "row_max": int(r_end),
                    "col_min": int(c_start),
                    "col_max": int(c_end),
                }
            )

        normalized_cells: List[List[int]] = []
        for cell in cells or []:
            if not isinstance(cell, (list, tuple)) or len(cell) < 2:
                continue
            row = int(cell[0])
            col = int(cell[1])
            if 0 <= row < rows and 0 <= col < cols:
                array[row, col] = matrix_value
                normalized_cells.append([int(row), int(col)])

        if not normalized_rectangles and not normalized_cells:
            raise DropLogicMCPError("Provide cells, rectangles, or row_min/row_max/col_min/col_max.")

        changed_cells = int(np.count_nonzero(array != before))
        result = system.update_state("electrode_matrix.matrix", array.tolist())
        persisted_runtime_state = False
        persistence_error = None
        try:
            persist_value = getattr(system, "_record_runtime_persistent_value", None)
            if callable(persist_value):
                persist_value("electrode_matrix.matrix", array.tolist())
                flush_state = getattr(system, "flush_state", None)
                if callable(flush_state):
                    flush_state()
                persisted_runtime_state = True
        except Exception as exc:
            persistence_error = str(exc)
        queue_wait = None
        if wait_for_queue:
            queue_wait = self._wait_for_hardware_queue_empty(
                timeout_seconds=queue_timeout_seconds,
                poll_interval=0.05,
            )

        return {
            "ok": True,
            "value": matrix_value,
            "changed_cells": changed_cells,
            "rectangles": normalized_rectangles,
            "cells": normalized_cells[:256],
            "cells_truncated": len(normalized_cells) > 256,
            "update_state": self._compact_update_result(result),
            "persisted_runtime_state": persisted_runtime_state,
            "persistence_error": persistence_error,
            "wait_for_hardware_queue": self._compact_queue_wait(queue_wait),
            "matrix": self._matrix_compact_representation(
                array,
                source="state",
                include_ranges=False,
                include_active_cells=False,
                include_hash=True,
            ),
        }

    def set_calibration(self, calibration: Dict[str, Any]) -> Dict[str, Any]:
        """Update the loaded system's calibration mapping without enqueuing hardware."""
        if not isinstance(calibration, dict):
            raise DropLogicMCPError("calibration must be an object.")
        chip_origin = calibration.get("chip_origin")
        mapping = calibration.get("electrode_mapping")
        if not isinstance(chip_origin, dict) or not isinstance(mapping, dict):
            raise DropLogicMCPError("calibration needs chip_origin and electrode_mapping objects.")
        system = self.require_system()
        if hasattr(system, "set_cached_state"):
            result = system.set_cached_state("calibration", copy.deepcopy(calibration))
        else:
            with getattr(system, "_state_lock", threading.RLock()):
                system._state["calibration"] = copy.deepcopy(calibration)
            result = {"success": True, "key": "calibration", "cached_only": True}
        return {
            "ok": True,
            "result": self._compact_update_result(result),
            "calibration": self.to_jsonable(calibration),
        }

    def execution_status_summary(
        self,
        include_matrix: bool = True,
        include_plan: bool = True,
        include_droplets: bool = True,
        include_visualizers: bool = False,
        include_planning_job: bool = True,
        include_execution_wait: bool = True,
    ) -> Dict[str, Any]:
        """Return one compact status snapshot for normal agent decisions."""
        status = self.status(detail="compact")
        system_status = status.get("system") if isinstance(status, dict) else {}
        summary: Dict[str, Any] = {
            "surface": "execution_status_summary",
            "updated_at": time.time(),
            "runtime_mode": status.get("runtime_mode"),
            "last_error": status.get("last_error"),
            "system": system_status,
            "executor": status.get("executor"),
        }
        if include_plan:
            summary["plan"] = self._compact_plan_for_status_summary(status.get("plan"))
        if include_droplets:
            summary["droplets"] = self._compact_droplets_for_status_summary(status.get("droplets"))
        summary["state_views"] = copy.deepcopy(status["state_views"])
        if not include_droplets:
            summary["state_views"]["executed"].pop("droplets", None)
            summary["state_views"]["registered"].pop("details_ref", None)
        if include_visualizers:
            summary["visualizers"] = status.get("visualizers")

        system_loaded = bool(
            isinstance(system_status, dict) and system_status.get("loaded")
        )
        if include_matrix:
            if system_loaded:
                try:
                    summary["matrix"] = self.matrix_summary(
                        source="state",
                        include_ranges=True,
                        include_active_cells=False,
                        include_hash=True,
                    )
                except Exception as exc:
                    summary["matrix"] = {"error": str(exc)}
            else:
                summary["matrix"] = {"available": False, "reason": "no_system_loaded"}

        if include_planning_job:
            try:
                planning_job = self.advanced_drop_job_status()
                summary["planning_job"] = self._compact_job_for_status_summary(
                    planning_job,
                    plan_included=include_plan,
                    droplets_included=include_droplets,
                )
            except Exception as exc:
                summary["planning_job"] = {"error": str(exc)}

        if include_execution_wait:
            try:
                summary["execution_wait"] = self.execution_wait_status()
            except Exception as exc:
                summary["execution_wait"] = {"error": str(exc)}

        return self.to_jsonable(summary)

    @staticmethod
    def _state_views_from_status(status: Dict[str, Any], include_droplets: bool = True) -> Dict[str, Any]:
        """Keep executed, planned, and registered state in separate views."""
        executor = status.get("executor") if isinstance(status.get("executor"), dict) else {}
        plan = status.get("plan") if isinstance(status.get("plan"), dict) else {}
        droplets = status.get("droplets") if isinstance(status.get("droplets"), dict) else {}
        applied = executor.get("last_applied_frame")
        applied = applied if isinstance(applied, dict) else {}
        entries = droplets.get("droplets")
        entries = entries if isinstance(entries, list) else []
        ids = [entry["id"] for entry in entries if isinstance(entry, dict) and "id" in entry]
        counts = {}
        for droplet_id in ids:
            counts[droplet_id] = counts.get(droplet_id, 0) + 1
        frame_count = plan.get("frame_count")
        next_frame = executor.get("current_frame")
        registered = {
            "source": "advanced_drop.droplets",
            "droplet_ids": ids,
            "duplicate_ids": sorted((key for key, count in counts.items() if count > 1), key=str),
        }
        if include_droplets:
            registered["details_ref"] = "droplets.droplets"
        return {
            "executed": {
                "source": "executor.last_applied_frame",
                "frame_index": applied.get("index"),
                "active_droplet_ids": applied.get("active_droplet_ids"),
            },
            "planned": {
                "source": "plan.last_frame",
                "frame_index": frame_count - 1 if isinstance(frame_count, int) and frame_count else None,
                "active_droplet_ids": plan.get("active_droplet_ids"),
                "pending_frame_count": max(0, frame_count - next_frame)
                if isinstance(frame_count, int) and isinstance(next_frame, int) else None,
            },
            "registered": registered,
        }

    def _compact_plan_for_status_summary(self, plan: Any) -> Any:
        if not isinstance(plan, dict):
            return plan

        events = plan.get("events", plan.get("recent_events"))
        events = events if isinstance(events, list) else []
        trajectories = plan.get("trajectories") if isinstance(plan.get("trajectories"), dict) else {}
        active_ids = plan.get("active_droplet_ids") if isinstance(plan.get("active_droplet_ids"), list) else []
        selected_trajectories: Dict[str, Any] = {}
        active_keys = {str(item) for item in active_ids}
        for key, value in trajectories.items():
            if len(selected_trajectories) >= 12:
                break
            if str(key) in active_keys or len(trajectories) <= 12:
                selected_trajectories[str(key)] = self.to_jsonable(value)

        recent_events = [
            self._compact_plan_event_for_status_summary(event)
            for event in events[-6:]
        ]

        compact = {
            "available": plan.get("available"),
            "frame_count": plan.get("frame_count"),
            "planning_success": plan.get("planning_success"),
            "active_droplet_ids": active_ids,
            "targets_reached": plan.get("targets_reached"),
            "event_count": plan.get("event_count", len(events)),
            "recent_events": recent_events,
            "trajectory_count": plan.get("trajectory_count", len(trajectories)),
            "trajectories": selected_trajectories,
            "transport_warnings": plan.get("transport_warnings", []),
        }
        omitted = plan.get("events_omitted", max(0, compact["event_count"] - len(recent_events)))
        if omitted:
            compact["events_omitted"] = omitted
        conflicts = plan.get("conflicts_resolved", plan.get("recent_conflicts_resolved"))
        if isinstance(conflicts, list) and conflicts:
            compact["conflicts_resolved_count"] = plan.get("conflicts_resolved_count", len(conflicts))
            compact["recent_conflicts_resolved"] = self.to_jsonable(conflicts[-4:])
        return {key: value for key, value in compact.items() if value not in (None, {}, [])}

    def _compact_plan_event_for_status_summary(self, event: Any) -> Any:
        if not isinstance(event, (list, tuple)) or len(event) < 2:
            return self.to_jsonable(event)
        frame = event[0]
        event_type = event[1]
        metadata = event[2] if len(event) > 2 and isinstance(event[2], dict) else {}
        keep_keys = {
            "description",
            "droplet_id",
            "droplet_ids",
            "event_id",
            "frame_span",
            "new_droplet_id",
            "new_droplet_ids",
            "primitive",
            "reservoir_droplet_id",
            "stage",
        }
        compact_metadata = {
            str(key): self.to_jsonable(value)
            for key, value in metadata.items()
            if str(key) in keep_keys
        }
        return [self.to_jsonable(frame), self.to_jsonable(event_type), compact_metadata]

    def _compact_droplets_for_status_summary(self, droplets: Any) -> Any:
        if not isinstance(droplets, dict):
            return droplets
        entries = droplets.get("droplets") if isinstance(droplets.get("droplets"), list) else []
        active_ids = droplets.get("active_droplet_ids") if isinstance(droplets.get("active_droplet_ids"), list) else []
        active_keys = {str(item) for item in active_ids}
        active_entries = []
        inactive_entries = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            projected = {
                key: entry.get(key)
                for key in (
                    "id",
                    "active",
                    "planned_active",
                    "executed_active",
                    "current_position",
                    "registered_position",
                    "target_position",
                    "at_target",
                    "shape",
                    "shape_size",
                    "priority",
                    "vital_space",
                    "name",
                    "description",
                    "parent",
                    "parent_ids",
                    "verified",
                )
                if key in entry
            }
            if entry.get("active") or str(entry.get("id")) in active_keys:
                active_entries.append(projected)
            else:
                inactive_entries.append(projected)
        selected = active_entries[:128]
        if len(selected) < 16:
            selected.extend(inactive_entries[: 16 - len(selected)])
        compact = {
            "total_droplets": droplets.get("total_droplets"),
            "active_droplet_ids": active_ids,
            "planned_active_droplet_ids": droplets.get("planned_active_droplet_ids", active_ids),
            "executed_active_droplet_ids": droplets.get("executed_active_droplet_ids"),
            "active_source": droplets.get("active_source"),
            "planned_frame_index": droplets.get("planned_frame_index"),
            "executed_frame_index": droplets.get("executed_frame_index"),
            "pending_frame_count": droplets.get("pending_frame_count"),
            "state_semantics": droplets.get("state_semantics"),
            "has_plan": droplets.get("has_plan"),
            "droplets": selected,
        }
        if len(entries) > len(selected):
            compact["droplets_omitted"] = len(entries) - len(selected)
        return {key: value for key, value in compact.items() if value not in (None, {}, [])}

    def _compact_job_for_status_summary(
        self,
        job: Optional[Dict[str, Any]],
        plan_included: bool = True,
        droplets_included: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Remove fields duplicated by execution_status_summary top-level sections."""
        if not isinstance(job, dict):
            return job
        compact = dict(job)
        if plan_included and "plan" in compact:
            compact.pop("plan", None)
            compact["plan_ref"] = "top_level_plan"
        if droplets_included and "droplets" in compact:
            compact.pop("droplets", None)
            compact["droplets_ref"] = "top_level_droplets"
        result = compact.get("result")
        if isinstance(result, dict):
            result = dict(result)
            if result.get("next_step") == compact.get("next_step"):
                result.pop("next_step", None)
            if result.get("visualizer_recovery") == {"needed": False}:
                result.pop("visualizer_recovery", None)
            compact["result"] = result
        if compact.get("completed") and compact.get("ok") and compact.get("result"):
            compact["result_ref"] = "planning_job_status"
            compact.pop("result", None)
        if compact.get("completed") and compact.get("ok") and compact.get("next_step"):
            compact["next_step"] = "execution complete; use top-level executor/plan/droplet state for the next decision."
        return compact

    def _resolve_state_path(self, state: Any, path: str) -> Any:
        """Resolve dotted dict keys, with numeric indexes for list-like values."""
        current = state
        full_path = str(path or "")
        for key in path.split("."):
            if isinstance(current, dict):
                if key not in current:
                    raise DropLogicMCPError(self._state_path_not_found_message(full_path, key))
                current = current[key]
                continue
            if isinstance(current, (list, tuple, np.ndarray)):
                try:
                    index = int(key)
                except ValueError as exc:
                    raise DropLogicMCPError(self._state_path_not_found_message(full_path, key)) from exc
                try:
                    current = current[index]
                except IndexError as exc:
                    raise DropLogicMCPError(f"State path index out of range: {path}") from exc
                continue
            raise DropLogicMCPError(self._state_path_not_found_message(full_path, key))
        return current

    def _state_path_not_found_message(self, path: str, missing_key: str) -> str:
        if path == "advanced_drop" or path.startswith("advanced_drop."):
            return (
                "State path not found: advanced_drop. AdvancedDrop is not part of system.state; "
                "use droplets_summary, plan_summary, executor_status, planning_job_status, "
                "or the planning primitive tools instead."
            )
        if missing_key == "advanced_drop":
            return (
                f"State path not found: {path}. AdvancedDrop is not exposed through read_state/state_summary; "
                "use droplets_summary, plan_summary, executor_status, or planning_job_status instead."
            )
        return f"State path not found: {path}"

    def _normalize_state_path(self, path: str) -> str:
        return ".".join(part for part in str(path or "").strip().split(".") if part)

    def _is_large_state_path(self, path: str) -> bool:
        return self._normalize_state_path(path) in self.LARGE_STATE_PATHS

    def _require_large_state_access(self, path: str) -> None:
        if self.allow_large_state_tools:
            return
        raise DropLogicMCPError(
            f"Raw access to large state path '{path}' is disabled. Restart the MCP server with "
            "--allow-large-state-tools only when the user explicitly needs the literal full matrix. "
            "Use matrix_summary() or state_summary(path='electrode_matrix.matrix') for normal agent work."
        )

    def _safe_state_for_agents(self, state: Dict[str, Any]) -> Dict[str, Any]:
        safe = {}
        for key, value in state.items():
            if key == "electrode_matrix" and isinstance(value, dict):
                matrix = value.get("matrix")
                safe_matrix = {
                    sub_key: self._summarize_state_value(sub_value)
                    for sub_key, sub_value in value.items()
                    if sub_key != "matrix"
                }
                if matrix is not None:
                    safe_matrix["matrix"] = self._matrix_compact_representation(
                        matrix,
                        source="state",
                        include_ranges=True,
                        include_active_cells=False,
                        include_hash=True,
                    )
                safe[key] = safe_matrix
                continue
            safe[str(key)] = self._summarize_state_value(value)
        return safe

    def _get_matrix_for_summary(self, source: str = "state") -> Any:
        source_key = (source or "state").strip().lower()
        system = self.require_system()
        if source_key in {"state", "current", "active"}:
            matrix = (system.state.get("electrode_matrix") or {}).get("matrix")
            if matrix is None:
                raise DropLogicMCPError("No electrode_matrix.matrix found in system.state.")
            return matrix
        if source_key in {"executor_last_frame", "last_frame"}:
            executor = self.require_executor()
            last_frame = getattr(executor, "last_frame", None)
            if isinstance(last_frame, dict):
                for key in ("matrix", "frame", "state"):
                    if last_frame.get(key) is not None:
                        return last_frame[key]
            if last_frame is not None and hasattr(last_frame, "matrix"):
                return getattr(last_frame, "matrix")
            raise DropLogicMCPError("Executor does not expose a last-frame matrix.")
        raise DropLogicMCPError("source must be 'state' or 'executor_last_frame'.")

    def _matrix_compact_representation(
        self,
        matrix: Any,
        source: str = "state",
        include_ranges: bool = True,
        include_active_cells: bool = False,
        active_cells_limit: int = 512,
        include_hash: bool = True,
    ) -> Dict[str, Any]:
        array = np.asarray(matrix)
        if array.ndim != 2:
            return {
                "type": "matrix_summary",
                "source": source,
                "shape": list(array.shape),
                "error": "matrix is not 2-dimensional",
            }

        active_mask = array != 0
        active_positions = np.argwhere(active_mask)
        active_count = int(active_positions.shape[0])
        result: Dict[str, Any] = {
            "type": "matrix_summary",
            "source": source,
            "shape": [int(array.shape[0]), int(array.shape[1])],
            "dtype": str(array.dtype),
            "active_count": active_count,
            "zero_count": int(array.size - active_count),
            "encoding": "active_ranges_by_row" if include_ranges else "summary",
            "zeros_are_implicit": True,
        }
        if include_hash:
            contiguous = np.ascontiguousarray(active_mask.astype(np.uint8))
            result["active_mask_sha256"] = hashlib.sha256(contiguous.tobytes()).hexdigest()
            try:
                value_bytes = np.ascontiguousarray(array).tobytes()
                result["matrix_values_sha256"] = hashlib.sha256(value_bytes).hexdigest()
            except Exception:
                pass

        if active_count == 0:
            if include_ranges:
                result["rows"] = {}
                result["values"] = {}
            if include_active_cells:
                result["active_cells"] = []
            return result

        rows = active_positions[:, 0]
        cols = active_positions[:, 1]
        result["active_bbox"] = {
            "row_min": int(rows.min()),
            "row_max": int(rows.max()),
            "col_min": int(cols.min()),
            "col_max": int(cols.max()),
        }

        if include_ranges:
            row_ranges: Dict[str, List[List[int]]] = {}
            for row_index in np.unique(rows):
                active_cols = np.flatnonzero(active_mask[int(row_index)])
                row_ranges[str(int(row_index))] = self._integer_ranges(active_cols)
            result["rows"] = row_ranges

            values: Dict[str, Dict[str, Any]] = {}
            value_counts: Dict[str, int] = {}
            for raw_value in np.unique(array[active_mask]):
                value_mask = array == raw_value
                positions = np.argwhere(value_mask)
                value_rows = positions[:, 0] if positions.size else []
                key = self._matrix_value_key(raw_value)
                value_counts[key] = int(positions.shape[0])
                ranges_by_row: Dict[str, List[List[int]]] = {}
                for row_index in np.unique(value_rows):
                    value_cols = np.flatnonzero(value_mask[int(row_index)])
                    ranges_by_row[str(int(row_index))] = self._integer_ranges(value_cols)
                values[key] = {
                    "count": int(positions.shape[0]),
                    "rows": ranges_by_row,
                }
            result["value_counts"] = value_counts
            result["values"] = values

        if include_active_cells:
            limit = max(0, int(active_cells_limit))
            cells = [[int(row), int(col)] for row, col in active_positions[:limit]]
            result["active_cells"] = cells
            result["active_cells_truncated"] = active_count > limit
            if active_count > limit:
                result["active_cells_total"] = active_count

        return result

    def _matrix_value_key(self, value: Any) -> str:
        try:
            number = float(value)
            if number.is_integer():
                return str(int(number))
        except Exception:
            pass
        return str(self.to_jsonable(value))

    def _integer_ranges(self, values: Iterable[int]) -> List[List[int]]:
        values = [int(value) for value in values]
        if not values:
            return []
        ranges: List[List[int]] = []
        start = previous = values[0]
        for value in values[1:]:
            if value == previous + 1:
                previous = value
                continue
            ranges.append([start, previous])
            start = previous = value
        ranges.append([start, previous])
        return ranges

    def context_status(self) -> Dict[str, Any]:
        """Return the active agent context summary."""
        status = self.context.status()
        status["runtime_mode"] = self._runtime_mode()
        return status

    def list_context_files(self) -> Dict[str, Any]:
        """Return the merged context file list."""
        return {
            "context": self.context.status(),
            "files": self.context.list_files(),
        }

    def read_context_file(self, path: str) -> Dict[str, Any]:
        """Read one agent context file."""
        return self.context.read_text(path)

    def select_guide_context(self, paths: List[str], reason: str) -> Dict[str, Any]:
        """Select detailed guides and return a context update for the next model turn."""
        return self.context.select_guide_context(paths, reason)

    def capabilities(self) -> Dict[str, Any]:
        """Return the functions and observability surfaces available to agents."""
        system = self.system
        loaded_modules = {}
        if system is not None:
            for module_name, methods in sorted(self.MODULE_METHODS.items()):
                module = getattr(system, module_name, None)
                if module is None:
                    continue
                loaded_modules[module_name] = self._describe_methods(
                    module,
                    methods,
                    unsafe_pairs={
                        pair for pair in self.UNSAFE_MODULE_METHODS if pair[0] == module_name
                    },
                    module_name=module_name,
                )

        visualizers = {}
        if system is not None:
            for visualizer_name in ("matrix", "streamer"):
                instance = self._get_visualizer_instance(system, visualizer_name)
                visualizers[visualizer_name] = {
                    "available": instance is not None,
                    "methods": self._describe_methods(
                        instance,
                        self.VISUALIZER_METHODS.get(visualizer_name, set()),
                    ) if instance is not None else {},
                    "frame_sources": self._visualizer_frame_sources(instance),
                }

        return {
            "system_loaded": system is not None,
            "system": self.system_name,
            "runtime_mode": self._runtime_mode(),
            "context": self.context_status(),
            "advanced_drop": {
                "available": system is not None and hasattr(system, "advanced_drop"),
                "agent_interface": "planning_primitives",
                "raw_methods_exposed": bool(self.allow_unsafe_tools),
                "raw_methods": self.list_advanced_drop_methods()
                if (
                    self.allow_unsafe_tools
                    and system is not None
                    and hasattr(system, "advanced_drop")
                )
                else {},
            },
            "tool_categories": {
                "session": [
                    "load_system",
                    "close_system",
                    "restart_system",
                    "runtime_status",
                    "health_check",
                    "capabilities",
                    "emergency_stop",
                ],
                "context": [
                    "context_status",
                    "list_context_files",
                    "read_context_file",
                    "select_guide_context",
                ],
                "state_observation": [
                    "state_summary",
                    "read_state",
                    "matrix_summary",
                    "execution_status_summary",
                    "execution_scene",
                ],
                "visualization": [
                    "prepare_visualizers",
                    "set_streamer_source",
                    "set_execution_view_mode",
                    "visualizer_status",
                    "start_visualizer",
                    "stop_visualizer",
                    "bring_visualizer_to_front",
                    "visualizer_frame",
                ],
                "stage_light_imaging": [
                    "move_stage",
                    "set_light_state",
                    "light_off",
                    "configure_microscope_imaging",
                    "capture_droplet_images",
                    "measure_droplet_volumes",
                    "start_melting_curve_capture",
                    "start_time_series_capture",
                    "melting_curve_capture_status",
                    "time_series_capture_status",
                    "cancel_melting_curve_capture",
                    "cancel_time_series_capture",
                ],
                "temperature": [
                    "temperature_hold",
                    "start_temperature_routine",
                    "temperature_routine_status",
                    "cancel_temperature_routine",
                    "start_melting_curve_capture",
                    "start_time_series_capture",
                    "melting_curve_capture_status",
                    "time_series_capture_status",
                    "cancel_melting_curve_capture",
                    "cancel_time_series_capture",
                ],
                "droplets": [
                    "clear_droplet_state",
                    "create_droplet",
                    "add_droplets",
                    "delete_droplet",
                    "update_droplet_target",
                    "update_droplet_targets",
                    "update_droplet_position",
                    "droplets_summary",
                ],
                "planning_primitives": [
                    "plan_activation_frame",
                    "plan_move",
                    "plan_reservoir_extraction",
                    "plan_isometric_split",
                    "plan_mix",
                    "plan_merge",
                    "planning_job_status",
                    "cancel_planning_job",
                    "plan_summary",
                    "save_protocol",
                ],
                "execution": [
                    "start_plan",
                    "set_execution_view_mode",
                    "pause_plan",
                    "resume_plan",
                    "stop_plan",
                    "executor_status",
                    "add_breakpoint",
                    "remove_breakpoint",
                    "clear_breakpoints",
                    "execute_segment_to_breakpoint",
                    "start_execute_until_breakpoint",
                    "execution_wait_status",
                    "cancel_execution_wait",
                ],
                "vision_feedback": [
                    "verify_droplets",
                    "detect_condensates",
                ],
                "low_level_debug": [
                    "list_system_modules",
                    "module_busy_status",
                    "module_call",
                ],
            },
            "planning_primitive_tools": [
                "plan_activation_frame",
                "plan_move",
                "plan_reservoir_extraction",
                "plan_isometric_split",
                "plan_mix",
                "plan_merge",
                "planning_job_status",
                "cancel_planning_job",
            ],
            "debug_tools": {
                "always_available": [
                    "list_system_modules",
                    "module_busy_status",
                    "module_call",
                ],
                "requires_allow_unsafe_tools": [
                    "set_system_state",
                    "system_call",
                    "list_advanced_drop_methods",
                    "advanced_drop_call",
                    "start_advanced_drop_call",
                    "advanced_drop_job_status",
                    "cancel_advanced_drop_job",
                ],
                "requires_allow_large_state_tools": [
                    "read_large_state",
                ],
            },
            "executor": {
                "available": system is not None and hasattr(getattr(system, "advanced_drop", None), "executor"),
                "methods": [
                    "start_plan",
                    "pause_plan",
                    "resume_plan",
                    "stop_plan",
                    "executor_status",
                    "add_breakpoint",
                    "remove_breakpoint",
                    "clear_breakpoints",
                    "execute_segment_to_breakpoint",
                    "start_execute_until_breakpoint",
                    "execution_wait_status",
                    "cancel_execution_wait",
                    "set_execution_view_mode",
                ],
            },
            "visualizers": visualizers,
            "visualizer_tools": [
                "prepare_visualizers",
                "set_streamer_source",
                "set_execution_view_mode",
                "visualizer_status",
                "start_visualizer",
                "stop_visualizer",
                "bring_visualizer_to_front",
                "visualizer_frame",
            ],
            "stage_tools": [
                "move_stage",
                "set_execution_view_mode",
            ],
            "imaging_tools": [
                "configure_microscope_imaging",
                "capture_droplet_images",
                "measure_droplet_volumes",
                "start_melting_curve_capture",
                "start_time_series_capture",
                "melting_curve_capture_status",
                "time_series_capture_status",
                "cancel_melting_curve_capture",
                "cancel_time_series_capture",
            ],
            "light_tools": [
                "set_light_state",
                "light_off",
            ],
            "temperature_tools": [
                "temperature_hold",
                "start_temperature_routine",
                "temperature_routine_status",
                "cancel_temperature_routine",
                "start_melting_curve_capture",
                "start_time_series_capture",
                "melting_curve_capture_status",
                "time_series_capture_status",
                "cancel_melting_curve_capture",
                "cancel_time_series_capture",
            ],
            "state_tools": {
                "safe_by_default": True,
                "large_state_paths_guarded": sorted(self.LARGE_STATE_PATHS),
                "tools": [
                    "state_summary",
                    "read_state",
                    "matrix_summary",
                    "execution_status_summary",
                    "execution_scene",
                ],
                "matrix_access": {
                    "default": "matrix_summary returns exact compact active_ranges_by_row",
                    "raw_requires_allow_large_state_tools": True,
                    "allow_large_state_tools": self.allow_large_state_tools,
                },
                "status_summary": {
                    "default": (
                        "execution_status_summary returns compact runtime, executor, "
                        "matrix, droplet, plan, planning-job, and execution-wait state "
                        "for normal agent decisions."
                    ),
                },
                "scene_access": {
                    "default": (
                        "execution_scene returns compact plan/executor/matrix/droplet state "
                        "for reasoning or external rendering; raw zeros are implicit."
                    ),
                    "dashboard_file_surface": bool(self.dashboard_scene_path),
                },
            },
            "system_methods": self._describe_methods(system, self.SYSTEM_METHODS)
            if system is not None
            else {},
            "modules": loaded_modules,
            "safety": {
                "allow_real_hardware": self.allow_real_hardware,
                "allow_unsafe_tools": self.allow_unsafe_tools,
                "allow_large_state_tools": self.allow_large_state_tools,
                "unsafe_module_methods_require_flag": [
                    f"{module}.{method}"
                    for module, method in sorted(self.UNSAFE_MODULE_METHODS)
                ],
                "not_exposed": [
                    "manufacturer/private hex command transport",
                    "electrode_matrix.send_ascii_command",
                ],
            },
        }

    def visualizer_snapshot(
        self,
        visualizer: str = "matrix",
        output_path: Optional[str] = None,
        image_format: str = "png",
        include_base64: bool = False,
    ) -> Dict[str, Any]:
        """Save and optionally return a visualizer snapshot."""
        system = self.require_system()
        frame = self._get_visualizer_frame(system, visualizer, "snapshot")
        if frame is None:
            raise DropLogicMCPError(f"No frame available for visualizer '{visualizer}'.")

        try:
            import cv2
        except Exception as exc:
            raise DropLogicMCPError("opencv-python is required for snapshots.") from exc

        image_format = (image_format or "png").lstrip(".").lower()
        if image_format not in {"png", "jpg", "jpeg"}:
            raise DropLogicMCPError("image_format must be png, jpg, or jpeg.")

        if output_path is None:
            os.makedirs(self.snapshots_dir, exist_ok=True)
            filename = (
                f"{self.session_id}_{visualizer}_{int(time.time() * 1000)}."
                f"{'jpg' if image_format == 'jpeg' else image_format}"
            )
            output_path = os.path.join(self.snapshots_dir, filename)
        else:
            output_path = self._resolve_capture_file(
                output_path,
                "visualizer_snapshots",
            )

        ok = cv2.imwrite(output_path, frame)
        if not ok:
            raise DropLogicMCPError(f"Failed to write snapshot to {output_path}")

        result = {
            "visualizer": visualizer,
            "path": output_path,
            "shape": list(frame.shape),
            "format": image_format,
        }
        if include_base64:
            with open(output_path, "rb") as handle:
                result["base64"] = base64.b64encode(handle.read()).decode("ascii")
        return result

    def visualizer_frame(
        self,
        visualizer: str = "matrix",
        frame_source: str = "snapshot",
        image_format: str = "png",
        include_base64: bool = False,
        output_path: Optional[str] = None,
        max_width: Optional[int] = None,
        max_height: Optional[int] = None,
        image_quality: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Return a current visualizer frame as base64 and/or a saved image path."""
        system = self.system
        if system is None:
            return {
                "ok": False,
                "frame_available": False,
                "visualizer": visualizer,
                "frame_source": frame_source,
                "reason": "No system loaded.",
            }
        frame, frame_metadata = self._get_visualizer_frame_with_metadata(
            system, visualizer, frame_source
        )
        if frame is None:
            return {
                "ok": False,
                "frame_available": False,
                "visualizer": visualizer,
                "frame_source": frame_source,
                "reason": f"No {frame_source} frame available for visualizer '{visualizer}'.",
            }

        try:
            import cv2
        except Exception as exc:
            raise DropLogicMCPError("opencv-python is required for frame encoding.") from exc

        frame = self._resize_frame(frame, max_width=max_width, max_height=max_height)
        image_format = (image_format or "png").lstrip(".").lower()
        if image_format not in {"png", "jpg", "jpeg"}:
            raise DropLogicMCPError("image_format must be png, jpg, or jpeg.")

        ext = "jpg" if image_format == "jpeg" else image_format
        encode_ext = f".{ext}"
        encode_params = []
        if ext == "jpg" and image_quality is not None:
            quality = max(30, min(95, int(image_quality)))
            encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), quality]
        ok, encoded = cv2.imencode(encode_ext, frame, encode_params)
        if not ok:
            raise DropLogicMCPError(f"Failed to encode visualizer frame as {ext}.")

        result = {
            "ok": True,
            "frame_available": True,
            "visualizer": visualizer,
            "frame_source": frame_source,
            "shape": list(frame.shape),
            "format": ext,
            "mime_type": "image/jpeg" if ext == "jpg" else "image/png",
        }
        if isinstance(frame_metadata, dict):
            result["frame_id"] = frame_metadata.get("frame_id")
            result["source_sequence"] = frame_metadata.get("sequence")
            result["source_updated_at"] = frame_metadata.get("updated_at")
        if ext == "jpg" and image_quality is not None:
            result["image_quality"] = max(30, min(95, int(image_quality)))

        if include_base64:
            result["base64"] = base64.b64encode(encoded.tobytes()).decode("ascii")

        if not include_base64 and not output_path:
            output_path = os.path.join(
                "visualizer_frames",
                f"{self._safe_capture_segment(visualizer)}_{time.time_ns()}.{ext}",
            )
        if output_path:
            output_path = self._resolve_capture_file(
                output_path,
                "visualizer_frames",
            )
            with open(output_path, "wb") as handle:
                handle.write(encoded.tobytes())
            result["path"] = output_path

        return result

    def ensure_mjpeg_server(self) -> Dict[str, Any]:
        """Start a local MJPEG server that reads frames directly from visualizer objects."""
        with self._mjpeg_lock:
            if self._mjpeg_server is not None and self._mjpeg_thread is not None and self._mjpeg_thread.is_alive():
                return self.mjpeg_server_status()

            host = str(os.environ.get("DROPLOGIC_MJPEG_HOST", "127.0.0.1")).strip() or "127.0.0.1"
            start_port = int(os.environ.get("DROPLOGIC_MJPEG_PORT", "8791"))
            handler_cls = self._make_mjpeg_handler()
            last_error = None
            server = None
            port = start_port
            for candidate in range(start_port, start_port + 20):
                try:
                    server = http.server.ThreadingHTTPServer((host, candidate), handler_cls)
                    port = candidate
                    break
                except OSError as exc:
                    last_error = exc
            if server is None:
                return {
                    "available": False,
                    "error": str(last_error or "Could not bind MJPEG server."),
                    "host": host,
                    "port": start_port,
                }

            server.daemon_threads = True
            thread = threading.Thread(
                target=server.serve_forever,
                name=f"DropLogicMJPEG-{port}",
                daemon=True,
            )
            self._mjpeg_server = server
            self._mjpeg_thread = thread
            self._mjpeg_host = host
            self._mjpeg_port = port
            thread.start()
            return self.mjpeg_server_status()

    def mjpeg_server_status(self) -> Dict[str, Any]:
        host = self._mjpeg_host or str(os.environ.get("DROPLOGIC_MJPEG_HOST", "127.0.0.1")).strip() or "127.0.0.1"
        port = self._mjpeg_port or int(os.environ.get("DROPLOGIC_MJPEG_PORT", "8791"))
        public_host = str(os.environ.get("DROPLOGIC_MJPEG_PUBLIC_HOST", "")).strip()
        url_host = public_host or ("127.0.0.1" if host in {"", "0.0.0.0", "::"} else host)
        running = bool(self._mjpeg_server is not None and self._mjpeg_thread is not None and self._mjpeg_thread.is_alive())
        base_url = f"http://{url_host}:{port}"
        return {
            "available": running,
            "host": host,
            "port": port,
            "base_url": base_url,
            "streamer_url": f"{base_url}/stream/streamer.mjpg",
            "matrix_url": f"{base_url}/stream/matrix.mjpg",
        }

    def _make_mjpeg_handler(self):
        runtime = self

        class MJPEGHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                logging.getLogger("droplogic.mcp.mjpeg").debug(fmt, *args)

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path in {"/", "/health"}:
                    status = runtime.mjpeg_server_status()
                    try:
                        streamer = runtime._get_visualizer_instance(runtime.require_system(), "streamer")
                        status["streamer"] = {
                            "available": streamer is not None,
                            "capture_thread_alive": bool(getattr(getattr(streamer, "capture_thread", None), "is_alive", lambda: False)()),
                            "processor_thread_alive": bool(getattr(getattr(streamer, "processor_thread", None), "is_alive", lambda: False)()),
                            "frame_metrics": streamer.get_frame_metadata(source="processed") if streamer is not None else None,
                        }
                    except Exception as exc:
                        status["streamer"] = {"available": False, "error": str(exc)}
                    body = json.dumps(status).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path == "/captures/events":
                    params = urllib.parse.parse_qs(parsed.query)
                    try:
                        after = max(0, int((params.get("after") or ["0"])[0]))
                        timeout = runtime._bounded_float(
                            (params.get("timeout") or ["0"])[0], 0.0, 20.0, 0.0
                        )
                    except (TypeError, ValueError):
                        self.send_error(400, "Invalid capture event sequence")
                        return
                    payload = json.dumps(runtime.capture_events.after(after, timeout)).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                parts = [part for part in parsed.path.split("/") if part]
                if len(parts) != 2 or parts[0] != "stream" or not parts[1].endswith(".mjpg"):
                    self.send_error(404, "Use /stream/streamer.mjpg or /stream/matrix.mjpg")
                    return
                visualizer = parts[1][:-5]
                if visualizer not in {"streamer", "matrix"}:
                    self.send_error(404, "Unknown visualizer")
                    return
                params = urllib.parse.parse_qs(parsed.query)
                default_source = "processed" if visualizer == "streamer" else "snapshot"
                source = str((params.get("source") or [default_source])[0] or default_source)
                fps = runtime._bounded_float((params.get("fps") or [None])[0], 1.0, 60.0, 20.0)
                quality = int(runtime._bounded_float((params.get("quality") or [None])[0], 30.0, 95.0, 78.0))
                max_width = runtime._optional_int((params.get("max_width") or [None])[0])
                max_height = runtime._optional_int((params.get("max_height") or [None])[0])
                fresh = str((params.get("fresh") or ["true"])[0]).strip().lower() not in {"0", "false", "no", "off"}

                self.send_response(200)
                self.send_header("Age", "0")
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()

                interval = 1.0 / max(1.0, fps)
                last_sequence = None
                next_error_log_at = 0.0
                while True:
                    frame_started = time.perf_counter()
                    try:
                        frame, metadata = runtime._get_visualizer_frame_with_metadata(
                            runtime.require_system(),
                            visualizer,
                            source,
                        )
                        sequence = metadata.get("sequence") if isinstance(metadata, dict) else None
                        if (
                            fresh
                            and sequence is not None
                            and last_sequence is not None
                            and int(sequence) <= int(last_sequence)
                        ):
                            time.sleep(min(0.02, interval))
                            continue
                        frame = runtime._resize_frame(frame, max_width=max_width, max_height=max_height)
                        if frame is None:
                            time.sleep(min(0.2, interval))
                            continue
                        cache_key = (
                            visualizer,
                            source,
                            quality,
                            max_width,
                            max_height,
                        )
                        image = runtime._mjpeg_encoded_frame(
                            frame, cache_key, sequence, quality
                        )
                        if image is None:
                            time.sleep(min(0.2, interval))
                            continue
                        self.wfile.write(b"--frame\r\n")
                        self.wfile.write(b"Content-Type: image/jpeg\r\n")
                        if isinstance(metadata, dict):
                            if metadata.get("source"):
                                self.wfile.write(
                                    f"X-DropLogic-Frame-Source: {metadata.get('source')}\r\n".encode("ascii", "ignore")
                                )
                            if sequence is not None:
                                self.wfile.write(f"X-DropLogic-Frame-Sequence: {int(sequence)}\r\n".encode("ascii"))
                            if metadata.get("frame_id"):
                                self.wfile.write(
                                    f"X-DropLogic-Frame-Id: {metadata['frame_id']}\r\n".encode("ascii", "ignore")
                                )
                            if metadata.get("updated_at") is not None:
                                try:
                                    updated_at = float(metadata.get("updated_at"))
                                    self.wfile.write(
                                        f"X-DropLogic-Frame-Age-Ms: {(time.time() - updated_at) * 1000.0:.1f}\r\n".encode("ascii")
                                    )
                                except (TypeError, ValueError):
                                    pass
                        self.wfile.write(f"Content-Length: {len(image)}\r\n\r\n".encode("ascii"))
                        self.wfile.write(image)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                        if sequence is not None:
                            last_sequence = int(sequence)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
                        break
                    except DropLogicMCPError:
                        # No system/visualizer during initialization or a system
                        # switch is normal. Keep the connection recoverable,
                        # without blocking MCP requests on a traceback logger.
                        last_sequence = None
                        time.sleep(0.5)
                        continue
                    except Exception as exc:
                        # An unavailable camera must not create a traceback
                        # storm under the shared logging handler lock.
                        now = time.monotonic()
                        if now >= next_error_log_at:
                            next_error_log_at = now + 30.0
                            logging.getLogger("droplogic.mcp.mjpeg").warning(
                                "MJPEG frame unavailable (%s): %.240s", type(exc).__name__, str(exc)
                            )
                        time.sleep(0.5)
                        continue
                    elapsed = time.perf_counter() - frame_started
                    if elapsed < interval:
                        time.sleep(interval - elapsed)

        return MJPEGHandler

    def _mjpeg_encoded_frame(
        self,
        frame,
        cache_key: Tuple[Any, ...],
        sequence: Any,
        quality: int,
    ) -> Optional[bytes]:
        """Encode one sequence once, allowing concurrent MJPEG clients to share it."""
        sequence_int: Optional[int]
        try:
            sequence_int = int(sequence) if sequence is not None else None
        except (TypeError, ValueError):
            sequence_int = None

        if sequence_int is not None:
            with self._mjpeg_encoded_cache_lock:
                cached = self._mjpeg_encoded_cache.get(cache_key)
                if cached is not None and cached[0] == sequence_int:
                    return cached[1]

        try:
            import cv2
            ok, encoded = cv2.imencode(
                ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
            )
        except Exception:
            return None
        if not ok:
            return None
        image = encoded.tobytes()
        if sequence_int is not None:
            with self._mjpeg_encoded_cache_lock:
                self._mjpeg_encoded_cache[cache_key] = (sequence_int, image)
                if len(self._mjpeg_encoded_cache) > 32:
                    # Parameters are bounded by the request parser. Keep the
                    # cache small so long-lived dashboard tabs cannot grow it.
                    oldest = next(iter(self._mjpeg_encoded_cache))
                    self._mjpeg_encoded_cache.pop(oldest, None)
        return image

    @staticmethod
    def _bounded_float(value: Any, minimum: float, maximum: float, default: float) -> float:
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return default
        if parsed != parsed:
            return default
        return max(minimum, min(maximum, parsed))

    @staticmethod
    def _optional_int(value: Any) -> Optional[int]:
        try:
            parsed = int(float(value))
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    def visualizer_status(
        self,
        start_stream_server: bool = True,
        system: Any = None,
    ) -> Dict[str, Any]:
        """Return visualizer status, optionally starting the MJPEG server.

        ``system`` lets status polling use a captured system reference without
        re-reading mutable runtime ownership state.
        """
        if system is None:
            system = self.require_system()
        status = {}
        stream_server = (
            self.ensure_mjpeg_server()
            if start_stream_server
            else self.mjpeg_server_status()
        )
        for visualizer_name in ("matrix", "streamer"):
            instance = self._get_visualizer_instance(system, visualizer_name)
            if instance is None:
                status[visualizer_name] = {"available": False}
                continue
            item = {
                "available": True,
                "frame_sources": self._visualizer_frame_sources(instance),
                "window_name": getattr(instance, "window_name", None),
                "window_enabled": getattr(instance, "window_enabled", None),
                "window_mode": getattr(instance, "_window_mode", None),
                "headless_active": bool(getattr(instance, "_headless_active", False)),
                "display_active": bool(getattr(instance, "_display_active", False)),
                "last_exit_reason": getattr(instance, "last_exit_reason", None),
                "last_display_error": getattr(instance, "last_display_error", None),
                "stream": {
                    "available": bool(stream_server.get("available")),
                    "transport": "direct_mjpeg",
                    "url": stream_server.get(f"{visualizer_name}_url"),
                    "base_url": stream_server.get("base_url"),
                },
            }
            window_name = item["window_name"]
            if window_name and item.get("window_enabled", True):
                item["os_window"] = get_window_status(window_name)
            for thread_name in ("thread", "capture_thread", "processor_thread", "display_thread"):
                thread = getattr(instance, thread_name, None)
                if thread is not None and hasattr(thread, "is_alive"):
                    try:
                        item[f"{thread_name}_alive"] = bool(thread.is_alive())
                    except Exception as exc:
                        item[f"{thread_name}_alive"] = f"error: {exc}"
                else:
                    item[f"{thread_name}_alive"] = False
            for method_name in ("is_running", "requires_main_thread_window"):
                method = getattr(instance, method_name, None)
                if method is None:
                    continue
                try:
                    item[method_name] = bool(method())
                except Exception as exc:
                    item[method_name] = f"error: {exc}"
            if visualizer_name == "matrix":
                item["matrix_rotation"] = getattr(instance, "matrix_rotation_degrees", None)
                item["current_frame"] = getattr(instance, "current_frame", None)
            if visualizer_name == "streamer":
                item["source"] = self._streamer_source_name(system, instance)
                item["electrode_overlay"] = getattr(instance, "electrode_overlay", None)
                item["coordinates"] = getattr(instance, "coordinates", None)
                item["electrode_width_px"] = getattr(instance, "electrode_width_px", None)
                item["electrode_height_px"] = getattr(instance, "electrode_height_px", None)
                item["electrode_spacing_x_px"] = getattr(instance, "electrode_spacing_x_px", None)
                item["electrode_spacing_y_px"] = getattr(instance, "electrode_spacing_y_px", None)
                frame_shape = None
                for frame_attr in ("proc_frame", "raw_frame"):
                    frame = getattr(instance, frame_attr, None)
                    shape = getattr(frame, "shape", None)
                    if shape is not None:
                        frame_shape = list(shape)
                        break
                item["frame_shape"] = frame_shape
                item["raw_frame_buffered"] = bool(getattr(instance, "raw_frame", None) is not None)
                item["processed_frame_buffered"] = bool(getattr(instance, "proc_frame", None) is not None)
                frame_metadata = getattr(instance, "get_frame_metadata", None)
                if callable(frame_metadata):
                    try:
                        item["frame_metrics"] = frame_metadata(source="latest")
                    except Exception as exc:
                        item["frame_metrics"] = {"error": str(exc)}
                item["device"] = type(getattr(instance, "device", None)).__name__ if getattr(instance, "device", None) is not None else None
                item["droplet_detection_enabled"] = getattr(
                    instance, "droplet_detection_enabled", None
                )
                item["condensate_detection_enabled"] = getattr(
                    instance, "condensate_detection_enabled", None
                )
            status[visualizer_name] = self.to_jsonable(item)
        return status

    def prepare_visualizers(
        self,
        start_matrix: bool = True,
        start_streamer: bool = True,
        streamer_source: str = "microscope",
        streamer_coordinates: bool = False,
        streamer_electrode_overlay: bool = True,
        bring_to_front: bool = True,
        warmup_seconds: float = 1.0,
    ) -> Dict[str, Any]:
        """Configure and start run visualizers with BoxMini-safe defaults."""
        system = self.require_system()
        actions = []
        previous_auto_front = {}

        for visualizer_name in ("matrix", "streamer"):
            instance = self._get_visualizer_instance(system, visualizer_name)
            if instance is None or not hasattr(instance, "auto_bring_to_front"):
                continue
            previous_auto_front[visualizer_name] = instance.auto_bring_to_front
            instance.auto_bring_to_front = bool(bring_to_front)

        streamer = self._get_visualizer_instance(system, "streamer")
        try:
            if streamer is not None:
                source_name = self._normalize_streamer_source(streamer_source)
                device = None
                if source_name == "microscope":
                    device = getattr(system, "microscope", None)
                elif source_name == "camera":
                    device = getattr(system, "camera", None)

                if device is not None:
                    if hasattr(streamer, "set_device"):
                        streamer.set_device(device)
                    else:
                        streamer.device = device
                    actions.append(f"streamer_source={source_name}")
                else:
                    actions.append(f"streamer_source_missing={source_name}")

                try:
                    streamer.box = system
                except Exception:
                    pass
                if hasattr(streamer, "coordinates"):
                    streamer.coordinates = bool(streamer_coordinates)
                if hasattr(streamer, "electrode_overlay"):
                    streamer.electrode_overlay = bool(streamer_electrode_overlay)
                if hasattr(streamer, "record_movie"):
                    streamer.record_movie = False

            started = {}
            if start_matrix:
                try:
                    started["matrix"] = self.start_visualizer("matrix")
                except DropLogicMCPError as exc:
                    started["matrix"] = {"ok": False, "error": str(exc)}

            if start_streamer:
                try:
                    started["streamer"] = self.start_visualizer("streamer")
                except DropLogicMCPError as exc:
                    started["streamer"] = {"ok": False, "error": str(exc)}

            if warmup_seconds and warmup_seconds > 0:
                time.sleep(min(float(warmup_seconds), 5.0))

            brought_to_front = {}
            if bring_to_front:
                for visualizer_name in ("matrix", "streamer"):
                    try:
                        brought_to_front[visualizer_name] = self.bring_visualizer_to_front(
                            visualizer_name
                        )
                    except DropLogicMCPError as exc:
                        brought_to_front[visualizer_name] = {"ok": False, "error": str(exc)}

            return {
                "ok": True,
                "actions": actions,
                "started": started,
                "brought_to_front": brought_to_front,
                "status": self.visualizer_status(),
            }
        finally:
            for visualizer_name, auto_front in previous_auto_front.items():
                instance = self._get_visualizer_instance(system, visualizer_name)
                if instance is not None and hasattr(instance, "auto_bring_to_front"):
                    instance.auto_bring_to_front = auto_front

    def set_streamer_source(
        self,
        source: str = "microscope",
        electrode_overlay: Optional[bool] = None,
        coordinates: Optional[bool] = None,
        bring_to_front: bool = False,
    ) -> Dict[str, Any]:
        """Switch only the streamer device; use set_execution_view_mode for whole-chip positioning."""
        system = self.require_system()
        streamer = self._get_visualizer_instance(system, "streamer")
        if streamer is None:
            raise DropLogicMCPError("Streamer visualizer is not available.")

        source_name = self._normalize_streamer_source(source)
        device = getattr(system, source_name, None)
        if device is None:
            raise DropLogicMCPError(
                f"BoxMini {source_name} device is not available on the loaded system."
            )

        if hasattr(streamer, "set_device"):
            streamer.set_device(device)
        else:
            streamer.device = device


        try:
            streamer.box = system
        except Exception:
            pass

        if electrode_overlay is None:
            # A source switch without an explicit overlay value must preserve
            # the operator's current preference.  Treating None as
            # "microscope means enabled" silently re-enabled the electrode
            # overlay after the harness had disabled it.
            current_overlay = getattr(streamer, "electrode_overlay", None)
            electrode_overlay = (
                bool(current_overlay)
                if isinstance(current_overlay, bool)
                else source_name == "microscope"
            )
        if hasattr(streamer, "electrode_overlay"):
            streamer.electrode_overlay = bool(electrode_overlay)
        if coordinates is not None and hasattr(streamer, "coordinates"):
            streamer.coordinates = bool(coordinates)
        if hasattr(streamer, "refresh_overlay"):
            streamer.refresh_overlay()

        brought_to_front = None
        if bring_to_front:
            try:
                brought_to_front = self.bring_visualizer_to_front("streamer")
            except DropLogicMCPError as exc:
                brought_to_front = {"ok": False, "error": str(exc)}

        response = {
            "ok": True,
            "visualizer": "streamer",
            "source": source_name,
            "electrode_overlay": getattr(streamer, "electrode_overlay", None),
            "coordinates": getattr(streamer, "coordinates", None),
            "brought_to_front": brought_to_front,
            "status": self._compact_visualizer_status(self.visualizer_status()).get("streamer"),
        }
        if source_name == "camera":
            response["warning"] = (
                "Camera source alone does not configure whole-cartridge visualization. "
                "Use set_execution_view_mode(mode='whole_chip_camera') or "
                "execute_segment_to_breakpoint(execution_view_mode='whole_chip_camera', "
                "verify_positions=false) to apply the fixed stage/camera preset."
            )
        return response

    def _validate_light_intensity(self, name: str, value: Any) -> int:
        try:
            intensity = int(value)
        except (TypeError, ValueError) as exc:
            raise DropLogicMCPError(f"{name} must be an integer from 0 to 99.") from exc
        if not 0 <= intensity <= 99:
            raise DropLogicMCPError(f"{name} must be between 0 and 99.")
        return intensity

    def _light_state_snapshot(self) -> Dict[str, Any]:
        system = self.require_system()
        state = getattr(system, "state", {}) or {}
        light_settings = state.get("light_settings", {}) if isinstance(state, dict) else {}
        module_state = None
        light = getattr(system, "light", None)
        get_state = getattr(light, "get_state", None)
        if get_state is not None:
            try:
                module_state = self.to_jsonable(get_state())
            except Exception as exc:
                module_state = {"error": str(exc)}
        return {
            "state": self.to_jsonable(light_settings),
            "module_state": module_state,
        }

    def set_light_state(
        self,
        light_on: Optional[bool] = None,
        coaxial_intensity: Optional[int] = None,
        ring_intensity: Optional[int] = None,
        wait_for_queue: bool = True,
        queue_timeout_seconds: float = 10.0,
    ) -> Dict[str, Any]:
        """Set BoxMini light master/coaxial/ring state through queued hardware paths."""
        system = self.require_system()
        state = getattr(system, "state", {}) or {}
        if not isinstance(state, dict) or "light_settings" not in state:
            raise DropLogicMCPError(
                "Loaded system has no light_settings state. Use this tool only on systems with a light module."
            )

        coaxial = None
        ring = None
        if coaxial_intensity is not None:
            coaxial = self._validate_light_intensity("coaxial_intensity", coaxial_intensity)
        if ring_intensity is not None:
            ring = self._validate_light_intensity("ring_intensity", ring_intensity)

        if light_on is None and ((coaxial is not None and coaxial > 0) or (ring is not None and ring > 0)):
            light_on = True
        if (
            light_on is None
            and coaxial is not None
            and ring is not None
            and coaxial == 0
            and ring == 0
        ):
            light_on = False
        if light_on is False:
            coaxial = 0
            ring = 0

        updates = []
        if light_on is True:
            updates.append(("light_settings.light_on", True))
        if coaxial is not None:
            updates.append(("light_settings.coaxial_intensity", coaxial))
        if ring is not None:
            updates.append(("light_settings.ring_intensity", ring))
        if light_on is False:
            updates.append(("light_settings.light_on", False))

        if not updates:
            return {
                "ok": True,
                "changed": False,
                "message": "No light settings were requested.",
                "light": self._light_state_snapshot(),
            }

        actions = []
        with self._lock:
            for path, value in updates:
                try:
                    result = system.update_state(path, value)
                    actions.append({
                        "path": path,
                        "value": value,
                        "ok": bool(result.get("success", True)) if isinstance(result, dict) else True,
                        "result": self.to_jsonable(result),
                    })
                except Exception as exc:
                    actions.append({
                        "path": path,
                        "value": value,
                        "ok": False,
                        "error": str(exc),
                    })

            queue_wait = None
            if wait_for_queue:
                queue_wait = self._wait_for_hardware_queue_empty(
                    timeout_seconds=queue_timeout_seconds,
                    poll_interval=0.05,
                )

        ok = self._actions_ok(actions)
        if queue_wait is not None:
            ok = ok and bool(queue_wait.get("ok"))

        return {
            "ok": ok,
            "changed": True,
            "actions": self._compact_hardware_actions(actions),
            "wait_for_hardware_queue": self._compact_queue_wait(queue_wait),
            "light": self._light_state_snapshot(),
        }

    def light_off(
        self,
        wait_for_queue: bool = True,
        queue_timeout_seconds: float = 10.0,
    ) -> Dict[str, Any]:
        """Turn all BoxMini illumination off: coaxial=0, ring=0, master=false."""
        return self.set_light_state(
            light_on=False,
            coaxial_intensity=0,
            ring_intensity=0,
            wait_for_queue=wait_for_queue,
            queue_timeout_seconds=queue_timeout_seconds,
        )

    def configure_microscope_imaging(
        self,
        channel: str = "Brightfield",
        exposure_time: Optional[int] = None,
        gain: Optional[int] = None,
        coaxial_intensity: Optional[int] = None,
        ring_intensity: Optional[int] = None,
        auto_exposure: Optional[bool] = None,
        restart_streamer: bool = True,
        bring_to_front: bool = False,
        stabilization_wait: float = 0.5,
        queue_timeout_seconds: float = 10.0,
    ) -> Dict[str, Any]:
        """Safely configure microscope imaging; pass only channel/preset to use current saved presets."""
        system = self.require_system()
        profile = self._resolve_microscope_imaging_profile(
            channel=channel,
            overrides={
                "exposure_time": exposure_time,
                "gain": gain,
                "coaxial_intensity": coaxial_intensity,
                "ring_intensity": ring_intensity,
                "auto_exposure": auto_exposure,
            },
        )
        channel = str(profile["channel"])
        exposure_time = int(profile["exposure_time"])
        gain = int(profile["gain"])
        coaxial_intensity = int(profile["coaxial_intensity"])
        ring_intensity = int(profile["ring_intensity"])
        auto_exposure = bool(profile["auto_exposure"])

        actions = []
        streamer = self._get_visualizer_instance(system, "streamer")
        streamer_was_running = False

        if streamer is not None and hasattr(streamer, "is_running"):
            try:
                streamer_was_running = bool(streamer.is_running())
            except Exception:
                streamer_was_running = False

        # Preserve the operator's current overlay preference across channel or
        # exposure changes. Reconfiguring the microscope must not silently
        # re-enable a visual layer that the harness disabled.
        streamer_overlay = True
        if streamer is not None and hasattr(streamer, "electrode_overlay"):
            streamer_overlay = bool(streamer.electrode_overlay)

        if streamer_was_running and hasattr(streamer, "stop"):
            try:
                streamer.stop()
                actions.append({"stop_visualizer": "streamer", "ok": True})
            except Exception as exc:
                actions.append({"stop_visualizer": "streamer", "ok": False, "error": str(exc)})

        updates = []
        if int(coaxial_intensity) > 0 or int(ring_intensity) > 0:
            updates.append(("light_settings.light_on", True))
        updates.extend([
            ("microscope_settings.current_channel", channel),
            ("microscope_settings.auto_exposure", bool(auto_exposure)),
            ("microscope_settings.exposure_time", int(exposure_time)),
            ("microscope_settings.gain", int(gain)),
            ("light_settings.coaxial_intensity", int(coaxial_intensity)),
            ("light_settings.ring_intensity", int(ring_intensity)),
        ])
        for path, value in updates:
            try:
                actions.append({"update_state": path, "result": system.update_state(path, value)})
            except Exception as exc:
                actions.append({"update_state": path, "ok": False, "error": str(exc)})

        queue_wait = self._wait_for_hardware_queue_empty(
            timeout_seconds=queue_timeout_seconds,
            poll_interval=0.05,
        )
        actions.append({"wait_for_hardware_queue": queue_wait})

        if stabilization_wait and stabilization_wait > 0:
            time.sleep(min(float(stabilization_wait), 10.0))

        streamer_result = None
        if restart_streamer:
            try:
                streamer_result = self.set_streamer_source(
                    source="microscope",
                    electrode_overlay=streamer_overlay,
                    bring_to_front=bring_to_front,
                )
                actions.append({"set_streamer_source": streamer_result})
                if streamer_was_running or streamer is not None:
                    start_result = self.start_visualizer("streamer")
                    actions.append({"start_visualizer": start_result})
            except Exception as exc:
                actions.append({"restart_streamer": {"ok": False, "error": str(exc)}})

        return {
            "ok": self._actions_ok(actions),
            "channel": channel,
            "exposure_time": int(exposure_time),
            "gain": int(gain),
            "coaxial_intensity": int(coaxial_intensity),
            "ring_intensity": int(ring_intensity),
            "auto_exposure": bool(auto_exposure),
            "preset": profile.get("preset"),
            "streamer_was_running": streamer_was_running,
            "actions": self._compact_hardware_actions(actions),
            "visualizers": self._compact_visualizer_status(self.visualizer_status()),
        }

    def configure_camera_imaging(
        self,
        exposure_time: int = 72000,
        gain: int = 0,
        auto_exposure: bool = False,
        queue_timeout_seconds: float = 10.0,
    ) -> Dict[str, Any]:
        """Safely configure the primary camera exposure/gain state."""
        system = self.require_system()
        actions = []
        updates = [
            ("camera_settings.auto_exposure", bool(auto_exposure)),
            ("camera_settings.exposure_time", int(exposure_time)),
            ("camera_settings.gain", int(gain)),
        ]
        for path, value in updates:
            try:
                actions.append({"update_state": path, "result": system.update_state(path, value)})
            except Exception as exc:
                actions.append({"update_state": path, "ok": False, "error": str(exc)})

        queue_wait = self._wait_for_hardware_queue_empty(
            timeout_seconds=queue_timeout_seconds,
            poll_interval=0.05,
        )
        actions.append({"wait_for_hardware_queue": queue_wait})
        return {
            "ok": self._actions_ok(actions),
            "exposure_time": int(exposure_time),
            "gain": int(gain),
            "auto_exposure": bool(auto_exposure),
            "actions": self._compact_hardware_actions(actions),
        }

    def capture_droplet_images(
        self,
        droplet_ids: Optional[List[int]] = None,
        channels: Optional[List[Any]] = None,
        output_dir: Optional[str] = None,
        temperature_label: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        capture_source: str = "pause_streamer",
        restart_streamer: bool = True,
        restore_low_light: bool = True,
        image_format: str = "png",
        wait_before_check: float = 0.5,
        wait_after_check: float = 0.5,
        retry_camera_until_success: bool = False,
    ) -> Dict[str, Any]:
        """Move to droplets and save images; channel strings like FAM resolve current saved imaging presets."""
        system = self.require_system()
        advanced_drop = self.require_advanced_drop()

        capture_source = (capture_source or "pause_streamer").lower()
        if capture_source != "pause_streamer":
            raise DropLogicMCPError(
                "Persisted microscope captures must use capture_source='pause_streamer'. "
                "The live streamer is for viewing, not experimental image acquisition."
            )

        ext = (image_format or "png").lstrip(".").lower()
        if ext == "jpeg":
            ext = "jpg"
        if ext not in {"png", "jpg"}:
            raise DropLogicMCPError("image_format must be png, jpg, or jpeg.")

        if droplet_ids is None:
            droplet_ids = [
                int(droplet.id)
                for droplet in advanced_drop.droplets
                if hasattr(droplet, "id")
            ]
        droplet_ids = [int(droplet_id) for droplet_id in droplet_ids]
        if not droplet_ids:
            raise DropLogicMCPError("capture_droplet_images requires at least one droplet id.")

        channel_profiles = self._normalize_imaging_channels(channels)
        if not channel_profiles:
            raise DropLogicMCPError("capture_droplet_images requires at least one channel.")

        if output_dir is None or not str(output_dir).strip():
            output_dir = self._new_capture_directory(
                "droplet_imaging",
                "droplet_imaging",
            )
        else:
            output_dir = self._resolve_capture_directory(output_dir, "droplet_imaging")

        streamer = self._get_visualizer_instance(system, "streamer")
        streamer_was_running = False
        if streamer is not None and hasattr(streamer, "is_running"):
            try:
                streamer_was_running = bool(streamer.is_running())
            except Exception:
                streamer_was_running = False

        stopped_streamer = False
        if streamer is not None and hasattr(streamer, "stop"):
            try:
                streamer.stop()
                stopped_streamer = True
            except Exception as exc:
                raise DropLogicMCPError(
                    "Could not stop streamer before direct/full-resolution capture: "
                    f"{exc}"
                ) from exc
        captures = []
        errors = []
        started_at = datetime.now().isoformat()
        try:
            for droplet_id in droplet_ids:
                if retry_camera_until_success and self._melting_curve_stop_event.is_set():
                    break
                droplet_entry = {
                    "droplet_id": droplet_id,
                    "moved": False,
                    "captures": [],
                    "errors": [],
                }
                try:
                    moved = advanced_drop.move_to_droplet_center(
                        droplet_id,
                        wait_before_check=wait_before_check,
                        wait_after_check=wait_after_check,
                    )
                    droplet_entry["moved"] = bool(moved)
                    if not moved:
                        raise RuntimeError(
                            f"Stage arrival was not confirmed for droplet {droplet_id}; "
                            "no photo taken. Check the stage and retry "
                            "capture_droplet_images with this droplet ID."
                        )
                    droplet_entry["stage_arrival"] = getattr(
                        advanced_drop, "last_capture_stage", None
                    )
                except Exception as exc:
                    droplet_entry["errors"].append(f"move_to_droplet_center failed: {exc}")
                    errors.append({"droplet_id": droplet_id, "error": str(exc)})
                    captures.append(droplet_entry)
                    continue

                for profile in channel_profiles:
                    if retry_camera_until_success and self._melting_curve_stop_event.is_set():
                        break
                    channel_name = profile["channel"]
                    safe_channel = "".join(
                        char if char.isalnum() or char in ("-", "_") else "_"
                        for char in channel_name
                    )
                    tag_parts = []
                    if temperature_label:
                        tag_parts.append(str(temperature_label))
                    if profile.get("label"):
                        tag_parts.append(str(profile["label"]))
                    tag = "_".join(tag_parts)
                    filename_parts = [f"droplet{droplet_id:03d}", safe_channel]
                    if tag:
                        filename_parts.append(tag)
                    filename_parts.append(datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
                    droplet_dir = os.path.join(output_dir, f"droplet{droplet_id:03d}", safe_channel)
                    os.makedirs(droplet_dir, exist_ok=True)
                    image_path = os.path.join(droplet_dir, "_".join(filename_parts) + f".{ext}")

                    try:
                        acquisition = {}
                        camera_attempt = 0
                        while True:
                            try:
                                acquisition.clear()
                                frame = capture_channel_frame(
                                    system,
                                    channel=channel_name,
                                    exposure_time=int(profile["exposure_time"]),
                                    gain=int(profile.get("gain", 12)),
                                    coaxial_intensity=int(profile.get("coaxial_intensity", 0)),
                                    ring_intensity=int(profile.get("ring_intensity", 0)),
                                    frame_wait=float(profile.get("frame_wait", 0.2)),
                                    timeout_per_frame=float(profile.get("timeout_per_frame", 10.0)),
                                    mode=str(profile.get("mode", "brightfield")),
                                    use_streamer=(capture_source == "streamer"),
                                    queue_timeout=float(profile.get("queue_timeout", 10.0)),
                                    capture_metadata=acquisition,
                                )
                                if frame is None or getattr(frame, "size", 0) == 0:
                                    raise RuntimeError("capture returned an empty frame")
                                break
                            except Exception as exc:
                                if not retry_camera_until_success or self._melting_curve_stop_event.is_set():
                                    raise
                                camera_attempt += 1
                                self._update_melting_curve_status(
                                    str((metadata or {}).get("routine_id") or ""),
                                    capture_retry={
                                        "droplet_id": droplet_id,
                                        "channel": channel_name,
                                        "attempt": camera_attempt,
                                        "error": str(exc),
                                        "at": time.time(),
                                    },
                                )
                                self._write_melting_curve_status_snapshot()
                                if self._melting_curve_stop_event.wait(min(10.0, 2.0 * camera_attempt)):
                                    raise InterruptedError("Capture paused or cancelled during camera retry") from exc
                        if retry_camera_until_success:
                            self._update_melting_curve_status(
                                str((metadata or {}).get("routine_id") or ""), capture_retry=None
                            )
                        settings_snapshot = snapshot_capture_settings(system)
                        saved = save_image_atomic(
                            image_path,
                            frame,
                            self.capture_events,
                            frame_id=acquisition.get("frame_id"),
                            metadata={"droplet_id": droplet_id, "channel": channel_name},
                        )
                        droplet_entry["captures"].append(
                            {
                                "channel": channel_name,
                                "path": image_path,
                                "capture_id": saved["capture_id"],
                                "capture_sequence": saved["sequence"],
                                "frame_id": saved["frame_id"],
                                "shape": list(getattr(frame, "shape", [])),
                                "profile": self.to_jsonable(profile),
                                "settings_snapshot": self.to_jsonable(settings_snapshot),
                                "acquisition": self.to_jsonable(acquisition),
                                "saved_at": datetime.now().isoformat(),
                            }
                        )
                    except Exception as exc:
                        error = {
                            "droplet_id": droplet_id,
                            "channel": channel_name,
                            "error": str(exc),
                        }
                        droplet_entry["errors"].append(error)
                        errors.append(error)

                if restore_low_light:
                    try:
                        system.update_state("light_settings.coaxial_intensity", 0)
                        system.update_state("light_settings.ring_intensity", 0)
                        system.update_state("light_settings.light_on", False)
                        self._wait_for_hardware_queue_empty(
                            timeout_seconds=10.0,
                            poll_interval=0.05,
                        )
                    except Exception:
                        pass

                captures.append(droplet_entry)
        finally:
            if restore_low_light:
                try:
                    system.update_state("light_settings.coaxial_intensity", 0)
                    system.update_state("light_settings.ring_intensity", 0)
                    system.update_state("light_settings.light_on", False)
                    self._wait_for_hardware_queue_empty(
                        timeout_seconds=10.0,
                        poll_interval=0.05,
                    )
                except Exception:
                    pass
            if restart_streamer and (streamer_was_running or stopped_streamer):
                try:
                    self.set_streamer_source(
                        source="microscope",
                        electrode_overlay=True,
                        bring_to_front=False,
                    )
                    self.start_visualizer("streamer")
                except Exception as exc:
                    errors.append({"scope": "restart_streamer", "error": str(exc)})

        payload = {
            "ok": not errors,
            "output_dir": output_dir,
            "started_at": started_at,
            "finished_at": datetime.now().isoformat(),
            "temperature_label": temperature_label,
            "metadata": self.to_jsonable(metadata or {}),
            "capture_source": capture_source,
            "streamer_was_running": streamer_was_running,
            "streamer_stopped_for_capture": stopped_streamer,
            "channels": self.to_jsonable(channel_profiles),
            "captures": self.to_jsonable(captures),
            "errors": self.to_jsonable(errors),
        }

        metadata_path = os.path.join(output_dir, "metadata.json")
        with open(metadata_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, default=str)
        payload["metadata_path"] = metadata_path
        return payload

    def measure_droplet_volumes(
        self,
        droplet_id: Optional[int] = None,
        gap_height_microns: Optional[float] = None,
        camera_model: Optional[str] = None,
        confidence_threshold: float = 0.5,
        max_detections: int = 20,
        output_dir: Optional[str] = None,
        verify_voltage: bool = False,
    ) -> Dict[str, Any]:
        """Acquire brightfield and estimate every visible droplet's volume in nL.

        Detection IDs belong to this image only. Centering on a registered ID
        does not identify the liquid or change its verification/plan state.
        """
        system = self.require_system()
        calibration = (system.state or {}).get("calibration", {})
        volume_config = calibration.get("droplet_volume", {})
        pixel_config = calibration.get("pixel_calibration", {})
        camera_model = camera_model or volume_config.get("camera_model")
        if not camera_model and len(pixel_config) == 1:
            camera_model = next(iter(pixel_config))
        configured_gap = volume_config.get("gap_height_microns")
        gap_source = ("argument" if gap_height_microns is not None else
                      "loaded_calibration" if configured_gap is not None else
                      "converter_default_50um")
        try:
            gap = positive_number(
                gap_height_microns if gap_height_microns is not None
                else configured_gap if configured_gap is not None
                else DEFAULT_DROPLET_GAP_MICRONS, "gap_height_microns",
            )
            scale = positive_number(
                pixel_config.get(camera_model, {}).get("microns_per_pixel"),
                "microns_per_pixel",
            )
            threshold = positive_number(confidence_threshold, "confidence_threshold")
            if not 0.5 <= threshold <= 1:
                raise ValueError("confidence_threshold must be between 0.5 and 1")
            if isinstance(max_detections, bool) or not isinstance(max_detections, int) or not 1 <= max_detections <= 100:
                raise ValueError("max_detections must be an integer from 1 to 100")
            if droplet_id is not None and (isinstance(droplet_id, bool) or not isinstance(droplet_id, int)):
                raise ValueError("droplet_id must be an integer")
        except ValueError as exc:
            raise DropLogicMCPError(
                f"Cannot measure droplet volumes: {exc}. Confirm the cartridge gap "
                "in calibration.droplet_volume.gap_height_microns or pass it explicitly; "
                "select the calibrated camera_model from calibration.pixel_calibration. "
                "No hardware action was taken."
            ) from exc

        advanced = self.require_advanced_drop()
        executor = getattr(advanced, "executor", None)
        with self._lock, self._temperature_routine_lock, self._melting_curve_lock, \
                (getattr(executor, "execution_lock", None) or nullcontext()):
            if getattr(getattr(executor, "state", None), "is_executing", False):
                raise DropLogicMCPError("Pause execution at a breakpoint before measuring volumes.")
            for thread in (self._melting_curve_thread, self._temperature_routine_thread):
                if thread is not None and thread.is_alive():
                    raise DropLogicMCPError("Wait for the active thermal/capture routine before measuring volumes.")

            # Resolve an applied footprint, never a planner's future origin/shape.
            target = None
            position_context = None
            if droplet_id is not None:
                try:
                    frame_idx, source, positions, droplets = advanced._resolve_verification_targets(
                        droplet_ids=[droplet_id]
                    )
                    droplet = next(d for d in droplets if d.id == droplet_id)
                    row, col = positions[droplet_id]
                    row += (min(p[0] for p in droplet.shape) + max(p[0] for p in droplet.shape)) / 2
                    col += (min(p[1] for p in droplet.shape) + max(p[1] for p in droplet.shape)) / 2
                    mapping = self._execution_scene_coordinate_mapping(system)
                    if not mapping or "Z" not in mapping["chip_origin"]:
                        raise ValueError("Loaded electrode-to-stage calibration is incomplete")
                    target = {
                        axis: int(mapping["chip_origin"][axis] + mapping["offset"].get(axis, 0)
                                  + row * (mapping["inter_row"][i] if i < len(mapping["inter_row"]) else 0)
                                  + col * (mapping["inter_column"][i] if i < len(mapping["inter_column"]) else 0))
                        for i, axis in enumerate(("X", "Y", "Z"))
                    }
                    position_context = {"source": source, "frame_idx": frame_idx,
                                        "expected_position": list(positions[droplet_id])}
                except (ValueError, StopIteration) as exc:
                    raise DropLogicMCPError(f"Cannot center for volume measurement: {exc}") from exc
            else:
                stage = getattr(system, "xy_stage", None)
                if stage is None or not all(stage.is_motion_complete(axis) for axis in ("X", "Y", "Z")):
                    raise DropLogicMCPError("Current microscope field is moving or has no stage readback.")
                target = self._read_stage_position(stage)
                if target is None or set(target) != {"X", "Y", "Z"}:
                    raise DropLogicMCPError("Cannot confirm the current microscope position.")

            profile = self._resolve_microscope_imaging_profile(channel="Brightfield")
            directory = (self._resolve_capture_directory(output_dir, "droplet_volumes")
                         if output_dir else self._new_capture_directory("droplet_volumes", "volume"))
            os.makedirs(directory, exist_ok=True)
            stem = "volume_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            raw_path = os.path.join(directory, stem + ".png")
            annotated_path = os.path.join(directory, stem + "_annotated.png")
            manifest_path = os.path.join(directory, stem + ".json")
            saved = snapshot_capture_settings(system)["state"]
            streamer = getattr(system, "streamer", None)
            streamer_running = bool(streamer is not None and getattr(streamer, "running", False))
            errors = []
            evidence = {"profile": profile, "position_context": position_context,
                        "verify_voltage": bool(verify_voltage)}
            voltage_guard = None
            voltage_validator = getattr(advanced, "validator", None)
            voltage_apply = getattr(voltage_validator, "_apply_matrix_voltage_profile", None)
            summary = {"ok": False, "requested_droplet_id": droplet_id,
                       "droplets": [], "detection_count": 0, "usable_count": 0,
                       "recommended_detection_id": None,
                       "verify_voltage": bool(verify_voltage),
                       "calibration": {"camera_model": camera_model, "microns_per_pixel": scale,
                                       "gap_height_microns": gap,
                                       "gap_source": gap_source},
                       "metadata_path": manifest_path}
            try:
                if verify_voltage:
                    if not callable(voltage_apply):
                        raise RuntimeError(
                            "VerifyVoltage volume measurement requires matrix voltage enforcement"
                        )
                    verify_values = preset_voltage_values(
                        getattr(system, "state", {}) or {}, "VerifyVoltage"
                    )
                    voltage_apply(list(verify_values), "VerifyVoltage for volume measurement")
                    voltage_guard = {
                        "preset": "VerifyVoltage",
                        "values": list(verify_values),
                        "action": "applied_before_capture",
                    }
                    evidence["voltage_guard"] = voltage_guard
                if streamer_running:
                    stopped = self.stop_visualizer("streamer")
                    if stopped.get("ok") is False or getattr(streamer, "running", False):
                        raise RuntimeError("Could not stop streamer for fresh microscope acquisition")
                evidence["stage_arrival"] = move_stage_for_capture(system, target)
                acquisition = {}
                frame = capture_channel_frame(
                    system, channel="Brightfield", exposure_time=int(profile["exposure_time"]),
                    gain=int(profile["gain"]), coaxial_intensity=int(profile["coaxial_intensity"]),
                    ring_intensity=int(profile["ring_intensity"]), mode="brightfield",
                    use_streamer=False, capture_metadata=acquisition,
                )
                evidence["acquisition"] = acquisition
                evidence["settings_snapshot"] = snapshot_capture_settings(system)
                if not cv2.imwrite(raw_path, frame):
                    raise RuntimeError("Could not save raw volume measurement image")
                summary["raw_image_path"] = raw_path
                summary["measured_at"] = datetime.now().isoformat()
                detector = getattr(getattr(advanced, "validator", None), "detector", None)
                if detector is None:
                    from droplogic.utils.drop_vision.droplet_detector import DropletDetector
                    detector = DropletDetector()
                detections = detector.detect(frame, confidence_threshold=threshold,
                                             return_annotated=False, strict=True)
                measured, annotated = measure_visible_droplets(frame, detections, scale, gap, threshold)
                summary.update(measured)
                if not cv2.imwrite(annotated_path, annotated):
                    raise RuntimeError("Could not save annotated volume measurement image")
                summary["annotated_image_path"] = annotated_path
                summary["ok"] = True
            except Exception as exc:
                errors.append({"scope": "measurement", "error": str(exc)})
            finally:
                # Restore the prior microscope/light state on success and failure.
                paths = {"channel": "microscope_settings.current_channel",
                         "auto_exposure": "microscope_settings.auto_exposure",
                         "exposure_time": "microscope_settings.exposure_time",
                         "gain": "microscope_settings.gain",
                         "coaxial_intensity": "light_settings.coaxial_intensity",
                         "ring_intensity": "light_settings.ring_intensity",
                         "light_on": "light_settings.light_on"}
                for key, path in paths.items():
                    if saved.get(key) is not None:
                        try:
                            if system.update_state(path, saved[key]) is False:
                                raise RuntimeError(f"Restoration rejected for {path}")
                        except Exception as exc:
                            errors.append({"scope": "restore_settings", "error": str(exc)})
                if verify_voltage and callable(voltage_apply):
                    try:
                        run_values = preset_voltage_values(
                            getattr(system, "state", {}) or {}, "RunVoltage"
                        )
                        voltage_apply(
                            list(run_values),
                            "RunVoltage restoration after volume measurement",
                            tolerance=EXECUTION_VOLTAGE_TOLERANCE,
                        )
                        voltage_guard = {
                            **(voltage_guard or {}),
                            "restored_preset": "RunVoltage",
                            "restored_values": list(run_values),
                            "action": "restored_run_voltage",
                        }
                        evidence["voltage_guard"] = voltage_guard
                    except Exception as exc:
                        errors.append({"scope": "restore_voltage", "error": str(exc)})
                try:
                    if not self._wait_for_hardware_queue_empty(timeout_seconds=10, poll_interval=0.05).get("ok"):
                        raise RuntimeError("Restoration hardware queue failed or timed out")
                except Exception as exc:
                    errors.append({"scope": "restore_settings", "error": str(exc)})
                if streamer_running:
                    try:
                        if self.start_visualizer("streamer").get("ok") is False:
                            raise RuntimeError("Could not restart previous streamer")
                    except Exception as exc:
                        errors.append({"scope": "restore_streamer", "error": str(exc)})
            summary["voltage_guard"] = self.to_jsonable(voltage_guard)
            summary["errors"] = errors
            summary["ok"] = summary["ok"] and not errors
            with open(manifest_path, "w", encoding="utf-8") as handle:
                json.dump({**summary, "evidence": self.to_jsonable(evidence)}, handle, indent=2)
            summary["droplets_omitted"] = max(0, len(summary["droplets"]) - max_detections)
            summary["droplets"] = summary["droplets"][:max_detections]
            return summary

    def temperature_hold(
        self,
        target_c: float,
        hold_seconds: float,
        tolerance_c: float = 0.2,
        settle_timeout_seconds: float = 600.0,
        sample_interval_seconds: float = 5.0,
        require_settle: bool = False,
        max_samples: int = 20,
        hold_policy: str = "timed_capture",
    ) -> Dict[str, Any]:
        """Set temperature and optionally wait/hold with compact sampling."""
        result = self._temperature_hold_impl(
            target_c=target_c,
            hold_seconds=hold_seconds,
            tolerance_c=tolerance_c,
            settle_timeout_seconds=settle_timeout_seconds,
            sample_interval_seconds=sample_interval_seconds,
            require_settle=require_settle,
            max_samples=max_samples,
            hold_policy=hold_policy,
        )
        return self.to_jsonable(result)

    def temperature_sweep(
        self,
        steps: List[Dict[str, Any]],
        tolerance_c: float = 0.2,
        settle_timeout_seconds: float = 600.0,
        sample_interval_seconds: float = 5.0,
        require_settle: bool = False,
        max_samples_per_step: int = 20,
        stop_on_error: bool = True,
        hold_policy: str = "timed_capture",
    ) -> Dict[str, Any]:
        """Run a list of temperature hold steps with compact results."""
        if not isinstance(steps, list) or not steps:
            raise DropLogicMCPError("temperature_sweep expects a non-empty list of steps.")

        results = []
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                item = {"index": index, "ok": False, "error": "step must be an object"}
                results.append(item)
                if stop_on_error:
                    break
                continue

            target = step.get("target_c", step.get("target", step.get("temperature")))
            hold = step.get("hold_seconds", step.get("duration_seconds", step.get("hold", 0)))
            if target is None:
                item = {"index": index, "ok": False, "error": "missing target_c"}
                results.append(item)
                if stop_on_error:
                    break
                continue

            item = self._temperature_hold_impl(
                target_c=float(target),
                hold_seconds=float(hold or 0),
                tolerance_c=float(step.get("tolerance_c", tolerance_c)),
                settle_timeout_seconds=float(step.get("settle_timeout_seconds", settle_timeout_seconds)),
                sample_interval_seconds=float(step.get("sample_interval_seconds", sample_interval_seconds)),
                require_settle=bool(step.get("require_settle", require_settle)),
                max_samples=int(step.get("max_samples", max_samples_per_step)),
                hold_policy=str(step.get("hold_policy", hold_policy)),
            )
            item["index"] = index
            results.append(item)
            if stop_on_error and not item.get("ok"):
                break

        return {
            "ok": all(item.get("ok") for item in results),
            "requested_steps": len(steps),
            "completed_steps": sum(1 for item in results if item.get("ok")),
            "results": self.to_jsonable(results),
        }

    def start_temperature_routine(
        self,
        steps: List[Dict[str, Any]],
        tolerance_c: float = 0.2,
        settle_timeout_seconds: float = 600.0,
        sample_interval_seconds: float = 5.0,
        require_settle: bool = True,
        max_samples_per_step: int = 20,
        stop_on_error: bool = True,
        hold_policy: str = "stable",
    ) -> Dict[str, Any]:
        """Start a background temperature-only routine and return immediately."""
        normalized_steps = self._normalize_temperature_steps(
            steps=steps,
            tolerance_c=tolerance_c,
            settle_timeout_seconds=settle_timeout_seconds,
            sample_interval_seconds=sample_interval_seconds,
            require_settle=require_settle,
            max_samples_per_step=max_samples_per_step,
            hold_policy=hold_policy,
        )

        with self._temperature_routine_lock:
            if (
                self._temperature_routine_thread is not None
                and self._temperature_routine_thread.is_alive()
            ):
                status = self.temperature_routine_status()
                raise DropLogicMCPError(
                    "A temperature routine is already running. "
                    f"Current routine id: {status.get('routine_id')}. "
                    "Call temperature_routine_status() or cancel_temperature_routine()."
                )

            routine_id = uuid.uuid4().hex[:12]
            self._temperature_routine_stop_event.clear()
            self._temperature_routine_status = {
                "routine_id": routine_id,
                "running": True,
                "completed": False,
                "cancel_requested": False,
                "ok": None,
                "started_at": time.time(),
                "finished_at": None,
                "requested_steps": len(normalized_steps),
                "current_step_index": 0,
                "completed_steps": 0,
                "active_step": None,
                "results": [],
                "last_sample": None,
                "error": None,
            }
            self._temperature_routine_thread = threading.Thread(
                target=self._run_temperature_routine,
                args=(routine_id, normalized_steps, bool(stop_on_error)),
                name=f"DropLogicTemperatureRoutine-{routine_id}",
                daemon=True,
            )
            self._temperature_routine_thread.start()
            return self.temperature_routine_status()

    def temperature_routine_status(self) -> Dict[str, Any]:
        """Return compact status for the active or last temperature routine."""
        with self._temperature_routine_lock:
            status = dict(self._temperature_routine_status or {})
            if not status:
                return {
                    "running": False,
                    "completed": False,
                    "thread_alive": False,
                    "message": "No temperature routine has been started in this runtime.",
                }
            thread = self._temperature_routine_thread
            status["thread_alive"] = bool(thread is not None and thread.is_alive())
            status["recommended_wait_seconds"] = 30.0 if status.get("running") else None
            status["next_check_after_seconds"] = status["recommended_wait_seconds"]
            return self.to_jsonable(status)

    def cancel_temperature_routine(self) -> Dict[str, Any]:
        """Ask the background temperature routine to stop after its current poll."""
        with self._temperature_routine_lock:
            if self._temperature_routine_status is None:
                return {
                    "ok": True,
                    "cancel_requested": False,
                    "message": "No temperature routine is active.",
                }
            self._temperature_routine_stop_event.set()
            self._temperature_routine_status["cancel_requested"] = True
            return self.temperature_routine_status()

    def start_melting_curve_capture(
        self,
        start_c: Optional[float] = None,
        end_c: Optional[float] = None,
        step_c: float = 0.5,
        temperature_steps: Optional[List[Dict[str, Any]]] = None,
        hold_seconds: float = 300.0,
        droplet_ids: Optional[List[int]] = None,
        channels: Optional[List[Any]] = None,
        output_dir: Optional[str] = None,
        capture_mode: str = "droplets",
        visualizer: str = "streamer",
        frame_source: str = "device_raw",
        tolerance_c: float = 0.2,
        settle_timeout_seconds: float = 600.0,
        sample_interval_seconds: float = 5.0,
        require_settle: bool = True,
        max_samples_per_step: int = 20,
        hold_policy: str = "stable",
        stop_on_error: bool = True,
        metadata: Optional[Dict[str, Any]] = None,
        capture_source: str = "pause_streamer",
        restart_streamer: bool = True,
        restore_low_light: bool = True,
        image_format: str = "png",
        wait_before_check: float = 0.5,
        wait_after_check: float = 0.5,
        _protocol: str = "melting_curve_capture",
    ) -> Dict[str, Any]:
        """Start a background melting curve that captures after every temperature step.

        ``sample_interval_seconds`` samples temperature telemetry; it does not
        schedule images. Periodic incubation images use
        :meth:`start_time_series_capture`.
        """
        self.require_system()
        capture_mode = self._normalize_melting_curve_capture_mode(capture_mode)
        if metadata is not None and not isinstance(metadata, dict):
            raise DropLogicMCPError("metadata must be an object when provided.")
        metadata = dict(metadata or {})

        # A long single step plus a short telemetry interval is a common
        # accidental request for a time series.  The melting-curve contract
        # captures once, after the step completes; fail before starting a
        # multi-hour background job so the caller cannot mistake telemetry for
        # photos.  An explicit step-end declaration keeps the intentional
        # single-final-photo workflow available.
        if (
            _protocol != "time_series_capture"
            and temperature_steps is not None
            and len(temperature_steps) == 1
        ):
            raw_step = temperature_steps[0]
            if isinstance(raw_step, dict):
                try:
                    raw_hold = float(
                        raw_step.get(
                            "hold_seconds",
                            raw_step.get("duration_seconds", raw_step.get("hold", 0)),
                        )
                        or 0
                    )
                    raw_interval = max(0.1, float(raw_step.get("sample_interval_seconds", sample_interval_seconds)))
                except (TypeError, ValueError) as exc:
                    raise DropLogicMCPError(
                        "temperature_steps[0] has an invalid hold or sample interval."
                    ) from exc
                capture_schedule = str(metadata.get("capture_schedule", "")).strip().lower()
                purpose = str(
                    metadata.get("purpose", metadata.get("protocol", metadata.get("experiment_type", "")))
                ).strip().lower()
                looks_like_time_series = any(
                    marker in purpose for marker in ("incub", "time_series", "timeseries", "kinetic", "monitor")
                )
                if (
                    raw_hold >= max(900.0, raw_interval * 10.0)
                    and capture_schedule not in {"step_end", "single_capture", "single_final"}
                ) or looks_like_time_series:
                    raise DropLogicMCPError(
                        "This melting-curve request has one long temperature step, so it will produce "
                        "one photo after the hold. sample_interval_seconds controls temperature telemetry "
                        "only; it does not schedule photos. Use start_time_series_capture for periodic "
                        "incubation images, or set metadata.capture_schedule='step_end' when one final "
                        "photo is intentional."
                    )

        if temperature_steps is not None:
            steps = self._normalize_temperature_steps(
                steps=temperature_steps,
                tolerance_c=tolerance_c,
                settle_timeout_seconds=settle_timeout_seconds,
                sample_interval_seconds=sample_interval_seconds,
                require_settle=require_settle,
                max_samples_per_step=max_samples_per_step,
                hold_policy=hold_policy,
            )
        else:
            if start_c is None or end_c is None:
                raise DropLogicMCPError(
                    "start_melting_curve_capture requires start_c and end_c, "
                    "or an explicit temperature_steps list."
                )
            steps = self._normalize_melting_curve_steps(
                start_c=float(start_c),
                end_c=float(end_c),
                step_c=float(step_c),
                hold_seconds=float(hold_seconds),
                tolerance_c=tolerance_c,
                settle_timeout_seconds=settle_timeout_seconds,
                sample_interval_seconds=sample_interval_seconds,
                require_settle=require_settle,
                max_samples_per_step=max_samples_per_step,
                hold_policy=hold_policy,
            )

        if capture_mode == "droplets":
            advanced_drop = self.require_advanced_drop()
            if droplet_ids is None:
                droplet_ids = [
                    int(droplet.id)
                    for droplet in getattr(advanced_drop, "droplets", [])
                    if hasattr(droplet, "id")
                ]
            droplet_ids = [int(droplet_id) for droplet_id in droplet_ids]
            if not droplet_ids:
                raise DropLogicMCPError(
                    "Droplet melting-curve capture requires at least one droplet id."
                )
            channels = channels or ["FAM"]
            if not self._normalize_imaging_channels(channels):
                raise DropLogicMCPError("Droplet melting-curve capture requires at least one channel.")
        else:
            droplet_ids = []
            channels = []

        if output_dir is None or not str(output_dir).strip():
            output_dir = self._new_capture_directory(
                "melting_curves",
                "melting_curve",
            )
        else:
            output_dir = self._resolve_capture_directory(output_dir, "melting_curves")

        with self._temperature_routine_lock:
            temperature_thread = self._temperature_routine_thread
            if temperature_thread is not None and temperature_thread.is_alive():
                status = self.temperature_routine_status()
                raise DropLogicMCPError(
                    "A temperature routine is already running. "
                    f"Current routine id: {status.get('routine_id')}. "
                    "Cancel or wait for it before starting melting-curve capture."
                )

        with self._melting_curve_lock:
            if self._melting_curve_thread is not None and self._melting_curve_thread.is_alive():
                status = self.melting_curve_capture_status()
                raise DropLogicMCPError(
                    "A melting-curve capture is already running. "
                    f"Current routine id: {status.get('routine_id')}."
                )

            routine_id = uuid.uuid4().hex[:12]
            self._melting_curve_stop_event.clear()
            self._melting_curve_status = {
                "routine_id": routine_id,
                "protocol": str(_protocol or "melting_curve_capture"),
                "running": True,
                "completed": False,
                "cancel_requested": False,
                "ok": None,
                "started_at": time.time(),
                "finished_at": None,
                "requested_steps": None if _protocol == "time_series_capture" else len(steps),
                "expected_capture_count": (
                    None if _protocol == "time_series_capture" else len(steps)
                ),
                "current_step_index": 0,
                "completed_steps": 0,
                "completed_capture_count": 0,
                "capture_mode": capture_mode,
                "output_dir": output_dir,
                "metadata_path": os.path.join(output_dir, "melting_curve_capture_status.json"),
                "schedule_duration_seconds": (
                    float(metadata.get("duration_seconds"))
                    if _protocol == "time_series_capture" and metadata.get("duration_seconds") is not None
                    else None
                ),
                "schedule_interval_seconds": (
                    float(metadata.get("interval_seconds"))
                    if _protocol == "time_series_capture" and metadata.get("interval_seconds") is not None
                    else None
                ),
                "droplet_ids": self.to_jsonable(droplet_ids),
                "channels": self.to_jsonable(channels),
                "visualizer": visualizer,
                "frame_source": frame_source,
                "active_step": None,
                "results": [],
                "last_sample": None,
                "last_capture": None,
                "path": "",
                "mime_type": "",
                "error": None,
            }
            self._melting_curve_resume_spec = {
                "steps": self.to_jsonable(steps),
                "options": {
                    "droplet_ids": self.to_jsonable(droplet_ids),
                    "channels": self.to_jsonable(channels),
                    "output_dir": output_dir,
                    "capture_mode": capture_mode,
                    "visualizer": visualizer,
                    "frame_source": frame_source,
                    "metadata": self.to_jsonable(metadata),
                    "capture_source": capture_source,
                    "restart_streamer": restart_streamer,
                    "restore_low_light": restore_low_light,
                    "image_format": image_format,
                    "wait_before_check": wait_before_check,
                    "wait_after_check": wait_after_check,
                    "hold_policy": self._normalize_hold_policy(hold_policy),
                    "protocol": str(_protocol or "melting_curve_capture"),
                },
                "stop_on_error": bool(stop_on_error),
            }
            self._melting_curve_thread = threading.Thread(
                target=self._run_melting_curve_capture,
                args=(
                    routine_id,
                    steps,
                    bool(stop_on_error),
                    {
                        "droplet_ids": droplet_ids,
                        "channels": channels,
                        "output_dir": output_dir,
                        "capture_mode": capture_mode,
                        "visualizer": visualizer,
                        "frame_source": frame_source,
                        "metadata": metadata,
                        "capture_source": capture_source,
                        "restart_streamer": restart_streamer,
                        "restore_low_light": restore_low_light,
                        "image_format": image_format,
                        "wait_before_check": wait_before_check,
                        "wait_after_check": wait_after_check,
                        "hold_policy": self._normalize_hold_policy(hold_policy),
                        "protocol": str(_protocol or "melting_curve_capture"),
                    },
                ),
                name=f"DropLogicMeltingCurveCapture-{routine_id}",
                daemon=True,
            )
            self._melting_curve_thread.start()
            return self.melting_curve_capture_status()

    @staticmethod
    def _build_time_series_steps(
        target_c: float,
        duration_seconds: float,
        interval_seconds: float,
        initial_capture: bool,
        final_capture: bool,
        temperature_sample_interval_seconds: float,
        max_temperature_samples: int,
    ) -> List[Dict[str, Any]]:
        """Build explicit step boundaries for periodic capture.

        The existing melting-curve runner captures after each step.  Encoding
        the schedule as steps lets the time-series tool reuse its tested
        temperature settling, capture, status, and cancellation behavior while
        giving ``interval_seconds`` an unambiguous photo meaning.
        """
        duration = max(0.0, float(duration_seconds))
        interval = float(interval_seconds)
        if interval <= 0:
            raise DropLogicMCPError("interval_seconds must be greater than zero.")
        if duration / interval > 10000:
            raise DropLogicMCPError(
                "The time-series schedule would contain more than 10,000 capture events. "
                "Increase interval_seconds or shorten duration_seconds."
            )
        if not initial_capture and not final_capture and duration <= 0:
            raise DropLogicMCPError(
                "A zero-duration time series needs initial_capture or final_capture enabled."
            )

        capture_times: List[float] = []
        if initial_capture:
            capture_times.append(0.0)
        next_time = interval
        while next_time < duration - 1e-9:
            capture_times.append(round(next_time, 6))
            next_time += interval
        if final_capture and (not capture_times or capture_times[-1] < duration - 1e-9):
            capture_times.append(round(duration, 6))
        if not capture_times:
            raise DropLogicMCPError(
                "The time-series schedule contains no captures. Enable initial_capture or final_capture."
            )

        steps: List[Dict[str, Any]] = []
        previous_time = 0.0
        for index, capture_time in enumerate(capture_times):
            steps.append(
                {
                    "index": index,
                    "target_c": float(target_c),
                    "hold_seconds": max(0.0, round(capture_time - previous_time, 6)),
                    "sample_interval_seconds": max(0.1, float(temperature_sample_interval_seconds)),
                    "max_samples": max(1, int(max_temperature_samples)),
                    "hold_policy": "timed_capture",
                    "scheduled_elapsed_seconds": capture_time,
                }
            )
            previous_time = capture_time
        return steps

    def start_time_series_capture(
        self,
        target_c: float,
        duration_seconds: float,
        interval_seconds: float,
        droplet_ids: Optional[List[int]] = None,
        channels: Optional[List[Any]] = None,
        output_dir: Optional[str] = None,
        capture_mode: str = "droplets",
        visualizer: str = "streamer",
        frame_source: str = "device_raw",
        tolerance_c: float = 0.2,
        settle_timeout_seconds: float = 600.0,
        temperature_sample_interval_seconds: float = 5.0,
        max_temperature_samples: int = 20,
        require_settle: bool = True,
        initial_capture: bool = False,
        final_capture: bool = True,
        metadata: Optional[Dict[str, Any]] = None,
        capture_source: str = "pause_streamer",
        restart_streamer: bool = True,
        restore_low_light: bool = True,
        image_format: str = "png",
        wait_before_check: float = 0.5,
        wait_after_check: float = 0.5,
    ) -> Dict[str, Any]:
        """Start periodic incubation images at one temperature setpoint.

        ``duration_seconds`` includes waiting and complete photo rounds, after
        the initial temperature settle. ``interval_seconds`` is the wait after
        each round, capped at the remaining duration. No cycle count is needed.
        By default, wait first and take a final round at the deadline. A round
        already in progress can finish after the deadline; no other round starts.
        ``temperature_sample_interval_seconds`` controls telemetry only.
        """
        self.require_system()
        if not math.isfinite(float(duration_seconds)) or float(duration_seconds) < 0:
            raise DropLogicMCPError("duration_seconds must be finite and zero or greater.")
        if metadata is not None and not isinstance(metadata, dict):
            raise DropLogicMCPError("metadata must be an object when provided.")
        duration = max(0.0, float(duration_seconds))
        interval = float(interval_seconds)
        if not math.isfinite(interval) or interval <= 0:
            raise DropLogicMCPError("interval_seconds must be finite and greater than zero.")
        if not bool(initial_capture) and not bool(final_capture) and duration <= 0:
            raise DropLogicMCPError(
                "A zero-duration time series needs initial_capture or final_capture enabled."
            )

        # The time-series runner is deliberately given one temperature step.
        # It creates capture cycles at runtime, because a photo round can take
        # longer than the requested interval.  A precomputed step list would
        # add that photo time to every later interval and would make the final
        # capture count incorrect.
        steps = self._normalize_temperature_steps(
            steps=[
                {
                    "target_c": target_c,
                    "hold_seconds": 0.0,
                    "sample_interval_seconds": temperature_sample_interval_seconds,
                    "max_samples": max_temperature_samples,
                    "hold_policy": "timed_capture",
                }
            ],
            tolerance_c=tolerance_c,
            settle_timeout_seconds=settle_timeout_seconds,
            sample_interval_seconds=temperature_sample_interval_seconds,
            require_settle=require_settle,
            max_samples_per_step=max_temperature_samples,
            hold_policy="timed_capture",
        )
        user_metadata = dict(metadata or {})
        user_metadata.update(
            {
                "protocol": "time_series_capture",
                "duration_seconds": duration,
                "interval_seconds": interval,
                "initial_capture": bool(initial_capture),
                "final_capture": bool(final_capture),
                "capture_schedule": "rolling_interval_until_deadline",
                "expected_capture_count": None,
            }
        )
        return self.start_melting_curve_capture(
            temperature_steps=steps,
            droplet_ids=droplet_ids,
            channels=channels,
            output_dir=output_dir,
            capture_mode=capture_mode,
            visualizer=visualizer,
            frame_source=frame_source,
            tolerance_c=tolerance_c,
            settle_timeout_seconds=settle_timeout_seconds,
            sample_interval_seconds=temperature_sample_interval_seconds,
            require_settle=require_settle,
            max_samples_per_step=max_temperature_samples,
            hold_policy="timed_capture",
            stop_on_error=True,
            metadata=user_metadata,
            capture_source=capture_source,
            restart_streamer=restart_streamer,
            restore_low_light=restore_low_light,
            image_format=image_format,
            wait_before_check=wait_before_check,
            wait_after_check=wait_after_check,
            _protocol="time_series_capture",
        )

    def melting_curve_capture_status(self) -> Dict[str, Any]:
        """Return compact status for the active or last melting-curve capture."""
        with self._melting_curve_lock:
            status = dict(self._melting_curve_status or {})
            if not status:
                return {
                    "running": False,
                    "completed": False,
                    "thread_alive": False,
                    "message": "No melting-curve capture has been started in this runtime.",
                }
            thread = self._melting_curve_thread
            status["thread_alive"] = bool(thread is not None and thread.is_alive())
            status["recommended_wait_seconds"] = 30.0 if status.get("running") else None
            status["next_check_after_seconds"] = status["recommended_wait_seconds"]
            return self._compact_melting_curve_status(status)

    def time_series_capture_status(self) -> Dict[str, Any]:
        """Return status for the periodic incubation capture workflow."""
        status = self.melting_curve_capture_status()
        if status.get("protocol") != "time_series_capture":
            return {
                "running": False,
                "completed": False,
                "thread_alive": False,
                "message": "No time-series capture has been started in this runtime.",
            }
        return status

    def cancel_melting_curve_capture(self) -> Dict[str, Any]:
        """Ask the active melting-curve capture to stop after its current wait/capture."""
        with self._melting_curve_lock:
            if self._melting_curve_status is None:
                return {
                    "ok": True,
                    "cancel_requested": False,
                    "message": "No melting-curve capture is active.",
                }
            self._melting_curve_stop_event.set()
            self._melting_curve_status["cancel_requested"] = True
            return self.melting_curve_capture_status()

    def cancel_time_series_capture(self) -> Dict[str, Any]:
        """Cancel the active periodic incubation capture, if any."""
        status = self.time_series_capture_status()
        if status.get("protocol") != "time_series_capture":
            return {
                "ok": True,
                "cancel_requested": False,
                "message": "No time-series capture is active.",
            }
        return self.cancel_melting_curve_capture()

    def pause_melting_curve_capture(self) -> Dict[str, Any]:
        """Pause an active melting-curve capture at the next safe step boundary."""
        with self._melting_curve_lock:
            if self._melting_curve_status is None:
                return {"ok": False, "paused": False, "reason": "no_capture"}
            self._melting_curve_stop_event.set()
            self._melting_curve_status["paused"] = True
            self._melting_curve_status["cancel_requested"] = False
            if self._melting_curve_resume_spec is None:
                self._melting_curve_resume_spec = copy.deepcopy(self._melting_curve_status.get("resume_spec"))
            self._melting_curve_status.pop("resume_spec", None)
            return self.melting_curve_capture_status()

    def resume_melting_curve_capture(self) -> Dict[str, Any]:
        """Resume a paused melting-curve capture from its first unfinished step."""
        with self._melting_curve_lock:
            status = self._melting_curve_status or {}
            spec = self._melting_curve_resume_spec or status.get("resume_spec")
            if not isinstance(spec, dict):
                return {"ok": False, "paused": False, "reason": "no_resume_spec"}
            if self._melting_curve_thread is not None and self._melting_curve_thread.is_alive():
                return {"ok": False, "paused": True, "reason": "capture_running"}
            results = list(status.get("results") or [])
            completed = {int(item.get("index")) for item in results if isinstance(item, dict) and item.get("ok")}
            time_series = (spec.get("options") or {}).get("protocol") == "time_series_capture"
            progress = (spec.get("options") or {}).get("time_series_progress") or {}
            steps = list(spec.get("steps") or []) if time_series else [
                step for step in spec.get("steps") or []
                if int(step.get("index", 0)) not in completed
            ]
            if not steps or (time_series and progress.get("finished")):
                status["paused"] = False
                status["running"] = False
                status["completed"] = True
                return self.melting_curve_capture_status()
            self._melting_curve_stop_event.clear()
            status["paused"] = False
            status["running"] = True
            status["cancel_requested"] = False
            self._melting_curve_thread = threading.Thread(
                target=self._run_melting_curve_capture,
                args=(status.get("routine_id"), steps, bool(spec.get("stop_on_error", True)), dict(spec.get("options") or {})),
                name=f"DropLogicMeltingCurveCapture-{status.get('routine_id')}",
                daemon=True,
            )
            self._melting_curve_thread.start()
            return self.melting_curve_capture_status()

    def visualizer_call(
        self,
        visualizer: str,
        method: str,
        arguments: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Call a whitelisted visualizer method."""
        visualizer_key = self._normalize_visualizer_name(visualizer)
        allowed_methods = self.VISUALIZER_METHODS.get(visualizer_key, set())
        if method not in allowed_methods:
            raise DropLogicMCPError(
                f"Visualizer method '{visualizer}.{method}' is not exposed through MCP. "
                f"Allowed methods: {sorted(allowed_methods)}"
            )
        instance = self._get_visualizer_instance(self.require_system(), visualizer_key)
        if instance is None:
            raise DropLogicMCPError(f"Visualizer '{visualizer}' is not available.")
        func = getattr(instance, method, None)
        if func is None:
            raise DropLogicMCPError(f"Visualizer '{visualizer}' has no method '{method}'.")
        result = func(**(arguments or {}))
        return {
            "visualizer": visualizer_key,
            "method": method,
            "result": self.to_jsonable(result),
            "status": self.visualizer_status().get(visualizer_key),
        }

    def start_visualizer(self, visualizer: str = "matrix") -> Dict[str, Any]:
        """Start a visualizer window when the host platform supports it."""
        instance = self._get_visualizer_instance(self.require_system(), visualizer)
        if instance is None or not hasattr(instance, "start"):
            raise DropLogicMCPError(f"Visualizer '{visualizer}' is not available.")
        previous_auto_front = getattr(instance, "auto_bring_to_front", None)
        if previous_auto_front is not None:
            instance.auto_bring_to_front = False
        try:
            instance.start()
        finally:
            if previous_auto_front is not None:
                instance.auto_bring_to_front = previous_auto_front
        return {
            "ok": True,
            "visualizer": self._normalize_visualizer_name(visualizer),
            "started": True,
            "status": self.visualizer_status().get(self._normalize_visualizer_name(visualizer)),
        }

    def stop_visualizer(self, visualizer: str = "matrix") -> Dict[str, Any]:
        """Stop a visualizer window."""
        instance = self._get_visualizer_instance(self.require_system(), visualizer)
        if instance is None or not hasattr(instance, "stop"):
            raise DropLogicMCPError(f"Visualizer '{visualizer}' is not available.")
        instance.stop()
        return {
            "ok": True,
            "visualizer": self._normalize_visualizer_name(visualizer),
            "stopped": True,
            "status": self.visualizer_status().get(self._normalize_visualizer_name(visualizer)),
        }

    def _visualizer_running_safely(self, visualizer: str) -> bool:
        try:
            instance = self._get_visualizer_instance(self.require_system(), visualizer)
            if instance is None:
                return False
            method = getattr(instance, "is_running", None)
            if method is not None:
                return bool(method())
            thread = getattr(instance, "thread", None)
            return bool(thread is not None and thread.is_alive())
        except Exception:
            return False

    def _recover_visualizer_if_needed(
        self,
        visualizer: str,
        was_running: bool,
    ) -> Optional[Dict[str, Any]]:
        if not was_running:
            return None
        if self._visualizer_running_safely(visualizer):
            return {"needed": False}
        try:
            restarted = self.start_visualizer(visualizer)
            return {
                "needed": True,
                "restarted": True,
                "status": restarted.get("status"),
            }
        except Exception as exc:
            return {
                "needed": True,
                "restarted": False,
                "error": str(exc),
            }

    def bring_visualizer_to_front(self, visualizer: str = "streamer") -> Dict[str, Any]:
        """Bring a visualizer window to the foreground when the host OS allows it."""
        visualizer_key = self._normalize_visualizer_name(visualizer)
        instance = self._get_visualizer_instance(self.require_system(), visualizer_key)
        if instance is None:
            raise DropLogicMCPError(f"Visualizer '{visualizer}' is not available.")

        func = getattr(instance, "bring_to_front", None) or getattr(
            instance, "_bring_to_front", None
        )
        if func is None:
            raise DropLogicMCPError(
                f"Visualizer '{visualizer}' does not support bring_to_front."
            )

        result = func()
        return {
            "ok": True,
            "visualizer": visualizer_key,
            "result": self.to_jsonable(result),
            "status": self.visualizer_status().get(visualizer_key),
        }

    # ---------------------------------------------------------------------
    # Droplet and planning API

    @staticmethod
    def _validate_droplet_metadata(
        name: Optional[str],
        description: Optional[str],
    ) -> Tuple[Optional[str], Optional[str]]:
        """Normalize and validate the small operator-facing droplet metadata."""
        if name is not None:
            name = str(name).strip()
            if not name or any(character.isspace() for character in name):
                raise DropLogicMCPError("Droplet name must be one short word.")
            if len(name) > 48:
                raise DropLogicMCPError("Droplet name must be at most 48 characters.")
        if description is not None:
            description = str(description).strip()
            if not description:
                raise DropLogicMCPError("Droplet description must be a short sentence.")
            if len(description) > 240 or "\n" in description or "\r" in description:
                raise DropLogicMCPError(
                    "Droplet description must be one sentence of at most 240 characters."
                )
        return name, description

    def _validate_new_droplet_footprint(
        self, advanced_drop: Any, droplet_id: int, origin: tuple, target: tuple,
        width: Optional[int], height: Optional[int], shape: Optional[set],
    ) -> None:
        """Reject invalid registration geometry before the registry or plan changes."""
        matrix_shape = self._target_validation_matrix_shape(advanced_drop)
        if matrix_shape is None or min(matrix_shape) < 1:
            raise DropLogicMCPError("Cannot validate droplet bounds: matrix dimensions unavailable. No droplets were created.")
        rows, columns = matrix_shape
        if shape is not None:
            if not shape:
                raise DropLogicMCPError("Droplet shape must not be empty. No droplets were created.")
            offsets = list(shape)
            min_row, max_row = min(r for r, c in offsets), max(r for r, c in offsets)
            min_col, max_col = min(c for r, c in offsets), max(c for r, c in offsets)
        else:
            if width is None and height is None:
                width, height = 1, 1
            if (isinstance(width, bool) or isinstance(height, bool)
                    or not isinstance(width, (int, np.integer))
                    or not isinstance(height, (int, np.integer)) or min(width, height) < 1):
                raise DropLogicMCPError("Provide both positive integer width and height, or a nonempty shape. No droplets were created.")
            min_row, max_row, min_col, max_col = 0, int(height) - 1, 0, int(width) - 1
        for label, (row, col) in (("origin", origin), ("target", target)):
            bottom, right = row + max_row, col + max_col
            top, left = row + min_row, col + min_col
            if top >= 0 and left >= 0 and bottom < rows and right < columns:
                continue
            if shape is not None:
                outside = sum(not (0 <= row + r < rows and 0 <= col + c < columns) for r, c in offsets)
            else:
                inside = max(0, min(rows, bottom + 1) - max(0, top)) * max(0, min(columns, right + 1) - max(0, left))
                outside = int(width) * int(height) - inside
            raise DropLogicMCPError(
                f"Droplet {droplet_id} {label}={list((row, col))}: {outside} electrodes outside "
                f"the {rows}x{columns} matrix. Footprint rows {top}..{bottom}, columns {left}..{right}; "
                f"valid rows 0..{rows - 1}, columns 0..{columns - 1}. "
                "origin/target are footprint anchors in [row,column]; height extends down and width right. "
                "No droplets were created; the existing registry and plan are unchanged."
            )


    def _validate_new_droplet_conflicts(
        self,
        advanced_drop: Any,
        droplet_id: int,
        origin: tuple,
        target: tuple,
        width: Optional[int],
        height: Optional[int],
        shape: Optional[set],
        vital_space: int,
        pending: Optional[List[Any]] = None,
    ) -> Any:
        """Reject a new logical droplet inside an existing footprint or halo.

        Reservoirs are registered droplets too. A caller that wants a product
        from a reservoir must use the extraction planner, which preserves the
        reservoir/product lineage and updates the plan atomically. Silently
        registering a second droplet on top of a reservoir makes the model's
        later plan look valid while the physical state is impossible.
        """
        if shape is None:
            if width is None and height is None:
                width, height = 1, 1
            candidate_shape = {
                (row, col)
                for row in range(int(height))
                for col in range(int(width))
            }
        else:
            candidate_shape = set(shape)
        if (isinstance(vital_space, bool)
                or not isinstance(vital_space, (int, np.integer)) or vital_space < 0):
            raise DropLogicMCPError(
                "vital_space must be a nonnegative integer. No droplets were created."
            )
        candidate = make_advanced_droplet(
            droplet_id=int(droplet_id),
            origin=tuple(origin),
            target=tuple(target),
            shape=candidate_shape,
            vital_space=int(vital_space),
        )
        plan = getattr(advanced_drop, "plan", None)
        active_by_frame = getattr(plan, "active_droplets_per_frame", None)
        # An explicitly empty final active set must not revive historical IDs.
        active_ids = set(active_by_frame[-1] or []) if active_by_frame else None
        existing = []
        plan_shapes = getattr(plan, "droplet_shapes", {}) or {}
        for droplet in advanced_drop.droplets:
            if (droplet.id not in active_ids if active_ids is not None
                    else not getattr(droplet, "active", True)):
                continue
            obstacle = copy.copy(droplet)
            trajectories = getattr(plan, "droplet_trajectories", {}) or {}
            trajectory = trajectories.get(droplet.id, trajectories.get(str(droplet.id)))
            if trajectory and trajectory[-1] is not None:
                # This is a detached validation copy, not a registry correction.
                object.__setattr__(obstacle, "origin_corner", tuple(trajectory[-1]))
            final_shape = plan_shapes.get(droplet.id, plan_shapes.get(str(droplet.id)))
            if final_shape is not None:
                object.__setattr__(obstacle, "shape", {tuple(cell) for cell in final_shape})
            existing.append(obstacle)
        existing.extend(pending or [])
        conflicts = []
        for other in existing:
            for label, corner in (("origin", tuple(origin)), ("target", tuple(target))):
                candidate_positions = get_droplet_positions(candidate, corner)
                other_positions = get_droplet_positions(other, tuple(other.origin_corner))
                overlap = candidate_positions & other_positions
                vital_conflict = check_vital_space_conflict(
                    candidate, corner, other, tuple(other.origin_corner)
                )
                if overlap or vital_conflict:
                    conflicts.append({
                        "other_droplet_id": int(other.id),
                        "position": label,
                        "overlap_cells": [list(cell) for cell in sorted(overlap)[:8]],
                        "vital_space_conflict": bool(vital_conflict),
                    })
                if tuple(origin) == tuple(target):
                    break
        if conflicts:
            raise DropLogicMCPError(
                f"Droplet {droplet_id} has an invalid {conflicts[0]['position']} position: "
                "its footprint overlaps an existing droplet or its vital space. "
                + json.dumps({"conflicts": conflicts}, ensure_ascii=False)
                + " Use plan_reservoir_extraction for a droplet taken from a reservoir; "
                "do not use create_droplet to place a product inside a reservoir. "
                "No droplets were created; the existing registry and plan are unchanged."
            )
        return candidate

    def create_droplet(
        self,
        droplet_id: int,
        origin: Iterable[int],
        target: Optional[Iterable[int]] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        shape: Optional[Iterable[Iterable[int]]] = None,
        priority: int = 0,
        vital_space: int = 1,
        name: Optional[str] = None,
        description: Optional[str] = None,
        parent: Optional[int] = None,
        parent_ids: Optional[Iterable[int]] = None,
    ) -> Dict[str, Any]:
        advanced_drop = self.require_advanced_drop()
        name, description = self._validate_droplet_metadata(name, description)
        origin_tuple = self._pair(origin, "origin")
        target_tuple = self._pair(target if target is not None else origin, "target")
        shape_value = self._shape(shape) if shape is not None else None

        with self._lock:
            self._validate_new_droplet_footprint(
                advanced_drop, droplet_id, origin_tuple, target_tuple, width, height, shape_value,
            )
            self._validate_new_droplet_conflicts(
                advanced_drop, droplet_id, origin_tuple, target_tuple,
                width, height, shape_value, vital_space,
            )
            metadata = {}
            if name is not None:
                metadata["name"] = name
            if description is not None:
                metadata["description"] = description
            droplet = advanced_drop.droplets.create_droplet(
                droplet_id=droplet_id,
                origin=origin_tuple,
                target=target_tuple,
                width=width,
                height=height,
                shape=shape_value,
                priority=priority,
                vital_space=vital_space,
                name=name,
                description=description,
                parent=parent,
                parent_ids=list(parent_ids or []),
            )
            return {
                "ok": True,
                "droplet": self._compact_droplet_record(droplet),
                "droplet_id": int(droplet.id),
                "droplets": self._compact_droplet_result(
                    advanced_drop.droplets.get_droplets_summary()
                ),
                "plan": self._compact_plan_result(advanced_drop.plan),
            }

    def update_droplet_metadata(
        self,
        droplet_id: int,
        name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Set the operator-facing name and description of an existing droplet."""
        if name is None and description is None:
            raise DropLogicMCPError("Provide name and/or description.")
        name, description = self._validate_droplet_metadata(name, description)

        advanced_drop = self.require_advanced_drop()
        with self._lock:
            droplet = advanced_drop.droplets.get_droplet(int(droplet_id))
            if droplet is None:
                raise DropLogicMCPError(f"Droplet {droplet_id} does not exist.")
            if name is not None:
                droplet.name = name
            if description is not None:
                droplet.description = description
            return {
                "ok": True,
                "droplet": self._compact_droplet_record(droplet),
                "droplets": self._compact_droplet_result(
                    advanced_drop.droplets.get_droplets_summary()
                ),
            }

    def update_droplet_shape(
        self,
        droplet_id: int,
        origin: Iterable[int],
        width: Optional[int] = None,
        height: Optional[int] = None,
        shape: Optional[Iterable[Iterable[int]]] = None,
    ) -> Dict[str, Any]:
        """Append a footprint contraction after all earlier frames execute."""
        advanced_drop = self.require_advanced_drop()
        origin_tuple = self._pair(origin, "origin")
        if shape is None:
            try:
                width_value, height_value = int(width), int(height)
            except (TypeError, ValueError) as exc:
                raise DropLogicMCPError("Provide a nonempty shape or positive width and height") from exc
            if width_value < 1 or height_value < 1:
                raise DropLogicMCPError("Provide a nonempty shape or positive width and height")
            shape_value = {(row, col) for row in range(height_value) for col in range(width_value)}
        else:
            shape_value = self._shape(shape)

        with self._lock:
            executor = getattr(advanced_drop, "executor", None)
            plan = getattr(advanced_drop, "plan", None)
            if executor is None or plan is None:
                raise DropLogicMCPError("An executor and plan are required to update a droplet shape")
            with executor.execution_lock:
                executor_status = executor.status()
                if executor_status.get("is_executing"):
                    raise DropLogicMCPError("Cannot update a droplet shape while executing")
                if int(executor_status.get("current_frame") or 0) != len(plan.frames):
                    raise DropLogicMCPError("Execute or trim pending plan frames before updating a droplet shape")
                try:
                    droplet = advanced_drop.droplets.update_droplet_shape(
                        droplet_id, origin_tuple, shape_value
                    )
                except ValueError as exc:
                    raise DropLogicMCPError(str(exc)) from exc
            return {
                "droplet": self._compact_droplet_record(droplet),
                "droplet_id": int(droplet.id),
                "droplets": self._compact_droplet_result(
                    advanced_drop.droplets.get_droplets_summary()
                ),
                "plan": self._compact_plan_result(advanced_drop.plan),
            }

    def add_droplets(self, droplets: List[Dict[str, Any]]) -> Dict[str, Any]:
        advanced_drop = self.require_advanced_drop()
        normalized = []
        errors = []
        if not isinstance(droplets, list):
            raise DropLogicMCPError(
                "add_droplets expects a list of droplet objects. "
                "Each object needs id or droplet_id plus origin=[row, col]; "
                "include target=[row, col] for planned moves."
            )

        existing_ids = {
            int(droplet.id)
            for droplet in advanced_drop.droplets
            if hasattr(droplet, "id")
        }
        seen_ids = set()

        for index, item in enumerate(droplets):
            if not isinstance(item, dict):
                errors.append(
                    {
                        "index": index,
                        "error": "droplet entry must be an object",
                        "received_type": type(item).__name__,
                    }
                )
                continue

            payload = dict(item)
            if "id" not in payload:
                if "droplet_id" in payload:
                    payload["id"] = payload.pop("droplet_id")
                else:
                    errors.append(
                        {
                            "index": index,
                            "error": "missing required field 'id' or 'droplet_id'",
                        }
                    )
                    continue

            try:
                droplet_id = int(payload["id"])
            except Exception:
                errors.append(
                    {
                        "index": index,
                        "error": "id must be an integer",
                        "value": self.to_jsonable(payload.get("id")),
                    }
                )
                continue

            if droplet_id in existing_ids or droplet_id in seen_ids:
                errors.append(
                    {
                        "index": index,
                        "id": droplet_id,
                        "error": "duplicate droplet id",
                    }
                )
                continue

            if "origin" not in payload:
                errors.append(
                    {
                        "index": index,
                        "id": droplet_id,
                        "error": "missing required field 'origin'",
                    }
                )
                continue

            try:
                payload["id"] = droplet_id
                payload["origin"] = self._pair(payload["origin"], f"droplets[{index}].origin")
                target_value = payload["origin"] if payload.get("target") is None else payload["target"]
                payload["target"] = self._pair(
                    target_value,
                    f"droplets[{index}].target",
                )
                if payload.get("shape") is not None:
                    payload["shape"] = self._shape(payload["shape"])
                payload["name"], payload["description"] = self._validate_droplet_metadata(
                    payload.get("name"), payload.get("description")
                )
                normalized.append(payload)
                seen_ids.add(droplet_id)
            except Exception as exc:
                errors.append(
                    {
                        "index": index,
                        "id": droplet_id,
                        "error": str(exc),
                    }
                )

        if errors:
            raise DropLogicMCPError(
                "Invalid add_droplets payload: "
                + json.dumps(errors, ensure_ascii=False)
            )

        with self._lock:
            # Validate the entire batch before appending any creation frames.
            pending = []
            for payload in normalized:
                self._validate_new_droplet_footprint(
                    advanced_drop, payload["id"], payload["origin"], payload["target"],
                    payload.get("width"), payload.get("height"), payload.get("shape"),
                )
                pending.append(self._validate_new_droplet_conflicts(
                    advanced_drop, payload["id"], payload["origin"], payload["target"],
                    payload.get("width"), payload.get("height"), payload.get("shape"),
                    payload.get("vital_space", 1), pending,
                ))
            created = advanced_drop.droplets.add_droplets(normalized)
            if len(created) != len(normalized):
                created_ids = {
                    int(droplet.id)
                    for droplet in created
                    if hasattr(droplet, "id")
                }
                missing_ids = [
                    payload["id"]
                    for payload in normalized
                    if payload["id"] not in created_ids
                ]
                raise DropLogicMCPError(
                    "AdvancedDrop failed to create all requested droplets. "
                    f"requested={len(normalized)}, created={len(created)}, "
                    f"missing_ids={missing_ids}. Use id/droplet_id, origin, "
                    "target, width/height or shape."
                )
            return {
                "ok": True,
                "requested_count": len(normalized),
                "created_count": len(created),
                "created_ids": [droplet.id for droplet in created],
                "droplets": self._compact_droplet_result(
                    advanced_drop.droplets.get_droplets_summary()
                ),
                "plan": self._compact_plan_result(advanced_drop.plan),
            }

    def delete_droplet(
        self,
        droplet_id: int,
        persist_electrodes: bool = False,
    ) -> Dict[str, Any]:
        advanced_drop = self.require_advanced_drop()
        with self._lock:
            deleted = advanced_drop.droplets.delete_droplet(
                droplet_id,
                persist_electrodes=bool(persist_electrodes),
            )
            return {
                "ok": bool(deleted),
                "inactivated": bool(deleted),
                "deleted": bool(deleted),
                "persist_electrodes": bool(persist_electrodes),
                "droplets": self._compact_droplet_result(
                    advanced_drop.droplets.get_droplets_summary()
                ),
                "plan": self._compact_plan_result(advanced_drop.plan),
            }

    def set_droplet_metadata(
        self, droplet_id: int, name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        advanced_drop = self.require_advanced_drop()
        with self._lock:
            droplet = advanced_drop.droplets.set_droplet_metadata(
                droplet_id, name=name, description=description,
            )
            return {"ok": True, "droplet": self._compact_droplet_record(droplet)}

    def clear_droplet_state(
        self,
        reset_executor: bool = True,
    ) -> Dict[str, Any]:
        """Clear all AdvancedDrop droplets/plan and optionally reset the executor cursor."""
        advanced_drop = self.require_advanced_drop()
        with self._lock:
            executor = getattr(advanced_drop, "executor", None)
            executor_status_before = None
            executor_thread_alive_after_stop = False
            if executor is not None:
                try:
                    executor_status_before = self.to_jsonable(executor.status())
                except Exception:
                    executor_status_before = None
                try:
                    executor.stop()
                except Exception:
                    pass
                executor_thread = getattr(executor, "executor_thread", None)
                if executor_thread is not None:
                    try:
                        executor_thread_alive_after_stop = bool(executor_thread.is_alive())
                    except Exception:
                        executor_thread_alive_after_stop = True
                    if executor_thread_alive_after_stop:
                        try:
                            executor.stop_event.set()
                        except Exception:
                            pass

            advanced_drop.clear()

            executor_status_after = None
            if reset_executor and executor is not None:
                with getattr(executor, "execution_lock", self._lock):
                    executor.current_plan = advanced_drop.plan
                    try:
                        executor.state = type(executor.state)()
                    except Exception:
                        pass
                    try:
                        executor.clear_breakpoints()
                    except Exception:
                        executor.breakpoints = set()
                    try:
                        executor.breakpoint_reached.clear()
                    except Exception:
                        pass
                    try:
                        if executor_thread_alive_after_stop:
                            executor.stop_event.set()
                        else:
                            executor.stop_event.clear()
                    except Exception:
                        pass
                    executor.frame_history = []
                    executor.last_frame_index = None
                    executor.last_frame_started_at = None
                    executor.last_frame_finished_at = None
                    executor.last_frame_duration_seconds = None
                    executor.last_frame_error = None
                    executor.last_matrix_queue_wait = None
                    if hasattr(executor, "_clear_last_applied_frame"):
                        executor._clear_last_applied_frame()
                try:
                    executor_status_after = self.to_jsonable(executor.status())
                except Exception:
                    executor_status_after = None

            return {
                "ok": True,
                "cleared": True,
                "reset_executor": bool(reset_executor),
                "executor_status_before": self._compact_executor_status(executor_status_before),
                "executor_status_after": self._compact_executor_status(executor_status_after),
                "droplets": self._compact_droplet_result(
                    advanced_drop.droplets.get_droplets_summary()
                ),
                "plan": self._compact_plan_result(advanced_drop.plan),
            }

    def update_droplet_target(
        self, droplet_id: int, target: Iterable[int]
    ) -> Dict[str, Any]:
        advanced_drop = self.require_advanced_drop()
        target_pair = self._pair(target, "target")
        with self._lock:
            target_validation = self._validate_droplet_target_layout(
                advanced_drop,
                {int(droplet_id): target_pair},
            )
            if not target_validation.get("ok", False):
                return self.to_jsonable(
                    {
                        "ok": False,
                        "updated": False,
                        "droplet_id": int(droplet_id),
                        "target": target_pair,
                        "target_validation": target_validation,
                        "droplets": self._compact_droplet_result(
                            advanced_drop.droplets.get_droplets_summary()
                        ),
                    }
                )
            updated = advanced_drop.droplets.update_droplet_target(
                droplet_id, target_pair
            )
            return {
                "ok": bool(updated),
                "updated": bool(updated),
                "droplet_id": int(droplet_id),
                "target": target_pair,
                "target_validation": self.to_jsonable(target_validation),
                "droplets": self._compact_droplet_result(
                    advanced_drop.droplets.get_droplets_summary()
                ),
            }

    def update_droplet_targets(
        self,
        targets: Any,
        include_summary: bool = False,
    ) -> Dict[str, Any]:
        """Validate and update many droplet targets in one compact MCP response."""
        advanced_drop = self.require_advanced_drop()
        normalized = []
        errors = []

        if isinstance(targets, dict):
            iterator = targets.items()
            for raw_id, raw_target in iterator:
                try:
                    normalized.append(
                        {
                            "droplet_id": int(raw_id),
                            "target": self._pair(raw_target, f"target for droplet {raw_id}"),
                        }
                    )
                except Exception as exc:
                    errors.append(
                        {
                            "droplet_id": self.to_jsonable(raw_id),
                            "error": str(exc),
                        }
                    )
        elif isinstance(targets, list):
            for index, item in enumerate(targets):
                if not isinstance(item, dict):
                    errors.append(
                        {
                            "index": index,
                            "error": "target entry must be an object with id/droplet_id and target",
                        }
                    )
                    continue
                raw_id = item.get("id", item.get("droplet_id"))
                raw_target = item.get("target")
                if raw_id is None:
                    errors.append({"index": index, "error": "missing id or droplet_id"})
                    continue
                if raw_target is None:
                    errors.append({"index": index, "droplet_id": raw_id, "error": "missing target"})
                    continue
                try:
                    normalized.append(
                        {
                            "droplet_id": int(raw_id),
                            "target": self._pair(raw_target, f"target for droplet {raw_id}"),
                        }
                    )
                except Exception as exc:
                    errors.append(
                        {
                            "index": index,
                            "droplet_id": self.to_jsonable(raw_id),
                            "error": str(exc),
                        }
                    )
        else:
            raise DropLogicMCPError(
                "update_droplet_targets expects either a list of "
                "{id|droplet_id, target} objects or a mapping of id -> target."
            )

        with self._lock:
            droplet_ids = {
                int(getattr(droplet, "id"))
                for droplet in list(getattr(advanced_drop, "droplets", []) or [])
                if getattr(droplet, "id", None) is not None
            }
            not_found = [
                item["droplet_id"]
                for item in normalized
                if item["droplet_id"] not in droplet_ids
            ]
            valid_items = [
                item for item in normalized if item["droplet_id"] not in set(not_found)
            ]
            target_updates = {
                item["droplet_id"]: item["target"]
                for item in valid_items
            }
            target_validation = self._validate_droplet_target_layout(
                advanced_drop,
                target_updates,
            )

            updated = []
            if target_validation.get("ok", False):
                for item in valid_items:
                    droplet_id = item["droplet_id"]
                    target = item["target"]
                    ok = advanced_drop.droplets.update_droplet_target(droplet_id, target)
                    if ok:
                        updated.append({"id": droplet_id, "target": target})
                    elif droplet_id not in not_found:
                        not_found.append(droplet_id)

            result = {
                "ok": (
                    not errors
                    and not not_found
                    and bool(target_validation.get("ok", False))
                ),
                "requested_count": len(normalized) + len(errors),
                "valid_count": len(normalized),
                "updated_count": len(updated),
                "updated_ids": [item["id"] for item in updated],
                "not_found_ids": not_found,
                "errors": errors,
                "target_validation": target_validation,
            }
            if not target_validation.get("ok", False):
                result["message"] = (
                    "Targets were not updated because the proposed final layout "
                    "creates new footprint/vital-space conflicts or out-of-bounds droplets."
                )
                if target_validation.get("suggested_targets"):
                    result["message"] += (
                        " Use target_validation.suggested_targets for the closest "
                        "nearby legal replacements."
                    )
            if include_summary:
                summary = advanced_drop.droplets.get_droplets_summary()
                result["droplets"] = self._compact_droplet_result(summary)
                result["plan"] = self._compact_plan_result(advanced_drop.plan)
            return self.to_jsonable(result)

    def _validate_droplet_target_layout(
        self,
        advanced_drop: Any,
        target_updates: Dict[int, Tuple[int, int]],
    ) -> Dict[str, Any]:
        validator = getattr(advanced_drop, "validate_droplet_target_layout", None)
        if callable(validator):
            return self.to_jsonable(validator(target_updates))
        active_droplets = self._active_droplets_for_target_validation(advanced_drop)
        return self.to_jsonable(
            validate_droplet_target_layout(
                active_droplets=active_droplets,
                target_updates=target_updates,
                matrix_shape=self._target_validation_matrix_shape(advanced_drop),
            )
        )

    def _validate_merge_target_layout(
        self,
        advanced_drop: Any,
        arguments: Dict[str, Any],
    ) -> Dict[str, Any]:
        validator = getattr(advanced_drop, "validate_merge_target_layout", None)
        if callable(validator):
            return self.to_jsonable(
                validator(
                    droplet_ids=arguments.get("droplet_ids") or [],
                    target=arguments.get("target"),
                    forced_width=arguments.get("forced_width"),
                    forced_height=arguments.get("forced_height"),
                )
            )
        active_droplets = self._active_droplets_for_target_validation(advanced_drop)
        active_ids = [int(getattr(droplet, "id")) for droplet in active_droplets]
        return self.to_jsonable(
            validate_merge_target_layout(
                droplets=list(getattr(advanced_drop, "droplets", []) or []),
                droplet_ids=arguments.get("droplet_ids") or [],
                target=arguments.get("target"),
                active_droplet_ids=active_ids,
                matrix_shape=self._target_validation_matrix_shape(advanced_drop),
                forced_width=arguments.get("forced_width"),
                forced_height=arguments.get("forced_height"),
            )
        )

    def _active_droplets_for_target_validation(self, advanced_drop: Any) -> List[Any]:
        droplets = list(getattr(advanced_drop, "droplets", []) or [])
        plan = getattr(advanced_drop, "plan", None)
        active_ids = None
        active_by_frame = getattr(plan, "active_droplets_per_frame", None)
        if active_by_frame:
            try:
                active_ids = {
                    int(droplet_id)
                    for droplet_id in (active_by_frame[-1] or [])
                }
            except Exception:
                active_ids = None
        if not active_ids:
            return [
                droplet for droplet in droplets if getattr(droplet, "id", None) is not None
            ]
        return [
            droplet
            for droplet in droplets
            if getattr(droplet, "id", None) is not None
            and int(getattr(droplet, "id")) in active_ids
        ]

    def _target_validation_matrix_shape(self, advanced_drop: Any) -> Optional[List[int]]:
        plan = getattr(advanced_drop, "plan", None)
        frames = getattr(plan, "frames", None)
        if frames:
            try:
                shape = frames[-1].shape
                if len(shape) >= 2:
                    return [int(shape[0]), int(shape[1])]
            except Exception:
                pass
        try:
            system = self.require_system()
        except Exception:
            system = None
        state = getattr(system, "state", {}) if system is not None else {}
        matrix_state = state.get("electrode_matrix") if isinstance(state, dict) else None
        if isinstance(matrix_state, dict):
            rows = matrix_state.get("rows")
            cols = matrix_state.get("columns") or matrix_state.get("cols")
            try:
                if rows is not None and cols is not None:
                    return [int(rows), int(cols)]
            except Exception:
                pass
            matrix = matrix_state.get("matrix")
            try:
                array = np.asarray(matrix)
                if array.ndim >= 2:
                    return [int(array.shape[0]), int(array.shape[1])]
            except Exception:
                pass
        return None

    def update_droplet_position(
        self, droplet_id: int, position: Iterable[int]
    ) -> Dict[str, Any]:
        advanced_drop = self.require_advanced_drop()
        position_pair = self._pair(position, "position")
        with self._lock:
            if hasattr(advanced_drop, "correct_droplet_position"):
                advanced_drop.correct_droplet_position(int(droplet_id), position_pair)
                droplet = advanced_drop.droplets.get_droplet(int(droplet_id))
                updated = droplet is not None and tuple(getattr(droplet, "origin_corner", ())) == tuple(position_pair)
            else:
                updated = advanced_drop.droplets.update_droplet_position(
                    droplet_id, position_pair
                )
            return {
                "ok": bool(updated),
                "updated": bool(updated),
                "position": self.to_jsonable(position_pair),
                "droplets": self._compact_droplet_result(
                    advanced_drop.droplets.get_droplets_summary()
                ),
                "plan": self._compact_plan_result(advanced_drop.plan),
            }

    def trim_plan_tail(self, keep_frames: int) -> Dict[str, Any]:
        """Delete planned frames after keep_frames without crossing executed frames."""
        advanced_drop = self.require_advanced_drop()

        with self._lock:
            try:
                result = advanced_drop.trim_plan_tail(int(keep_frames))
            except (ValueError, RuntimeError) as exc:
                raise DropLogicMCPError(str(exc)) from exc
            plan = result.get("plan", getattr(advanced_drop, "plan", None))
            executor_status = self.to_jsonable(result.get("executor_status") or {})

            return {
                "ok": True,
                "trimmed": bool(result.get("trimmed")),
                "keep_frames": int(result.get("keep_frames") or 0),
                "removed_frames": int(result.get("removed_frames") or 0),
                "protected_frames": int(result.get("protected_frames") or 0),
                "plan": self._compact_plan_result(plan),
                "executor": self._compact_executor_status(executor_status),
            }

    def recover_transport_checkpoint(self) -> Dict[str, Any]:
        """Stage batch recovery through the reusable AdvancedDrop transport API."""
        advanced = self.require_advanced_drop()
        with self._lock:
            try:
                result = advanced.recover_transport_checkpoint()
            except (ValueError, RuntimeError) as exc:
                raise DropLogicMCPError(str(exc)) from exc
            return self.to_jsonable(result)

    def droplets_summary(
        self,
        droplet_ids: Optional[List[int]] = None,
        active_only: bool = False,
        detail: str = "auto",
    ) -> Dict[str, Any]:
        """Return compact IDs by default, or selected detailed registry records."""
        if detail not in {"auto", "full", "ids"}:
            raise DropLogicMCPError("detail must be 'auto', 'full', or 'ids'")
        requested_ids = None
        if droplet_ids is not None:
            if not isinstance(droplet_ids, list) or any(
                isinstance(value, bool) or not isinstance(value, int) for value in droplet_ids
            ):
                raise DropLogicMCPError("droplet_ids must be a list of integer IDs")
            requested_ids = set(droplet_ids)
        advanced_drop = self.require_advanced_drop()
        with self._lock:
            summary = dict(self.to_jsonable(advanced_drop.droplets.get_droplets_summary()))
        resolved_detail = ("full" if requested_ids is not None else "ids") if detail == "auto" else detail
        entries = summary.get("droplets") or []
        selected = [
            entry for entry in entries
            if (requested_ids is None or entry.get("id") in requested_ids)
            and (not active_only or entry.get("active"))
        ]
        if resolved_detail == "ids":
            summary.pop("droplets", None)
            summary["droplet_ids"] = [entry["id"] for entry in selected]
            summary["active_droplet_ids"] = [entry["id"] for entry in selected if entry.get("active")]
        else:
            detailed = []
            get_info = getattr(advanced_drop.droplets, "get_droplet_info", None)
            for entry in selected:
                record = dict(entry)
                if callable(get_info):
                    info = get_info(entry.get("id"))
                    if isinstance(info, dict):
                        if "shape" in info:
                            shape = self.to_jsonable(info["shape"])
                            if isinstance(shape, list):
                                try:
                                    shape = sorted(shape, key=lambda cell: tuple(cell))
                                except (TypeError, ValueError):
                                    pass
                            record["shape"] = shape
                        if "current_position" in info:
                            record["top_left_corner"] = self.to_jsonable(info["current_position"])
                if record.get("current_position") is not None:
                    record.setdefault("top_left_corner", record["current_position"])
                detailed.append(record)
            summary["droplets"] = detailed
        summary["returned_count"] = len(selected)
        if requested_ids is not None:
            summary["requested_droplet_ids"] = sorted(requested_ids)
            summary["missing_droplet_ids"] = sorted(
                requested_ids - {entry.get("id") for entry in entries}
            )
        summary["agent_hint"] = (
            "To inspect particular droplets in detail, call "
            "droplets_summary(droplet_ids=[...]); detailed records include "
            "top_left_corner and relative shape."
        )
        return summary

    def droplet_info(self, droplet_id: int) -> Dict[str, Any]:
        """Read one active or historical droplet by its ID."""
        if isinstance(droplet_id, bool) or not isinstance(droplet_id, int):
            raise DropLogicMCPError("droplet_id must be an integer")
        summary = self.droplets_summary(droplet_ids=[droplet_id], detail="full")
        entries = summary.get("droplets") or []
        if not entries:
            raise DropLogicMCPError(f"Droplet {droplet_id} not found")
        return entries[0]

    def _plan_advanced_drop_primitive(
        self,
        primitive: str,
        arguments: Optional[Dict[str, Any]] = None,
        background: bool = False,
    ) -> Dict[str, Any]:
        """Plan one named AdvancedDrop primitive without executing hardware."""
        arguments = dict(arguments or {})
        arguments.pop("background", None)
        if background:
            result = self.start_advanced_drop_call(primitive, arguments)
            result["primitive"] = primitive
            result["background"] = True
            return result

        result = self.advanced_drop_call(primitive, arguments)
        result["primitive"] = primitive
        result["background"] = False
        return result

    def plan_activation_frame(
        self,
        event_type: str = "activation",
        event_data: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Append one activation frame for current droplets; does not execute hardware.

        ``event_data`` labels the event only.  In particular, a
        ``droplet_ids`` field cannot change which droplets are active.
        """
        normalized_event_data = dict(event_data or {})
        if "droplet_ids" in normalized_event_data:
            raw_requested_ids = normalized_event_data.get("droplet_ids")
            if not isinstance(raw_requested_ids, (list, tuple, set)):
                self._raise_invalid_activation_frame_request(
                    event_type,
                    normalized_event_data,
                    requested_ids=[],
                    invalid_values=[raw_requested_ids],
                )

            requested_ids = []
            invalid_values = []
            for value in raw_requested_ids:
                try:
                    requested_ids.append(int(value))
                except (TypeError, ValueError):
                    invalid_values.append(self.to_jsonable(value))
            self._raise_invalid_activation_frame_request(
                event_type,
                normalized_event_data,
                requested_ids=requested_ids,
                invalid_values=invalid_values,
                only_if_invalid_or_inactive=True,
            )

        return self._plan_advanced_drop_primitive(
            "push_frame",
            {
                "event_type": event_type,
                "event_data": normalized_event_data,
            },
            background=False,
        )

    def _raise_invalid_activation_frame_request(
        self,
        event_type: str,
        event_data: Dict[str, Any],
        requested_ids: List[int],
        invalid_values: List[Any],
        only_if_invalid_or_inactive: bool = False,
    ) -> None:
        """Reject metadata that would misleadingly imply droplet reactivation."""
        advanced_drop = self.require_advanced_drop()
        plan = getattr(advanced_drop, "plan", None)
        active_frames = getattr(plan, "active_droplets_per_frame", None) or []
        current_active_ids = []
        if active_frames:
            for value in active_frames[-1] or []:
                try:
                    current_active_ids.append(int(value))
                except (TypeError, ValueError):
                    continue
        elif not getattr(plan, "frames", None):
            # Match AdvancedDrop.push_frame's first-frame semantics: before a
            # plan has any frames, every registered droplet is considered
            # active and will be painted into the initial activation frame.
            for droplet in getattr(advanced_drop, "droplets", None) or []:
                try:
                    current_active_ids.append(int(droplet.id))
                except (AttributeError, TypeError, ValueError):
                    continue

        active_set = set(current_active_ids)
        inactive_requested_ids = sorted(
            {droplet_id for droplet_id in requested_ids if droplet_id not in active_set}
        )
        if only_if_invalid_or_inactive and not invalid_values and not inactive_requested_ids:
            return

        arguments = {
            "event_type": event_type,
            "event_data": self.to_jsonable(event_data),
        }
        payload = {
            "ok": False,
            "method": "plan_activation_frame",
            "arguments": arguments,
            "reason": "activation_frame_cannot_reactivate_inactive_droplets",
            "requested_droplet_ids": requested_ids,
            "currently_active_droplet_ids": sorted(set(current_active_ids)),
            "inactive_requested_droplet_ids": inactive_requested_ids,
            "invalid_droplet_id_values": invalid_values,
            "frame_appended": False,
            "error": {
                "type": "InvalidActivationFrameRequest",
                "message": (
                    "event_data is metadata only; event_data.droplet_ids does not "
                    "select or reactivate droplets. No frame was appended."
                ),
                "cause": (
                    "The request names invalid or currently inactive droplets and "
                    "would otherwise return a misleading successful no-op."
                ),
            },
            "retry": {
                "allowed": False,
                "tool": "plan_activation_frame",
                "arguments": None,
                "instruction": (
                    "Do not retry plan_activation_frame with the same droplet_ids. "
                    "If a prior planning primitive incorrectly removed active ids, "
                    "correct that primitive and replan. If the faulty segment was "
                    "already executed, inspect the physical/current state and use an "
                    "explicit operator-confirmed reconstruction workflow; this tool "
                    "has no droplet-reactivation semantics."
                ),
            },
        }
        raise DropLogicMCPError(
            "plan_activation_frame rejected: "
            f"arguments={json.dumps(arguments, ensure_ascii=False, sort_keys=True)}; "
            f"requested_droplet_ids={requested_ids}; "
            f"currently_active_droplet_ids={sorted(set(current_active_ids))}; "
            f"inactive_requested_droplet_ids={inactive_requested_ids}; "
            f"invalid_droplet_id_values={invalid_values}. "
            "event_data is metadata only and cannot reactivate droplets; no frame "
            "was appended. Do not retry unchanged. Correct the upstream primitive "
            "or explicitly reconstruct state after physical inspection.",
            payload=payload,
        )

    def plan_move(
        self,
        mode: str = "sipp",
        remove_duplicate_frames: bool = False,
        planning_timeout: Optional[float] = None,
        background: bool = False,
        allow_long_sync: bool = False,
        force_long_move: bool = False,
        options: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Plan movement for current targets; real hardware rejects oversized active batches."""
        planner_options, ignored_options = self._sanitize_plan_move_options(
            options=options,
            extra=kwargs,
        )
        arguments = {
            "mode": mode,
            "remove_duplicate_frames": bool(remove_duplicate_frames),
            "allow_long_sync": bool(allow_long_sync),
            "force_long_move": bool(force_long_move),
            **planner_options,
        }
        if planning_timeout is not None:
            arguments["planning_timeout"] = planning_timeout
        self._guard_hardware_plan_move_batch(background=background)
        result = self._plan_advanced_drop_primitive(
            "move",
            arguments,
            background=background,
        )
        if ignored_options:
            note = (
                "Ignored plan_move options that are metadata or not documented "
                "AdvancedDrop.move planner options."
            )
            result["ignored_options"] = ignored_options
            result["option_note"] = note
            job_id = result.get("job_id")
            if background and job_id:
                self._update_advanced_drop_job_status(
                    str(job_id),
                    ignored_options=ignored_options,
                    option_note=note,
                )
        return result

    def _long_narrow_move_diagnostics(
        self, plan: Any, advanced_drop: Any, start_frame: int = 0
    ) -> List[Dict[str, Any]]:
        """Return unsafe long routes for droplets with a one-cell-wide footprint."""
        trajectories = getattr(plan, "droplet_trajectories", {}) or {}
        droplets_by_id = {}
        for droplet in list(getattr(advanced_drop, "droplets", []) or []):
            try:
                droplets_by_id[int(droplet.id)] = droplet
            except (AttributeError, TypeError, ValueError):
                continue
        diagnostics = []
        for raw_id, raw_trajectory in trajectories.items():
            try:
                droplet_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            points = list(raw_trajectory or [])[max(0, int(start_frame)):]
            if len(points) < 2:
                continue
            distance = 0
            previous = None
            for point in points:
                try:
                    current = (int(point[0]), int(point[1]))
                except (TypeError, ValueError, IndexError):
                    previous = None
                    continue
                if previous is not None:
                    distance += abs(current[0] - previous[0]) + abs(current[1] - previous[1])
                previous = current
            if distance < self.LONG_NARROW_MOVE_DISTANCE:
                continue
            droplet = droplets_by_id.get(droplet_id)
            cells = list(getattr(droplet, "shape", None) or []) if droplet is not None else []
            if not cells:
                continue
            try:
                rows = [int(cell[0]) for cell in cells]
                cols = [int(cell[1]) for cell in cells]
            except (TypeError, ValueError, IndexError):
                continue
            height = max(rows) - min(rows) + 1
            width = max(cols) - min(cols) + 1
            if height != 1 and width != 1:
                continue
            diagnostics.append({
                "droplet_id": droplet_id,
                "distance": distance,
                "shape_dimensions": [height, width],
                "electrode_count": len(cells),
                "start": self.to_jsonable(points[0]),
                "end": self.to_jsonable(points[-1]),
            })
        return sorted(diagnostics, key=lambda item: item["droplet_id"])

    def _sanitize_plan_move_options(
        self,
        options: Optional[Dict[str, Any]] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Keep only documented planner options and report ignored metadata."""
        planner_options: Dict[str, Any] = {}
        ignored_options: Dict[str, Any] = {}
        for source_name, source in (("options", options), ("kwargs", extra)):
            if source is None:
                continue
            if not isinstance(source, dict):
                ignored_options[source_name] = self.to_jsonable(source)
                continue
            for raw_key, value in source.items():
                key = str(raw_key)
                if key in self.PLAN_MOVE_OPTION_KEYS:
                    planner_options[key] = value
                else:
                    ignored_options[key] = self.to_jsonable(value)
        return planner_options, ignored_options

    def plan_reservoir_extraction(
        self,
        reservoir_droplet_id: int,
        split_mode: str = "1to2",
        steps: Optional[Iterable[int]] = None,
        split_size: Optional[Any] = None,
        new_droplet_id: Optional[int] = None,
        halo_size: int = 2,
        separation_steps: int = 3,
        linear_drops_number: Optional[int] = None,
        linear_offset: Optional[int] = None,
        linear_space_per_col: Optional[int] = None,
        linear_space_per_row: Optional[int] = None,
        linear_drop_shape: Optional[Any] = None,
        linear_direction: Optional[Iterable[int]] = None,
        linear_vital_space: Optional[int] = None,
        linear_post_separation_steps: Optional[int] = 3,
        remove_duplicate_frames: bool = False,
        background: bool = False,
        split_anchor: str = "edge_center",
        split_offset: Optional[Iterable[int]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Plan extraction from a reservoir; does not execute hardware."""
        arguments = {
            "reservoir_droplet_id": int(reservoir_droplet_id),
            "split_mode": split_mode,
            "steps": steps,
            "split_size": split_size,
            "split_anchor": split_anchor,
            "split_offset": [0, 0] if split_offset is None else split_offset,
            "new_droplet_id": new_droplet_id,
            "halo_size": int(halo_size),
            "separation_steps": int(separation_steps),
            "linear_drops_number": linear_drops_number,
            "linear_offset": linear_offset,
            "linear_space_per_col": linear_space_per_col,
            "linear_space_per_row": linear_space_per_row,
            "linear_drop_shape": linear_drop_shape,
            "linear_direction": linear_direction,
            "linear_vital_space": linear_vital_space,
            "linear_post_separation_steps": (
                3
                if linear_post_separation_steps is None
                else int(linear_post_separation_steps)
            ),
            "remove_duplicate_frames": bool(remove_duplicate_frames),
            **kwargs,
        }
        # Keep extracted products compact and routable.  A long one-dimensional
        # strip is unstable during separation and hard to route safely; reject it
        # before the planner mutates the logical plan.
        if split_size is not None:
            normalized_size = self._size_or_shape(split_size, "split_size")
            if isinstance(normalized_size, tuple):
                height, width = (abs(int(normalized_size[0])), abs(int(normalized_size[1])))
            else:
                coordinates = list(normalized_size)
                if not coordinates:
                    raise DropLogicMCPError("split_size must describe a non-empty compact footprint.")
                rows = [int(item[0]) for item in coordinates]
                cols = [int(item[1]) for item in coordinates]
                height = max(rows) - min(rows) + 1
                width = max(cols) - min(cols) + 1
            if min(height, width) <= 0 or max(height, width) > 2 * min(height, width):
                raise DropLogicMCPError(
                    "split_size must use a compact footprint with aspect ratio at most 2:1; "
                    "avoid long one-dimensional strips such as 1x5 or 1x7."
                )
        return self._plan_advanced_drop_primitive(
            "reservoir_extraction",
            arguments,
            background=background,
        )

    def plan_isometric_split(
        self,
        droplet_id: int,
        steps: Iterable[Iterable[int]],
        simultaneous: bool = True,
        new_droplet_id: Optional[int] = None,
        event_id: Optional[str] = None,
        remove_duplicate_frames: bool = False,
        force_isometric_shape: bool = False,
        background: bool = False,
    ) -> Dict[str, Any]:
        """Plan an isometric split; does not execute hardware."""
        return self._plan_advanced_drop_primitive(
            "isometric_split",
            {
                "droplet_id": int(droplet_id),
                "steps": steps,
                "simultaneous": bool(simultaneous),
                "new_droplet_id": new_droplet_id,
                "event_id": event_id,
                "remove_duplicate_frames": bool(remove_duplicate_frames),
                "force_isometric_shape": bool(force_isometric_shape),
            },
            background=background,
        )

    def plan_mix(
        self,
        droplet_id: int,
        mode: str = "split_recombine",
        split_area: Optional[Iterable[Iterable[int]]] = None,
        mixing_area_size: Optional[int] = None,
        cycles: int = 5,
        event_id: Optional[str] = None,
        remove_duplicate_frames: bool = False,
        background: bool = False,
    ) -> Dict[str, Any]:
        """Plan droplet mixing; does not execute hardware."""
        return self._plan_advanced_drop_primitive(
            "mix",
            {
                "droplet_id": int(droplet_id),
                "mode": mode,
                "split_area": split_area,
                "mixing_area_size": mixing_area_size,
                "cycles": int(cycles),
                "event_id": event_id,
                "remove_duplicate_frames": bool(remove_duplicate_frames),
            },
            background=background,
        )

    def plan_merge(
        self,
        droplet_ids: Any,
        target: Any,
        forced_width: Optional[int] = None,
        forced_height: Optional[int] = None,
        hold_final_position: bool = False,
        event_id: Optional[str] = None,
        remove_duplicate_frames: bool = False,
        background: bool = False,
    ) -> Dict[str, Any]:
        """Validate and plan merging droplets into one target; does not execute hardware."""
        arguments = {
            "droplet_ids": droplet_ids,
            "target": target,
            "forced_width": forced_width,
            "forced_height": forced_height,
            "hold_final_position": bool(hold_final_position),
            "event_id": event_id,
            "remove_duplicate_frames": bool(remove_duplicate_frames),
        }
        return self._plan_advanced_drop_primitive(
            "merge",
            arguments,
            background=background,
        )

    def list_advanced_drop_methods(self) -> Dict[str, Any]:
        """List public AdvancedDrop methods exposed through advanced_drop_call."""
        advanced_drop = self.require_advanced_drop()
        methods = {}
        for name in sorted(self.ADVANCED_DROP_METHODS):
            func = getattr(advanced_drop, name, None)
            if func is None:
                continue
            methods[name] = {
                "signature": str(inspect.signature(func)),
                "doc": inspect.getdoc(func) or "",
            }
        return methods

    def advanced_drop_call(
        self, method: str, arguments: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Call a whitelisted AdvancedDrop public method with JSON arguments."""
        method, arguments = self._prepare_advanced_drop_call(method, arguments)
        self._guard_sync_advanced_drop_call(method, arguments)
        return self._execute_advanced_drop_call(method, arguments)

    def start_advanced_drop_call(
        self, method: str, arguments: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Start a whitelisted AdvancedDrop call in a background worker."""
        method, arguments = self._prepare_advanced_drop_call(method, arguments)

        with self._advanced_drop_job_lock:
            if (
                self._advanced_drop_job_thread is not None
                and self._advanced_drop_job_thread.is_alive()
            ):
                status = self.advanced_drop_job_status()
                raise DropLogicMCPError(
                    "An AdvancedDrop background job is already running. "
                    f"Current job id: {status.get('job_id')}. "
                    "Poll advanced_drop_job_status() or request "
                    "cancel_advanced_drop_job()."
                )

            job_id = uuid.uuid4().hex[:12]
            self._advanced_drop_job_cancel_event.clear()
            self._advanced_drop_job_status = {
                "job_id": job_id,
                "method": method,
                "arguments": self.to_jsonable(arguments),
                "running": True,
                "completed": False,
                "cancel_requested": False,
                "ok": None,
                "started_at": time.time(),
                "finished_at": None,
                "result": None,
                "error": None,
                "plan": None,
                "droplets": None,
            }
            self._advanced_drop_job_thread = threading.Thread(
                target=self._run_advanced_drop_job,
                args=(job_id, method, arguments),
                name=f"DropLogicAdvancedDropJob-{job_id}",
                daemon=True,
            )
            self._advanced_drop_job_thread.start()
            return self.advanced_drop_job_status()

    def advanced_drop_job_status(self) -> Dict[str, Any]:
        """Return compact status and recommended wait timing for a background job."""
        with self._advanced_drop_job_lock:
            status = dict(self._advanced_drop_job_status or {})
            if not status:
                return {
                    "running": False,
                    "completed": False,
                    "thread_alive": False,
                    "message": "No AdvancedDrop background job has been started.",
                }
            thread = self._advanced_drop_job_thread
            status["thread_alive"] = bool(thread is not None and thread.is_alive())
        return self.to_jsonable(self._compact_advanced_drop_job_status(status))

    def _compact_advanced_drop_job_status(
        self,
        status: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(status, dict):
            return status
        method = status.get("method")
        result = status.get("result")
        result_plan = result.get("plan") if isinstance(result, dict) else None
        result_droplets = result.get("droplets") if isinstance(result, dict) else None
        compact: Dict[str, Any] = {
            "job_id": status.get("job_id"),
            "method": method,
            "running": status.get("running"),
            "completed": status.get("completed"),
            "cancel_requested": status.get("cancel_requested"),
            "ok": status.get("ok"),
            "thread_alive": status.get("thread_alive"),
            "started_at": status.get("started_at"),
            "finished_at": status.get("finished_at"),
            "error": status.get("error"),
            "arguments": self._compact_advanced_drop_arguments(
                method,
                status.get("arguments"),
            ),
            "plan": self._compact_plan_status(status.get("plan") or result_plan),
            "droplets": self._compact_droplets_status(
                status.get("droplets") or result_droplets
            ),
        }
        if status.get("ignored_options"):
            compact["ignored_options"] = status.get("ignored_options")
        if status.get("option_note"):
            compact["option_note"] = status.get("option_note")
        if status.get("notes"):
            compact["notes"] = status.get("notes")
        if status.get("next_step"):
            compact["next_step"] = status.get("next_step")
        elif isinstance(result, dict) and result.get("next_step"):
            compact["next_step"] = result.get("next_step")
        if compact.get("running"):
            recommended_wait_seconds = self._planning_job_recommended_wait_seconds(status)
            compact["recommended_wait_seconds"] = recommended_wait_seconds
            compact["next_check_after_seconds"] = recommended_wait_seconds
            compact["recommended_status_call"] = {
                "tool": "planning_job_status",
                "arguments": {},
            }
            compact["next"] = (
                "Planning is still running; wait recommended_wait_seconds before "
                "calling planning_job_status again instead of immediate polling."
            )
        if isinstance(result, dict):
            compact["result"] = self._compact_advanced_drop_job_result(result)
        elif result is not None:
            compact["result"] = self._summarize_state_value(result)
        return compact

    def _planning_job_recommended_wait_seconds(self, status: Dict[str, Any]) -> float:
        arguments = status.get("arguments")
        planning_timeout = None
        if isinstance(arguments, dict):
            try:
                planning_timeout = float(arguments.get("planning_timeout"))
            except (TypeError, ValueError):
                planning_timeout = None
        try:
            started_at = float(status.get("started_at"))
        except (TypeError, ValueError):
            started_at = time.time()
        elapsed = max(0.0, time.time() - started_at)
        remaining = None
        if planning_timeout is not None and planning_timeout > 0:
            remaining = max(0.0, planning_timeout - elapsed)
        candidates = [self.PLANNING_JOB_STATUS_MAX_WAIT_SECONDS]
        if remaining is not None:
            candidates.append(max(self.PLANNING_JOB_STATUS_MIN_WAIT_SECONDS, min(remaining, remaining / 3.0)))
        seconds = min(candidates)
        return round(
            max(
                self.PLANNING_JOB_STATUS_MIN_WAIT_SECONDS,
                min(seconds, self.PLANNING_JOB_STATUS_MAX_WAIT_SECONDS),
            ),
            3,
        )

    def _compact_advanced_drop_arguments(
        self,
        method: Any,
        arguments: Any,
    ) -> Any:
        if not isinstance(arguments, dict):
            return self._summarize_state_value(arguments)
        compact: Dict[str, Any] = {}
        preferred_keys = (
            "mode",
            "remove_duplicate_frames",
            "planning_timeout",
            "allow_long_sync",
            "merge_on_failure",
            "max_frames",
            "max_threads",
            "max_iterations",
            "retry_attempts",
            "reserve_final_positions",
            "reservation_horizon",
            "max_path_frames",
            "add_events",
        )
        for key in preferred_keys:
            if key in arguments:
                compact[key] = self._summarize_state_value(arguments.get(key))
        for key, value in arguments.items():
            key = str(key)
            if key in compact:
                continue
            compact[key] = self._summarize_state_value(value)
        return compact

    def _compact_advanced_drop_job_result(self, result: Dict[str, Any]) -> Dict[str, Any]:
        compact: Dict[str, Any] = {}
        for key in (
            "method",
            "ok",
            "result_compact",
            "next_step",
            "move_validation",
            "primitive_validation",
            "rolled_back_failed_plan",
            "failed_plan",
            "long_move_warning",
            "transport_warnings",
        ):
            if key in result:
                compact[key] = self._summarize_state_value(result.get(key))
        visualizer_recovery = result.get("visualizer_recovery")
        if visualizer_recovery != {"needed": False}:
            compact["visualizer_recovery"] = self._summarize_state_value(
                visualizer_recovery
            )
        if "result" in result:
            compact["result"] = self._compact_advanced_drop_job_result_value(
                result.get("result")
            )
        if "plan" in result:
            compact["plan_ref"] = "top_level_plan"
        if "droplets" in result:
            compact["droplets_ref"] = "top_level_droplets"
        return compact

    def _compact_advanced_drop_job_result_value(self, value: Any) -> Any:
        if isinstance(value, list):
            return [
                self._compact_advanced_drop_job_result_value(item)
                for item in value[:10]
            ]
        if not isinstance(value, dict):
            return self._summarize_state_value(value)
        compact: Dict[str, Any] = {}
        for key, item in value.items():
            key = str(key)
            if key == "plan":
                compact["plan_ref"] = "top_level_plan"
                continue
            if key == "note":
                continue
            if key in {"frames", "droplet_trajectories", "active_droplets_per_frame"}:
                compact[key] = self._summarize_state_value(item)
                continue
            compact[key] = self._summarize_state_value(item)
        return compact

    def cancel_advanced_drop_job(self) -> Dict[str, Any]:
        """Request cancellation of the active AdvancedDrop background job."""
        with self._advanced_drop_job_lock:
            if self._advanced_drop_job_status is None:
                return {
                    "ok": True,
                    "cancel_requested": False,
                    "message": "No AdvancedDrop background job is active.",
                }
            self._advanced_drop_job_cancel_event.set()
            self._advanced_drop_job_status["cancel_requested"] = True
            self._advanced_drop_job_status["notes"] = (
                "Cancellation is cooperative; CPU-bound planning may only stop "
                "after the current AdvancedDrop method returns."
            )
            return self.advanced_drop_job_status()

    def _prepare_advanced_drop_call(
        self, method: str, arguments: Optional[Dict[str, Any]] = None
    ):
        if method not in self.ADVANCED_DROP_METHODS:
            raise DropLogicMCPError(
                f"AdvancedDrop method '{method}' is not exposed through MCP. "
                f"Allowed methods: {sorted(self.ADVANCED_DROP_METHODS)}"
            )

        advanced_drop = self.require_advanced_drop()
        func = getattr(advanced_drop, method, None)
        if func is None:
            raise DropLogicMCPError(f"AdvancedDrop has no method '{method}'.")

        arguments = self._normalize_advanced_drop_arguments(method, arguments or {})
        return method, arguments

    def _execute_advanced_drop_call(
        self,
        method: str,
        arguments: Dict[str, Any],
        compact_result: bool = True,
        allow_full_result_override: bool = True,
    ) -> Dict[str, Any]:
        advanced_drop = self.require_advanced_drop()
        func = getattr(advanced_drop, method, None)
        if func is None:
            raise DropLogicMCPError(f"AdvancedDrop has no method '{method}'.")
        with self._lock:
            matrix_was_running = self._visualizer_running_safely("matrix")
            rollback_on_invalid_plan = method in self.PLAN_PRIMITIVE_METHODS
            plan_snapshot = None
            droplets_snapshot = None
            if rollback_on_invalid_plan:
                plan_snapshot = copy.deepcopy(getattr(advanced_drop, "plan", None))
                droplets_snapshot = [
                    copy.deepcopy(droplet)
                    for droplet in list(getattr(advanced_drop, "droplets", []) or [])
                ]
            call_arguments = dict(arguments)
            call_arguments.pop("allow_long_sync", None)
            force_long_move = bool(call_arguments.pop("force_long_move", False))
            return_full_result = bool(call_arguments.pop("return_full_result", False))
            if return_full_result and allow_full_result_override:
                compact_result = False
            if method == "merge":
                merge_target_validation = self._validate_merge_target_layout(
                    advanced_drop,
                    call_arguments,
                )
                if not merge_target_validation.get("ok", True):
                    primitive_validation = {
                        "ok": False,
                        "reason": "merge_target_layout_invalid",
                        "message": (
                            "AdvancedDrop merge target layout is unsafe; stage "
                            "blockers away or choose another merge target before "
                            "planning this merge."
                        ),
                        "merge_target_validation": merge_target_validation,
                    }
                    recommendation = merge_failure_recommendation(
                        merge_target_validation
                    )
                    if recommendation:
                        primitive_validation["recommended_action"] = recommendation
                    return {
                        "method": method,
                        "result": None,
                        "result_compact": bool(compact_result),
                        "visualizer_recovery": self._recover_visualizer_if_needed(
                            "matrix",
                            was_running=matrix_was_running,
                        ),
                        "droplets": self._compact_droplet_result(
                            advanced_drop.droplets.get_droplets_summary()
                        ),
                        "plan": self._compact_plan_result(
                            getattr(advanced_drop, "plan", None)
                        ),
                        "ok": False,
                        "primitive_validation": primitive_validation,
                    }
            try:
                result = func(**call_arguments)
                if method == "move":
                    planned = result if self._looks_like_droplet_plan(result) else getattr(advanced_drop, "plan", None)
                    narrow_moves = self._long_narrow_move_diagnostics(
                        planned,
                        advanced_drop,
                        start_frame=max(0, len(getattr(plan_snapshot, "frames", []) or []) - 1),
                    )
                    if narrow_moves and not force_long_move:
                        message = (
                            "plan_move rejected a long route for one-electrode-wide droplet(s). "
                            "Execute short cardinal segments with transport_checkpoint_schedule, "
                            "verify each segment, and continue only after confirmation. Use "
                            "force_long_move=true only as a last resort when the operator explicitly accepts this risk. "
                            f"affected={json.dumps(narrow_moves, ensure_ascii=False, sort_keys=True)}"
                        )
                        payload = {
                            "ok": False,
                            "method": "plan_move",
                            "arguments": self.to_jsonable(arguments),
                            "reason": "long_narrow_move_requires_checkpoints",
                            "error": {
                                "type": "UnsafeLongNarrowMove",
                                "message": message,
                                "cause": "A droplet with one dimension of one electrode was planned for a long transport.",
                            },
                            "affected_droplets": self.to_jsonable(narrow_moves),
                            "retry": {
                                "allowed": True,
                                "tool": "plan_move",
                                "instruction": "Replan nearer cardinal destinations; execute and visually verify checkpointed segments before continuing.",
                            },
                        }
                        if rollback_on_invalid_plan:
                            self._restore_advanced_drop_planning_snapshot(advanced_drop, plan_snapshot, droplets_snapshot)
                        raise DropLogicMCPError(message, payload=payload)
            except Exception as exc:
                if rollback_on_invalid_plan:
                    self._restore_advanced_drop_planning_snapshot(
                        advanced_drop,
                        plan_snapshot,
                        droplets_snapshot,
                    )
                payload = getattr(exc, "payload", None)
                if not isinstance(payload, dict):
                    payload = self._advanced_drop_failure_payload(method, arguments, exc)
                raise DropLogicMCPError(
                    self._format_advanced_drop_failure(payload),
                    payload=payload,
                ) from exc
            visualizer_recovery = self._recover_visualizer_if_needed(
                "matrix",
                was_running=matrix_was_running,
            )
            result_plan = result if self._looks_like_droplet_plan(result) else advanced_drop.plan
            plan_summary = self.plan_summary(result_plan)
            droplets_summary = self.to_jsonable(
                advanced_drop.droplets.get_droplets_summary()
            )
            response = {
                "method": method,
                "result": self._compact_advanced_drop_result(method, result)
                if compact_result
                else self.to_jsonable(result),
                "result_compact": bool(compact_result),
                "visualizer_recovery": visualizer_recovery,
                "droplets": self._compact_droplet_result(droplets_summary),
                "plan": self._compact_plan_result(result_plan),
            }
            if method == "move" and force_long_move:
                forced_moves = self._long_narrow_move_diagnostics(
                    result_plan,
                    advanced_drop,
                    start_frame=max(0, len(getattr(plan_snapshot, "frames", []) or []) - 1),
                )
                if forced_moves:
                    response["long_move_warning"] = {
                        "overridden": True,
                        "affected_droplets": self.to_jsonable(forced_moves),
                        "message": "force_long_move=true bypassed the long narrow-droplet safety gate as a last-resort override. Execute checkpointed segments and verify before continuing.",
                    }
            if method == "move":
                move_validation = self._validate_move_result(
                    droplets_summary,
                    plan_summary,
                )
                response["ok"] = bool(move_validation.get("ok"))
                response["move_validation"] = move_validation
            elif method in self.PLAN_PRIMITIVE_METHODS:
                primitive_validation = self._validate_planning_primitive_result(
                    method,
                    response.get("result"),
                    plan_summary,
                )
                response["ok"] = bool(primitive_validation.get("ok"))
                response["primitive_validation"] = primitive_validation
            if response.get("ok") is False:
                validation = response.get("move_validation") or response.get(
                    "primitive_validation"
                ) or {}
                validation_message = (
                    validation.get("message")
                    if isinstance(validation, dict)
                    else None
                ) or f"AdvancedDrop {method} returned an invalid planning result."
                failure = self._advanced_drop_failure_payload(
                    method,
                    arguments,
                    RuntimeError(validation_message),
                )
                failure["error"]["type"] = "PlanningValidationError"
                response["error"] = failure
            if rollback_on_invalid_plan and response.get("ok") is False:
                self._restore_advanced_drop_planning_snapshot(
                    advanced_drop,
                    plan_snapshot,
                    droplets_snapshot,
                )
                response["rolled_back_failed_plan"] = True
                response["failed_plan"] = self._compact_plan_result(result_plan)
                response["plan"] = self._compact_plan_result(getattr(advanced_drop, "plan", None))
                response["droplets"] = self._compact_droplet_result(
                    advanced_drop.droplets.get_droplets_summary()
                )
                if method == "merge":
                    primitive_validation = dict(response.get("primitive_validation") or {})
                    try:
                        merge_target_validation = self._validate_merge_target_layout(
                            advanced_drop,
                            call_arguments,
                        )
                        primitive_validation["merge_target_validation"] = (
                            merge_target_validation
                        )
                        recommendation = merge_failure_recommendation(
                            merge_target_validation
                        )
                        if recommendation:
                            primitive_validation["recommended_action"] = recommendation
                    except Exception as exc:
                        primitive_validation["merge_target_validation_error"] = str(exc)
                    response["primitive_validation"] = primitive_validation
            next_step = (
                self._planning_next_step(method, plan_summary)
                if response.get("ok", True)
                else None
            )
            if next_step:
                response["next_step"] = next_step
            if compact_result:
                plan_ref = "failed_plan" if response.get("rolled_back_failed_plan") else "plan"
                def replace_plan_copy(value):
                    if isinstance(value, list):
                        return [replace_plan_copy(item) for item in value]
                    if isinstance(value, dict):
                        projected = {}
                        for key, item in value.items():
                            if key == "plan" and item == response.get(plan_ref):
                                projected["plan_ref"] = plan_ref
                            else:
                                projected[key] = replace_plan_copy(item)
                        return projected
                    return value
                response["result"] = replace_plan_copy(response.get("result"))
            return response

    def _advanced_drop_failure_payload(
        self,
        method: str,
        arguments: Dict[str, Any],
        exc: BaseException,
    ) -> Dict[str, Any]:
        """Build actionable, JSON-safe diagnostics for a failed tool call."""
        message = str(exc) or repr(exc)
        lower = message.lower()
        collision_terms = (
            "collision",
            "vital space",
            "vital_space",
            "overlap",
            "occupied",
            "no path",
            "unreachable",
        )
        if method == "isometric_split":
            # Geometry errors already contain the exact source footprint,
            # recursive step/axis, compatible rectangles and safe recovery.
            cause = message
        elif any(term in lower for term in collision_terms):
            cause = (
                "The requested operation encountered an occupied electrode, a "
                "direct droplet collision, or another droplet's vital_space."
            )
        elif method == "mix":
            cause = (
                "The mixing primitive failed before producing a valid plan; its "
                "split/recombine or 2D corridor may not have enough free space."
            )
        else:
            cause = "The underlying AdvancedDrop method raised an exception."

        normalized_arguments = self.to_jsonable(arguments)
        diagnostics = getattr(exc, "diagnostics", None)
        if method == "mix":
            retry_arguments = {
                key: self.to_jsonable(arguments.get(key))
                for key in ("droplet_id", "cycles", "mixing_area_size")
                if key in arguments
            }
            retry_arguments["mode"] = "2d_loop"
            retry_instruction = (
                "Inspect the current droplets and vital_space first, choose an "
                "open mixing corridor/area, then retry plan_mix with these "
                "arguments. Do not repeat the failed split_recombine call "
                "unchanged."
            )
        elif method == "isometric_split":
            retry_arguments = dict(normalized_arguments)
            diagnostic_reason = (
                diagnostics.get("reason")
                if isinstance(diagnostics, dict)
                else None
            )
            compatible = (
                diagnostics.get("compatible_same_electrode_rectangles")
                if isinstance(diagnostics, dict)
                else None
            ) or []
            if diagnostic_reason in {
                "isometric_split_path_out_of_bounds",
                "isometric_split_path_forbidden",
            }:
                retry_allowed = True
                retry_instruction = (
                    "Move the source farther from the reported matrix boundary/"
                    "forbidden electrodes or reduce the split displacement, then "
                    "retry plan_isometric_split. The failed call did not change "
                    "droplet or plan state."
                )
            elif diagnostic_reason in {
                "isometric_split_children_overlap",
                "isometric_split_children_not_separated",
            }:
                retry_allowed = True
                retry_instruction = (
                    "Choose split displacements that separate all children without "
                    "crossing another branch; reduce displacement, change the split "
                    "axes/order, or reposition the source, then retry "
                    "plan_isometric_split. The failed call did not change droplet "
                    "or plan state. Do not execute a failed plan."
                )
            elif compatible:
                retry_allowed = True
                retry_arguments["force_isometric_shape"] = True
                retry_instruction = (
                    "Retry plan_isometric_split with force_isometric_shape=true. "
                    "It will preserve electrode count and append an explicit "
                    "collision-checked reshape frame before the split. Inspect "
                    "the resulting plan and do not delete/recreate the product."
                )
            else:
                retry_allowed = False
                retry_arguments = None
                retry_instruction = (
                    "No same-electrode rectangle supports the requested recursive "
                    "axes. Change steps or first form a compatible rectangular "
                    "product with plan_merge(forced_width=..., forced_height=...)."
                )
        else:
            retry_arguments = normalized_arguments
            retry_allowed = True
            retry_instruction = (
                "Inspect the returned state and blocker ids, correct the layout "
                "or choose a safe target, then retry this tool with adjusted "
                "arguments; do not execute a failed plan."
            )
        payload = {
            "ok": False,
            "method": method,
            "arguments": normalized_arguments,
            "error": {
                "type": type(exc).__name__,
                "message": message,
                "cause": cause,
            },
            "retry": {
                "allowed": retry_allowed if method == "isometric_split" else True,
                "tool": (
                    "plan_mix"
                    if method == "mix"
                    else "plan_isometric_split"
                    if method == "isometric_split"
                    else method
                ),
                "arguments": retry_arguments,
                "instruction": retry_instruction,
            },
        }
        if isinstance(diagnostics, dict):
            payload["diagnostics"] = self.to_jsonable(diagnostics)
        return payload

    @staticmethod
    def _format_advanced_drop_failure(payload: Dict[str, Any]) -> str:
        """Render diagnostics in the plain-text form used by MCP transports."""
        error = payload.get("error") or {}
        retry = payload.get("retry") or {}
        return (
            f"AdvancedDrop tool '{payload.get('method')}' failed. "
            f"arguments={json.dumps(payload.get('arguments') or {}, ensure_ascii=False, sort_keys=True)}; "
            f"reason={payload.get('reason') or (payload.get('diagnostics') or {}).get('reason') or error.get('type')}; "
            f"cause={error.get('message') or error.get('cause')}; "
            f"retry {retry.get('tool')} "
            f"arguments={json.dumps(retry.get('arguments') or {}, ensure_ascii=False, sort_keys=True)}: "
            f"{retry.get('instruction')}"
        )

    def _restore_advanced_drop_planning_snapshot(
        self,
        advanced_drop: Any,
        plan_snapshot: Any,
        droplets_snapshot: Optional[List[Any]],
    ) -> None:
        advanced_drop.plan = plan_snapshot
        # Warnings describe the latest planning call, not durable physical
        # state. A restored plan may contain text generated by an older policy
        # (for example the former 10-step cadence); discard it so callers use
        # the current read-only transport_checkpoint_schedule instead.
        if hasattr(advanced_drop.plan, "transport_warnings"):
            advanced_drop.plan.transport_warnings = []
        if droplets_snapshot is not None and hasattr(advanced_drop, "droplets"):
            advanced_drop.droplets.clear()
            advanced_drop.droplets.extend(droplets_snapshot)

    def _update_advanced_drop_job_status(self, job_id: str, **updates: Any) -> None:
        with self._advanced_drop_job_lock:
            if not self._advanced_drop_job_status:
                return
            if self._advanced_drop_job_status.get("job_id") != job_id:
                return
            self._advanced_drop_job_status.update(self.to_jsonable(updates))

    def _guard_sync_advanced_drop_call(
        self, method: str, arguments: Dict[str, Any]
    ) -> None:
        if method != "move":
            return
        allow_long = bool(arguments.pop("allow_long_sync", False))
        if allow_long:
            return

        active_count = self._advanced_drop_active_move_count()
        if "planning_timeout" not in arguments:
            arguments["planning_timeout"] = self.ADVANCED_DROP_SYNC_MOVE_MAX_TIMEOUT
        planning_timeout = float(arguments["planning_timeout"])
        if (
            active_count > self.ADVANCED_DROP_SYNC_MOVE_MAX_ACTIVE
            or planning_timeout > self.ADVANCED_DROP_SYNC_MOVE_MAX_TIMEOUT
        ):
            raise DropLogicMCPError(
                "Refusing blocking AdvancedDrop move because it may exceed the "
                "MCP client request timeout and restart the server. Use "
                "plan_move(..., background=true) and poll planning_job_status(). "
                f"active_moving_droplets={active_count}, "
                f"planning_timeout={planning_timeout:g}s, "
                f"sync_limits={self.ADVANCED_DROP_SYNC_MOVE_MAX_ACTIVE} droplets/"
                f"{self.ADVANCED_DROP_SYNC_MOVE_MAX_TIMEOUT:g}s. "
                "For an intentional local debug-only blocking run, pass "
                "allow_long_sync=true."
            )

    def _guard_hardware_plan_move_batch(self, background: bool) -> None:
        if str(self.system_name or "").lower() not in self.REAL_SYSTEMS:
            return
        active_count = self._advanced_drop_active_move_count()
        if active_count <= self.ADVANCED_DROP_HARDWARE_MOVE_MAX_ACTIVE:
            return
        raise DropLogicMCPError(
            "Refusing real-hardware plan_move for too many moving droplets in one "
            "batch. Split the movement into executed batches of 5-10 droplets "
            "and prefer 5 for 2x2 droplets, dense layouts, crossings, or long "
            "routes. "
            f"active_moving_droplets={active_count}, "
            f"hardware_batch_limit={self.ADVANCED_DROP_HARDWARE_MOVE_MAX_ACTIVE}."
        )

    def _advanced_drop_active_move_count(self) -> int:
        try:
            advanced_drop = self.require_advanced_drop()
            droplets = advanced_drop.droplets
            plan = getattr(advanced_drop, "plan", None)
            active_ids = None
            if plan is not None and getattr(plan, "frames", None):
                active_by_frame = getattr(plan, "active_droplets_per_frame", None)
                if active_by_frame and active_by_frame[-1] is not None:
                    parsed_active_ids = set()
                    for droplet_id in active_by_frame[-1]:
                        try:
                            parsed_active_ids.add(int(droplet_id))
                        except Exception:
                            continue
                    if parsed_active_ids:
                        active_ids = parsed_active_ids
            return sum(
                1
                for droplet in droplets
                if (
                    active_ids is None
                    or int(getattr(droplet, "id", -1)) in active_ids
                )
                and getattr(droplet, "origin_corner", None)
                != getattr(droplet, "target_corner", None)
            )
        except Exception:
            return 0

    def _validate_move_result(
        self,
        droplets_summary: Optional[Dict[str, Any]],
        plan_summary: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        droplets = []
        if isinstance(droplets_summary, dict):
            droplets = [
                item
                for item in droplets_summary.get("droplets") or []
                if isinstance(item, dict)
            ]
        plan = plan_summary if isinstance(plan_summary, dict) else {}
        targets_reached = plan.get("targets_reached") if isinstance(plan, dict) else {}
        if not isinstance(targets_reached, dict):
            targets_reached = {}
        trajectories = plan.get("trajectories") if isinstance(plan, dict) else {}
        if not isinstance(trajectories, dict):
            trajectories = {}
        active_ids = set()
        active_ids_known = "active_droplet_ids" in plan
        for item in plan.get("active_droplet_ids") or []:
            try:
                active_ids.add(int(item))
            except Exception:
                continue

        pending = [
            droplet
            for droplet in droplets
            if droplet.get("current_position") is not None
            and droplet.get("target_position") is not None
            and droplet.get("current_position") != droplet.get("target_position")
        ]
        moving = []
        for droplet in droplets:
            try:
                droplet_id = int(droplet.get("id"))
            except Exception:
                droplet_id = None
            if active_ids_known and droplet_id not in active_ids:
                continue
            if (
                droplet.get("current_position") is not None
                and droplet.get("target_position") is not None
                and droplet.get("current_position") != droplet.get("target_position")
            ):
                moving.append(droplet)
        moving_ids = [droplet.get("id") for droplet in moving]
        pending_ids = [droplet.get("id") for droplet in pending]
        failed_targets = [
            key for key, reached in targets_reached.items() if reached is False
        ]
        reached_targets = [
            key for key, reached in targets_reached.items() if reached is True
        ]
        stationary_unreached = []
        for droplet in moving:
            droplet_id = droplet.get("id")
            trajectory = trajectories.get(str(droplet_id)) or trajectories.get(droplet_id)
            if not isinstance(trajectory, dict):
                continue
            if (
                int(trajectory.get("length") or 0) <= 1
                or trajectory.get("start") == trajectory.get("end")
            ):
                stationary_unreached.append(droplet_id)

        planning_success = plan.get("planning_success")
        no_active_plan_for_pending_targets = bool(active_ids_known and not active_ids and pending)
        no_reported_target_results_for_pending_targets = bool(not targets_reached and pending)
        if no_active_plan_for_pending_targets or no_reported_target_results_for_pending_targets:
            return {
                "ok": False,
                "reason": "move_appended_no_target_progress",
                "message": (
                    "AdvancedDrop move returned no target progress while droplets still "
                    "have pending targets; treat this planned move as failed and do not execute it."
                ),
                "unreached_droplet_ids": pending_ids,
                "failed_target_ids": failed_targets,
                "stationary_unreached_droplet_ids": pending_ids,
                "reached_target_ids": reached_targets,
                "planning_success": planning_success,
            }
        if not moving and planning_success is not False:
            return {
                "ok": True,
                "reason": "all_droplets_at_target",
                "unreached_droplet_ids": [],
                "stationary_unreached_droplet_ids": [],
                "reached_target_ids": reached_targets,
            }

        if planning_success is False or moving:
            reason = (
                "planning_success_false"
                if planning_success is False
                else "droplets_still_not_at_target"
            )
            if planning_success is False and targets_reached:
                # The registry still has pending targets after rollback; use the
                # failed candidate's target results to describe that candidate.
                unreached_ids = []
                for key in failed_targets:
                    try:
                        unreached_ids.append(int(key))
                    except (TypeError, ValueError):
                        unreached_ids.append(key)
            else:
                unreached_ids = moving_ids
            unreached_keys = {str(droplet_id) for droplet_id in unreached_ids}
            message = (
                "AdvancedDrop move did not reach all active droplet targets; treat "
                "this planned move as failed and do not execute it as a successful segment."
            )
            return {
                "ok": False,
                "reason": reason,
                "message": message,
                "unreached_droplet_ids": unreached_ids,
                "failed_target_ids": failed_targets,
                "stationary_unreached_droplet_ids": [
                    droplet_id for droplet_id in stationary_unreached
                    if str(droplet_id) in unreached_keys
                ],
                "reached_target_ids": reached_targets,
                "planning_success": planning_success,
            }

        return {
            "ok": True,
            "reason": "targets_reached",
            "unreached_droplet_ids": [],
            "stationary_unreached_droplet_ids": [],
            "reached_target_ids": reached_targets,
        }

    def _validate_planning_primitive_result(
        self,
        method: str,
        result: Any,
        plan_summary: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        plan = plan_summary if isinstance(plan_summary, dict) else {}
        planning_success = plan.get("planning_success")
        targets_reached = plan.get("targets_reached")
        failed_targets = []
        reached_targets = []
        if isinstance(targets_reached, dict):
            failed_targets = [
                key for key, reached in targets_reached.items() if reached is False
            ]
            reached_targets = [
                key for key, reached in targets_reached.items() if reached is True
            ]

        if planning_success is False:
            if method == "mix":
                conflicts = plan.get("conflicts_resolved") or []
                blocker_ids = []
                if isinstance(conflicts, list):
                    for conflict in conflicts:
                        if not isinstance(conflict, dict):
                            continue
                        for key in (
                            "blocking_droplet_ids",
                            "blocker_ids",
                            "unreached_droplet_ids",
                        ):
                            values = conflict.get(key)
                            if isinstance(values, (list, tuple)):
                                blocker_ids.extend(values)
                message = (
                    "AdvancedDrop mix produced planning_success=false. The mix "
                    "needs a clear corridor/area around the target; it may be "
                    "blocked by a direct collision, another droplet's vital_space, "
                    "or insufficient room for the split/recombine motion. Do not "
                    "execute this failed plan."
                )
                return {
                    "ok": False,
                    "reason": "mix_planning_success_false",
                    "message": message,
                    "recommended_action": (
                        "Inspect the current droplet layout and blocker ids, move "
                        "blockers to an open parking area, then retry plan_mix "
                        "with mode='2d_loop' and a sufficiently large clear "
                        "mixing_area_size."
                    ),
                    "blocking_droplet_ids": sorted({str(item) for item in blocker_ids}),
                    "conflicts": conflicts,
                    "failed_target_ids": failed_targets,
                    "reached_target_ids": reached_targets,
                    "planning_success": planning_success,
                }
            return {
                "ok": False,
                "reason": "planning_success_false",
                "message": (
                    f"AdvancedDrop {method} produced planning_success=false; "
                    "treat this planned primitive as failed and do not execute it "
                    "or use it as goal-completion evidence."
                ),
                "failed_target_ids": failed_targets,
                "reached_target_ids": reached_targets,
                "planning_success": planning_success,
            }

        if method == "merge" and result is None:
            return {
                "ok": False,
                "reason": "merge_returned_no_product",
                "message": (
                    "AdvancedDrop merge did not produce a merged droplet id; "
                    "treat this merge as failed and choose a different merge "
                    "target or stage blockers away first."
                ),
                "failed_target_ids": failed_targets,
                "reached_target_ids": reached_targets,
                "planning_success": planning_success,
            }

        if method == "isometric_split" and not result:
            return {
                "ok": False,
                "reason": "isometric_split_created_no_children",
                "message": (
                    "AdvancedDrop isometric_split created no child droplets. The "
                    "source footprint is not recursively bisectable along the requested "
                    "axis, or the requested steps describe no valid split. The attempted "
                    "plan has been rolled back; do not trim/retry equivalent step "
                    "encodings or execute it."
                ),
                "recommended_action": (
                    "Use a symmetric rectangular source footprint (for a merge intended "
                    "for later splitting, set forced_width and forced_height), use "
                    "plan_mix(mode='2d_loop') for non-symmetric mixing, or use staged "
                    "cardinal plan_move operations for a cross-shaped motion path."
                ),
                "failed_target_ids": failed_targets,
                "reached_target_ids": reached_targets,
                "planning_success": planning_success,
            }

        return {
            "ok": True,
            "reason": "primitive_plan_valid",
            "failed_target_ids": failed_targets,
            "reached_target_ids": reached_targets,
            "planning_success": planning_success,
        }

    def _compact_advanced_drop_result(self, method: str, result: Any) -> Any:
        if self._looks_like_droplet_plan(result):
            return {
                "type": type(result).__name__,
                "method": method,
                "plan": self._compact_plan_result(result),
                "note": (
                    "Full plan frames are stored in AdvancedDrop runtime; "
                    "background job status returns a compact summary only."
                ),
            }
        if isinstance(result, tuple):
            return [
                self._compact_advanced_drop_result(method, item)
                for item in result
            ]
        if isinstance(result, dict):
            compact = {}
            for key, value in result.items():
                if self._looks_like_droplet_plan(value):
                    compact[str(key)] = {
                        "type": type(value).__name__,
                        "plan": self._compact_plan_result(value),
                    }
                else:
                    compact[str(key)] = self._summarize_state_value(value)
            return compact
        return self._summarize_state_value(result)

    def _looks_like_droplet_plan(self, value: Any) -> bool:
        return all(
            hasattr(value, attr)
            for attr in (
                "frames",
                "droplet_trajectories",
                "planning_success",
                "targets_reached",
            )
        )

    def _run_advanced_drop_job(
        self, job_id: str, method: str, arguments: Dict[str, Any]
    ) -> None:
        ok = False
        error = None
        result = None
        try:
            if self._advanced_drop_job_cancel_event.is_set():
                raise DropLogicMCPError("AdvancedDrop job cancelled before start.")
            result = self._execute_advanced_drop_call(
                method,
                arguments,
                compact_result=True,
                allow_full_result_override=False,
            )
            if method == "move" and isinstance(result, dict):
                move_validation = result.get("move_validation")
                if isinstance(move_validation, dict) and not move_validation.get("ok", True):
                    raise DropLogicMCPError(
                        str(
                            move_validation.get("message")
                            or "AdvancedDrop move did not reach all droplet targets."
                        )
                    )
            elif method in self.PLAN_PRIMITIVE_METHODS and isinstance(result, dict):
                primitive_validation = result.get("primitive_validation")
                if isinstance(primitive_validation, dict) and not primitive_validation.get("ok", True):
                    raise DropLogicMCPError(
                        str(
                            primitive_validation.get("message")
                            or f"AdvancedDrop {method} primitive planning failed."
                        )
                    )
            ok = True
        except Exception as exc:
            error = getattr(exc, "payload", None)
            if not isinstance(error, dict):
                error = self._advanced_drop_failure_payload(method, arguments, exc)
            else:
                error = self.to_jsonable(error)
            # Keep legacy ``error.type/message`` consumers working while also
            # exposing the richer method/arguments/retry payload.
            error_detail = error.get("error") if isinstance(error.get("error"), dict) else {}
            error.setdefault("type", error_detail.get("type") or type(exc).__name__)
            error.setdefault("message", error_detail.get("message") or str(exc))
            if isinstance(result, dict) and result.get("move_validation"):
                error["move_validation"] = self.to_jsonable(
                    result.get("move_validation")
                )
            if isinstance(result, dict) and result.get("primitive_validation"):
                error["primitive_validation"] = self.to_jsonable(
                    result.get("primitive_validation")
                )
            self._record_error(f"advanced_drop_job:{method}", exc)
        finally:
            plan = None
            droplets = None
            try:
                advanced_drop = self.require_advanced_drop()
                if isinstance(result, dict) and isinstance(result.get("plan"), dict):
                    plan = result.get("plan")
                else:
                    plan = self.plan_summary(getattr(advanced_drop, "plan", None))
                droplets = self.to_jsonable(
                    advanced_drop.droplets.get_droplets_summary()
                )
            except Exception:
                pass
            self._update_advanced_drop_job_status(
                job_id,
                running=False,
                completed=True,
                ok=ok,
                finished_at=time.time(),
                result=result,
                error=error,
                plan=plan,
                droplets=droplets,
                next_step=self._planning_next_step(method, plan) if ok else None,
            )

    def _planning_next_step(self, method: str, plan_summary: Optional[Dict[str, Any]]) -> Optional[str]:
        if method not in {"push_frame", "move", "reservoir_extraction", "isometric_split", "mix", "merge"}:
            return None
        if not isinstance(plan_summary, dict) or not plan_summary.get("available"):
            return None
        if plan_summary.get("planning_success") is False:
            return "Planning did not fully succeed; inspect plan_summary and fix the plan before executing."
        if method == "move" and plan_summary.get("transport_warnings"):
            return (
                "Long transport: call transport_checkpoint_schedule for the warned droplet IDs "
                "before execution, then execute and verify each recommended checkpoint instead "
                "of running straight to the final frame. Stops apply to all moving droplets; "
                "do not rewind the global plan to recover a single missing droplet."
            )
        frame_count = plan_summary.get("frame_count")
        frame_text = f"frame {int(frame_count) - 1}" if isinstance(frame_count, int) and frame_count > 0 else "the segment target frame"
        return (
            "For real hardware/dry electrode tests, add a breakpoint at "
            f"{frame_text}, execute this planned segment, wait until it stops, "
            "and inspect before retargeting or planning the next segment."
        )

    def verify_droplets(
        self,
        frame_idx: Optional[int] = None,
        droplet_ids: Optional[List[int]] = None,
        save_frames_path: Optional[str] = None,
        debug: bool = False,
        verify_voltage: bool = False,
        expected_positions: Optional[Dict[str, List[int]]] = None,
    ) -> Dict[str, Any]:
        """Run AdvancedDrop droplet verification."""
        advanced_drop = self.require_advanced_drop()
        if save_frames_path:
            save_frames_path = self._resolve_capture_directory(
                save_frames_path,
                "verify_droplets",
            )
        result = advanced_drop.verify_droplets(
            frame_idx=frame_idx,
            droplet_ids=droplet_ids,
            save_frames_path=save_frames_path,
            debug=debug,
            verify_voltage=verify_voltage,
            expected_positions=expected_positions,
        )
        validation_results = None
        frame_files = None
        if isinstance(result, (list, tuple)):
            if len(result) >= 1:
                validation_results = result[0]
            if len(result) >= 2:
                frame_files = result[1]
        validator = getattr(advanced_drop, "validator", None)
        stage_movements = getattr(validator, "last_stage_movements", []) if validator is not None else []
        context = getattr(advanced_drop, "last_verification_context", None) or {}
        if debug:
            stage_movements = []
        compact_validation = validation_results
        if isinstance(validation_results, dict):
            compact_validation = {
                str(key): bool(value) if isinstance(value, (bool, np.bool_)) else self.to_jsonable(value)
                for key, value in validation_results.items()
            }
        attempts = getattr(advanced_drop, "last_verification_attempts", {})
        evidence_files = getattr(advanced_drop, "last_verification_frame_files", {})
        attempt_count = len(attempts) if isinstance(attempts, (dict, list, tuple, set)) else 0
        evidence_file_count = len(evidence_files) if isinstance(evidence_files, (dict, list, tuple, set)) else 0
        stage_movement_count = len(stage_movements) if isinstance(stage_movements, (dict, list, tuple, set)) else 0
        compact_stage_movements = []
        if isinstance(stage_movements, list):
            for item in stage_movements:
                if isinstance(item, dict):
                    compact_stage_movements.append({
                        key: self.to_jsonable(item[key])
                        for key in ("droplet_id", "actual_position", "target_position", "electrode_position",
                                    "motion_complete", "target", "position", "axis", "ok", "error")
                        if key in item
                    })
        checked_ids = set(str(key) for key in (validation_results or {}))
        checked_droplets = [
            self._compact_droplet_record(item)
            for item in advanced_drop.droplets.get_droplets_summary().get("droplets", [])
            if str(item.get("id")) in checked_ids
        ]
        return {
            "ok": True,
            "frame_idx": context.get("frame_idx", frame_idx),
            "position_source": context.get("position_source"),
            "expected_positions": self.to_jsonable(context.get("expected_positions", {})),
            "simulated": bool(debug),
            "attempt_count": attempt_count,
            "attempts": self.to_jsonable(attempts),
            "attempt_frame_files": self.to_jsonable(evidence_files),
            "evidence_file_count": evidence_file_count,
            "aggregation": "present_in_any_of_three_frames",
            "verify_voltage": bool(verify_voltage),
            "validation_results": compact_validation,
            "frame_files": self.to_jsonable(frame_files),
            "stage_movement_count": stage_movement_count,
            "stage_movements": compact_stage_movements,
            "droplets": {"droplets": checked_droplets, "checked_count": len(checked_droplets)},
        }

    def detect_condensates(
        self,
        crop_droplet: bool = True,
        crop_padding: int = 50,
        confidence_threshold: float = 0.25,
        return_annotated: bool = False,
        save_image_path: Optional[str] = None,
        save_debug_images: bool = False,
        debug_output_dir: Optional[str] = None,
        debug_prefix: Optional[str] = None,
        debug: bool = False,
        fluo_exposure: int = 2000000,
        fluo_light: int = 99,
        brightfield_exposure: int = 3600,
        brightfield_light: int = 30,
    ) -> Dict[str, Any]:
        """Run condensate detection through AdvancedDrop."""
        if save_image_path:
            save_image_path = self._resolve_capture_file(
                save_image_path,
                "condensates",
            )
        if debug_output_dir:
            debug_output_dir = self._resolve_capture_directory(
                debug_output_dir,
                "condensates",
            )
        elif save_debug_images:
            debug_output_dir = self._new_capture_directory(
                "condensates",
                "debug",
            )
        result = self.require_advanced_drop().detect_condensates(
            crop_droplet=crop_droplet,
            crop_padding=crop_padding,
            confidence_threshold=confidence_threshold,
            return_annotated=return_annotated,
            save_image_path=save_image_path,
            save_debug_images=save_debug_images,
            debug_output_dir=debug_output_dir,
            debug_prefix=debug_prefix,
            debug=debug,
            fluo_exposure=fluo_exposure,
            fluo_light=fluo_light,
            brightfield_exposure=brightfield_exposure,
            brightfield_light=brightfield_light,
        )
        detections = result
        annotated = None
        if isinstance(result, tuple):
            detections = result[0] if result else {}
            annotated = result[1] if len(result) > 1 else None
        if isinstance(annotated, np.ndarray):
            save_image_path = save_image_path or self._resolve_capture_file(
                f"annotated_{time.time_ns()}.png", "condensates",
            )
            if not cv2.imwrite(save_image_path, annotated):
                raise DropLogicMCPError("Failed to save the annotated condensate image.")
        detections = self.to_jsonable(detections)
        manifest_path = self._resolve_capture_file(
            f"detections_{time.time_ns()}.json", "condensates",
        )
        with open(manifest_path, "w", encoding="utf-8") as handle:
            json.dump(detections, handle, ensure_ascii=True)
        # Counts describe the full measurement, including groups with zero
        # detections. Bounding a sample must never change a scientific count.
        groups = detections if isinstance(detections, dict) else {"all": detections}
        counts = {}
        sample = {}
        remaining = 64
        for key, values in groups.items():
            if not isinstance(values, list):
                raise DropLogicMCPError(f"Unexpected detection group {key!r}; full output is saved at {manifest_path}")
            counts[str(key)] = len(values)
            selected = values[:remaining]
            if selected:
                sample[str(key)] = selected
                remaining -= len(selected)
        total = sum(counts.values())
        return {
            "ok": True,
            "result": sample,
            "detection_count": total,
            "detection_counts": counts,
            "detections_omitted": total - (64 - remaining),
            "detections_path": manifest_path,
            "save_image_path": save_image_path,
            "debug_output_dir": debug_output_dir,
        }

    def system_call(
        self,
        method: str,
        arguments: Optional[Dict[str, Any]] = None,
        wait_if_busy: bool = False,
        timeout_seconds: float = 30.0,
        poll_interval: float = 0.1,
    ) -> Dict[str, Any]:
        """Call a whitelisted DropSystem method."""
        if method not in self.SYSTEM_METHODS:
            raise DropLogicMCPError(
                f"System method '{method}' is not exposed through MCP. "
                f"Allowed methods: {sorted(self.SYSTEM_METHODS)}"
            )
        system = self.require_system()
        func = getattr(system, method, None)
        if func is None:
            raise DropLogicMCPError(f"Loaded system has no method '{method}'.")

        module_key = self.SYSTEM_METHOD_MODULES.get(method)
        if module_key is not None and method in self.SYSTEM_BUSY_GATED_METHODS:
            wait_result = self._wait_or_report_busy(
                module_key,
                wait_if_busy=wait_if_busy,
                timeout_seconds=timeout_seconds,
                poll_interval=poll_interval,
            )
            if wait_result is not None:
                return {
                    "ok": False,
                    "busy": True,
                    "method": method,
                    "module": module_key,
                    **wait_result,
                }

        try:
            if module_key == "xy_stage" and method in {
                "move_axis_to_position",
                "home_axis",
                "stop_motion",
                "stop_and_clear_axis",
                "start_continuous_movement",
                "stop_continuous_movement",
            }:
                pass
            result = func(**(arguments or {}))
            return {
                "ok": True,
                "busy": False,
                "method": method,
                "module": module_key,
                "result": self.to_jsonable(result),
            }
        except Exception as exc:
            self._record_error(f"system_call:{method}", exc)
            return {
                "ok": False,
                "busy": False,
                "method": method,
                "module": module_key,
                "error": self.to_jsonable(self.last_error),
            }

    def list_system_modules(self) -> Dict[str, Any]:
        """List loaded hardware modules and whitelisted methods."""
        system = self.require_system()
        modules = {}
        for module_name, methods in sorted(self.MODULE_METHODS.items()):
            module = getattr(system, module_name, None)
            modules[module_name] = {
                "available": module is not None,
                "methods": self._describe_methods(
                    module,
                    methods,
                    unsafe_pairs={
                        pair for pair in self.UNSAFE_MODULE_METHODS if pair[0] == module_name
                    },
                    module_name=module_name,
                )
                if module is not None
                else {},
            }
        return modules

    def module_busy_status(self, module: Optional[str] = None) -> Dict[str, Any]:
        """Return busy/free state for one module or all known modules."""
        self.require_system()
        if module is not None:
            module_key = module.lower()
            return {module_key: self._module_busy_status(module_key)}

        statuses = {}
        for module_name in sorted(self.MODULE_METHODS):
            statuses[module_name] = self._module_busy_status(module_name)
        return statuses

    def wait_for_module_free(
        self,
        module: str,
        timeout_seconds: float = 30.0,
        poll_interval: float = 0.1,
    ) -> Dict[str, Any]:
        """Wait until a module appears free, or return a timeout status."""
        module_key = module.lower()
        deadline = time.time() + max(0.0, float(timeout_seconds))
        poll_interval = max(0.02, float(poll_interval))

        while True:
            status = self._module_busy_status(module_key)
            if not status["busy"]:
                return {
                    "ok": True,
                    "module": module_key,
                    "timed_out": False,
                    "status": status,
                }

            if time.time() >= deadline:
                return {
                    "ok": False,
                    "module": module_key,
                    "timed_out": True,
                    "status": status,
                }

            time.sleep(poll_interval)

    def module_call(
        self,
        module: str,
        method: str,
        arguments: Optional[Dict[str, Any]] = None,
        wait_if_busy: bool = False,
        timeout_seconds: float = 30.0,
        poll_interval: float = 0.1,
    ) -> Dict[str, Any]:
        """Call a whitelisted method on a loaded hardware module."""
        module_key = module.lower()
        allowed_methods = self.MODULE_METHODS.get(module_key)
        if allowed_methods is None:
            raise DropLogicMCPError(
                f"Unknown module '{module}'. Known modules: {sorted(self.MODULE_METHODS)}"
            )
        if method not in allowed_methods:
            hint = ""
            if module_key == "xy_stage":
                hint = (
                    " The XY stage has no generic move_to/move method in MCP. "
                    "Use top-level move_stage(preset=... or position=...) for stage moves, "
                    "set_execution_view_mode(...) for whole-chip/follow-droplet viewing, "
                    "or module_call(module='xy_stage', method='move_axis_to_position', "
                    "arguments={'axis': 'Y', 'target_position': <value from stage.manual_injection>}) "
                    "only as a low-level fallback after reading the preset."
                )
            raise DropLogicMCPError(
                f"Module method '{module}.{method}' is not exposed through MCP. "
                f"Allowed methods: {sorted(allowed_methods)}.{hint}"
            )
        if (module_key, method) in self.UNSAFE_MODULE_METHODS and not self.allow_unsafe_tools:
            raise DropLogicMCPError(
                f"{module}.{method} is a raw/unsafe module operation. Restart with "
                "--allow-unsafe-tools if you intentionally want to expose it."
            )

        system = self.require_system()
        module_instance = getattr(system, module_key, None)
        if module_instance is None:
            raise DropLogicMCPError(f"Loaded system has no module '{module}'.")
        func = getattr(module_instance, method, None)
        if func is None:
            raise DropLogicMCPError(f"Module '{module}' has no method '{method}'.")

        call_arguments = self._resolve_module_capture_arguments(
            module_key,
            method,
            arguments,
        )

        wait_result = self._wait_or_report_busy(
            module_key,
            wait_if_busy=wait_if_busy,
            timeout_seconds=timeout_seconds,
            poll_interval=poll_interval,
        )
        if wait_result is not None:
            return {
                "ok": False,
                "busy": True,
                "module": module_key,
                "method": method,
                **wait_result,
            }

        try:
            result = func(**call_arguments)
            if module_key == "temperature" and method == "get_temperature" and result is None:
                return {
                    "ok": False,
                    "busy": False,
                    "module": module_key,
                    "method": method,
                    "result": None,
                    "read_failed": True,
                    "error": "temperature.get_temperature returned no valid reading",
                }
            if module_key == "temperature" and method == "get_temperature" and result is not None:
                try:
                    if hasattr(system, "set_cached_state"):
                        system.set_cached_state("temperature.current", result)
                except Exception:
                    pass
            if module_key in {"camera", "microscope"} and method == "capture_image":
                if result is None:
                    return {"ok": False, "module": module_key, "method": method,
                            "error": "No image returned by capture_image; inspect camera status and retry."}
                if isinstance(result, np.ndarray):
                    path = self._resolve_capture_file(
                        f"capture_{time.time_ns()}.png", f"{module_key}_captures",
                    )
                    if not cv2.imwrite(path, result):
                        raise DropLogicMCPError("Failed to save the captured image.")
                    return {"ok": True, "busy": False, "module": module_key, "method": method,
                            "path": path, "shape": list(result.shape), "mime_type": "image/png",
                            "resolved_arguments": self.to_jsonable(call_arguments)}
            response = {
                "ok": True,
                "busy": False,
                "module": module_key,
                "method": method,
                "result": self.to_jsonable(result),
            }
            if module_key in {"camera", "microscope"} and method == "capture_image":
                response["resolved_arguments"] = self.to_jsonable(call_arguments)
            return response
        except Exception as exc:
            self._record_error(f"module_call:{module_key}.{method}", exc)
            return {
                "ok": False,
                "busy": False,
                "module": module_key,
                "method": method,
                "error": self.to_jsonable(self.last_error),
            }

    # ---------------------------------------------------------------------
    # PlanExecutor API

    def start_plan(
        self,
        frame_delay: float = 1.0,
        verify_positions: bool = False,
        enable_visualizers: bool = False,
        save_to_file: Optional[Any] = None,
        record_matrix: bool = False,
        record_streamer: bool = False,
        matrix_filename: Optional[str] = None,
        streamer_filename: Optional[str] = None,
        execution_view_mode: Optional[str] = None,
        fixed_stage_position: Optional[Any] = None,
        prepare_execution_view: bool = True,
        execution_view_timeout_seconds: float = 60.0,
        restart_from_beginning: bool = False,
        allow_failed_plan: bool = False,
    ) -> Dict[str, Any]:
        executor = self.require_executor()
        with self._lock:
            executor_status = executor.status()
            current_frame = int(executor_status.get("current_frame") or 0)
            if current_frame > 0 and not restart_from_beginning:
                raise DropLogicMCPError(
                    "start_plan would restart execution from frame 0, but the "
                    f"executor is already at frame {current_frame}. Use "
                    "resume_plan() plus start_execute_until_breakpoint() to "
                    "continue from the current frame, or call start_plan("
                    "restart_from_beginning=true) only when the user explicitly "
                    "wants to replay the plan from the beginning."
                )

            plan_summary = self.plan_summary(getattr(self.system.advanced_drop, "plan", None))
            if plan_summary.get("planning_success") is False and not allow_failed_plan:
                raise DropLogicMCPError(
                    "The current plan is marked planning_success=false. "
                    "Do not execute it yet. Inspect the failed planning result, "
                    "reduce the batch size or add waypoints, then replan. "
                    "Use allow_failed_plan=true only for explicit supervised "
                    "debugging."
                )

            view_mode, effective_fixed_stage_position = self._resolve_execution_view_mode(
                execution_view_mode,
                fixed_stage_position=fixed_stage_position,
            )
            view_result = None
            view_ready = {"ready": True, "reason": None, "view_mode": view_mode}
            if prepare_execution_view:
                view_result = self.set_execution_view_mode(
                    mode=view_mode,
                    fixed_stage_position=effective_fixed_stage_position,
                    move_now=view_mode != "follow_droplets",
                    bring_to_front=False,
                    wait_timeout_seconds=execution_view_timeout_seconds,
                )
                view_ready = self._execution_view_ready_status(view_mode, view_result)
                if not view_ready.get("ready", False):
                    return {
                        "started": False,
                        "is_executing": False,
                        "reason": "execution_view_not_ready",
                        "execution_view_ready": self.to_jsonable(view_ready),
                        "execution_view": self.to_jsonable(view_result),
                        "executor_status": self._compact_executor_status(self.to_jsonable(executor.status())),
                    }

            stage_tracking_mode, resolved_stage_position = self._executor_stage_mode_for_view(
                view_mode,
                fixed_stage_position=effective_fixed_stage_position,
            )
            notes = []
            effective_verify_positions = bool(verify_positions)
            if stage_tracking_mode == "fixed_stage" and effective_verify_positions:
                effective_verify_positions = False
                notes.append(
                    "verify_positions was disabled because fixed-stage/whole-chip "
                    "execution must not run microscope droplet verification during "
                    "the segment. Pause at a breakpoint and verify deliberately."
                )

            executor.start(
                frame_delay=frame_delay,
                verify_positions=effective_verify_positions,
                enable_visualizers=enable_visualizers,
                save_to_file=save_to_file,
                record_matrix=record_matrix,
                record_streamer=record_streamer,
                matrix_filename=matrix_filename,
                streamer_filename=streamer_filename,
                stage_tracking_mode=stage_tracking_mode,
                fixed_stage_position=resolved_stage_position,
                fixed_stage_ready=(
                    stage_tracking_mode == "fixed_stage"
                    and prepare_execution_view
                    and bool(view_ready.get("ready"))
                ),
            )
            status = self._compact_executor_status(self.to_jsonable(executor.status())) or {}
            if view_result is not None:
                status["execution_view"] = self.to_jsonable(view_result)
                status["execution_view_ready"] = self.to_jsonable(view_ready)
            status["requested_verify_positions"] = bool(verify_positions)
            status["effective_verify_positions"] = effective_verify_positions
            if notes:
                status["notes"] = notes
            return status

    def _compact_execution_view_response(
        self,
        *,
        ok: bool,
        mode: str,
        stage_tracking_mode: str,
        fixed_stage_position: Any,
        actions: List[Any],
        executor: Any,
        preset: Any = None,
    ) -> Dict[str, Any]:
        # Readiness checks consume actions['move_stage']. Keep that contract
        # while projecting only acknowledgements, not hardware snapshots.
        action_summary = self._compact_hardware_actions(actions)
        result = {
            "ok": bool(ok),
            "mode": mode,
            "stage_tracking_mode": stage_tracking_mode,
            "fixed_stage_position": self.to_jsonable(fixed_stage_position),
            "action_count": len(actions),
            "actions": action_summary,
            "executor_status": self._compact_executor_status(self.to_jsonable(executor.status())),
            "visualizers": self._compact_visualizer_status(self.visualizer_status()),
        }
        if isinstance(preset, dict):
            result["preset"] = {
                key: self.to_jsonable(preset[key])
                for key in ("name", "streamer_source", "position") if key in preset
            }
        return result

    def set_execution_view_mode(
        self,
        mode: str = "follow_droplets",
        fixed_stage_position: Optional[Any] = None,
        move_now: bool = True,
        bring_to_front: bool = False,
        wait_timeout_seconds: float = 20.0,
    ) -> Dict[str, Any]:
        """Configure PlanExecutor stage tracking and the live view mode."""
        system = self.require_system()
        executor = self.require_executor()
        view_mode = self._normalize_execution_view_mode(mode)
        actions = []

        if view_mode == "follow_droplets":
            executor.configure_stage_tracking("follow_droplets")
            brightfield_preset = self._get_named_preset("imaging", "microscope_brightfield")
            actions.extend(self._apply_microscope_imaging_preset(system, brightfield_preset))
            try:
                streamer_result = self.set_streamer_source(
                    source="microscope",
                    electrode_overlay=True,
                    bring_to_front=bring_to_front,
                )
                actions.append({"set_streamer_source": streamer_result})
            except DropLogicMCPError as exc:
                actions.append({"set_streamer_source": {"ok": False, "error": str(exc)}})
            return self._compact_execution_view_response(
                ok=self._actions_ok(actions), mode="follow_droplets",
                stage_tracking_mode="follow_droplets", fixed_stage_position=None,
                actions=actions, executor=executor, preset=brightfield_preset,
            )

        if view_mode == "whole_chip_camera":
            preset = self._get_named_preset("imaging", "whole_chip_camera")
            position = self._normalize_stage_position(
                fixed_stage_position or preset.get("position")
            )
            streamer_source = preset.get("streamer_source", "camera")

            try:
                streamer_result = self.set_streamer_source(
                    source=streamer_source,
                    electrode_overlay=False,
                    bring_to_front=bring_to_front,
                )
                actions.append({"set_streamer_source": streamer_result})
            except DropLogicMCPError as exc:
                actions.append({"set_streamer_source": {"ok": False, "error": str(exc)}})
            actions.extend(self._apply_whole_chip_camera_preset(system, preset))

            executor.configure_stage_tracking(
                "fixed_stage",
                fixed_stage_position=position,
                move_now=False,
            )
            if move_now:
                actions.append(
                    {
                        "move_stage": self._move_stage_to_position(
                            position,
                            wait_timeout_seconds=wait_timeout_seconds,
                            source="runtime.execution_view.whole_chip_camera",
                        )
                    }
                )

            return self._compact_execution_view_response(
                ok=self._actions_ok(actions), mode="whole_chip_camera",
                stage_tracking_mode="fixed_stage", fixed_stage_position=position,
                actions=actions, executor=executor, preset=preset,
            )

        stage_position = self._normalize_stage_position(fixed_stage_position)
        executor.configure_stage_tracking(
            "fixed_stage",
            fixed_stage_position=stage_position,
            move_now=False,
        )
        if move_now:
            actions.append(
                {
                    "move_stage": self._move_stage_to_position(
                        stage_position,
                        wait_timeout_seconds=wait_timeout_seconds,
                        source="runtime.execution_view.fixed_stage",
                    )
                }
            )

        return self._compact_execution_view_response(
            ok=self._actions_ok(actions), mode="fixed_stage",
            stage_tracking_mode="fixed_stage", fixed_stage_position=stage_position,
            actions=actions, executor=executor,
        )

    def move_stage(
        self,
        position: Optional[Any] = None,
        preset: Optional[str] = None,
        wait_timeout_seconds: float = 20.0,
        poll_interval: float = 0.1,
        wait_for_queue: bool = True,
        wait_for_completion: bool = True,
    ) -> Dict[str, Any]:
        """Move the XY stage using a preset or explicit X/Y/Z axis values.

        A timeout remains a failure. A drained queue's explicit stage-command
        error may be reported as a warning when readback proves the target was
        reached.
        """
        started_at = time.perf_counter()
        system = self.require_system()
        if position is not None and preset is not None:
            raise DropLogicMCPError("Use either position or preset, not both.")

        resolved_preset = None
        if preset is not None:
            resolved_preset = self._get_stage_move_preset(preset)
            position = resolved_preset.get("position")

        target_position = self._normalize_stage_axis_update(position)
        xy_stage = getattr(system, "xy_stage", None)

        # Harness clicks explicitly request a fire-and-readback move.  Do
        # not touch the controller before enqueueing that command: position
        # and motion-complete reads acquire the same vendor lock as movement
        # and can otherwise add seconds of latency while another operation is
        # in progress.  The dedicated stage_readback channel is the source of
        # truth for the resulting motion.
        if not wait_for_queue and not wait_for_completion:
            result = system.update_state(
                "xy_stage.position",
                dict(target_position),
            )
            enqueue_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
            update_result = self.to_jsonable(result)
            return {
                "ok": True,
                "preset": preset,
                "resolved_preset": self.to_jsonable(resolved_preset),
                "target_position": target_position,
                "actual_position": None,
                "update_result": update_result,
                "stage_enqueued_at": update_result.get("enqueued_at")
                if isinstance(update_result, dict) else None,
                "stage_queue_priority": update_result.get("priority")
                if isinstance(update_result, dict) else None,
                "queue_wait": {
                    "ok": None,
                    "timed_out": False,
                    "pending_commands": None,
                    "skipped": "not_requested",
                },
                "motion_complete": False,
                "queued_only": True,
                "enqueue_ms": enqueue_ms,
            }

        actual_before = self._read_stage_position(xy_stage)
        stage_idle = True
        if xy_stage is not None and hasattr(xy_stage, "is_motion_complete"):
            try:
                stage_idle = all(xy_stage.is_motion_complete(axis) for axis in ("X", "Y", "Z"))
            except Exception:
                stage_idle = False

        if (
            xy_stage is not None
            and stage_idle
            and self._stage_positions_close(target_position, actual_before, tolerance_steps=0)
        ):
            queue_summary = self._hardware_queue_summary()
            response = {
                "ok": True,
                "preset": preset,
                "resolved_preset": self.to_jsonable(resolved_preset),
                "target_position": target_position,
                "actual_position": actual_before,
                "motion_complete": True,
                "skipped": "already_at_target",
                "queue_wait": {
                    "ok": True,
                    "timed_out": False,
                    "pending_commands": queue_summary.get("pending_commands", 0),
                    "queues": queue_summary.get("queues", {}),
                },
            }
            view_update = self._configure_stage_preset_execution_view(
                resolved_preset,
                target_position,
            )
            if view_update:
                response["execution_view"] = self.to_jsonable(view_update)
            return response

        result = system.update_state("xy_stage.position", dict(target_position))
        if not wait_for_queue:
            return {
                "ok": True,
                "preset": preset,
                "resolved_preset": self.to_jsonable(resolved_preset),
                "target_position": target_position,
                "actual_position": actual_before,
                "update_result": self._compact_update_result(result),
                "queue_wait": {
                    "ok": None,
                    "timed_out": False,
                    "pending_commands": None,
                    "skipped": "not_requested",
                },
                "motion_complete": False,
                "queued_only": True,
            }

        queue_wait = self._wait_for_hardware_queue_empty(
            timeout_seconds=max(float(wait_timeout_seconds), 1.0) if wait_for_completion else max(0.05, min(float(wait_timeout_seconds), 1.0)),
            poll_interval=0.05,
        )

        if not wait_for_completion:
            actual_position = self._read_stage_position(xy_stage) or actual_before or target_position
            return {
                "ok": bool(queue_wait.get("ok", True)),
                "preset": preset,
                "resolved_preset": self.to_jsonable(resolved_preset),
                "target_position": target_position,
                "actual_position": actual_position,
                "update_result": self._compact_update_result(result),
                "queue_wait": self._compact_queue_wait(queue_wait),
                "motion_complete": False,
                "queued_only": True,
            }

        if xy_stage is None or type(system).__name__ == "Simulator":
            actual_position = self._read_stage_position(xy_stage) or target_position
            response = {
                "ok": bool(queue_wait.get("ok", True)),
                "preset": preset,
                "resolved_preset": self.to_jsonable(resolved_preset),
                "target_position": target_position,
                "actual_position": actual_position,
                "update_result": self._compact_update_result(result),
                "queue_wait": self._compact_queue_wait(queue_wait),
                "motion_complete": True,
            }
            view_update = self._configure_stage_preset_execution_view(
                resolved_preset,
                target_position,
            )
            if view_update:
                response["execution_view"] = self.to_jsonable(view_update)
            return response

        deadline = time.time() + max(0.0, float(wait_timeout_seconds))
        time.sleep(0.2)
        while time.time() < deadline:
            try:
                if all(xy_stage.is_motion_complete(axis) for axis in ("X", "Y", "Z")):
                    actual_position = self._read_stage_position(xy_stage)
                    reached_target = self._stage_positions_close(
                        target_position,
                        actual_position,
                    )
                    ok = bool(queue_wait.get("ok", True)) and reached_target
                    response = {
                        "ok": ok or (
                            reached_target
                            and self._queue_wait_false_but_stage_reached_target(queue_wait)
                        ),
                        "preset": preset,
                        "resolved_preset": self.to_jsonable(resolved_preset),
                        "target_position": target_position,
                        "actual_position": actual_position,
                        "update_result": self._compact_update_result(result),
                        "queue_wait": self._compact_queue_wait(queue_wait),
                        "motion_complete": True,
                    }
                    if not ok and response["ok"]:
                        response["warning"] = (
                            "Stage reached the requested position, but the hardware queue "
                            "reported a false-negative command error. Treat as successful "
                            "motion and inspect queue diagnostics separately."
                        )
                    if response["ok"]:
                        view_update = self._configure_stage_preset_execution_view(
                            resolved_preset,
                            target_position,
                        )
                        if view_update:
                            response["execution_view"] = self.to_jsonable(view_update)
                    return response
            except Exception as exc:
                actual_position = self._read_stage_position(xy_stage)
                return {
                    "ok": False,
                    "preset": preset,
                    "resolved_preset": self.to_jsonable(resolved_preset),
                    "target_position": target_position,
                    "actual_position": actual_position,
                    "update_result": self._compact_update_result(result),
                    "queue_wait": self._compact_queue_wait(queue_wait),
                    "motion_complete": False,
                    "error": str(exc),
                }
            time.sleep(max(0.02, float(poll_interval)))

        actual_position = self._read_stage_position(xy_stage)
        return {
            "ok": False,
            "preset": preset,
            "resolved_preset": self.to_jsonable(resolved_preset),
            "target_position": target_position,
            "actual_position": actual_position,
            "update_result": self._compact_update_result(result),
            "queue_wait": self._compact_queue_wait(queue_wait),
            "motion_complete": False,
            "timed_out": True,
        }

    def calibration_stage_set_speed(self, speed_key: str = "2") -> Dict[str, Any]:
        """Apply the same manual jog speed table used by calibration_tool.py."""
        system = self.require_system()
        speed_key, speed_name, velocity, acceleration = self._calibration_speed(speed_key)
        actions = self._apply_calibration_speed(system, speed_key=speed_key)
        return {
            "ok": self._actions_ok(actions),
            "speed_key": speed_key,
            "speed_name": speed_name,
            "velocity": velocity,
            "acceleration": acceleration,
            "actions": self._compact_hardware_actions(actions),
            "position": self._cached_stage_position(system),
        }

    def calibration_stage_position(self) -> Dict[str, Any]:
        """Read the current hardware stage position for calibration recording."""
        system = self.require_system()
        position = self._read_stage_position(getattr(system, "xy_stage", None))
        return {
            "ok": position is not None,
            "position": position,
        }

    def set_stage_motion_speed(self, speed_key: str = "fast") -> Dict[str, Any]:
        """Apply a named XY stage motion speed preset."""
        from droplogic.base import Priority

        system = self.require_system()
        key, speed_name, velocity, acceleration = self._stage_motion_speed(speed_key)
        actions = self._apply_calibration_motion_params(
            system,
            velocity,
            acceleration,
            priority=Priority.HIGH,
        )
        return {
            "ok": self._actions_ok(actions),
            "speed_key": key,
            "speed_name": speed_name,
            "velocity": velocity,
            "acceleration": acceleration,
            "actions": self._compact_hardware_actions(actions),
            "position": self._cached_stage_position(system),
        }

    def stage_motion_params(self) -> Dict[str, Any]:
        """Read the current XY stage velocity and acceleration parameters."""
        system = self.require_system()
        params = ((getattr(system, "state", {}) or {}).get("xy_stage") or {}).get("motion_params") or {}
        velocity = self._positive_float_or_none(params.get("dMaxV"))
        acceleration = self._positive_float_or_none(params.get("dMaxA"))
        return {
            "ok": velocity is not None and acceleration is not None,
            "velocity": velocity,
            "acceleration": acceleration,
            "motion_params": {
                "dMaxV": velocity,
                "dMaxA": acceleration,
            },
            "position": self._cached_stage_position(system),
        }

    def set_stage_motion_params(self, velocity: float, acceleration: float) -> Dict[str, Any]:
        """Apply explicit XY stage velocity and acceleration parameters."""
        from droplogic.base import Priority

        system = self.require_system()
        parsed_velocity = self._positive_float_or_none(velocity)
        parsed_acceleration = self._positive_float_or_none(acceleration)
        if parsed_velocity is None or parsed_acceleration is None:
            raise DropLogicMCPError("velocity and acceleration must be positive finite numbers.")
        actions = self._apply_calibration_motion_params(
            system,
            parsed_velocity,
            parsed_acceleration,
            priority=Priority.HIGH,
        )
        return {
            "ok": self._actions_ok(actions),
            "velocity": parsed_velocity,
            "acceleration": parsed_acceleration,
            "motion_params": {
                "dMaxV": parsed_velocity,
                "dMaxA": parsed_acceleration,
            },
            "actions": self._compact_hardware_actions(actions),
            "position": self._cached_stage_position(system),
        }

    def calibration_stage_jog(
        self,
        axis: Optional[str] = None,
        direction: int = 0,
        stop_all: bool = False,
    ) -> Dict[str, Any]:
        """Start/refresh/stop continuous calibration jogging for one axis."""
        from droplogic.base import Priority

        system = self.require_system()
        xy_stage = getattr(system, "xy_stage", None)
        axes = ("X", "Y", "Z")
        actions = []

        if stop_all:
            for item in axes:
                path = f"xy_stage.continuous_movement.{item}"
                try:
                    actions.append({
                        "path": path,
                        "direction": 0,
                        "result": system.update_state(path, 0, priority=Priority.HIGH),
                    })
                except Exception as exc:
                    actions.append({"path": path, "direction": 0, "ok": False, "error": str(exc)})
                try:
                    if xy_stage is not None and hasattr(xy_stage, "stop_continuous_movement"):
                        xy_stage.stop_continuous_movement(item)
                except Exception as exc:
                    actions.append({"axis": item, "direct_stop": False, "error": str(exc)})
            return {
                "ok": self._actions_ok(actions),
                "stop_all": True,
                "actions": self._compact_hardware_actions(actions),
                "position": self._cached_stage_position(system),
            }

        axis_name = str(axis or "").upper()
        if axis_name not in axes:
            raise DropLogicMCPError("axis must be X, Y, or Z.")
        direction_value = max(-1, min(1, int(direction)))
        path = f"xy_stage.continuous_movement.{axis_name}"
        result = system.update_state(path, direction_value, priority=Priority.HIGH)
        return {
            "ok": True,
            "axis": axis_name,
            "direction": direction_value,
            "path": path,
            "result": self.to_jsonable(result),
            "position": self._cached_stage_position(system),
        }

    def calibration_stage_move_to_target(
        self,
        position: Any,
        speed_key: str = "2",
        wait_timeout_seconds: float = 20.0,
        poll_interval: float = 0.05,
    ) -> Dict[str, Any]:
        """Move to a guided calibration target using the original travel speed."""
        from droplogic.base import Priority

        system = self.require_system()
        xy_stage = getattr(system, "xy_stage", None)
        target_position = self._normalize_stage_axis_update(position)
        actual_before = self._read_stage_position(xy_stage)
        actions = []

        actions.extend(
            self._apply_calibration_motion_params(
                system,
                self.CALIBRATION_TRAVEL_VELOCITY,
                self.CALIBRATION_TRAVEL_ACCELERATION,
                priority=Priority.HIGH,
            )
        )
        try:
            result = system.update_state("xy_stage.position", dict(target_position), priority=Priority.HIGH)
            actions.append({"path": "xy_stage.position", "result": result})
        except Exception as exc:
            actions.append({"path": "xy_stage.position", "ok": False, "error": str(exc)})
            self._apply_calibration_speed(system, speed_key=speed_key)
            return {
                "ok": False,
                "position": target_position,
                "target_position": target_position,
                "actual_position": actual_before,
                "actions": self._compact_hardware_actions(actions),
                "error": str(exc),
            }

        queue_wait = self._wait_for_hardware_queue_empty(
            timeout_seconds=max(float(wait_timeout_seconds), 1.0),
            poll_interval=max(0.01, float(poll_interval)),
        )
        actions.append({"wait_for_hardware_queue": queue_wait})

        motion_complete = False
        timed_out = False
        deadline = time.time() + max(0.0, float(wait_timeout_seconds))
        if xy_stage is None or type(system).__name__ == "Simulator":
            motion_complete = bool(queue_wait.get("ok", True))
        else:
            time.sleep(0.2)
            while time.time() < deadline:
                try:
                    if all(xy_stage.is_motion_complete(axis) for axis in ("X", "Y", "Z")):
                        motion_complete = True
                        break
                except Exception:
                    motion_complete = False
                time.sleep(max(0.01, float(poll_interval)))
            timed_out = not motion_complete

        restore_actions = self._apply_calibration_speed(system, speed_key=speed_key)
        actions.extend({"restore_manual_speed": action} for action in restore_actions)
        actual_position = self._read_stage_position(xy_stage) or target_position
        return {
            "ok": bool(queue_wait.get("ok", True)) and motion_complete,
            "position": target_position,
            "target_position": target_position,
            "actual_position": actual_position,
            "actual_before": actual_before,
            "queue_wait": self._compact_queue_wait(queue_wait),
            "motion_complete": motion_complete,
            "timed_out": timed_out,
            "speed_key": str(speed_key or "2"),
            "actions": self._compact_hardware_actions(actions),
        }

    def _calibration_speed(self, speed_key: str) -> Tuple[str, str, float, float]:
        key = str(speed_key or "2")
        if key not in self.CALIBRATION_SPEEDS:
            key = "2"
        name, velocity, acceleration = self.CALIBRATION_SPEEDS[key]
        return key, name, float(velocity), float(acceleration)

    def _stage_motion_speed(self, speed_key: str) -> Tuple[str, str, float, float]:
        key = str(speed_key or "fast").strip().lower()
        if key not in self.STAGE_MOTION_SPEEDS:
            key = "fast"
        name, velocity, acceleration = self.STAGE_MOTION_SPEEDS[key]
        public_key = "fast" if key == "standard" else key
        return public_key, name, float(velocity), float(acceleration)

    def _apply_calibration_speed(self, system, speed_key: str = "2") -> List[Dict[str, Any]]:
        from droplogic.base import Priority

        _key, _name, velocity, acceleration = self._calibration_speed(speed_key)
        return self._apply_calibration_motion_params(
            system,
            velocity,
            acceleration,
            priority=Priority.HIGH,
        )

    def _apply_calibration_motion_params(
        self,
        system,
        velocity: float,
        acceleration: float,
        priority=None,
    ) -> List[Dict[str, Any]]:
        actions = []
        for path, value in (
            ("xy_stage.motion_params.dMaxV", float(velocity)),
            ("xy_stage.motion_params.dMaxA", float(acceleration)),
        ):
            try:
                actions.append({
                    "path": path,
                    "value": value,
                    "result": system.update_state(path, value, priority=priority),
                })
            except Exception as exc:
                actions.append({"path": path, "value": value, "ok": False, "error": str(exc)})
        return actions

    @staticmethod
    def _positive_float_or_none(value: Any) -> Optional[float]:
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        if parsed != parsed or parsed <= 0:
            return None
        return parsed

    def pause_plan(self) -> Dict[str, Any]:
        executor = self.require_executor()
        executor.pause()
        return self._compact_executor_status(self.to_jsonable(executor.status()))

    def resume_plan(self, allow_failed_plan: bool = False) -> Dict[str, Any]:
        executor = self.require_executor()
        plan_summary = self.plan_summary(getattr(self.system.advanced_drop, "plan", None))
        if plan_summary.get("planning_success") is False and not allow_failed_plan:
            raise DropLogicMCPError(
                "The current plan is marked planning_success=false. "
                "Do not resume execution. Inspect the failed planning result, "
                "reduce the batch size or add waypoints, then replan. "
                "Use allow_failed_plan=true only for explicit supervised debugging."
            )
        executor.resume()
        return self._compact_executor_status(self.to_jsonable(executor.status()))

    def stop_plan(self, force_stop: bool = False) -> Dict[str, Any]:
        if force_stop is not True:
            raise DropLogicMCPError(
                "stop_plan is only for intentionally aborting execution. "
                "The executor stops automatically at the end of the plan; "
                "set force_stop=true explicitly to abort it."
            )
        executor = self.require_executor()
        before = self.to_jsonable(executor.status())
        executor.stop()
        after = self.to_jsonable(executor.status())
        after["already_stopped"] = not bool(before.get("is_executing"))
        after["was_executing"] = bool(before.get("is_executing"))
        return self._compact_executor_status(after)

    def executor_status(self) -> Dict[str, Any]:
        return self._compact_executor_status(self.to_jsonable(self.require_executor().status()))

    def timeline_status(self) -> Dict[str, Any]:
        if self.system is None:
            return self._no_system_timeline_status()
        advanced_drop = self.require_advanced_drop()
        return self._advanced_drop_timeline_status(advanced_drop)

    def pause_timeline(self, reason: str = "", source: str = "agent") -> Dict[str, Any]:
        if self.system is None:
            state = self._no_system_timeline_status(reason=reason or "no_system_loaded")
            state["ok"] = True
            state["already_paused"] = True
            return state
        advanced_drop = self.require_advanced_drop()
        pause = getattr(advanced_drop, "pause_timeline", None)
        if pause is None:
            raise DropLogicMCPError("AdvancedDrop does not expose pause_timeline().")
        return self.to_jsonable(pause(reason=reason, source=source))

    def resume_timeline(self, reason: str = "", source: str = "agent") -> Dict[str, Any]:
        if self.system is None:
            state = self._no_system_timeline_status(reason="no_system_loaded")
            state["ok"] = False
            state["error"] = "Cannot resume timeline until a DropLogic system is loaded."
            state["isError"] = True
            return state
        advanced_drop = self.require_advanced_drop()
        resume = getattr(advanced_drop, "resume_timeline", None)
        if resume is None:
            raise DropLogicMCPError("AdvancedDrop does not expose resume_timeline().")
        return self.to_jsonable(resume(reason=reason, source=source))

    def _no_system_timeline_status(self, reason: str = "no_system_loaded") -> Dict[str, Any]:
        return {
            "paused": True,
            "paused_at": None,
            "paused_reason": reason,
            "paused_source": "system",
            "paused_after_frame_index": None,
            "active_duration_seconds": None,
            "interval_count": 0,
            "total_paused_seconds": 0,
            "intervals": [],
            "system_loaded": False,
            "reason": reason,
        }

    def _no_advanced_drop_timeline_status(self) -> Dict[str, Any]:
        return {
            "paused": False,
            "paused_at": None,
            "paused_reason": "",
            "paused_source": "",
            "paused_after_frame_index": None,
            "active_duration_seconds": None,
            "interval_count": 0,
            "total_paused_seconds": 0,
            "intervals": [],
            "system_loaded": True,
            "reason": "no_advanced_drop",
        }

    def _advanced_drop_timeline_status(self, advanced_drop: Any) -> Dict[str, Any]:
        status = getattr(advanced_drop, "timeline_status", None)
        if status is None:
            return {
                "paused": False,
                "paused_at": None,
                "interval_count": 0,
                "total_paused_seconds": 0,
                "intervals": [],
                "system_loaded": True,
            }
        result = self.to_jsonable(status())
        if isinstance(result, dict):
            result.setdefault("system_loaded", True)
        return result

    def add_breakpoint(self, frame_number: int) -> Dict[str, Any]:
        executor = self.require_executor()
        executor.add_breakpoint(frame_number)
        return self._compact_executor_status(self.to_jsonable(executor.status()))

    def remove_breakpoint(self, frame_number: int) -> Dict[str, Any]:
        executor = self.require_executor()
        executor.remove_breakpoint(frame_number)
        return self._compact_executor_status(self.to_jsonable(executor.status()))

    def clear_breakpoints(self) -> Dict[str, Any]:
        executor = self.require_executor()
        executor.clear_breakpoints()
        return self._compact_executor_status(self.to_jsonable(executor.status()))

    def executor_frame_history(self, limit: int = 1000) -> Dict[str, Any]:
        """Return compact per-frame PlanExecutor timing diagnostics."""
        executor = self.require_executor()
        try:
            safe_limit = max(1, min(10000, int(limit or 1000)))
        except Exception:
            safe_limit = 1000
        history = list(getattr(executor, "frame_history", []) or [])
        selected = history[-safe_limit:]
        durations = [
            float(item.get("duration_seconds"))
            for item in selected
            if isinstance(item, dict)
            and isinstance(item.get("duration_seconds"), (int, float))
        ]
        matrix_latencies = []
        for item in selected:
            if not isinstance(item, dict):
                continue
            latency = (
                ((item.get("matrix_queue_wait") or {}).get("high_queue") or {})
                .get("command_latency_seconds")
            )
            if isinstance(latency, (int, float)):
                matrix_latencies.append(float(latency))
        return {
            "ok": True,
            "count": len(history),
            "returned_count": len(selected),
            "limit": safe_limit,
            "frames": self.to_jsonable(selected),
            "duration_summary": self._numeric_summary(durations),
            "matrix_command_latency_summary": self._numeric_summary(matrix_latencies),
        }

    @staticmethod
    def _numeric_summary(values: List[float]) -> Dict[str, Any]:
        clean = sorted(float(value) for value in values if np.isfinite(float(value)))
        if not clean:
            return {"count": 0}
        def percentile(p: float) -> float:
            index = min(len(clean) - 1, max(0, int(round((len(clean) - 1) * p))))
            return clean[index]
        return {
            "count": len(clean),
            "min": round(clean[0], 6),
            "median": round(percentile(0.5), 6),
            "p95": round(percentile(0.95), 6),
            "max": round(clean[-1], 6),
            "mean": round(sum(clean) / len(clean), 6),
        }

    def _ensure_run_voltage_before_execution(self) -> Dict[str, Any]:
        """Confirm the RunVoltage preset before sending any movement frame.

        Verification may leave small, normal per-channel readback differences
        (for example 60/56 V after a VerifyVoltage capture). The agent should
        not poll those values itself. This guard compares the fresh readback
        with the configured RunVoltage preset using the hardware tolerance and
        restores the preset only when the readback is outside that tolerance.
        """
        system = self.require_system()
        state = getattr(system, "state", {}) or {}
        expected = preset_voltage_values(state, "RunVoltage")
        status = self.matrix_voltage_status()
        observed_before = status.get("values") if isinstance(status, dict) else None

        def matches(values: Any) -> bool:
            return (
                isinstance(values, (list, tuple))
                and len(values) == len(expected)
                and all(
                    isinstance(actual, (int, float))
                    and abs(float(actual) - float(target)) <= EXECUTION_VOLTAGE_TOLERANCE
                    for actual, target in zip(values, expected)
                )
            )

        if isinstance(status, dict) and status.get("ok") is True and matches(observed_before):
            return {
                "ok": True,
                "preset": "RunVoltage",
                "expected": list(expected),
                "observed_before": list(observed_before),
                "observed_after": list(observed_before),
                "tolerance_volts": EXECUTION_VOLTAGE_TOLERANCE,
                "action": "already_in_range",
                "message": (
                    "RunVoltage is ready; small per-channel readback differences "
                    "within tolerance are normal after verification."
                ),
            }

        advanced_drop = getattr(system, "advanced_drop", None)
        validator = getattr(advanced_drop, "validator", None)
        apply_profile = getattr(validator, "_apply_matrix_voltage_profile", None)
        try:
            if callable(apply_profile):
                observed_after = apply_profile(
                    list(expected), "RunVoltage before execution", tolerance=EXECUTION_VOLTAGE_TOLERANCE
                )
            else:
                module = getattr(system, "electrode_matrix", None)
                setter = getattr(module, "set_voltage", None)
                readback = getattr(module, "_query_voltage_once", None)
                if not callable(setter) or not callable(readback):
                    raise RuntimeError(
                        "RunVoltage cannot be enforced: matrix setter/readback is unavailable"
                    )
                observed_after = enforce_voltage_profile(
                    setter,
                    readback,
                    list(expected),
                    name="RunVoltage before execution",
                    tolerance=EXECUTION_VOLTAGE_TOLERANCE,
                )
                update_state = getattr(system, "update_state", None)
                if callable(update_state):
                    update_state("electrode_matrix.voltage", list(expected))
                set_cached_state = getattr(system, "set_cached_state", None)
                if callable(set_cached_state):
                    set_cached_state(
                        "electrode_matrix.initial_voltages", list(expected)
                    )
        except Exception as exc:
            raise DropLogicMCPError(
                "RunVoltage guard failed; movement was not started.",
                payload={
                    "preset": "RunVoltage",
                    "expected": list(expected),
                    "observed_before": self.to_jsonable(observed_before),
                    "error": str(exc),
                },
            ) from exc

        return {
            "ok": True,
            "preset": "RunVoltage",
            "expected": list(expected),
            "observed_before": self.to_jsonable(observed_before),
            "observed_after": self.to_jsonable(observed_after),
            "tolerance_volts": EXECUTION_VOLTAGE_TOLERANCE,
            "action": "restored_run_voltage",
            "message": (
                "The configured RunVoltage preset was restored before movement "
                "because the pre-movement readback was outside tolerance."
            ),
        }

    def execute_segment_to_breakpoint(
        self,
        frame_number: Optional[int] = None,
        timeout_seconds: Optional[float] = None,
        poll_interval_seconds: float = 0.25,
        resume_if_paused: bool = True,
        clear_existing_breakpoints: bool = True,
        allow_failed_plan: bool = False,
        frame_delay: float = 1.0,
        verify_positions: bool = False,
        enable_visualizers: bool = False,
        execution_view_mode: Optional[str] = None,
        fixed_stage_position: Optional[Any] = None,
        prepare_execution_view: bool = True,
        execution_view_timeout_seconds: float = 60.0,
        wait_mode: str = "auto",
        inline_wait_max_seconds: Optional[float] = None,
        inline_wait_margin_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Arm a breakpoint, enforce RunVoltage, and execute a bounded segment.

        The tool performs one internal voltage guard before movement. It accepts
        normal per-channel readback drift within the configured tolerance and
        restores the RunVoltage preset only when needed.
        """
        wait_mode = self._normalize_execute_segment_wait_mode(wait_mode)
        executor = self.require_executor()
        with self._execution_wait_lock:
            if (
                self._execution_wait_thread is not None
                and self._execution_wait_thread.is_alive()
            ):
                status = self.execution_wait_status()
                raise DropLogicMCPError(
                    "An execution wait job is already running. "
                    f"Current wait id: {status.get('wait_id')}. "
                    "Call execution_wait_status(wait_seconds=...) or cancel_execution_wait() "
                    "before executing another segment."
                )

        plan_summary = self.plan_summary(getattr(self.system.advanced_drop, "plan", None))
        if not plan_summary.get("available"):
            raise DropLogicMCPError("No plan is available to execute.")
        if plan_summary.get("planning_success") is False and not allow_failed_plan:
            raise DropLogicMCPError(
                "The current plan is marked planning_success=false. "
                "Do not execute it yet. Inspect the failed planning result, "
                "reduce the batch size or add waypoints, then replan. "
                "Use allow_failed_plan=true only for explicit supervised debugging."
            )

        frame_count = int(plan_summary.get("frame_count") or 0)
        if frame_count <= 0:
            raise DropLogicMCPError("The current plan has no frames to execute.")
        target_frame = frame_count - 1 if frame_number is None else int(frame_number)
        if target_frame < 0 or target_frame >= frame_count:
            raise DropLogicMCPError(
                f"Breakpoint frame {target_frame} is outside the current plan "
                f"range 0..{frame_count - 1}."
            )

        initial_status = self.to_jsonable(executor.status())
        current_frame = int(initial_status.get("current_frame") or 0)
        total_frames = int(initial_status.get("total_frames") or 0)
        if current_frame >= frame_count:
            return {
                "ok": True,
                "started_wait": False,
                "reason": "plan_already_complete",
                "breakpoint_frame": target_frame,
                "plan": self._compact_plan_status(plan_summary),
                "initial_executor_status": self._compact_executor_status(initial_status),
                "executor_status": self._compact_executor_status(
                    self.to_jsonable(executor.status())
                ),
                "next": "Plan is already complete; inspect/verify before planning another segment.",
            }
        if current_frame > target_frame:
            raise DropLogicMCPError(
                f"The executor is already at frame {current_frame}, past requested "
                f"breakpoint frame {target_frame}. Inspect executor_status before "
                "choosing another breakpoint."
            )

        voltage_guard = self._ensure_run_voltage_before_execution()

        view_mode, effective_fixed_stage_position = self._resolve_execution_view_mode(
            execution_view_mode,
            fixed_stage_position=fixed_stage_position,
        )
        resume_view_result = None
        resume_view_ready = {"ready": True, "reason": None, "view_mode": view_mode}

        if clear_existing_breakpoints:
            executor.clear_breakpoints()
        executor.add_breakpoint(target_frame)
        breakpoint_status = self.to_jsonable(executor.status())

        action = "start_plan"
        if current_frame == 0 and total_frames == 0:
            execution_result = self.start_plan(
                frame_delay=frame_delay,
                verify_positions=verify_positions,
                enable_visualizers=enable_visualizers,
                execution_view_mode=execution_view_mode,
                fixed_stage_position=effective_fixed_stage_position,
                prepare_execution_view=prepare_execution_view,
                execution_view_timeout_seconds=execution_view_timeout_seconds,
                restart_from_beginning=False,
                allow_failed_plan=allow_failed_plan,
            )
            if execution_result.get("started") is False:
                return {
                    "ok": False,
                    "action": action,
                    "started_wait": False,
                    "breakpoint_frame": target_frame,
                    "plan": self._compact_plan_status(plan_summary),
                    "initial_executor_status": self._compact_executor_status(initial_status),
                    "breakpoint_status": self._compact_executor_status(breakpoint_status),
                    "voltage_guard": voltage_guard,
                    "execution_status": self._compact_executor_status(
                        self.to_jsonable(execution_result)
                    ),
                    "reason": execution_result.get("reason") or "start_plan_failed",
                    "execution_result": self.to_jsonable(execution_result),
                    "next": "Resolve the execution start failure before waiting or planning another segment.",
                }
        else:
            action = "resume_plan"
            if prepare_execution_view:
                resume_view_result = self.set_execution_view_mode(
                    mode=view_mode,
                    fixed_stage_position=effective_fixed_stage_position,
                    move_now=view_mode != "follow_droplets",
                    bring_to_front=False,
                    wait_timeout_seconds=execution_view_timeout_seconds,
                )
                resume_view_ready = self._execution_view_ready_status(
                    view_mode,
                    resume_view_result,
                )
                if not resume_view_ready.get("ready", False):
                    return {
                        "ok": False,
                        "action": action,
                        "started_wait": False,
                        "reason": "execution_view_not_ready",
                        "breakpoint_frame": target_frame,
                        "plan": self._compact_plan_status(plan_summary),
                        "initial_executor_status": self._compact_executor_status(initial_status),
                        "breakpoint_status": self._compact_executor_status(breakpoint_status),
                        "voltage_guard": voltage_guard,
                        "execution_view_ready": self.to_jsonable(resume_view_ready),
                        "execution_view": self.to_jsonable(resume_view_result),
                        "executor_status": self._compact_executor_status(
                            self.to_jsonable(executor.status())
                        ),
                        "next": "Correct the execution view before resuming this segment.",
                    }
            self._set_executor_frame_delay(executor, frame_delay)
            if resume_if_paused:
                execution_result = self.resume_plan(allow_failed_plan=allow_failed_plan)
            else:
                execution_result = self.to_jsonable(executor.status())

        wait_timeout_seconds, wait_estimate = self._execute_segment_wait_timeout_seconds(
            executor=executor,
            target_frame=target_frame,
            timeout_seconds=timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
            inline_wait_margin_seconds=inline_wait_margin_seconds,
        )
        inline_limit = (
            self.EXECUTE_SEGMENT_INLINE_WAIT_MAX_SECONDS
            if inline_wait_max_seconds is None
            else max(0.0, float(inline_wait_max_seconds))
        )
        inline_wait = wait_mode == "inline" or (
            wait_mode == "auto" and wait_timeout_seconds <= inline_limit
        )

        if inline_wait:
            wait_status = self._execute_segment_inline_wait(
                timeout_seconds=wait_timeout_seconds,
                resume_if_paused=resume_if_paused,
                poll_interval_seconds=poll_interval_seconds,
                target_frame=target_frame,
            )
            ok = bool(wait_status.get("ok"))
            return {
                "ok": ok,
                "action": action,
                "wait_mode": "inline",
                "background_wait_started": False,
                "started_wait": False,
                "breakpoint_frame": target_frame,
                "plan": self._compact_plan_status(plan_summary),
                "initial_executor_status": self._compact_executor_status(initial_status),
                "breakpoint_status": self._compact_executor_status(breakpoint_status),
                "voltage_guard": voltage_guard,
                "execution_status": self._compact_executor_status(
                    self.to_jsonable(execution_result)
                ),
                "wait_estimate": wait_estimate,
                "wait_status": self._compact_execution_wait_status(wait_status),
                "next": (
                    "Execution reached the segment target; inspect/verify before planning the next segment."
                    if ok
                    else "Execution did not reach the segment target; inspect wait_status before planning another segment."
                ),
            }

        wait_status = self.start_execute_until_breakpoint(
            timeout_seconds=timeout_seconds,
            resume_if_paused=resume_if_paused,
            poll_interval_seconds=poll_interval_seconds,
        )
        recommended_wait_seconds = self._execution_wait_recommended_wait_seconds(
            wait_estimate=wait_estimate
        )
        compact_wait_status = self._compact_execution_wait_status(wait_status)

        return {
            "ok": True,
            "action": action,
            "wait_mode": "background",
            "background_wait_started": True,
            "started_wait": True,
            "recommended_wait_seconds": recommended_wait_seconds,
            "next_check_after_seconds": recommended_wait_seconds,
            "recommended_status_call": {
                "tool": "execution_wait_status",
                "arguments": {"wait_seconds": recommended_wait_seconds},
            },
            "breakpoint_frame": target_frame,
            "plan": self._compact_plan_status(plan_summary),
            "initial_executor_status": self._compact_executor_status(initial_status),
            "breakpoint_status": self._compact_executor_status(breakpoint_status),
            "voltage_guard": voltage_guard,
            "execution_status": self._compact_executor_status(
                self.to_jsonable(execution_result)
            ),
            "wait_estimate": wait_estimate,
            "wait_status": compact_wait_status,
            "next": (
                "Background wait is running; call execution_wait_status(wait_seconds="
                f"{recommended_wait_seconds}) once. If it still returns running=true, "
                "repeat with the returned recommended_wait_seconds instead of immediate polling."
            ),
        }

    def _normalize_execute_segment_wait_mode(self, wait_mode: str) -> str:
        mode = str(wait_mode or "auto").strip().lower()
        if mode not in {"auto", "inline", "background"}:
            raise DropLogicMCPError(
                "wait_mode must be 'auto', 'inline', or 'background'."
            )
        return mode

    def _set_executor_frame_delay(self, executor: Any, frame_delay: float) -> None:
        try:
            executor.frame_delay = float(frame_delay)
            sync = getattr(executor, "_sync_recording_fps_to_frame_delay", None)
            if callable(sync):
                sync()
        except Exception as exc:
            raise DropLogicMCPError(f"Could not set executor frame_delay={frame_delay}: {exc}")

    def _execute_segment_wait_timeout_seconds(
        self,
        executor: Any,
        target_frame: int,
        timeout_seconds: Optional[float],
        poll_interval_seconds: float,
        inline_wait_margin_seconds: Optional[float],
    ) -> Tuple[float, Dict[str, Any]]:
        status = self.to_jsonable(executor.status())
        current_frame = int(status.get("current_frame") or 0)
        remaining_frames = max(0, int(target_frame) - current_frame + 1)
        frame_delay = max(float(getattr(executor, "frame_delay", 1.0) or 0.0), 0.01)
        margin = (
            self.EXECUTE_SEGMENT_INLINE_WAIT_MARGIN_SECONDS
            if inline_wait_margin_seconds is None
            else max(0.0, float(inline_wait_margin_seconds))
        )
        estimated_seconds = (
            remaining_frames * max(frame_delay, float(poll_interval_seconds), 0.05)
            + margin
        )
        if timeout_seconds is None:
            timeout = estimated_seconds
        else:
            timeout = max(0.05, float(timeout_seconds))
        return timeout, {
            "timeout_seconds": timeout,
            "estimated_seconds": round(float(estimated_seconds), 3),
            "remaining_frames": remaining_frames,
            "frame_delay": frame_delay,
            "margin_seconds": margin,
            "target_frame": int(target_frame),
            "current_frame": current_frame,
        }

    def _execution_wait_recommended_wait_seconds(
        self,
        wait_estimate: Optional[Dict[str, Any]] = None,
        status: Optional[Dict[str, Any]] = None,
    ) -> float:
        candidates: List[float] = []
        for container, keys in (
            (wait_estimate, ("estimated_seconds", "timeout_seconds")),
            (status, ("remaining_timeout_seconds", "timeout_seconds")),
        ):
            if not isinstance(container, dict):
                continue
            for key in keys:
                try:
                    value = float(container.get(key))
                except (TypeError, ValueError):
                    continue
                if np.isfinite(value):
                    candidates.append(max(0.0, value))

        seconds = min(candidates) if candidates else self.EXECUTION_WAIT_STATUS_MAX_WAIT_SECONDS
        max_wait = max(0.25, float(self.EXECUTION_WAIT_STATUS_MAX_WAIT_SECONDS))
        min_wait = max(0.25, float(self.EXECUTION_WAIT_STATUS_MIN_WAIT_SECONDS))
        if seconds <= 0.0:
            return round(min_wait, 3)
        if seconds < min_wait:
            return round(seconds, 3)
        return round(min(max_wait, max(min_wait, seconds)), 3)

    def _execute_segment_inline_wait(
        self,
        timeout_seconds: float,
        resume_if_paused: bool,
        poll_interval_seconds: float,
        target_frame: int,
    ) -> Dict[str, Any]:
        executor = self.require_executor()
        initial_status = self.to_jsonable(executor.status())
        wait_id = uuid.uuid4().hex[:12]
        with self._execution_wait_lock:
            self._execution_wait_cancel_event.clear()
            self._execution_wait_status = {
                "wait_id": wait_id,
                "running": True,
                "completed": False,
                "ok": None,
                "cancel_requested": False,
                "started_at": time.time(),
                "finished_at": None,
                "timeout_seconds": float(timeout_seconds),
                "poll_interval_seconds": max(0.05, float(poll_interval_seconds)),
                "target_frame": target_frame,
                "resume_if_paused": bool(resume_if_paused),
                "wait_mode": "inline",
                "timed_out": False,
                "reason": None,
                "error": None,
                "executor_status": initial_status,
            }
        self._run_execution_wait_job(
            wait_id,
            float(timeout_seconds),
            bool(resume_if_paused),
            max(0.05, float(poll_interval_seconds)),
            target_frame,
        )
        return self.execution_wait_status()

    def execute_until_breakpoint(
        self, timeout_seconds: Optional[float] = None, resume_if_paused: bool = True
    ) -> Dict[str, Any]:
        executor = self.require_executor()
        completed = executor.execute_until_breakpoint(
            timeout_seconds=timeout_seconds,
            resume_if_paused=resume_if_paused,
        )
        return {
            "completed": bool(completed),
            "status": self._compact_executor_status(self.to_jsonable(executor.status())),
        }

    def start_execute_until_breakpoint(
        self,
        timeout_seconds: Optional[float] = None,
        resume_if_paused: bool = True,
        poll_interval_seconds: float = 0.25,
    ) -> Dict[str, Any]:
        """Start a non-blocking wait for the next breakpoint or plan completion."""
        executor = self.require_executor()
        initial_status = self.to_jsonable(executor.status())
        target_frame = None
        try:
            target_frame = executor._resolve_expected_breakpoint_frame()
        except Exception:
            breakpoints = initial_status.get("breakpoints") or []
            if breakpoints:
                target_frame = max(int(frame) for frame in breakpoints)

        if timeout_seconds is None:
            try:
                timeout_seconds = executor.estimate_breakpoint_timeout(
                    target_frame=target_frame
                )
            except Exception:
                timeout_seconds = 300.0

        with self._execution_wait_lock:
            if (
                self._execution_wait_thread is not None
                and self._execution_wait_thread.is_alive()
            ):
                status = self.execution_wait_status()
                raise DropLogicMCPError(
                    "An execution wait job is already running. "
                    f"Current wait id: {status.get('wait_id')}. "
                    "Call execution_wait_status(wait_seconds=...) or cancel_execution_wait()."
                )

            wait_id = uuid.uuid4().hex[:12]
            self._execution_wait_cancel_event.clear()
            self._execution_wait_status = {
                "wait_id": wait_id,
                "running": True,
                "completed": False,
                "ok": None,
                "cancel_requested": False,
                "started_at": time.time(),
                "finished_at": None,
                "timeout_seconds": float(timeout_seconds),
                "poll_interval_seconds": max(0.05, float(poll_interval_seconds)),
                "target_frame": target_frame,
                "resume_if_paused": bool(resume_if_paused),
                "wait_mode": "background",
                "timed_out": False,
                "reason": None,
                "error": None,
                "executor_status": initial_status,
            }
            self._execution_wait_thread = threading.Thread(
                target=self._run_execution_wait_job,
                args=(
                    wait_id,
                    float(timeout_seconds),
                    bool(resume_if_paused),
                    max(0.05, float(poll_interval_seconds)),
                    target_frame,
                ),
                name=f"DropLogicExecutionWait-{wait_id}",
                daemon=True,
            )
            self._execution_wait_thread.start()
            return self.execution_wait_status()

    def execution_wait_status(
        self,
        wait_seconds: float = 0.0,
        poll_interval_seconds: float = 0.25,
    ) -> Dict[str, Any]:
        """Return compact status for the active or last execution wait job."""
        wait_started_at = time.monotonic()
        status_wait = self._execution_wait_status_timer_wait(
            wait_seconds=wait_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )
        status = self._execution_wait_status_snapshot()
        if status_wait is not None:
            status_wait["elapsed_seconds"] = round(
                max(0.0, time.monotonic() - wait_started_at),
                3,
            )
            status_wait["running_after_wait"] = bool(status.get("running"))
            if not status_wait.get("started_running"):
                status_wait["return_reason"] = "no_running_wait"
            elif status.get("running"):
                status_wait["return_reason"] = "timer_elapsed"
            else:
                status_wait["return_reason"] = "wait_completed"
            status["status_wait"] = status_wait
        return self._compact_execution_wait_status(status)

    def _execution_wait_status_timer_wait(
        self,
        wait_seconds: float,
        poll_interval_seconds: float,
    ) -> Optional[Dict[str, Any]]:
        try:
            requested_seconds = float(wait_seconds or 0.0)
        except (TypeError, ValueError):
            raise DropLogicMCPError("wait_seconds must be a finite number.")
        if not np.isfinite(requested_seconds):
            raise DropLogicMCPError("wait_seconds must be a finite number.")

        max_wait_seconds = max(0.25, float(self.EXECUTION_WAIT_STATUS_MAX_WAIT_SECONDS))
        effective_seconds = min(max(0.0, requested_seconds), max_wait_seconds)
        if effective_seconds <= 0.0:
            return None

        try:
            fallback_sleep_seconds = float(poll_interval_seconds or 0.25)
        except (TypeError, ValueError):
            fallback_sleep_seconds = 0.25
        if not np.isfinite(fallback_sleep_seconds):
            fallback_sleep_seconds = 0.25
        fallback_sleep_seconds = min(
            effective_seconds,
            max(0.05, fallback_sleep_seconds),
        )

        status = self._execution_wait_status_snapshot()
        started_running = bool(status.get("running"))
        wait_id = status.get("wait_id")
        used_thread_join = False
        deadline = time.monotonic() + effective_seconds
        while started_running and status.get("running"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(fallback_sleep_seconds, remaining))
            status = self._execution_wait_status_snapshot()

        return {
            "wait_id": wait_id,
            "requested_seconds": round(max(0.0, requested_seconds), 3),
            "effective_seconds": round(effective_seconds, 3),
            "max_wait_seconds": round(max_wait_seconds, 3),
            "started_running": started_running,
            "used_thread_join": used_thread_join,
        }

    def _execution_wait_status_snapshot(self) -> Dict[str, Any]:
        with self._execution_wait_lock:
            status = dict(self._execution_wait_status or {})
            if not status:
                status = {
                    "running": False,
                    "completed": False,
                    "thread_alive": False,
                    "message": "No execution wait job has been started.",
                }
            thread = self._execution_wait_thread
            status["thread_alive"] = bool(thread is not None and thread.is_alive())
            try:
                started_at = float(status.get("started_at"))
            except (TypeError, ValueError):
                started_at = None
            if started_at is not None and np.isfinite(started_at):
                try:
                    finished_at = float(status.get("finished_at"))
                except (TypeError, ValueError):
                    finished_at = None
                if finished_at is None or not np.isfinite(finished_at):
                    finished_at = time.time()
                elapsed_seconds = max(0.0, finished_at - started_at)
                status["elapsed_seconds"] = round(elapsed_seconds, 3)
                try:
                    timeout_seconds = float(status.get("timeout_seconds"))
                except (TypeError, ValueError):
                    timeout_seconds = None
                if timeout_seconds is not None and np.isfinite(timeout_seconds):
                    status["remaining_timeout_seconds"] = round(
                        max(0.0, timeout_seconds - elapsed_seconds),
                        3,
                    )
            if status.get("running"):
                recommended_wait_seconds = self._execution_wait_recommended_wait_seconds(
                    status=status
                )
                status["recommended_wait_seconds"] = recommended_wait_seconds
                status["next_check_after_seconds"] = recommended_wait_seconds
                status["recommended_status_call"] = {
                    "tool": "execution_wait_status",
                    "arguments": {"wait_seconds": recommended_wait_seconds},
                }
            try:
                status["executor_status"] = self.to_jsonable(
                    self.require_executor().status()
                )
                executor = status["executor_status"]
                execution_id = executor.get("execution_id") or str(id(self.require_executor()))
                if not status.get("running") and (
                    executor.get("is_executing")
                    or (getattr(self, "_observed_execution_id", None) == execution_id
                        and status.get("execution_id") != execution_id)
                ):
                    # A wait job may belong to an earlier segment/plan. Expose
                    # the active executor separately instead of mixing its live
                    # frame with a stale "completed/breakpoint_reached" result.
                    self._observed_execution_id = execution_id
                    running = bool(executor.get("is_executing"))
                    total = int(executor.get("total_frames") or 0)
                    current = int(executor.get("current_frame") or 0)
                    error = (executor.get("last_frame") or {}).get("error")
                    reached_end = total > 0 and current >= total
                    breakpoint = bool(executor.get("breakpoint_reached"))
                    remaining = max(0, total - current) * float(executor.get("frame_delay") or 1.0)
                    recommendation = self._execution_wait_recommended_wait_seconds(
                        wait_estimate={"estimated_seconds": remaining}) if running else None
                    status = {
                        "wait_id": "executor:" + execution_id,
                        "execution_id": execution_id,
                        "wait_scope": "active_executor",
                        "running": running,
                        "completed": not running and (reached_end or breakpoint) and not bool(error),
                        "ok": None if running else not bool(error) and (reached_end or breakpoint),
                        "reason": "execution_running" if running else "failed" if error else "breakpoint_reached" if breakpoint else "completed" if reached_end else "paused_or_stopped",
                        "error": error,
                        "target_frame": total,
                        "executor_status": executor,
                        "recommended_wait_seconds": recommendation,
                        "next_check_after_seconds": recommendation,
                        "recommended_status_call": {"tool": "execution_wait_status", "arguments": {"wait_seconds": recommendation}} if running else None,
                        "previous_wait": {key: status.get(key) for key in ("wait_id", "completed", "ok", "reason", "error")},
                    }
            except Exception as exc:
                status["executor_status_error"] = str(exc)
            return self.to_jsonable(status)

    def cancel_execution_wait(self) -> Dict[str, Any]:
        """Cancel the background wait only; it does not stop plan execution."""
        with self._execution_wait_lock:
            if self._execution_wait_status is None:
                return {
                    "ok": True,
                    "cancel_requested": False,
                    "message": "No execution wait job is active.",
                }
            self._execution_wait_cancel_event.set()
            self._execution_wait_status["cancel_requested"] = True
            self._execution_wait_status["notes"] = (
                "This cancels only the MCP wait job. Use pause_plan() to pause "
                "physical execution or stop_plan(force_stop=true) to abort it."
            )
            return self.execution_wait_status()

    def _update_execution_wait_status(self, wait_id: str, **updates: Any) -> None:
        with self._execution_wait_lock:
            if not self._execution_wait_status:
                return
            if self._execution_wait_status.get("wait_id") != wait_id:
                return
            self._execution_wait_status.update(self.to_jsonable(updates))

    def _run_execution_wait_job(
        self,
        wait_id: str,
        timeout_seconds: float,
        resume_if_paused: bool,
        poll_interval_seconds: float,
        target_frame: Optional[int],
    ) -> None:
        ok = False
        timed_out = False
        reason = None
        error = None
        deadline = time.monotonic() + max(0.0, float(timeout_seconds))
        try:
            executor = self.require_executor()
            if resume_if_paused:
                status = executor.status()
                if (
                    not status.get("is_executing")
                    and not status.get("breakpoint_reached")
                    and int(status.get("current_frame") or 0)
                    < int(status.get("total_frames") or 0)
                ):
                    executor.resume()

            while not self._execution_wait_cancel_event.is_set():
                status = self.to_jsonable(executor.status())
                self._update_execution_wait_status(
                    wait_id,
                    execution_id=status.get("execution_id"),
                    executor_status=status,
                )
                current_frame = int(status.get("current_frame") or 0)
                total_frames = int(status.get("total_frames") or 0)
                if status.get("breakpoint_reached"):
                    ok = True
                    reason = "breakpoint_reached"
                    break
                if target_frame is not None and current_frame > int(target_frame):
                    ok = True
                    reason = "target_frame_reached"
                    break
                if total_frames > 0 and current_frame >= total_frames:
                    ok = True
                    reason = "plan_complete"
                    break
                if not status.get("is_executing"):
                    reason = "executor_stopped"
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    reason = "timeout"
                    break
                time.sleep(max(0.05, float(poll_interval_seconds)))

            if self._execution_wait_cancel_event.is_set() and reason is None:
                reason = "cancelled"
        except Exception as exc:
            error = {
                "type": type(exc).__name__,
                "message": str(exc),
            }
            self._record_error("execution_wait", exc)
        finally:
            final_status = None
            try:
                final_status = self.to_jsonable(self.require_executor().status())
            except Exception:
                pass
            self._update_execution_wait_status(
                wait_id,
                running=False,
                completed=True,
                ok=ok,
                timed_out=timed_out,
                reason=reason,
                error=error,
                finished_at=time.time(),
                executor_status=final_status,
            )

    def plan_summary(self, plan=None) -> Dict[str, Any]:
        if plan is None and self.system is not None and hasattr(self.system, "advanced_drop"):
            plan = getattr(self.system.advanced_drop, "plan", None)

        if plan is None:
            return {
                "available": False,
                "frame_count": 0,
                "planning_success": None,
            }

        events = []
        for event in getattr(plan, "events", []) or []:
            events.append(self.to_jsonable(event))

        trajectories = {}
        for droplet_id, trajectory in (
            getattr(plan, "droplet_trajectories", {}) or {}
        ).items():
            if not trajectory:
                trajectories[str(droplet_id)] = {"length": 0, "start": None, "end": None}
            else:
                trajectories[str(droplet_id)] = {
                    "length": len(trajectory),
                    "start": self.to_jsonable(trajectory[0]),
                    "end": self.to_jsonable(trajectory[-1]),
                }

        active_frames = getattr(plan, "active_droplets_per_frame", []) or []
        active_droplet_ids = []
        if active_frames:
            for item in active_frames[-1] or []:
                try:
                    active_droplet_ids.append(int(item))
                except Exception:
                    continue

        return {
            "available": True,
            "frame_count": len(getattr(plan, "frames", []) or []),
            "planning_success": bool(getattr(plan, "planning_success", False)),
            "active_droplet_ids": active_droplet_ids,
            "events": events,
            "targets_reached": self.to_jsonable(
                getattr(plan, "targets_reached", {}) or {}
            ),
            "trajectories": trajectories,
            "conflicts_resolved": self.to_jsonable(
                getattr(plan, "conflicts_resolved", []) or []
            ),
            "transport_warnings": self.to_jsonable(
                getattr(plan, "transport_warnings", []) or []
            ),
        }

    def plan_inspection(self, detail: str = "compact") -> Dict[str, Any]:
        """Bound routine inspection; keep full diagnostics explicitly readable."""
        if detail not in {"compact", "full"}:
            raise DropLogicMCPError("detail must be compact or full")
        summary = self.plan_summary()
        return summary if detail == "full" else self._compact_plan_for_status_summary(summary)

    def transport_checkpoint_schedule(
        self,
        droplet_ids: Optional[List[int]] = None,
        checkpoint_distance: Optional[int] = None,
        include_initial: bool = True,
        include_final: bool = True,
        start_frame: Optional[int] = None,
        include_stable: bool = False,
    ) -> Dict[str, Any]:
        """Build a read-only schedule for the unexecuted transport tail.

        The executor's last applied frame is the default start.  This prevents
        recovery from replaying historical extraction or transport frames after
        a checkpoint has already been executed.  ``start_frame`` is available
        for deliberate inspection of an earlier range.
        """
        advanced_drop = self.require_advanced_drop()
        plan = getattr(advanced_drop, "plan", None)
        if plan is None or not len(getattr(plan, "frames", []) or []):
            raise DropLogicMCPError("The current plan has no frames for transport checkpoints.")

        if start_frame is None:
            executor = getattr(advanced_drop, "executor", None)
            state = getattr(executor, "state", executor)
            cursor = int(getattr(state, "current_frame", 0) or 0)
            start_frame = min(max(0, cursor - 1), len(plan.frames) - 1)

        try:
            return advanced_drop.transport_checkpoint_schedule(
                droplet_ids=droplet_ids,
                checkpoint_distance=checkpoint_distance,
                include_initial=include_initial,
                include_final=include_final,
                start_frame=int(start_frame),
                include_stable=include_stable,
            )
        except ValueError as exc:
            raise DropLogicMCPError(str(exc)) from exc

    def execution_scene(
        self,
        max_path_points: int = 64,
        max_droplet_cells: int = 0,
        include_droplet_cells: bool = False,
        include_paths: bool = False,
        include_action_paths: bool = False,
    ) -> Dict[str, Any]:
        """Return a compact structured scene for plan/executor visual inspection."""
        system = self.system
        if system is None:
            return {
                "available": False,
                "reason": "no_system_loaded",
                "system_loaded": False,
                "session_id": self.session_id,
                "scene_mode": "none",
            }

        coordinate_mapping = self._execution_scene_coordinate_mapping(system)
        matrix_summary = None
        try:
            matrix_summary = self.matrix_summary(
                source="state",
                include_ranges=True,
                include_active_cells=False,
                include_hash=True,
            )
        except Exception as exc:
            matrix_summary = {"error": str(exc)}

        advanced_drop = getattr(system, "advanced_drop", None)
        if advanced_drop is None:
            return {
                "available": False,
                "reason": "no_advanced_drop",
                "system_loaded": True,
                "session_id": self.session_id,
                "scene_mode": "matrix",
                "matrix": matrix_summary,
                "coordinate_mapping": coordinate_mapping,
                "updated_at": time.time(),
            }

        executor = getattr(advanced_drop, "executor", None)
        # The executor replaces these fields on each applied frame. Capture
        # them together so an intervening frame cannot combine an old index
        # with a new matrix or droplet snapshot. Rendering happens unlocked.
        with getattr(executor, "execution_lock", None) or nullcontext():
            executor_status = (
                self._compact_executor_status(self.to_jsonable(executor.status()))
                if executor is not None else None
            )
            executor = SimpleNamespace(**{
                key: getattr(executor, key, None)
                for key in ("current_plan", "last_applied_frame_plan",
                            "last_applied_frame_matrix", "last_applied_frame_droplets")
            }) if executor is not None else None
        executor_plan = getattr(executor, "current_plan", None) if executor is not None else None
        plan = getattr(advanced_drop, "plan", None)
        if plan is None:
            plan = executor_plan
        applied_plan = getattr(executor, "last_applied_frame_plan", None) if executor is not None else None
        frame_plan = applied_plan if applied_plan is not None else plan

        frames = list(getattr(frame_plan, "frames", []) or []) if frame_plan is not None else []
        frame_count = len(frames)
        frame_index, frame_matrix, frame_source, frame_diagnostics = self._execution_scene_frame_source(
            executor,
            executor_status,
            frames,
            matrix_summary,
        )
        frame_summary = None
        if frame_matrix is not None:
            try:
                frame_summary = self._matrix_compact_representation(
                    frame_matrix,
                    source=frame_source,
                    include_ranges=True,
                    include_active_cells=False,
                    include_hash=True,
                )
            except Exception as exc:
                frame_summary = {"error": str(exc), "index": frame_index, "source": frame_source}

        current_event = self._execution_scene_current_event(applied_plan, frame_index)
        droplets = self._execution_scene_droplets(
            advanced_drop=advanced_drop,
            plan=applied_plan,
            frame_index=frame_index,
            executed_frame=frame_source == "executor_last_applied_frame",
            max_path_points=max_path_points,
            max_droplet_cells=max_droplet_cells,
            include_droplet_cells=include_droplet_cells,
            include_paths=include_paths,
            frame_matrix=frame_matrix,
            current_event=current_event,
            droplet_snapshot=(
                getattr(executor, "last_applied_frame_droplets", None)
                if executor is not None
                else None
            ),
        )
        catalog = self._droplet_catalog(advanced_drop)
        metadata_by_id = {item["id"]: item for item in catalog}
        for droplet in droplets:
            droplet.update({
                key: metadata_by_id.get(droplet["id"], {}).get(key, default)
                for key, default in (("name", ""), ("description", ""), ("parent_ids", []))
            })
        action_paths = (
            self._execution_scene_action_paths(plan, max_path_points=max_path_points)
            if include_paths and include_action_paths
            else []
        )
        plan_summary = self.plan_summary(plan)
        action_revision_payload = [
            {
                "id": action.get("id"),
                "type": action.get("type"),
                "frame_span": action.get("frame_span"),
                "paths": [
                    {
                        "key": path.get("key"),
                        "droplet_id": path.get("droplet_id"),
                        "path_length": path.get("path_length"),
                        "path": path.get("path"),
                    }
                    for path in action.get("paths") or []
                ],
            }
            for action in action_paths
        ]
        path_revision = hashlib.sha256(
            json.dumps(action_revision_payload, sort_keys=True, ensure_ascii=True, default=str).encode("utf-8")
        ).hexdigest()[:16] if include_action_paths else None
        revision_payload = {
            "droplet_catalog": catalog,
            "system": self.system_name,
            "matrix_hash": (
                (matrix_summary or {}).get("matrix_values_sha256")
                or (matrix_summary or {}).get("active_mask_sha256")
            )
            if isinstance(matrix_summary, dict)
            else None,
            "frame_hash": (
                (frame_summary or {}).get("matrix_values_sha256")
                or (frame_summary or {}).get("active_mask_sha256")
            )
            if isinstance(frame_summary, dict)
            else None,
            "frame_index": frame_index,
            "frame_count": frame_count,
            "droplets": [
                {
                    "id": droplet.get("id"),
                    "position": droplet.get("position"),
                    "target": droplet.get("target"),
                    "bbox": droplet.get("bbox"),
                    "path": droplet.get("path"),
                }
                for droplet in droplets
            ],
            "coordinate_mapping": coordinate_mapping,
            "path_revision": path_revision,
        }
        revision = hashlib.sha256(
            json.dumps(
                self.to_jsonable(revision_payload),
                sort_keys=True,
                ensure_ascii=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:16]

        plan_payload = {
            "available": bool(plan_summary.get("available")),
            "planning_success": plan_summary.get("planning_success"),
            "frame_count": plan_summary.get("frame_count"),
            "targets_reached": plan_summary.get("targets_reached"),
            "trajectory_count": len(plan_summary.get("trajectories") or {}),
            "event_count": len(getattr(plan, "events", []) or []) if plan is not None else 0,
            "current_event": current_event,
            "scene_plan_source": "current_plan",
            "frame_plan_source": "executor_last_applied_plan" if applied_plan is not None else "current_plan",
            "droplets_source": "executor_last_applied_frame"
            if frame_source == "executor_last_applied_frame"
            else "none",
        }
        if include_action_paths:
            plan_payload["actions"] = action_paths
            plan_payload["path_revision"] = path_revision
        timeline_control = self._advanced_drop_timeline_status(advanced_drop)

        return {
            "available": True,
            "surface": "execution_scene",
            "system_loaded": True,
            "system": self.system_name,
            "session_id": self.session_id,
            "scene_mode": "advanced_drop",
            "updated_at": time.time(),
            "revision": revision,
            "matrix": matrix_summary,
            "coordinate_mapping": coordinate_mapping,
            "frame": {
                "index": frame_index,
                "count": frame_count,
                "source": frame_source,
                "synced_to_executor": frame_source == "executor_last_applied_frame",
                **frame_diagnostics,
                "summary": frame_summary,
            },
            "executor": executor_status,
            "plan": plan_payload,
            "timeline_control": timeline_control,
            "droplets": droplets,
            "droplet_catalog": catalog,
        }

    @staticmethod
    def _droplet_catalog(advanced_drop: Any) -> List[Dict[str, Any]]:
        droplets = getattr(advanced_drop, "droplets", None)
        if droplets is None:
            return []
        plan = getattr(advanced_drop, "plan", None)
        active_frames = getattr(plan, "active_droplets_per_frame", None) or []
        active_ids = {int(value) for value in active_frames[-1] or []} if active_frames else None
        return sorted(({
            "id": int(droplet.id),
            "name": getattr(droplet, "name", ""),
            "description": getattr(droplet, "description", ""),
            "parent_ids": list(getattr(droplet, "parent_ids", [])),
            "active": droplet.id in active_ids if active_ids is not None else getattr(droplet, "active", True),
        } for droplet in droplets), key=lambda item: item["id"])

    def _execution_scene_coordinate_mapping(self, system: Any) -> Optional[Dict[str, Any]]:
        """Return the electrode-to-stage affine calibration used by the harness."""
        try:
            state = getattr(system, "state", None)
        except Exception:
            return None
        if not isinstance(state, dict):
            return None

        calibration = state.get("calibration")
        if not isinstance(calibration, dict):
            return None
        raw_mapping = calibration.get("electrode_mapping")
        chip_origin = calibration.get("chip_origin")
        if not isinstance(raw_mapping, dict) or not isinstance(chip_origin, dict):
            return None

        def number(value: Any, default: Optional[float] = None) -> Optional[Any]:
            if value is None:
                return default
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                return default
            if not np.isfinite(parsed):
                return default
            return int(parsed) if parsed.is_integer() else parsed

        def vector(values: Any) -> List[Any]:
            if not isinstance(values, (list, tuple)):
                return []
            parsed_values: List[Any] = []
            for item in values:
                parsed = number(item)
                if parsed is None:
                    return []
                parsed_values.append(parsed)
            return parsed_values

        origin: Dict[str, Any] = {}
        for axis in ("X", "Y", "Z"):
            parsed = number(chip_origin.get(axis, chip_origin.get(axis.lower())))
            if parsed is not None:
                origin[axis] = parsed
        if "X" not in origin or "Y" not in origin:
            return None

        inter_row = vector(raw_mapping.get("inter_row"))
        inter_column = vector(raw_mapping.get("inter_column"))
        if len(inter_row) < 2 or len(inter_column) < 2:
            return None

        offset: Dict[str, Any] = {
            "X": number(raw_mapping.get("offset_x"), 0),
            "Y": number(raw_mapping.get("offset_y"), 0),
        }
        offset_z = number(raw_mapping.get("offset_z"))
        if offset_z is not None:
            offset["Z"] = offset_z

        electrode_config = state.get("electrode_matrix", {})
        matrix_shape = None
        if isinstance(electrode_config, dict):
            rows = number(electrode_config.get("rows"))
            columns = number(electrode_config.get("columns"))
            if rows is not None and columns is not None:
                matrix_shape = [int(rows), int(columns)]

        return {
            "kind": "electrode_to_stage_affine",
            "units": "stage_steps",
            "origin_electrode": [0, 0],
            "matrix_shape": matrix_shape,
            "chip_origin": origin,
            "offset": offset,
            "inter_row": inter_row,
            "inter_column": inter_column,
        }

    def dashboard_scene(
        self,
        max_path_points: int = 256,
        max_droplet_cells: int = 1024,
    ) -> Dict[str, Any]:
        """Return the central live dashboard snapshot for file/WebSocket transport."""
        scene = self.execution_scene(
            max_path_points=max_path_points,
            max_droplet_cells=max_droplet_cells,
            include_droplet_cells=True,
            include_paths=True,
            include_action_paths=True,
        )
        scene["surface"] = "dashboard_internal"
        scene["agent_visible"] = False
        scene["live_snapshot"] = {
            "schema_version": 1,
            "source": "droplogic_runtime_publisher",
            "interval_seconds": self._dashboard_scene_interval_seconds,
            "state_interval_seconds": self._dashboard_state_interval_seconds,
        }
        live_state = self._dashboard_live_state_snapshot()
        if isinstance(live_state, dict):
            scene["dashboard_state_captured_at"] = live_state.get("captured_at")
            if "runtime" in live_state:
                scene["runtime"] = live_state.get("runtime")
            if "state" in live_state:
                scene["state"] = live_state.get("state")
            if "visualizers" in live_state:
                scene["visualizers"] = live_state.get("visualizers")
        try:
            scene["timeline"] = self._dashboard_scene_timeline()
        except Exception as exc:
            scene["timeline"] = {
                "available": False,
                "reason": "timeline_error",
                "error": str(exc),
            }
        return scene

    def _dashboard_live_state_snapshot(self) -> Dict[str, Any]:
        now = time.monotonic()
        with self._dashboard_live_state_lock:
            cache = self._dashboard_live_state_cache
            age = now - self._dashboard_live_state_cached_at
            if isinstance(cache, dict) and age < self._dashboard_state_interval_seconds:
                cached = copy.deepcopy(cache)
                cached["cache_age_seconds"] = round(age, 3)
                return cached

            captured_at = time.time()
            runtime: Any
            state: Any
            visualizers: Any
            try:
                runtime = self.status(detail="compact")
                visualizers = runtime.get("visualizers") if isinstance(runtime, dict) else None
            except Exception as exc:
                runtime = {"error": str(exc)}
                visualizers = None
            try:
                state = self.state_summary()
                try:
                    voltage_status = self.matrix_voltage_status(fresh=False)
                except Exception as exc:
                    voltage_status = {"ok": False, "error": str(exc), "source": "dashboard_live_snapshot"}
                state = self._attach_voltage_status_to_state(state, voltage_status)
            except Exception as exc:
                state = {"available": False, "error": str(exc)}
            if visualizers is None:
                try:
                    visualizers = self.visualizer_status()
                except Exception as exc:
                    visualizers = {"error": str(exc)}

            cache = {
                "captured_at": captured_at,
                "cache_age_seconds": 0.0,
                "runtime": self.to_jsonable(runtime),
                "state": self.to_jsonable(state),
                "visualizers": self.to_jsonable(visualizers),
            }
            self._dashboard_live_state_cache = copy.deepcopy(cache)
            self._dashboard_live_state_cached_at = now
            return cache

    def _attach_voltage_status_to_state(self, state: Any, voltage_status: Any) -> Any:
        if not isinstance(state, dict):
            return state
        root = state.get("value") if isinstance(state.get("value"), dict) else None
        if root is None:
            return state
        matrix = root.get("electrode_matrix")
        if not isinstance(matrix, dict):
            return state
        next_state = dict(state)
        next_root = dict(root)
        next_matrix = dict(matrix)
        next_matrix["voltage_status"] = self.to_jsonable(voltage_status)
        next_root["electrode_matrix"] = next_matrix
        next_state["value"] = next_root
        return next_state

    def _dashboard_scene_timeline(self) -> Dict[str, Any]:
        """Return frame-indexed plan data for the browser timeline scrubber."""
        system = self.system
        if system is None:
            control = self._no_system_timeline_status()
            return {
                "available": False,
                "reason": "no_system_loaded",
                "control": control,
                "pauses": control.get("intervals", []),
            }
        advanced_drop = getattr(system, "advanced_drop", None) if system is not None else None
        executor = getattr(advanced_drop, "executor", None) if advanced_drop is not None else None
        plan = getattr(advanced_drop, "plan", None) if advanced_drop is not None else None
        timeline_control = (
            self._advanced_drop_timeline_status(advanced_drop)
            if advanced_drop is not None
            else self._no_advanced_drop_timeline_status()
        )
        if plan is None and executor is not None:
            plan = getattr(executor, "current_plan", None)
        if plan is None and executor is not None:
            plan = getattr(executor, "last_applied_frame_plan", None)
        if plan is None:
            return {
                "available": False,
                "reason": "no_plan",
                "control": timeline_control,
                "pauses": timeline_control.get("intervals", []),
            }

        frames = list(getattr(plan, "frames", []) or [])
        frame_count = len(frames)
        if frame_count <= 0:
            return {"available": False, "reason": "empty_plan", "frame_count": 0}

        events = list(getattr(plan, "events", []) or [])
        event_ids_by_frame = list(getattr(plan, "event_id_per_frame", []) or [])
        event_span_index = self._execution_scene_event_span_index(event_ids_by_frame)
        active_by_frame = list(getattr(plan, "active_droplets_per_frame", []) or [])
        trajectories = getattr(plan, "droplet_trajectories", {}) or {}
        droplets = list(getattr(advanced_drop, "droplets", []) or [])
        cache_key = self._dashboard_scene_timeline_cache_key(
            plan,
            frames,
            events,
            event_ids_by_frame,
            active_by_frame,
            droplets,
            trajectories,
            timeline_control,
        )
        if self._dashboard_timeline_cache_key == cache_key and self._dashboard_timeline_cache is not None:
            return self._dashboard_timeline_cache

        event_span_index = self._execution_scene_event_span_index(event_ids_by_frame)

        event_type_by_id: Dict[str, str] = {}
        event_data_by_id: Dict[str, Dict[str, Any]] = {}
        timeline_events: List[Dict[str, Any]] = []

        for index, event in enumerate(events):
            if not isinstance(event, (list, tuple)) or len(event) < 2:
                continue
            try:
                event_frame = int(event[0])
            except Exception:
                event_frame = 0
            event_type = str(event[1] or "action")
            data = event[2] if len(event) >= 3 and isinstance(event[2], dict) else {}
            event_id = data.get("event_id")
            if event_id is not None:
                event_type_by_id[str(event_id)] = event_type
                event_data_by_id[str(event_id)] = data
            span = self._execution_scene_event_span(
                data=data,
                event_frame=event_frame,
                event_id=event_id,
                event_ids_by_frame=event_ids_by_frame,
                frame_count=frame_count,
                event_span_index=event_span_index,
            )
            if span is None:
                continue
            start, end = span
            event_key = str(event_id) if event_id is not None else f"{index + 1}:{event_type}:{start}-{end}"
            timeline_events.append(
                {
                    "id": event_key,
                    "event_id": self.to_jsonable(event_id),
                    "index": index,
                    "type": event_type,
                    "label": f"{index + 1}. {event_type}",
                    "frame_span": [start, end],
                    "frame_count": end - start + 1,
                    "droplet_ids": self._execution_scene_event_droplet_ids(data),
                    "data": self._execution_scene_compact_event_data(data),
                }
            )

        detailed_frame_limit = 80
        include_detailed_frames = frame_count <= detailed_frame_limit
        timeline_frames = []
        for frame_index, frame_matrix in enumerate(frames):
            event_id = event_ids_by_frame[frame_index] if frame_index < len(event_ids_by_frame) else None
            active_ids: List[int] = []
            if frame_index < len(active_by_frame):
                for raw_id in active_by_frame[frame_index] or []:
                    try:
                        active_ids.append(int(raw_id))
                    except Exception:
                        continue
            frame_payload = {
                "index": frame_index,
                "event_id": self.to_jsonable(event_id),
                "event_type": event_type_by_id.get(str(event_id), None) if event_id is not None else None,
                "active_droplet_ids": sorted(set(active_ids)),
            }
            if include_detailed_frames:
                try:
                    summary = self._matrix_compact_representation(
                        frame_matrix,
                        source="timeline_frame",
                        include_ranges=True,
                        include_active_cells=False,
                        include_hash=False,
                    )
                    summary = self._dashboard_scene_timeline_summary(summary)
                except Exception as exc:
                    summary = {"source": "timeline_frame", "error": str(exc)}
                frame_payload["droplets"] = self._dashboard_scene_timeline_frame_droplets(
                    droplets=droplets,
                    trajectories=trajectories,
                    active_ids=sorted(set(active_ids)),
                    frame_index=frame_index,
                    frame_matrix=frame_matrix,
                    event_data=event_data_by_id.get(str(event_id), {}) if event_id is not None else {},
                    include_droplet_cells=True,
                )
                frame_payload["summary"] = summary
            timeline_frames.append(frame_payload)

        payload = {
            "available": True,
            "frame_count": frame_count,
            "event_count": len(timeline_events),
            "events": timeline_events,
            "frames": timeline_frames,
            "control": timeline_control,
            "pauses": timeline_control.get("intervals", []),
            "encoding": "per_frame_active_ranges" if include_detailed_frames else "compact_frame_index",
            "frames_compact": not include_detailed_frames,
            "detailed_frame_limit": detailed_frame_limit,
        }
        self._dashboard_timeline_cache_key = cache_key
        self._dashboard_timeline_cache = payload
        return payload

    def _dashboard_scene_timeline_cache_key(
        self,
        plan: Any,
        frames: List[Any],
        events: List[Any],
        event_ids_by_frame: List[Any],
        active_by_frame: List[Any],
        droplets: List[Any],
        trajectories: Dict[Any, Any],
        timeline_control: Dict[str, Any],
    ) -> Tuple[Any, ...]:
        last_event = events[-1] if events else None
        first_frame_id = id(frames[0]) if frames else None
        last_frame_id = id(frames[-1]) if frames else None
        timeline_intervals = timeline_control.get("intervals", []) if isinstance(timeline_control, dict) else []
        timeline_last_interval = timeline_intervals[-1] if timeline_intervals else None
        droplet_key = []
        for droplet in droplets:
            try:
                shape = tuple(sorted((int(row), int(col)) for row, col in (getattr(droplet, "shape", set()) or set())))
                droplet_key.append(
                    (
                        int(getattr(droplet, "id")),
                        self.to_jsonable(getattr(droplet, "origin_corner", None)),
                        self.to_jsonable(getattr(droplet, "target_corner", None)),
                        shape,
                        getattr(droplet, "name", ""),
                        getattr(droplet, "description", ""),
                        tuple(getattr(droplet, "parent_ids", [])),
                        getattr(droplet, "active", True),
                    )
                )
            except Exception:
                continue
        trajectory_key = []
        for raw_id, trajectory in (trajectories or {}).items():
            points = list(trajectory or [])
            trajectory_key.append(
                (
                    self.to_jsonable(raw_id),
                    tuple(
                        tuple(point) if isinstance(point, (list, tuple)) else self.to_jsonable(point)
                        for point in points
                    ),
                )
            )
        return (
            id(plan),
            len(frames),
            first_frame_id,
            last_frame_id,
            len(events),
            self.to_jsonable(last_event),
            len(event_ids_by_frame),
            len(active_by_frame),
            bool(timeline_control.get("paused")) if isinstance(timeline_control, dict) else False,
            timeline_control.get("paused_at") if isinstance(timeline_control, dict) else None,
            timeline_control.get("paused_after_frame_index") if isinstance(timeline_control, dict) else None,
            len(timeline_intervals),
            self.to_jsonable(timeline_last_interval),
            tuple(sorted(droplet_key)),
            tuple(sorted(trajectory_key, key=lambda item: str(item[0]))),
        )

    def _dashboard_scene_timeline_summary(self, summary: Dict[str, Any]) -> Dict[str, Any]:
        """Trim matrix summaries to the fields needed for dashboard replay."""
        if not isinstance(summary, dict):
            return {}
        keep = {
            "type",
            "source",
            "shape",
            "active_count",
            "active_bbox",
            "encoding",
            "zeros_are_implicit",
            "rows",
            "error",
        }
        return {key: summary[key] for key in keep if key in summary}

    def _dashboard_scene_timeline_frame_droplets(
        self,
        droplets: List[Any],
        trajectories: Dict[Any, Any],
        active_ids: List[int],
        frame_index: int,
        frame_matrix: Any = None,
        event_data: Optional[Dict[str, Any]] = None,
        include_droplet_cells: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return droplet shapes/positions for one timeline frame."""
        if not active_ids:
            return []

        try:
            from droplogic.utils.advanced_drop.common import get_droplet_positions
        except Exception:
            get_droplet_positions = None

        droplets_by_id: Dict[int, Any] = {}
        for droplet in droplets:
            try:
                droplets_by_id[int(getattr(droplet, "id"))] = droplet
            except Exception:
                continue

        result: List[Dict[str, Any]] = []
        for droplet_id in sorted(set(active_ids)):
            droplet = droplets_by_id.get(int(droplet_id))
            trajectory = self._execution_scene_trajectory(trajectories, int(droplet_id))
            fallback_position = getattr(droplet, "origin_corner", None) if droplet is not None else None
            position = self._execution_scene_position(trajectory, frame_index, fallback_position)
            if position is None:
                continue

            fallback_target = getattr(droplet, "target_corner", None) if droplet is not None else None
            target = self._execution_scene_target(trajectory, fallback_target) or position
            shape = sorted(
                [[int(row), int(col)] for row, col in (getattr(droplet, "shape", set()) or set())]
            ) if droplet is not None else [[0, 0]]
            if not shape:
                shape = [[0, 0]]

            cells = [[position[0] + offset[0], position[1] + offset[1]] for offset in shape]
            if get_droplet_positions is not None and droplet is not None:
                try:
                    cells = sorted(
                        [[int(row), int(col)] for row, col in get_droplet_positions(droplet, tuple(position))]
                    )
                except Exception:
                    pass

            result.append(
                {
                    "id": int(droplet_id),
                    "position": self.to_jsonable(position),
                    "origin": self.to_jsonable(fallback_position or position),
                    "target": self.to_jsonable(target),
                    "active": True,
                    "name": getattr(droplet, "name", "") if droplet is not None else "",
                    "description": getattr(droplet, "description", "") if droplet is not None else "",
                    "parent_ids": list(getattr(droplet, "parent_ids", [])) if droplet is not None else [],
                    "shape": self.to_jsonable(shape),
                    "shape_size": len(shape),
                    "cells": self.to_jsonable(cells),
                    "cells_truncated": False,
                    "bbox": self._execution_scene_bbox(cells),
                    "target_bbox": None,
                    "path_length": len(trajectory),
                }
            )
        if not include_droplet_cells:
            return result
        return self._apply_dynamic_linear_reservoir_cells(
            result,
            frame_matrix=frame_matrix,
            event_data=event_data,
        )

    def _execution_scene_frame_index(
        self,
        executor_status: Optional[Dict[str, Any]],
        frame_count: int,
    ) -> Optional[int]:
        if frame_count <= 0:
            return None
        status = executor_status if isinstance(executor_status, dict) else {}
        last_frame = status.get("last_frame") if isinstance(status.get("last_frame"), dict) else {}
        last_index = last_frame.get("index")
        if isinstance(last_index, (int, float)) and 0 <= int(last_index) < frame_count:
            return int(last_index)
        current = status.get("current_frame", 0)
        try:
            current_index = int(current)
        except Exception:
            current_index = 0
        return max(0, min(frame_count - 1, current_index))

    def _execution_scene_frame_source(
        self,
        executor: Any,
        executor_status: Optional[Dict[str, Any]],
        frames: List[Any],
        matrix_summary: Optional[Dict[str, Any]],
    ) -> Tuple[Optional[int], Any, str, Dict[str, Any]]:
        frame_count = len(frames)
        status = executor_status if isinstance(executor_status, dict) else {}
        applied = status.get("last_applied_frame") if isinstance(status.get("last_applied_frame"), dict) else {}
        applied_index = applied.get("index")
        applied_matrix = getattr(executor, "last_applied_frame_matrix", None) if executor is not None else None
        if applied_matrix is not None and isinstance(applied_index, (int, float)) and int(applied_index) >= 0:
            state_matches_executor = True
            if isinstance(matrix_summary, dict) and matrix_summary.get("error") is None:
                state_matches_executor = self._execution_scene_matrix_matches_summary(
                    applied_matrix,
                    matrix_summary,
                )
            diagnostics = {
                "state_matches_executor": bool(state_matches_executor),
                "state_mismatch": not bool(state_matches_executor),
            }
            return int(applied_index), applied_matrix, "executor_last_applied_frame", diagnostics

        # Before the executor has applied any frame, the only truthful matrix
        # state is the live hardware/runtime state. Do not show future planned
        # frames as if they had executed.
        if isinstance(matrix_summary, dict) and matrix_summary.get("error") is None:
            return None, None, "state", {
                "state_matches_executor": None,
                "state_mismatch": False,
            }

        frame_index = self._execution_scene_frame_index(executor_status, frame_count)
        if frame_index is not None and 0 <= frame_index < frame_count:
            return frame_index, frames[frame_index], "plan_frame_fallback", {
                "state_matches_executor": None,
                "state_mismatch": False,
            }
        return None, None, "none", {
            "state_matches_executor": None,
            "state_mismatch": False,
        }

    def _execution_scene_matrix_matches_summary(
        self,
        matrix: Any,
        summary: Dict[str, Any],
    ) -> bool:
        expected_hash = summary.get("active_mask_sha256")
        if not expected_hash:
            return True
        try:
            array = np.asarray(matrix)
            if array.ndim != 2:
                return False
            active_mask = array != 0
            contiguous = np.ascontiguousarray(active_mask.astype(np.uint8))
            return hashlib.sha256(contiguous.tobytes()).hexdigest() == expected_hash
        except Exception:
            return True

    def _execution_scene_droplets(
        self,
        advanced_drop: Any,
        plan: Any,
        frame_index: Optional[int],
        executed_frame: bool,
        max_path_points: int,
        max_droplet_cells: int,
        include_droplet_cells: bool,
        include_paths: bool,
        frame_matrix: Any = None,
        current_event: Any = None,
        droplet_snapshot: Any = None,
    ) -> List[Dict[str, Any]]:
        if not executed_frame or frame_index is None:
            return []

        droplets = droplet_snapshot if droplet_snapshot is not None else (getattr(advanced_drop, "droplets", None) or [])
        trajectories = getattr(plan, "droplet_trajectories", {}) or {}
        trajectory_ids = set()
        for raw_id, trajectory in trajectories.items():
            if not trajectory:
                continue
            try:
                trajectory_ids.add(int(raw_id))
            except Exception:
                continue
        active_by_frame = getattr(plan, "active_droplets_per_frame", []) or []
        has_active_frame = frame_index is not None and 0 <= frame_index < len(active_by_frame)
        active_ids = set()
        if has_active_frame:
            for item in active_by_frame[frame_index] or []:
                try:
                    active_ids.add(int(item))
                except Exception:
                    continue
            if not active_ids:
                return []
        targets_reached = getattr(plan, "targets_reached", {}) or {}

        try:
            from droplogic.utils.advanced_drop.common import get_droplet_positions
        except Exception:
            get_droplet_positions = None

        result = []
        for droplet in droplets:
            droplet_id = int(getattr(droplet, "id", len(result)))
            trajectory = self._execution_scene_trajectory(trajectories, droplet_id)
            if trajectory_ids and droplet_id not in trajectory_ids:
                continue
            if has_active_frame and droplet_id not in active_ids:
                continue
            position = self._execution_scene_position(
                trajectory,
                frame_index,
                getattr(droplet, "origin_corner", None),
            )
            target = self._execution_scene_target(
                trajectory,
                getattr(droplet, "target_corner", None),
            )
            shape = sorted(
                [[int(row), int(col)] for row, col in (getattr(droplet, "shape", set()) or set())]
            )
            cells = []
            cells_truncated = False
            bbox = None
            target_bbox = None
            if get_droplet_positions is not None and position is not None:
                try:
                    raw_cells = sorted(
                        [[int(row), int(col)] for row, col in get_droplet_positions(droplet, tuple(position))]
                    )
                    if include_droplet_cells:
                        limit = max(0, int(max_droplet_cells))
                        cells = raw_cells[:limit]
                        cells_truncated = len(raw_cells) > limit
                    bbox = self._execution_scene_bbox(raw_cells)
                except Exception:
                    cells = []
            if get_droplet_positions is not None and target is not None:
                try:
                    target_cells = sorted(
                        [[int(row), int(col)] for row, col in get_droplet_positions(droplet, tuple(target))]
                    )
                    target_bbox = self._execution_scene_bbox(target_cells)
                except Exception:
                    target_bbox = None

            at_target = bool(position is not None and target is not None and tuple(position) == tuple(target))
            planned_target_reached = bool(
                targets_reached.get(droplet_id) or targets_reached.get(str(droplet_id), False)
            )

            result.append(
                {
                    "id": droplet_id,
                    "position": self.to_jsonable(position),
                    "origin": self.to_jsonable(getattr(droplet, "origin_corner", None)),
                    "target": self.to_jsonable(target),
                    "active": True,
                    "at_target": at_target,
                    "target_reached": at_target,
                    "planned_target_reached": planned_target_reached,
                    "priority": self.to_jsonable(getattr(droplet, "priority", None)),
                    "vital_space": self.to_jsonable(getattr(droplet, "vital_space", None)),
                    "shape": shape,
                    "shape_size": len(shape),
                    "cells": cells,
                    "cells_truncated": cells_truncated,
                    "bbox": bbox,
                    "target_bbox": target_bbox,
                    "path": self._execution_scene_compact_path(trajectory, max_path_points=max_path_points)
                    if include_paths
                    else [],
                    "path_included": bool(include_paths),
                    "path_length": len(trajectory),
                }
            )
        event_data = (
            current_event[2]
            if isinstance(current_event, (list, tuple))
            and len(current_event) >= 3
            and isinstance(current_event[2], dict)
            else {}
        )
        return self._apply_dynamic_linear_reservoir_cells(
            result,
            frame_matrix=frame_matrix,
            event_data=event_data,
        )

    def _apply_dynamic_linear_reservoir_cells(
        self,
        droplets: List[Dict[str, Any]],
        frame_matrix: Any = None,
        event_data: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Use actual frame cells for linear extraction's shrinking reservoir."""
        if frame_matrix is None or not isinstance(event_data, dict):
            return droplets
        primitive = str(event_data.get("primitive") or "").lower()
        split_mode = str(event_data.get("split_mode") or event_data.get("mode") or "").lower()
        if split_mode != "linear" or "reservoir_extraction" not in primitive:
            return droplets
        try:
            reservoir_id = int(event_data.get("reservoir_droplet_id"))
        except Exception:
            return droplets

        active_cells = self._matrix_active_cells(frame_matrix)
        if not active_cells:
            return droplets

        sibling_cells = set()
        reservoir_index = None
        for index, droplet in enumerate(droplets):
            try:
                droplet_id = int(droplet.get("id"))
            except Exception:
                continue
            if droplet_id == reservoir_id:
                reservoir_index = index
                continue
            if droplet.get("active") is False:
                continue
            for cell in droplet.get("cells") or []:
                if isinstance(cell, (list, tuple)) and len(cell) >= 2:
                    try:
                        sibling_cells.add((int(cell[0]), int(cell[1])))
                    except Exception:
                        continue

        if reservoir_index is None:
            return droplets
        reservoir_cells = [
            cell for cell in active_cells if (int(cell[0]), int(cell[1])) not in sibling_cells
        ]
        if not reservoir_cells:
            return droplets

        result = [dict(droplet) for droplet in droplets]
        reservoir = dict(result[reservoir_index])
        reservoir["cells"] = self.to_jsonable(reservoir_cells)
        reservoir["cells_truncated"] = False
        reservoir["bbox"] = self._execution_scene_bbox(reservoir_cells)
        reservoir["shape_size"] = len(reservoir_cells)
        reservoir["dynamic_shape"] = True
        result[reservoir_index] = reservoir
        return result

    def _matrix_active_cells(self, matrix: Any) -> List[List[int]]:
        try:
            array = np.asarray(matrix)
            if array.ndim != 2:
                return []
            positions = np.argwhere(array != 0)
            return [[int(row), int(col)] for row, col in positions]
        except Exception:
            return []

    def _execution_scene_action_paths(
        self,
        plan: Any,
        max_path_points: int = 256,
    ) -> List[Dict[str, Any]]:
        if plan is None:
            return []
        events = list(getattr(plan, "events", []) or [])
        trajectories = getattr(plan, "droplet_trajectories", {}) or {}

        frame_count = len(getattr(plan, "frames", []) or [])
        if frame_count <= 0:
            try:
                frame_count = max(len(list(trajectory or [])) for trajectory in trajectories.values())
            except ValueError:
                frame_count = 0
        event_ids_by_frame = list(getattr(plan, "event_id_per_frame", []) or [])
        event_span_index = self._execution_scene_event_span_index(event_ids_by_frame)
        trajectory_rows = []
        for raw_id, trajectory in trajectories.items():
            try:
                droplet_id = int(raw_id)
            except Exception:
                continue
            trajectory_rows.append((droplet_id, list(trajectory or [])))
        actions: List[Dict[str, Any]] = []

        for index, event in enumerate(events):
            if not isinstance(event, (list, tuple)) or len(event) < 2:
                continue
            try:
                event_frame = int(event[0])
            except Exception:
                event_frame = 0
            event_type = str(event[1] or "action")
            data = event[2] if len(event) >= 3 and isinstance(event[2], dict) else {}
            event_id = data.get("event_id")
            span = self._execution_scene_event_span(
                data=data,
                event_frame=event_frame,
                event_id=event_id,
                event_ids_by_frame=event_ids_by_frame,
                frame_count=frame_count,
                event_span_index=event_span_index,
            )
            if span is None:
                continue
            start, end = span
            mentioned_droplets = set(self._execution_scene_event_droplet_ids(data))
            paths = []

            for droplet_id, trajectory in trajectory_rows:
                segment = self._execution_scene_trajectory_segment(
                    trajectory,
                    start,
                    end,
                )
                path = self._execution_scene_compact_path(
                    segment,
                    max_path_points=max_path_points,
                )
                if not path:
                    continue
                moving = len(path) > 1
                if not moving and droplet_id not in mentioned_droplets:
                    continue
                mentioned_droplets.add(droplet_id)
                paths.append(
                    {
                        "key": f"{event_id if event_id is not None else index}:{droplet_id}",
                        "droplet_id": droplet_id,
                        "path": path,
                        "path_length": len(segment),
                        "start": path[0],
                        "end": path[-1],
                    }
                )

            action_id = str(event_id) if event_id is not None else f"{index + 1}:{event_type}:{start}-{end}"
            actions.append(
                {
                    "id": action_id,
                    "event_id": self.to_jsonable(event_id),
                    "index": index,
                    "type": event_type,
                    "label": f"{index + 1}. {event_type}",
                    "frame_span": [start, end],
                    "frame_count": end - start + 1,
                    "droplet_ids": sorted(mentioned_droplets),
                    "paths": paths,
                    "data": self._execution_scene_compact_event_data(data),
                }
            )

        if actions:
            return actions

        fallback = self._execution_scene_trajectory_actions(
            trajectories,
            frame_count=frame_count,
            max_path_points=max_path_points,
        )
        return fallback or actions

    def _execution_scene_has_moving_action(self, actions: List[Dict[str, Any]]) -> bool:
        for action in actions:
            for path_info in action.get("paths") or []:
                if len(self._execution_scene_distinct_points(path_info.get("path"))) > 1:
                    return True
        return False

    def _execution_scene_trajectory_actions(
        self,
        trajectories: Dict[Any, Any],
        frame_count: int,
        max_path_points: int = 256,
    ) -> List[Dict[str, Any]]:
        paths = []
        droplet_ids = []
        for raw_id, trajectory in trajectories.items():
            try:
                droplet_id = int(raw_id)
            except Exception:
                continue
            full_trajectory = list(trajectory or [])
            path = self._execution_scene_compact_path(
                full_trajectory,
                max_path_points=max_path_points,
            )
            if len(self._execution_scene_distinct_points(path)) <= 1:
                continue
            droplet_ids.append(droplet_id)
            paths.append(
                {
                    "key": f"trajectory:{droplet_id}",
                    "droplet_id": droplet_id,
                    "path": path,
                    "path_length": len(full_trajectory),
                    "start": path[0],
                    "end": path[-1],
                    "synthetic": True,
                }
            )

        if not paths:
            return []
        end_frame = max(0, frame_count - 1)
        return [
            {
                "id": "planned-trajectories",
                "event_id": None,
                "index": None,
                "type": "trajectory",
                "label": "Planned trajectories",
                "frame_span": [0, end_frame],
                "frame_count": end_frame + 1,
                "droplet_ids": sorted(droplet_ids),
                "paths": paths,
                "data": {"synthetic": True, "source": "droplet_trajectories"},
            }
        ]

    def _execution_scene_distinct_points(self, path: Any) -> List[List[int]]:
        points = []
        previous = None
        for item in path or []:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            try:
                point = [int(item[0]), int(item[1])]
            except Exception:
                continue
            if previous == point:
                continue
            points.append(point)
            previous = point
        return points

    def _execution_scene_event_span(
        self,
        data: Dict[str, Any],
        event_frame: int,
        event_id: Any,
        event_ids_by_frame: List[Any],
        frame_count: int,
        event_span_index: Optional[Dict[str, Tuple[int, int]]] = None,
    ) -> Optional[Tuple[int, int]]:
        frame_span = data.get("frame_span") if isinstance(data, dict) else None
        if isinstance(frame_span, (list, tuple)) and len(frame_span) >= 2:
            try:
                start = int(frame_span[0])
                end = int(frame_span[1])
                return self._clamp_execution_scene_span(start, end, frame_count)
            except Exception:
                pass

        if event_id is not None and event_ids_by_frame:
            if event_span_index is not None:
                span = event_span_index.get(str(event_id))
                if span is not None:
                    return self._clamp_execution_scene_span(*span, frame_count)
            else:
                matches = [
                    index
                    for index, item in enumerate(event_ids_by_frame)
                    if item == event_id or str(item) == str(event_id)
                ]
                if matches:
                    return self._clamp_execution_scene_span(min(matches), max(matches), frame_count)

        return self._clamp_execution_scene_span(event_frame, event_frame, frame_count)

    @staticmethod
    def _execution_scene_event_span_index(event_ids_by_frame: List[Any]) -> Dict[str, Tuple[int, int]]:
        spans: Dict[str, Tuple[int, int]] = {}
        for index, event_id in enumerate(event_ids_by_frame):
            key = str(event_id)
            first = spans[key][0] if key in spans else index
            spans[key] = (first, index)
        return spans

    def _clamp_execution_scene_span(
        self,
        start: int,
        end: int,
        frame_count: int,
    ) -> Optional[Tuple[int, int]]:
        if frame_count <= 0:
            return None
        lo = max(0, min(int(start), int(end)))
        hi = min(frame_count - 1, max(int(start), int(end)))
        if lo > hi:
            return None
        return lo, hi

    def _execution_scene_trajectory_segment(
        self,
        trajectory: List[Any],
        start: int,
        end: int,
    ) -> List[Any]:
        if not trajectory:
            return []
        lo = max(0, min(len(trajectory) - 1, int(start)))
        hi = max(0, min(len(trajectory) - 1, int(end)))
        if lo > hi:
            lo, hi = hi, lo
        return trajectory[lo : hi + 1]

    def _execution_scene_event_droplet_ids(self, value: Any, key: str = "") -> List[int]:
        found: List[int] = []
        key_mentions_droplet = "droplet" in str(key).lower()
        if key_mentions_droplet and isinstance(value, (int, float, str)):
            try:
                found.append(int(value))
            except Exception:
                pass
        elif isinstance(value, dict):
            for child_key, child_value in value.items():
                found.extend(self._execution_scene_event_droplet_ids(child_value, str(child_key)))
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                found.extend(self._execution_scene_event_droplet_ids(item, key))
        return sorted(set(found))

    def _execution_scene_compact_event_data(self, data: Dict[str, Any]) -> Dict[str, Any]:
        compact: Dict[str, Any] = {}
        for key, value in (data or {}).items():
            if key in {"event_id", "frame_span"}:
                continue
            if isinstance(value, (str, int, float, bool)) or value is None:
                compact[str(key)] = value
            elif isinstance(value, (list, tuple, set)) and len(value) <= 16:
                compact[str(key)] = self.to_jsonable(value)
            elif isinstance(value, dict) and len(value) <= 12:
                compact[str(key)] = self.to_jsonable(value)
            else:
                compact[str(key)] = {
                    "type": type(value).__name__,
                    "omitted": True,
                }
        return compact

    def _execution_scene_trajectory(self, trajectories: Dict[Any, Any], droplet_id: int) -> List[Any]:
        trajectory = trajectories.get(droplet_id)
        if trajectory is None:
            trajectory = trajectories.get(str(droplet_id))
        return list(trajectory or [])

    def _execution_scene_position(
        self,
        trajectory: List[Any],
        frame_index: Optional[int],
        fallback: Any,
    ) -> Optional[List[int]]:
        value = None
        if trajectory and frame_index is not None:
            value = trajectory[max(0, min(len(trajectory) - 1, int(frame_index)))]
        if value is None:
            value = fallback
        if value is None:
            return None
        items = list(value)
        if len(items) < 2:
            return None
        return [int(items[0]), int(items[1])]

    def _execution_scene_target(
        self,
        trajectory: List[Any],
        fallback: Any,
    ) -> Optional[List[int]]:
        if trajectory:
            return self._execution_scene_position(
                trajectory,
                len(trajectory) - 1,
                fallback,
            )
        return self._execution_scene_position([], None, fallback)

    def _execution_scene_bbox(self, cells: List[List[int]]) -> Optional[Dict[str, int]]:
        if not cells:
            return None
        rows = [int(cell[0]) for cell in cells]
        cols = [int(cell[1]) for cell in cells]
        return {
            "row_min": min(rows),
            "row_max": max(rows),
            "col_min": min(cols),
            "col_max": max(cols),
        }

    def _execution_scene_compact_path(
        self,
        trajectory: List[Any],
        max_path_points: int = 256,
    ) -> List[List[int]]:
        points = []
        previous = None
        for item in trajectory:
            if item is None:
                continue
            values = list(item)
            if len(values) < 2:
                continue
            point = [int(values[0]), int(values[1])]
            if point != previous:
                points.append(point)
                previous = point
        limit = max(2, int(max_path_points or 256))
        if len(points) <= limit:
            return points
        if limit <= 2:
            return [points[0], points[-1]]
        keep = [points[0]]
        interior_count = limit - 2
        stride = max(1, int(np.ceil((len(points) - 2) / interior_count)))
        keep.extend(points[1:-1:stride][:interior_count])
        keep.append(points[-1])
        return keep

    def _execution_scene_current_event(self, plan: Any, frame_index: Optional[int]) -> Optional[Any]:
        if plan is None or frame_index is None:
            return None
        event_id_per_frame = getattr(plan, "event_id_per_frame", []) or []
        event_id = None
        if 0 <= frame_index < len(event_id_per_frame):
            event_id = event_id_per_frame[frame_index]
        events = getattr(plan, "events", []) or []
        if event_id is not None:
            for event in events:
                data = event[2] if len(event) >= 3 else {}
                if isinstance(data, dict) and data.get("event_id") == event_id:
                    return self.to_jsonable(event)
        for event in events:
            if not event:
                continue
            try:
                event_frame = int(event[0])
            except Exception:
                continue
            data = event[2] if len(event) >= 3 else {}
            frame_span = data.get("frame_span") if isinstance(data, dict) else None
            if isinstance(frame_span, (list, tuple)) and len(frame_span) >= 2:
                if int(frame_span[0]) <= frame_index <= int(frame_span[1]):
                    return self.to_jsonable(event)
            if event_frame == frame_index:
                return self.to_jsonable(event)
        return None

    @staticmethod
    def _dashboard_scene_publish_key(scene: Any, output_path: str) -> Optional[Tuple[Any, ...]]:
        if not isinstance(scene, dict) or not scene.get("available") or not scene.get("revision"):
            return None
        frame = scene.get("frame") if isinstance(scene.get("frame"), dict) else {}
        executor = scene.get("executor") if isinstance(scene.get("executor"), dict) else {}
        timeline = scene.get("timeline") if isinstance(scene.get("timeline"), dict) else {}
        control = timeline.get("control") if isinstance(timeline.get("control"), dict) else {}
        return (
            output_path,
            scene.get("session_id"),
            scene.get("revision"),
            scene.get("dashboard_state_captured_at"),
            frame.get("source"),
            frame.get("index"),
            executor.get("current_frame"),
            executor.get("frames_executed"),
            executor.get("is_executing"),
            control.get("paused"),
            control.get("paused_at"),
            len(control.get("intervals") or []),
        )

    def write_dashboard_scene_snapshot(self) -> None:
        """Publish the latest dashboard scene file as live UI transport."""
        path = (self.dashboard_scene_path or "").strip()
        if not path:
            return
        output_path = os.path.abspath(os.path.expandvars(os.path.expanduser(path)))
        with self._dashboard_scene_write_lock:
            temp_path = ""
            try:
                scene = self.dashboard_scene()
            except Exception:
                scene = {
                    "available": False,
                    "reason": "scene_snapshot_error",
                    "updated_at": time.time(),
                }
            publish_key = self._dashboard_scene_publish_key(scene, output_path)
            if (
                publish_key is not None
                and publish_key == self._dashboard_scene_last_publish_key
                and time.monotonic() - self._dashboard_scene_last_published_at < 2.0
                and os.path.isfile(output_path)
            ):
                return
            try:
                output_dir = os.path.dirname(output_path)
                if output_dir:
                    os.makedirs(output_dir, exist_ok=True)
                fd, temp_path = tempfile.mkstemp(
                    prefix=f"{os.path.basename(output_path)}.{os.getpid()}.",
                    suffix=".tmp",
                    dir=output_dir or None,
                    text=True,
                )
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(
                        self.to_jsonable(scene),
                        handle,
                        ensure_ascii=True,
                        separators=(",", ":"),
                    )
                    handle.flush()
                os.replace(temp_path, output_path)
                self._dashboard_scene_last_publish_key = publish_key
                self._dashboard_scene_last_published_at = time.monotonic()
            except Exception:
                if temp_path:
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

    def save_protocol(self, output_path: str) -> Dict[str, Any]:
        """Save the current plan and droplets to a pickle protocol file."""
        advanced_drop = self.require_advanced_drop()
        from droplogic.output_paths import output_path as resolve_output
        output_path = str(resolve_output("plans", output_path))
        output_dir = os.path.dirname(output_path)
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)

        payload = {
            "plan": advanced_drop.plan,
            "droplets": list(advanced_drop.droplets),
        }
        with open(output_path, "wb") as handle:
            pickle.dump(payload, handle)

        return {
            "path": output_path,
            "droplets": self._compact_droplet_result(
                advanced_drop.droplets.get_droplets_summary()
            ),
            "plan": self._compact_plan_result(advanced_drop.plan),
        }

    # ---------------------------------------------------------------------
    # Unsafe/system tools

    def set_system_state(self, path: str, value: Any) -> Dict[str, Any]:
        """Set a DropSystem state path. Disabled unless unsafe tools are enabled."""
        if not self.allow_unsafe_tools:
            raise DropLogicMCPError(
                "set_system_state is disabled. Restart with --allow-unsafe-tools "
                "if you intentionally want raw state writes."
            )
        system = self.require_system()
        result = system.update_state(path, value)
        return self.to_jsonable(result)

    def emergency_stop(self, deactivate_electrodes: bool = True) -> Dict[str, Any]:
        """Stop execution, clear hardware queues and optionally deactivate electrodes."""
        system = self.require_system()
        with self._lock:
            advanced_drop = getattr(system, "advanced_drop", None)
            executor = getattr(advanced_drop, "executor", None) if advanced_drop else None
            if executor is not None:
                executor.stop()

            if hasattr(system, "emergency_stop"):
                system.emergency_stop()

            deactivated = False
            if deactivate_electrodes:
                try:
                    electrode_config = system.state.get("electrode_matrix", {})
                    rows = int(electrode_config.get("rows", 128))
                    columns = int(electrode_config.get("columns", 128))
                    zeros = np.zeros((rows, columns), dtype=int).tolist()
                    system.update_state("electrode_matrix.matrix", zeros)
                    deactivated = True
                except Exception:
                    deactivated = False

            return {
                "stopped": True,
                "deactivated_electrodes": deactivated,
                "status": self.status(),
            }

    # ---------------------------------------------------------------------
    # Internals and serialization

    def _record_error(self, context: str, exc: Exception) -> None:
        self.last_error = {
            "timestamp": time.time(),
            "context": context,
            "type": type(exc).__name__,
            "message": str(exc),
        }

    def _real_hardware_lock_key(self, system_key: str) -> Optional[str]:
        name = (system_key or "").lower()
        if name in {"boxmini", "box_mini", "box_mini1"}:
            return "boxmini"
        if name == "dmlite":
            return "dmlite"
        return None

    def _acquire_real_hardware_lock(self, system_key: str) -> None:
        """Prevent multiple MCP runtimes from owning the same real hardware."""
        hardware_key = self._real_hardware_lock_key(system_key)
        if hardware_key is None:
            return
        if self._real_hardware_lock_handle is not None:
            return

        lock_path = os.path.join(tempfile.gettempdir(), f"droplogic_mcp_{hardware_key}.lock")
        if not os.path.exists(lock_path):
            open(lock_path, "w", encoding="utf-8").close()
        handle = open(lock_path, "r+", encoding="utf-8")
        try:
            if os.name == "nt":
                import msvcrt

                if os.path.getsize(lock_path) == 0:
                    handle.seek(0)
                    handle.write(" ")
                    handle.flush()
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise DropLogicMCPError(
                        f"Another DropLogic MCP runtime already owns {hardware_key}. "
                        "Close the old Claude/MCP session before loading real hardware again."
                    ) from exc
            else:
                import fcntl

                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise DropLogicMCPError(
                        f"Another DropLogic MCP runtime already owns {hardware_key}. "
                        "Close the old Claude/MCP session before loading real hardware again."
                    ) from exc

            handle.seek(0)
            handle.truncate()
            handle.write(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "session_id": self.session_id,
                        "hardware": hardware_key,
                        "acquired_at": time.time(),
                    }
                )
            )
            handle.flush()
            self._real_hardware_lock_handle = handle
            self._real_hardware_lock_path = lock_path
            self._real_hardware_lock_system = hardware_key
        except Exception:
            try:
                handle.close()
            except Exception:
                pass
            raise

    def _release_real_hardware_lock(self) -> None:
        handle = self._real_hardware_lock_handle
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                handle.close()
            except Exception:
                pass
            self._real_hardware_lock_handle = None
            self._real_hardware_lock_path = None
            self._real_hardware_lock_system = None

    def _wait_or_report_busy(
        self,
        module_key: str,
        wait_if_busy: bool = False,
        timeout_seconds: float = 0.0,
        poll_interval: float = 0.1,
    ) -> Optional[Dict[str, Any]]:
        status = self._module_busy_status(module_key)
        if not status["busy"]:
            return None

        if wait_if_busy:
            wait_result = self.wait_for_module_free(
                module_key,
                timeout_seconds=timeout_seconds,
                poll_interval=poll_interval,
            )
            if wait_result.get("ok"):
                return None
            return {
                "timed_out": True,
                "status": wait_result.get("status", status),
            }

        return {
            "timed_out": False,
            "status": status,
        }

    def _module_busy_status(self, module_key: str) -> Dict[str, Any]:
        system = self.require_system()
        module_instance = getattr(system, module_key, None)
        reasons = []

        if module_instance is None and not self._module_logically_available(module_key):
            return {
                "available": False,
                "busy": False,
                "reasons": ["module is not available on the loaded system"],
                "queue": self._hardware_queue_summary(),
                "executor_active": self._executor_active(),
            }

        if module_key in self.EXECUTOR_OWNED_MODULES and self._executor_active():
            reasons.append("PlanExecutor is actively executing frames")

        queue_summary = self._hardware_queue_summary()
        if queue_summary["pending_commands"] > 0:
            reasons.append(
                f"hardware command queue has {queue_summary['pending_commands']} pending command(s)"
            )

        if module_key == "xy_stage":
            stage_reason = self._stage_motion_busy(module_instance)
            if stage_reason:
                reasons.append(stage_reason)

        if module_key in {"camera", "microscope"} and self._streamer_running():
            reasons.append("StreamerVisualizer is running and may be reading live frames")

        lock_reason = self._probe_lock_busy(module_key)
        if lock_reason:
            reasons.append(lock_reason)

        return {
            "available": module_instance is not None or self._module_logically_available(module_key),
            "busy": bool(reasons),
            "reasons": reasons,
            "queue": queue_summary,
            "executor_active": self._executor_active(),
        }

    def _module_logically_available(self, module_key: str) -> bool:
        system = self.system
        if system is None:
            return False

        if module_key == "electrode_matrix":
            state = getattr(system, "state", {})
            return (
                isinstance(state, dict)
                and "electrode_matrix" in state
            ) or hasattr(system, "_electrode_lock") or hasattr(system, "_electrode_matrix_lock")

        if module_key == "xy_stage":
            return hasattr(system, "xy_stage") and getattr(system, "xy_stage") is not None

        return False

    def _executor_active(self) -> bool:
        system = self.system
        if system is None or not hasattr(system, "advanced_drop"):
            return False
        executor = getattr(system.advanced_drop, "executor", None)
        if executor is None:
            return False
        try:
            status = executor.status()
            return bool(status.get("is_executing"))
        except Exception:
            return False

    def _hardware_queue_summary(self) -> Dict[str, Any]:
        system = self.system
        if system is None or not hasattr(system, "get_queue_status"):
            return {"pending_commands": 0, "queues": {}, "last_command_errors": []}

        try:
            queues = system.get_queue_status()
        except Exception:
            return {"pending_commands": 0, "queues": {}, "last_command_errors": []}

        pending = 0
        last_command_errors = []
        for item in queues.values():
            try:
                pending += int(item.get("unfinished_tasks", item.get("queue_size", 0)) or 0)
            except Exception:
                pass
            if isinstance(item, dict) and item.get("last_command_error"):
                last_command_errors.append(item["last_command_error"])
        return {
            "pending_commands": pending,
            "queues": self.to_jsonable(queues),
            "last_command_errors": self.to_jsonable(last_command_errors),
        }

    def _wait_for_hardware_queue_empty(
        self,
        timeout_seconds: float = 10.0,
        poll_interval: float = 0.05,
    ) -> Dict[str, Any]:
        deadline = time.monotonic() + max(0.0, float(timeout_seconds))
        wait_started_at = time.time()
        poll_interval = max(0.01, float(poll_interval))
        last_summary = self._hardware_queue_summary()

        while True:
            pending = int(last_summary.get("pending_commands", 0) or 0)
            if pending <= 0:
                last_command_errors = [
                    error for error in last_summary.get("last_command_errors", [])
                    if error.get("processed_at") is None
                    or float(error.get("processed_at")) >= wait_started_at
                ]
                if last_command_errors:
                    return {
                        "ok": False,
                        "timed_out": False,
                        "pending_commands": 0,
                        "hardware_errors": last_command_errors,
                        "queues": last_summary.get("queues", {}),
                    }
                return {
                    "ok": True,
                    "timed_out": False,
                    "pending_commands": 0,
                    "queues": last_summary.get("queues", {}),
                }

            if time.monotonic() >= deadline:
                return {
                    "ok": False,
                    "timed_out": True,
                    "pending_commands": pending,
                    "queues": last_summary.get("queues", {}),
                }

            time.sleep(poll_interval)
            last_summary = self._hardware_queue_summary()

    def _stage_motion_busy(self, module_instance) -> Optional[str]:
        if module_instance is None or not hasattr(module_instance, "is_motion_complete"):
            return None

        busy_axes = []
        for axis in ("X", "Y", "Z"):
            try:
                if not bool(module_instance.is_motion_complete(axis)):
                    busy_axes.append(axis)
            except Exception:
                continue
        if busy_axes:
            return f"XY stage motion is not complete on axis/axes: {', '.join(busy_axes)}"
        return None

    def _streamer_running(self) -> bool:
        system = self.system
        if system is None:
            return False
        try:
            streamer = self._get_visualizer_instance(system, "streamer")
        except Exception:
            return False
        if streamer is None or not hasattr(streamer, "is_running"):
            return False
        try:
            return bool(streamer.is_running())
        except Exception:
            return False

    def _probe_lock_busy(self, module_key: str) -> Optional[str]:
        system = self.system
        if system is None:
            return None

        lock_names_by_module = {
            "electrode_matrix": ("_electrode_matrix_lock", "_electrode_lock"),
            "xy_stage": ("_xy_stage_lock",),
        }
        for lock_name in lock_names_by_module.get(module_key, ()):
            lock = getattr(system, lock_name, None)
            if lock is None or not hasattr(lock, "acquire"):
                continue

            acquired = lock.acquire(blocking=False)
            if acquired:
                try:
                    lock.release()
                except Exception:
                    pass
            else:
                return f"internal {lock_name} is currently held"

        return None

    def _describe_methods(
        self,
        instance,
        method_names,
        unsafe_pairs=None,
        module_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        if instance is None:
            return {}

        unsafe_pairs = unsafe_pairs or set()
        methods = {}
        for method_name in sorted(method_names):
            func = getattr(instance, method_name, None)
            if func is None:
                continue
            try:
                signature = str(inspect.signature(func))
            except Exception:
                signature = "(...)"
            unsafe = (
                module_name is not None
                and (module_name, method_name) in unsafe_pairs
            )
            methods[method_name] = {
                "signature": signature,
                "doc": inspect.getdoc(func) or "",
                "requires_allow_unsafe_tools": bool(unsafe),
            }
        return methods

    def _normalize_visualizer_name(self, visualizer: str) -> str:
        name = (visualizer or "matrix").lower()
        if name in {"matrix", "electrode_matrix"}:
            return "matrix"
        if name in {"streamer", "stream", "camera"}:
            return "streamer"
        raise DropLogicMCPError("visualizer must be matrix or streamer.")

    def _normalize_streamer_source(self, source: str) -> str:
        name = (source or "microscope").strip().lower()
        if name in {"microscope", "scope", "micro"}:
            return "microscope"
        if name in {"camera", "cam"}:
            return "camera"
        raise DropLogicMCPError("streamer_source/source must be microscope or camera.")

    def _normalize_execution_view_mode(self, mode: str) -> str:
        name = (mode or "follow_droplets").strip().lower()
        if name in {"follow", "follow_droplets", "track", "track_droplets", "droplet_tracking"}:
            return "follow_droplets"
        if name in {"whole_chip_camera", "camera_overview", "overview", "whole_chip"}:
            return "whole_chip_camera"
        if name in {"fixed", "fixed_stage"}:
            return "fixed_stage"
        raise DropLogicMCPError(
            "execution_view_mode/mode must be follow_droplets, whole_chip_camera, or fixed_stage."
        )

    def _resolve_execution_view_mode(
        self,
        mode: Optional[str],
        fixed_stage_position: Optional[Any] = None,
    ) -> Tuple[str, Optional[Any]]:
        requested = str(mode or "").strip().lower()
        if requested and requested not in {"auto", "current", "preserve"}:
            return self._normalize_execution_view_mode(requested), fixed_stage_position

        try:
            status = self.require_executor().status()
        except Exception:
            return "follow_droplets", fixed_stage_position

        tracking_mode = str(status.get("stage_tracking_mode") or "").strip().lower()
        if tracking_mode != "fixed_stage":
            return "follow_droplets", fixed_stage_position

        current_fixed = fixed_stage_position or status.get("fixed_stage_position")
        if current_fixed is None:
            return "follow_droplets", fixed_stage_position

        try:
            whole_chip_position = self._get_named_preset("imaging", "whole_chip_camera").get("position")
            if self._stage_positions_close(
                self._normalize_stage_position(current_fixed),
                self._normalize_stage_position(whole_chip_position),
                tolerance_steps=250,
            ):
                return "whole_chip_camera", current_fixed
        except Exception:
            pass
        return "fixed_stage", current_fixed

    def _executor_stage_mode_for_view(
        self,
        view_mode: str,
        fixed_stage_position: Optional[Any] = None,
    ):
        if view_mode == "follow_droplets":
            return "follow_droplets", None
        if view_mode == "whole_chip_camera":
            preset = self._get_named_preset("imaging", "whole_chip_camera")
            return "fixed_stage", self._normalize_stage_position(
                fixed_stage_position or preset.get("position")
            )
        return "fixed_stage", self._normalize_stage_position(fixed_stage_position)

    def _get_named_preset(self, *keys: str) -> Dict[str, Any]:
        state = getattr(self.require_system(), "state", {}) or {}
        current = state.get("presets", {})
        for key in keys:
            if not isinstance(current, dict) or key not in current:
                dotted = ".".join(("presets",) + keys)
                raise DropLogicMCPError(f"Missing config preset: {dotted}")
            current = current[key]
        if not isinstance(current, dict):
            dotted = ".".join(("presets",) + keys)
            raise DropLogicMCPError(f"Config preset is not an object: {dotted}")
        return dict(current)

    def _get_stage_move_preset(self, preset: str) -> Dict[str, Any]:
        name = str(preset or "").strip().lower().replace("/", ".")
        aliases = {
            "inject": "stage.manual_injection",
            "injection": "stage.manual_injection",
            "load": "stage.manual_injection",
            "loading": "stage.manual_injection",
            "manual_injection": "stage.manual_injection",
            "manual-injection": "stage.manual_injection",
            "manual injection": "stage.manual_injection",
            "camera_overview": "imaging.whole_chip_camera",
            "overview": "imaging.whole_chip_camera",
            "whole_chip": "imaging.whole_chip_camera",
            "whole_chip_camera": "imaging.whole_chip_camera",
            "whole-chip-camera": "imaging.whole_chip_camera",
        }
        dotted = aliases.get(name, name)
        if dotted.startswith("presets."):
            dotted = dotted[len("presets."):]
        parts = [part for part in dotted.split(".") if part]
        if len(parts) == 1:
            # Stage presets are the common case for direct movement.
            parts = ["stage", parts[0]]
        if len(parts) != 2 or parts[0] not in {"stage", "imaging"}:
            raise DropLogicMCPError(
                "Stage preset must be a known preset such as manual_injection, "
                "stage.manual_injection, whole_chip_camera, or imaging.whole_chip_camera."
            )
        preset_data = self._get_named_preset(parts[0], parts[1])
        if not isinstance(preset_data.get("position"), dict):
            raise DropLogicMCPError(f"Preset '{preset}' does not define a stage position.")
        return preset_data

    def _configure_stage_preset_execution_view(
        self,
        resolved_preset: Optional[Dict[str, Any]],
        target_position: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(resolved_preset, dict):
            return None
        streamer_source = str(resolved_preset.get("streamer_source") or "").strip().lower()
        if streamer_source != "camera":
            return None

        system = self.require_system()
        position = self._normalize_stage_position(
            resolved_preset.get("position") or target_position
        )
        actions = []
        try:
            actions.append(
                {
                    "set_streamer_source": self.set_streamer_source(
                        source=streamer_source,
                        electrode_overlay=False,
                        bring_to_front=False,
                    )
                }
            )
        except DropLogicMCPError as exc:
            actions.append({"set_streamer_source": {"ok": False, "error": str(exc)}})

        actions.extend(self._apply_whole_chip_camera_preset(system, resolved_preset))

        executor_status = None
        try:
            executor = self.require_executor()
            executor.configure_stage_tracking(
                "fixed_stage",
                fixed_stage_position=position,
                move_now=False,
            )
            executor_status = self.to_jsonable(executor.status())
        except Exception as exc:
            actions.append({"configure_stage_tracking": {"ok": False, "error": str(exc)}})

        return {
            "ok": self._actions_ok(actions),
            "mode": "whole_chip_camera",
            "stage_tracking_mode": "fixed_stage",
            "fixed_stage_position": position,
            "actions": self._compact_hardware_actions(actions),
            "executor_status": self._compact_executor_status(executor_status),
            "visualizers": self._compact_visualizer_status(self.visualizer_status()),
        }

    def _normalize_stage_axis_update(self, position: Any) -> Dict[str, int]:
        if position is None:
            raise DropLogicMCPError("move_stage requires either position or preset.")
        if isinstance(position, dict):
            normalized = {}
            for key, value in position.items():
                axis = str(key).upper()
                if axis not in {"X", "Y", "Z"}:
                    raise DropLogicMCPError(
                        "Stage position keys must be X, Y, and/or Z."
                    )
                normalized[axis] = int(round(float(value)))
            if not normalized:
                raise DropLogicMCPError("Stage position cannot be empty.")
            return normalized
        if isinstance(position, (list, tuple)) and len(position) >= 3:
            return {
                "X": int(round(float(position[0]))),
                "Y": int(round(float(position[1]))),
                "Z": int(round(float(position[2]))),
            }
        raise DropLogicMCPError(
            "Stage position must be a dict with X/Y/Z axes or a 3-item list."
        )

    def _normalize_stage_position(self, position: Any) -> Dict[str, int]:
        if position is None:
            raise DropLogicMCPError("fixed_stage_position/position is required.")
        if isinstance(position, dict):
            return {
                "X": int(round(float(position["X"]))),
                "Y": int(round(float(position["Y"]))),
                "Z": int(round(float(position["Z"]))),
            }
        if isinstance(position, (list, tuple)) and len(position) >= 3:
            return {
                "X": int(round(float(position[0]))),
                "Y": int(round(float(position[1]))),
                "Z": int(round(float(position[2]))),
            }
        raise DropLogicMCPError("Stage position must be a dict with X/Y/Z or a 3-item list.")

    def _actions_ok(self, actions: List[Dict[str, Any]]) -> bool:
        for action in actions:
            if not isinstance(action, dict):
                continue
            for value in action.values():
                if isinstance(value, dict) and value.get("ok") is False:
                    return False
                if isinstance(value, dict) and value.get("success") is False:
                    return False
                if isinstance(value, dict):
                    result = value.get("result")
                    if isinstance(result, dict) and result.get("success") is False:
                        return False
            if action.get("ok") is False or action.get("success") is False:
                return False
            result = action.get("result")
            if isinstance(result, dict) and result.get("success") is False:
                return False
        return True

    def _execution_view_ready_status(
        self,
        view_mode: str,
        view_result: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        if view_result is None:
            return {"ready": True, "reason": None}
        if not view_result.get("ok", False):
            return {
                "ready": False,
                "reason": "view_prepare_failed",
                "view_mode": view_mode,
                "view_result": self.to_jsonable(view_result),
            }

        if view_mode == "follow_droplets":
            return {"ready": True, "reason": None, "view_mode": view_mode}

        move_result = None
        for action in view_result.get("actions", []) or []:
            if isinstance(action, dict) and isinstance(action.get("move_stage"), dict):
                move_result = action["move_stage"]
                break

        if move_result is None:
            return {
                "ready": False,
                "reason": "missing_fixed_stage_move",
                "view_mode": view_mode,
                "view_result": self.to_jsonable(view_result),
            }
        if not move_result.get("ok", False) or not move_result.get("motion_complete", False):
            return {
                "ready": False,
                "reason": "fixed_stage_move_incomplete",
                "view_mode": view_mode,
                "move_stage": self.to_jsonable(move_result),
            }

        target = move_result.get("target_position") or move_result.get("position")
        actual = move_result.get("actual_position")
        if actual is not None and not self._stage_positions_close(target, actual):
            return {
                "ready": False,
                "reason": "fixed_stage_target_not_reached",
                "view_mode": view_mode,
                "target_position": target,
                "actual_position": actual,
                "move_stage": self.to_jsonable(move_result),
            }
        return {
            "ready": True,
            "reason": None,
            "view_mode": view_mode,
            "move_stage": self.to_jsonable(move_result),
        }

    def _stage_positions_close(
        self,
        target: Optional[Dict[str, Any]],
        actual: Optional[Dict[str, Any]],
        tolerance_steps: int = 100,
    ) -> bool:
        if target is None or actual is None:
            return True
        try:
            for axis in ("X", "Y", "Z"):
                if axis not in target or axis not in actual:
                    continue
                if abs(int(actual[axis]) - int(target[axis])) > int(tolerance_steps):
                    return False
            return True
        except Exception:
            return True

    def _apply_whole_chip_camera_preset(self, system, preset: Dict[str, Any]) -> List[Dict[str, Any]]:
        actions = []
        camera_settings = dict(preset.get("camera_settings") or {})
        light_settings = dict(preset.get("light_settings") or {})


        for key in ("auto_exposure", "exposure_time", "gain"):
            if key in camera_settings:
                path = f"camera_settings.{key}"
                actions.append({"update_state": path, "result": system.update_state(path, camera_settings[key])})

        for key in ("coaxial_intensity", "ring_intensity"):
            if key in light_settings:
                path = f"light_settings.{key}"
                actions.append({"update_state": path, "result": system.update_state(path, light_settings[key])})

        channel = preset.get("channel")
        if channel:
            actions.append(
                {
                    "state_label": "channel",
                    "value": channel,
                    "notes": "Whole-chip overview uses the camera feed; microscope channel is not required for camera capture.",
                }
            )

        return actions

    def _apply_microscope_imaging_preset(self, system, preset: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Apply a saved microscope preset and verify the queued state.

        Follow-mode execution and visual verification must use the same saved
        profile as direct image capture. Keeping this in the runtime avoids
        separate hard-coded Brightfield defaults in the feedback validator.
        """
        profile = self._profile_from_imaging_preset(preset, "imaging.microscope_brightfield")
        light_settings = dict(preset.get("light_settings") or {})
        light_on = light_settings.get("light_on")
        if light_on is None:
            light_on = bool(profile.get("coaxial_intensity", 0) or profile.get("ring_intensity", 0))
        updates = [
            ("microscope_settings.current_channel", profile["channel"]),
            ("microscope_settings.auto_exposure", profile["auto_exposure"]),
            ("microscope_settings.exposure_time", profile["exposure_time"]),
            ("microscope_settings.gain", profile["gain"]),
            ("light_settings.light_on", bool(light_on)),
            ("light_settings.coaxial_intensity", profile["coaxial_intensity"]),
            ("light_settings.ring_intensity", profile["ring_intensity"]),
        ]
        actions: List[Dict[str, Any]] = []
        for path, value in updates:
            try:
                result = system.update_state(path, value)
                actions.append({"update_state": path, "value": value, "result": self.to_jsonable(result)})
            except Exception as exc:
                actions.append({"update_state": path, "value": value, "ok": False, "error": str(exc)})
        queue_wait = self._wait_for_hardware_queue_empty(timeout_seconds=10.0, poll_interval=0.05)
        actions.append({"wait_for_hardware_queue": self.to_jsonable(queue_wait)})
        state = getattr(system, "state", {}) or {}
        microscope_state = dict(state.get("microscope_settings") or {})
        light_state = dict(state.get("light_settings") or {})
        readback = {
            "channel": microscope_state.get("current_channel"),
            "auto_exposure": microscope_state.get("auto_exposure"),
            "exposure_time": microscope_state.get("exposure_time"),
            "gain": microscope_state.get("gain"),
            "light_on": light_state.get("light_on"),
            "coaxial_intensity": light_state.get("coaxial_intensity"),
            "ring_intensity": light_state.get("ring_intensity"),
        }
        readback_ok = all(
            readback.get(key) == value
            for key, value in {
                "channel": profile["channel"],
                "auto_exposure": profile["auto_exposure"],
                "exposure_time": profile["exposure_time"],
                "gain": profile["gain"],
                "light_on": bool(light_on),
                "coaxial_intensity": profile["coaxial_intensity"],
                "ring_intensity": profile["ring_intensity"],
            }.items()
        )
        actions.append({"preset_readback": {"ok": readback_ok, "values": self.to_jsonable(readback)}})
        return actions

    @staticmethod
    def _normalize_hold_policy(value: Any) -> str:
        text = str(value or "timed_capture").strip().lower().replace("-", "_").replace(" ", "_")
        if text in {"timed", "timed_capture", "capture_on_time", "scheduled"}:
            return "timed_capture"
        if text in {"stable", "stable_wait", "wait_stable", "continuous"}:
            return "stable"
        raise DropLogicMCPError(
            "hold_policy must be 'timed_capture' or 'stable'. "
            "Use timed_capture to capture on schedule with a warning, or stable "
            "to require a continuous in-tolerance hold."
        )

    def _normalize_temperature_steps(
        self,
        steps: List[Dict[str, Any]],
        tolerance_c: float,
        settle_timeout_seconds: float,
        sample_interval_seconds: float,
        require_settle: bool,
        max_samples_per_step: int,
        hold_policy: str = "stable",
    ) -> List[Dict[str, Any]]:
        if not isinstance(steps, list) or not steps:
            raise DropLogicMCPError("Temperature routine expects a non-empty list of steps.")

        normalized = []
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                raise DropLogicMCPError(f"Temperature step {index} must be an object.")

            target = step.get("target_c", step.get("target", step.get("temperature")))
            if target is None:
                raise DropLogicMCPError(f"Temperature step {index} is missing target_c.")

            hold = step.get("hold_seconds", step.get("duration_seconds", step.get("hold", 0)))
            normalized_step = {
                "index": index,
                "target_c": float(target),
                "hold_seconds": max(0.0, float(hold or 0)),
                "tolerance_c": max(0.0, float(step.get("tolerance_c", tolerance_c))),
                "settle_timeout_seconds": max(
                    0.0,
                    float(step.get("settle_timeout_seconds", settle_timeout_seconds)),
                ),
                "sample_interval_seconds": max(
                    0.1,
                    float(step.get("sample_interval_seconds", sample_interval_seconds)),
                ),
                "require_settle": bool(step.get("require_settle", require_settle)),
                "hold_policy": self._normalize_hold_policy(step.get("hold_policy", hold_policy)),
                "max_samples": max(1, int(step.get("max_samples", max_samples_per_step))),
            }
            if "scheduled_elapsed_seconds" in step:
                normalized_step["scheduled_elapsed_seconds"] = float(step["scheduled_elapsed_seconds"])
            normalized.append(normalized_step)
        return normalized

    def _normalize_melting_curve_steps(
        self,
        start_c: float,
        end_c: float,
        step_c: float,
        hold_seconds: float,
        tolerance_c: float,
        settle_timeout_seconds: float,
        sample_interval_seconds: float,
        require_settle: bool,
        max_samples_per_step: int,
        hold_policy: str = "stable",
    ) -> List[Dict[str, Any]]:
        step = abs(float(step_c))
        if step <= 0:
            raise DropLogicMCPError("step_c must be greater than zero.")

        start = float(start_c)
        end = float(end_c)
        direction = 1.0 if end >= start else -1.0
        signed_step = step * direction
        epsilon = step / 1000.0
        values = []
        current = start
        for _ in range(10000):
            if direction > 0 and current > end + epsilon:
                break
            if direction < 0 and current < end - epsilon:
                break
            values.append(round(current, 6))
            current += signed_step
        if not values:
            values.append(round(start, 6))
        if abs(values[-1] - end) > epsilon:
            values.append(round(end, 6))

        return [
            {
                "index": index,
                "target_c": float(value),
                "hold_seconds": max(0.0, float(hold_seconds)),
                "tolerance_c": max(0.0, float(tolerance_c)),
                "settle_timeout_seconds": max(0.0, float(settle_timeout_seconds)),
                "sample_interval_seconds": max(0.1, float(sample_interval_seconds)),
                "require_settle": bool(require_settle),
                "hold_policy": self._normalize_hold_policy(hold_policy),
                "max_samples": max(1, int(max_samples_per_step)),
            }
            for index, value in enumerate(values)
        ]

    @staticmethod
    def _normalize_melting_curve_capture_mode(capture_mode: str) -> str:
        text = str(capture_mode or "droplets").strip().lower().replace("-", "_").replace(" ", "_")
        if text in {"droplet", "droplets", "microscope", "microscope_droplets"}:
            return "droplets"
        if text in {"whole_chip", "whole_chip_camera", "whole_cartridge", "cartridge", "camera"}:
            return "whole_chip_camera"
        if text in {"streamer", "streamer_frame", "current_view", "visualizer"}:
            return "streamer_frame"
        raise DropLogicMCPError(
            "capture_mode must be 'droplets', 'whole_chip_camera', or 'streamer_frame'."
        )

    @staticmethod
    def _temperature_capture_label(target_c: Any) -> str:
        return f"{float(target_c):g}C"

    def _update_melting_curve_status(self, routine_id: str, **updates: Any) -> None:
        with self._melting_curve_lock:
            if not self._melting_curve_status:
                return
            if self._melting_curve_status.get("routine_id") != routine_id:
                return
            self._melting_curve_status.update(self.to_jsonable(updates))

    def _append_melting_curve_result(self, routine_id: str, result: Dict[str, Any]) -> None:
        snapshot = None
        with self._melting_curve_lock:
            if not self._melting_curve_status:
                return
            if self._melting_curve_status.get("routine_id") != routine_id:
                return
            results = self._melting_curve_status.setdefault("results", [])
            results.append(self.to_jsonable(result))
            self._melting_curve_status["completed_steps"] = sum(
                1 for item in results if item.get("ok")
            )
            capture = result.get("capture") if isinstance(result.get("capture"), dict) else None
            if capture:
                self._melting_curve_status["completed_capture_count"] = sum(
                    1
                    for item in results
                    if isinstance(item, dict)
                    and isinstance(item.get("capture"), dict)
                    and item["capture"].get("ok")
                )
                self._melting_curve_status["last_capture"] = self.to_jsonable(capture)
                if capture.get("path"):
                    self._melting_curve_status["path"] = capture.get("path")
                if capture.get("mime_type"):
                    self._melting_curve_status["mime_type"] = capture.get("mime_type")
            snapshot = self.to_jsonable(self._melting_curve_status)
        self._write_melting_curve_status_snapshot(snapshot)

    def _write_melting_curve_status_snapshot(self, status: Optional[Dict[str, Any]] = None) -> None:
        if status is None:
            with self._melting_curve_lock:
                status = self.to_jsonable(self._melting_curve_status or {})
        path = status.get("metadata_path") if isinstance(status, dict) else None
        if not path:
            return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp_path = f"{path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(status, handle, indent=2, default=str)
            os.replace(tmp_path, path)
        except Exception as exc:
            self._record_error("melting_curve_capture:write_status", exc)

    def _compact_temperature_hold_result(self, result: Dict[str, Any]) -> Dict[str, Any]:
        return self.to_jsonable(
            {
                "ok": bool(result.get("ok")),
                "target_c": result.get("target_c"),
                "hold_seconds": result.get("hold_seconds"),
                "hold_policy": result.get("hold_policy"),
                "settled": result.get("settled"),
                "tolerance_c": result.get("tolerance_c"),
                "final_temperature_c": result.get("final_temperature_c"),
                "final_within_tolerance": result.get("final_within_tolerance"),
                "in_tolerance_seconds": result.get("in_tolerance_seconds"),
                "excursion_count": result.get("excursion_count"),
                "minimum_temperature_c": result.get("minimum_temperature_c"),
                "maximum_temperature_c": result.get("maximum_temperature_c"),
                "samples": result.get("samples", []),
                **({"error": result.get("error")} if result.get("error") else {}),
                **({"warning": result.get("warning")} if result.get("warning") else {}),
            }
        )

    def _compact_capture_result(self, result: Dict[str, Any], capture_mode: str) -> Dict[str, Any]:
        paths = []
        captures = result.get("captures")
        if isinstance(captures, list):
            for droplet_entry in captures:
                if not isinstance(droplet_entry, dict):
                    continue
                for capture in droplet_entry.get("captures") or []:
                    if isinstance(capture, dict) and capture.get("path"):
                        paths.append(capture["path"])

        if result.get("path"):
            paths.append(result["path"])

        errors = result.get("errors")
        error_count = len(errors) if isinstance(errors, list) else (0 if result.get("ok", True) else 1)
        mime_type = result.get("mime_type") or (
            "image/jpeg"
            if str(result.get("format") or "").lower() in {"jpg", "jpeg"}
            else "image/png"
        )
        compact = {
            "ok": bool(result.get("ok", True)) and error_count == 0,
            "capture_mode": capture_mode,
            "output_dir": result.get("output_dir"),
            "metadata_path": result.get("metadata_path"),
            "path": paths[0] if paths else "",
            "paths_sample": paths[:8],
            "image_count": len(paths),
            "error_count": error_count,
            "mime_type": mime_type,
            "source": result.get("visualizer") or result.get("capture_source") or capture_mode,
        }
        if result.get("temperature_label"):
            compact["temperature_label"] = result.get("temperature_label")
        if result.get("shape"):
            compact["shape"] = result.get("shape")
        if isinstance(errors, list) and errors:
            compact["errors_sample"] = self.to_jsonable(errors[:5])
        if result.get("error"):
            compact["error"] = result.get("error")
        return self.to_jsonable(compact)

    def _capture_melting_curve_step(
        self,
        step: Dict[str, Any],
        options: Dict[str, Any],
        hold_result: Dict[str, Any],
        view_setup: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        target = float(step["target_c"])
        label = self._temperature_capture_label(target)
        safe_label = self._safe_capture_segment(label, "temperature")
        output_dir = options["output_dir"]
        step_dir = os.path.join(output_dir, f"step_{int(step['index']):03d}_{safe_label}")
        os.makedirs(step_dir, exist_ok=True)

        metadata = dict(options.get("metadata") or {})
        metadata.update(
            {
                "protocol": str(options.get("protocol") or "melting_curve_capture"),
                "routine_id": str((self._melting_curve_status or {}).get("routine_id") or ""),
                "step_index": int(step["index"]),
                "target_c": target,
                "temperature_label": label,
                "final_temperature_c": hold_result.get("final_temperature_c"),
                "settled": hold_result.get("settled"),
            }
        )
        for key in ("scheduled_elapsed_seconds", "capture_started_elapsed_seconds", "final_cycle"):
            if key in step:
                metadata[key] = step[key]

        capture_mode = options["capture_mode"]
        if capture_mode == "droplets":
            return self.capture_droplet_images(
                droplet_ids=options["droplet_ids"],
                channels=options["channels"],
                output_dir=step_dir,
                temperature_label=label,
                metadata=metadata,
                capture_source=options["capture_source"],
                restart_streamer=bool(options["restart_streamer"]),
                restore_low_light=bool(options["restore_low_light"]),
                image_format=options["image_format"],
                wait_before_check=float(options["wait_before_check"]),
                wait_after_check=float(options["wait_after_check"]),
                retry_camera_until_success=True,
            )

        ext = str(options["image_format"] or "png").lstrip(".").lower()
        if ext == "jpeg":
            ext = "jpg"
        if ext not in {"png", "jpg"}:
            raise DropLogicMCPError("image_format must be png, jpg, or jpeg.")

        filename = (
            f"{self._safe_capture_segment(capture_mode)}_"
            f"{safe_label}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.{ext}"
        )
        result = self.visualizer_frame(
            visualizer=options["visualizer"],
            frame_source=options["frame_source"],
            image_format=ext,
            include_base64=False,
            output_path=os.path.join(step_dir, filename),
        )
        result["ok"] = True
        result["output_dir"] = step_dir
        result["temperature_label"] = label
        result["metadata"] = self.to_jsonable(metadata)
        if view_setup is not None:
            result["view_setup"] = self.to_jsonable(view_setup)
        metadata_path = os.path.join(step_dir, "metadata.json")
        with open(metadata_path, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2, default=str)
        result["metadata_path"] = metadata_path
        return result

    def _update_temperature_routine_status(self, routine_id: str, **updates: Any) -> None:
        with self._temperature_routine_lock:
            if not self._temperature_routine_status:
                return
            if self._temperature_routine_status.get("routine_id") != routine_id:
                return
            self._temperature_routine_status.update(self.to_jsonable(updates))

    def _append_temperature_routine_result(self, routine_id: str, result: Dict[str, Any]) -> None:
        with self._temperature_routine_lock:
            if not self._temperature_routine_status:
                return
            if self._temperature_routine_status.get("routine_id") != routine_id:
                return
            results = self._temperature_routine_status.setdefault("results", [])
            results.append(self.to_jsonable(result))
            self._temperature_routine_status["completed_steps"] = sum(
                1 for item in results if item.get("ok")
            )

    def _run_temperature_routine(
        self,
        routine_id: str,
        steps: List[Dict[str, Any]],
        stop_on_error: bool,
    ) -> None:
        ok = True
        error = None
        try:
            for step in steps:
                if self._temperature_routine_stop_event.is_set():
                    ok = False
                    error = "cancelled"
                    break

                self._update_temperature_routine_status(
                    routine_id,
                    current_step_index=step["index"],
                    active_step=step,
                    last_sample=None,
                )
                item = self._temperature_hold_impl(
                    target_c=step["target_c"],
                    hold_seconds=step["hold_seconds"],
                    tolerance_c=step["tolerance_c"],
                    settle_timeout_seconds=step["settle_timeout_seconds"],
                    sample_interval_seconds=step["sample_interval_seconds"],
                    require_settle=step["require_settle"],
                    max_samples=int(step.get("max_samples", 20)),
                    hold_policy=str(step.get("hold_policy", "stable")),
                    stop_event=self._temperature_routine_stop_event,
                    status_callback=lambda sample, rid=routine_id: self._update_temperature_routine_status(
                        rid,
                        last_sample=sample,
                    ),
                )
                item["index"] = step["index"]
                self._append_temperature_routine_result(routine_id, item)

                if self._temperature_routine_stop_event.is_set():
                    ok = False
                    error = "cancelled"
                    break
                if not item.get("ok"):
                    ok = False
                    error = item.get("error") or "temperature step failed"
                    if stop_on_error:
                        break
        except Exception as exc:
            ok = False
            error = str(exc)
            self._record_error("temperature_routine", exc)
        finally:
            self._update_temperature_routine_status(
                routine_id,
                running=False,
                completed=not self._temperature_routine_stop_event.is_set() and error is None,
                ok=ok,
                finished_at=time.time(),
                active_step=None,
                error=error,
            )

    def _run_time_series_capture_loop(
        self,
        routine_id: str,
        step: Dict[str, Any],
        options: Dict[str, Any],
        view_setup: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Wait min(interval, remaining), capture, and recalculate remaining.

        Photo time counts toward total incubation. Do not precompute a cycle
        count or try to catch up with missed photos. Settle the target once
        before starting the incubation clock; later PID excursions are reported
        without restarting that clock. Pausing freezes the remaining duration.
        """
        metadata = dict(options.get("metadata") or {})
        duration = float(metadata["duration_seconds"])
        interval = float(metadata["interval_seconds"])
        progress = dict(options.get("time_series_progress") or {})
        remaining_duration = max(0.0, float(progress.get("remaining_seconds", duration)))
        elapsed_before = max(0.0, duration - remaining_duration)
        index = int(progress.get("next_index", 0))
        initial_pending = bool(progress.get("initial_pending", metadata.get("initial_capture", False)))
        final_capture = bool(metadata.get("final_capture", True))
        next_target_elapsed = float(
            progress.get(
                "next_target_elapsed_seconds",
                elapsed_before + (0.0 if initial_pending else interval),
            )
        )

        def hold(seconds: float, deadline: Optional[float] = None) -> Dict[str, Any]:
            return self._temperature_hold_impl(
                target_c=step["target_c"],
                hold_seconds=seconds,
                tolerance_c=step["tolerance_c"],
                settle_timeout_seconds=step["settle_timeout_seconds"] if deadline is None else 0.0,
                sample_interval_seconds=step["sample_interval_seconds"],
                require_settle=step["require_settle"] if deadline is None else False,
                max_samples=int(step.get("max_samples", 20)),
                hold_policy="timed_capture",
                stop_event=self._melting_curve_stop_event,
                status_callback=lambda sample: self._update_melting_curve_status(
                    routine_id, last_sample=sample,
                ),
                _hold_deadline_monotonic=deadline,
            )

        # All capture modes share this preparation. Do not start counting a
        # five-minute incubation while the hardware is still heating up.
        self._update_melting_curve_status(routine_id, phase="settling", active_step=step)
        prepared = hold(0.0)
        if self._melting_curve_stop_event.is_set():
            raise DropLogicMCPError("cancelled")
        if not prepared.get("ok"):
            raise DropLogicMCPError(prepared.get("error") or "temperature preparation failed")

        started = time.monotonic()
        deadline = started + remaining_duration
        scheduled_at = started
        cycle_pending = False
        finished = False
        self._update_melting_curve_status(routine_id, phase="incubating")
        try:
            while True:
                if self._melting_curve_stop_event.is_set():
                    raise DropLogicMCPError("cancelled")
                now = time.monotonic()
                remaining = max(0.0, deadline - now)
                if not initial_pending and remaining <= 0 and index > 0:
                    finished = True
                    break
                # A zero-duration request with final_capture still has one
                # final round. The optional initial photo also counts as that
                # final round, so it is never duplicated.
                if initial_pending:
                    scheduled_at = now
                else:
                    target_offset = max(0.0, next_target_elapsed - elapsed_before)
                    scheduled_at = min(deadline, started + target_offset)
                final_cycle = scheduled_at >= deadline - 1e-9
                wait_seconds = max(0.0, scheduled_at - now)
                take_photo = initial_pending or not final_cycle or final_capture
                cycle_pending = True
                cycle_started = now
                cycle_step = dict(step, index=index, hold_seconds=wait_seconds)
                cycle_step["scheduled_elapsed_seconds"] = round(
                    elapsed_before + scheduled_at - started, 6,
                )
                self._update_melting_curve_status(
                    routine_id, current_step_index=index, active_step=cycle_step,
                    last_sample=None, phase="waiting",
                )
                hold_result = hold(wait_seconds, scheduled_at)
                result = {
                    "index": index,
                    "target_c": step["target_c"],
                    "hold_seconds": wait_seconds,
                    "samples": hold_result.get("samples", []),
                    "hold": self._compact_temperature_hold_result(hold_result),
                    "scheduled_elapsed_seconds": cycle_step["scheduled_elapsed_seconds"],
                    "final_cycle": final_cycle,
                }
                if self._melting_curve_stop_event.is_set():
                    raise DropLogicMCPError("cancelled")
                if not hold_result.get("ok"):
                    result.update(ok=False, error=hold_result.get("error") or "temperature hold failed")
                    self._append_melting_curve_result(routine_id, result)
                    raise DropLogicMCPError(result["error"])

                if take_photo:
                    self._update_melting_curve_status(routine_id, phase="capturing")
                    capture_started = time.monotonic()
                    cycle_step["capture_started_elapsed_seconds"] = round(
                        elapsed_before + capture_started - started, 6,
                    )
                    cycle_step["final_cycle"] = final_cycle
                    capture = self._capture_melting_curve_step(
                        cycle_step, options, hold_result, view_setup=view_setup,
                    )
                    result["capture"] = self._compact_capture_result(
                        capture, str(options.get("capture_mode") or ""),
                    )
                    result["capture_started_elapsed_seconds"] = cycle_step["capture_started_elapsed_seconds"]
                    result["actual_elapsed_seconds"] = round(
                        elapsed_before + time.monotonic() - started, 6,
                    )
                    result["cycle_elapsed_seconds"] = round(time.monotonic() - cycle_started, 6)
                    result["ok"] = bool(result["capture"].get("ok"))
                    if not result["ok"]:
                        result["error"] = result["capture"].get("error") or "capture step failed"
                    self._append_melting_curve_result(routine_id, result)
                    if not result["ok"]:
                        raise DropLogicMCPError(result["error"])
                    index += 1
                initial_pending = False
                cycle_pending = False
                if not final_cycle:
                    actual_elapsed = elapsed_before + max(0.0, time.monotonic() - started)
                    next_target_elapsed = max(
                        next_target_elapsed + interval,
                        actual_elapsed + interval,
                    )
                if final_cycle or time.monotonic() >= deadline:
                    finished = True
                    break
        finally:
            # Store time remaining, not an absolute monotonic timestamp: the
            # checkpoint can be restored in another process or after reboot.
            resume_progress = {
                "remaining_seconds": 0.0 if finished else max(0.0, deadline - time.monotonic()),
                "next_index": index,
                "initial_pending": initial_pending,
                "next_target_elapsed_seconds": next_target_elapsed,
                "finished": finished,
            }
            with self._melting_curve_lock:
                spec = self._melting_curve_resume_spec
                if isinstance(spec, dict):
                    spec.setdefault("options", {})["time_series_progress"] = resume_progress
            self._update_melting_curve_status(
                routine_id,
                elapsed_incubation_seconds=round(elapsed_before + time.monotonic() - started, 6),
                remaining_incubation_seconds=resume_progress["remaining_seconds"],
            )

    def _run_melting_curve_capture(
        self,
        routine_id: str,
        steps: List[Dict[str, Any]],
        stop_on_error: bool,
        options: Dict[str, Any],
    ) -> None:
        ok = True
        error = None
        view_setup = None
        try:
            if options.get("capture_mode") == "whole_chip_camera":
                view_setup = self.set_execution_view_mode(
                    mode="whole_chip_camera",
                    move_now=True,
                    bring_to_front=False,
                    wait_timeout_seconds=60.0,
                )
                self._update_melting_curve_status(
                    routine_id,
                    view_setup=view_setup,
                )
                if not view_setup.get("ok", False):
                    raise DropLogicMCPError(
                        "Could not prepare whole_chip_camera view for melting-curve capture."
                    )

            if str(options.get("protocol") or "") == "time_series_capture":
                self._run_time_series_capture_loop(
                    routine_id,
                    steps[0],
                    options,
                    view_setup=view_setup,
                )
                return

            for step in steps:
                if self._melting_curve_stop_event.is_set():
                    ok = False
                    error = "cancelled"
                    break

                self._update_melting_curve_status(
                    routine_id,
                    current_step_index=step["index"],
                    active_step=step,
                    last_sample=None,
                )
                hold_result = self._temperature_hold_impl(
                    target_c=step["target_c"],
                    hold_seconds=step["hold_seconds"],
                    tolerance_c=step["tolerance_c"],
                    settle_timeout_seconds=step["settle_timeout_seconds"],
                    sample_interval_seconds=step["sample_interval_seconds"],
                    require_settle=step["require_settle"],
                    max_samples=int(step.get("max_samples", 20)),
                    hold_policy=str(step.get("hold_policy", options.get("hold_policy", "stable"))),
                    stop_event=self._melting_curve_stop_event,
                    status_callback=lambda sample, rid=routine_id: self._update_melting_curve_status(
                        rid,
                        last_sample=sample,
                    ),
                )
                step_result = {
                    "index": step["index"],
                    "target_c": step["target_c"],
                    "hold_seconds": hold_result.get("hold_seconds"),
                    "samples": hold_result.get("samples", []),
                    "hold": self._compact_temperature_hold_result(hold_result),
                }
                if "scheduled_elapsed_seconds" in step:
                    step_result["scheduled_elapsed_seconds"] = step["scheduled_elapsed_seconds"]

                if self._melting_curve_stop_event.is_set():
                    step_result["ok"] = False
                    step_result["error"] = "cancelled"
                    self._append_melting_curve_result(routine_id, step_result)
                    ok = False
                    error = "cancelled"
                    break

                if not hold_result.get("ok"):
                    step_result["ok"] = False
                    step_result["error"] = hold_result.get("error") or "temperature step failed"
                    self._append_melting_curve_result(routine_id, step_result)
                    ok = False
                    error = step_result["error"]
                    if stop_on_error:
                        break
                    continue

                capture_result = self._capture_melting_curve_step(
                    step,
                    options,
                    hold_result,
                    view_setup=view_setup,
                )
                capture_summary = self._compact_capture_result(
                    capture_result,
                    str(options.get("capture_mode") or ""),
                )
                step_result["capture"] = capture_summary
                step_result["ok"] = bool(capture_summary.get("ok"))
                if not step_result["ok"]:
                    step_result["error"] = capture_summary.get("error") or "capture step failed"
                    ok = False
                    error = step_result["error"]
                self._append_melting_curve_result(routine_id, step_result)

                if not step_result["ok"] and stop_on_error:
                    break
        except Exception as exc:
            ok = False
            error = str(exc)
            self._record_error("melting_curve_capture", exc)
        finally:
            completed_ok = not self._melting_curve_stop_event.is_set() and error is None
            final_updates = {
                "running": False,
                "completed": completed_ok,
                "ok": ok,
                "finished_at": time.time(),
                "active_step": None,
                "error": error,
            }
            if completed_ok and str(options.get("protocol") or "") == "time_series_capture":
                with self._melting_curve_lock:
                    final_updates["expected_capture_count"] = (
                        self._melting_curve_status or {}
                    ).get("completed_capture_count", 0)
            self._update_melting_curve_status(routine_id, **final_updates)
            self._write_melting_curve_status_snapshot()

    def _temperature_hold_impl(
        self,
        target_c: float,
        hold_seconds: float,
        tolerance_c: float,
        settle_timeout_seconds: float,
        sample_interval_seconds: float,
        require_settle: bool,
        max_samples: int,
        hold_policy: str = "timed_capture",
        stop_event: Optional[threading.Event] = None,
        status_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        _hold_deadline_monotonic: Optional[float] = None,
    ) -> Dict[str, Any]:
        system = self.require_system()
        target = float(target_c)
        hold_seconds = max(0.0, float(hold_seconds))
        tolerance = max(0.0, float(tolerance_c))
        settle_timeout = max(0.0, float(settle_timeout_seconds))
        sample_interval = max(0.1, float(sample_interval_seconds))
        max_samples = max(1, int(max_samples))
        hold_policy = self._normalize_hold_policy(hold_policy)

        set_result = system.update_state("temperature.target", target)
        target_queue_timeout = 15.0 if settle_timeout <= 0 else min(max(settle_timeout, 15.0), 30.0)
        target_queue_wait = self._wait_for_hardware_queue_empty(
            timeout_seconds=target_queue_timeout,
            poll_interval=0.05,
        )
        if not target_queue_wait.get("ok", False):
            return {
                "ok": False,
                "target_c": target,
                "hold_seconds": hold_seconds,
                "settled": False,
                "set_result": self._compact_update_result(set_result),
                "target_queue_wait": self.to_jsonable(target_queue_wait),
                "samples": [],
                "error": "temperature target command failed before hold",
            }
        confirmed_target = self._read_temperature_target_state(system)
        if confirmed_target is not None and abs(float(confirmed_target) - target) > 1e-6:
            return {
                "ok": False,
                "target_c": target,
                "hold_seconds": hold_seconds,
                "settled": False,
                "set_result": self._compact_update_result(set_result),
                "target_queue_wait": self.to_jsonable(target_queue_wait),
                "confirmed_target_c": confirmed_target,
                "samples": [],
                "error": "temperature target reverted before hold",
            }
        samples = []
        settled = False
        settle_started = time.time()
        deadline = settle_started + settle_timeout

        while time.time() <= deadline:
            current = self._read_temperature_value()
            sample = {
                "elapsed_seconds": round(time.time() - settle_started, 2),
                "temperature_c": current,
                "within_tolerance": (
                    current is not None and abs(float(current) - target) <= tolerance
                ),
            }
            self._append_compact_sample(samples, sample, max_samples)
            if status_callback is not None:
                status_callback(sample)
            changed_target = self._read_temperature_target_state(system)
            if changed_target is not None and abs(float(changed_target) - target) > 1e-6:
                return {
                    "ok": False,
                    "target_c": target,
                    "hold_seconds": hold_seconds,
                    "settled": settled,
                    "set_result": self._compact_update_result(set_result),
                    "target_queue_wait": self.to_jsonable(target_queue_wait),
                    "confirmed_target_c": changed_target,
                    "samples": samples,
                    "error": "temperature target changed during hold",
                }
            if sample["within_tolerance"]:
                settled = True
                break
            if stop_event is not None and stop_event.is_set():
                return {
                    "ok": False,
                    "target_c": target,
                    "hold_seconds": hold_seconds,
                    "settled": settled,
                    "set_result": self._compact_update_result(set_result),
                    "target_queue_wait": self.to_jsonable(target_queue_wait),
                    "samples": samples,
                    "error": "cancelled",
                }
            if settle_timeout <= 0:
                break
            if stop_event is not None:
                if stop_event.wait(sample_interval):
                    return {
                        "ok": False,
                        "target_c": target,
                        "hold_seconds": hold_seconds,
                        "settled": settled,
                        "set_result": self._compact_update_result(set_result),
                        "target_queue_wait": self.to_jsonable(target_queue_wait),
                        "samples": samples,
                        "error": "cancelled",
                    }
            else:
                time.sleep(sample_interval)

        if require_settle and not settled:
            return {
                "ok": False,
                "target_c": target,
                "hold_seconds": hold_seconds,
                "settled": False,
                "set_result": self._compact_update_result(set_result),
                "target_queue_wait": self.to_jsonable(target_queue_wait),
                "samples": samples,
                "error": "temperature did not settle within tolerance before timeout",
            }

        hold_started = time.time()
        hold_deadline = hold_started + hold_seconds
        if _hold_deadline_monotonic is not None:
            hold_deadline = hold_started + max(
                0.0, float(_hold_deadline_monotonic) - time.monotonic(),
            )
        stable_started = hold_started if settled else None
        in_tolerance_seconds = 0.0
        excursion_count = 0
        minimum_temperature = None
        maximum_temperature = None
        previous_sample_at = hold_started
        while True:
            now = time.time()
            if hold_policy == "timed_capture":
                if _hold_deadline_monotonic is not None:
                    if time.monotonic() >= _hold_deadline_monotonic:
                        break
                elif now >= hold_deadline:
                    break
            elif settle_timeout > 0 and now >= hold_started + settle_timeout:
                return {
                    "ok": False,
                    "target_c": target,
                    "hold_seconds": hold_seconds,
                    "hold_policy": hold_policy,
                    "settled": settled,
                    "set_result": self._compact_update_result(set_result),
                    "target_queue_wait": self.to_jsonable(target_queue_wait),
                    "samples": samples,
                    "excursion_count": excursion_count,
                    "error": "temperature did not remain within tolerance for the stable hold window",
                }
            current = self._read_temperature_value()
            sample_at = time.time()
            within_tolerance = current is not None and abs(float(current) - target) <= tolerance
            sample = {
                "elapsed_seconds": round(time.time() - settle_started, 2),
                "temperature_c": current,
                "within_tolerance": within_tolerance,
            }
            self._append_compact_sample(samples, sample, max_samples)
            if status_callback is not None:
                status_callback(sample)
            if current is not None:
                current_value = float(current)
                minimum_temperature = current_value if minimum_temperature is None else min(minimum_temperature, current_value)
                maximum_temperature = current_value if maximum_temperature is None else max(maximum_temperature, current_value)
            if within_tolerance:
                in_tolerance_seconds += max(0.0, sample_at - previous_sample_at)
                if stable_started is None:
                    stable_started = sample_at
            elif hold_policy == "stable":
                excursion_count += 1
                stable_started = None
            else:
                excursion_count += 1
            previous_sample_at = sample_at
            changed_target = self._read_temperature_target_state(system)
            if changed_target is not None and abs(float(changed_target) - target) > 1e-6:
                return {
                    "ok": False,
                    "target_c": target,
                    "hold_seconds": hold_seconds,
                    "settled": settled,
                    "set_result": self._compact_update_result(set_result),
                    "target_queue_wait": self.to_jsonable(target_queue_wait),
                    "confirmed_target_c": changed_target,
                    "samples": samples,
                    "error": "temperature target changed during hold",
                }
            if stop_event is not None and stop_event.is_set():
                return {
                    "ok": False,
                    "target_c": target,
                    "hold_seconds": hold_seconds,
                    "settled": settled,
                    "set_result": self._compact_update_result(set_result),
                    "target_queue_wait": self.to_jsonable(target_queue_wait),
                    "samples": samples,
                    "error": "cancelled",
                }
            if hold_policy == "stable" and stable_started is not None and sample_at - stable_started >= hold_seconds:
                break
            remaining = (
                hold_deadline - time.time()
                if hold_policy == "timed_capture"
                else max(0.0, (hold_started + settle_timeout) - time.time())
            )
            if remaining <= 0:
                if hold_policy == "stable" and settle_timeout <= 0:
                    if stop_event is not None:
                        if stop_event.wait(sample_interval):
                            break
                    else:
                        time.sleep(sample_interval)
                    continue
                continue
            if hold_policy == "timed_capture" and _hold_deadline_monotonic is not None:
                remaining = _hold_deadline_monotonic - time.monotonic()
            sleep_time = min(sample_interval, max(0.0, remaining))
            if stop_event is not None:
                if stop_event.wait(sleep_time):
                    return {
                        "ok": False,
                        "target_c": target,
                        "hold_seconds": hold_seconds,
                        "settled": settled,
                        "set_result": self._compact_update_result(set_result),
                        "target_queue_wait": self.to_jsonable(target_queue_wait),
                        "samples": samples,
                        "error": "cancelled",
                    }
            else:
                time.sleep(sleep_time)

        final_temperature = self._read_temperature_value()
        if final_temperature is not None:
            final_within_tolerance = abs(float(final_temperature) - target) <= tolerance
            self._append_compact_sample(
                samples,
                {
                    "elapsed_seconds": round(time.time() - settle_started, 2),
                    "temperature_c": final_temperature,
                    "within_tolerance": final_within_tolerance,
                },
                max_samples,
            )
            if status_callback is not None:
                status_callback(samples[-1])
        else:
            final_within_tolerance = False

        warning = None
        if hold_policy == "timed_capture" and (
            excursion_count > 0 or not final_within_tolerance
        ):
            warning = (
                "Timed capture completed, but temperature was not continuously within "
                "tolerance; inspect excursion_count and temperature extrema before using the image."
            )

        return {
            "ok": True,
            "target_c": target,
            "hold_seconds": hold_seconds,
            "hold_policy": hold_policy,
            "settled": settled,
            "tolerance_c": tolerance,
            "final_temperature_c": final_temperature,
            "final_within_tolerance": final_within_tolerance,
            "in_tolerance_seconds": round(in_tolerance_seconds, 3),
            "excursion_count": excursion_count,
            "minimum_temperature_c": minimum_temperature,
            "maximum_temperature_c": maximum_temperature,
            "set_result": self._compact_update_result(set_result),
            "target_queue_wait": self.to_jsonable(target_queue_wait),
            "samples": samples,
            **({"warning": warning} if warning else {}),
        }

    def _read_temperature_target_state(self, system) -> Optional[float]:
        try:
            state = getattr(system, "state", {}) or {}
            temperature = state.get("temperature", {})
            target = temperature.get("target", temperature.get("target_c"))
            if target is None:
                return None
            return float(target)
        except Exception:
            return None

    def _read_temperature_value(self):
        system = self.require_system()
        module = getattr(system, "temperature", None)
        if module is None or not hasattr(module, "get_temperature"):
            return None
        lock = getattr(system, "_temperature_lock", None)
        try:
            if lock is not None:
                with lock:
                    return module.get_temperature()
            return module.get_temperature()
        except Exception as exc:
            self._record_error("temperature:get_temperature", exc)
            return None

    def _append_compact_sample(self, samples: List[Dict[str, Any]], sample: Dict[str, Any], max_samples: int) -> None:
        samples.append(self.to_jsonable(sample))
        if len(samples) > max_samples:
            if len(samples) == max_samples + 1:
                samples.insert(1, {"omitted_samples": 1})
            else:
                samples[1]["omitted_samples"] = samples[1].get("omitted_samples", 0) + 1
            del samples[2]

    def _move_stage_to_position(
        self,
        position: Dict[str, int],
        wait_timeout_seconds: float = 20.0,
        poll_interval: float = 0.1,
        source: str = "runtime._move_stage_to_position",
    ) -> Dict[str, Any]:
        system = self.require_system()
        target_position = self._normalize_stage_position(position)
        xy_stage = getattr(system, "xy_stage", None)
        actual_before = self._read_stage_position(xy_stage)
        stage_idle = True
        if xy_stage is not None and hasattr(xy_stage, "is_motion_complete"):
            try:
                stage_idle = all(xy_stage.is_motion_complete(axis) for axis in ("X", "Y", "Z"))
            except Exception:
                stage_idle = False

        if (
            xy_stage is not None
            and stage_idle
            and self._stage_positions_close(target_position, actual_before)
        ):
            queue_wait = self._hardware_queue_summary()
            return {
                "ok": True,
                "position": target_position,
                "target_position": target_position,
                "actual_position": actual_before,
                "update_result": {
                    "success": True,
                    "key": "xy_stage.position",
                    "actual_value": target_position,
                    "changed": False,
                    "skipped": "already_at_target",
                },
                "queue_wait": {
                    "ok": True,
                    "timed_out": False,
                    "pending_commands": queue_wait.get("pending_commands", 0),
                    "queues": queue_wait.get("queues", {}),
                },
                "motion_complete": True,
                "skipped": "already_at_target",
            }

        result = system.update_state("xy_stage.position", dict(target_position))
        queue_wait = self._wait_for_hardware_queue_empty(
            timeout_seconds=max(float(wait_timeout_seconds), 1.0),
            poll_interval=0.05,
        )

        if xy_stage is None or type(system).__name__ == "Simulator":
            actual_position = self._read_stage_position(xy_stage) or target_position
            return {
                "ok": bool(queue_wait.get("ok", True)),
                "position": target_position,
                "target_position": target_position,
                "actual_position": actual_position,
                "update_result": self._compact_update_result(result),
                "queue_wait": self._compact_queue_wait(queue_wait),
                "motion_complete": True,
            }

        deadline = time.time() + max(0.0, float(wait_timeout_seconds))
        time.sleep(0.2)
        while time.time() < deadline:
            try:
                if all(xy_stage.is_motion_complete(axis) for axis in ("X", "Y", "Z")):
                    actual_position = self._read_stage_position(xy_stage)
                    reached_target = self._stage_positions_close(
                        target_position,
                        actual_position,
                    )
                    ok = bool(queue_wait.get("ok", True)) and reached_target
                    response = {
                        "ok": ok or (
                            reached_target
                            and self._queue_wait_false_but_stage_reached_target(queue_wait)
                        ),
                        "position": target_position,
                        "target_position": target_position,
                        "actual_position": actual_position,
                        "update_result": self._compact_update_result(result),
                        "queue_wait": self._compact_queue_wait(queue_wait),
                        "motion_complete": True,
                    }
                    if not ok and response["ok"]:
                        response["warning"] = (
                            "Stage reached the requested position, but the hardware queue "
                            "reported a false-negative command error. Treat as successful "
                            "motion and inspect queue diagnostics separately."
                        )
                    return response
            except Exception as exc:
                actual_position = self._read_stage_position(xy_stage)
                return {
                    "ok": False,
                    "position": target_position,
                    "target_position": target_position,
                    "actual_position": actual_position,
                    "update_result": self._compact_update_result(result),
                    "queue_wait": self._compact_queue_wait(queue_wait),
                    "motion_complete": False,
                    "error": str(exc),
                }
            time.sleep(max(0.02, float(poll_interval)))

        actual_position = self._read_stage_position(xy_stage)
        return {
            "ok": False,
            "position": target_position,
            "target_position": target_position,
            "actual_position": actual_position,
            "update_result": self._compact_update_result(result),
            "queue_wait": self._compact_queue_wait(queue_wait),
            "motion_complete": False,
            "timed_out": True,
        }

    def _read_stage_position(self, xy_stage=None) -> Optional[Dict[str, int]]:
        system = self.system
        if xy_stage is None and system is not None:
            xy_stage = getattr(system, "xy_stage", None)
        if xy_stage is None or not hasattr(xy_stage, "get_position"):
            return None

        values = {}
        for axis in ("X", "Y", "Z"):
            try:
                position = xy_stage.get_position(axis)
            except Exception:
                return None
            if position is None:
                return None
            values[axis] = int(position)
        return values

    def _read_stage_live_position(self) -> Optional[Dict[str, int]]:
        """Read all three controller axes without accepting cached fallbacks."""
        stage = getattr(self.system, "xy_stage", None) if self.system is not None else None
        if stage is None:
            return None
        read_axis = getattr(stage, "get_live_position", None)
        if not callable(read_axis):
            return None
        values = {}
        for axis in ("X", "Y", "Z"):
            try:
                position = read_axis(axis)
            except Exception:
                return None
            if position is None:
                return None
            values[axis] = int(position)
        return values

    def stage_position_lightweight(self) -> Dict[str, Any]:
        """Read only stage coordinates for high-rate dashboard readback."""
        position = self._read_stage_live_position()
        observed_at = time.time()
        stage = getattr(self.system, "xy_stage", None) if self.system is not None else None
        try:
            complete = bool(stage) and all(stage.is_motion_complete(axis) for axis in ("X", "Y", "Z"))
        except Exception:
            complete = None
        return {
            "ok": position is not None,
            "position": position,
            "observed_at": observed_at,
            "motion_complete": complete,
        }

    def _queue_wait_false_but_stage_reached_target(
        self, queue_wait: Optional[Dict[str, Any]]
    ) -> bool:
        if not isinstance(queue_wait, dict):
            return False
        if queue_wait.get("ok", True) is not False:
            return False
        if queue_wait.get("timed_out") is not False:
            return False
        if "pending_commands" not in queue_wait:
            return False
        try:
            if int(queue_wait.get("pending_commands") or 0) != 0:
                return False
        except (TypeError, ValueError):
            return False
        hardware_errors = queue_wait.get("hardware_errors")
        if not isinstance(hardware_errors, list) or not hardware_errors:
            return False
        for item in hardware_errors:
            if not isinstance(item, dict):
                return False
            path = str(item.get("path") or "")
            if not path.startswith("xy_stage.position"):
                return False
        return True

    def _cached_stage_position(self, system=None) -> Optional[Dict[str, int]]:
        """Return the last known stage position without touching hardware."""
        if system is None:
            system = self.system
        if system is None:
            return None

        state = getattr(system, "_state", None)
        if not isinstance(state, dict):
            get_state = getattr(system, "get_state", None)
            if callable(get_state):
                try:
                    state = get_state()
                except Exception:
                    state = None
        if not isinstance(state, dict):
            return None

        lock = getattr(system, "_state_lock", None)
        try:
            if lock is not None:
                with lock:
                    position = copy.deepcopy(
                        state.get("xy_stage", {}).get("position", {})
                    )
            else:
                position = copy.deepcopy(state.get("xy_stage", {}).get("position", {}))
        except Exception:
            return None

        if not isinstance(position, dict):
            return None
        values = {}
        for axis in ("X", "Y", "Z"):
            try:
                value = position.get(axis)
                if value is None:
                    continue
                values[axis] = int(value)
            except Exception:
                return None
        return values or None

    def _streamer_source_name(self, system, streamer) -> Optional[str]:
        device = getattr(streamer, "device", None)
        if device is None:
            return None
        if device is getattr(system, "microscope", None):
            return "microscope"
        if device is getattr(system, "camera", None):
            return "camera"
        return "unknown"

    def _visualizer_frame_sources(self, instance) -> List[str]:
        if instance is None:
            return []
        sources = []
        if hasattr(instance, "get_latest_frame"):
            sources.append("latest")
        if hasattr(instance, "get_snapshot_frame"):
            sources.append("snapshot")
        if hasattr(instance, "get_processed_frame"):
            sources.append("processed")
        if hasattr(instance, "get_raw_frame"):
            sources.append("raw")
        if getattr(instance, "device", None) is not None:
            sources.append("camera_raw")
        return sources

    def _resize_frame(
        self,
        frame,
        max_width: Optional[int] = None,
        max_height: Optional[int] = None,
    ):
        if frame is None or (max_width is None and max_height is None):
            return frame

        try:
            import cv2
        except Exception:
            return frame

        height, width = frame.shape[:2]
        scale = 1.0
        if max_width is not None and width > int(max_width):
            scale = min(scale, int(max_width) / float(width))
        if max_height is not None and height > int(max_height):
            scale = min(scale, int(max_height) / float(height))
        if scale >= 1.0:
            return frame

        new_size = (max(1, int(width * scale)), max(1, int(height * scale)))
        return cv2.resize(frame, new_size, interpolation=cv2.INTER_AREA)

    def _get_visualizer_instance(self, system, visualizer: str):
        name = self._normalize_visualizer_name(visualizer)
        visualizers = getattr(system, "visualizers", None)
        if visualizers is None:
            return None
        if name == "matrix":
            return getattr(visualizers, "matrix", None)
        if name == "streamer":
            return getattr(visualizers, "streamer", None)

    def _namespace_visualizer_windows(self, system) -> None:
        """Give MCP-owned OpenCV windows unique names to avoid cross-session closes."""
        visualizers = getattr(system, "visualizers", None)
        if visualizers is None:
            return

        suffix = f" [{self.session_id}]"
        for name in ("matrix", "streamer"):
            instance = getattr(visualizers, name, None)
            if instance is None or not hasattr(instance, "window_name"):
                continue

            window_name = str(getattr(instance, "window_name") or "")
            if not window_name or window_name.endswith(suffix):
                continue
            setattr(instance, "window_name", f"{window_name}{suffix}")

    def _get_visualizer_frame_with_metadata(self, system, visualizer: str, frame_source: str = "snapshot"):
        instance = self._get_visualizer_instance(system, visualizer)
        if instance is None:
            raise DropLogicMCPError(f"Visualizer '{visualizer}' is not available.")

        source = (frame_source or "snapshot").lower()
        snapshot_getter = getattr(instance, "get_frame_snapshot", None)
        if callable(snapshot_getter) and source in {"raw", "processed", "latest", "snapshot"}:
            return snapshot_getter(source)
        metadata = {}
        metadata_getter = getattr(instance, "get_frame_metadata", None)
        if callable(metadata_getter):
            try:
                metadata = self.to_jsonable(metadata_getter(source))
            except Exception:
                metadata = {}
        if source == "latest" and hasattr(instance, "get_latest_frame"):
            frame = instance.get_latest_frame()
            return frame, metadata if isinstance(metadata, dict) else {}
        if source == "snapshot" and hasattr(instance, "get_snapshot_frame"):
            frame = instance.get_snapshot_frame()
            return frame, metadata if isinstance(metadata, dict) else {}
        if source == "processed" and hasattr(instance, "get_processed_frame"):
            frame = instance.get_processed_frame()
            return frame, metadata if isinstance(metadata, dict) else {}
        if source == "raw" and hasattr(instance, "get_raw_frame"):
            frame = instance.get_raw_frame()
            return frame, metadata if isinstance(metadata, dict) else {}
        if source in {"camera_raw", "device_raw", "capture_raw"}:
            frame = self._capture_visualizer_device_frame(instance)
            return frame, {"source": source, "sequence": None, "updated_at": time.time()}
        raise DropLogicMCPError(
            f"Visualizer '{visualizer}' cannot provide frame source '{frame_source}'. "
            f"Available sources: {self._visualizer_frame_sources(instance)}"
        )

    def _get_visualizer_frame(self, system, visualizer: str, frame_source: str = "snapshot"):
        frame, _metadata = self._get_visualizer_frame_with_metadata(system, visualizer, frame_source)
        return frame

    def _capture_visualizer_device_frame(self, instance):
        device = getattr(instance, "device", None)
        if device is None or not hasattr(device, "capture_image"):
            raise DropLogicMCPError("Visualizer has no camera-like capture device.")
        try:
            if hasattr(device, "capture_lock"):
                with device.capture_lock:
                    frame = device.capture_image()
            else:
                frame = device.capture_image()
        except TypeError:
            frame = device.capture_image(display=False)
        if frame is None:
            raise DropLogicMCPError("Camera device returned no frame.")
        return frame

    def _normalize_advanced_drop_arguments(
        self, method: str, arguments: Dict[str, Any]
    ) -> Dict[str, Any]:
        normalized = dict(arguments)
        if method == "move":
            # For MCP/agent use, a failed planner result must not mutate the live
            # AdvancedDrop plan by default. Agents can inspect the returned failed
            # plan summary and retry with smaller batches or waypoints.
            normalized.setdefault("merge_on_failure", False)
            return normalized

        if method == "reservoir_extraction":
            if normalized.get("steps") is not None:
                normalized["steps"] = self._pair(normalized["steps"], "steps")
            if normalized.get("split_size") is not None:
                normalized["split_size"] = self._size_or_shape(
                    normalized["split_size"], "split_size"
                )
            normalized["split_anchor"] = str(
                normalized.get("split_anchor") or "edge_center"
            ).strip().lower()
            normalized["split_offset"] = self._pair(
                normalized.get("split_offset") or (0, 0),
                "split_offset",
            )
            if (
                str(normalized.get("split_mode") or "").lower() == "linear"
                and normalized.get("linear_drop_shape") is None
                and normalized.get("split_size") is not None
            ):
                normalized["linear_drop_shape"] = normalized["split_size"]
            for key in ("linear_direction",):
                if normalized.get(key) is not None:
                    normalized[key] = self._pair(normalized[key], key)
            if normalized.get("linear_drop_shape") is not None:
                normalized["linear_drop_shape"] = self._size_or_shape(
                    normalized["linear_drop_shape"], "linear_drop_shape"
                )
            return normalized

        if method == "isometric_split":
            if normalized.get("steps") is not None:
                normalized["steps"] = self._pairs(normalized["steps"], "steps")
            return normalized

        if method == "mix":
            if normalized.get("split_area") is not None:
                normalized["split_area"] = self._shape(normalized["split_area"])
            return normalized

        if method == "merge":
            droplet_ids = normalized.get("droplet_ids")
            if isinstance(droplet_ids, (int, float, str)):
                normalized["droplet_ids"] = [int(droplet_ids)]
            elif isinstance(droplet_ids, (list, tuple)):
                normalized["droplet_ids"] = [int(item) for item in droplet_ids]
            else:
                raise DropLogicMCPError(
                    "merge droplet_ids must be an integer or a list of integers."
                )
            if isinstance(normalized.get("target"), list):
                normalized["target"] = self._pair(normalized["target"], "target")
            elif isinstance(normalized.get("target"), str):
                normalized["target"] = int(normalized["target"])
            return normalized

        if method == "correct_droplet_position":
            if normalized.get("correct_pos") is not None:
                normalized["correct_pos"] = self._pair(
                    normalized["correct_pos"], "correct_pos"
                )
            return normalized

        if method == "verify_droplets":
            if isinstance(normalized.get("droplet_ids"), tuple):
                normalized["droplet_ids"] = list(normalized["droplet_ids"])
            return normalized

        if method == "push_frame":
            return normalized

        return normalized

    @staticmethod
    def _first_not_none(*values: Any, default: Any = None) -> Any:
        for value in values:
            if value is not None:
                return value
        return default

    @staticmethod
    def _preset_slug(value: Any) -> str:
        text = str(value or "").strip().lower()
        pieces = []
        current = []
        for char in text:
            if char.isalnum():
                current.append(char)
            elif current:
                pieces.append("".join(current))
                current = []
        if current:
            pieces.append("".join(current))
        return "_".join(pieces) or "preset"

    def _get_imaging_preset_for_channel(
        self,
        channel: Optional[str] = None,
        preset: Optional[str] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        raw = str(preset or channel or "").strip()
        if not raw:
            return None, None

        candidates: List[Tuple[str, str]] = []
        normalized = raw.lower().replace("/", ".")
        if normalized.startswith("presets."):
            normalized = normalized[len("presets."):]
        parts = [part for part in normalized.split(".") if part]
        if len(parts) == 2:
            candidates.append((parts[0], parts[1]))

        slug = self._preset_slug(raw)
        candidates.extend(
            [
                ("imaging", raw),
                ("imaging", normalized),
                ("imaging", slug),
                ("imaging", f"microscope_{slug}"),
            ]
        )

        seen = set()
        for category, name in candidates:
            key = (category, name)
            if key in seen:
                continue
            seen.add(key)
            try:
                return self._get_named_preset(category, name), f"{category}.{name}"
            except DropLogicMCPError:
                continue
        return None, None

    def _current_microscope_imaging_profile(self, channel: Optional[str]) -> Dict[str, Any]:
        state = getattr(self.require_system(), "state", {}) or {}
        microscope_settings = dict(state.get("microscope_settings") or {})
        light_settings = dict(state.get("light_settings") or {})
        resolved_channel = str(
            channel
            or microscope_settings.get("current_channel")
            or "Brightfield"
        )
        return {
            "channel": resolved_channel,
            "auto_exposure": bool(microscope_settings.get("auto_exposure", False)),
            "exposure_time": int(self._first_not_none(microscope_settings.get("exposure_time"), default=0)),
            "gain": int(self._first_not_none(microscope_settings.get("gain"), default=0)),
            "coaxial_intensity": int(self._first_not_none(light_settings.get("coaxial_intensity"), default=0)),
            "ring_intensity": int(self._first_not_none(light_settings.get("ring_intensity"), default=0)),
            "light_on": bool(light_settings.get("light_on", False)),
            "source": "current_state_fallback",
        }

    def _profile_from_imaging_preset(
        self,
        preset_data: Dict[str, Any],
        preset_path: Optional[str],
        requested_channel: Optional[str] = None,
    ) -> Dict[str, Any]:
        microscope_settings = dict(preset_data.get("microscope_settings") or {})
        light_settings = dict(preset_data.get("light_settings") or {})
        channel = str(preset_data.get("channel") or requested_channel or "Brightfield")
        return {
            "channel": channel,
            "auto_exposure": bool(
                self._first_not_none(
                    microscope_settings.get("auto_exposure"),
                    preset_data.get("auto_exposure"),
                    default=False,
                )
            ),
            "exposure_time": int(
                self._first_not_none(
                    microscope_settings.get("exposure_time"),
                    preset_data.get("exposure_time"),
                    default=0,
                )
            ),
            "gain": int(
                self._first_not_none(
                    microscope_settings.get("gain"),
                    preset_data.get("gain"),
                    default=0,
                )
            ),
            "coaxial_intensity": int(
                self._first_not_none(
                    light_settings.get("coaxial_intensity"),
                    preset_data.get("coaxial_intensity"),
                    default=0,
                )
            ),
            "ring_intensity": int(
                self._first_not_none(
                    light_settings.get("ring_intensity"),
                    preset_data.get("ring_intensity"),
                    default=0,
                )
            ),
            "light_on": bool(
                self._first_not_none(
                    light_settings.get("light_on"),
                    preset_data.get("light_on"),
                    default=(
                        int(self._first_not_none(light_settings.get("coaxial_intensity"), preset_data.get("coaxial_intensity"), default=0)) > 0
                        or int(self._first_not_none(light_settings.get("ring_intensity"), preset_data.get("ring_intensity"), default=0)) > 0
                    ),
                )
            ),
            "streamer_source": str(preset_data.get("streamer_source") or "microscope"),
            "preset": preset_path,
        }

    def _resolve_microscope_imaging_profile(
        self,
        channel: Optional[str] = None,
        preset: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        overrides = dict(overrides or {})
        requested_channel = str(
            overrides.get("channel")
            or overrides.get("name")
            or channel
            or ""
        ).strip()
        requested_preset = str(overrides.get("preset") or preset or "").strip()

        preset_data, preset_path = self._get_imaging_preset_for_channel(
            channel=requested_channel or channel,
            preset=requested_preset or None,
        )
        if preset_data is not None:
            profile = self._profile_from_imaging_preset(
                preset_data,
                preset_path,
                requested_channel=requested_channel or channel,
            )
        else:
            profile = self._current_microscope_imaging_profile(
                requested_channel or channel
            )

        microscope_overrides = dict(overrides.get("microscope_settings") or {})
        light_overrides = dict(overrides.get("light_settings") or {})
        if overrides.get("channel") is not None or overrides.get("name") is not None:
            profile["channel"] = str(overrides.get("channel") or overrides.get("name"))
        for key in ("auto_exposure", "exposure_time", "gain"):
            value = self._first_not_none(
                overrides.get(key),
                microscope_overrides.get(key),
            )
            if value is not None:
                profile[key] = value
        for key in ("coaxial_intensity", "ring_intensity"):
            value = self._first_not_none(
                overrides.get(key),
                light_overrides.get(key),
            )
            if value is not None:
                profile[key] = value

        passthrough_skip = {
            "channel",
            "name",
            "preset",
            "microscope_settings",
            "light_settings",
            "auto_exposure",
            "exposure_time",
            "gain",
            "coaxial_intensity",
            "ring_intensity",
        }
        for key, value in overrides.items():
            if key not in passthrough_skip and value is not None:
                profile[key] = value

        channel_name = str(profile.get("channel") or requested_channel or channel or "Brightfield")
        profile["channel"] = channel_name
        profile["auto_exposure"] = bool(profile.get("auto_exposure", False))
        profile["exposure_time"] = int(profile.get("exposure_time", 0))
        profile["gain"] = int(profile.get("gain", 0))
        profile["coaxial_intensity"] = int(profile.get("coaxial_intensity", 0))
        profile["ring_intensity"] = int(profile.get("ring_intensity", 0))
        profile["light_on"] = bool(profile.get("light_on", False))
        if channel_name.lower() == "fam":
            profile["mode"] = "fluorescence"
        else:
            profile.setdefault("mode", "brightfield")
        return profile

    def _normalize_imaging_channels(self, channels: Optional[List[Any]]) -> List[Dict[str, Any]]:
        if channels is None:
            channels = ["Brightfield", "FAM"]

        profiles = []
        for item in channels:
            if isinstance(item, str):
                profile = self._resolve_microscope_imaging_profile(channel=item)
            elif isinstance(item, dict):
                channel = str(item.get("channel", item.get("name", ""))).strip()
                preset = str(item.get("preset", "")).strip()
                if not channel and not preset:
                    raise DropLogicMCPError("Each imaging channel dict needs 'channel' or 'name'.")
                profile = self._resolve_microscope_imaging_profile(
                    channel=channel or None,
                    preset=preset or None,
                    overrides=item,
                )
            else:
                raise DropLogicMCPError(
                    "channels must contain strings or channel profile objects."
                )
            profiles.append(profile)

        return profiles

    def _pair(self, value: Iterable[int], name: str) -> tuple:
        if value is None:
            raise DropLogicMCPError(f"{name} is required.")
        items = list(value)
        if len(items) != 2:
            raise DropLogicMCPError(f"{name} must contain exactly two integers.")
        return int(items[0]), int(items[1])

    def _pairs(self, value: Iterable[Iterable[int]], name: str) -> List[tuple]:
        return [self._pair(item, name) for item in value]

    def _shape(self, value: Iterable[Iterable[int]]) -> set:
        return {self._pair(item, "shape coordinate") for item in value}

    def _size_or_shape(self, value: Any, name: str):
        if isinstance(value, (list, tuple)) and len(value) == 2 and all(
            isinstance(item, (int, float)) for item in value
        ):
            return self._pair(value, name)
        return self._shape(value)

    def _summarize_state_value(self, value: Any, max_list_items: int = 20) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value

        if isinstance(value, np.generic):
            return value.item()

        if isinstance(value, np.ndarray):
            if value.ndim == 2 and value.size > 512:
                return self._matrix_compact_representation(
                    value,
                    source="state_summary",
                    include_ranges=True,
                    include_active_cells=False,
                    include_hash=True,
                )
            summary = {
                "type": "ndarray",
                "shape": list(value.shape),
                "dtype": str(value.dtype),
            }
            if value.size:
                summary["nonzero"] = int(np.count_nonzero(value))
                try:
                    summary["min"] = self.to_jsonable(np.min(value))
                    summary["max"] = self.to_jsonable(np.max(value))
                except Exception:
                    pass
            return summary

        if is_dataclass(value):
            return self._summarize_state_value(asdict(value), max_list_items=max_list_items)

        if isinstance(value, dict):
            return {str(k): self._summarize_state_value(v, max_list_items=max_list_items) for k, v in value.items()}

        if isinstance(value, tuple):
            return [self._summarize_state_value(item, max_list_items=max_list_items) for item in value]

        if isinstance(value, list):
            matrix_array = self._list_matrix_array(value)
            if matrix_array is not None:
                return self._matrix_compact_representation(
                    matrix_array,
                    source="state_summary",
                    include_ranges=True,
                    include_active_cells=False,
                    include_hash=True,
                )
            if len(value) > max_list_items:
                sample = value[: min(5, len(value))]
                return {
                    "type": "list",
                    "length": len(value),
                    "sample": [self._summarize_state_value(item, max_list_items=max_list_items) for item in sample],
                }
            return [self._summarize_state_value(item, max_list_items=max_list_items) for item in value]

        if isinstance(value, set):
            items = list(value)
            if len(items) > max_list_items:
                items = items[: min(5, len(items))]
                return {
                    "type": "set",
                    "length": len(value),
                    "sample": [self._summarize_state_value(item, max_list_items=max_list_items) for item in items],
                }
            return [self._summarize_state_value(item, max_list_items=max_list_items) for item in items]

        if hasattr(value, "__dict__"):
            payload = {
                key: val
                for key, val in vars(value).items()
                if not key.startswith("_")
            }
            payload["type"] = type(value).__name__
            return self._summarize_state_value(payload, max_list_items=max_list_items)

        return str(value)

    @staticmethod
    def _normalize_voltage_values(value: Any) -> List[int]:
        if value is None:
            return []
        if isinstance(value, np.ndarray):
            value = value.tolist()
        if isinstance(value, np.generic):
            value = value.item()
        if isinstance(value, (int, float, str)):
            try:
                return [int(float(value))]
            except (TypeError, ValueError):
                return []
        if isinstance(value, (list, tuple)):
            values: List[int] = []
            for item in value:
                try:
                    values.append(int(float(item)))
                except (TypeError, ValueError):
                    continue
            return values
        return []

    @staticmethod
    def _matrix_voltage_payload(
        values: List[int],
        ok: bool,
        source: str,
        state_voltage: Any = None,
    ) -> Dict[str, Any]:
        values = [int(value) for value in values]
        all_equal = bool(values) and all(value == values[0] for value in values)
        if all_equal:
            display = f"{values[0]} V x{len(values)}"
        elif values:
            display = f"{'/'.join(str(value) for value in values)} V"
        else:
            display = "-"
        return {
            "ok": bool(ok),
            "source": source,
            "values": values,
            "voltage": values[0] if values else state_voltage,
            "count": len(values),
            "all_equal": all_equal,
            "display": display,
            "state_voltage": state_voltage,
        }

        return str(value)

    def _list_matrix_array(self, value: List[Any]) -> Optional[np.ndarray]:
        if len(value) < 16 or not all(isinstance(row, (list, tuple, np.ndarray)) for row in value):
            return None
        row_lengths = [len(row) for row in value]
        if not row_lengths or min(row_lengths) < 16 or len(set(row_lengths)) != 1:
            return None
        try:
            array = np.asarray(value)
        except Exception:
            return None
        if array.ndim != 2 or array.size <= 512:
            return None
        if not np.issubdtype(array.dtype, np.number) and array.dtype != np.bool_:
            return None
        return array

    def to_jsonable(self, value: Any) -> Any:
        """Convert DropLogic/numpy objects into JSON-safe data."""
        if value is None or isinstance(value, (str, int, float, bool)):
            return value

        if isinstance(value, np.generic):
            return value.item()

        if isinstance(value, np.ndarray):
            if value.size <= 512:
                return value.tolist()
            return {
                "type": "ndarray",
                "shape": list(value.shape),
                "dtype": str(value.dtype),
                "min": self.to_jsonable(np.min(value)) if value.size else None,
                "max": self.to_jsonable(np.max(value)) if value.size else None,
                "nonzero": int(np.count_nonzero(value)),
            }

        if is_dataclass(value):
            payload = asdict(value)
            payload["type"] = type(value).__name__
            return self.to_jsonable(payload)

        if isinstance(value, dict):
            return {str(k): self.to_jsonable(v) for k, v in value.items()}

        if isinstance(value, (list, tuple, set)):
            return [self.to_jsonable(item) for item in value]

        if hasattr(value, "__dict__"):
            payload = {
                key: val
                for key, val in vars(value).items()
                if not key.startswith("_")
            }
            payload["type"] = type(value).__name__
            return self.to_jsonable(payload)

        return str(value)
