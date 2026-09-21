import threading
import time
import unittest
from types import SimpleNamespace

from droplogic.mcp.runtime import DropLogicMCPRuntime


class ExecutionWaitObservationTests(unittest.TestCase):
    def runtime(self, status, previous=None):
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime._execution_wait_lock = threading.RLock()
        runtime._execution_wait_thread = None
        runtime._execution_wait_status = previous
        executor = SimpleNamespace(status=lambda: dict(status))
        runtime.require_executor = lambda: executor
        return runtime

    def test_stale_completed_wait_cannot_describe_current_running_executor(self):
        state = {"execution_id": "new", "is_executing": True, "current_frame": 42, "total_frames": 116, "frame_delay": 1}
        runtime = self.runtime(state, {"wait_id": "old", "running": False, "completed": True, "reason": "breakpoint_reached"})
        result = runtime.execution_wait_status()
        self.assertTrue(result["running"])
        self.assertFalse(result["completed"])
        self.assertEqual(result["wait_scope"], "active_executor")
        self.assertEqual(result["wait_id"], "executor:new")
        self.assertEqual(result["previous_wait"]["wait_id"], "old")
        self.assertGreater(result["recommended_wait_seconds"], 0)

    def test_wait_without_background_job_really_waits_and_stops_on_completion(self):
        state = {"execution_id": "new", "is_executing": True, "current_frame": 1, "total_frames": 2, "frame_delay": 1}
        runtime = self.runtime(state)
        timer = threading.Timer(0.08, lambda: state.update(is_executing=False, current_frame=2))
        timer.start()
        started = time.monotonic()
        try:
            result = runtime.execution_wait_status(wait_seconds=1, poll_interval_seconds=0.05)
        finally:
            timer.join()
        self.assertGreater(time.monotonic() - started, 0.05)
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertTrue(result["completed"])
        self.assertFalse(result["running"])
        self.assertEqual(result["status_wait"]["return_reason"], "wait_completed")

    def test_active_background_wait_remains_authoritative(self):
        state = {"execution_id": "exec", "is_executing": True, "current_frame": 1, "total_frames": 116}
        runtime = self.runtime(state, {"wait_id": "wait-1", "running": True, "completed": False, "target_frame": 40})
        result = runtime.execution_wait_status()
        self.assertEqual(result["wait_id"], "wait-1")
        self.assertEqual(result["target_frame"], 40)
        self.assertTrue(result["running"])

    def test_pause_and_frame_error_are_not_completion(self):
        state = {"execution_id": "exec", "is_executing": True, "current_frame": 1, "total_frames": 3}
        runtime = self.runtime(state)
        runtime.execution_wait_status()
        state["is_executing"] = False
        self.assertFalse(runtime.execution_wait_status()["completed"])
        state.update(current_frame=3, last_frame={"error": "matrix queue failed"})
        self.assertFalse(runtime.execution_wait_status()["ok"])
