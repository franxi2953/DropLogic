import copy
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from droplogic.mcp.runtime import DropLogicMCPRuntime
from droplogic.utils.advanced_drop import AdvancedDrop
from droplogic.utils.advanced_drop.common import DropletList
from droplogic.utils.advanced_drop.splitting import reservoir_extraction
from test_advanced_drop_merge_extraction import make_droplet, make_plan, MATRIX


def test_merge_preserves_and_reserves_historical_registry_ids():
    sources = [make_droplet(10, (20, 20)), make_droplet(11, (20, 30))]
    historical = make_droplet(12, (70, 70))
    historical.active = False
    system = SimpleNamespace(logger=Mock(), state={"electrode_matrix": {"matrix": MATRIX.copy()}})
    advanced = AdvancedDrop.__new__(AdvancedDrop)
    advanced.system = system
    advanced.plan = make_plan(sources, [10, 11])
    advanced.droplets = DropletList(system, advanced)
    advanced.droplets.extend(sources + [historical])
    advanced.extend_plan = lambda old, new, **kwargs: new

    assert advanced.merge([10, 11], (30, 30)) == 13
    assert advanced.droplets.get_droplet(12) is historical
    assert historical.active is False
    assert len({d.id for d in advanced.droplets}) == len(advanced.droplets)


def test_extracted_child_path_matches_every_electrode_frame():
    reservoir = make_droplet(2, (40, 60), {(r, c) for r in range(8) for c in range(8)})
    plan = make_plan([reservoir], [2])
    updated, extraction = reservoir_extraction(
        [reservoir], MATRIX, 2, steps=(0, -10),
        split_size={(0, 0), (1, 0)}, split_mode="1to2",
        existing_plan=plan, new_droplet_id=62,
    )
    child = next(d for d in updated if d.id == 62)
    path = extraction.droplet_trajectories[62]
    assert len(path) == len(extraction.frames)
    for index, (row, col) in enumerate(path):
        assert all(extraction.frames[index][row + dr, col + dc] == 1
                   for dr, dc in child.shape), index


def test_scene_uses_one_applied_snapshot_even_when_executor_advances():
    droplet = make_droplet(1, (10, 10))
    plan = make_plan([droplet], [1])
    plan.frames.append(np.zeros_like(MATRIX))
    plan.frames[1][10:12, 11:13] = 1
    plan.frame_count = 2
    plan.droplet_trajectories[1].append((10, 11))
    plan.active_droplets_per_frame.append([1])
    executor = SimpleNamespace(
        execution_lock=threading.RLock(), current_plan=plan,
        last_applied_frame_plan=plan, last_applied_frame_matrix=plan.frames[0],
        last_applied_frame_droplets=[copy.deepcopy(droplet)],
        status=Mock(return_value={"last_applied_frame": {"index": 0}, "current_frame": 1}),
    )
    with patch.object(DropLogicMCPRuntime, "_build_front_panel_service", return_value=None):
        runtime = DropLogicMCPRuntime()
    advanced = SimpleNamespace(plan=plan, droplets=[droplet], executor=executor)
    runtime.system = SimpleNamespace(advanced_drop=advanced, state={"electrode_matrix": {"matrix": plan.frames[0]}})
    original = runtime._execution_scene_frame_source

    def advance_executor(*args, **kwargs):
        executor.last_applied_frame_matrix = plan.frames[1]
        executor.last_applied_frame_droplets = []
        return original(*args, **kwargs)

    with patch.object(runtime, "_execution_scene_frame_source", side_effect=advance_executor):
        scene = runtime.execution_scene(include_droplet_cells=True)
    assert scene["frame"]["index"] == 0
    assert scene["frame"]["summary"]["rows"]["10"] == [[10, 11]]
    assert scene["droplets"][0]["position"] == [10, 10]
