"""Verification contracts with isolated executors, camera/stage substitutes and real MCP schemas."""
import asyncio
import json
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from droplogic.mcp.runtime import DropLogicMCPRuntime
from droplogic.utils.advanced_drop import AdvancedDrop
from droplogic.utils.advanced_drop.common import DropletList, create_droplet
from droplogic.utils.advanced_drop.feedback import DropletPositionValidator


@pytest.fixture
def advanced():
    a = AdvancedDrop.__new__(AdvancedDrop)
    a.droplets = DropletList(SimpleNamespace(logger=Mock()), a)
    a.droplets.append(create_droplet(7, (90, 90), (95, 95), width=2, height=2))
    plan = SimpleNamespace(
        frames=[object(), object(), object()],
        droplet_trajectories={7: [(10, 10), (10, 11), (90, 90)], 1: [(0, 0)] * 3},
        active_droplets_per_frame=[[7], [7], [7]],
    )
    a.plan = plan
    a.executor = SimpleNamespace(
        state=SimpleNamespace(is_executing=False, current_frame=2),
        execution_lock=RLock(), last_applied_frame_index=1,
        last_applied_frame_plan=plan, last_applied_frame_active_droplet_ids=[7],
        last_applied_frame_droplets=list(a.droplets),
    )
    a.system = SimpleNamespace(logger=Mock())
    a.validator = Mock(last_stage_movements=[])
    a.validator.validate_positions.return_value = ({7: True}, {7: "photo.jpg"})
    return a


def test_default_uses_applied_frame_not_next_cursor_or_plan_tail(advanced):
    assert advanced.verify_droplets(droplet_ids=[7]) == ({7: True}, {7: "photo.jpg"})
    assert advanced.validator.validate_positions.call_args.args == ({7: (10, 11)},)
    assert advanced.last_verification_context["frame_idx"] == 1
    assert advanced.last_verification_context["position_source"] == "last_applied_frame"


def test_default_filters_inactive_trajectory_ids(advanced):
    advanced.verify_droplets()
    assert advanced.validator.validate_positions.call_args.args == ({7: (10, 11)},)


def test_first_applied_frame_zero_is_valid(advanced):
    advanced.executor.last_applied_frame_index = 0
    advanced.verify_droplets()
    assert advanced.last_verification_context["frame_idx"] == 0
    assert advanced.last_verification_context["expected_positions"] == {7: (10, 10)}


def test_replacement_plan_and_future_shape_do_not_change_applied_targets(advanced):
    old_droplets = advanced.executor.last_applied_frame_droplets
    advanced.plan = SimpleNamespace(frames=[], droplet_trajectories={})
    advanced.droplets = [create_droplet(7, (90, 90), (95, 95), width=8, height=8)]
    advanced.verify_droplets()
    args = advanced.validator.validate_positions.call_args
    assert args.args == ({7: (10, 11)},)
    assert args.kwargs["droplets"] == old_droplets


def test_explicit_historical_frame_checks_those_coordinates(advanced):
    advanced.verify_droplets(frame_idx=0)
    assert advanced.last_verification_context["position_source"] == "explicit_frame"
    assert advanced.validator.validate_positions.call_args.args == ({7: (10, 10)},)

@pytest.mark.parametrize("arguments, message", [
    ({"frame_idx": 2}, "has not been applied"),
    ({"frame_idx": -1}, "non-negative integer"),
    ({"frame_idx": 1.5}, "non-negative integer"),
    ({"frame_idx": True}, "non-negative integer"),
    ({"droplet_ids": [1]}, "no active verification target"),
    ({"droplet_ids": []}, "No active droplets"),
    ({"frame_idx": 0, "expected_positions": {"7": [10, 10]}}, "not both"),
    ({"expected_positions": {}}, "non-empty mapping"),
    ({"expected_positions": {"7": [10]}}, "integer \\[row, col\\]"),
    ({"expected_positions": {"7": [-1, 3]}}, "integer \\[row, col\\]"),
    ({"expected_positions": {"7": [1.5, 3]}}, "integer \\[row, col\\]"),
    ({"expected_positions": {"7": [True, 3]}}, "integer \\[row, col\\]"),
    ({"expected_positions": {"9": [10, 10]}}, "no registered footprint"),
    ({"expected_positions": {"7": [10, 10]}, "droplet_ids": [8]}, "no active verification target"),
])
def test_invalid_targets_fail_before_camera_or_stage(advanced, arguments, message):
    with pytest.raises(ValueError, match=message):
        advanced.verify_droplets(**arguments)
    advanced.validator.validate_positions.assert_not_called()


