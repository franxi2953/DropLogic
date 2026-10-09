"""Applied state and verification scope, without camera or hardware calls."""
import copy
import threading
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from droplogic.mcp.runtime import DropLogicMCPRuntime
from droplogic.utils.advanced_drop.common import create_droplet
from droplogic.utils.advanced_drop.checkpoint import plan_from_data, plan_to_data


def case(path=None, index=1, simulated=False):
    path = path or [(5, 5), (5, 6), (5, 10)]
    droplets = [create_droplet(7, (5, 5), (5, 10), width=1, height=1, name="DNA")]
    droplets[0].verified = True
    applied = SimpleNamespace(
        frames=[np.zeros((16, 16), dtype=int) for _ in path],
        droplet_trajectories={7: path}, active_droplets_per_frame=[[7] for _ in path],
        targets_reached={7: True}, events=[],
        transport_checkpoints={"confirmed": {"7": {
            "position": [5, 5], "frame_idx": 0, "shape": [[0, 0]], "simulated": simulated}}},
    )
    advanced = SimpleNamespace(plan=applied, droplets=droplets, executor=SimpleNamespace(
        execution_lock=threading.RLock(), last_applied_frame_index=index,
        last_applied_frame_plan=applied, last_applied_frame_droplets=copy.deepcopy(droplets),
        last_applied_frame_matrix=applied.frames[index], last_applied_frame_active_droplet_ids=[7],
    ))
    return object.__new__(DropLogicMCPRuntime), advanced


def test_intermediate_position_is_not_the_future_target_or_old_verification():
    runtime, advanced = case()
    record = runtime._executed_droplet_state(advanced)["droplets"][0]
    assert record["executed_position"] == [5, 6]
    assert record["planned_target"] == [5, 10]
    assert record["last_verification"]["position"] == [5, 5]
    assert record["last_verification"]["matches_executed_state"] is False
    assert record["verified_at_executed_position"] is None
    assert "at_target" not in record


def test_pending_merge_keeps_applied_ingredients_shape_and_metadata():
    runtime, advanced = case()
    child = create_droplet(8, (10, 5), (10, 5), width=1, height=1, name="Salt")
    advanced.executor.last_applied_frame_droplets.append(copy.deepcopy(child))
    advanced.executor.last_applied_frame_active_droplet_ids.append(8)
    applied = advanced.executor.last_applied_frame_plan
    applied.droplet_trajectories[8] = [(10, 5)] * 3
    applied.active_droplets_per_frame = [[7, 8]] * 3
    future = copy.deepcopy(applied)
    future.active_droplets_per_frame[-1] = [7]
    advanced.plan = future
    advanced.droplets[0].shape = {(row, col) for row in range(2) for col in range(5)}
    advanced.droplets[0].description = "Future mixed composition"
    view = runtime._executed_droplet_state(advanced)
    assert [d["id"] for d in view["droplets"]] == [7, 8]
    assert view["droplets"][0]["shape_size"] == 1
    assert view["droplets"][0]["description"] != "Future mixed composition"
    assert view["droplets"][1]["planned_active"] is False


@pytest.mark.parametrize("path,simulated,expected", [
    ([(5, 5), (5, 5)], False, True),
    ([(5, 5), (5, 5)], True, None),
    ([(5, 5), (5, 6), (5, 5)], False, None),
])
def test_confirmed_evidence_expires_after_travel_even_when_returning(path, simulated, expected):
    runtime, advanced = case(path, len(path) - 1, simulated)
    record = runtime._executed_droplet_state(advanced)["droplets"][0]
    assert record["verified_at_executed_position"] is expected


@pytest.mark.parametrize("result", [True, False, None])
def test_latest_camera_batch_keeps_true_false_null(result):
    runtime, advanced = case()
    advanced.plan.transport_checkpoints["last_verification"] = {
        "frame_idx": 1, "positions": {"7": [5, 6]}, "shapes": {"7": [[0, 0]]},
        "results": {"7": result}, "simulated": False,
    }
    record = runtime._executed_droplet_state(advanced)["droplets"][0]
    assert record["verified_at_executed_position"] is result
    assert record["last_verification"]["frame_index"] == 1


