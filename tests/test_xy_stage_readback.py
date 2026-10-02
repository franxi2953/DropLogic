import threading
import unittest
from unittest.mock import Mock

from droplogic.hardware.modules.xy_stage.versions.xy_stage_v1 import XYStageV1


class XYStageReadbackTests(unittest.TestCase):
    def test_live_position_never_uses_cached_fallback(self):
        stage = object.__new__(XYStageV1)
        stage._motion_command_lock = threading.RLock()
        stage._corrected_position_by_axis = {"X": 53433}
        stage._corrected_offset_by_axis = {"X": 0}
        stage._raw_position_by_axis = {"X": 53433}
        stage._publish_axis_position = Mock()
        stage._backlash_preload_axis = None
        stage._refresh_axis_position_from_hardware = Mock(return_value=53200)
        stage._read_raw_position = Mock(return_value=53500)
        locked = threading.Event()
        release = threading.Event()

        def hold_motion_lock():
            with stage._motion_command_lock:
                locked.set()
                release.wait(2)

        thread = threading.Thread(target=hold_motion_lock)
        thread.start()
        try:
            self.assertTrue(locked.wait(1))
            self.assertEqual(stage.get_live_position("X"), 53500)
            self.assertEqual(stage._raw_position_by_axis["X"], 53433)
            stage._publish_axis_position.assert_not_called()
            stage._backlash_preload_axis = "X"
            self.assertIsNone(stage.get_live_position("X"))
            stage._backlash_preload_axis = None
            stage._read_raw_position.return_value = None
            self.assertIsNone(stage.get_live_position("X"))
        finally:
            release.set()
            thread.join(2)

        self.assertEqual(stage.get_live_position("X"), 53200)
        stage._publish_axis_position.assert_not_called()

    def test_position_read_does_not_wait_for_backlash_preload(self):
        stage = object.__new__(XYStageV1)
        stage._motion_command_lock = threading.RLock()
        stage._corrected_position_by_axis = {"X": 53433}
        stage._corrected_offset_by_axis = {"X": 0}
        stage._raw_position_by_axis = {"X": 53433}
        stage._publish_axis_position = Mock()
        stage._backlash_preload_axis = None
        stage._refresh_axis_position_from_hardware = Mock(return_value=53200)
        stage._read_raw_position = Mock(return_value=53433)
        locked = threading.Event()
        release = threading.Event()

        def hold_motion_lock():
            with stage._motion_command_lock:
                locked.set()
                release.wait(2)

        thread = threading.Thread(target=hold_motion_lock)
        thread.start()
        try:
            self.assertTrue(locked.wait(1))
            self.assertEqual(stage.get_position("X"), 53433)
            stage._refresh_axis_position_from_hardware.assert_not_called()
            stage._backlash_preload_axis = "X"
            stage._read_raw_position.return_value = 53500
            self.assertEqual(stage.get_position("X"), 53433)
            stage._backlash_preload_axis = None
            self.assertEqual(stage.get_position("X"), 53500)
        finally:
            release.set()
            thread.join(2)

        self.assertEqual(stage.get_position("X"), 53200)
        stage._refresh_axis_position_from_hardware.assert_called_once_with("X")

    def test_live_read_error_does_not_stop_active_motion(self):
        stage = object.__new__(XYStageV1)
        stage._motion_command_lock = threading.RLock()
        stage._corrected_position_by_axis = {"X": 53433}
        stage._corrected_offset_by_axis = {"X": 0}
        stage._raw_position_by_axis = {"X": 53433}
        stage._publish_axis_position = Mock()
        stage._backlash_preload_axis = None
        stage.stop_motion = Mock()
        stage._read_raw_position = Mock(return_value=None)

        self.assertIsNone(stage.get_live_position("X"))
        stage.stop_motion.assert_not_called()