def test_no_applied_frame_provides_actionable_retry(advanced):
    advanced.executor.last_applied_frame_index = None
    with pytest.raises(ValueError, match="retry verify_droplets.*expected_positions"):
        advanced.verify_droplets(droplet_ids=[7])
    advanced.validator.validate_positions.assert_not_called()


def test_no_plan_explicit_positions_work_with_real_vision_branch(advanced):
    advanced.plan = None
    advanced.executor = None
    advanced.verify_droplets(expected_positions={"7": [60, 61]})
    assert advanced.validator.validate_positions.call_args.args == ({7: (60, 61)},)
    assert advanced.last_verification_context["frame_idx"] is None
    assert advanced.last_verification_context["position_source"] == "explicit_positions"


def test_moving_executor_rejects_inspection(advanced):
    advanced.executor.state.is_executing = True
    with pytest.raises(ValueError, match="Pause at a breakpoint"):
        advanced.verify_droplets(expected_positions={"7": [60, 61]})
    advanced.validator.validate_positions.assert_not_called()


def test_debug_without_plan_is_labelled_and_never_calls_vision(advanced):
    advanced.plan = None
    advanced.executor = None
    result, files = advanced.verify_droplets(expected_positions={"7": [60, 61]}, debug=True)
    assert isinstance(result[7], bool)
    assert files == {}
    assert advanced.last_verification_context["simulated"] is True
    advanced.validator.validate_positions.assert_not_called()


def test_explicit_target_subset(advanced):
    advanced.verify_droplets(expected_positions={"7": [60, 61], "99": [20, 20]}, droplet_ids=[7])
    assert advanced.validator.validate_positions.call_args.args == ({7: (60, 61)},)


def test_explicit_verification_keeps_result_shape_and_acquisition_scope(advanced):
    advanced.validator.validate_positions.return_value = ({7: False}, {7: "photo.jpg"})
    advanced.verify_droplets(expected_positions={"7": [10, 11]})
    context = advanced.last_verification_context
    assert context["frame_idx"] is None
    evidence = advanced.executor.last_applied_frame_plan.transport_checkpoints["observations"]["7"]
    assert evidence["frame_index"] == 1
    assert evidence["result"] is False
    assert evidence["shape"] == [[0, 0], [0, 1], [1, 0], [1, 1]]
    view = runtime_for(advanced)._executed_droplet_state(advanced)
    assert view["droplets"][0]["verified_at_executed_position"] is False
    assert view["droplets"][0]["last_verification"]["position_source"] == "explicit_positions"


@pytest.mark.parametrize("failure", [False, True])
def test_shared_vision_pipeline_restores_settings_and_forwards_shape(failure):
    v = DropletPositionValidator.__new__(DropletPositionValidator)
    v.stage = v.camera = v.streamer = object()
    v.logger = Mock()
    settings = {"light": 2}
    v._snapshot_brightfield_standard_setup = Mock(return_value=settings)
    v._ensure_brightfield_standard_setup = Mock()
    v._restore_brightfield_standard_setup = Mock()
    v._check_droplet_at_position = Mock(return_value=(False, None))
    droplets = [object()]
    if failure:
        v._check_droplet_at_position.side_effect = RuntimeError("camera failure")
        with pytest.raises(RuntimeError, match="camera failure"):
            v.validate_positions({7: (60, 61)}, droplets=droplets)
    else:
        assert v.validate_positions({7: (60, 61)}, droplets=droplets) == ({7: False}, {7: None})
    if failure:
        v._check_droplet_at_position.assert_called_once_with(7, (60, 61), True, None, droplets=droplets)
    else:
        assert [call.args[2] for call in v._check_droplet_at_position.call_args_list] == [True, False, False]
    v._restore_brightfield_standard_setup.assert_called_once_with(settings)


