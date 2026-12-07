from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime

RUN = [60, 55, 0, 0, 0, 0, 0, 0, 0]
VERIFY = [20, 20, 0, 0, 0, 0, 0, 0, 0]


def make_runtime(readback, apply_profile=None):
    runtime = DropLogicMCPRuntime.__new__(DropLogicMCPRuntime)
    validator = SimpleNamespace(_apply_matrix_voltage_profile=apply_profile) if apply_profile else None
    runtime.system = SimpleNamespace(
        state={"presets": {"electrode_matrix": {"RunVoltage": {"values": RUN}}}},
        advanced_drop=SimpleNamespace(validator=validator),
    )
    runtime.matrix_voltage_status = Mock(return_value={
        "ok": True,
        "source": "hardware_query",
        "values": readback,
    })
    return runtime


def test_run_voltage_guard_accepts_normal_post_verification_drift():
    apply = Mock()
    runtime = make_runtime([60, 56, 0, 0, 0, 0, 0, 0, 0], apply_profile=apply)
    result = runtime._ensure_run_voltage_before_execution()
    assert result["action"] == "already_in_range"
    apply.assert_not_called()


def test_run_voltage_guard_restores_preset_before_movement():
    apply = Mock(return_value=RUN)
    runtime = make_runtime(VERIFY, apply_profile=apply)
    result = runtime._ensure_run_voltage_before_execution()
    assert result["action"] == "restored_run_voltage"
    apply.assert_called_once_with(RUN, "RunVoltage before execution", tolerance=2)


def test_run_voltage_guard_blocks_when_enforcement_is_unavailable():
    runtime = make_runtime(VERIFY)
    with pytest.raises(DropLogicMCPError, match="RunVoltage guard failed"):
        runtime._ensure_run_voltage_before_execution()


def test_run_voltage_guard_retries_when_readback_is_three_volts_outside():
    apply = Mock(return_value=RUN)
    runtime = make_runtime([60, 58, 0, 0, 0, 0, 0, 0, 0], apply_profile=apply)
    result = runtime._ensure_run_voltage_before_execution()
    assert result["action"] == "restored_run_voltage"
    apply.assert_called_once_with(RUN, "RunVoltage before execution", tolerance=2)


def test_run_voltage_guard_reports_tight_tolerance():
    apply = Mock(return_value=RUN)
    runtime = make_runtime([60, 56, 0, 0, 0, 0, 0, 0, 0], apply_profile=apply)
    result = runtime._ensure_run_voltage_before_execution()
    assert result["tolerance_volts"] == 2
