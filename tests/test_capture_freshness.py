"""No hardware is opened: model buffered frames, slow exposures and stage IO."""
import importlib
import sys
import threading
import tempfile
import types
import unittest
from collections import deque
from unittest.mock import Mock, patch

import numpy as np

from droplogic.utils.drop_vision import imaging_capture as imaging


class Clock:
    def __init__(self):
        self.now = 100.0

    def sleep(self, seconds):
        self.now += seconds


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.time_patch = patch.multiple(
            imaging.time,
            time=lambda: self.clock.now,
            monotonic=lambda: self.clock.now,
            sleep=self.clock.sleep,
        )
        self.time_patch.start()
        self.addCleanup(self.time_patch.stop)

    def camera(self, seconds_per_frame=5.0):
        # SDK symbols are only needed when opening real hardware. CameraV1's
        # fresh-acquisition method is exercised unchanged with an SDK double.
        if importlib.util.find_spec("mvs_camera") is None:
            with patch.dict(sys.modules, {"mvs_camera": types.ModuleType("mvs_camera")}):
                module = importlib.import_module(
                    "droplogic.hardware.modules.camera.versions.camera_v1"
                )
        else:
            module = importlib.import_module(
                "droplogic.hardware.modules.camera.versions.camera_v1"
            )
        camera = object.__new__(module.CameraV1)
        camera.capture_lock = threading.RLock()
        camera._is_grabbing = True
        camera._closed = True
        camera.device_index = 1
        camera.cam = Mock()
        grabbing = {"active": True}

        def start():
            grabbing["active"] = True
            return 0

        def stop():
            grabbing["active"] = False
            return 0

        camera.cam.MV_CC_StartGrabbing.side_effect = start
        camera.cam.MV_CC_StopGrabbing.side_effect = stop
        camera.cam.MV_CC_ClearImageBuffer.side_effect = (
            lambda: 0 if grabbing["active"] else 0x80000003
        )
        camera.logger = Mock()
        self.error_patch = patch.object(
            module,
            "parse_mvs_error",
            lambda ret: f"SDK error {ret}",
            create=True,
        )
        self.error_patch.start()
        self.addCleanup(self.error_patch.stop)
        camera.get_parameter = Mock(return_value=5_000_000)
        frames = []

        def capture(**kwargs):
            self.clock.sleep(seconds_per_frame)
            camera.last_frame_metadata = {"frame_number": len(frames) + 1}
            frame = np.full((2, 2), len(frames), dtype=np.uint8)
            frames.append(frame)
            return frame

        camera.capture_image = Mock(side_effect=capture)
        return camera, frames

    def test_discards_first_frame_and_preserves_exposure_evidence(self):
        camera, frames = self.camera()
        frame, metadata = camera.capture_fresh_frame(5_000_000, 1)
        self.assertIs(frame, frames[1])
        self.assertEqual(metadata["elapsed_seconds"], 10)
        self.assertEqual(metadata["exposure_time_us"], 5_000_000)
        self.assertEqual(metadata["frame_number"], 2)
        self.assertEqual(
            [call[0] for call in camera.cam.mock_calls],
            ["MV_CC_ClearImageBuffer"],
        )
        self.assertGreaterEqual(
            camera.capture_image.call_args_list[0].kwargs["timeout_ms"], 15000
        )

    def test_stopped_camera_restarts_before_clearing(self):
        camera, _ = self.camera()
        camera.cam.MV_CC_StopGrabbing()
        camera._is_grabbing = False
        camera.cam.reset_mock()
        camera.capture_fresh_frame(5_000_000)
        self.assertEqual(
            [call[0] for call in camera.cam.mock_calls],
            ["MV_CC_StartGrabbing", "MV_CC_ClearImageBuffer"],
        )
        self.assertTrue(camera._is_grabbing)

    def test_clear_failure_keeps_acquisition_alive_and_does_not_capture(self):
        camera, _ = self.camera()
        camera.cam.MV_CC_ClearImageBuffer.side_effect = lambda: 0x80000003
        with self.assertRaisesRegex(RuntimeError, "Cannot clear stale"):
            camera.capture_fresh_frame(5_000_000)
        self.assertTrue(camera._is_grabbing)
        camera.cam.MV_CC_StopGrabbing.assert_not_called()
        camera.capture_image.assert_not_called()
        camera.cam.MV_CC_ClearImageBuffer.side_effect = lambda: 0
        camera.capture_fresh_frame(5_000_000)

    def test_start_failure_never_clears_or_captures(self):
        camera, _ = self.camera()
        camera._is_grabbing = False
        camera.cam.MV_CC_StartGrabbing.side_effect = lambda: 0x80000003
        with self.assertRaisesRegex(RuntimeError, "Cannot start fresh"):
            camera.capture_fresh_frame(5_000_000)
        self.assertFalse(camera._is_grabbing)
        camera.cam.MV_CC_ClearImageBuffer.assert_not_called()
        camera.capture_image.assert_not_called()

    def test_fast_buffered_frames_are_not_accepted(self):
        camera, _ = self.camera(seconds_per_frame=0.01)
        with self.assertRaisesRegex(RuntimeError, "too early"):
            camera.capture_fresh_frame(5_000_000)

    def test_exposure_mismatch_does_not_capture(self):
        camera, _ = self.camera()
        camera.get_parameter.return_value = 12000
        with self.assertRaisesRegex(RuntimeError, "readback mismatch"):
            camera.capture_fresh_frame(5_000_000)
        camera.capture_image.assert_not_called()

    def test_timeout_does_not_return_old_preview(self):
        camera, _ = self.camera()
        camera.capture_image.side_effect = None
        camera.capture_image.return_value = None
        with self.assertRaises(TimeoutError):
            camera.capture_fresh_frame(5_000_000)

    def test_old_wrapper_binds_native_clear_buffer_with_its_handle(self):
        camera, _ = self.camera()
        wrapper = types.ModuleType("test_mvs_wrapper")
        wrapper.MvCamCtrldll = types.SimpleNamespace(
            MV_CC_ClearImageBuffer=Mock(return_value=0)
        )
        old_camera_type = type("OldMvCamera", (), {"__module__": "test_mvs_wrapper"})
        camera.cam = old_camera_type()
        camera.cam.handle = 1234
        with patch.dict(sys.modules, {"test_mvs_wrapper": wrapper}):
            self.assertEqual(camera._clear_image_buffer(), 0)
        wrapper.MvCamCtrldll.MV_CC_ClearImageBuffer.assert_called_once_with(1234)

    def test_movement_false_is_global_failure_and_never_captures(self):
        from droplogic.mcp.runtime import DropLogicMCPRuntime

        with patch.object(
            DropLogicMCPRuntime, "_build_front_panel_service", return_value=None
        ):
            runtime = DropLogicMCPRuntime()
        advanced = types.SimpleNamespace(move_to_droplet_center=Mock(return_value=False))
        runtime.system = types.SimpleNamespace(advanced_drop=advanced)
        runtime._normalize_imaging_channels = Mock(
            return_value=[{"channel": "FAM", "exposure_time": 5_000_000}]
        )
        runtime._get_visualizer_instance = Mock(return_value=None)
        with tempfile.TemporaryDirectory() as directory, patch(
            "droplogic.mcp.runtime.capture_channel_frame"
        ) as capture:
            result = runtime.capture_droplet_images(
                [7], output_dir=directory, restore_low_light=False
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["droplet_id"], 7)
        self.assertIn("retry capture_droplet_images", result["errors"][0]["error"])
        capture.assert_not_called()

    def test_channel_uses_fresh_microscope_even_when_streamer_requested(self):
        fresh = np.zeros((2, 2), dtype=np.uint8)
        system = types.SimpleNamespace(microscope=Mock(), camera=Mock())
        system.microscope.capture_fresh_frame.return_value = (
            fresh,
            {"frame_number": 42},
        )
        metadata = {}
        with patch.object(imaging, "configure_capture_channel") as configure:
            result = imaging.capture_channel_frame(
                system, "FAM", 5_000_000, capture_metadata=metadata
            )
        self.assertIs(result, fresh)
        configure.assert_called_once()
        system.camera.capture_image.assert_not_called()
        self.assertEqual(metadata["frame_number"], 42)

    def test_stage_waits_for_real_position_and_continuous_settle(self):
        system = Mock()
        system.get_queue_status.return_value = {}
        system.xy_stage.is_motion_complete.return_value = True
        system.xy_stage.get_position.side_effect = (
            lambda axis: 100 if self.clock.now >= 101 else 0
        )
        result = imaging.move_stage_for_capture(
            system, {"X": 100}, timeout=3, settle_seconds=0.5
        )
        self.assertGreaterEqual(result["settled_unix"], 101.5)
        self.assertEqual(result["actual"], {"X": 100})

    def test_stage_finished_at_wrong_position_fails(self):
        system = Mock()
        system.get_queue_status.return_value = {}
        system.xy_stage.is_motion_complete.return_value = True
        system.xy_stage.get_position.return_value = 0
        with self.assertRaisesRegex(TimeoutError, "actual=.*No photo"):
            imaging.move_stage_for_capture(system, {"X": 100}, timeout=0.2)

    def test_command_error_is_not_lost_during_settings_delays(self):
        system = Mock()
        system.get_queue_status.return_value = {
            "stage": {
                "unfinished_tasks": 0,
                "last_command_error": {"processed_at": 100.1},
            }
        }
        self.clock.now = 101
        self.assertFalse(imaging._wait_for_hardware_queue(system, started_at=100))


