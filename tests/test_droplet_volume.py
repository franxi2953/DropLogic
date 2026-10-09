"""Volume math, physical evidence and native MCP images; no hardware is opened."""
import asyncio
import base64
import copy
import json
import math
import threading
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime
from droplogic.mcp.server import build_server
from droplogic.utils.advanced_drop import AdvancedDrop
from droplogic.utils.drop_vision.droplet_detector import DetectionResult, DropletDetector
from droplogic.utils.drop_vision.droplet_volume import measure_visible_droplets
from droplogic.utils.hardware_utils.utils import pixels_to_volume_nl


def detections(boxes, confidences=None, polygons=None):
    return DetectionResult(boxes, confidences or [.9] * len(boxes),
                           [0] * len(boxes), ["droplet"] * len(boxes),
                           segmentation_polygons=polygons)


def test_volume_units_and_ellipse_not_rectangle():
    result, _ = measure_visible_droplets(np.zeros((200, 200, 3), np.uint8),
                                       detections([(50, 60, 150, 140)]), 2, 50)
    record = result["droplets"][0]
    # 100x80 px ellipse, 2 um/px, 50 um gap: 1.256637 nL.
    assert record["volume_nl"] == pytest.approx(math.pi * 100 * 80 / 4 * 4 * 50 / 1e6, abs=1e-6)
    assert record["area_um2"] == pytest.approx(math.pi * 8000, abs=1e-4)
    assert record["method"] == "bbox_ellipse_times_gap"
    assert record["warnings"] == ["ellipse_estimate_without_liquid_segmentation"]
    assert result["recommended_detection_id"] == 1


def test_conversion_reuses_explicit_loaded_calibration_without_file_fallback(monkeypatch):
    monkeypatch.setattr("droplogic.utils.hardware_utils.utils.load_config",
                        Mock(side_effect=AssertionError("must not use an unrelated config file")))
    assert pixels_to_volume_nl(1000, height_microns=50, microns_per_pixel=2) == .2


def test_existing_conversion_api_keeps_its_config_calibration(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"calibration": {"pixel_calibration": {
        "test_camera": {"microns_per_pixel": 2}}}}))
    assert pixels_to_volume_nl(1000, height_microns=50, camera_model="test_camera",
                               config_path=str(path)) == pytest.approx(.2)


def test_segmented_area_replaces_box_area():
    # Triangle occupies half its bounding rectangle.
    polygon = np.array([[50, 50], [150, 50], [100, 150]])
    result, _ = measure_visible_droplets(np.zeros((200, 200), np.uint8),
                                       detections([(50, 50, 150, 150)], polygons=[polygon]), 2, 50)
    record = result["droplets"][0]
    assert record["volume_nl"] == 1
    assert record["method"] == "segmented_area_times_gap"
    assert record["warnings"] == []


def test_multiple_droplets_are_sorted_by_center_not_detector_order():
    result, _ = measure_visible_droplets(np.zeros((200, 200, 3), np.uint8),
        detections([(10, 10, 30, 30), (80, 80, 120, 120)]), 1, 50)
    assert result["detection_count"] == 2
    assert [d["center_px"] for d in result["droplets"]] == [[100, 100], [20, 20]]
    assert result["recommended_detection_id"] == 1
    assert all("droplet_id" not in d for d in result["droplets"])


def test_two_near_center_candidates_are_ambiguous():
    result, _ = measure_visible_droplets(np.zeros((200, 200, 3), np.uint8),
        detections([(70, 90, 90, 110), (110, 90, 130, 110)]), 1, 50)
    assert result["usable_count"] == 2
    assert result["recommended_detection_id"] is None
    assert result["selection_reason"] == "multiple_candidates_near_center"


@pytest.mark.parametrize("box,confidence,warning", [
    ((0, 30, 120, 170), .99, "droplet_cut_off_by_image_edge"),
    ((30, 30, 200, 170), .99, "droplet_cut_off_by_image_edge"),
    ((50, 50, 150, 150), .4, "low_detection_confidence"),
])
def test_inconclusive_is_not_zero_volume(box, confidence, warning):
    result, _ = measure_visible_droplets(np.zeros((200, 200, 3), np.uint8),
                                       detections([box], [confidence]), 1, 50)
    record = result["droplets"][0]
    assert record["usable"] is False
    assert record["volume_nl"] is None
    assert warning in record["warnings"]
    assert result["recommended_detection_id"] is None


