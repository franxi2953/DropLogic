"""Agent output contracts: bounded data, recoverable evidence and native images."""
import asyncio
import base64
import copy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from mcp import types

from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime
from droplogic.mcp.server import build_server
from droplogic.mcp.tool_results import image_result_for_mcp


def runtime():
    return DropLogicMCPRuntime()


def test_catalog_marks_ui_and_debug_without_removing_hardware_capabilities():
    r = runtime()
    r.allow_unsafe_tools = True
    server = build_server(r)
    catalog = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    assert "update_droplet_metadata" not in catalog
    assert "set_droplet_metadata" in catalog
    for name in ("bring_visualizer_to_front", "calibration_stage_jog", "advanced_drop_call"):
        assert catalog[name].meta["droplogic/exposure"]["harness"] is False
    for name in ("verify_droplets", "set_matrix_cells", "move_stage", "plan_merge", "detect_condensates", "module_call", "list_system_modules"):
        assert catalog[name].meta["droplogic/exposure"]["harness"] is True


@pytest.mark.parametrize("inline", [False, True])
def test_mcp_image_is_an_image_block_never_json_bytes(tmp_path, inline):
    data = b"image-bytes"
    path = tmp_path / "frame.png"
    path.write_bytes(data)
    payload = {"ok": True, "path": str(path), "shape": [2, 3, 3]}
    if inline:
        payload["base64"] = base64.b64encode(data).decode()
    original = copy.deepcopy(payload)
    result = image_result_for_mcp(payload)
    assert isinstance(result, types.CallToolResult)
    assert "base64" not in result.content[0].text
    assert base64.b64decode(result.content[1].data) == data
    assert result.content[1].type == "image"
    assert result.structuredContent["path"] == str(path)
    assert payload == original


def test_image_delivery_failure_preserves_tool_outcome(tmp_path):
    result = image_result_for_mcp({"ok": True, "path": str(tmp_path / "missing.png"), "detection_count": 12})
    assert result.structuredContent["ok"] is True
    assert result.structuredContent["detection_count"] == 12
    assert result.structuredContent["image_delivery_errors"]


def test_real_server_capture_sends_requested_images_on_native_channel(tmp_path):
    r = runtime()
    path = tmp_path / "capture.png"
    path.write_bytes(b"capture-bytes")
    r.capture_droplet_images = lambda **kw: {
        "ok": True, "metadata_path": "metadata.json", "metadata": {"audit": "x" * 50000},
        "captures": [{"droplet_id": 7, "moved": True, "captures": [{"channel": "FAM", "path": str(path)}]}],
    }
    server = build_server(r)
    result = asyncio.run(server.call_tool("capture_droplet_images", {"include_images": True}))
    assert isinstance(result, types.CallToolResult)
    assert [block.type for block in result.content] == ["text", "image"]
    assert "audit" not in result.content[0].text


def test_verification_keeps_unknown_attempts_positions_and_only_checked_droplets():
    r = runtime()
    movement = {"droplet_id": 7, "actual_position": {"X": 10, "Y": 20, "Z": 30},
                "target_position": {"X": 10, "Y": 20, "Z": 30}, "electrode_position": [4, 5], "motion_complete": True}
    records = [{"id": i, "verified": {7: True, 8: False, 9: None}.get(i), "current_position": [i, i],
                "shape": [[0, 0]] * 1000} for i in range(100)]
    r.require_advanced_drop = lambda: SimpleNamespace(
        verify_droplets=lambda **kw: ({7: True, 8: False, 9: None}, {7: "last.jpg"}),
        validator=SimpleNamespace(last_stage_movements=[movement]),
        last_verification_context={"frame_idx": 12, "expected_positions": {7: [4, 5]}},
        last_verification_attempts={7: [False, True, False]},
        last_verification_frame_files={7: ["a.jpg", "b.jpg", "c.jpg"]},
        droplets=SimpleNamespace(get_droplets_summary=lambda: {"droplets": records}),
    )
    output = r.verify_droplets(droplet_ids=[7, 8, 9])
    assert output["validation_results"] == {"7": True, "8": False, "9": None}
    assert output["stage_movements"] == [movement]
    assert output["attempts"]["7"] == [False, True, False]
    assert output["attempt_frame_files"]["7"] == ["a.jpg", "b.jpg", "c.jpg"]
    assert {d["id"]: d["verified"] for d in output["droplets"]["droplets"]} == {7: True, 8: False, 9: None}
    assert len(json.dumps(output)) < 2500
    assert "result" not in output


