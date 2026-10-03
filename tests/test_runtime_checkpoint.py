import copy
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from droplogic.mcp.runtime import DropLogicMCPRuntime, DropLogicMCPError
from droplogic.utils.advanced_drop import AdvancedDrop
from droplogic.utils.advanced_drop.common import create_droplet
from droplogic.utils.advanced_drop.checkpoint import read_checkpoint, write_checkpoint


def runtime():
    with patch.object(DropLogicMCPRuntime, "_build_front_panel_service", return_value=None):
        result = DropLogicMCPRuntime()
    result.system_name = "simulator"
    result.system = SimpleNamespace(state={"electrode_matrix": {"matrix": np.zeros((8, 8), dtype=int)}},
                                    logger=Mock(), update_state=Mock())
    AdvancedDrop(result.system)
    result._wait_for_hardware_queue_empty = Mock(return_value={"ok": True})
    return result


class RuntimeCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = str(Path(self.directory.name) / "state.json.gz")
        self.runtime = runtime()
        a = self.runtime.system.advanced_drop
        a.droplets.append(create_droplet(7, (2, 2), (2, 4), width=2, height=2))
        a.plan.frames = [np.zeros((8, 8), dtype=int) for _ in range(3)]
        a.plan.frames[0][2:4, 2:4] = 1
        a.plan.frame_count = 3
        a.plan._next_event_id = 42
        a.plan.droplet_trajectories = {7: [(2, 2), (2, 3), (2, 4)]}
        a.plan.active_droplets_per_frame = [[7], [7], [7]]
        a.executor.current_plan = a.plan
        a.executor.state.current_frame = 1
        a.executor.state.total_frames = 3
        a.executor.state.frames_executed = 1
        a.executor.last_applied_frame_index = 0
        a.executor.last_applied_frame_plan = a.plan
        a.executor.last_applied_frame_matrix = a.plan.frames[0].copy()
        a.executor.last_applied_frame_active_droplet_ids = [7]
        a.executor.last_applied_frame_droplets = copy.deepcopy(list(a.droplets))
        a.executor.stage_tracking_mode = "fixed_stage"
        a.executor.fixed_stage_position = {"X": 100, "Y": 200}
        self.runtime.system.state["electrode_matrix"]["matrix"] = a.plan.frames[0].copy()

    def test_fresh_runtime_restores_next_frame_without_hardware_replay(self):
        self.runtime.save_runtime_checkpoint(self.path)
        new = runtime()
        new.system.state = copy.deepcopy(self.runtime.system.state)
        result = new.restore_runtime_checkpoint(self.path, restore_hardware=False)
        self.assertEqual(result["next_frame"], 1)
        self.assertTrue(result["paused"])
        new.system.update_state.assert_not_called()
        executor = new.system.advanced_drop.executor
        self.assertEqual(executor.stage_tracking_mode, "fixed_stage")
        self.assertEqual(new.system.advanced_drop.plan._next_event_id, 42)
        self.assertEqual(executor.last_applied_frame_active_droplet_ids, [7])
        self.assertEqual(new.system.advanced_drop.droplets[0].shape, {(0,0),(0,1),(1,0),(1,1)})
        # Real resume() and loop: only frames 1 and 2 may execute.
        applied = []
        executor._execute_frame = lambda frame: applied.append(frame)
        executor.frame_delay = 0
        executor.resume()
        executor.executor_thread.join(timeout=2)
        self.assertEqual(applied, [1, 2])

    def test_nested_plan_sets_survive_checkpoint(self):
        plan = self.runtime.system.advanced_drop.plan
        plan.events = [(0, "move", {"event_id": 41, "blocked": {(2, 3), (1, 4)}})]
        self.runtime.save_runtime_checkpoint(self.path)
        saved = read_checkpoint(self.path)
        self.assertEqual(saved["plan"]["events"][0][2]["blocked"], [[1, 4], [2, 3]])
        self.assertEqual(saved["executor"]["last_applied_frame_plan"]["events"][0][2]["blocked"], [[1, 4], [2, 3]])

    def test_push_frame_keeps_external_event_label_separate_from_numeric_id(self):
        advanced = self.runtime.system.advanced_drop
        advanced.push_frame(event_type="reconfigure", event_data={"event_id": "reconfigure_c2_compact_23"})
        event = advanced.plan.events[-1]
        self.assertIsInstance(event[2]["event_id"], int)
        self.assertEqual(event[2]["external_event_id"], "reconfigure_c2_compact_23")
        self.assertEqual(event[2]["event_id"], advanced.plan.event_id_per_frame[-1])

    def test_extend_plan_accepts_legacy_textual_event_id(self):
        advanced = self.runtime.system.advanced_drop
        existing = advanced.plan
        existing.events = [(0, "reconfigure", {"event_id": "reconfigure_c2_compact_23"})]
        existing.event_id_per_frame = [7, 7, 7]
        new = copy.deepcopy(existing)
        new.events = [(0, "move", {"event_id": 2, "frame_span": (0, 2)})]
        new.event_id_per_frame = [2, 2, 2]
        combined = advanced.extend_plan(existing, new)
        self.assertEqual(combined.events[0][2]["event_id"], 7)
        self.assertEqual(combined.events[0][2]["external_event_id"], "reconfigure_c2_compact_23")
        self.assertEqual(combined.events[-1][2]["event_id"], 8)
        self.assertEqual(combined.event_id_per_frame[-3:], [8, 8, 8])

    def test_matrix_mismatch_does_not_modify_plan(self):
        self.runtime.save_runtime_checkpoint(self.path)
        new = runtime()
        original = new.system.advanced_drop.plan
        with self.assertRaisesRegex(DropLogicMCPError, "matrix differs"):
            new.restore_runtime_checkpoint(self.path, restore_hardware=False)
        self.assertIs(new.system.advanced_drop.plan, original)
        new.system.update_state.assert_not_called()

    def test_cursor_corruption_rejected_before_restore(self):
        self.runtime.save_runtime_checkpoint(self.path)
        payload = read_checkpoint(self.path)
        payload["executor"]["state"]["current_frame"] = 0
        write_checkpoint(self.path, payload)
        original = self.runtime.system.advanced_drop.plan
        with self.assertRaisesRegex(DropLogicMCPError, "cursor/applied-frame mismatch"):
            self.runtime.restore_runtime_checkpoint(self.path, restore_hardware=False)
        self.assertIs(self.runtime.system.advanced_drop.plan, original)

    def test_active_workers_prevent_checkpoint(self):
        self.runtime._melting_curve_thread = Mock()
        self.runtime._melting_curve_thread.is_alive.return_value = True
        with self.assertRaisesRegex(DropLogicMCPError, "still active"):
            self.runtime.save_runtime_checkpoint(self.path)
        self.assertFalse(Path(self.path).exists())

    def test_pause_and_resume_preserve_successful_melting_steps(self):
        r = self.runtime
        steps = [{"index": i, "target_c": 25 + i, "hold_seconds": 300, "tolerance_c": .2,
                  "settle_timeout_seconds": 600, "sample_interval_seconds": 5,
                  "require_settle": True, "max_samples": 20} for i in range(3)]
        options = {"capture_mode": "droplets"}
        r._melting_curve_status = {"routine_id": "original", "results": [], "running": True,
            "resume_spec": {"steps": steps, "options": options, "stop_on_error": True}}
        r._write_melting_curve_status_snapshot = Mock()
        r._temperature_hold_impl = Mock(return_value={"ok": True})
        captured = []

        def capture(step, *args, **kwargs):
            captured.append(step["index"])
            if step["index"] == 0:
                r.pause_melting_curve_capture()
            return {"ok": True}

        r._capture_melting_curve_step = capture
        r._run_melting_curve_capture("original", steps, True, options)
        self.assertEqual(captured, [0])
        self.assertTrue(r._melting_curve_status["paused"])
        self.assertFalse(r._melting_curve_status["completed"])
        self.assertNotIn("resume_spec", r.melting_curve_capture_status())
        r.save_runtime_checkpoint(self.path)
        new = runtime()
        new.system.state = copy.deepcopy(r.system.state)
        new.restore_runtime_checkpoint(self.path, restore_hardware=False)
        new._write_melting_curve_status_snapshot = Mock()
        new._temperature_hold_impl = Mock(return_value={"ok": True})
        new._capture_melting_curve_step = capture
        new.resume_melting_curve_capture()
        new._melting_curve_thread.join(timeout=2)
        self.assertEqual(captured, [0, 1, 2])
        self.assertTrue(new._melting_curve_status["completed"])
        self.assertEqual(new._melting_curve_status["routine_id"], "original")
        self.assertEqual(new._melting_curve_status["completed_steps"], 3)


if __name__ == "__main__":
    unittest.main()