def test_polygon_at_image_edge_is_also_invalid():
    polygon = np.array([[0, 100], [100, 40], [100, 160]])
    result, _ = measure_visible_droplets(np.zeros((200, 200, 3), np.uint8),
        detections([(10, 40, 100, 160)], polygons=[polygon]), 1, 50)
    assert result["droplets"][0]["volume_nl"] is None


def test_no_detections_is_a_successful_observation_not_inference_failure():
    result, image = measure_visible_droplets(np.zeros((200, 200, 3), np.uint8), detections([]), 1, 50)
    assert result["detection_count"] == 0
    assert result["selection_reason"] == "no_droplets_detected"
    assert image.shape == (200, 200, 3)


@pytest.mark.parametrize("value", [None, 0, -1, float("nan"), float("inf"), True])
def test_invalid_calibration_is_rejected(value):
    with pytest.raises(ValueError):
        measure_visible_droplets(np.zeros((200, 200, 3)), detections([]), 1, value)


def test_strict_detector_distinguishes_missing_model_and_failed_inference():
    model = object.__new__(DropletDetector)
    model._model_loaded = False
    image = np.zeros((20, 20, 3), np.uint8)
    assert model.detect(image).bounding_boxes == []
    with pytest.raises(RuntimeError, match="unavailable"):
        model.detect(image, strict=True)
    model._model_loaded = True
    model.confidence_threshold = .5
    model.image_size = 640
    model.model = Mock()
    model.model.predict.side_effect = RuntimeError("inference unavailable")
    with pytest.raises(RuntimeError, match="inference unavailable"):
        model.detect(image, strict=True)
    assert model.detect(image).bounding_boxes == []


@pytest.fixture
def runtime_case(tmp_path, monkeypatch):
    # On Windows the runtime constructor can open the native front-panel DLL
    # even without a loaded system. These tests must never claim real hardware.
    monkeypatch.setattr(DropLogicMCPRuntime, "_build_front_panel_service", lambda *_: None)
    runtime = DropLogicMCPRuntime(snapshots_dir=str(tmp_path / "snapshots"))
    runtime.capture_root = str(tmp_path)
    state = {
        "calibration": {
            "pixel_calibration": {"test_camera": {"microns_per_pixel": 2}},
            "droplet_volume": {"gap_height_microns": 50},
            "chip_origin": {"X": 100, "Y": 200, "Z": 300},
            "electrode_mapping": {"inter_row": [1000, 0, 0], "inter_column": [0, 2000, 0],
                                  "offset_x": 0, "offset_y": 0},
        },
        "microscope_settings": {"current_channel": "FAM", "auto_exposure": False,
                                "exposure_time": 5000000, "gain": 7},
        "light_settings": {"light_on": False, "coaxial_intensity": 0, "ring_intensity": 0},
    }
    system = SimpleNamespace(state=state, streamer=SimpleNamespace(running=True),
                             xy_stage=Mock(), microscope=None)
    system.xy_stage.is_motion_complete.return_value = True
    system.xy_stage.get_position.side_effect = lambda axis: {"X": 100, "Y": 200, "Z": 300}[axis]
    def update(path, value):
        namespace, key = path.split(".")
        state[namespace][key] = value
        return True
    system.update_state = Mock(side_effect=update)
    runtime.require_system = Mock(return_value=system)
    runtime._wait_for_hardware_queue_empty = Mock(return_value={"ok": True})
    applied = SimpleNamespace(id=7, shape={(0, 0), (0, 1), (1, 0), (1, 1)}, verified=True)
    registered = SimpleNamespace(id=7, shape={(0, 0)}, origin_corner=(90, 90), verified=False)
    executor = SimpleNamespace(
        state=SimpleNamespace(is_executing=False), execution_lock=threading.RLock(),
        last_applied_frame_index=1,
        last_applied_frame_plan=SimpleNamespace(frames=[None, None],
                                               droplet_trajectories={7: [(5, 5), (5, 6)]}),
        last_applied_frame_droplets=[applied], last_applied_frame_active_droplet_ids=[7],
    )
    detector = Mock()
    detector.detect.return_value = detections([(80, 80, 120, 120), (10, 10, 30, 30)])
    advanced = SimpleNamespace(executor=executor, droplets=[registered],
                               validator=SimpleNamespace(detector=detector))
    advanced._resolve_verification_targets = MethodType(AdvancedDrop._resolve_verification_targets, advanced)
    runtime.require_advanced_drop = Mock(return_value=advanced)
    runtime._resolve_microscope_imaging_profile = Mock(return_value={
        "channel": "Brightfield", "exposure_time": 70000, "gain": 1,
        "coaxial_intensity": 10, "ring_intensity": 0,
    })
    def stop(*args):
        system.streamer.running = False
        return {"ok": True}
    def start(*args):
        system.streamer.running = True
        return {"ok": True}
    runtime.stop_visualizer = Mock(side_effect=stop)
    runtime.start_visualizer = Mock(side_effect=start)
    move = Mock(side_effect=lambda system, target: {"actual": target, "target": target})
    def capture(system, **kwargs):
        system.update_state("microscope_settings.current_channel", "Brightfield")
        system.update_state("microscope_settings.exposure_time", 70000)
        system.update_state("light_settings.light_on", True)
        system.update_state("light_settings.coaxial_intensity", 10)
        kwargs["capture_metadata"].update({"fresh": True, "frame_number": 42})
        return np.zeros((200, 200, 3), np.uint8)
    acquire = Mock(side_effect=capture)
    monkeypatch.setattr("droplogic.mcp.runtime.move_stage_for_capture", move)
    monkeypatch.setattr("droplogic.mcp.runtime.capture_channel_frame", acquire)
    return runtime, system, advanced, move, acquire