class StreamerStopTests(unittest.TestCase):
    def streamer(self, thread):
        from droplogic.utils.visualizer.visualizer import StreamerVisualizer

        streamer = object.__new__(StreamerVisualizer)
        streamer.flag_exit = threading.Event()
        streamer._process_event = threading.Event()
        streamer._headless_active = True
        streamer._display_active = True
        streamer.window_enabled = False
        streamer.window_name = "test"
        streamer.logger = Mock()
        streamer.capture_thread = thread
        streamer.processor_thread = None
        streamer.display_thread = None
        streamer.thread = None
        return streamer

    def test_stop_retains_thread_reference_when_camera_io_is_blocked(self):
        thread = Mock()
        thread.is_alive.return_value = True
        streamer = self.streamer(thread)

        with self.assertRaisesRegex(TimeoutError, "capture_thread"):
            streamer.stop(timeout_seconds=0)

        self.assertIs(streamer.capture_thread, thread)
        self.assertTrue(streamer.flag_exit.is_set())

    def test_stop_clears_thread_reference_after_clean_shutdown(self):
        thread = Mock()
        thread.is_alive.side_effect = [True, False]
        streamer = self.streamer(thread)

        streamer.stop(timeout_seconds=0)

        self.assertIsNone(streamer.capture_thread)
        self.assertFalse(streamer._display_active)

    def test_frame_metadata_exposes_producer_processor_health(self):
        from droplogic.utils.visualizer.visualizer import StreamerVisualizer

        streamer = object.__new__(StreamerVisualizer)
        streamer.frame_lock = threading.Lock()
        streamer.frame_sequence = 12
        streamer.proc_frame_sequence = 10
        streamer.raw_frame = np.zeros((2, 2), dtype=np.uint8)
        streamer.proc_frame = np.zeros((2, 2), dtype=np.uint8)
        streamer.raw_frame_updated_at = 100.0
        streamer.proc_frame_updated_at = 99.5
        streamer._capture_timestamps = deque([99.0, 99.5, 100.0], maxlen=120)
        streamer._processed_timestamps = deque([98.0, 99.0], maxlen=120)
        streamer.last_capture_seconds = 0.4
        streamer.max_capture_seconds = 1.2
        streamer.last_processing_seconds = 0.1
        streamer.max_processing_seconds = 0.3
        streamer.capture_error_count = 2

        with patch("droplogic.utils.visualizer.visualizer.time.time", return_value=101.0):
            metrics = streamer.get_frame_metadata()

        self.assertEqual(metrics["processing_backlog_frames"], 2)
        self.assertEqual(metrics["capture_fps"], 2.0)
        self.assertEqual(metrics["processed_fps"], 1.0)
        self.assertEqual(metrics["raw_frame_age_seconds"], 1.0)
        self.assertEqual(metrics["capture_error_count"], 2)


if __name__ == "__main__":
    unittest.main()
