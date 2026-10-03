import threading
import unittest
from types import SimpleNamespace

import numpy as np

from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime
from droplogic.utils.advanced_drop.common import DropletList, DropletPlan, create_droplet


class StateViewsAndDropletShapeTests(unittest.TestCase):
    def make_case(self, current_frame=1, origin=(2, 2), shape=None):
        shape = shape or {(row, col) for row in range(2) for col in range(2)}
        frame = np.zeros((8, 8), dtype=np.int32)
        for row, col in shape:
            frame[origin[0] + row, origin[1] + col] = 1
        plan = DropletPlan(
            frames=[frame], frame_count=1,
            droplet_trajectories={7: [origin]},
            active_droplets_per_frame=[[7]], events=[],
            planning_success=True, conflicts_resolved=[], targets_reached={},
        )
        parent = SimpleNamespace(plan=plan)
        droplets = DropletList(SimpleNamespace(), parent)
        droplets.append(create_droplet(7, origin, origin, shape=shape))
        executor = SimpleNamespace(
            execution_lock=threading.RLock(),
            status=lambda: {"is_executing": False, "current_frame": current_frame},
        )
        advanced_drop = SimpleNamespace(plan=plan, droplets=droplets, executor=executor)
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime.system = SimpleNamespace(advanced_drop=advanced_drop)
        runtime._lock = threading.RLock()
        return runtime, droplets, plan

    def test_duplicate_id_is_rejected_without_changing_plan(self):
        _, droplets, plan = self.make_case()
        with self.assertRaisesRegex(ValueError, "already exists"):
            droplets.create_droplet(7, (3, 3), (3, 3), width=1, height=1)
        self.assertEqual(len(droplets), 1)
        self.assertEqual(len(plan.frames), 1)

    def test_status_keeps_executed_planned_and_registered_separate(self):
        status = {
            "executor": {"current_frame": 2, "last_applied_frame": {
                "index": 1, "active_droplet_ids": [7]}},
            "plan": {"frame_count": 4, "active_droplet_ids": [7, 8]},
            "droplets": {"droplets": [
                {"id": 7, "registered_position": [2, 2]},
                {"id": 8, "registered_position": [5, 5]},
                {"id": 8, "registered_position": [6, 6]},
            ]},
        }
        views = DropLogicMCPRuntime._state_views_from_status(status)
        self.assertEqual(views["executed"]["frame_index"], 1)
        self.assertEqual(views["planned"]["frame_index"], 3)
        self.assertEqual(views["planned"]["pending_frame_count"], 2)
        self.assertEqual(views["registered"]["duplicate_ids"], [8])
        self.assertEqual(views["registered"]["details_ref"], "droplets.droplets")
        self.assertIsNone(DropLogicMCPRuntime._state_views_from_status({})["executed"]["frame_index"])

        runtime = object.__new__(DropLogicMCPRuntime)
        compact = runtime._compact_droplets_status({
            "active_source": "last_planned_frame", "planned_frame_index": 3,
            "droplets": [{"id": 7, "registered_position": [2, 2]}],
        })
        self.assertEqual(compact["planned_frame_index"], 3)
        self.assertEqual(compact["droplets"][0]["registered_position"], [2, 2])

    def test_shape_update_appends_frame_and_preserves_id(self):
        runtime, droplets, plan = self.make_case()
        result = runtime.update_droplet_shape(7, (2, 2), width=1, height=1)
        self.assertEqual(result["droplet"]["id"], 7)
        self.assertEqual(len(droplets), 1)
        self.assertEqual(len(plan.frames), 2)
        self.assertEqual(plan.active_droplets_per_frame[-1], [7])
        self.assertEqual(plan.droplet_trajectories[7][-1], (2, 2))
        self.assertEqual(int(plan.frames[-1].sum()), 1)
        self.assertEqual(droplets[0].electrode_count, 1)
        self.assertEqual(plan.events[-1][1], "shape_update")

    def test_shape_update_expands_reservoir_around_center(self):
        runtime, droplets, plan = self.make_case(
            origin=(1, 1), shape={(row, col) for row in range(5) for col in range(6)}
        )

        result = runtime.update_droplet_shape(7, (1, 1), width=6, height=6)

        self.assertEqual(len(plan.frames), 2)
        self.assertEqual(int(plan.frames[-1].sum()), 36)
        self.assertEqual(result["droplet"]["id"], 7)
        self.assertEqual(droplets[0].electrode_count, 36)
        self.assertIn((3, 3), plan.events[-1][2]["central_electrodes_retained"])

    def test_shape_update_rearranges_same_volume_through_centered_transition(self):
        runtime, droplets, plan = self.make_case(
            origin=(3, 0), shape={(0, col) for col in range(7)}
        )
        new_shape = [[0, col] for col in range(4)] + [[1, col] for col in range(3)]

        runtime.update_droplet_shape(7, (3, 0), shape=new_shape)

        self.assertEqual(len(plan.frames), 3)
        self.assertEqual(int(plan.frames[1].sum()), 10)
        self.assertEqual(int(plan.frames[2].sum()), 7)
        self.assertTrue(all(frame[3, 3] == 1 for frame in plan.frames))
        self.assertEqual(plan.events[-1][2]["frame_span"], (1, 2))
        self.assertEqual(len(plan.droplet_trajectories[7]), 3)

    def test_droplet_metadata_can_be_completed_after_creation_and_detail_can_be_filtered(self):
        runtime, droplets, _plan = self.make_case()
        runtime_result = runtime.update_droplet_metadata(
            7, name="Template", description="DNA template in TE."
        )
        self.assertTrue(runtime_result["ok"])
        self.assertEqual(droplets[0].name, "Template")
        self.assertEqual(droplets[0].description, "DNA template in TE.")

        detail = runtime.droplets_summary([7])
        self.assertEqual(detail["requested_droplet_ids"], [7])
        self.assertEqual(detail["droplets"][0]["description"], "DNA template in TE.")
        self.assertEqual(runtime.droplets_summary([999])["missing_droplet_ids"], [999])

    def test_droplet_metadata_rejects_multiword_names(self):
        runtime, _droplets, _plan = self.make_case()
        with self.assertRaisesRegex(DropLogicMCPError, "one short word"):
            runtime.update_droplet_metadata(7, name="Template DNA")

    def test_droplet_metadata_is_validated_at_creation_and_bulk_add(self):
        runtime, _droplets, _plan = self.make_case()
        with self.assertRaisesRegex(DropLogicMCPError, "one short word"):
            runtime.create_droplet(8, (5, 5), name="Template DNA")
        with self.assertRaisesRegex(DropLogicMCPError, "one sentence"):
            runtime.create_droplet(8, (5, 5), description="line one\nline two")
        with self.assertRaisesRegex(DropLogicMCPError, "one short word"):
            runtime.add_droplets([{"id": 8, "origin": [5, 5], "name": "Template DNA"}])

    def test_shape_update_rejects_pending_frames_and_invalid_expansion_without_mutation(self):
        runtime, droplets, plan = self.make_case(current_frame=0)
        before = plan.frames[-1].copy()
        with self.assertRaisesRegex(DropLogicMCPError, "pending plan frames"):
            runtime.update_droplet_shape(7, (2, 2), width=1, height=1)
        self.assertEqual(len(plan.frames), 1)
        np.testing.assert_array_equal(plan.frames[-1], before)

        runtime, droplets, plan = self.make_case()
        with self.assertRaisesRegex(DropLogicMCPError, "forbidden electrodes"):
            plan.frames[-1][2, 4] = -1
            runtime.update_droplet_shape(7, (2, 2), width=3, height=2)
        self.assertEqual(len(plan.frames), 1)
        self.assertEqual(len(droplets[0].shape), 4)
        self.assertEqual(plan.events, [])

        plan.frames[-1][2, 4] = 0
        plan.frames[-1][2, 2] = 0
        before = plan.frames[-1].copy()
        with self.assertRaisesRegex(DropLogicMCPError, "does not match"):
            runtime.update_droplet_shape(7, (2, 2), width=1, height=1)
        np.testing.assert_array_equal(plan.frames[-1], before)
        self.assertEqual(len(plan.frames), 1)

    def test_shape_update_rejects_loss_of_center_or_neighbor_clearance(self):
        runtime, droplets, plan = self.make_case()
        with self.assertRaisesRegex(DropLogicMCPError, "central electrodes"):
            runtime.update_droplet_shape(7, (2, 4), width=1, height=1)
        self.assertEqual(len(plan.frames), 1)

        neighbor = create_droplet(8, (2, 5), (2, 5), width=1, height=1)
        droplets.append(neighbor)
        plan.frames[-1][2, 5] = 1
        plan.active_droplets_per_frame[-1].append(8)
        with self.assertRaisesRegex(DropLogicMCPError, "conflicts with droplets"):
            runtime.update_droplet_shape(7, (2, 2), width=3, height=2)
        self.assertEqual(len(plan.frames), 1)
        self.assertEqual(len(droplets[0].shape), 4)


if __name__ == "__main__":
    unittest.main()
