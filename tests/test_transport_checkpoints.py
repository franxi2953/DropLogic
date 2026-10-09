from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

# Runtime imports the hardware module before AdvancedDrop (existing import convention).
from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime
from droplogic.utils.advanced_drop import AdvancedDrop
from droplogic.utils.advanced_drop.common import DropletPlan, create_droplet
from droplogic.utils.advanced_drop.move import move, transport_checkpoint_schedule, transport_warnings


def plan_for(trajectories, active=None):
    count = max(len(path) for path in trajectories.values())
    return DropletPlan(
        frames=[np.zeros((32, 32), dtype=np.int32) for _ in range(count)],
        frame_count=count, droplet_trajectories=trajectories,
        active_droplets_per_frame=[] if active is None else active,
        events=[], planning_success=True, conflicts_resolved=[], targets_reached={},
    )


def shaped_plan(shapes):
    plan = plan_for({did: [(row, col) for col in range(9)] for did, (row, col) in shapes.items()})
    plan.droplet_shapes = {
        did: ([(0, 0)] if dims == (1, 1) else
              [(0, col) for col in range(dims[1])] if dims[0] == 1 else
              [(row, 0) for row in range(dims[0])] if dims[1] == 1 else
              [(row, col) for row in range(dims[0]) for col in range(dims[1])])
        for did, dims in shapes.items()
    }
    return plan


def test_default_schedule_selects_narrow_and_skips_stable():
    plan = shaped_plan({1: (1, 1), 2: (1, 3), 3: (2, 2)})
    result = transport_checkpoint_schedule(plan)
    assert result['droplet_ids'] == [1, 2]
    assert result['skipped_stable_droplet_ids'] == [3]
    assert result['checkpoint_distance'] == 4
    assert result['checkpoint_distance_source'] == 'narrow_default'


def test_explicit_stable_schedule_includes_all_shapes():
    plan = shaped_plan({1: (1, 2), 2: (3, 3)})
    result = transport_checkpoint_schedule(plan, include_stable=True, checkpoint_distance=7)
    assert result['droplet_ids'] == [1, 2]
    assert result['skipped_stable_droplet_ids'] == []
    assert result['checkpoint_distance'] == 7


def test_missing_explicit_id_is_rejected_before_shape_filtering():
    plan = shaped_plan({1: (2, 2)})
    with pytest.raises(ValueError, match='No trajectory'):
        transport_checkpoint_schedule(plan, droplet_ids=[99])


def test_restoring_a_plan_discards_stale_transport_warning_text():
    runtime = object.__new__(DropLogicMCPRuntime)
    advanced = SimpleNamespace(plan=None, droplets=[])
    plan = plan_for({1: [(1, col) for col in range(3)]})
    plan.transport_warnings = [{"recommended_checkpoint_distance": 10}]
    runtime._restore_advanced_drop_planning_snapshot(advanced, plan, None)
    assert advanced.plan.transport_warnings == []


def runtime_for(plan, cursor=0):
    runtime = object.__new__(DropLogicMCPRuntime)
    advanced = object.__new__(AdvancedDrop)
    advanced.plan = plan
    advanced.executor = SimpleNamespace(state=SimpleNamespace(current_frame=cursor))
    runtime.system = SimpleNamespace(advanced_drop=advanced)
    return runtime


def test_schedule_uses_actual_distance_not_frame_count_and_never_mutates():
    path = [(3, 0)] * 20 + [(3, col) for col in range(1, 21)]
    plan = plan_for({7: path})
    before = list(path)
    result = transport_checkpoint_schedule(plan, checkpoint_distance=10)
    assert [item['frame_number'] for item in result['checkpoints']] == [0, 29, 39]
    assert result['checkpoints'][1]['expected_positions'] == {'7': [3, 10]}
    assert result['distance_travelled'] == {'7': 20}
    assert result['destination_positions'] == {'7': [3, 20]}
    assert plan.droplet_trajectories[7] == before
    assert plan.transport_warnings == []


def test_checkpoints_combine_simultaneous_movers():
    plan = plan_for({1: [(1, col) for col in range(6)], 2: [(4, col) for col in range(6)]})
    result = transport_checkpoint_schedule(plan, checkpoint_distance=3)
    assert [item['frame_number'] for item in result['checkpoints']] == [0, 3, 5]
    assert result['checkpoints'][1]['droplet_ids'] == [1, 2]


def test_birth_inactive_placeholders_and_consumption_do_not_shift_frames():
    path = [None, (1, 0), (1, 1), (1, 2), None, None]
    plan = plan_for({7: path}, active=[[], [7], [7], [7], [], []])
    result = transport_checkpoint_schedule(plan, checkpoint_distance=2)
    assert [item['frame_number'] for item in result['checkpoints']] == [1, 3]
    assert result['checkpoints'][0]['reasons'] == ['activation']
    assert result['checkpoints'][1]['expected_positions'] == {'7': [1, 2]}
    assert result['checkpoints'][1]['reasons'] == ['distance', 'final']
    assert result['distance_travelled'] == {'7': 2}


def test_explicit_empty_active_frames_produce_no_checkpoints():
    plan = plan_for({7: [(1, 1), (1, 2), (1, 3)]}, active=[[], [], []])
    assert transport_checkpoint_schedule(plan)['checkpoints'] == []


def test_active_malformed_point_is_rejected_instead_of_compressing_time():
    plan = plan_for({7: [(1, 0), None, (1, 2)]})
    with pytest.raises(ValueError, match='at frame 1'):
        transport_checkpoint_schedule(plan)


@pytest.mark.parametrize('value', [0, -1, 1.5, True, float('inf')])
def test_checkpoint_distance_rejects_invalid_values(value):
    with pytest.raises(ValueError, match='checkpoint_distance'):
        transport_checkpoint_schedule(plan_for({1: [(1, 1)]}), checkpoint_distance=value)


