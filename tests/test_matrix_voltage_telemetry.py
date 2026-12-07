from types import SimpleNamespace
import threading
from unittest.mock import Mock

import pytest

from droplogic.mcp.runtime import DropLogicMCPRuntime

RUN = [60, 55, 0, 0, 0, 0, 0, 0, 0]


@pytest.fixture
def telemetry(monkeypatch):
    runtime = DropLogicMCPRuntime.__new__(DropLogicMCPRuntime)
    runtime._matrix_voltage_observation_lock = threading.RLock()
    runtime._matrix_voltage_observation_cache = None
    read = Mock(return_value=RUN)
    driver = SimpleNamespace(initialized_voltages=list(RUN))
    runtime.system = SimpleNamespace(
        state={'electrode_matrix': {'voltage': list(RUN)}},
        electrode_matrix=SimpleNamespace(matrix=driver, _query_voltage_once=read),
    )
    clock = [10.0]
    monkeypatch.setattr('droplogic.mcp.runtime.time.monotonic', lambda: clock[0])
    monkeypatch.setattr('droplogic.mcp.runtime.time.sleep', lambda seconds: None)
    return runtime, read, driver, clock


def test_dashboard_and_current_state_share_the_measured_sample(telemetry):
    runtime, read, _, _ = telemetry
    dashboard = runtime.matrix_voltage_status(fresh=False)
    current_state = runtime.matrix_voltage_status(fresh=False)
    assert read.call_count == 1
    assert dashboard['values'] == current_state['values'] == RUN
    assert dashboard['measured_at'] == current_state['measured_at']
    assert current_state['cached'] is True


def test_execution_guard_always_reads_fresh_after_telemetry(telemetry):
    runtime, read, _, _ = telemetry
    runtime.matrix_voltage_status(fresh=False)
    read.return_value = [20, 20] + [0] * 7
    result = runtime.matrix_voltage_status()
    assert read.call_count == 2
    assert result['values'] == [20, 20] + [0] * 7
    assert result['cached'] is False


@pytest.mark.parametrize('invalidate', ['expiry', 'command', 'driver'])
def test_expired_or_changed_profile_requires_new_telemetry(telemetry, invalidate):
    runtime, read, driver, clock = telemetry
    runtime.matrix_voltage_status(fresh=False)
    if invalidate == 'expiry':
        clock[0] += 1.0
    elif invalidate == 'command':
        runtime.system.state['electrode_matrix']['voltage'] = [20] * 9
    else:
        driver.initialized_voltages = [20] * 9
    runtime.matrix_voltage_status(fresh=False)
    assert read.call_count == 2


def test_telemetry_recovers_transient_sdk_error_internally(telemetry):
    runtime, read, _, _ = telemetry
    read.side_effect = [RuntimeError('InquireVolt failed with code -2'), RUN]
    result = runtime.matrix_voltage_status(fresh=False)
    assert result['ok'] is True and result['values'] == RUN
    assert read.call_count == 2


def test_persistent_failure_does_not_return_an_old_or_configured_measurement(telemetry):
    runtime, read, _, clock = telemetry
    runtime.matrix_voltage_status(fresh=False)
    clock[0] += 2
    read.side_effect = RuntimeError('InquireVolt failed with code -2')
    result = runtime.matrix_voltage_status(fresh=False)
    assert result['ok'] is False and result['error'].endswith('-2')
    assert runtime._matrix_voltage_observation_cache is None
    assert 'measured_at' not in result
    assert read.call_count == 4
