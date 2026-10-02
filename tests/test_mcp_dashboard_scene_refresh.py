import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from droplogic.mcp import server
from droplogic.mcp.runtime import DropLogicMCPRuntime


class MCPDashboardSceneRefreshTests(unittest.TestCase):
    def test_timeline_cache_key_tracks_intermediate_path_points(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime.to_jsonable = lambda value: value
        plan = object()
        points = [[0, 0], [0, 1], [1, 1]]

        def key():
            return runtime._dashboard_scene_timeline_cache_key(
                plan, [], [], [], [], [], {1: points}, {}
            )

        first = key()
        points[1] = [1, 0]
        self.assertNotEqual(first, key())

    def test_catalog_keeps_inactive_droplet_metadata(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        active = SimpleNamespace(id=2, name="Product", description="", parent_ids=[1], active=True)
        historical = SimpleNamespace(id=1, name="Input", description="DNA in TE", parent_ids=[], active=False)
        advanced = SimpleNamespace(
            droplets=[historical, active],
            plan=SimpleNamespace(active_droplets_per_frame=[[2]]),
        )
        self.assertEqual(runtime._droplet_catalog(advanced), [
            {"id": 1, "name": "Input", "description": "DNA in TE", "parent_ids": [], "active": False},
            {"id": 2, "name": "Product", "description": "", "parent_ids": [1], "active": True},
        ])

    def test_timeline_cache_key_tracks_droplet_metadata(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime.to_jsonable = lambda value: value
        droplet = SimpleNamespace(id=1, origin_corner=(0, 0), target_corner=(0, 0),
                                  shape={(0, 0)}, name="Before", description="", parent_ids=[], active=True)
        plan = object()

        def key():
            return runtime._dashboard_scene_timeline_cache_key(
                plan, [], [], [], [], [droplet], {}, {}
            )

        first = key()
        droplet.name = "After"
        self.assertNotEqual(first, key())

    def test_cached_timeline_skips_event_span_index(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        plan = SimpleNamespace(frames=[object()], events=[], event_id_per_frame=[],
                               active_droplets_per_frame=[], droplet_trajectories={})
        runtime.system = SimpleNamespace(advanced_drop=SimpleNamespace(
            executor=None, plan=plan, droplets=[]
        ))
        runtime._dashboard_timeline_cache_key = ("unchanged",)
        cached = {"available": True, "frames": []}
        runtime._dashboard_timeline_cache = cached
        with patch.object(runtime, "_advanced_drop_timeline_status", return_value={}), \
             patch.object(runtime, "_dashboard_scene_timeline_cache_key", return_value=("unchanged",)), \
             patch.object(runtime, "_execution_scene_event_span_index",
                          side_effect=AssertionError("index rebuilt on cache hit")):
            self.assertIs(runtime._dashboard_scene_timeline(), cached)

    def test_scene_revision_changes_when_path_geometry_changes(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime.system = SimpleNamespace(advanced_drop=SimpleNamespace(executor=None, plan=None))
        runtime.system_name = "boxmini"
        runtime.session_id = "session"
        points = [[0, 0], [0, 1], [1, 1]]

        def droplets(**_kwargs):
            return [{"id": 1, "position": [0, 0], "target": [1, 1],
                     "bbox": None, "path": list(points)}]

        def actions(_plan, **_kwargs):
            return [{"id": "move", "type": "move", "frame_span": [0, 2],
                     "paths": [{"path": list(points)}]}]

        with patch.object(runtime, "_execution_scene_coordinate_mapping", return_value=None), \
             patch.object(runtime, "matrix_summary", return_value={"matrix_values_sha256": "same"}), \
             patch.object(runtime, "_execution_scene_frame_source", return_value=(0, None, "state", {})), \
             patch.object(runtime, "_execution_scene_current_event", return_value=None), \
             patch.object(runtime, "_execution_scene_droplets", side_effect=droplets), \
             patch.object(runtime, "_execution_scene_action_paths", side_effect=actions), \
             patch.object(runtime, "plan_summary", return_value={"available": False}), \
             patch.object(runtime, "_advanced_drop_timeline_status", return_value={}):
            first = runtime.execution_scene(include_action_paths=True)
            points[1] = [1, 0]
            second = runtime.execution_scene(include_action_paths=True)

        self.assertNotEqual(first["revision"], second["revision"])
        self.assertNotEqual(first["plan"]["path_revision"], second["plan"]["path_revision"])

    def test_executor_progress_does_not_change_visual_revision(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        progress = {"current_frame": 1, "frames_executed": 1, "is_executing": True}
        executor = SimpleNamespace(status=lambda: dict(progress), current_plan=None,
                                   last_applied_frame_plan=None)
        runtime.system = SimpleNamespace(advanced_drop=SimpleNamespace(executor=executor, plan=None))
        runtime.system_name = "boxmini"
        runtime.session_id = "session"
        with patch.object(runtime, "_execution_scene_coordinate_mapping", return_value=None), \
             patch.object(runtime, "matrix_summary", return_value={"matrix_values_sha256": "same"}), \
             patch.object(runtime, "_execution_scene_frame_source", return_value=(0, None, "state", {})), \
             patch.object(runtime, "_execution_scene_current_event", return_value=None), \
             patch.object(runtime, "_execution_scene_droplets", return_value=[]), \
             patch.object(runtime, "plan_summary", return_value={"available": False}), \
             patch.object(runtime, "_advanced_drop_timeline_status", return_value={}):
            first = runtime.execution_scene()["revision"]
            progress["current_frame"] = 2
            progress["frames_executed"] = 2
            second = runtime.execution_scene()["revision"]
        self.assertEqual(first, second)

    def test_stage_live_readback_rejects_missing_axis(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        reads = {"X": 10, "Y": None, "Z": 30}
        runtime.system = SimpleNamespace(xy_stage=SimpleNamespace(
            get_live_position=lambda axis: reads[axis],
            get_position=lambda axis: self.fail("cached position was used"),
        ))
        self.assertIsNone(runtime._read_stage_live_position())
        reads["Y"] = 20
        self.assertEqual(runtime._read_stage_live_position(), {"X": 10, "Y": 20, "Z": 30})

        runtime.system = SimpleNamespace(xy_stage=SimpleNamespace(
            get_position=lambda axis: self.fail("cached position was used"),
        ))
        self.assertIsNone(runtime._read_stage_live_position())

    def test_explicit_small_stage_move_is_not_skipped(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        stage = SimpleNamespace(get_position=lambda axis: 0,
                                is_motion_complete=lambda axis: True)
        commands = []
        system = SimpleNamespace(xy_stage=stage,
                                 update_state=lambda path, value: commands.append((path, value)) or {
                                     "success": True, "key": path, "enqueued_at": 123.0,
                                     "priority": "CRITICAL"})
        runtime.system = system
        result = runtime.move_stage(position={"X": 100, "Y": 0, "Z": 0},
                                    wait_for_queue=False, wait_for_completion=False)
        self.assertEqual(commands, [("xy_stage.position", {"X": 100, "Y": 0, "Z": 0})])
        self.assertNotIn("skipped", result)
        self.assertEqual(result["stage_enqueued_at"], 123.0)
        self.assertEqual(result["stage_queue_priority"], "CRITICAL")

    def test_guard_health_skips_expensive_module_and_executor_status(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        worker = SimpleNamespace(is_alive=lambda: True)
        executor = SimpleNamespace(status=lambda: self.fail("executor status called"))
        runtime.system = SimpleNamespace(
            _queue_workers={"HIGH": worker},
            advanced_drop=SimpleNamespace(executor=executor),
        )
        runtime.session_id = "session"
        runtime.system_name = "boxmini"
        runtime.last_error = None

        with patch.object(runtime, "module_busy_status", side_effect=AssertionError("module status called")):
            health = runtime.health_check(detail="guard")

        self.assertTrue(health["ok"])
        self.assertEqual(health["queue_workers"], {"HIGH": {"alive": True}})
        self.assertNotIn("modules", health)
        self.assertNotIn("executor", health)

    def test_guard_health_rejects_dead_worker(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime.system = SimpleNamespace(_queue_workers={"HIGH": SimpleNamespace(is_alive=lambda: False)})
        runtime.session_id = "session"
        runtime.system_name = "boxmini"
        runtime.last_error = None

        health = runtime.health_check(detail="guard")

        self.assertFalse(health["ok"])
        self.assertEqual(health["recommended_action"], "restart_system")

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

    def test_stage_readback_does_not_republish_unchanged_scene(self):
        scene = {"available": True, "session_id": "s", "revision": "r1",
                 "dashboard_state_captured_at": 1.0, "frame": {"index": 4},
                 "state": {"value": {"xy_stage": {"position": {"X": 10, "Y": 20, "Z": 30}}}}}
        moved = {**scene, "state": {"value": {"xy_stage": {
            "position": {"X": 11, "Y": 20, "Z": 30}}}}}
        self.assertEqual(
            DropLogicMCPRuntime._dashboard_scene_publish_key(scene, "scene.json"),
            DropLogicMCPRuntime._dashboard_scene_publish_key(moved, "scene.json"),
        )

    def test_dashboard_scene_does_not_poll_stage_on_scene_cadence(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime._dashboard_scene_interval_seconds = 0.05
        runtime._dashboard_state_interval_seconds = 1.0
        cached_state = {"value": {"xy_stage": {"position": {"X": 10, "Y": 20, "Z": 30}}}}
        with patch.object(runtime, "execution_scene", return_value={"available": True}), \
             patch.object(runtime, "_dashboard_live_state_snapshot", return_value={"state": cached_state}), \
             patch.object(runtime, "_read_stage_position") as read_stage, \
             patch.object(runtime, "_dashboard_scene_timeline", return_value={}):
            scene = runtime.dashboard_scene()
        read_stage.assert_not_called()
        self.assertEqual(scene["state"]["value"]["xy_stage"]["position"],
                         {"X": 10, "Y": 20, "Z": 30})
        self.assertEqual(cached_state["value"]["xy_stage"]["position"],
                         {"X": 10, "Y": 20, "Z": 30})


if __name__ == "__main__":
    unittest.main()
