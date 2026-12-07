"""Registration must reject geometry before the registry or plan is mutated."""
import copy
import logging
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime
from droplogic.utils.advanced_drop import AdvancedDrop
from droplogic.utils.advanced_drop.common import DropletList, DropletPlan


def runtime_with_matrix(rows=128, columns=128):
    system = SimpleNamespace(logger=logging.getLogger(__name__), state={})
    advanced = object.__new__(AdvancedDrop)
    advanced.system = system
    advanced.plan = DropletPlan(
        frames=[np.zeros((rows, columns), dtype=np.int32)], frame_count=1,
        droplet_trajectories={}, active_droplets_per_frame=[[]], events=[],
        planning_success=True, conflicts_resolved=[], targets_reached={},
    )
    advanced.droplets = DropletList(system, advanced)
    system.advanced_drop = advanced
    runtime = object.__new__(DropLogicMCPRuntime)
    runtime.system = system
    runtime._lock = threading.RLock()
    return runtime, advanced


@pytest.mark.parametrize("origin,target,width,height,shape", [
    ([20, 120], None, 10, 10, None),  # Original 100 logical / 80 applied regression.
    ([127, 20], None, 1, 2, None),
    ([-1, 20], None, 1, 1, None),
    ([20, -1], None, 1, 1, None),
    ([20, 20], [120, 120], 10, 10, None),
    ([127, 127], None, None, None, [[0, 0], [1, 0]]),
    ([0, 0], None, None, None, [[0, 0], [-1, 0]]),
])
def test_invalid_single_creation_preserves_registry_plan_and_verification(origin, target, width, height, shape):
    runtime, advanced = runtime_with_matrix()
    runtime.create_droplet(1, [5, 5])
    advanced.droplets[0].verified = True
    previous = advanced.plan
    frames = [f.copy() for f in previous.frames]
    with pytest.raises(DropLogicMCPError, match="electrodes outside.*No droplets were created"):
        runtime.create_droplet(2, origin, target, width, height, shape)
    assert [d.id for d in advanced.droplets] == [1]
    assert advanced.droplets[0].verified is True
    assert advanced.plan is previous
    for before, after in zip(frames, advanced.plan.frames):
        np.testing.assert_array_equal(before, after)


def test_invalid_last_batch_entry_creates_nothing_and_reports_count():
    runtime, advanced = runtime_with_matrix()
    previous = advanced.plan
    with pytest.raises(DropLogicMCPError, match="Droplet 2 origin=.*20 electrodes outside"):
        runtime.add_droplets([
            {"id": 1, "origin": [20, 20], "width": 10, "height": 10},
            {"id": 2, "origin": [20, 120], "width": 10, "height": 10},
        ])
    assert not advanced.droplets
    assert advanced.plan is previous
    assert len(previous.frames) == 1
    assert previous.frames[0].sum() == 0


def test_invalid_batch_target_is_rejected_before_any_creation():
    runtime, advanced = runtime_with_matrix(8, 12)
    with pytest.raises(DropLogicMCPError, match="target=.*8x12 matrix"):
        runtime.add_droplets([
            {"id": 1, "origin": [1, 1]},
            {"id": 2, "origin": [3, 3], "target": [7, 11], "width": 2, "height": 2},
        ])
    assert not advanced.droplets
    assert len(advanced.plan.frames) == 1


def test_valid_rectangle_extends_down_and_right_and_keeps_full_area():
    runtime, advanced = runtime_with_matrix(8, 12)
    result = runtime.create_droplet(1, [6, 9], width=3, height=2)
    assert result["ok"] is True
    assert advanced.droplets[0].electrode_count == 6
    frame = advanced.plan.frames[-1]
    assert frame.sum() == 6
    assert frame[6:8, 9:12].sum() == 6


@pytest.mark.parametrize("dimensions", [{"width": 2}, {"height": 2},
    {"width": 0, "height": 2}, {"width": -1, "height": 2},
    {"width": 1.5, "height": 2}, {"shape": []}])
def test_invalid_dimensions_cannot_silently_become_one_electrode(dimensions):
    runtime, advanced = runtime_with_matrix()
    with pytest.raises(DropLogicMCPError, match="No droplets were created"):
        runtime.add_droplets([{"id": 1, "origin": [20, 20], **dimensions}])
    assert not advanced.droplets
    assert len(advanced.plan.frames) == 1


def test_valid_default_and_custom_shapes_still_work_in_batches():
    runtime, advanced = runtime_with_matrix()
    result = runtime.add_droplets([
        {"id": 1, "origin": [5, 5]},
        {"id": 2, "origin": [127, 126], "shape": [[0, 0], [0, 1]]},
    ])
    assert result["created_count"] == 2
    assert advanced.plan.frames[-1].sum() == 3


def test_unknown_matrix_dimensions_do_not_allow_unchecked_creation():
    runtime, advanced = runtime_with_matrix()
    advanced.plan.frames = []
    with pytest.raises(DropLogicMCPError, match="matrix dimensions unavailable"):
        runtime.create_droplet(1, [0, 0])
    assert not advanced.droplets