def test_melting_status_does_not_repeat_history_and_preserves_scientific_outcome():
    r = runtime()
    step = {"index": 31, "target_c": 40, "ok": False, "error": "capture failed",
            "samples": [{"temperature_c": 40}] * 500,
            "hold": {"final_temperature_c": 39.2, "final_within_tolerance": False,
                     "excursion_count": 2, "warning": "unstable", "samples": [{}] * 500},
            "capture": {"ok": False, "metadata_path": "images.json", "error_count": 1,
                        "errors_sample": ["focus failed"], "image_count": 3, "paths_sample": ["a.png"]}}
    status = {"ok": False, "metadata_path": "experiment.json", "results": [step] * 1000,
              "completed_steps": 1000, "last_capture": step["capture"]}
    original = copy.deepcopy(status)
    small = r._compact_melting_curve_status(status)
    assert len(json.dumps(small)) < 2000
    assert small["result_count"] == 1000
    assert small["last_result"]["index"] == 31
    assert small["last_result"]["hold"]["excursion_count"] == 2
    assert small["last_result"]["capture"]["errors_sample"] == ["focus failed"]
    assert status == original


def test_large_condensate_measurement_keeps_exact_counts_and_complete_artifact(tmp_path):
    r = runtime()
    detections = {(0.0, 0.0): [{"bbox": [1, 2, 3, 4], "confidence": .9}] * 1000,
                  (1.0, 1.0): []}
    r.require_advanced_drop = lambda: SimpleNamespace(detect_condensates=lambda **kw: (detections, np.zeros((2, 2, 3), dtype=np.uint8)))
    r._resolve_capture_file = lambda path, category: str(tmp_path / path)
    output = r.detect_condensates(return_annotated=True)
    assert output["detection_count"] == 1000
    assert sorted(output["detection_counts"].values()) == [0, 1000]
    assert output["detections_omitted"] == 936
    full = json.loads((tmp_path / output["detections_path"]).read_text())
    assert sum(len(group) for group in full.values()) == 1000
    assert len(json.dumps(output)) < 7000
    assert sum(len(group) for group in output["result"].values()) == 64
    assert (tmp_path / output["save_image_path"]).is_file()


def test_executor_controls_keep_failure_cursor_and_stage_mode_without_history():
    r = runtime()
    status = {"is_executing": False, "current_frame": 12, "total_frames": 20,
              "stage_tracking_mode": "fixed_stage", "fixed_stage_position": {"X": 3},
              "last_frame": {"error": "matrix command failed", "matrix_queue_wait": {
                  "ok": False, "attempts": [{}] * 1000, "queue_wait": {"hardware_errors": ["serial timeout"]}}},
              "recent_frame_history": [{"matrix": [[0] * 128] * 128}] * 10}
    executor = Mock(status=lambda: status)
    r.require_executor = lambda: executor
    for output in (r.stop_plan(force_stop=True), r.pause_plan(), r.add_breakpoint(13), r.clear_breakpoints()):
        assert output["current_frame"] == 12
        assert output["last_frame"]["error"] == "matrix command failed"
        assert output["last_frame"]["matrix_queue_wait"]["queue_wait"]["hardware_errors"] == ["serial timeout"]
        assert output["stage_tracking_mode"] == "fixed_stage"
        assert len(json.dumps(output)) < 2000


def test_stop_plan_requires_explicit_abort_flag():
    r = runtime()
    executor = Mock(status=lambda: {"is_executing": True, "current_frame": 3, "total_frames": 8})
    r.require_executor = lambda: executor
    with pytest.raises(DropLogicMCPError, match="force_stop=true"):
        r.stop_plan()
    with pytest.raises(DropLogicMCPError, match="force_stop=true"):
        r.stop_plan(force_stop=False)
    executor.stop.assert_not_called()
    r.stop_plan(force_stop=True)
    executor.stop.assert_called_once_with()

    server = build_server(runtime())
    catalog = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    assert catalog["stop_plan"].inputSchema["properties"]["force_stop"]["type"] == "boolean"


