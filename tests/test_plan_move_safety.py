from types import SimpleNamespace
import threading
import numpy as np
import pytest
from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime
from droplogic.utils.advanced_drop.common import DropletList, DropletPlan, create_droplet

def runtime_with_move(shape, trajectory):
    safe = DropletPlan([np.zeros((32, 32), dtype=np.uint8)], 1, {7: [trajectory[0]]}, [[7]], [], True, [], {7: True})
    parent = SimpleNamespace(plan=safe)
    droplets = DropletList(SimpleNamespace(), parent)
    droplets.append(create_droplet(7, trajectory[0], trajectory[-1], shape=shape))
    advanced = SimpleNamespace(plan=safe, droplets=droplets)
    planned = DropletPlan([np.zeros((32, 32), dtype=np.uint8) for _ in trajectory], len(trajectory), {7: trajectory}, [[7] for _ in trajectory], [], True, [], {7: True})
    def move(**_kwargs):
        advanced.plan = parent.plan = planned
        object.__setattr__(droplets[0], "origin_corner", droplets[0].target_corner)
        return planned
    advanced.move = move
    runtime = object.__new__(DropLogicMCPRuntime)
    runtime.system = SimpleNamespace(advanced_drop=advanced)
    runtime._lock = threading.RLock()
    return runtime, advanced, safe

def test_long_narrow_move_rejected_and_rolled_back():
    runtime, advanced, safe = runtime_with_move({(0, 0)}, [(0, c) for c in range(21)])
    with pytest.raises(DropLogicMCPError, match="one-electrode-wide"):
        runtime._execute_advanced_drop_call("move", {})
    assert advanced.plan.droplet_trajectories == safe.droplet_trajectories

def test_short_narrow_move_allowed():
    runtime, _advanced, _safe = runtime_with_move({(0, 0)}, [(0, c) for c in range(6)])
    assert runtime._execute_advanced_drop_call("move", {})["ok"] is True

def test_long_two_dimensional_move_allowed():
    runtime, _advanced, _safe = runtime_with_move({(0, 0), (0, 1), (1, 0), (1, 1)}, [(i // 2, i % 2) for i in range(21)])
    assert runtime._execute_advanced_drop_call("move", {})["ok"] is True

def test_force_long_move_returns_warning():
    runtime, _advanced, _safe = runtime_with_move({(0, 0)}, [(0, c) for c in range(21)])
    result = runtime._execute_advanced_drop_call("move", {"force_long_move": True})
    assert result["long_move_warning"]["overridden"] is True
