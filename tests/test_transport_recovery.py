"""Real planner/executor geometry with synthetic vision; never uses hardware."""
import asyncio
import copy
import json
from types import SimpleNamespace
from threading import RLock
from unittest.mock import Mock, patch

import numpy as np
import pytest

from droplogic.mcp.runtime import DropLogicMCPRuntime
from droplogic.utils.advanced_drop import AdvancedDrop
from droplogic.utils.advanced_drop.checkpoint import plan_from_data, plan_to_data
from droplogic.utils.advanced_drop.feedback import DropletPositionValidator


def transport():
    system = SimpleNamespace(state={"electrode_matrix": {"matrix": np.zeros((32, 32), dtype=int)}}, logger=Mock())
    advanced = AdvancedDrop(system)
    for did, row in [(1, 5), (2, 15), (3, 25)]:
        advanced.droplets.create_droplet(did, (row, 3), (row, 3), width=1, height=1)
    advanced.move()
    advanced.executor.current_plan = advanced.plan
    apply(advanced, len(advanced.plan.frames) - 1)
    advanced.validator = Mock()
    advanced.validator.last_verification_attempts = {}
    advanced.validator.last_verification_frame_files = {}
    advanced.validator.validate_positions.return_value = ({1: True, 2: True, 3: True}, {})
    advanced.verify_droplets()
    for droplet in advanced.droplets:
        droplet.target_corner = (droplet.origin_corner[0], 8)
    advanced.move()
    advanced.executor.current_plan = advanced.plan
    apply(advanced, len(advanced.plan.frames) - 1)
    advanced.validator.validate_positions.return_value = ({1: False, 2: True, 3: False}, {})
    advanced.verify_droplets()
    return advanced


def apply(advanced, frame):
    advanced.executor._record_last_applied_frame(frame, advanced.plan.frames[frame])
    advanced.executor.state.current_frame = frame + 1
    advanced.executor.state.frames_executed = frame + 1
    advanced.executor.state.total_frames = len(advanced.plan.frames)


def test_batch_recovers_only_false_and_preserves_passing_and_executed_history():
    advanced = transport()
    boundary = advanced.executor.last_applied_frame_index
    history = [frame.copy() for frame in advanced.plan.frames]
    # Add a genuine planned tail, which must be discarded without replaying it.
    for droplet in advanced.droplets:
        droplet.target_corner = (droplet.origin_corner[0], 13)
    advanced.move()
    result = advanced.recover_transport_checkpoint()
    assert result["recovered_ids"] == [1, 3]
    assert result["preserved_ids"] == [2]
    assert result["expected_positions"] == {"1": [5, 3], "3": [25, 3]}
    assert result["destination_positions"] == {"1": [5, 13], "2": [15, 13], "3": [25, 13]}
    assert result["removed_frames"] > 0
    assert len(advanced.plan.frames) == boundary + 2
    assert all(np.array_equal(a, b) for a, b in zip(history, advanced.plan.frames))
    assert advanced.executor.state.current_frame == boundary + 1
    assert advanced.droplets.get_droplet(1).verified is None
    assert advanced.droplets.get_droplet(3).verified is None
    # Planning invalidates all state; the latest successful batch restores the
    # passing result from its recorded evidence, even after the tail was planned.
    assert advanced.droplets.get_droplet(2).origin_corner == (15, 8)
    assert advanced.droplets.get_droplet(2).verified is True
    assert advanced.plan.frames[-1][15, 8] == 1
    assert advanced.plan.frames[-1][5, 8] == 0
    assert advanced.plan.frames[-1][5, 3] == 1
    assert advanced.recover_transport_checkpoint() == result, "Retries must not append extra frames"
    apply(advanced, result["frame_number"])
    assert advanced.droplets.get_droplet(1).verified is None
    advanced.validator.validate_positions.return_value = ({1: True, 3: True}, {})
    advanced.verify_droplets(droplet_ids=[1, 3])
    assert advanced.droplets.get_droplet(1).verified is True


