import copy
import inspect
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime
from droplogic.utils.advanced_drop import AdvancedDrop
from droplogic.utils.advanced_drop.common import (
    DropletPlan,
    DropletList,
    check_vital_space_conflict,
    create_droplet,
    get_droplet_positions,
)
from droplogic.utils.advanced_drop.merge import merge
from droplogic.utils.advanced_drop.splitting import (
    IsometricSplitGeometryError,
    isometric_split,
    reservoir_extraction,
)
from droplogic.utils.advanced_drop.mixing import mix
from droplogic.utils.advanced_drop.feedback import DropletPositionValidator
from droplogic.utils.advanced_drop.validation import (
    build_merge_product_shape,
    merge_failure_recommendation,
    validate_droplet_target_layout,
    validate_merge_target_layout,
)


MATRIX = np.zeros((128, 128), dtype=np.int32)
SHAPE_2X2 = {(0, 0), (0, 1), (1, 0), (1, 1)}


def make_droplet(droplet_id, origin, shape=SHAPE_2X2, vital_space=2):
    return create_droplet(
        droplet_id,
        origin,
        origin,
        shape=shape,
        vital_space=vital_space,
    )


def make_plan(droplets, active_ids):
    frame = np.zeros_like(MATRIX)
    for droplet in droplets:
        if droplet.id not in active_ids:
            continue
        for row, col in get_droplet_positions(droplet, droplet.origin_corner):
            if 0 <= row < frame.shape[0] and 0 <= col < frame.shape[1]:
                frame[row, col] = 1

    return DropletPlan(
        frames=[frame],
        frame_count=1,
        droplet_trajectories={d.id: [d.origin_corner] for d in droplets},
        active_droplets_per_frame=[list(active_ids)],
        events=[],
        planning_success=True,
        conflicts_resolved=[],
        targets_reached={},
        event_id_per_frame=[],
    )


