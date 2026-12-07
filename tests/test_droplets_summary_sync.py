import threading
from types import SimpleNamespace

import numpy as np

from droplogic.utils.advanced_drop.common import DropletList, DropletPlan, create_droplet


def test_summary_exposes_planned_and_last_applied_state_separately():
    frames = [np.zeros((4, 4), dtype=int) for _ in range(3)]
    plan = DropletPlan(
        frames=frames, frame_count=3, droplet_trajectories={7: [(1, 1)] * 3, 8: [(2, 2)] * 3},
        active_droplets_per_frame=[[7, 8], [7, 8], [7, 8]], events=[],
        planning_success=True, conflicts_resolved=[], targets_reached={},
    )
    executor = SimpleNamespace(
        execution_lock=threading.RLock(), last_applied_frame_index=0,
        last_applied_frame_active_droplet_ids=[7],
    )
    parent = SimpleNamespace(plan=plan, executor=executor)
    droplets = DropletList(SimpleNamespace(), parent)
    droplets.append(create_droplet(7, (1, 1), (1, 1), width=1, height=1))
    droplets.append(create_droplet(8, (2, 2), (2, 2), width=1, height=1))

    summary = droplets.get_droplets_summary()

    assert summary["active_droplet_ids"] == [7, 8]
    assert summary["planned_active_droplet_ids"] == [7, 8]
    assert summary["executed_active_droplet_ids"] == [7]
    assert summary["planned_frame_index"] == 2
    assert summary["executed_frame_index"] == 0
    assert summary["pending_frame_count"] == 2
    by_id = {entry["id"]: entry for entry in summary["droplets"]}
    assert by_id[7]["active"] is True and by_id[7]["executed_active"] is True
    assert by_id[8]["active"] is True and by_id[8]["executed_active"] is False