@pytest.mark.parametrize("fault", ["missing", "stale", "shape", "collision", "moving", "bounds", "forbidden"])
def test_invalid_recovery_never_trims_or_changes_positions(fault):
    advanced = transport()
    if fault == "missing":
        advanced.plan.transport_checkpoints["last_verification"]["previous"]["1"] = None
    elif fault == "stale":
        apply(advanced, advanced.executor.last_applied_frame_index - 1)
    elif fault == "shape":
        advanced.droplets.get_droplet(1).shape = {(0, 0), (0, 1)}
    elif fault == "collision":
        advanced.plan.transport_checkpoints["last_verification"]["previous"]["1"]["position"] = [15, 8]
    elif fault == "bounds":
        advanced.plan.transport_checkpoints["last_verification"]["previous"]["1"]["position"] = [-1, 3]
    elif fault == "forbidden":
        from droplogic.utils.advanced_drop.transport_recovery import _signature
        advanced.plan.frames[-1][5, 3] = -1
        advanced.plan.transport_checkpoints["last_verification"]["frame_signature"] = _signature(advanced.plan, len(advanced.plan.frames) - 1)
    else:
        advanced.executor.state.is_executing = True
    count = len(advanced.plan.frames)
    positions = [droplet.origin_corner for droplet in advanced.droplets]
    with pytest.raises(ValueError):
        advanced.recover_transport_checkpoint()
    assert len(advanced.plan.frames) == count
    assert [droplet.origin_corner for droplet in advanced.droplets] == positions


def test_checkpoint_evidence_survives_plan_serialization_and_extension():
    advanced = transport()
    restored = plan_from_data(plan_to_data(advanced.plan))
    assert restored.transport_checkpoints == advanced.plan.transport_checkpoints
    previous = copy.deepcopy(advanced.plan.transport_checkpoints)
    advanced.droplets.get_droplet(2).target_corner = (15, 9)
    advanced.move()
    assert advanced.plan.transport_checkpoints == previous


def test_recovery_survives_fresh_runtime_restore_without_hardware_replay(tmp_path):
    from test_runtime_checkpoint import runtime
    advanced = transport()
    original = runtime()
    original.system = advanced.system
    original.system.update_state = Mock()
    original.system.state["electrode_matrix"]["matrix"] = advanced.plan.frames[-1].copy()
    path = str(tmp_path / "state.json.gz")
    original.save_runtime_checkpoint(path)
    restored = runtime()
    restored.system.state = copy.deepcopy(original.system.state)
    restored.restore_runtime_checkpoint(path, restore_hardware=False)
    restored.system.update_state.assert_not_called()
    result = restored.system.advanced_drop.recover_transport_checkpoint()
    assert result["recovered_ids"] == [1, 3]
    assert restored.system.advanced_drop.droplets.get_droplet(2).verified is True


def test_camera_failure_clears_stale_recovery_and_keeps_verification_unknown():
    advanced = transport()
    advanced.validator.validate_positions.side_effect = RuntimeError("camera unavailable")
    with pytest.raises(RuntimeError, match="camera unavailable"):
        advanced.verify_droplets()
    assert all(droplet.verified is None for droplet in advanced.droplets)
    assert advanced.plan.transport_checkpoints["last_verification"] is None
    with pytest.raises(ValueError, match="No current transport verification"):
        advanced.recover_transport_checkpoint()