def test_plan_inspection_is_bounded_but_full_events_and_warnings_remain_available():
    r = runtime()
    plan = {"available": True, "events": [[i, "move", {"droplet_id": 7, "matrix": "x" * 5000}] for i in range(1000)],
            "transport_warnings": ["narrow droplet requires verification"], "trajectories": {"7": {"length": 20}}}
    r.plan_summary = lambda: plan
    small = r.plan_inspection()
    assert small["events_omitted"] == 994
    assert small["transport_warnings"] == plan["transport_warnings"]
    assert len(json.dumps(small)) < 1500
    assert r.plan_inspection("full") == plan
    assert r._compact_plan_for_status_summary(small) == small


def test_camera_action_keeps_acknowledgement_and_queue_failure():
    r = runtime()
    r.require_system = lambda: SimpleNamespace(update_state=lambda path, value: {
        "success": True, "key": path, "enqueued_at": 123, "value": "x" * 50000})
    r._wait_for_hardware_queue_empty = lambda **kw: {"ok": False, "timed_out": True}
    output = r.configure_camera_imaging()
    assert output["ok"] is False
    assert output["actions"][0]["result"]["enqueued_at"] == 123
    assert output["actions"][-1]["wait_for_hardware_queue"]["timed_out"] is True
    assert len(json.dumps(output)) < 1500


def test_dense_matrix_mutation_reports_diff_hash_and_queue_ack_without_matrix():
    r = runtime()
    matrix = np.zeros((128, 128), dtype=int)
    r.require_system = lambda: SimpleNamespace(
        state={"electrode_matrix": {"matrix": matrix}},
        update_state=lambda key, value: {"success": True, "key": key, "enqueued_at": 123, "value": value},
    )
    r._wait_for_hardware_queue_empty = lambda **kw: {"ok": True, "pending_commands": 0, "queues": {
        "HIGH": {"unfinished_tasks": 0, "last_command": {"path": "electrode_matrix.matrix", "value": matrix.tolist(), "queued_at": 123, "processed_at": 124}}}}
    output = r.set_matrix_cells(value=1, rectangles=[{"row_min": 0, "row_max": 127, "col_min": 0, "col_max": 127}], wait_for_queue=True)
    assert output["changed_cells"] == 16384
    assert output["matrix"]["active_count"] == 16384
    assert output["matrix"]["active_mask_sha256"]
    assert output["wait_for_hardware_queue"]["queues"]["HIGH"]["last_command"]["processed_at"] == 124
    assert len(json.dumps(output)) < 1800


def test_projected_execution_view_remains_ready_for_fixed_stage():
    r = runtime()
    r.visualizer_status = lambda: {}
    move = {"ok": True, "motion_complete": True, "target_position": {"X": 10, "Y": 20, "Z": 30},
            "actual_position": {"X": 10, "Y": 20, "Z": 30}}
    view = r._compact_execution_view_response(
        ok=True, mode="fixed_stage", stage_tracking_mode="fixed_stage", fixed_stage_position=move["target_position"],
        actions=[{"move_stage": move}], executor=SimpleNamespace(status=lambda: {}),
    )
    assert r._execution_view_ready_status("fixed_stage", view)["ready"] is True
    view["actions"][0]["move_stage"]["motion_complete"] = False
    assert r._execution_view_ready_status("fixed_stage", view)["ready"] is False


def test_low_level_camera_capture_never_serializes_pixels_and_uses_native_image(tmp_path):
    r = runtime()
    r.require_system = lambda: SimpleNamespace(camera=SimpleNamespace(capture_image=lambda **kw: np.zeros((200, 300, 3), dtype=np.uint8)))
    r._wait_or_report_busy = lambda *args, **kw: None
    r._resolve_capture_file = lambda path, category: str(tmp_path / path)
    server = build_server(r)
    output = asyncio.run(server.call_tool("module_call", {"module": "camera", "method": "capture_image"}))
    assert isinstance(output, types.CallToolResult)
    assert output.structuredContent["shape"] == [200, 300, 3]
    assert len(output.content[0].text) < 1000
    assert output.content[1].type == "image"
