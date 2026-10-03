from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from droplogic.utils.advanced_drop.feedback import DropletPositionValidator


@pytest.fixture
def verification(monkeypatch):
    events = []
    original = [60, 55, 0, 0, 55, 55, 55, 55, 55]
    driver = SimpleNamespace(initialized_voltages=list(original))
    module = SimpleNamespace(matrix=driver, _query_voltage=Mock(side_effect=RuntimeError("InquireVolt -2")))
    plan = SimpleNamespace(droplet_trajectories={7: [(10, 11)]})
    advanced = SimpleNamespace(plan=plan, droplets=[])

    def update_state(path, values):
        assert path == "electrode_matrix.voltage"
        events.append(("voltage", list(values)))
        driver.initialized_voltages = list(values)
        return True

    system = SimpleNamespace(
        electrode_matrix=module,
        state={"electrode_matrix": {"initial_voltages": list(original)}},
        advanced_drop=advanced,
        update_state=update_state,
        get_queue_status=lambda: {},
    )
    validator = DropletPositionValidator.__new__(DropletPositionValidator)
    validator.system_context = system
    validator.advanced_drop = advanced
    validator.stage = validator.camera = validator.streamer = object()
    validator.logger = Mock()
    validator._snapshot_brightfield_standard_setup = Mock(return_value={})
    validator._ensure_brightfield_standard_setup = Mock()
    validator._restore_brightfield_standard_setup = Mock()
    validator._check_droplet_at_position = Mock(side_effect=lambda *args: (events.append(("photo", args)), (True, None))[1])
    monkeypatch.setattr("droplogic.utils.advanced_drop.feedback.time.sleep", lambda seconds: events.append(("sleep", seconds)))
    return validator, events, original


def test_verification_waits_at_40_volts_then_restores_all_channels(verification):
    validator, events, original = verification

    assert validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7]) == ({7: True}, {7: None})
    assert events == [
        ("voltage", [40, 40, 0, 0, 55, 55, 55, 55, 55]),
        ("sleep", 0.5),
        ("photo", (7, (10, 11), True, None)),
        ("voltage", original),
    ]
    assert validator.system_context.electrode_matrix.matrix.initialized_voltages == original


def test_verification_restores_voltage_when_camera_fails(verification):
    validator, events, original = verification
    validator._check_droplet_at_position.side_effect = RuntimeError("camera failure")

    with pytest.raises(RuntimeError, match="camera failure"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7])
    assert events[-1] == ("voltage", original)
    assert validator.system_context.electrode_matrix.matrix.initialized_voltages == original


def test_verification_does_not_take_photo_when_voltage_command_fails(verification, monkeypatch):
    validator, events, original = verification
    wait_for_queue = Mock(side_effect=[False, True])
    monkeypatch.setattr("droplogic.utils.drop_vision.imaging_capture._wait_for_hardware_queue", wait_for_queue)

    with pytest.raises(RuntimeError, match="voltage command failed or timed out"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7])
    validator._check_droplet_at_position.assert_not_called()
    assert events == [
        ("voltage", [40, 40, 0, 0, 55, 55, 55, 55, 55]),
        ("voltage", original),
    ]
    assert wait_for_queue.call_count == 2