@pytest.mark.parametrize("stale", [False, True])
def test_real_capture_requires_new_camera_frame_before_detection(monkeypatch, stale):
    import droplogic.utils.advanced_drop.feedback as feedback
    validator = DropletPositionValidator.__new__(DropletPositionValidator)
    validator.logger = Mock()
    validator.advanced_drop = SimpleNamespace(droplets=[])
    validator.streamer = SimpleNamespace(frame_sequence=7, get_raw_frame=Mock(return_value=np.ones((8, 8), dtype=np.uint8)))
    validator.detector = Mock()
    validator.confidence_threshold = 0.5
    validator._wait_for_motion_blur_settlement = Mock()
    validator._check_droplet_near_center = Mock(return_value=True)
    validator.system_context = SimpleNamespace()
    monkeypatch.setattr(feedback, "calculate_droplet_center", lambda *args: {})
    now = [0.0]
    def advance(seconds):
        now[0] += seconds
        if not stale:
            validator.streamer.frame_sequence += 1
    monkeypatch.setattr(feedback.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(feedback.time, "sleep", advance)
    if stale:
        with pytest.raises(RuntimeError, match="No fresh camera frame"):
            validator._check_droplet_at_position(1, (5, 5), move_stage=False)
        validator.detector.detect.assert_not_called()
    else:
        assert validator._check_droplet_at_position(1, (5, 5), move_stage=False) == (True, None)
        assert validator.streamer.frame_sequence > 7
        validator.detector.detect.assert_called_once()


def test_recovery_real_mcp_schema_and_batch_call():
    from droplogic.mcp.server import build_server
    advanced = transport()
    runtime = DropLogicMCPRuntime.__new__(DropLogicMCPRuntime)
    runtime.system = advanced.system
    runtime._lock = RLock()
    server = build_server(runtime)
    async def exercise():
        schema = next(t.inputSchema for t in await server.list_tools() if t.name == "recover_transport_checkpoint")
        assert not schema.get("required")
        result = await server.call_tool("recover_transport_checkpoint", {})
        content = result[0] if isinstance(result, tuple) else result
        payload = json.loads(next(block.text for block in content if block.type == "text"))
        assert payload["ok"] is True
        assert payload["recovered_ids"] == [1, 3]
        assert payload["requires_verification"] is True
    asyncio.run(exercise())


def test_executor_continuation_invalidates_mover_but_keeps_stationary_verified():
    advanced = transport()
    for droplet in advanced.droplets:
        droplet.verified = True
    old = advanced.plan.frames[-1].copy()
    new = old.copy()
    new[5, 8], new[5, 9] = 0, 1
    advanced.plan.frames.append(new)
    advanced.plan.frame_count += 1
    for did, path in advanced.plan.droplet_trajectories.items():
        path.append((5, 9) if did == 1 else path[-1])
    advanced.plan.active_droplets_per_frame.append([1, 2, 3])
    apply(advanced, len(advanced.plan.frames) - 1)
    assert advanced.droplets.get_droplet(1).verified is None
    assert advanced.droplets.get_droplet(2).verified is True
    assert advanced.droplets.get_droplet(3).verified is True


@pytest.mark.parametrize("values, expected", [([False, False, False], False), ([False, True, False], True), ([True, True, True], True)])
def test_verification_captures_three_spaced_frames_and_moves_stage_once(values, expected):
    validator = DropletPositionValidator.__new__(DropletPositionValidator)
    validator.stage = validator.camera = validator.streamer = object()
    validator.system_context = SimpleNamespace()
    validator.advanced_drop = SimpleNamespace(droplets=[])
    validator.logger = Mock()
    validator._snapshot_brightfield_standard_setup = Mock(return_value={})
    validator._ensure_brightfield_standard_setup = Mock()
    validator._restore_brightfield_standard_setup = Mock()
    validator._check_droplet_at_position = Mock(side_effect=[(value, None) for value in values])
    with patch("droplogic.utils.advanced_drop.feedback.time.sleep") as sleep:
        result = validator.validate_positions({1: (5, 8)})
    assert result == ({1: expected}, {1: None})
    assert [call.args[2] for call in validator._check_droplet_at_position.call_args_list] == [True, False, False]
    assert [call.args for call in sleep.call_args_list] == [(0.5,), (0.5,)]
    assert validator.last_verification_attempts == {1: values}
    validator._restore_brightfield_standard_setup.assert_called_once()


@pytest.mark.parametrize("previous_state", [True, False])
@pytest.mark.parametrize("method,args", [
    ("move", ()), ("reservoir_extraction", (1,)),
    ("isometric_split", (1, [(0, 3)], [(1, 1)])),
    ("mix", (1,)), ("merge", ([1, 2], (10, 10))),
    ("correct_droplet_position", (1, (5, 4))),
])
def test_movement_primitives_invalidate_to_null_before_primitive_work(method, args, previous_state):
    advanced = transport()
    for droplet in advanced.droplets:
        droplet.verified = previous_state
    # Inspect the invalidation boundary before a primitive can fail or replace objects.
    invalidate = advanced.invalidate_droplet_verification
    class AtBoundary(Exception):
        pass
    def stop():
        invalidate()
        raise AtBoundary()
    advanced.invalidate_droplet_verification = stop
    with pytest.raises(AtBoundary):
        getattr(advanced, method)(*args)
    assert all(droplet.verified is None for droplet in advanced.droplets)
