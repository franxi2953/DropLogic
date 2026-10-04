from types import SimpleNamespace
from unittest.mock import Mock
from threading import RLock
import json

import pytest

from droplogic.hardware.modules.electrode_matrix.voltage_profiles import (
    enforce_voltage_profile,
    query_voltage_with_retries,
)
from droplogic.base import DropSystem
from droplogic.utils.advanced_drop.feedback import DropletPositionValidator

RUN = [60, 55, 0, 0, 0, 0, 0, 0, 0]
VERIFY = [20, 20, 0, 0, 0, 0, 0, 0, 0]
PREVIOUS = [41, 42, 0, 0, 50, 51, 52, 53, 54]


@pytest.fixture
def verification(monkeypatch):
    events = []
    driver = SimpleNamespace(initialized_voltages=list(PREVIOUS))
    module = SimpleNamespace(matrix=driver, _query_voltage=lambda: list(driver.initialized_voltages))
    advanced = SimpleNamespace(plan=SimpleNamespace(droplet_trajectories={7: [(10, 11)]}), droplets=[])

    def update_state(path, values):
        events.append(("voltage", list(values)))
        driver.initialized_voltages = list(values)
        return True

    system = SimpleNamespace(
        electrode_matrix=module,
        state={"presets": {"electrode_matrix": {
            "RunVoltage": {"values": list(RUN)}, "VerifyVoltage": {"values": list(VERIFY)},
        }}}, advanced_drop=advanced, update_state=update_state, get_queue_status=lambda: {},
    )
    validator = DropletPositionValidator.__new__(DropletPositionValidator)
    validator.system_context = system
    validator.advanced_drop = advanced
    validator.stage = validator.camera = validator.streamer = object()
    validator.logger = Mock()
    validator._snapshot_brightfield_standard_setup = Mock(return_value={})
    validator._ensure_brightfield_standard_setup = Mock()
    validator._restore_brightfield_standard_setup = Mock()
    validator._check_droplet_at_position = Mock(
        side_effect=lambda *args: (events.append(("photo", args)), (True, None))[1]
    )
    monkeypatch.setattr("droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep", lambda seconds: events.append(("sleep", seconds)))
    return validator, events, driver


def test_verification_applies_still_before_photo_and_restores_previous_profile(verification):
    validator, events, driver = verification
    assert validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7]) == ({7: True}, {7: None})
    assert events == [("voltage", VERIFY), ("sleep", 0.5), ("photo", (7, (10, 11), True, None)), ("voltage", PREVIOUS), ("sleep", 0.5)]
    assert driver.initialized_voltages == PREVIOUS


def test_verification_restores_previous_profile_after_camera_error(verification):
    validator, events, driver = verification
    validator._check_droplet_at_position.side_effect = RuntimeError("camera failure")
    with pytest.raises(RuntimeError, match="camera failure"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7])
    assert ("voltage", PREVIOUS) in events
    assert driver.initialized_voltages == PREVIOUS


def test_missing_hardware_readback_fails_closed_before_photo(verification):
    validator, events, _ = verification
    validator.system_context.electrode_matrix._query_voltage = None
    with pytest.raises(RuntimeError, match="hardware readback is unavailable"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7])
    validator._check_droplet_at_position.assert_not_called()
    assert not any(event[0] == "voltage" for event in events)


def test_restoration_readback_mismatch_reports_voltage_alarm(verification):
    validator, events, driver = verification
    mismatch = [48, 48, 0, 0, 48, 48, 48, 48, 48]
    query_results = [list(PREVIOUS), list(VERIFY), *([mismatch] * 3)]
    validator.system_context.electrode_matrix._query_voltage = Mock(side_effect=query_results)
    with pytest.raises(RuntimeError, match="Voltage alarm"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7])
    assert ("voltage", PREVIOUS) in events
    assert driver.initialized_voltages == PREVIOUS


def test_out_of_tolerance_prevents_photo_and_reports_alarm(verification):
    validator, events, driver = verification
    validator.system_context.electrode_matrix._query_voltage = lambda: [48, 48] + driver.initialized_voltages[2:]
    with pytest.raises(RuntimeError, match="Voltage alarm"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7])
    validator._check_droplet_at_position.assert_not_called()
    assert events.count(("voltage", VERIFY)) == 3


def test_voltage_readback_retries(monkeypatch):
    monkeypatch.setattr("droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep", lambda _: None)
    command = Mock()
    expected = list(VERIFY)
    readback = Mock(side_effect=[[50, 50] + expected[2:], expected])
    assert enforce_voltage_profile(command, readback, expected, name="VerifyVoltage", readback_timeout=0) == expected
    assert command.call_count == 2


def test_voltage_readback_accepts_three_volts(monkeypatch):
    monkeypatch.setattr("droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep", lambda _: None)
    command = Mock()
    observed = [23, 17] + VERIFY[2:]
    assert enforce_voltage_profile(command, lambda: observed, VERIFY, name="VerifyVoltage", readback_timeout=0) == observed
    command.assert_called_once_with(VERIFY)


def test_inquire_voltage_retry_recovers_transient_read_failure(monkeypatch):
    monkeypatch.setattr(
        "droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep",
        lambda seconds: sleeps.append(seconds),
    )
    sleeps = []
    expected = tuple(VERIFY)
    calls = iter([RuntimeError("InquireVolt failed with code -2"), expected])
    assert query_voltage_with_retries(lambda: next(calls), retry_delay=0.5) == expected
    assert sleeps == [0.5]


def test_inquire_voltage_retry_raises_persistent_failure(monkeypatch):
    monkeypatch.setattr(
        "droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep",
        lambda seconds: None,
    )
    readback = Mock(side_effect=RuntimeError("InquireVolt failed with code -2"))
    with pytest.raises(RuntimeError, match="InquireVolt failed with code -2"):
        query_voltage_with_retries(readback, attempts=3, retry_delay=0)
    assert readback.call_count == 3


def test_updated_preset_is_used_on_next_verification(verification):
    validator, events, _ = verification
    validator.system_context.state["presets"]["electrode_matrix"]["VerifyVoltage"]["values"][0] = 22
    validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7])
    assert events[0] == ("voltage", [22] + VERIFY[1:])


def test_legacy_preset_zeros_unsupported_channels(verification):
    validator, events, _ = verification
    validator.system_context.state["presets"]["electrode_matrix"]["VerifyVoltage"]["values"][4:] = [55] * 5
    validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7])
    assert events[0] == ("voltage", VERIFY)


def test_refresh_presets_loads_dashboard_edit_without_replacing_runtime_state(tmp_path):
    path = tmp_path / "config.json"
    system = SimpleNamespace(_state_file=str(path), _state_lock=RLock(), _state={
        "presets": {}, "electrode_matrix": {"matrix": [[1]]},
    })
    path.write_text(json.dumps({"presets": {"electrode_matrix": {"VerifyVoltage": {"values": VERIFY}}}}))
    DropSystem.refresh_presets(system)
    path.write_text(json.dumps({"presets": {"electrode_matrix": {"VerifyVoltage": {"values": [22] + VERIFY[1:]}}}}))
    DropSystem.refresh_presets(system)
    assert system._state["presets"]["electrode_matrix"]["VerifyVoltage"]["values"][0] == 22
    assert system._state["electrode_matrix"]["matrix"] == [[1]]