def test_mcp_delegates_and_defaults_to_remaining_plan():
    runtime = runtime_for(plan_for({7: [(1, col) for col in range(31)]}), cursor=16)
    result = runtime.transport_checkpoint_schedule(droplet_ids=[7])
    assert result['start_frame'] == 15
    assert [item['frame_number'] for item in result['checkpoints']] == [15, 19, 23, 27, 30]
    assert result['distance_travelled'] == {'7': 15}
    assert runtime.transport_checkpoint_schedule(start_frame=0)['distance_travelled'] == {'7': 30}
    with pytest.raises(DropLogicMCPError, match='No trajectory'):
        runtime.transport_checkpoint_schedule(droplet_ids=[99])


def test_complete_plan_does_not_recommend_replaying_old_routes():
    runtime = runtime_for(plan_for({7: [(1, col) for col in range(31)]}), cursor=31)
    result = runtime.transport_checkpoint_schedule()
    assert [item['frame_number'] for item in result['checkpoints']] == [30]
    assert result['distance_travelled'] == {'7': 0}


def test_detour_warns_even_when_destination_is_near():
    path = [(2, col) for col in range(11)] + [(2, col) for col in range(9, 1, -1)]
    plan = plan_for({4: path})
    warnings = transport_warnings(plan)
    assert warnings[0]['droplets'] == [{'droplet_id': 4, 'distance': 18}]
    assert warnings[0]['recommended_arguments'] == {'droplet_ids': [4], 'checkpoint_distance': 4}
    assert transport_warnings(plan_for({4: [(2, col) for col in range(5)]})) == []


def test_core_move_and_advanced_move_keep_plan_contract_and_warn_only_new_segment():
    system = SimpleNamespace(state={'electrode_matrix': {'matrix': np.zeros((32, 32), dtype=np.int32)}}, logger=Mock())
    advanced = AdvancedDrop(system)
    advanced.droplets.create_droplet(7, (5, 2), (5, 18), width=1, height=1)
    with patch('droplogic.utils.advanced_drop.move.transport_checkpoint_schedule', wraps=transport_checkpoint_schedule) as schedule:
        result = advanced.move()
    assert isinstance(result, DropletPlan)
    assert result.planning_success
    assert schedule.called
    assert result.transport_warnings[0]['droplets'] == [{'droplet_id': 7, 'distance': 16}]
    assert advanced.transport_checkpoint_schedule(droplet_ids=[7])['distance_travelled'] == {'7': 16}
    advanced.droplets[0].target_corner = (5, 19)
    next_result = advanced.move()
    assert next_result.transport_warnings == [], 'Do not repeat an old long-route warning on a short append'
    droplet = create_droplet(8, (8, 2), (8, 18), width=1, height=1)
    direct = move([droplet], np.zeros((32, 32), dtype=np.int32))
    assert isinstance(direct, DropletPlan)
    assert direct.transport_warnings[0]['droplets'][0]['distance'] == 16


def test_warning_survives_compact_mcp_background_result_and_changes_next_step():
    runtime = runtime_for(plan_for({7: [(1, col) for col in range(21)]}))
    plan = runtime.system.advanced_drop.plan
    plan.transport_warnings = transport_warnings(plan)
    summary = runtime.plan_summary(plan)
    assert runtime._compact_plan_status(summary)['transport_warnings'] == plan.transport_warnings
    payload = {'ok': True, 'transport_warnings': plan.transport_warnings, 'plan': summary}
    assert runtime._compact_advanced_drop_job_result(payload)['transport_warnings'] == plan.transport_warnings
    assert 'transport_checkpoint_schedule' in runtime._planning_next_step('move', summary)
    summary['transport_warnings'] = []
    assert 'transport_checkpoint_schedule' not in runtime._planning_next_step('move', summary)


def test_warning_reaches_actual_mcp_plan_move_response():
    with patch.object(DropLogicMCPRuntime, '_build_front_panel_service', return_value=None):
        runtime = DropLogicMCPRuntime()
    runtime.system_name = 'simulator'
    system = SimpleNamespace(state={'electrode_matrix': {'matrix': np.zeros((32, 32), dtype=np.int32)}}, logger=Mock())
    runtime.system = system
    advanced = AdvancedDrop(system)
    advanced.droplets.create_droplet(7, (5, 2), (5, 18), width=1, height=1)
    with pytest.raises(DropLogicMCPError, match='long route') as error:
        runtime.plan_move()
    assert error.value.payload['reason'] == 'long_narrow_move_requires_checkpoints'
    assert 'arguments' not in error.value.payload['retry']
    assert 'nearer cardinal' in error.value.payload['retry']['instruction']


def test_real_background_move_exposes_warning_after_job_completion():
    with patch.object(DropLogicMCPRuntime, '_build_front_panel_service', return_value=None):
        runtime = DropLogicMCPRuntime()
    runtime.system_name = 'simulator'
    runtime.system = SimpleNamespace(state={'electrode_matrix': {'matrix': np.zeros((32, 32), dtype=np.int32)}}, logger=Mock())
    advanced = AdvancedDrop(runtime.system)
    advanced.droplets.create_droplet(7, (5, 2), (5, 18), width=1, height=1)
    started = runtime.plan_move(background=True)
    runtime._advanced_drop_job_thread.join(timeout=3)
    assert not runtime._advanced_drop_job_thread.is_alive()
    status = runtime.advanced_drop_job_status()
    assert status['job_id'] == started['job_id']
    assert status['ok'] is False
    assert status['completed'] is True
    assert status['error']['reason'] == 'long_narrow_move_requires_checkpoints'