def test_runtime_uses_applied_shape_position_and_loaded_calibration(runtime_case):
    runtime, system, advanced, move, capture = runtime_case
    original = copy.deepcopy(system.state)
    result = runtime.measure_droplet_volumes(droplet_id=7)
    assert result["ok"] is True
    # Last applied 2x2 at (5,6), centered on (5.5,6.5), not future 1x1 at (90,90).
    assert move.call_args.args[1] == {"X": 5600, "Y": 13200, "Z": 300}
    assert result["calibration"] == {"camera_model": "test_camera", "microns_per_pixel": 2,
                                      "gap_height_microns": 50, "gap_source": "loaded_calibration"}
    assert result["requested_droplet_id"] == 7
    assert result["recommended_detection_id"] == 1
    assert result["droplets"][0]["detection_id"] == 1
    assert "droplet_id" not in result["droplets"][0]
    assert advanced.droplets[0].verified is False
    assert advanced.executor.last_applied_frame_droplets[0].verified is True
    assert system.state == original
    assert system.streamer.running is True
    assert capture.call_args.kwargs["use_streamer"] is False
    assert advanced.validator.detector.detect.call_args.kwargs["strict"] is True
    manifest = json.loads(open(result["metadata_path"]).read())
    assert manifest["evidence"]["position_context"]["expected_position"] == [5, 6]
    assert manifest["evidence"]["acquisition"]["frame_number"] == 42
    assert cv2.imread(result["raw_image_path"]).shape == (200, 200, 3)
    assert cv2.imread(result["annotated_image_path"]).shape == (200, 200, 3)
    assert not any(c.args[0].startswith("electrode_matrix") for c in system.update_state.call_args_list)


def test_current_field_and_explicit_gap_do_not_restart_a_stopped_streamer(runtime_case):
    runtime, system, advanced, move, _ = runtime_case
    system.streamer.running = False
    result = runtime.measure_droplet_volumes(gap_height_microns=100)
    assert result["ok"] is True
    assert result["calibration"]["gap_source"] == "argument"
    assert result["calibration"]["gap_height_microns"] == 100
    assert move.call_args.args[1] == {"X": 100, "Y": 200, "Z": 300}
    runtime.stop_visualizer.assert_not_called()
    runtime.start_visualizer.assert_not_called()
    assert system.streamer.running is False


@pytest.mark.parametrize("field,value", [("gap_height_microns", 0),
                                         ("gap_height_microns", float("nan")), ("microns_per_pixel", None)])
def test_missing_invalid_calibration_never_touches_hardware(runtime_case, field, value):
    runtime, system, _, move, capture = runtime_case
    if field == "microns_per_pixel":
        system.state["calibration"]["pixel_calibration"]["test_camera"][field] = value
    else:
        system.state["calibration"]["droplet_volume"][field] = value
    with pytest.raises(DropLogicMCPError, match="No hardware action"):
        runtime.measure_droplet_volumes(droplet_id=7)
    system.update_state.assert_not_called()
    runtime.require_advanced_drop.assert_not_called()
    move.assert_not_called()
    capture.assert_not_called()