class IsometricSplitRegressionTests(unittest.TestCase):
    def test_mix_split_recombine_falls_back_to_2d_loop_with_named_arguments(self):
        source = make_droplet(8, (40, 40), {(0, 0), (0, 1), (1, 0)})
        updated, plan = mix([source], MATRIX, 8, mode="split_recombine", cycles=1)
        self.assertEqual(updated[0].id, 8)
        self.assertGreater(plan.frame_count, 1)

    def test_mix_split_recombine_preserves_unrelated_active_droplets(self):
        droplets = [
            make_droplet(5, (20, 20)),
            make_droplet(6, (20, 90)),
            make_droplet(7, (60, 60)),
            make_droplet(8, (90, 90)),
        ]
        existing_plan = make_plan(droplets, active_ids=[5, 6, 7, 8])

        updated, plan = mix(
            droplets,
            existing_plan.frames[-1],
            7,
            mode="split_recombine",
            cycles=1,
            existing_plan=existing_plan,
            base_matrix=np.zeros_like(MATRIX),
        )

        self.assertEqual({droplet.id for droplet in updated}, {5, 6, 7, 8})
        self.assertEqual(set(plan.active_droplets_per_frame[-1]), {5, 6, 7, 8})
        for active_ids in plan.active_droplets_per_frame:
            self.assertTrue({5, 6, 8}.issubset(set(active_ids)))
        for droplet_id in (5, 6, 8):
            droplet = next(d for d in updated if d.id == droplet_id)
            footprint = get_droplet_positions(droplet, droplet.origin_corner)
            self.assertTrue(
                all(plan.frames[-1][row, col] == 1 for row, col in footprint)
            )

    def test_mix_rejects_inactive_target_without_mutating_plan(self):
        droplets = [make_droplet(5, (20, 20)), make_droplet(7, (60, 60))]
        existing_plan = make_plan(droplets, active_ids=[5])
        original_frame = existing_plan.frames[-1].copy()

        with self.assertRaisesRegex(ValueError, r"Cannot mix inactive droplet 7"):
            mix(
                droplets,
                existing_plan.frames[-1],
                7,
                existing_plan=existing_plan,
            )

        np.testing.assert_array_equal(existing_plan.frames[-1], original_frame)
        self.assertEqual(existing_plan.active_droplets_per_frame[-1], [5])

    def test_activation_frame_rejects_inactive_metadata_ids_without_appending(self):
        droplets = [make_droplet(5, (20, 20)), make_droplet(6, (20, 90))]
        plan = make_plan(droplets, active_ids=[5])
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime.system = SimpleNamespace(
            advanced_drop=SimpleNamespace(plan=plan),
        )

        with self.assertRaises(DropLogicMCPError) as raised:
            runtime.plan_activation_frame(
                event_data={"droplet_ids": [5, 6], "note": "restore controls"}
            )

        error = raised.exception
        self.assertEqual(
            error.payload["reason"],
            "activation_frame_cannot_reactivate_inactive_droplets",
        )
        self.assertEqual(error.payload["inactive_requested_droplet_ids"], [6])
        self.assertFalse(error.payload["frame_appended"])
        self.assertIn("metadata only", str(error))
        self.assertEqual(len(plan.frames), 1)

    def test_activation_frame_allows_active_ids_as_metadata_only(self):
        droplets = [make_droplet(5, (20, 20))]
        plan = make_plan(droplets, active_ids=[5])
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime.system = SimpleNamespace(
            advanced_drop=SimpleNamespace(plan=plan),
        )
        captured = {}

        def fake_plan(primitive, arguments, background):
            captured.update(
                primitive=primitive,
                arguments=arguments,
                background=background,
            )
            return {"ok": True}

        runtime._plan_advanced_drop_primitive = fake_plan

        result = runtime.plan_activation_frame(
            event_type="hold",
            event_data={"droplet_ids": ["5"], "note": "metadata"},
        )

        self.assertEqual(result, {"ok": True})
        self.assertEqual(captured["primitive"], "push_frame")
        self.assertEqual(captured["arguments"]["event_type"], "hold")
        self.assertEqual(captured["arguments"]["event_data"]["droplet_ids"], ["5"])

    def test_activation_frame_uses_registered_droplets_before_first_frame(self):
        droplets = [make_droplet(5, (20, 20))]
        empty_plan = DropletPlan(
            frames=[],
            frame_count=0,
            droplet_trajectories={},
            active_droplets_per_frame=[],
            events=[],
            planning_success=True,
            conflicts_resolved=[],
            targets_reached={},
            event_id_per_frame=[],
        )
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime.system = SimpleNamespace(
            advanced_drop=SimpleNamespace(plan=empty_plan, droplets=droplets),
        )
        runtime._plan_advanced_drop_primitive = lambda *args, **kwargs: {"ok": True}

        self.assertEqual(
            runtime.plan_activation_frame(event_data={"droplet_ids": [5]}),
            {"ok": True},
        )

    def test_mcp_reservoir_extraction_forwards_centered_placement_contract(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        calls = []

        def fake_plan(primitive, arguments, **kwargs):
            calls.append((primitive, arguments, kwargs))
            return {"ok": True}

        runtime._plan_advanced_drop_primitive = fake_plan

        runtime.plan_reservoir_extraction(
            reservoir_droplet_id=1,
            steps=[0, 8],
            split_size=[2, 2],
        )
        runtime.plan_reservoir_extraction(
            reservoir_droplet_id=1,
            split_mode="1to2",
            steps=[0, 8],
            split_size=[[0, 0], [0, 1], [1, 0]],
            split_anchor="exact",
            split_offset=[1, 2],
        )

        self.assertEqual(calls[0][0], "reservoir_extraction")
        self.assertEqual(calls[0][1]["split_mode"], "1to2")
        self.assertEqual(calls[0][1]["halo_size"], 2)
        self.assertEqual(calls[0][1]["split_anchor"], "edge_center")
        self.assertEqual(calls[0][1]["split_offset"], [0, 0])
        self.assertEqual(calls[1][1]["split_anchor"], "exact")
        self.assertEqual(calls[1][1]["split_offset"], [1, 2])

        normalized = runtime._normalize_advanced_drop_arguments(
            "reservoir_extraction",
            calls[1][1],
        )
        self.assertEqual(normalized["steps"], (0, 8))
        self.assertEqual(normalized["split_size"], {(0, 0), (0, 1), (1, 0)})
        self.assertEqual(normalized["split_anchor"], "exact")
        self.assertEqual(normalized["split_offset"], (1, 2))

        with self.assertRaisesRegex(DropLogicMCPError, "compact footprint"):
            runtime.plan_reservoir_extraction(
                reservoir_droplet_id=1, steps=[0, 12], split_size=[1, 7],
            )
        self.assertEqual(len(calls), 2)

    def test_rejects_non_rectangular_source_before_mutation(self):
        source = make_droplet(8, (40, 40), build_merge_product_shape(8))
        droplets = [source]
        original_shape = set(source.shape)
        original_ids = [droplet.id for droplet in droplets]

        with self.assertRaisesRegex(
            ValueError,
            r"rejected before plan mutation.*droplet 8.*full_rectangle=false",
        ):
            isometric_split(droplets, MATRIX, 8, [(0, 4)], new_droplet_id=9)

        self.assertEqual(source.shape, original_shape)
        self.assertEqual([droplet.id for droplet in droplets], original_ids)

    def test_non_rectangular_error_exposes_geometry_and_force_retry(self):
        source = make_droplet(8, (40, 40), build_merge_product_shape(8))

        with self.assertRaises(IsometricSplitGeometryError) as raised:
            isometric_split([source], MATRIX, 8, [(0, 4)], new_droplet_id=9)

        error = raised.exception
        self.assertEqual(
            error.diagnostics["reason"],
            "isometric_split_geometry_incompatible",
        )
        self.assertEqual(error.diagnostics["source_electrode_count"], 8)
        self.assertEqual(
            error.diagnostics["source_shape"],
            [list(item) for item in sorted(build_merge_product_shape(8))],
        )
        self.assertEqual(error.diagnostics["required_width_multiple"], 2)
        self.assertIn(
            {"height": 2, "width": 4, "electrode_count": 8,
             "required_height_multiple": 1, "required_width_multiple": 2},
            error.diagnostics["compatible_same_electrode_rectangles"],
        )
        self.assertIn("force_isometric_shape=true", str(error))
        self.assertIn("Do not delete/recreate", str(error))

        runtime = object.__new__(DropLogicMCPRuntime)
        payload = runtime._advanced_drop_failure_payload(
            "isometric_split",
            {"droplet_id": 8, "steps": [[0, 4]]},
            error,
        )
        self.assertEqual(payload["retry"]["tool"], "plan_isometric_split")
        self.assertTrue(payload["retry"]["allowed"])
        self.assertTrue(payload["retry"]["arguments"]["force_isometric_shape"])
        self.assertEqual(payload["diagnostics"], error.diagnostics)
        self.assertIn("shape=[[0, 0]", payload["error"]["cause"])

    def test_force_isometric_shape_reshapes_then_splits_without_volume_change(self):
        source_shape = build_merge_product_shape(8)
        source = make_droplet(8, (40, 40), source_shape)

        updated, plan = isometric_split(
            [source],
            MATRIX,
            8,
            [(0, 4)],
            new_droplet_id=9,
            force_isometric_shape=True,
        )

        reshape_events = [event for event in plan.events if event[1] == "reshape_isometric"]
        self.assertEqual(len(reshape_events), 1)
        reshape_data = reshape_events[0][2]
        self.assertEqual(reshape_data["electrode_count"], 8)
        self.assertEqual(len(reshape_data["old_shape"]), 8)
        self.assertEqual(len(reshape_data["new_shape"]), 8)
        self.assertEqual(
            set(map(tuple, reshape_data["new_shape"])),
            {(row, col) for row in range(2) for col in range(4)},
        )
        children = [droplet for droplet in updated if droplet.id in {9, 10}]
        self.assertEqual({droplet.id for droplet in children}, {9, 10})
        self.assertEqual({len(droplet.shape) for droplet in children}, {4})
        self.assertGreater(plan.frame_count, 2)
        self.assertEqual(plan.active_droplets_per_frame[1], [8])

    def test_force_isometric_shape_fails_when_volume_has_no_compatible_rectangle(self):
        source = make_droplet(8, (40, 40), build_merge_product_shape(6))
        original_shape = set(source.shape)

        with self.assertRaises(IsometricSplitGeometryError) as raised:
            isometric_split(
                [source],
                MATRIX,
                8,
                [(0, 2), (0, 2)],
                force_isometric_shape=True,
            )

        self.assertEqual(
            raised.exception.diagnostics["compatible_same_electrode_rectangles"],
            [],
        )
        self.assertIn("cannot add or remove liquid", str(raised.exception))
        self.assertEqual(source.shape, original_shape)

    def test_force_isometric_shape_reports_collision_blockers_without_mutation(self):
        source = make_droplet(8, (40, 40), build_merge_product_shape(8), vital_space=2)
        blocker = make_droplet(20, (40, 48), vital_space=20)
        original_shape = set(source.shape)
        original_origin = source.origin_corner

        with self.assertRaises(IsometricSplitGeometryError) as raised:
            isometric_split(
                [source, blocker],
                MATRIX,
                8,
                [(0, 2)],
                force_isometric_shape=True,
            )

        error = raised.exception
        self.assertTrue(error.diagnostics["compatible_same_electrode_rectangles"])
        self.assertTrue(error.diagnostics["reshape_blockers"])
        self.assertTrue(
            any(
                20 in item.get("blocking_droplet_ids", [])
                for item in error.diagnostics["reshape_blockers"]
            )
        )
        self.assertIn("move the listed blockers", str(error))
        self.assertEqual(source.shape, original_shape)
        self.assertEqual(source.origin_corner, original_origin)

    def test_force_isometric_shape_ignores_historical_inactive_droplets(self):
        source = make_droplet(8, (40, 40), build_merge_product_shape(8), vital_space=2)
        historical = make_droplet(20, (40, 48), vital_space=20)

        updated, plan = isometric_split(
            [source, historical],
            MATRIX,
            8,
            [(0, 2)],
            new_droplet_id=21,
            force_isometric_shape=True,
            active_droplet_ids={8},
        )

        self.assertEqual({droplet.id for droplet in updated}, {8, 20, 21, 22})
        self.assertTrue(any(event[1] == "reshape_isometric" for event in plan.events))

    def test_valid_rectangular_source_creates_two_children(self):
        rectangle = {(row, col) for row in range(2) for col in range(4)}
        source = make_droplet(8, (40, 40), rectangle)

        updated, plan = isometric_split(
            [source],
            MATRIX,
            8,
            [(0, 4)],
            new_droplet_id=9,
        )

        self.assertEqual([droplet.id for droplet in updated if droplet.id != 8], [9, 10])
        self.assertGreater(plan.frame_count, 1)

    def test_rejects_child_trajectory_outside_matrix_without_mutation(self):
        rectangle = {(row, col) for row in range(2) for col in range(4)}
        source = make_droplet(8, (40, 1), rectangle)
        droplets = [source]
        original_shape = set(source.shape)
        original_origin = source.origin_corner

        with self.assertRaises(IsometricSplitGeometryError) as raised:
            isometric_split(
                droplets,
                MATRIX,
                8,
                [(0, 4)],
                new_droplet_id=9,
            )

        self.assertEqual(
            raised.exception.diagnostics["reason"],
            "isometric_split_path_out_of_bounds",
        )
        self.assertIn("No droplet or plan state was changed", str(raised.exception))
        self.assertEqual([droplet.id for droplet in droplets], [8])
        self.assertEqual(source.shape, original_shape)
        self.assertEqual(source.origin_corner, original_origin)

        runtime = object.__new__(DropLogicMCPRuntime)
        payload = runtime._advanced_drop_failure_payload(
            "isometric_split",
            {"droplet_id": 8, "steps": [[0, 4]]},
            raised.exception,
        )
        self.assertTrue(payload["retry"]["allowed"])
        self.assertEqual(
            payload["retry"]["arguments"],
            {"droplet_id": 8, "steps": [[0, 4]]},
        )
        self.assertIn("Move the source farther", payload["retry"]["instruction"])

    def test_forced_reshape_rejects_out_of_bounds_children_before_mutation(self):
        source_shape = build_merge_product_shape(8)
        source = make_droplet(8, (40, 1), source_shape)
        droplets = [source]
        original_shape = set(source.shape)
        original_origin = source.origin_corner

        with self.assertRaises(IsometricSplitGeometryError) as raised:
            isometric_split(
                droplets,
                MATRIX,
                8,
                [(0, 4)],
                new_droplet_id=9,
                force_isometric_shape=True,
            )

        self.assertEqual(
            raised.exception.diagnostics["reason"],
            "isometric_split_path_out_of_bounds",
        )
        self.assertEqual([droplet.id for droplet in droplets], [8])
        self.assertEqual(source.shape, original_shape)
        self.assertEqual(source.origin_corner, original_origin)

    def test_mcp_validation_rejects_empty_isometric_result(self):
        validation = DropLogicMCPRuntime._validate_planning_primitive_result(
            object(),
            "isometric_split",
            [],
            {"planning_success": True, "targets_reached": {"8": True}},
        )

        self.assertFalse(validation["ok"])
        self.assertEqual(validation["reason"], "isometric_split_created_no_children")
        self.assertIn("rolled back", validation["message"])


class MergeRegressionTests(unittest.TestCase):
    def make_run_droplets(self):
        reservoir_shape = {(row, col) for row in range(6) for col in range(6)}
        return [
            make_droplet(100, (43, 129), reservoir_shape, 1),
            make_droplet(102, (60, 50)),
            make_droplet(103, (51, 34)),
            make_droplet(104, (43, 38)),
            make_droplet(201, (43, 30), {(0, 0), (0, 1)}),
            make_droplet(202, (43, 31), {(0, 0), (0, 1)}),
        ]

    def test_merge_routes_joiner_missing_from_active_frame(self):
        droplets = self.make_run_droplets()
        plan = make_plan(droplets, active_ids=[100, 102, 104, 201, 202])

        updated, new_plan = merge(
            droplets,
            MATRIX,
            [102, 103],
            (55, 40),
            existing_plan=plan,
        )

        self.assertEqual(new_plan.targets_reached, {102: True, 103: True})
        self.assertIn(203, {droplet.id for droplet in updated})
        merged = next(droplet for droplet in updated if droplet.id == 203)
        self.assertEqual(merged.vital_space, 2)
        self.assertEqual(new_plan.droplet_trajectories[102][-1], (55, 40))
        self.assertEqual(new_plan.droplet_trajectories[103][-1], (55, 40))
        self.assertEqual(new_plan.droplet_trajectories[203][-1], (55, 40))
        self.assertEqual(
            len(new_plan.droplet_trajectories[103]),
            new_plan.frame_count,
        )
        self.assertNotIn(102, new_plan.active_droplets_per_frame[-1])
        self.assertNotIn(103, new_plan.active_droplets_per_frame[-1])
        self.assertIn(203, new_plan.active_droplets_per_frame[-1])

    def test_merge_succeeds_when_target_is_current_joiner_position(self):
        droplets = self.make_run_droplets()
        plan = make_plan(droplets, active_ids=[100, 102, 104, 201, 202])

        updated, new_plan = merge(
            droplets,
            MATRIX,
            [102, 103],
            (60, 50),
            existing_plan=plan,
        )

        self.assertEqual(new_plan.targets_reached, {102: True, 103: True})
        self.assertIn(203, {droplet.id for droplet in updated})
        for trajectory in new_plan.droplet_trajectories.values():
            self.assertEqual(len(trajectory), new_plan.frame_count)

    def test_merge_rejects_only_existing_target_as_input(self):
        droplets = [make_droplet(1, (10, 10), {(0, 0)}, vital_space=1)]

        with self.assertRaisesRegex(ValueError, "droplet_ids cannot be empty"):
            merge(droplets, MATRIX, [1], 1)

    def test_existing_merge_target_is_not_recorded_as_its_own_parent(self):
        source = make_droplet(17, (20, 20), {(0, 0)}, vital_space=0)
        target = make_droplet(5, (30, 30), {(0, 0)}, vital_space=0)
        system = SimpleNamespace(
            logger=SimpleNamespace(debug=lambda *args, **kwargs: None,
                                   warning=lambda *args, **kwargs: None),
            state={"electrode_matrix": {"matrix": MATRIX.copy()}},
        )
        advanced = AdvancedDrop.__new__(AdvancedDrop)
        advanced.system = system
        advanced.plan = make_plan([source, target], active_ids=[17, 5])
        advanced.droplets = DropletList(system, advanced)
        advanced.droplets.extend([source, target])
        advanced.extend_plan = lambda _existing, new, **_kwargs: new
        new_plan = make_plan([source, target], active_ids=[5])
        with patch("droplogic.utils.advanced_drop.merge",
                   return_value=([source, target], new_plan)):
            merged_id = advanced.merge([17], 5)
        self.assertEqual(merged_id, 5)
        self.assertEqual(advanced.droplets.get_droplet(5).parent_ids, [17])

    def test_merge_marks_sources_historical_and_keeps_object_paths(self):
        droplets = [
            make_droplet(1, (10, 10), {(0, 0)}, vital_space=1),
            make_droplet(2, (10, 20), {(0, 0)}, vital_space=1),
        ]

        updated, new_plan = merge(droplets, MATRIX, [1, 2], (20, 20))

        merged = next(droplet for droplet in updated if droplet.id == 3)
        self.assertFalse(next(droplet for droplet in updated if droplet.id == 1).active)
        self.assertFalse(next(droplet for droplet in updated if droplet.id == 2).active)
        self.assertTrue(merged.active)
        self.assertEqual(new_plan.active_droplets_per_frame[-1], [3])
        self.assertEqual(set(new_plan.droplet_shapes), {1, 2, 3})
        self.assertGreater(len(set(new_plan.droplet_trajectories[1])), 1)
        self.assertGreater(len(set(new_plan.droplet_trajectories[2])), 1)
        self.assertEqual(new_plan.droplet_trajectories[3][-1], merged.origin_corner)

    def test_merge_into_existing_marks_only_joiners_historical(self):
        droplets = [
            make_droplet(1, (10, 10), {(0, 0)}, vital_space=1),
            make_droplet(2, (10, 20), {(0, 0)}, vital_space=1),
            make_droplet(3, (20, 20), {(0, 0)}, vital_space=1),
        ]

        updated, new_plan = merge(droplets, MATRIX, [1, 2], 3)

        self.assertFalse(next(droplet for droplet in updated if droplet.id == 1).active)
        self.assertFalse(next(droplet for droplet in updated if droplet.id == 2).active)
        self.assertTrue(next(droplet for droplet in updated if droplet.id == 3).active)
        merged = next(droplet for droplet in updated if droplet.id == 3)
        self.assertEqual(merged.parent_ids, [1, 2])
        self.assertNotIn(3, merged.parent_ids)
        self.assertEqual(new_plan.active_droplets_per_frame[-1], [3])
        self.assertIn(1, new_plan.droplet_shapes)
        self.assertIn(2, new_plan.droplet_shapes)
        self.assertIn(3, new_plan.droplet_shapes)


    def test_core_merge_validation_suggests_staging_blocker(self):
        droplets = [
            make_droplet(3, (46, 12)),
            make_droplet(4, (42, 18)),
            make_droplet(5, (40, 24)),
            make_droplet(6, (40, 9), {(0, 0), (0, 1)}),
            make_droplet(7, (40, 16), {(0, 0), (0, 1)}),
        ]

        validation = validate_merge_target_layout(
            droplets,
            [3, 4],
            (48, 18),
            active_droplet_ids=[3, 4, 5, 6, 7],
            matrix_shape=[128, 128],
        )

        self.assertFalse(validation["ok"])
        self.assertEqual(validation["reason"], "stage_blockers_before_merge")
        self.assertIn("7", validation["blocker_parking_suggestions"])

    def test_core_merge_validation_does_not_suggest_alternate_for_open_hub(self):
        droplets = [
            make_droplet(1, (10, 10)),
            make_droplet(2, (20, 20)),
        ]

        validation = validate_merge_target_layout(
            droplets,
            [1, 2],
            (50, 50),
            active_droplet_ids=[1, 2],
            matrix_shape=[128, 128],
        )

        self.assertTrue(validation["ok"])
        self.assertNotIn("suggested_target", validation)

    def test_core_merge_validation_inherits_largest_input_vital_space(self):
        droplets = [
            make_droplet(1, (0, 0), {(0, 0)}, vital_space=2),
            make_droplet(9, (14, 10), {(0, 0)}, vital_space=1),
        ]

        validation = validate_merge_target_layout(
            droplets,
            [1],
            (10, 10),
            active_droplet_ids=[1, 9],
            matrix_shape=[128, 128],
        )

        self.assertTrue(validation["ok"])
        self.assertEqual(validation["merged_vital_space"], 2)

    def test_core_merge_validation_uses_maximum_with_existing_target(self):
        unit_shape = {(0, 0)}
        droplets = [
            make_droplet(1, (0, 0), unit_shape, vital_space=1),
            make_droplet(8, (10, 12), unit_shape, vital_space=0),
            make_droplet(9, (10, 10), unit_shape, vital_space=0),
        ]

        validation = validate_merge_target_layout(
            droplets,
            [1],
            9,
            active_droplet_ids=[1, 8, 9],
            matrix_shape=[128, 128],
        )

        self.assertTrue(validation["ok"])
        self.assertEqual(validation["merged_vital_space"], 1)
        issue_types = {issue["type"] for issue in validation["blocking_issues"]}
        self.assertNotIn("merge_target_vital_space_conflict", issue_types)

    def test_core_merge_validation_uses_forced_row_major_footprint(self):
        droplets = [
            make_droplet(1, (0, 0), {(0, 0), (0, 1)}),
            make_droplet(2, (5, 5), {(0, 0), (0, 1), (1, 0)}),
            make_droplet(9, (10, 10), {(0, 0)}),
        ]

        self.assertEqual(
            build_merge_product_shape(5, forced_width=3, forced_height=3),
            {(0, 0), (0, 1), (0, 2), (1, 0), (1, 1)},
        )

        validation = validate_merge_target_layout(
            droplets,
            [1, 2],
            (10, 10),
            active_droplet_ids=[1, 2, 9],
            matrix_shape=[128, 128],
            forced_width=3,
            forced_height=3,
        )

        overlap_issues = [
            issue
            for issue in validation["blocking_issues"]
            if issue["type"] == "merge_target_footprint_overlap"
        ]
        self.assertFalse(validation["ok"])
        self.assertEqual(overlap_issues[0]["cells"], [[10, 10]])

    def test_core_merge_validation_parks_blocker_outside_product_space(self):
        unit_shape = {(0, 0)}
        droplets = [
            make_droplet(1, (10, 9), unit_shape, vital_space=1),
            make_droplet(2, (20, 20), unit_shape, vital_space=1),
            make_droplet(9, (10, 10), unit_shape, vital_space=1),
        ]

        validation = validate_merge_target_layout(
            droplets,
            [1, 2],
            (10, 10),
            active_droplet_ids=[1, 2, 9],
            matrix_shape=[30, 30],
        )

        self.assertFalse(validation["ok"])
        parking_target = validation["blocker_parking_suggestions"]["9"]["target"]
        self.assertIsNotNone(parking_target)

        relocated = [
            make_droplet(1, (10, 9), unit_shape, vital_space=1),
            make_droplet(2, (20, 20), unit_shape, vital_space=1),
            make_droplet(9, parking_target, unit_shape, vital_space=1),
        ]
        retry_validation = validate_merge_target_layout(
            relocated,
            [1, 2],
            (10, 10),
            active_droplet_ids=[1, 2, 9],
            matrix_shape=[30, 30],
        )

        self.assertTrue(retry_validation["ok"])

    def test_core_merge_validation_checks_existing_target_start_reservation(self):
        unit_shape = {(0, 0)}
        droplets = [
            make_droplet(1, (10, 9), unit_shape, vital_space=1),
            make_droplet(2, (10, 10), unit_shape, vital_space=1),
        ]

        validation = validate_merge_target_layout(
            droplets,
            [1],
            2,
            active_droplet_ids=[1, 2],
            matrix_shape=[30, 30],
        )

        issue_types = {issue["type"] for issue in validation["blocking_issues"]}
        start_blockers = {
            issue["blocking_droplet_id"]
            for issue in validation["blocking_issues"]
            if issue["type"] == "merge_joiner_starts_in_blocker_vital_space"
        }
        self.assertFalse(validation["ok"])
        self.assertIn("merge_joiner_starts_in_blocker_vital_space", issue_types)
        self.assertIn(2, start_blockers)
        self.assertNotIn("merge_target_footprint_overlap", issue_types)

    def test_merge_failure_recommendation_mentions_alternate_when_hub_blocked(self):
        unit_shape = {(0, 0)}
        droplets = [
            make_droplet(1, (10, 9), unit_shape, vital_space=1),
            make_droplet(2, (20, 20), unit_shape, vital_space=1),
            make_droplet(9, (10, 10), unit_shape, vital_space=1),
        ]

        validation = validate_merge_target_layout(
            droplets,
            [1, 2],
            (10, 10),
            active_droplet_ids=[1, 2, 9],
            matrix_shape=[30, 30],
        )
        recommendation = merge_failure_recommendation(validation)

        self.assertFalse(validation["ok"])
        self.assertIn("blocker_parking_suggestions", validation)
        self.assertIn("suggested_target", validation)
        self.assertIn("blocker_parking_suggestions", recommendation)
        self.assertIn("suggested_target.target", recommendation)

    def test_core_merge_validation_parks_blocker_outside_suggested_hub_space(self):
        unit_shape = {(0, 0)}
        droplets = [
            make_droplet(1, (9, 11), unit_shape, vital_space=1),
            make_droplet(2, (20, 20), unit_shape, vital_space=1),
            make_droplet(9, (10, 10), unit_shape, vital_space=1),
        ]

        validation = validate_merge_target_layout(
            droplets,
            [1, 2],
            (10, 10),
            active_droplet_ids=[1, 2, 9],
            matrix_shape=[30, 30],
        )

        self.assertFalse(validation["ok"])
        parking_target = validation["blocker_parking_suggestions"]["9"]["target"]
        suggested_target = validation["suggested_target"]["target"]
        virtual_product = create_droplet(
            -1,
            suggested_target,
            suggested_target,
            shape=build_merge_product_shape(2),
            vital_space=validation["merged_vital_space"],
        )
        parked_blocker = make_droplet(9, parking_target, unit_shape, vital_space=1)

        self.assertFalse(
            get_droplet_positions(parked_blocker, parking_target)
            & get_droplet_positions(virtual_product, suggested_target)
        )
        self.assertFalse(
            check_vital_space_conflict(
                parked_blocker,
                parking_target,
                virtual_product,
                suggested_target,
            )
        )

    def test_existing_target_alternate_hub_includes_target_in_retry_arguments(self):
        unit_shape = {(0, 0)}
        droplets = [
            make_droplet(1, (3, 3), unit_shape, vital_space=1),
            make_droplet(2, (20, 20), unit_shape, vital_space=1),
            make_droplet(8, (10, 11), unit_shape, vital_space=1),
            make_droplet(9, (10, 10), unit_shape, vital_space=1),
        ]

        validation = validate_merge_target_layout(
            droplets,
            [1, 2],
            9,
            active_droplet_ids=[1, 2, 8, 9],
            matrix_shape=[30, 30],
        )
        recommendation = merge_failure_recommendation(validation)

        self.assertFalse(validation["ok"])
        suggested = validation["suggested_target"]
        self.assertEqual(suggested["target_droplet_id"], 9)
        self.assertEqual(suggested["retry_arguments"]["droplet_ids"], [1, 2, 9])
        self.assertEqual(suggested["retry_arguments"]["target"], suggested["target"])
        self.assertIn("suggested_target.retry_arguments", recommendation)
        self.assertNotIn("suggested_target.target", recommendation)

    def test_core_merge_validation_normalizes_existing_target_input(self):
        unit_shape = {(0, 0)}
        droplets = [
            make_droplet(1, (3, 3), unit_shape, vital_space=1),
            make_droplet(9, (10, 10), unit_shape, vital_space=1),
        ]

        with_duplicate = validate_merge_target_layout(
            droplets,
            [1, 9],
            9,
            active_droplet_ids=[1, 9],
            matrix_shape=[128, 128],
        )
        normalized = validate_merge_target_layout(
            droplets,
            [1],
            9,
            active_droplet_ids=[1, 9],
            matrix_shape=[128, 128],
        )

        self.assertEqual(with_duplicate["droplet_ids"], [1])
        self.assertEqual(with_duplicate["merged_shape_size"], normalized["merged_shape_size"])
        self.assertEqual(with_duplicate["blocking_issues"], normalized["blocking_issues"])


class OneToTwoExtractionRegressionTests(unittest.TestCase):
    def make_case(self, blocker=None, vital_space=1):
        reservoir_shape = {(row, col) for row in range(4) for col in range(4)}
        reservoir = make_droplet(100, (40, 40), reservoir_shape, vital_space=vital_space)
        droplets = [reservoir] if blocker is None else [reservoir, blocker]
        return reservoir, droplets, make_plan(droplets, active_ids=[droplet.id for droplet in droplets])

    def test_rejects_final_position_collision_before_mutating_reservoir(self):
        blocker = make_droplet(200, (40, 33), {(0, 0)}, vital_space=0)
        reservoir, droplets, plan = self.make_case(blocker, vital_space=0)
        original_shape = set(reservoir.shape)
        original_origin = reservoir.origin_corner

        with self.assertRaisesRegex(ValueError, "direct overlap with droplet 200"):
            reservoir_extraction(
                droplets, MATRIX, 100, "1to2", steps=(0, -7),
                split_size={(0, 0)}, existing_plan=plan,
                split_anchor="exact", split_offset=(0, 0),
            )

        self.assertEqual(reservoir.shape, original_shape)
        self.assertEqual(reservoir.origin_corner, original_origin)
        self.assertEqual([droplet.id for droplet in droplets], [100, 200])

    def test_rejects_intermediate_path_collision(self):
        blocker = make_droplet(200, (40, 35), {(0, 0)}, vital_space=0)
        _, droplets, plan = self.make_case(blocker, vital_space=0)

        with self.assertRaisesRegex(ValueError, r"step 5 position \(40, 35\)"):
            reservoir_extraction(
                droplets, MATRIX, 100, "1to2", steps=(0, -9),
                split_size={(0, 0)}, existing_plan=plan,
                split_anchor="exact", split_offset=(0, 0),
            )

    def test_rejects_vital_space_conflict_without_direct_overlap(self):
        blocker = make_droplet(200, (40, 32), {(0, 0)}, vital_space=1)
        _, droplets, plan = self.make_case(blocker)

        with self.assertRaisesRegex(ValueError, "vital-space conflict with droplet 200"):
            reservoir_extraction(
                droplets, MATRIX, 100, "1to2", steps=(0, -7),
                split_size={(0, 0)}, existing_plan=plan,
                split_anchor="exact", split_offset=(0, 0),
            )

    def test_default_product_is_extracted_from_the_center_of_the_exit_edge(self):
        reservoir_shape = {(row, col) for row in range(5) for col in range(5)}
        reservoir = make_droplet(100, (40, 40), reservoir_shape, vital_space=0)
        droplets = [reservoir]
        plan = make_plan(droplets, active_ids=[100])

        updated, _ = reservoir_extraction(droplets, MATRIX, 100, "1to2", steps=(0, -6), existing_plan=plan)

        extracted = next(droplet for droplet in updated if droplet.id != 100)
        self.assertEqual(extracted.shape, {(0, 0)})
        self.assertEqual(extracted.origin_corner, (42, 34))

    def test_halo_two_requires_a_clear_exit_distance_and_suggests_steps(self):
        reservoir_shape = {(row, col) for row in range(5) for col in range(5)}
        reservoir = make_droplet(100, (40, 40), reservoir_shape, vital_space=1)
        droplets = [reservoir]
        plan = make_plan(droplets, active_ids=[100])

        with self.assertRaisesRegex(ValueError, r"only 2 clear electrodes.*steps=\[0, -6\]"):
            reservoir_extraction(
                droplets, MATRIX, 100, "1to2", steps=(0, -4),
                split_size=(2, 2), halo_size=2, existing_plan=plan,
            )
        self.assertEqual(len(droplets), 1)
        self.assertEqual(reservoir.shape, reservoir_shape)
        self.assertEqual(len(plan.frames), 1)

        updated, _ = reservoir_extraction(
            droplets, MATRIX, 100, "1to2", steps=(0, -6),
            split_size=(2, 2), halo_size=2, existing_plan=plan,
        )
        self.assertEqual(len(updated), 2)

    def test_tuple_product_is_centered_on_each_extraction_edge(self):
        cases = [
            ((0, 8), (42, 52)),
            ((0, -8), (42, 32)),
            ((8, 0), (52, 42)),
            ((-8, 0), (32, 42)),
        ]
        for steps, expected_origin in cases:
            with self.subTest(steps=steps):
                reservoir_shape = {
                    (row, col) for row in range(6) for col in range(6)
                }
                reservoir = make_droplet(
                    100,
                    (40, 40),
                    reservoir_shape,
                    vital_space=0,
                )
                droplets = [reservoir]
                plan = make_plan(droplets, active_ids=[100])

                updated, _ = reservoir_extraction(
                    droplets,
                    MATRIX,
                    100,
                    "1to2",
                    steps=steps,
                    split_size=(2, 2),
                    existing_plan=plan,
                )

                extracted = next(
                    droplet for droplet in updated if droplet.id != 100
                )
                self.assertEqual(extracted.origin_corner, expected_origin)
                self.assertEqual(extracted.shape, SHAPE_2X2)

    def test_explicit_topology_is_centered_by_default(self):
        reservoir_shape = {
            (row, col) for row in range(4) for col in range(7)
        }
        reservoir = make_droplet(
            100,
            (24, 8),
            reservoir_shape,
            vital_space=0,
        )
        droplets = [reservoir]
        plan = make_plan(droplets, active_ids=[100])

        updated, extraction_plan = reservoir_extraction(
            droplets,
            MATRIX,
            100,
            "1to2",
            steps=(0, 16),
            split_size={(0, 0), (0, 1), (0, 2)},
            existing_plan=plan,
        )

        extracted = next(droplet for droplet in updated if droplet.id != 100)
        self.assertEqual(extracted.origin_corner, (25, 28))
        self.assertEqual(
            extraction_plan.droplet_trajectories[extracted.id][0],
            (25, 12),
        )

    def test_center_offset_is_relative_to_default_edge_center(self):
        reservoir_shape = {
            (row, col) for row in range(6) for col in range(6)
        }
        reservoir = make_droplet(100, (40, 40), reservoir_shape, vital_space=0)
        droplets = [reservoir]
        plan = make_plan(droplets, active_ids=[100])

        updated, _ = reservoir_extraction(
            droplets,
            MATRIX,
            100,
            "1to2",
            steps=(0, 8),
            split_size=(1, 2),
            split_offset=(1, 0),
            existing_plan=plan,
        )

        extracted = next(droplet for droplet in updated if droplet.id != 100)
        self.assertEqual(extracted.origin_corner, (43, 52))

    def test_exact_anchor_requires_explicit_opt_in(self):
        reservoir_shape = {
            (row, col) for row in range(4) for col in range(7)
        }
        reservoir = make_droplet(100, (24, 8), reservoir_shape, vital_space=0)
        droplets = [reservoir]
        plan = make_plan(droplets, active_ids=[100])

        updated, extraction_plan = reservoir_extraction(
            droplets,
            MATRIX,
            100,
            "1to2",
            steps=(0, 16),
            split_size={(0, 0), (0, 1), (0, 2)},
            split_anchor="exact",
            split_offset=(0, 0),
            existing_plan=plan,
        )

        extracted = next(droplet for droplet in updated if droplet.id != 100)
        self.assertEqual(extracted.origin_corner, (24, 24))
        self.assertEqual(
            extraction_plan.droplet_trajectories[extracted.id][0],
            (24, 8),
        )

    def test_tuple_product_fails_when_no_contiguous_edge_placement_exists(self):
        reservoir = make_droplet(
            100,
            (40, 40),
            {(0, 0), (0, 2), (2, 0), (2, 2)},
            vital_space=0,
        )
        droplets = [reservoir]
        plan = make_plan(droplets, active_ids=[100])

        with self.assertRaisesRegex(
            ValueError,
            r"cannot place requested product shape",
        ):
            reservoir_extraction(
                droplets,
                MATRIX,
                100,
                "1to2",
                steps=(0, 8),
                split_size=(2, 2),
                existing_plan=plan,
            )

    def test_normalizes_and_relaxes_a_small_remaining_reservoir(self):
        reservoir = make_droplet(100, (50, 50), {(0, 0), (0, 1)}, vital_space=1)
        droplets = [reservoir]
        plan = make_plan(droplets, active_ids=[100])

        updated, _ = reservoir_extraction(droplets, MATRIX, 100, "1to2", steps=(0, -5), existing_plan=plan)

        remaining = next(droplet for droplet in updated if droplet.id == 100)
        extracted = next(droplet for droplet in updated if droplet.id != 100)
        self.assertEqual(remaining.origin_corner, (50, 51))
        self.assertEqual(remaining.shape, {(0, 0)})
        self.assertEqual(extracted.origin_corner, (50, 45))


class LinearExtractionRegressionTests(unittest.TestCase):
    def make_reservoir_case(self):
        reservoir_shape = {(row, col) for row in range(6) for col in range(8)}
        reservoir = make_droplet(100, (43, 30), reservoir_shape, 1)
        droplets = [reservoir]
        return droplets, make_plan(droplets, active_ids=[100])

    def test_linear_extraction_rejects_droplets_outside_reservoir_sweep_strip(self):
        droplets, plan = self.make_reservoir_case()

        with self.assertRaisesRegex(ValueError, "outside the reservoir sweep strip"):
            reservoir_extraction(
                droplets,
                MATRIX,
                100,
                "linear",
                existing_plan=plan,
                linear_direction=(0, 1),
                linear_drop_shape=(2, 2),
                linear_drops_number=4,
                linear_offset=8,
                linear_space_per_col=4,
                linear_space_per_row=4,
                linear_vital_space=2,
            )

    def test_linear_extraction_rejects_reservoir_sweep_collision_before_mutation(self):
        reservoir = make_droplet(
            100,
            (40, 40),
            {(row, col) for row in range(4) for col in range(4)},
            vital_space=0,
        )
        blocker = make_droplet(200, (40, 46), {(0, 0)}, vital_space=0)
        droplets = [reservoir, blocker]
        plan = make_plan(droplets, active_ids=[100, 200])
        original_shape = set(reservoir.shape)
        original_origin = reservoir.origin_corner

        with self.assertRaisesRegex(ValueError, r"reservoir sweep at step .*collide.*droplet 200"):
            reservoir_extraction(
                droplets,
                MATRIX,
                100,
                "linear",
                existing_plan=plan,
                linear_direction=(0, 1),
                linear_drop_shape=(1, 1),
                linear_drops_number=2,
                linear_space_per_col=2,
                linear_space_per_row=2,
                linear_vital_space=0,
            )

        self.assertEqual([droplet.id for droplet in droplets], [100, 200])
        self.assertEqual(reservoir.shape, original_shape)
        self.assertEqual(reservoir.origin_corner, original_origin)

    def test_linear_extraction_rejects_reservoir_vital_space_conflict(self):
        reservoir = make_droplet(
            100,
            (40, 40),
            {(row, col) for row in range(4) for col in range(4)},
            vital_space=0,
        )
        # At sweep step 3 the reservoir reaches column 46. The blocker at
        # column 47 is outside the body but inside its one-electrode vital space.
        blocker = make_droplet(200, (40, 47), {(0, 0)}, vital_space=1)
        droplets = [reservoir, blocker]
        plan = make_plan(droplets, active_ids=[100, 200])

        with self.assertRaisesRegex(ValueError, r"reservoir sweep at step .*vital spaces"):
            reservoir_extraction(
                droplets,
                MATRIX,
                100,
                "linear",
                existing_plan=plan,
                linear_direction=(0, 1),
                linear_drop_shape=(1, 1),
                linear_drops_number=2,
                linear_space_per_col=2,
                linear_space_per_row=2,
                linear_vital_space=0,
            )

    def test_linear_extraction_rejects_non_cardinal_direction(self):
        droplets, plan = self.make_reservoir_case()

        with self.assertRaisesRegex(ValueError, r"cardinal unit step"):
            reservoir_extraction(
                droplets,
                MATRIX,
                100,
                "linear",
                existing_plan=plan,
                linear_direction=(1, 1),
                linear_drop_shape=(1, 1),
                linear_drops_number=2,
                linear_space_per_col=2,
                linear_space_per_row=2,
                linear_vital_space=0,
            )

    def test_linear_extraction_rejects_reservoir_sweep_outside_matrix_before_mutation(self):
        reservoir = make_droplet(
            100,
            (120, 120),
            {(row, col) for row in range(4) for col in range(4)},
            vital_space=0,
        )
        droplets = [reservoir]
        plan = make_plan(droplets, active_ids=[100])
        original_shape = set(reservoir.shape)
        original_origin = reservoir.origin_corner

        with self.assertRaisesRegex(ValueError, r"reservoir sweep.*matrix bounds"):
            reservoir_extraction(
                droplets,
                MATRIX,
                100,
                "linear",
                existing_plan=plan,
                linear_direction=(0, 1),
                linear_drop_shape=(1, 1),
                linear_drops_number=5,
                linear_space_per_col=2,
                linear_space_per_row=2,
                linear_vital_space=0,
            )

        self.assertEqual([droplet.id for droplet in droplets], [100])
        self.assertEqual(reservoir.shape, original_shape)
        self.assertEqual(reservoir.origin_corner, original_origin)

    def test_linear_extraction_allows_droplets_reached_later_by_sweep(self):
        reservoir_shape = {(row, col) for row in range(10) for col in range(12)}
        reservoir = make_droplet(100, (69, 6), reservoir_shape, 1)
        droplets = [reservoir]
        plan = make_plan(droplets, active_ids=[100])
        initial_reservoir_positions = {
            (69 + row, 6 + col)
            for row, col in reservoir_shape
        }

        updated, new_plan = reservoir_extraction(
            droplets,
            MATRIX,
            100,
            "linear",
            existing_plan=plan,
            linear_direction=(0, 1),
            linear_drop_shape=(2, 2),
            linear_drops_number=5,
            linear_offset=2,
            linear_space_per_col=4,
            linear_space_per_row=4,
            linear_vital_space=2,
        )

        late_droplet = next(droplet for droplet in updated if droplet.origin_corner == (69, 18))
        late_positions = get_droplet_positions(late_droplet, late_droplet.origin_corner)

        self.assertFalse(late_positions.issubset(initial_reservoir_positions))
        self.assertIn(late_droplet.id, new_plan.active_droplets_per_frame[-1])
        self.assertTrue(
            any(late_droplet.id in active_ids for active_ids in new_plan.active_droplets_per_frame),
        )

    def test_linear_extraction_activates_every_created_droplet(self):
        droplets, plan = self.make_reservoir_case()

        updated, new_plan = reservoir_extraction(
            droplets,
            MATRIX,
            100,
            "linear",
            existing_plan=plan,
            linear_direction=(0, 1),
            linear_drop_shape=(2, 2),
            linear_drops_number=4,
            linear_offset=0,
            linear_space_per_col=4,
            linear_space_per_row=4,
            linear_vital_space=2,
        )

        self.assertEqual({droplet.id for droplet in updated}, {100, 101, 102, 103, 104})
        self.assertTrue({100, 101, 102, 103, 104}.issubset(new_plan.active_droplets_per_frame[-1]))

    def test_linear_extraction_accepts_an_explicit_2x2_shape(self):
        droplets, plan = self.make_reservoir_case()
        shape = {(0, 0), (0, 1), (1, 0), (1, 1)}

        updated, _ = reservoir_extraction(
            droplets,
            MATRIX,
            100,
            "linear",
            existing_plan=plan,
            linear_direction=(0, 1),
            linear_drop_shape=shape,
            linear_drops_number=4,
            linear_offset=0,
            linear_space_per_col=4,
            linear_space_per_row=4,
            linear_vital_space=2,
        )

        extracted = [droplet for droplet in updated if droplet.id != 100]
        self.assertEqual(len(extracted), 4)
        self.assertTrue(all(droplet.shape == shape for droplet in extracted))

    def test_linear_extraction_post_separation_moves_reservoir_extra_steps(self):
        droplets_without_extra, plan_without_extra = self.make_reservoir_case()
        updated_without_extra, plan_without_extra = reservoir_extraction(
            droplets_without_extra,
            MATRIX,
            100,
            "linear",
            existing_plan=plan_without_extra,
            linear_direction=(0, 1),
            linear_drop_shape=(2, 2),
            linear_drops_number=4,
            linear_offset=0,
            linear_space_per_col=4,
            linear_space_per_row=4,
            linear_vital_space=2,
            linear_post_separation_steps=0,
        )

        droplets_with_extra, plan_with_extra = self.make_reservoir_case()
        updated_with_extra, plan_with_extra = reservoir_extraction(
            droplets_with_extra,
            MATRIX,
            100,
            "linear",
            existing_plan=plan_with_extra,
            linear_direction=(0, 1),
            linear_drop_shape=(2, 2),
            linear_drops_number=4,
            linear_offset=0,
            linear_space_per_col=4,
            linear_space_per_row=4,
            linear_vital_space=2,
            linear_post_separation_steps=3,
        )

        reservoir_without_extra = next(d for d in updated_without_extra if d.id == 100)
        reservoir_with_extra = next(d for d in updated_with_extra if d.id == 100)

        self.assertEqual(plan_with_extra.frame_count, plan_without_extra.frame_count + 3)
        self.assertEqual(
            reservoir_with_extra.origin_corner,
            (reservoir_without_extra.origin_corner[0], reservoir_without_extra.origin_corner[1] + 3),
        )


class RuntimeRollbackRegressionTests(unittest.TestCase):
    class FakeDroplets(list):
        def update_droplet_target(self, droplet_id, target):
            for droplet in self:
                if droplet.id == droplet_id:
                    droplet.target_corner = tuple(target)
                    return True
            return False

        def get_droplets_summary(self):
            active_ids = set()
            plan = getattr(self.parent, "plan", None)
            if plan is not None and plan.active_droplets_per_frame:
                active_ids = set(plan.active_droplets_per_frame[-1])
            return {
                "total_droplets": len(self),
                "active_droplet_ids": sorted(active_ids),
                "droplets": [
                    {
                        "id": droplet.id,
                        "active": droplet.id in active_ids,
                        "current_position": droplet.origin_corner,
                        "target_position": droplet.target_corner,
                        "at_target": droplet.origin_corner == droplet.target_corner,
                        "shape_size": len(droplet.shape),
                        "vital_space": droplet.vital_space,
                    }
                    for droplet in self
                ],
                "has_plan": plan is not None,
            }

    class FakeAdvancedDrop:
        def __init__(self, droplets):
            self.plan = make_plan(droplets, active_ids=[droplet.id for droplet in droplets])
            self.droplets = RuntimeRollbackRegressionTests.FakeDroplets(droplets)
            self.droplets.parent = self

    def make_runtime_with_droplets(self, droplets):
        runtime = DropLogicMCPRuntime()
        advanced_drop = self.FakeAdvancedDrop(droplets)
        runtime.system = SimpleNamespace(
            advanced_drop=advanced_drop,
            state={"electrode_matrix": {"rows": 128, "columns": 128}},
        )
        return runtime, advanced_drop

    def test_primitive_exception_restores_plan_and_droplets(self):
        class FakeDroplets(list):
            def get_droplets_summary(self):
                return {"droplets": [{"id": d.id} for d in self], "total_droplets": len(self)}

        class FakeAdvancedDrop:
            def __init__(self):
                self.plan = {"marker": "original"}
                self.droplets = FakeDroplets([SimpleNamespace(id=1, value="original")])

            def reservoir_extraction(self):
                self.plan = {"marker": "mutated"}
                self.droplets.append(SimpleNamespace(id=2, value="partial"))
                raise RuntimeError("boom")

        runtime = DropLogicMCPRuntime()
        advanced_drop = FakeAdvancedDrop()
        runtime.system = SimpleNamespace(advanced_drop=advanced_drop)

        original_plan = copy.deepcopy(advanced_drop.plan)
        original_droplets = copy.deepcopy(list(advanced_drop.droplets))

        with self.assertRaises(RuntimeError):
            runtime._execute_advanced_drop_call("reservoir_extraction", {})

        self.assertEqual(advanced_drop.plan, original_plan)
        self.assertEqual(
            [(d.id, d.value) for d in advanced_drop.droplets],
            [(d.id, d.value) for d in original_droplets],
        )

    def test_trim_plan_tail_runtime_delegates_to_advanced_drop(self):
        class FakeAdvancedDrop:
            def __init__(self):
                self.plan = make_plan([make_droplet(1, (10, 10))], active_ids=[1])
                self.called_with = None

            def trim_plan_tail(self, keep_frames):
                self.called_with = keep_frames
                return {
                    "ok": True,
                    "trimmed": False,
                    "keep_frames": len(self.plan.frames),
                    "removed_frames": 0,
                    "protected_frames": 1,
                    "plan": self.plan,
                    "executor_status": {
                        "is_executing": False,
                        "current_frame": 0,
                        "total_frames": len(self.plan.frames),
                    },
                }

        runtime = DropLogicMCPRuntime()
        advanced_drop = FakeAdvancedDrop()
        runtime.system = SimpleNamespace(advanced_drop=advanced_drop)

        result = runtime.trim_plan_tail(1)

        self.assertEqual(advanced_drop.called_with, 1)
        self.assertTrue(result["ok"])
        self.assertFalse(result["trimmed"])
        self.assertEqual(result["plan"]["frame_count"], 1)

    def test_clear_droplet_state_resets_plan_droplets_and_executor_cursor(self):
        class FakeExecutionState:
            def __init__(self, current_frame=0, total_frames=0):
                self.is_executing = False
                self.current_frame = current_frame
                self.total_frames = total_frames
                self.frames_executed = current_frame
                self.execution_time = 0.0
                self.last_update = 123.0

        class FakeExecutor:
            def __init__(self, plan):
                self.execution_lock = threading.RLock()
                self.state = FakeExecutionState(current_frame=9, total_frames=9)
                self.current_plan = plan
                self.breakpoints = {8}
                self.breakpoint_reached = threading.Event()
                self.breakpoint_reached.set()
                self.stop_event = threading.Event()
                self.stop_event.set()
                self.frame_history = [{"index": 8}]
                self.last_frame_index = 8
                self.last_frame_started_at = 1.0
                self.last_frame_finished_at = 2.0
                self.last_frame_duration_seconds = 1.0
                self.last_frame_error = {"message": "old"}
                self.last_matrix_queue_wait = {"ok": False}
                self.last_applied_frame_index = 8
                self.last_applied_frame_matrix = np.ones((2, 2), dtype=int)
                self.last_applied_frame_plan = plan
                self.last_applied_frame_plan_id = id(plan)
                self.last_applied_frame_plan_frame_count = len(plan.frames)
                self.last_applied_frame_active_droplet_ids = [1]
                self.last_applied_frame_droplets = [make_droplet(1, (10, 10))]
                self.last_applied_frame_at = 3.0

            def stop(self):
                self.state.is_executing = False

            def clear_breakpoints(self):
                self.breakpoints.clear()

            def _clear_last_applied_frame(self):
                self.last_applied_frame_index = None
                self.last_applied_frame_matrix = None
                self.last_applied_frame_plan = None
                self.last_applied_frame_plan_id = None
                self.last_applied_frame_plan_frame_count = None
                self.last_applied_frame_active_droplet_ids = []
                self.last_applied_frame_droplets = []
                self.last_applied_frame_at = None

            def status(self):
                return {
                    "is_executing": self.state.is_executing,
                    "current_frame": self.state.current_frame,
                    "total_frames": self.state.total_frames,
                    "frames_executed": self.state.frames_executed,
                    "breakpoints": sorted(self.breakpoints),
                    "breakpoint_reached": self.breakpoint_reached.is_set(),
                    "last_applied_frame": {
                        "index": self.last_applied_frame_index,
                        "plan_frame_count": self.last_applied_frame_plan_frame_count,
                        "active_droplet_ids": list(self.last_applied_frame_active_droplet_ids),
                    },
                }

        class FakeDroplets(list):
            def get_droplets_summary(self):
                return {
                    "total_droplets": len(self),
                    "active_droplet_ids": [],
                    "droplets": [{"id": droplet.id} for droplet in self],
                    "has_plan": True,
                }

        class FakeAdvancedDrop:
            def __init__(self):
                self.plan = make_plan([make_droplet(1, (10, 10))], active_ids=[1])
                self.droplets = FakeDroplets([make_droplet(1, (10, 10))])
                self.executor = FakeExecutor(self.plan)

            def clear(self):
                self.droplets = FakeDroplets()
                self.plan = DropletPlan(
                    frames=[],
                    frame_count=0,
                    droplet_trajectories={},
                    active_droplets_per_frame=[],
                    events=[],
                    planning_success=True,
                    conflicts_resolved=[],
                    targets_reached={},
                    event_id_per_frame=[],
                )

        runtime = DropLogicMCPRuntime()
        advanced_drop = FakeAdvancedDrop()
        runtime.system = SimpleNamespace(advanced_drop=advanced_drop)

        result = runtime.clear_droplet_state()

        self.assertTrue(result["ok"])
        self.assertEqual(result["droplets"]["total_droplets"], 0)
        self.assertEqual(result["plan"]["frame_count"], 0)
        self.assertEqual(result["executor_status_after"]["current_frame"], 0)
        self.assertEqual(result["executor_status_after"]["total_frames"], 0)
        self.assertEqual(result["executor_status_after"]["breakpoints"], [])
        self.assertFalse(result["executor_status_after"]["breakpoint_reached"])
        self.assertIs(advanced_drop.executor.current_plan, advanced_drop.plan)
        self.assertEqual(advanced_drop.executor.frame_history, [])
        self.assertIsNone(advanced_drop.executor.last_frame_error)
        self.assertIsNone(advanced_drop.executor.last_applied_frame_index)

    def test_clear_droplet_state_keeps_stop_event_set_for_live_executor_thread(self):
        class FakeExecutionState:
            def __init__(self, current_frame=0, total_frames=0):
                self.is_executing = True
                self.current_frame = current_frame
                self.total_frames = total_frames
                self.frames_executed = current_frame
                self.execution_time = 0.0
                self.last_update = 123.0

        class FakeThread:
            def is_alive(self):
                return True

        class FakeExecutor:
            def __init__(self, plan):
                self.execution_lock = threading.RLock()
                self.state = FakeExecutionState(current_frame=2, total_frames=3)
                self.current_plan = plan
                self.executor_thread = FakeThread()
                self.breakpoints = set()
                self.breakpoint_reached = threading.Event()
                self.stop_event = threading.Event()
                self.frame_history = [{"index": 1}]
                self.last_frame_index = 1
                self.last_frame_started_at = 1.0
                self.last_frame_finished_at = 2.0
                self.last_frame_duration_seconds = 1.0
                self.last_frame_error = None
                self.last_matrix_queue_wait = None
                self.stop_called = False

            def stop(self):
                self.stop_called = True
                self.stop_event.set()
                self.state.is_executing = False

            def clear_breakpoints(self):
                self.breakpoints.clear()

            def status(self):
                return {
                    "is_executing": self.state.is_executing,
                    "current_frame": self.state.current_frame,
                    "total_frames": self.state.total_frames,
                    "frames_executed": self.state.frames_executed,
                    "breakpoints": sorted(self.breakpoints),
                    "breakpoint_reached": self.breakpoint_reached.is_set(),
                }

        class FakeDroplets(list):
            def get_droplets_summary(self):
                return {"total_droplets": len(self), "droplets": [], "has_plan": True}

        class FakeAdvancedDrop:
            def __init__(self):
                self.plan = make_plan([make_droplet(1, (10, 10))], active_ids=[1])
                self.droplets = FakeDroplets([make_droplet(1, (10, 10))])
                self.executor = FakeExecutor(self.plan)

            def clear(self):
                self.droplets = FakeDroplets()
                self.plan = DropletPlan(
                    frames=[],
                    frame_count=0,
                    droplet_trajectories={},
                    active_droplets_per_frame=[],
                    events=[],
                    planning_success=True,
                    conflicts_resolved=[],
                    targets_reached={},
                    event_id_per_frame=[],
                )

        runtime = DropLogicMCPRuntime()
        advanced_drop = FakeAdvancedDrop()
        runtime.system = SimpleNamespace(advanced_drop=advanced_drop)

        result = runtime.clear_droplet_state()

        self.assertTrue(result["ok"])
        self.assertTrue(advanced_drop.executor.stop_called)
        self.assertTrue(advanced_drop.executor.stop_event.is_set())

    def test_update_droplet_targets_rejects_new_final_vital_conflict(self):
        droplet_1 = make_droplet(1, (10, 10))
        droplet_2 = make_droplet(2, (20, 20))
        runtime, _ = self.make_runtime_with_droplets([droplet_1, droplet_2])

        result = runtime.update_droplet_targets(
            [{"id": 1, "target": [17, 20]}],
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["updated_count"], 0)
        self.assertFalse(result["target_validation"]["ok"])
        self.assertEqual(droplet_1.target_corner, (10, 10))
        self.assertEqual(
            result["target_validation"]["blocking_issues"][0]["type"],
            "vital_space_conflict",
        )

    def test_core_target_validation_blocks_moved_preexisting_vital_pair(self):
        unit_shape = {(0, 0)}
        droplet_1 = make_droplet(1, (10, 10), unit_shape, vital_space=2)
        droplet_2 = make_droplet(2, (10, 12), unit_shape, vital_space=2)

        validation = validate_droplet_target_layout(
            [droplet_1, droplet_2],
            {1: (10, 14)},
            matrix_shape=[128, 128],
        )

        self.assertFalse(validation["ok"])
        self.assertEqual(
            validation["blocking_issues"][0]["type"],
            "vital_space_conflict",
        )
        self.assertEqual(validation["warning_count"], 0)

    def test_core_target_validation_warns_for_unchanged_preexisting_vital_pair(self):
        unit_shape = {(0, 0)}
        droplet_1 = make_droplet(1, (10, 10), unit_shape, vital_space=2)
        droplet_2 = make_droplet(2, (10, 12), unit_shape, vital_space=2)

        validation = validate_droplet_target_layout(
            [droplet_1, droplet_2],
            {1: (10, 10)},
            matrix_shape=[128, 128],
        )

        self.assertTrue(validation["ok"])
        self.assertEqual(
            validation["warnings"][0]["warning"],
            "preexisting_vital_space_conflict",
        )

    def test_update_droplet_targets_accepts_valid_final_layout(self):
        droplet_1 = make_droplet(1, (10, 10))
        droplet_2 = make_droplet(2, (20, 20))
        runtime, _ = self.make_runtime_with_droplets([droplet_1, droplet_2])

        result = runtime.update_droplet_targets(
            [{"id": 1, "target": [10, 30]}],
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["updated_count"], 1)
        self.assertTrue(result["target_validation"]["ok"])
        self.assertEqual(droplet_1.target_corner, (10, 30))

    def test_core_target_validation_suggests_nearest_available_target(self):
        droplet_1 = make_droplet(1, (10, 10))
        droplet_2 = make_droplet(2, (20, 20))

        validation = validate_droplet_target_layout(
            [droplet_1, droplet_2],
            {1: (20, 20)},
            matrix_shape=[128, 128],
        )

        self.assertFalse(validation["ok"])
        suggestion = validation["suggested_targets"].get("1")
        self.assertIsNotNone(suggestion)
        self.assertIsNotNone(suggestion["target"])
        self.assertNotEqual(suggestion["target"], (20, 20))

    def test_advanced_drop_exposes_target_validation_api(self):
        class Logger:
            def warning(self, *_args, **_kwargs):
                pass

            def info(self, *_args, **_kwargs):
                pass

            def debug(self, *_args, **_kwargs):
                pass

            def error(self, *_args, **_kwargs):
                pass

        system = SimpleNamespace(
            state={"electrode_matrix": {"matrix": MATRIX.copy()}},
            logger=Logger(),
        )
        advanced_drop = AdvancedDrop(system)
        droplet_1 = advanced_drop.droplets.create_droplet(
            1,
            (10, 10),
            (10, 10),
            shape=SHAPE_2X2,
            vital_space=2,
        )
        advanced_drop.droplets.create_droplet(
            2,
            (20, 20),
            (20, 20),
            shape=SHAPE_2X2,
            vital_space=2,
        )

        validation = advanced_drop.validate_droplet_target_layout({1: (20, 20)})

        self.assertFalse(validation["ok"])
        self.assertIn("1", validation["suggested_targets"])
        self.assertEqual(droplet_1.target_corner, (10, 10))

    def test_background_plan_move_rejects_oversized_real_hardware_batch(self):
        droplets = [make_droplet(i, (10 + i, 10)) for i in range(1, 12)]
        for droplet in droplets:
            droplet.target_corner = (droplet.origin_corner[0], 80)
        runtime, advanced_drop = self.make_runtime_with_droplets(droplets)
        runtime.system_name = "boxmini"
        advanced_drop.move_called = False

        def move(**_kwargs):
            advanced_drop.move_called = True

        advanced_drop.move = move

        with self.assertRaisesRegex(RuntimeError, "too many moving droplets"):
            runtime.plan_move(background=True)

        self.assertFalse(advanced_drop.move_called)

    def test_sync_plan_move_rejects_oversized_real_hardware_batch(self):
        droplets = [make_droplet(i, (10 + i, 10)) for i in range(1, 12)]
        for droplet in droplets:
            droplet.target_corner = (droplet.origin_corner[0], 80)
        runtime, advanced_drop = self.make_runtime_with_droplets(droplets)
        runtime.system_name = "boxmini"
        advanced_drop.move_called = False

        def move(**_kwargs):
            advanced_drop.move_called = True

        advanced_drop.move = move

        with self.assertRaisesRegex(RuntimeError, "too many moving droplets"):
            runtime.plan_move(background=False, allow_long_sync=True)

        self.assertFalse(advanced_drop.move_called)

    def test_hardware_batch_guard_counts_only_active_moving_droplets(self):
        droplets = [make_droplet(i, (10 + i, 10)) for i in range(1, 12)]
        for droplet in droplets:
            droplet.target_corner = (droplet.origin_corner[0], 80)
        runtime, advanced_drop = self.make_runtime_with_droplets(droplets)
        runtime.system_name = "boxmini"
        advanced_drop.plan = make_plan(droplets, active_ids=[1, 2, 3, 4, 5])

        self.assertEqual(runtime._advanced_drop_active_move_count(), 5)
        runtime._guard_hardware_plan_move_batch(background=True)

    def test_hardware_batch_guard_falls_back_when_active_frame_empty(self):
        droplets = [make_droplet(i, (10 + i, 10)) for i in range(1, 12)]
        for droplet in droplets:
            droplet.target_corner = (droplet.origin_corner[0], 80)
        runtime, advanced_drop = self.make_runtime_with_droplets(droplets)
        runtime.system_name = "boxmini"
        advanced_drop.plan = make_plan(droplets, active_ids=[])
        advanced_drop.plan.active_droplets_per_frame = [[]]

        self.assertEqual(runtime._advanced_drop_active_move_count(), 11)
        with self.assertRaisesRegex(RuntimeError, "too many moving droplets"):
            runtime._guard_hardware_plan_move_batch(background=True)

    def test_update_droplet_targets_rejects_target_in_current_reserved_space(self):
        droplet_1 = make_droplet(1, (10, 10))
        droplet_2 = make_droplet(2, (20, 20))
        runtime, _ = self.make_runtime_with_droplets([droplet_1, droplet_2])

        result = runtime.update_droplet_targets(
            [
                {"id": 1, "target": [20, 20]},
                {"id": 2, "target": [30, 30]},
            ],
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["updated_count"], 0)
        self.assertEqual(droplet_1.target_corner, (10, 10))
        self.assertEqual(droplet_2.target_corner, (20, 20))
        issue_types = {
            issue["type"]
            for issue in result["target_validation"]["blocking_issues"]
        }
        self.assertIn("target_uses_current_reserved_space", issue_types)

    def test_update_droplet_targets_suggests_nearest_available_target(self):
        droplet_1 = make_droplet(1, (10, 10))
        droplet_2 = make_droplet(2, (20, 20))
        runtime, _ = self.make_runtime_with_droplets([droplet_1, droplet_2])

        result = runtime.update_droplet_targets(
            [{"id": 1, "target": [20, 20]}],
        )

        self.assertFalse(result["ok"])
        suggestion = result["target_validation"]["suggested_targets"].get("1")
        self.assertIsNotNone(suggestion)
        self.assertIsNotNone(suggestion["target"])
        self.assertNotEqual(suggestion["target"], [20, 20])

        retry = runtime.update_droplet_targets(
            [{"id": 1, "target": suggestion["target"]}],
        )

        self.assertTrue(retry["ok"])
        self.assertEqual(droplet_1.target_corner, tuple(suggestion["target"]))

    def test_update_droplet_targets_suggestion_respects_batch_targets(self):
        droplet_1 = make_droplet(1, (10, 10))
        droplet_2 = make_droplet(2, (40, 40))
        runtime, advanced_drop = self.make_runtime_with_droplets([droplet_1, droplet_2])

        result = runtime.update_droplet_targets(
            [
                {"id": 1, "target": [30, 30]},
                {"id": 2, "target": [30, 30]},
            ],
        )

        self.assertFalse(result["ok"])
        suggestions = result["target_validation"]["suggested_targets"]
        self.assertTrue(suggestions)

        adjusted_targets = {
            1: tuple(suggestions.get("1", {}).get("target") or (30, 30)),
            2: tuple(suggestions.get("2", {}).get("target") or (30, 30)),
        }
        validation = runtime._validate_droplet_target_layout(
            advanced_drop,
            adjusted_targets,
        )

        self.assertTrue(validation["ok"])

    def test_update_droplet_targets_warns_about_pending_targets_not_in_request(self):
        droplet_1 = make_droplet(1, (10, 10))
        droplet_2 = make_droplet(2, (20, 20))
        droplet_2.target_corner = (30, 30)
        runtime, _ = self.make_runtime_with_droplets([droplet_1, droplet_2])

        result = runtime.update_droplet_targets(
            [{"id": 1, "target": [10, 30]}],
        )

        self.assertTrue(result["ok"])
        self.assertEqual(
            result["target_validation"]["pending_target_ids_not_in_request"],
            [2],
        )
        warning_types = {
            warning["type"]
            for warning in result["target_validation"]["warnings"]
        }
        self.assertIn("pending_targets_not_in_request", warning_types)

    def test_failed_plan_merge_returns_blocker_parking_diagnostics(self):
        droplets = [
            make_droplet(3, (46, 12)),
            make_droplet(4, (42, 18)),
            make_droplet(5, (40, 24)),
            make_droplet(6, (40, 9), shape={(0, 0), (0, 1)}),
            make_droplet(7, (40, 16), shape={(0, 0), (0, 1)}),
        ]
        runtime, advanced_drop = self.make_runtime_with_droplets(droplets)

        def failed_merge(**_kwargs):
            return None

        advanced_drop.merge = failed_merge

        result = runtime.plan_merge(
            droplet_ids=[3, 4],
            target=[48, 18],
            event_id="merge_blocks_3_4_to_product",
        )

        self.assertFalse(result["ok"])
        validation = result["primitive_validation"]["merge_target_validation"]
        self.assertFalse(validation["ok"])
        issue_types = {
            issue["type"]
            for issue in validation["blocking_issues"]
        }
        self.assertIn("merge_joiner_starts_in_blocker_vital_space", issue_types)
        self.assertIn("7", validation["blocker_parking_suggestions"])
        self.assertIn("recommended_action", result["primitive_validation"])

    def test_plan_merge_preflights_unsafe_successful_target_layout(self):
        unit_shape = {(0, 0)}
        droplets = [
            make_droplet(1, (1, 1), unit_shape, vital_space=0),
            make_droplet(2, (4, 4), unit_shape, vital_space=0),
            make_droplet(9, (10, 10), unit_shape, vital_space=0),
        ]
        runtime, advanced_drop = self.make_runtime_with_droplets(droplets)
        advanced_drop.merge_called = False

        def merge(**_kwargs):
            advanced_drop.merge_called = True
            return 99

        advanced_drop.merge = merge

        result = runtime.plan_merge(
            droplet_ids=[1, 2],
            target=[10, 10],
        )

        self.assertFalse(result["ok"])
        self.assertFalse(advanced_drop.merge_called)
        validation = result["primitive_validation"]["merge_target_validation"]
        self.assertFalse(validation["ok"])
        issue_types = {
            issue["type"]
            for issue in validation["blocking_issues"]
        }
        self.assertIn("merge_target_footprint_overlap", issue_types)


class DeleteDropletRegressionTests(unittest.TestCase):
    def make_delete_case(self):
        class Logger:
            def info(self, *args, **kwargs):
                pass

            def warning(self, *args, **kwargs):
                pass

        class Parent:
            pass

        parent = Parent()
        parent.plan = make_plan(
            [
                make_droplet(1, (10, 10)),
                make_droplet(2, (20, 20)),
            ],
            active_ids=[1, 2],
        )

        from droplogic.utils.advanced_drop.common import DropletList

        droplets = DropletList(SimpleNamespace(logger=Logger()), parent)
        droplets.extend(
            [
                make_droplet(1, (10, 10)),
                make_droplet(2, (20, 20)),
            ]
        )
        return droplets, parent

    def test_delete_droplet_clears_electrodes_when_not_persisting(self):
        droplets, parent = self.make_delete_case()
        droplets.get_droplet(1).name = "DNA input"

        self.assertTrue(droplets.delete_droplet(1, persist_electrodes=False))

        self.assertEqual([2], parent.plan.active_droplets_per_frame[-1])
        self.assertEqual([1, 2], [droplet.id for droplet in droplets])
        self.assertFalse(droplets.get_droplet(1).active)
        self.assertEqual("DNA input", droplets.get_droplet(1).name)
        self.assertEqual([2], [droplet.id for droplet in droplets.active_droplets()])
        self.assertFalse(droplets.delete_droplet(1))
        for row, col in get_droplet_positions(make_droplet(1, (10, 10)), (10, 10)):
            self.assertEqual(parent.plan.frames[-1][row, col], 0)
        for row, col in get_droplet_positions(make_droplet(2, (20, 20)), (20, 20)):
            self.assertEqual(parent.plan.frames[-1][row, col], 1)

    def test_delete_droplet_can_persist_electrodes_explicitly(self):
        droplets, parent = self.make_delete_case()

        self.assertTrue(droplets.delete_droplet(1, persist_electrodes=True))

        self.assertEqual([2], parent.plan.active_droplets_per_frame[-1])
        for row, col in get_droplet_positions(make_droplet(1, (10, 10)), (10, 10)):
            self.assertEqual(parent.plan.frames[-1][row, col], 1)

    def test_recreate_inactive_id_reuses_record_and_metadata(self):
        droplets, parent = self.make_delete_case()
        original = droplets.get_droplet(1)
        original.name = "Template"
        original.description = "DNA in TE"
        self.assertTrue(droplets.delete_droplet(1))

        def extend_plan(existing, new, **kwargs):
            existing.frames.extend(new.frames)
            existing.active_droplets_per_frame.extend(new.active_droplets_per_frame)
            existing.frame_count = len(existing.frames)
            return existing

        parent.extend_plan = extend_plan
        recreated = droplets.create_droplet(1, (12, 12), (12, 12), width=2, height=2)
        self.assertIs(recreated, original)
        self.assertTrue(recreated.active)
        self.assertEqual("Template", recreated.name)
        self.assertEqual("DNA in TE", recreated.description)
        self.assertEqual([1, 2], [droplet.id for droplet in droplets])
        self.assertEqual({1, 2}, set(parent.plan.active_droplets_per_frame[-1]))
        with self.assertRaises(ValueError):
            droplets.create_droplet(1, (12, 12), (12, 12), width=2, height=2)

    def test_metadata_validation_is_atomic(self):
        droplets, _ = self.make_delete_case()
        droplets.set_droplet_metadata(1, name="Input", description="DNA in TE")
        with self.assertRaises(ValueError):
            droplets.set_droplet_metadata(1, name="Changed", description="x" * 241)
        self.assertEqual("Input", droplets.get_droplet(1).name)
        self.assertEqual("DNA in TE", droplets.get_droplet(1).description)

    def test_transient_product_keeps_parent_without_display_text(self):
        droplets, _ = self.make_delete_case()
        droplets.get_droplet(1).name = "Input"
        plan = SimpleNamespace(
            active_droplets_per_frame=[[1], [1, 3], [1]],
            droplet_trajectories={3: [(11, 11), (12, 12), (12, 12)]},
        )
        droplets.record_transient_products(plan, parent_ids=[1])
        product = droplets.get_droplet(3)
        self.assertIsNotNone(product)
        self.assertFalse(product.active)
        self.assertEqual([1], product.parent_ids)
        self.assertEqual("", product.name)
        self.assertEqual("", product.description)

    def test_checkpoint_roundtrip_keeps_inactive_metadata(self):
        from droplogic.utils.advanced_drop.checkpoint import droplet_from_data, droplet_to_data

        droplets, _ = self.make_delete_case()
        droplet = droplets.get_droplet(1)
        droplet.name = "Input"
        droplet.description = "DNA in TE"
        droplets.delete_droplet(1)
        restored = droplet_from_data(droplet_to_data(droplet))
        self.assertFalse(restored.active)
        self.assertEqual("Input", restored.name)
        self.assertEqual("DNA in TE", restored.description)
        self.assertEqual([], restored.parent_ids)

    def test_checkpoint_restore_filters_legacy_self_parent(self):
        from droplogic.utils.advanced_drop.checkpoint import droplet_from_data

        restored = droplet_from_data({
            "id": 5,
            "shape": [[0, 0]],
            "origin_corner": [10, 10],
            "target_corner": [10, 10],
            "parent": 5,
            "parent_ids": [17, 5],
            "verified": None,
            "active": True,
        })
        self.assertIsNone(restored.parent)
        self.assertEqual([17], restored.parent_ids)


class AdvancedDropPlanEditingRegressionTests(unittest.TestCase):
    class FakeExecutor:
        def __init__(self, plan, current_frame=0, last_applied_frame_index=None):
            self.execution_lock = threading.RLock()
            self.current_plan = plan
            self.state = SimpleNamespace(
                is_executing=False,
                current_frame=current_frame,
                total_frames=len(plan.frames),
                frames_executed=current_frame,
            )
            self.breakpoints = {2, 4}
            self.last_applied_frame_index = last_applied_frame_index

        def status(self):
            return {
                "is_executing": self.state.is_executing,
                "current_frame": self.state.current_frame,
                "total_frames": self.state.total_frames,
                "frames_executed": self.state.frames_executed,
                "breakpoints": sorted(self.breakpoints),
                "last_applied_frame": {
                    "index": self.last_applied_frame_index,
                    "plan_frame_count": len(self.current_plan.frames),
                    "active_droplet_ids": [1],
                },
            }

    def make_editing_case(self):
        droplet = make_droplet(1, (10, 10))
        plan = make_plan([droplet], active_ids=[1])
        for offset in range(1, 5):
            position = (10 + offset, 10)
            frame = np.zeros_like(MATRIX)
            for row, col in get_droplet_positions(droplet, position):
                frame[row, col] = 1
            plan.frames.append(frame)
            plan.active_droplets_per_frame.append([1])
            plan.event_id_per_frame.append(7 if offset < 4 else 8)
            plan.droplet_trajectories[1].append(position)
        plan.frame_count = len(plan.frames)
        plan.events = [
            (1, "move", {"event_id": 7, "frame_span": (1, 4)}),
            (4, "future", {"event_id": 8, "frame_span": (4, 4)}),
        ]
        plan.conflicts_resolved = [{"frame": 2}, {"frame": 4}]

        advanced_drop = AdvancedDrop.__new__(AdvancedDrop)
        advanced_drop.plan = plan
        advanced_drop.droplets = [droplet]
        advanced_drop.executor = self.FakeExecutor(
            plan,
            current_frame=2,
            last_applied_frame_index=1,
        )
        return advanced_drop, droplet

    def test_trim_plan_tail_lives_on_advanced_drop_and_syncs_executor(self):
        advanced_drop, droplet = self.make_editing_case()

        result = advanced_drop.trim_plan_tail(3)

        self.assertTrue(result["trimmed"])
        self.assertEqual(result["removed_frames"], 2)
        self.assertEqual(advanced_drop.plan.frame_count, 3)
        self.assertEqual(len(advanced_drop.plan.frames), 3)
        self.assertEqual(advanced_drop.plan.droplet_trajectories[1][-1], (12, 10))
        self.assertEqual(droplet.origin_corner, (12, 10))
        self.assertEqual(droplet.target_corner, (12, 10))
        self.assertEqual(advanced_drop.plan.events, [(1, "move", {"event_id": 7, "frame_span": (1, 2)})])
        self.assertEqual(advanced_drop.plan.conflicts_resolved, [{"frame": 2}])
        self.assertEqual(advanced_drop.executor.current_plan, advanced_drop.plan)
        self.assertEqual(advanced_drop.executor.state.total_frames, 3)
        self.assertEqual(advanced_drop.executor.breakpoints, {2})

    def test_trim_plan_tail_refuses_to_delete_applied_frames(self):
        advanced_drop, _ = self.make_editing_case()

        with self.assertRaisesRegex(RuntimeError, "already executed/applied"):
            advanced_drop.trim_plan_tail(1)


class ExecutionSceneFrameSnapshotRegressionTests(unittest.TestCase):
    class FakeExecutor:
        def __init__(self, plan, frame_matrix, droplets_snapshot):
            self.current_plan = plan
            self.last_applied_frame_plan = plan
            self.last_applied_frame_matrix = frame_matrix
            self.last_applied_frame_droplets = droplets_snapshot

        def status(self):
            return {
                "is_executing": True,
                "current_frame": 1,
                "total_frames": 2,
                "frames_executed": 1,
                "frame_delay": 1.0,
                "breakpoints": [],
                "breakpoint_reached": False,
                "last_applied_frame": {
                    "index": 0,
                    "plan_id": id(self.current_plan),
                    "plan_frame_count": len(self.current_plan.frames),
                    "active_droplet_ids": [1],
                },
            }

    def test_execution_scene_keeps_last_applied_droplet_snapshot_until_next_frame(self):
        droplet = make_droplet(1, (10, 10))
        plan = make_plan([droplet], active_ids=[1])
        next_frame = np.zeros_like(plan.frames[0])
        plan.frames.append(next_frame)
        plan.active_droplets_per_frame.append([])
        plan.event_id_per_frame.append(2)
        plan.droplet_trajectories[1].append((10, 10))
        plan.events = [
            (0, "init", {"event_id": 1, "frame_span": (0, 0)}),
            (1, "delete", {"event_id": 2, "frame_span": (1, 1), "droplet_id": 1}),
        ]
        plan.frame_count = len(plan.frames)

        runtime = DropLogicMCPRuntime()
        runtime.system = SimpleNamespace(
            advanced_drop=SimpleNamespace(
                plan=plan,
                droplets=[],
                executor=self.FakeExecutor(
                    plan=plan,
                    frame_matrix=plan.frames[0].copy(),
                    droplets_snapshot=[copy.deepcopy(droplet)],
                ),
            ),
            state={
                "electrode_matrix": {
                    "rows": 128,
                    "columns": 128,
                    "matrix": next_frame.copy(),
                }
            },
        )

        scene = runtime.execution_scene(include_paths=False)

        self.assertTrue(scene["available"])
        self.assertEqual(scene["frame"]["source"], "executor_last_applied_frame")
        self.assertEqual(scene["frame"]["index"], 0)
        self.assertEqual([droplet["id"] for droplet in scene["droplets"]], [1])
        self.assertEqual(scene["droplets"][0]["position"], [10, 10])
        self.assertEqual(scene["droplets"][0]["bbox"]["row_min"], 10)
        self.assertEqual(scene["droplets"][0]["bbox"]["col_min"], 10)


class BrightfieldPresetRuntimeTests(unittest.TestCase):
    PRESET = {
        "streamer_source": "microscope",
        "channel": "Brightfield",
        "microscope_settings": {
            "auto_exposure": False,
            "exposure_time": 12000,
            "gain": 0,
        },
        "light_settings": {
            "light_on": True,
            "coaxial_intensity": 30,
            "ring_intensity": 0,
        },
    }

    @staticmethod
    def fake_system(preset):
        state = {
            "presets": {"imaging": {"microscope_brightfield": copy.deepcopy(preset)}},
            "microscope_settings": {
                "current_channel": "FAM",
                "auto_exposure": True,
                "exposure_time": 5000000,
                "gain": 12,
            },
            "light_settings": {
                "light_on": False,
                "coaxial_intensity": 99,
                "ring_intensity": 0,
            },
        }

        def update_state(path, value):
            section, key = path.split(".", 1)
            state.setdefault(section, {})[key] = value
            return {"success": True, "actual_value": value}

        return SimpleNamespace(
            name="BoxMini",
            state=state,
            update_state=update_state,
            microscope=object(),
            advanced_drop=SimpleNamespace(),
            logger=None,
        )

    def test_follow_droplets_applies_complete_brightfield_preset_and_readback(self):
        runtime = DropLogicMCPRuntime()
        system = self.fake_system(self.PRESET)
        runtime.system = system
        queue_waits = []
        runtime._wait_for_hardware_queue_empty = lambda **kwargs: queue_waits.append(kwargs) or {
            "ok": True,
            "pending_commands": 0,
        }

        actions = runtime._apply_microscope_imaging_preset(system, self.PRESET)

        self.assertEqual(len(queue_waits), 1)
        self.assertEqual(system.state["microscope_settings"], {
            "current_channel": "Brightfield",
            "auto_exposure": False,
            "exposure_time": 12000,
            "gain": 0,
        })
        self.assertEqual(system.state["light_settings"], {
            "light_on": True,
            "coaxial_intensity": 30,
            "ring_intensity": 0,
        })
        self.assertTrue(actions[-1]["preset_readback"]["ok"])
        self.assertTrue(runtime._actions_ok(actions))

    def test_verify_droplets_forces_master_light_from_saved_preset(self):
        system = self.fake_system(self.PRESET)
        validator = DropletPositionValidator.__new__(DropletPositionValidator)
        validator.system_context = system
        validator.streamer = None
        validator.logger = SimpleNamespace(warning=lambda *_args, **_kwargs: None)
        validator._warmup_brightfield_frames = lambda: None

        with patch("droplogic.utils.advanced_drop.feedback.time.sleep", return_value=None):
            validator._ensure_brightfield_standard_setup()

        self.assertTrue(system.state["light_settings"]["light_on"])
        self.assertEqual(system.state["light_settings"]["coaxial_intensity"], 30)
        self.assertEqual(system.state["microscope_settings"]["exposure_time"], 12000)


class MeltingCurveCaptureRuntimeTests(unittest.TestCase):
    def test_long_single_step_rejects_telemetry_as_photo_schedule(self):
        runtime = DropLogicMCPRuntime()
        runtime.system = SimpleNamespace()

        with self.assertRaisesRegex(
            DropLogicMCPError,
            "sample_interval_seconds controls temperature telemetry only",
        ):
            runtime.start_melting_curve_capture(
                temperature_steps=[{"target_c": 35, "hold_seconds": 21600}],
                sample_interval_seconds=300,
                capture_mode="whole_chip_camera",
            )

    def test_time_series_schedule_makes_photo_interval_explicit(self):
        steps = DropLogicMCPRuntime._build_time_series_steps(
            target_c=35,
            duration_seconds=650,
            interval_seconds=300,
            initial_capture=True,
            final_capture=True,
            temperature_sample_interval_seconds=5,
            max_temperature_samples=20,
        )

        self.assertEqual([step["scheduled_elapsed_seconds"] for step in steps], [0, 300, 600, 650])
        self.assertEqual([step["hold_seconds"] for step in steps], [0, 300, 300, 50])
        self.assertTrue(all(step["hold_policy"] == "timed_capture" for step in steps))
        self.assertTrue(all(step["sample_interval_seconds"] == 5 for step in steps))

    def test_time_series_tool_delegates_with_expected_capture_schedule(self):
        runtime = DropLogicMCPRuntime()
        runtime.system = SimpleNamespace()
        captured = {}

        def fake_start(**kwargs):
            captured.update(kwargs)
            return {"running": True, "protocol": kwargs["_protocol"]}

        runtime.start_melting_curve_capture = fake_start
        status = runtime.start_time_series_capture(
            target_c=35,
            duration_seconds=600,
            interval_seconds=300,
            capture_mode="whole_chip_camera",
        )

        self.assertEqual(status["protocol"], "time_series_capture")
        self.assertEqual(len(captured["temperature_steps"]), 3)
        self.assertEqual(captured["metadata"]["expected_capture_count"], 3)
        self.assertEqual(captured["metadata"]["interval_seconds"], 300)
        self.assertEqual(captured["_protocol"], "time_series_capture")

    def test_time_series_status_counts_completed_capture_events(self):
        runtime = DropLogicMCPRuntime()
        runtime.system = SimpleNamespace()
        runtime.set_execution_view_mode = lambda **_kwargs: {"ok": True}
        runtime._temperature_hold_impl = lambda **kwargs: {
            "ok": True,
            "target_c": kwargs["target_c"],
            "hold_seconds": kwargs["hold_seconds"],
            "settled": True,
            "final_temperature_c": kwargs["target_c"],
            "samples": [],
        }
        runtime._capture_melting_curve_step = lambda step, _options, _hold, view_setup=None: {
            "ok": True,
            "path": f"step-{step['index']}.png",
            "output_dir": "/tmp/time-series",
            "metadata_path": "/tmp/time-series/status.json",
            "temperature_label": f"{step['target_c']}C",
            "capture_source": "test",
        }

        runtime.start_time_series_capture(
            target_c=35,
            duration_seconds=2,
            interval_seconds=1,
            capture_mode="whole_chip_camera",
        )
        runtime._melting_curve_thread.join(timeout=2.0)
        status = runtime.time_series_capture_status()

        self.assertTrue(status["completed"])
        self.assertTrue(status["ok"])
        self.assertEqual(status["protocol"], "time_series_capture")
        self.assertEqual(status["expected_capture_count"], 3)
        self.assertEqual(status["completed_capture_count"], 3)
        self.assertEqual(status["last_result"]["scheduled_elapsed_seconds"], 2)

    def test_temperature_hold_timed_capture_reports_excursions(self):
        runtime = DropLogicMCPRuntime()
        runtime.system = SimpleNamespace(
            state={"temperature": {"target": 25.0}},
            update_state=lambda path, value: {"success": True, "actual_value": value},
        )
        runtime._wait_for_hardware_queue_empty = lambda **_kwargs: {"ok": True, "pending_commands": 0}
        readings = iter([25.0, 26.0, 25.1, 25.0])
        runtime._read_temperature_value = lambda: next(readings, 25.0)

        result = runtime._temperature_hold_impl(
            target_c=25.0,
            hold_seconds=0.03,
            tolerance_c=0.2,
            settle_timeout_seconds=1.0,
            sample_interval_seconds=0.01,
            require_settle=True,
            max_samples=20,
            hold_policy="timed_capture",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["hold_policy"], "timed_capture")
        self.assertGreaterEqual(result["excursion_count"], 1)
        self.assertIn("warning", result)

    def test_temperature_hold_stable_resets_after_excursion(self):
        runtime = DropLogicMCPRuntime()
        runtime.system = SimpleNamespace(
            state={"temperature": {"target": 25.0}},
            update_state=lambda path, value: {"success": True, "actual_value": value},
        )
        runtime._wait_for_hardware_queue_empty = lambda **_kwargs: {"ok": True, "pending_commands": 0}
        readings = iter([25.0, 26.0, 25.0, 25.0, 25.0, 25.0])
        runtime._read_temperature_value = lambda: next(readings, 25.0)

        result = runtime._temperature_hold_impl(
            target_c=25.0,
            hold_seconds=0.025,
            tolerance_c=0.2,
            settle_timeout_seconds=1.0,
            sample_interval_seconds=0.01,
            require_settle=True,
            max_samples=20,
            hold_policy="stable",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["hold_policy"], "stable")
        self.assertGreaterEqual(result["excursion_count"], 1)
        self.assertGreaterEqual(result["in_tolerance_seconds"], 0.02)

    def test_temperature_hold_fails_if_target_rolls_back_before_waiting(self):
        runtime = DropLogicMCPRuntime()

        class FakeTemperatureSystem:
            def __init__(self):
                self.state = {"temperature": {"target": 32.0}}

            def update_state(self, path, value):
                self.state["temperature"]["target"] = value
                return {"success": True, "key": path, "actual_value": value}

        system = FakeTemperatureSystem()
        runtime.system = system

        def fake_queue_wait(**_kwargs):
            system.state["temperature"]["target"] = 32.0
            return {"ok": True, "pending_commands": 0}

        runtime._wait_for_hardware_queue_empty = fake_queue_wait

        result = runtime._temperature_hold_impl(
            target_c=33.0,
            hold_seconds=0,
            tolerance_c=0.5,
            settle_timeout_seconds=0,
            sample_interval_seconds=0.1,
            require_settle=False,
            max_samples=5,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "temperature target reverted before hold")
        self.assertEqual(result["confirmed_target_c"], 32.0)
        self.assertEqual(result["samples"], [])

    def test_temperature_hold_fails_if_target_changes_during_wait(self):
        runtime = DropLogicMCPRuntime()

        class FakeTemperatureSystem:
            def __init__(self):
                self.state = {"temperature": {"target": 32.0}}

            def update_state(self, path, value):
                self.state["temperature"]["target"] = value
                return {"success": True, "key": path, "actual_value": value}

        system = FakeTemperatureSystem()
        runtime.system = system
        runtime._wait_for_hardware_queue_empty = lambda **_kwargs: {
            "ok": True,
            "pending_commands": 0,
        }

        def fake_temperature_read():
            system.state["temperature"]["target"] = 32.0
            return 32.1

        runtime._read_temperature_value = fake_temperature_read

        result = runtime._temperature_hold_impl(
            target_c=33.0,
            hold_seconds=1,
            tolerance_c=0.5,
            settle_timeout_seconds=60,
            sample_interval_seconds=0.1,
            require_settle=True,
            max_samples=5,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "temperature target changed during hold")
        self.assertEqual(result["confirmed_target_c"], 32.0)
        self.assertEqual(result["samples"][-1]["temperature_c"], 32.1)

    def test_temperature_reads_use_system_temperature_lock(self):
        runtime = DropLogicMCPRuntime()

        class RecordingLock:
            def __init__(self):
                self.entered = False
                self.used = False

            def __enter__(self):
                self.entered = True
                self.used = True

            def __exit__(self, exc_type, exc, tb):
                self.entered = False

        class LockedTemperature:
            def __init__(self, lock):
                self.lock = lock

            def get_temperature(self):
                if not self.lock.entered:
                    raise AssertionError("temperature lock was not held")
                return 31.5

        lock = RecordingLock()
        runtime.system = SimpleNamespace(
            temperature=LockedTemperature(lock),
            _temperature_lock=lock,
        )

        self.assertEqual(runtime._read_temperature_value(), 31.5)
        self.assertTrue(lock.used)

    def test_melting_curve_capture_takes_image_after_every_temperature_step(self):
        runtime = DropLogicMCPRuntime()
        runtime.system = SimpleNamespace(
            advanced_drop=SimpleNamespace(
                droplets=[SimpleNamespace(id=11), SimpleNamespace(id=12)]
            )
        )
        runtime._normalize_imaging_channels = lambda channels: [
            {"channel": str(channel), "exposure_time": 1}
            for channel in channels
        ]

        hold_targets = []
        hold_tolerances = []
        capture_calls = []

        def fake_hold(**kwargs):
            target = float(kwargs["target_c"])
            hold_targets.append(target)
            hold_tolerances.append(float(kwargs["tolerance_c"]))
            status_callback = kwargs.get("status_callback")
            if status_callback:
                status_callback(
                    {
                        "elapsed_seconds": 0.0,
                        "temperature_c": target,
                        "within_tolerance": True,
                    }
                )
            return {
                "ok": True,
                "target_c": target,
                "hold_seconds": kwargs["hold_seconds"],
                "settled": True,
                "tolerance_c": kwargs["tolerance_c"],
                "final_temperature_c": target,
                "samples": [
                    {
                        "elapsed_seconds": 0.0,
                        "temperature_c": target,
                        "within_tolerance": True,
                    }
                ],
            }

        def fake_capture(**kwargs):
            capture_calls.append(dict(kwargs))
            label = kwargs["temperature_label"]
            output_dir = kwargs["output_dir"]
            return {
                "ok": True,
                "output_dir": output_dir,
                "metadata_path": os.path.join(output_dir, "metadata.json"),
                "temperature_label": label,
                "capture_source": kwargs["capture_source"],
                "captures": [
                    {
                        "droplet_id": droplet_id,
                        "captures": [
                            {
                                "channel": "FAM",
                                "path": os.path.join(output_dir, f"d{droplet_id}_{label}.png"),
                            }
                        ],
                    }
                    for droplet_id in kwargs["droplet_ids"]
                ],
                "errors": [],
            }

        runtime._temperature_hold_impl = fake_hold
        runtime.capture_droplet_images = fake_capture

        with tempfile.TemporaryDirectory() as output_dir:
            start_status = runtime.start_melting_curve_capture(
                start_c=30,
                end_c=31,
                step_c=0.5,
                hold_seconds=10,
                output_dir=output_dir,
                channels=["FAM"],
            )
            self.assertTrue(start_status["running"])
            runtime._melting_curve_thread.join(timeout=2.0)

            status = runtime.melting_curve_capture_status()

        self.assertFalse(status["thread_alive"])
        self.assertTrue(status["completed"])
        self.assertTrue(status["ok"])
        self.assertEqual(hold_targets, [30.0, 30.5, 31.0])
        self.assertEqual(hold_tolerances, [0.2, 0.2, 0.2])
        self.assertEqual(
            [call["temperature_label"] for call in capture_calls],
            ["30C", "30.5C", "31C"],
        )
        self.assertEqual(len(capture_calls), 3)
        self.assertEqual(status["completed_steps"], 3)
        self.assertEqual(status["expected_capture_count"], 3)
        self.assertEqual(status["completed_capture_count"], 3)
        self.assertEqual(status["last_result"]["capture"]["image_count"], 2)
        self.assertEqual(status["result_count"], 3)
        self.assertEqual(len(runtime._melting_curve_status["results"]), 3)
        self.assertIn("31C", status["path"])


class MCPServerWrapperRegressionTests(unittest.TestCase):
    def test_temperature_tool_defaults_match_runtime_tolerance(self):
        import builtins

        original_print = builtins.print
        from droplogic.mcp import server as mcp_server

        tools = {}

        class FakeMCP:
            def tool(self):
                def decorator(fn):
                    tools[fn.__name__] = fn
                    return fn

                return decorator

            def resource(self, _uri):
                def decorator(fn):
                    return fn

                return decorator

        original_build_fastmcp = mcp_server._build_fastmcp
        try:
            mcp_server._build_fastmcp = lambda name, host, port: FakeMCP()
            mcp_server.build_server(DropLogicMCPRuntime())
        finally:
            mcp_server._build_fastmcp = original_build_fastmcp
            builtins.print = original_print

        for tool_name in (
            "temperature_hold",
            "start_temperature_routine",
            "start_melting_curve_capture",
        ):
            signature = inspect.signature(tools[tool_name])
            self.assertEqual(signature.parameters["tolerance_c"].default, 0.2)
        self.assertEqual(
            inspect.signature(tools["start_melting_curve_capture"])
            .parameters["capture_source"]
            .default,
            "pause_streamer",
        )
        self.assertEqual(
            inspect.signature(tools["capture_droplet_images"])
            .parameters["capture_source"]
            .default,
            "pause_streamer",
        )


if __name__ == "__main__":
    unittest.main()
