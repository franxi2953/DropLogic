import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from droplogic.mcp import server
from droplogic.mcp.runtime import DropLogicMCPRuntime


class MCPDashboardSceneRefreshTests(unittest.TestCase):
    def test_action_paths_keep_event_spans_with_repeated_frame_ids(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        plan = SimpleNamespace(
            frames=[None] * 5,
            event_id_per_frame=["move-a", "move-a", "hold", "move-b", "move-b"],
            events=[
                [0, "move", {"event_id": "move-a", "droplet_id": 1}],
                [3, "move", {"event_id": "move-b", "droplet_id": 1}],
            ],
            droplet_trajectories={1: [[0, index] for index in range(5)]},
        )

        actions = runtime._execution_scene_action_paths(plan)

        self.assertEqual([action["frame_span"] for action in actions], [[0, 1], [3, 4]])
        self.assertEqual([action["paths"][0]["path"] for action in actions],
                         [[[0, 0], [0, 1]], [[0, 3], [0, 4]]])

    def test_runtime_tools_do_not_drive_dashboard_scene_refresh(self):
        class RuntimeStub:
            def __init__(self):
                self.hooks = []

            def on_tool_start(self, tool_name):
                self.hooks.append(("start", tool_name))

            def on_tool_success(self, tool_name):
                self.hooks.append(("success", tool_name))

            def refresh_dashboard_scene_after_tool(self, tool_name):
                raise AssertionError("tools must not trigger dashboard scene refresh")

            def set_matrix_cells(self):
                return {"ok": True}

        runtime = RuntimeStub()

        result = server._runtime_call(runtime.set_matrix_cells)

        self.assertEqual(result, {"ok": True})
        self.assertEqual(
            runtime.hooks,
            [("start", "set_matrix_cells"), ("success", "set_matrix_cells")],
        )

    def test_dashboard_scene_interval_defaults_and_clamps(self):
        env_key = "DROPLOGIC_DASHBOARD_SCENE_INTERVAL_SECONDS"
        previous = os.environ.pop(env_key, None)
        try:
            self.assertEqual(DropLogicMCPRuntime._dashboard_scene_interval(), 0.05)
            os.environ[env_key] = "0.001"
            self.assertEqual(DropLogicMCPRuntime._dashboard_scene_interval(), 0.05)
            os.environ[env_key] = "10"
            self.assertEqual(DropLogicMCPRuntime._dashboard_scene_interval(), 5.0)
            os.environ[env_key] = "not-a-number"
            self.assertEqual(DropLogicMCPRuntime._dashboard_scene_interval(), 0.05)
        finally:
            if previous is None:
                os.environ.pop(env_key, None)
            else:
                os.environ[env_key] = previous

    @patch.object(DropLogicMCPRuntime, "_build_front_panel_service")
    def test_dashboard_scene_snapshot_write_does_not_fsync(self, build_service):
        build_service.return_value = None
        runtime = DropLogicMCPRuntime()
        scene = {"available": True, "matrix": {"rows": 1, "columns": 1}}

        with tempfile.TemporaryDirectory() as temp_dir:
            runtime.dashboard_scene_path = os.path.join(temp_dir, "dashboard_scene.json")
            with patch.object(runtime, "dashboard_scene", return_value=scene), patch(
                "droplogic.mcp.runtime.os.fsync"
            ) as fsync:
                runtime.write_dashboard_scene_snapshot()

            fsync.assert_not_called()
            with open(runtime.dashboard_scene_path, "r", encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), scene)

    @patch.object(DropLogicMCPRuntime, "_build_front_panel_service")
    def test_unchanged_scene_is_not_rewritten_until_heartbeat(self, build_service):
        build_service.return_value = None
        runtime = DropLogicMCPRuntime()
        scene = {"available": True, "session_id": "s", "revision": "r1",
                 "dashboard_state_captured_at": 1.0, "frame": {"index": 4}}

        with tempfile.TemporaryDirectory() as temp_dir:
            runtime.dashboard_scene_path = os.path.join(temp_dir, "dashboard_scene.json")
            with patch.object(runtime, "dashboard_scene", return_value=scene), patch(
                "droplogic.mcp.runtime.os.replace", wraps=os.replace
            ) as replace:
                runtime.write_dashboard_scene_snapshot()
                runtime.write_dashboard_scene_snapshot()
                self.assertEqual(replace.call_count, 1)

                runtime._dashboard_scene_last_published_at -= 3.0
                runtime.write_dashboard_scene_snapshot()
                self.assertEqual(replace.call_count, 2)

                scene["revision"] = "r2"
                runtime.write_dashboard_scene_snapshot()
                self.assertEqual(replace.call_count, 3)


if __name__ == "__main__":
    unittest.main()
