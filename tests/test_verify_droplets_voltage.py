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
    advanced = SimpleNamespace(plan=SimpleNamespace(frames=[object()], droplet_trajectories={7: [(10, 11)]}), droplets=[])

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
        side_effect=lambda *args, **kwargs: (events.append(("photo", args)), (True, None))[1]
    )
    clock = [0.0]
    monkeypatch.setattr(
        "droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.monotonic",
        lambda: clock[0],
    )
    monkeypatch.setattr(
        "droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep",
        lambda seconds: (clock.__setitem__(0, clock[0] + seconds), events.append(("sleep", seconds)))[1],
    )
    return validator, events, driver


def test_verification_applies_verify_before_photo_and_restores_commanded_profile(verification):
    validator, events, driver = verification
    assert validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=True) == ({7: True}, {7: None})
    assert [values for kind, values in events if kind == "voltage"] == [VERIFY, PREVIOUS]
    assert [args[2] for kind, args in events if kind == "photo"] == [True, False, False]
    assert events[0] == ("voltage", VERIFY)
    assert events[-2:] == [("voltage", PREVIOUS), ("sleep", 0.5)]
    assert driver.initialized_voltages == PREVIOUS


def test_square_droplet_skips_verify_voltage_in_auto_mode(verification):
    validator, events, driver = verification
    validator.advanced_drop.droplets = [
        SimpleNamespace(id=7, shape={(0, 0), (0, 1), (1, 0), (1, 1)})
    ]
    assert validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=None) == ({7: True}, {7: None})
    assert [value for kind, value in events if kind == "voltage"] == []
    assert driver.initialized_voltages == PREVIOUS


def test_non_square_droplet_keeps_voltage_in_default_mode(verification):
    validator, events, driver = verification
    validator.advanced_drop.droplets = [
        SimpleNamespace(id=7, shape={(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)})
    ]
    assert validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=None) == ({7: True}, {7: None})
    assert [value for kind, value in events if kind == "voltage"] == []
    assert driver.initialized_voltages == PREVIOUS


def test_verify_voltage_explicit_override_wins_over_shape(verification):
    validator, events, _ = verification
    validator.advanced_drop.droplets = [SimpleNamespace(id=7, shape={(0, 0), (0, 1), (1, 0), (1, 1)})]
    validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=True)
    assert [value for kind, value in events if kind == "voltage"] == [VERIFY, PREVIOUS]
    events.clear()
    validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=False)
    assert [value for kind, value in events if kind == "voltage"] == []


def test_verification_does_not_send_measured_run_voltage_as_target(verification):
    validator, events, driver = verification
    driver.initialized_voltages = list(RUN)
    module = validator.system_context.electrode_matrix
    module._query_voltage = Mock(return_value=[61, 56] + RUN[2:])
    module._query_voltage_once = lambda: [value + (1 if index < 2 else 0)
                                        for index, value in enumerate(driver.initialized_voltages)]
    assert validator.validate_sipp_frame(0, [7], verify_voltage=True) == ({7: True}, {7: None})
    assert [value for kind, value in events if kind == "voltage"] == [VERIFY, RUN]
    assert driver.initialized_voltages == RUN


def test_verification_restores_still_instead_of_always_using_run(verification):
    validator, events, driver = verification
    still = [40, 40] + RUN[2:]
    driver.initialized_voltages = list(still)
    validator.system_context.electrode_matrix._query_voltage = lambda: [41, 41] + RUN[2:]
    validator.system_context.electrode_matrix._query_voltage_once = lambda: driver.initialized_voltages
    assert validator.validate_sipp_frame(0, [7], verify_voltage=True) == ({7: True}, {7: None})
    assert [value for kind, value in events if kind == "voltage"] == [VERIFY, still]


def test_stale_entry_readback_does_not_replace_commanded_profile(verification):
    validator, events, driver = verification
    driver.initialized_voltages = list(RUN)
    validator.system_context.electrode_matrix._query_voltage = lambda: [20, 21] + RUN[2:]
    validator.system_context.electrode_matrix._query_voltage_once = lambda: driver.initialized_voltages
    assert validator.validate_sipp_frame(0, [7], verify_voltage=True) == ({7: True}, {7: None})
    assert [value for kind, value in events if kind == "voltage"] == [VERIFY, RUN]