@pytest.mark.parametrize('origin,width,height,vital_space', [
    ([42, 112], 2, 2, 1),  # Product created inside the observed reservoir.
    ([39, 112], 2, 1, 0),  # Existing reservoir halo still applies.
    ([37, 112], 2, 1, 3),  # Candidate halo applies in the other direction.
    ([39, 109], 1, 1, 0),  # Diagonal Chebyshev halo.
])
def test_overlap_or_either_vital_space_rejects_without_mutation(origin, width, height, vital_space):
    runtime, advanced = runtime_with_matrix()
    runtime.create_droplet(2, [40, 110], width=10, height=5)
    advanced.droplets[0].verified = True
    previous = advanced.plan
    frames = [f.copy() for f in previous.frames]
    with pytest.raises(DropLogicMCPError, match='invalid origin.*existing droplet or its vital space') as exc:
        runtime.create_droplet(5, origin, width=width, height=height, vital_space=vital_space)
    assert 'other_droplet_id": 2' in str(exc.value)
    assert 'plan_reservoir_extraction' in str(exc.value)
    assert advanced.plan is previous
    assert len(advanced.plan.frames) == len(frames)
    assert [d.id for d in advanced.droplets] == [2]
    assert advanced.droplets[0].verified is True
    for before, after in zip(frames, advanced.plan.frames):
        np.testing.assert_array_equal(before, after)


def test_clear_origin_but_colliding_target_is_rejected():
    runtime, advanced = runtime_with_matrix()
    runtime.create_droplet(1, [20, 20], width=10, height=10)
    with pytest.raises(DropLogicMCPError, match='invalid target'):
        runtime.create_droplet(2, [60, 60], target=[22, 22], width=2, height=2)
    assert len(advanced.droplets) == 1


def test_overlapping_batch_rejects_every_entry_before_mutation():
    runtime, advanced = runtime_with_matrix()
    previous = advanced.plan
    with pytest.raises(DropLogicMCPError, match='other_droplet_id'):
        runtime.add_droplets([
            {'id': 1, 'origin': [40, 110], 'width': 10, 'height': 5},
            {'id': 2, 'origin': [42, 112], 'width': 2, 'height': 2},
        ])
    assert not advanced.droplets
    assert advanced.plan is previous
    assert len(advanced.plan.frames) == 1


def test_clear_creation_preserves_one_inactive_electrode_gap():
    runtime, advanced = runtime_with_matrix()
    runtime.create_droplet(1, [20, 20], width=2, height=2)
    assert runtime.create_droplet(2, [20, 23], width=2, height=2)['ok']


def test_zero_halo_still_rejects_overlap_but_allows_adjacency():
    runtime, advanced = runtime_with_matrix()
    runtime.create_droplet(1, [20, 20], vital_space=0)
    assert runtime.create_droplet(2, [20, 21], vital_space=0)['ok']
    with pytest.raises(DropLogicMCPError, match='invalid origin'):
        runtime.create_droplet(3, [20, 20], vital_space=0)


def test_historical_inactive_droplet_does_not_block_creation():
    runtime, advanced = runtime_with_matrix()
    runtime.create_droplet(1, [20, 20])
    advanced.plan.active_droplets_per_frame[-1] = []
    assert runtime.create_droplet(2, [20, 20])['ok']


def test_creation_checks_previous_plan_frame_not_last_executed_frame():
    runtime, advanced = runtime_with_matrix()
    runtime.create_droplet(1, [20, 20])
    advanced.executor = SimpleNamespace(
        last_applied_frame_active_droplet_ids=[1],
        last_applied_frame_droplets=[copy.copy(advanced.droplets[0])],
    )
    advanced.plan.droplet_trajectories[1] = [(20, 20), (60, 60)]
    # The appended creation comes after the move to [60,60], so [20,20] is free.
    assert runtime.create_droplet(2, [20, 20])['ok']
    with pytest.raises(DropLogicMCPError, match='invalid origin'):
        runtime.create_droplet(3, [60, 60])


@pytest.mark.parametrize('vital_space', [-1, 1.5, True])
def test_invalid_vital_space_cannot_bypass_conflict_check(vital_space):
    runtime, advanced = runtime_with_matrix()
    with pytest.raises(DropLogicMCPError, match='nonnegative integer'):
        runtime.create_droplet(1, [20, 20], vital_space=vital_space)
    assert not advanced.droplets


def test_creation_uses_previous_frame_shape_not_stale_registry_shape():
    runtime, advanced = runtime_with_matrix()
    runtime.create_droplet(1, [20, 20], width=10, height=10)
    advanced.plan.droplet_shapes[1] = [(0, 0)]
    assert runtime.create_droplet(2, [25, 25])['ok']
    with pytest.raises(DropLogicMCPError, match='invalid origin'):
        runtime.create_droplet(3, [20, 21])