def test_missing_snapshot_or_position_is_unknown_never_registered_fallback():
    runtime, advanced = case()
    advanced.plan.droplet_trajectories[7][1] = None
    view = runtime._executed_droplet_state(advanced)
    assert view["droplets"] == []
    assert view["inventory_omitted_ids"] == [7]
    advanced.executor.last_applied_frame_droplets = None
    assert runtime._executed_droplet_state(advanced)["inventory_available"] is False


def test_same_position_does_not_resurrect_invalidated_verification():
    runtime, advanced = case([(5, 5), (5, 5)])
    advanced.executor.last_applied_frame_droplets[0].verified = None
    record = runtime._executed_droplet_state(advanced)["droplets"][0]
    assert record["verified_at_executed_position"] is None
    assert record["last_verification"]["matches_executed_state"] is False


def test_explicit_camera_positions_override_older_transport_evidence():
    runtime, advanced = case()
    advanced.plan.transport_checkpoints["observations"] = {"7": {
        "frame_index": 1, "position_source": "explicit_positions", "position": [5, 6],
        "shape": [[0, 0]], "result": False, "simulated": False,
    }}
    record = runtime._executed_droplet_state(advanced)["droplets"][0]
    assert record["verified_at_executed_position"] is False
    assert record["last_verification"]["position_source"] == "explicit_positions"


def test_checking_other_droplet_does_not_resurrect_an_older_pass():
    runtime, advanced = case([(5, 5), (5, 5)])
    advanced.plan.transport_checkpoints["observations"] = {"7": {
        "frame_index": 1, "position_source": "last_applied_frame", "position": [5, 5],
        "shape": [[0, 0]], "result": False, "simulated": False,
    }}
    advanced.plan.transport_checkpoints["last_verification"] = {
        "frame_idx": 1, "results": {"8": True}, "positions": {"8": [2, 3]},
    }
    record = runtime._executed_droplet_state(advanced)["droplets"][0]
    assert record["verified_at_executed_position"] is False


def test_latest_camera_observations_survive_plan_serialization():
    from droplogic.utils.advanced_drop.common import DropletPlan
    plan = DropletPlan(frames=[np.zeros((4, 4), dtype=int)], frame_count=1,
        droplet_trajectories={7: [(1, 1)]}, active_droplets_per_frame=[[7]], events=[],
        planning_success=True, conflicts_resolved=[], targets_reached={7: True})
    plan.transport_checkpoints = {"observations": {"7": {
        "result": False, "frame_index": 0, "position": [1, 1],
        "shape": [[0, 0]], "position_source": "explicit_positions", "simulated": False}}}
    import json
    restored = plan_from_data(json.loads(json.dumps(plan_to_data(plan))))
    assert restored.transport_checkpoints == plan.transport_checkpoints


def test_shape_change_expires_positive_evidence_even_at_the_same_position():
    runtime, advanced = case([(5, 5), (5, 5)])
    advanced.executor.last_applied_frame_droplets[0].shape = {(0, 0), (0, 1)}
    record = runtime._executed_droplet_state(advanced)["droplets"][0]
    assert record["verified_at_executed_position"] is None
    assert record["last_verification"]["matches_executed_state"] is False


def test_runtime_status_and_execution_summary_expose_applied_inventory():
    runtime, advanced = case()
    # Use real status/summary paths; stub only unrelated services, never the
    # droplet projection or serializer under test.
    with patch.object(DropLogicMCPRuntime, "_build_front_panel_service", return_value=None):
        runtime = DropLogicMCPRuntime()
    runtime.system = SimpleNamespace(advanced_drop=advanced)
    runtime.system_name = "simulator"
    advanced.executor.status = lambda: {"current_frame": 2}
    with patch.object(runtime, "plan_summary", return_value={"frame_count": 3}), \
         patch.object(runtime, "_advanced_drop_timeline_status", return_value={}), \
         patch.object(runtime, "visualizer_status", return_value={}):
        status = runtime.status()
        assert status["state_views"]["executed"]["droplets"][0]["executed_position"] == [5, 6]
        summary = runtime.execution_status_summary(include_matrix=False, include_planning_job=False, include_execution_wait=False)
        assert summary["state_views"]["executed"] == status["state_views"]["executed"]
        no_details = runtime.execution_status_summary(include_droplets=False, include_matrix=False, include_planning_job=False, include_execution_wait=False)
        assert "droplets" not in no_details["state_views"]["executed"]