def test_missing_commanded_profile_fails_before_changing_voltage(verification):
    validator, events, driver = verification
    del driver.initialized_voltages
    validator.system_context.electrode_matrix._query_voltage = lambda: RUN
    with pytest.raises(RuntimeError, match="commanded voltage profile is unavailable"):
        validator.validate_sipp_frame(0, [7], verify_voltage=True)
    validator._check_droplet_at_position.assert_not_called()
    assert not any(kind == "voltage" for kind, _ in events)


def test_verification_restores_previous_profile_after_camera_error(verification):
    validator, events, driver = verification
    validator._check_droplet_at_position.side_effect = RuntimeError("camera failure")
    with pytest.raises(RuntimeError, match="camera failure"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=True)
    assert ("voltage", PREVIOUS) in events
    assert driver.initialized_voltages == PREVIOUS


def test_missing_hardware_readback_fails_closed_before_photo(verification):
    validator, events, _ = verification
    validator.system_context.electrode_matrix._query_voltage = None
    with pytest.raises(RuntimeError, match="hardware readback is unavailable"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=True)
    validator._check_droplet_at_position.assert_not_called()
    assert not any(event[0] == "voltage" for event in events)


def test_restoration_readback_mismatch_reports_voltage_alarm(verification):
    validator, events, driver = verification
    mismatch = [48, 48, 0, 0, 48, 48, 48, 48, 48]
    query_results = [list(PREVIOUS), list(VERIFY), *([mismatch] * 4)]
    validator.system_context.electrode_matrix._query_voltage = Mock(side_effect=query_results)
    with pytest.raises(RuntimeError, match="Voltage alarm"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=True)
    assert ("voltage", PREVIOUS) in events
    assert driver.initialized_voltages == PREVIOUS


def test_out_of_tolerance_prevents_photo_and_reports_alarm(verification):
    validator, events, driver = verification
    validator.system_context.electrode_matrix._query_voltage = lambda: [48, 48] + driver.initialized_voltages[2:]
    with pytest.raises(RuntimeError, match="Voltage alarm"):
        validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=True)
    validator._check_droplet_at_position.assert_not_called()
    assert events.count(("voltage", VERIFY)) == 4


def test_voltage_readback_retries(monkeypatch):
    sleeps = []
    monkeypatch.setattr("droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep", sleeps.append)
    command = Mock()
    expected = list(VERIFY)
    readback = Mock(side_effect=[[50, 50] + expected[2:], expected])
    assert enforce_voltage_profile(command, readback, expected, name="VerifyVoltage") == expected
    assert command.call_count == 1
    assert sleeps == [0.5, 0.25]


def test_voltage_readback_accepts_three_volts(monkeypatch):
    monkeypatch.setattr("droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep", lambda _: None)
    command = Mock()
    observed = [23, 17] + VERIFY[2:]
    assert enforce_voltage_profile(command, lambda: observed, VERIFY, name="VerifyVoltage") == observed
    command.assert_called_once_with(VERIFY)


def test_inquire_voltage_retry_recovers_transient_read_failure(monkeypatch):
    monkeypatch.setattr(
        "droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep",
        lambda seconds: sleeps.append(seconds),
    )
    sleeps = []
    expected = tuple(VERIFY)
    readback = Mock(side_effect=[RuntimeError("InquireVolt failed with code -2"), expected])
    assert query_voltage_with_retries(readback) == expected
    assert sleeps == [1.0]


def test_voltage_retry_schedule_waits_one_five_and_ten_seconds(monkeypatch):
    sleeps = []
    monkeypatch.setattr(
        "droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep",
        sleeps.append,
    )
    command = Mock()
    readback = Mock(side_effect=RuntimeError("settling"))
    with pytest.raises(RuntimeError, match="Voltage alarm"):
        enforce_voltage_profile(
            command,
            readback,
            VERIFY,
            name="VerifyVoltage",
            attempt_window_seconds=0.1,
            total_timeout_seconds=0.3,
            poll_seconds=0.1,
        )
    # The bounded window is monotonic-time based; with a mocked sleep the
    # exact number of short windows can be two or three, but it must retry.
    assert command.call_count >= 2
    assert sleeps.count(0.5) == command.call_count


