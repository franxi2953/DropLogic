import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from test_runtime_checkpoint import runtime
from droplogic.utils.advanced_drop.common import create_droplet
from droplogic.utils.advanced_drop.checkpoint import read_checkpoint
from droplogic.utils.advanced_drop.experiment_state import LatestExperiment


class ExperimentStateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = str(Path(self.directory.name) / "config.json")
        self.instances = []
        self.addCleanup(self.stop_stores)

    def stop_stores(self):
        for r in self.instances:
            r._experiment_state.stop()

    def instance(self):
        r = runtime()
        r.config_file = self.config
        r._initialize_experiment_persistence()
        self.instances.append(r)
        r.system.get_queue_status = Mock(return_value={})
        r.system.state.update({
            "temperature": {"target": 25, "current": 24.2},
            "camera_settings": {"exposure_time": 72000, "gain": 0, "auto_exposure": True},
            "light_settings": {"light_on": False, "coaxial_intensity": 10, "ring_intensity": 0},
        })

        def apply(path, value):
            section, field = path.split(".", 1)
            r.system.state.setdefault(section, {})[field] = copy.deepcopy(value)
            return True
        r.system.update_state = Mock(side_effect=apply)
        r._experiment_state._snapshot = r._automatic_experiment_snapshot
        return r

    def populated(self):
        r = self.instance()
        a = r.system.advanced_drop
        a.droplets.append(create_droplet(7, (2, 2), (2, 3), width=2, height=2))
        a.plan.frames = [np.zeros((8, 8), dtype=int) for _ in range(3)]
        a.plan.frames[0][2:4, 2:4] = 1
        a.plan.frame_count = 3
        a.plan.droplet_trajectories = {7: [(2, 2), (2, 3), (2, 4)]}
        a.plan.active_droplets_per_frame = [[7], [7], [7]]
        a.executor.current_plan = a.plan
        a.executor.state.current_frame = 1
        a.executor.state.total_frames = 3
        a.executor.last_applied_frame_index = 0
        a.executor.last_applied_frame_plan = a.plan
        a.executor.last_applied_frame_matrix = a.plan.frames[0].copy()
        a.executor.last_applied_frame_droplets = copy.deepcopy(list(a.droplets))
        r.system.state["electrode_matrix"]["matrix"] = a.plan.frames[0].copy()
        self.assertTrue(r._experiment_state.flush())
        return r

    def test_new_runtime_restores_commands_plan_and_identity_then_can_extend(self):
        previous = self.populated()
        identity = previous._experiment_state.experiment_id
        new = self.instance()
        self.assertTrue(new._experiment_state.restore_required)
        self.assertFalse(new._experiment_state.flush(), "empty bootstrap must not overwrite saved state")
        result = new.restore_latest_experiment()
        self.assertTrue(result["ok"])
        self.assertEqual(new._experiment_state.experiment_id, identity)
        self.assertFalse(new._experiment_state.restore_required)
        commands = [call.args[0] for call in new.system.update_state.call_args_list]
        self.assertIn("electrode_matrix.matrix", commands)
        self.assertIn("temperature.target", commands)
        self.assertIn("camera_settings.exposure_time", commands)
        self.assertNotIn("temperature.current", commands)
        self.assertEqual(new.system.state["temperature"]["current"], 24.2)
        a = new.system.advanced_drop
        self.assertEqual(a.executor.state.current_frame, 1)
        self.assertFalse(a.executor.state.is_executing)
        self.assertEqual(a.droplets[0].id, 7)
        a.plan.frames.append(np.zeros((8, 8), dtype=int))
        a.plan.frame_count += 1
        self.assertTrue(new._experiment_state.flush())
        saved = read_checkpoint(new._experiment_state.path)
        self.assertEqual(saved["plan"]["frame_count"], 4)
        self.assertEqual(saved["experiment_id"], identity)

    def test_load_system_restores_by_default_without_confirmation(self):
        self.populated()
        new = self.instance()
        system = new.system
        new.system = None
        with patch("droplogic.hardware.simulator.Simulator", return_value=system):
            status = new.load_system("simulator")
        self.assertFalse(status["experiment_state"]["restore_required"])
        self.assertEqual(new.system.advanced_drop.executor.state.current_frame, 1)
        self.assertEqual(len(new.system.advanced_drop.droplets), 1)
        self.assertTrue(new.system.update_state.called)

    def test_full_voltage_profile_survives_legacy_scalar_state(self):
        previous = self.populated()
        profile = [60] + [55] * 8
        previous.system.state["electrode_matrix"]["voltage"] = 60
        previous.system.electrode_matrix = SimpleNamespace(matrix=SimpleNamespace(initialized_voltages=profile))
        self.assertTrue(previous._experiment_state.flush())
        new = self.instance()
        new.restore_latest_experiment()
        new.system.update_state.assert_any_call("electrode_matrix.voltage", profile)

    def test_real_matrix_restore_keeps_v3_and_v4_off(self):
        previous = self.populated()
        previous.system_name = "boxmini"
        profile = [60] + [55] * 8
        previous.system.electrode_matrix = SimpleNamespace(matrix=SimpleNamespace(initialized_voltages=profile))
        self.assertTrue(previous._experiment_state.flush())

        new = self.instance()
        new.system_name = "boxmini"
        new.restore_latest_experiment()
        new.system.update_state.assert_any_call(
            "electrode_matrix.voltage", [60, 55, 0, 0, 0, 0, 0, 0, 0]
        )

    def test_failed_command_preserves_saved_state_and_does_not_claim_restore(self):
        old = self.populated()
        original = Path(old._experiment_state.path).read_bytes()
        new = self.instance()
        new.system.update_state.return_value = False
        new.system.update_state.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "command rejected"):
            new.restore_latest_experiment()
        self.assertTrue(new._experiment_state.restore_required)
        self.assertTrue(new._experiment_state.status()["can_restore"])
        self.assertEqual(len(new.system.advanced_drop.droplets), 0)
        self.assertEqual(Path(old._experiment_state.path).read_bytes(), original)
        for operation in (new.start_plan, new.resume_plan, new.execute_until_breakpoint,
                          new.start_execute_until_breakpoint, new.execute_segment_to_breakpoint):
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(RuntimeError, "has not finished restoring"):
                    operation()

    def test_incomplete_frame_and_locked_planning_are_not_saved(self):
        r = self.populated()
        r.system.advanced_drop.executor.state.current_frame = 0
        self.assertFalse(r._experiment_state.flush())
        r.system.advanced_drop.executor.state.current_frame = 1
        locked, release = threading.Event(), threading.Event()
        def planning():
            with r._lock:
                locked.set()
                release.wait(3)
        thread = threading.Thread(target=planning)
        thread.start()
        try:
            self.assertTrue(locked.wait(2))
            self.assertFalse(r._experiment_state.flush())
        finally:
            release.set()
            thread.join(3)

    def test_explicit_new_experiment_archives_previous_copy(self):
        r = self.populated()
        identity = r._experiment_state.experiment_id
        r._experiment_state.start_new()
        self.assertNotEqual(r._experiment_state.experiment_id, identity)
        self.assertEqual(len(list(Path(self.directory.name).glob("*.previous"))), 1)

    def test_disk_failure_keeps_previous_checkpoint(self):
        r = self.populated()
        path = Path(r._experiment_state.path)
        original = path.read_bytes()
        with patch("droplogic.utils.advanced_drop.checkpoint.os.replace", side_effect=OSError("disk error")):
            self.assertFalse(r._experiment_state.flush())
        self.assertEqual(path.read_bytes(), original)
        self.assertIn("disk error", r._experiment_state.status()["error"])

    def test_background_melting_progress_and_saved_view_survive_restart(self):
        r = self.populated()
        r._melting_curve_status = {"routine_id": "melting-one", "running": True,
            "completed": False, "completed_steps": 3,
            "results": [{"index": 0, "ok": True}, {"index": 1, "ok": True}, {"index": 2, "ok": True}],
            "resume_spec": {"steps": [{"index": 3}], "options": {}, "stop_on_error": True}}
        r._melting_curve_thread = Mock()
        r._melting_curve_thread.is_alive.return_value = True
        r._get_visualizer_instance = Mock(return_value=Mock(electrode_overlay=False))
        r._streamer_source_name = Mock(return_value="camera")
        self.assertTrue(r._experiment_state.flush())
        new = self.instance()
        new.set_streamer_source = Mock(return_value={"ok": True})
        new.restore_latest_experiment()
        status = new.melting_curve_capture_status()
        self.assertEqual(status["completed_steps"], 3)
        self.assertEqual(status["routine_id"], "melting-one")
        self.assertFalse(status["running"])
        self.assertTrue(status["paused"])
        new.set_streamer_source.assert_called_once_with(source="camera", electrode_overlay=False, bring_to_front=False)

    def test_unreadable_existing_file_is_not_overwritten_automatically(self):
        path = Path(self.config).with_name("config.experiment.json.gz")
        path.write_bytes(b"incomplete")
        state = LatestExperiment(self.config)
        state._snapshot = Mock(return_value={})
        self.assertTrue(state.restore_required)
        self.assertFalse(state.flush())
        self.assertEqual(path.read_bytes(), b"incomplete")

    def test_live_experiment_and_physical_matrix_share_unified_runtime_state(self):
        runtime_path = Path(self.config).with_name("config.runtime-state.json")
        owner = SimpleNamespace(
            _runtime_state_file=str(runtime_path),
            _runtime_state={
                "format": "droplogic-runtime-state",
                "version": 2,
                "physical": {"electrode_matrix": {"matrix": {"shape": [2, 2], "cells": [[0, 0, 1]]}}},
                "application": {},
            },
        )
        owner._runtime_experiment_snapshot = lambda: owner._runtime_state["application"].get("experiment")

        def record(payload):
            owner._runtime_state["application"]["experiment"] = copy.deepcopy(payload)

        owner._record_runtime_experiment_snapshot = record
        owner.flush_state = lambda: runtime_path.write_text(json.dumps(owner._runtime_state)) or True
        payload = {
            "format": "droplogic-runtime", "version": 1, "created_at": "now",
            "system_name": "simulator", "executor": {"state": {"current_frame": 2}},
            "droplets": [], "plan": {"frame_count": 0},
        }
        state = LatestExperiment(self.config, runtime_state_owner=owner)
        state._snapshot = lambda: copy.deepcopy(payload)
        self.assertTrue(state.flush())
        envelope = json.loads(runtime_path.read_text())
        self.assertIn("physical", envelope)
        self.assertEqual(envelope["application"]["experiment"]["executor"]["state"]["current_frame"], 2)
        self.assertEqual(read_checkpoint(str(runtime_path))["system_name"], "simulator")


if __name__ == "__main__":
    unittest.main()
