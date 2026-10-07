from types import SimpleNamespace
from unittest.mock import Mock

from droplogic.utils.advanced_drop import AdvancedDrop
from droplogic.utils.advanced_drop.common import DropletList, create_droplet
from droplogic.utils.advanced_drop.plan_executor import PlanExecutor


def _advanced_with_parent_child():
    advanced = AdvancedDrop.__new__(AdvancedDrop)
    advanced.droplets = DropletList(SimpleNamespace(logger=Mock()), advanced)
    advanced.droplets.extend([
        create_droplet(2, (20, 20), (20, 20)),
        create_droplet(7, (10, 10), (10, 10), parent=2, name="DNA", description="Template DNA"),
    ])
    advanced.plan = SimpleNamespace(
        frames=[object()],
        droplet_trajectories={7: [(10, 10)]},
        active_droplets_per_frame=[[7]],
    )
    advanced.executor = SimpleNamespace(last_applied_frame_index=0, last_applied_frame_plan=advanced.plan,
        last_applied_frame_active_droplet_ids=[7], last_applied_frame_droplets=list(advanced.droplets))
    advanced.validator = Mock(last_stage_movements=[])
    return advanced


def test_verify_persists_state_for_checked_droplet_and_parent_then_mutation_clears_it():
    advanced = _advanced_with_parent_child()
    advanced.validator.validate_positions.return_value = ({7: False}, {})

    result = advanced.verify_droplets(frame_idx=0, droplet_ids=[7])

    assert result == ({7: False}, {})
    assert advanced.droplets.get_droplet(7).verified is False
    assert advanced.droplets.get_droplet(2).verified is False
    record = next(item for item in advanced.droplets.get_droplets_summary()["droplets"] if item["id"] == 7)
    assert record["verified"] is False
    assert record["parent"] == 2
    assert record["parent_ids"] == [2]
    assert record["name"] == "DNA"

    advanced.droplets.update_droplet_target(7, (11, 11))
    assert advanced.droplets.get_droplet(7).verified is None
    assert advanced.droplets.get_droplet(2).verified is None


def test_executor_event_removal_preserves_droplet_list_and_invalidates_state():
    advanced = _advanced_with_parent_child()
    for droplet in advanced.droplets:
        droplet.verified = True
    executor = SimpleNamespace(
        advanced_drop=advanced,
        current_plan=SimpleNamespace(events=[(0, "remove_droplet", 7)]),
    )

    PlanExecutor._process_events(executor, 0)

    assert isinstance(advanced.droplets, DropletList)
    assert [droplet.id for droplet in advanced.droplets] == [2]
    assert advanced.droplets[0].verified is None


def test_summary_accepts_legacy_droplet_without_new_metadata_fields():
    advanced = AdvancedDrop.__new__(AdvancedDrop)
    advanced.plan = SimpleNamespace(frames=[], active_droplets_per_frame=[])
    advanced.droplets = DropletList(SimpleNamespace(logger=Mock()), advanced)
    advanced.droplets.append(SimpleNamespace(
        id=1,
        shape={(0, 0)},
        origin_corner=(1, 1),
        target_corner=(1, 1),
        priority=0,
        vital_space=1,
    ))

    record = advanced.droplets.get_droplets_summary()["droplets"][0]

    assert record["verified"] is None
    assert record["parent"] is None
    assert record["parent_ids"] == []