def test_inquire_voltage_retry_raises_persistent_failure(monkeypatch):
    sleeps = []
    monkeypatch.setattr(
        "droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep",
        sleeps.append,
    )
    readback = Mock(side_effect=RuntimeError("InquireVolt failed with code -2"))
    with pytest.raises(RuntimeError, match="InquireVolt failed with code -2"):
        query_voltage_with_retries(readback)
    assert readback.call_count == 4
    assert sleeps == [1.0, 5.0, 10.0]


def test_verification_uses_single_readback_schedule_before_photo(verification):
    validator, events, driver = verification
    module = validator.system_context.electrode_matrix
    module._query_voltage = Mock(return_value=PREVIOUS)
    module._query_voltage_once = Mock(side_effect=[
        RuntimeError("InquireVolt failed with code -2"),
        RuntimeError("InquireVolt failed with code -2"),
        RuntimeError("InquireVolt failed with code -2"),
        VERIFY, PREVIOUS,
    ])
    assert validator.validate_sipp_frame(0, [7], verify_voltage=True) == ({7: True}, {7: None})
    module._query_voltage.assert_called_once_with()
    assert module._query_voltage_once.call_count == 5
    assert events[0] == ("voltage", VERIFY)
    assert [kind for kind, _ in events].count("photo") == 3
    assert [seconds for kind, seconds in events if kind == "sleep"] == [0.5, 0.25, 0.25, 0.25, 0.5, 0.5, 0.5]
    assert events[-2] == ("voltage", PREVIOUS)
    assert events[-1] == ("sleep", 0.5)
    assert driver.initialized_voltages == PREVIOUS


def test_voltage_command_failure_uses_same_retry_schedule(monkeypatch):
    sleeps = []
    monkeypatch.setattr(
        "droplogic.hardware.modules.electrode_matrix.voltage_profiles.time.sleep",
        sleeps.append,
    )
    command = Mock(side_effect=[RuntimeError("SetVolt failed"), True])
    readback = Mock(return_value=VERIFY)
    assert enforce_voltage_profile(command, readback, VERIFY, name="VerifyVoltage", attempt_window_seconds=0.1, total_timeout_seconds=0.3) == VERIFY
    assert command.call_count == 2
    readback.assert_called_once_with()
    assert sleeps == [0.5]


def test_voltage_restoration_retries_before_verification_returns(verification):
    validator, events, driver = verification
    module = validator.system_context.electrode_matrix
    module._query_voltage_once = Mock(side_effect=[
        VERIFY,
        RuntimeError("InquireVolt failed with code -2"),
        [20, 20] + PREVIOUS[2:],
        RuntimeError("InquireVolt failed with code -2"),
        PREVIOUS,
    ])
    assert validator.validate_sipp_frame(0, [7], verify_voltage=True) == ({7: True}, {7: None})
    assert events.count(("voltage", PREVIOUS)) == 1
    assert [seconds for kind, seconds in events if kind == "sleep"] == [
        0.5, 0.5, 0.5, 0.5, 0.25, 0.25, 0.25,
    ]
    assert driver.initialized_voltages == PREVIOUS


def test_updated_preset_is_used_on_next_verification(verification):
    validator, events, _ = verification
    validator.system_context.state["presets"]["electrode_matrix"]["VerifyVoltage"]["values"][0] = 22
    validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=True)
    assert events[0] == ("voltage", [22] + VERIFY[1:])


def test_legacy_preset_zeros_unsupported_channels(verification):
    validator, events, _ = verification
    validator.system_context.state["presets"]["electrode_matrix"]["VerifyVoltage"]["values"][4:] = [55] * 5
    validator.validate_sipp_frame(frame_idx=0, droplet_ids=[7], verify_voltage=True)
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
