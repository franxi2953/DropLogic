from types import SimpleNamespace

import numpy as np
import pytest

from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime


def runtime_for(trajectories, active=None):
    runtime = object.__new__(DropLogicMCPRuntime)
    plan = SimpleNamespace(
        frames=[np.zeros((8, 8), dtype=np.uint8) for _ in range(len(next(iter(trajectories.values()))))],
        droplet_trajectories=trajectories,
        active_droplets_per_frame=active or [],
    )
    runtime.system = SimpleNamespace(advanced_drop=SimpleNamespace(plan=plan))
    return runtime


def test_schedule_uses_electrode_distance_and_returns_expected_positions():
    runtime = runtime_for({7: [(1, index) for index in range(21)]})

    result = runtime.transport_checkpoint_schedule(
        droplet_ids=[7], checkpoint_distance=10
    )

    assert result["checkpoint_distance"] == 10
    assert result["destination_positions"] == {"7": [1, 20]}
    assert [item["frame_number"] for item in result["checkpoints"]] == [0, 10, 20]
    assert result["checkpoints"][1]["expected_positions"] == {"7": [1, 10]}
    assert result["checkpoints"][1]["distance_travelled"] == {"7": 10}


def test_schedule_aggregates_droplets_and_filters_inactive_ids():
    trajectories = {
        1: [(1, index) for index in range(6)],
        2: [(4, index) for index in range(6)],
    }
    active = [[1, 2] for _ in range(6)]
    active[3] = [1]
    runtime = runtime_for(trajectories, active=active)

    result = runtime.transport_checkpoint_schedule(checkpoint_distance=3)

    by_frame = {item["frame_number"]: item for item in result["checkpoints"]}
    assert by_frame[3]["droplet_ids"] == [1]
    assert by_frame[5]["droplet_ids"] == [1, 2]


def test_schedule_is_read_only_and_rejects_unknown_droplet():
    runtime = runtime_for({7: [(1, 1), (1, 2)]})
    plan_before = runtime.system.advanced_drop.plan

    with pytest.raises(DropLogicMCPError, match="No trajectory"):
        runtime.transport_checkpoint_schedule(droplet_ids=[99])

    assert runtime.system.advanced_drop.plan is plan_before
    assert runtime.system.advanced_drop.plan.droplet_trajectories == {7: [(1, 1), (1, 2)]}


def test_schedule_respects_an_explicit_empty_active_frame():
    runtime = runtime_for({7: [(1, 1), (1, 2), (1, 3)]}, active=[[], [], []])

    result = runtime.transport_checkpoint_schedule(checkpoint_distance=1)

    assert result["checkpoints"] == []
