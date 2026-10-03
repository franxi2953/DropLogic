from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from test_runtime_checkpoint import runtime


class ViewContinuityTests(TestCase):
    def test_source_switch_without_overlay_value_preserves_operator_preference(self):
        r = runtime()
        streamer = SimpleNamespace(
            electrode_overlay=False,
            coordinates=False,
            set_device=Mock(),
        )
        r.system.microscope = object()
        r._get_visualizer_instance = Mock(return_value=streamer)
        r.visualizer_status = Mock(return_value={"streamer": {"electrode_overlay": False}})

        result = r.set_streamer_source(source="microscope", electrode_overlay=None)

        self.assertTrue(result["ok"])
        self.assertFalse(streamer.electrode_overlay)

    def test_camera_configuration_preserves_disabled_overlay(self):
        r = runtime()
        streamer = SimpleNamespace(electrode_overlay=False, coordinates=False, set_device=Mock(),
                                   is_running=Mock(return_value=True), stop=Mock())
        r.system.microscope = object()
        r._get_visualizer_instance = Mock(return_value=streamer)
        r.visualizer_status = Mock(return_value={"streamer": {"electrode_overlay": False}})
        r._resolve_microscope_imaging_profile = Mock(return_value={"channel": "FAM", "exposure_time": 5000000,
            "gain": 12, "coaxial_intensity": 0, "ring_intensity": 0, "auto_exposure": False})
        r.start_visualizer = Mock(return_value={"ok": True})
        r.configure_microscope_imaging(channel="FAM", stabilization_wait=0)
        self.assertFalse(streamer.electrode_overlay)
        r.set_streamer_source(electrode_overlay=True)
        r.configure_microscope_imaging(channel="FAM", stabilization_wait=0)
        self.assertTrue(streamer.electrode_overlay)

    def test_live_snapshot_does_not_poll_stage_and_exposes_overlay(self):
        r = runtime()
        r._read_stage_position = Mock(side_effect=AssertionError("stage read belongs to telemetry"))
        r.state_summary = Mock(return_value={"value": {"xy_stage": {"position": {"X": 0, "Y": 0}}}})
        r.status = Mock(return_value={"visualizers": {"streamer": {"electrode_overlay": False}}})
        r.matrix_voltage_status = Mock(return_value={})
        result = r._dashboard_live_state_snapshot()
        self.assertEqual(result["state"]["value"]["xy_stage"]["position"]["X"], 0)
        self.assertNotIn("stage_observed_at", result["state"])
        r._read_stage_position.assert_not_called()
        compact = r._compact_visualizer_status({"streamer": {"electrode_overlay": False}})
        self.assertIs(compact["streamer"]["electrode_overlay"], False)

    def test_compact_visualizer_status_keeps_direct_stream_metadata(self):
        r = runtime()
        stream = {"available": True, "url": "http://127.0.0.1:8791/stream/streamer.mjpg"}
        metrics = {"latest_frame_age_ms": 20}
        compact = r._compact_visualizer_status({"streamer": {"stream": stream, "frame_metrics": metrics}})
        self.assertEqual(compact["streamer"]["stream"], stream)
        self.assertEqual(compact["streamer"]["frame_metrics"], metrics)