def runtime_for(advanced):
    runtime = DropLogicMCPRuntime.__new__(DropLogicMCPRuntime)
    runtime.system = SimpleNamespace(advanced_drop=advanced)
    return runtime


def test_runtime_returns_resolved_frame_and_coordinates(advanced):
    result = runtime_for(advanced).verify_droplets(droplet_ids=[7])
    assert result["frame_idx"] == 1
    assert result["position_source"] == "last_applied_frame"
    assert result["expected_positions"] == {"7": [10, 11]}
    assert result["simulated"] is False


def test_runtime_debug_does_not_return_stale_stage_movements(advanced):
    advanced.validator.last_stage_movements = [{"droplet_id": 99}]
    result = runtime_for(advanced).verify_droplets(expected_positions={"7": [60, 61]}, debug=True)
    assert result["stage_movements"] == []
    assert result["simulated"] is True


def test_actual_mcp_schema_and_json_call_without_frame_or_plan(advanced):
    from droplogic.mcp.server import build_server
    advanced.plan = None
    advanced.executor = None
    mcp = build_server(runtime_for(advanced))

    async def exercise():
        tools = await mcp.list_tools()
        schema = next(t.inputSchema for t in tools if t.name == "verify_droplets")
        assert "frame_idx" not in schema.get("required", [])
        assert "expected_positions" in schema["properties"]
        result = await mcp.call_tool("verify_droplets", {"expected_positions": {"7": [60, 61]}, "debug": True})
        # FastMCP versions may return content alone or (content, structuredContent).
        content = result[0] if isinstance(result, tuple) else result
        payload = json.loads(next(block.text for block in content if block.type == "text"))
        assert payload["expected_positions"] == {"7": [60, 61]}
        assert payload["position_source"] == "explicit_positions"
        assert payload["frame_idx"] is None
        assert payload["simulated"] is True

    asyncio.run(exercise())


def test_executor_verification_uses_executing_plan_and_only_active_ids(advanced):
    executing_plan = advanced.plan
    advanced.plan = SimpleNamespace(frames=[object()], droplet_trajectories={99: [(90, 90)]})
    validator = DropletPositionValidator.__new__(DropletPositionValidator)
    validator.advanced_drop = advanced
    validator.system_context = SimpleNamespace(advanced_drop=advanced)
    validator.validate_positions = Mock(return_value=({7: True}, {}))
    assert validator.validate_sipp_frame(frame_idx=1, plan=executing_plan) == ({7: True}, {})
    validator.validate_positions.assert_called_once_with({7: (10, 11)}, 1, True, None)


def test_executor_explicit_empty_active_list_does_not_check_old_trajectories(advanced):
    advanced.plan.active_droplets_per_frame[1] = []
    validator = DropletPositionValidator.__new__(DropletPositionValidator)
    validator.advanced_drop = advanced
    validator.system_context = SimpleNamespace(advanced_drop=advanced)
    validator.validate_positions = Mock(return_value=({}, {}))
    validator.validate_sipp_frame(frame_idx=1)
    validator.validate_positions.assert_called_once_with({}, 1, True, None)


def test_executor_passes_its_plan_to_internal_verification(advanced):
    from droplogic.utils.advanced_drop.plan_executor import PlanExecutor
    executor = SimpleNamespace(validator=Mock(), current_plan=advanced.plan)
    PlanExecutor._handle_verification(executor, 1)
    executor.validator.validate_sipp_frame.assert_called_once_with(frame_idx=1, plan=advanced.plan)