def test_confirmed_default_gap_works_with_existing_lab_config(runtime_case):
    runtime, system, _, _, _ = runtime_case
    system.state["calibration"].pop("droplet_volume")
    result = runtime.measure_droplet_volumes(droplet_id=7)
    assert result["ok"] is True
    assert result["calibration"]["gap_height_microns"] == 50
    assert result["calibration"]["gap_source"] == "converter_default_50um"


def test_multiple_camera_calibrations_require_selection(runtime_case):
    runtime, system, _, move, _ = runtime_case
    system.state["calibration"]["pixel_calibration"]["other"] = {"microns_per_pixel": 100}
    with pytest.raises(DropLogicMCPError, match="camera_model"):
        runtime.measure_droplet_volumes()
    move.assert_not_called()
    result = runtime.measure_droplet_volumes(camera_model="test_camera")
    assert result["ok"] is True


@pytest.mark.parametrize("active", ["executor", "capture", "temperature"])
def test_active_hardware_work_is_not_interrupted(runtime_case, active):
    runtime, system, advanced, move, capture = runtime_case
    if active == "executor":
        advanced.executor.state.is_executing = True
    else:
        thread = SimpleNamespace(is_alive=lambda: True)
        if active == "capture":
            runtime._melting_curve_thread = thread
        else:
            runtime._temperature_routine_thread = thread
    with pytest.raises(DropLogicMCPError):
        runtime.measure_droplet_volumes(droplet_id=7)
    move.assert_not_called()
    capture.assert_not_called()
    runtime.stop_visualizer.assert_not_called()
    system.update_state.assert_not_called()


@pytest.mark.parametrize("failure", ["stage", "camera", "detector"])
def test_failures_restore_settings_and_streamer_without_false_measurement(runtime_case, failure):
    runtime, system, advanced, move, capture = runtime_case
    original = copy.deepcopy(system.state)
    if failure == "stage":
        move.side_effect = RuntimeError("stage never arrived")
    elif failure == "camera":
        capture.side_effect = RuntimeError("fresh image unavailable")
    else:
        advanced.validator.detector.detect.side_effect = RuntimeError("inference failed")
    result = runtime.measure_droplet_volumes(droplet_id=7)
    assert result["ok"] is False
    assert result["droplets"] == []
    assert result["errors"][0]["scope"] == "measurement"
    assert system.state == original
    assert system.streamer.running is True
    if failure == "stage":
        capture.assert_not_called()
    if failure == "detector":
        assert "raw_image_path" in result
        assert "annotated_image_path" not in result


def test_restoration_failure_is_reported_even_if_measurement_succeeded(runtime_case):
    runtime, system, _, _, _ = runtime_case
    runtime._wait_for_hardware_queue_empty.return_value = {"ok": False}
    result = runtime.measure_droplet_volumes(droplet_id=7)
    assert result["ok"] is False
    assert result["usable_count"] == 2
    assert any(e["scope"] == "restore_settings" for e in result["errors"])


def test_bounded_output_preserves_all_candidates_in_manifest(runtime_case):
    runtime, _, _, _, _ = runtime_case
    result = runtime.measure_droplet_volumes(droplet_id=7, max_detections=1)
    assert result["detection_count"] == 2
    assert len(result["droplets"]) == 1
    assert result["droplets_omitted"] == 1
    manifest = json.loads(open(result["metadata_path"]).read())
    assert len(manifest["droplets"]) == 2


def test_mcp_tool_is_discoverable_and_delivers_native_image(runtime_case):
    runtime, _, _, _, _ = runtime_case
    runtime.on_tool_start = Mock()
    runtime.on_tool_result = Mock()
    server = build_server(runtime)
    tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "measure_droplet_volumes")
    assert tool.meta["droplogic/exposure"]["harness"] is True
    assert "pixel_area" not in tool.inputSchema["properties"]
    result = asyncio.run(server.call_tool("measure_droplet_volumes", {"droplet_id": 7}))
    assert [c.type for c in result.content] == ["text", "image"]
    assert "base64" not in result.content[0].text
    assert "image/png" == result.content[1].mimeType
    assert cv2.imdecode(np.frombuffer(base64.b64decode(result.content[1].data), np.uint8), cv2.IMREAD_COLOR) is not None
    assert result.structuredContent["detection_count"] == 2
    assert result.isError is False
