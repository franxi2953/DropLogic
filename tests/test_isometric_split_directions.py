"""Regression coverage for signed recursive isometric splits; no hardware."""
import logging
from unittest.mock import patch

import numpy as np
import pytest

from droplogic.utils.advanced_drop.common import create_droplet, get_droplet_positions
from droplogic.utils.advanced_drop.splitting import (
    IsometricSplitGeometryError, _assign_shapes_to_directions, isometric_split,
)

LOGGER = logging.getLogger(__name__)


def source(height=4, width=4, origin=(49, 79)):
    return create_droplet(207, origin, origin,
                          shape={(r, c) for r in range(height) for c in range(width)},
                          vital_space=1)


@pytest.mark.parametrize("axis", [0, 1])
@pytest.mark.parametrize("sign", [-1, 1])
@pytest.mark.parametrize("reverse", [False, True])
def test_assignment_uses_coordinate_axis_sign_and_not_input_order(axis, sign, reverse):
    # Both offsets are nonzero, so the test also covers relative parent shapes.
    low = {(3 + r, 5 + c) for r in range(2) for c in range(2)}
    high = {tuple(value + (2 if i == axis else 0) for i, value in enumerate(cell))
            for cell in low}
    halves = [high, low] if reverse else [low, high]
    direction = tuple(sign * 2 if i == axis else 0 for i in range(2))
    positions = [(40, 50), (60, 70)]
    assigned, targets = _assign_shapes_to_directions(
        halves, positions, direction, tuple(-x for x in direction), LOGGER)
    assert assigned == ([high, low] if sign > 0 else [low, high])
    assert targets == positions


@pytest.mark.parametrize("first_axis", [0, 1])
@pytest.mark.parametrize("height,width", [(4, 4), (4, 8), (8, 4)])
@pytest.mark.parametrize("row_sign", [-1, 1])
@pytest.mark.parametrize("col_sign", [-1, 1])
@pytest.mark.parametrize("simultaneous", [False, True])
def test_recursive_split_conserves_footprints_and_history(
        height, width, row_sign, col_sign, simultaneous, first_axis):
    original = source(height, width)
    steps = [(0, 2 * col_sign), (2 * row_sign, 0)]
    if first_axis == 0:
        steps.reverse()
    droplets, plan = isometric_split(
        [original], np.zeros((128, 128), dtype=np.int32), 207,
        steps,
        simultaneous=simultaneous, logger=LOGGER)
    by_id = {d.id: d for d in droplets}
    for trajectory in plan.droplet_trajectories.values():
        assert len(trajectory) == plan.frame_count
    for index, (frame, active) in enumerate(zip(plan.frames, plan.active_droplets_per_frame)):
        occupied = set()
        for did in active:
            cells = set(get_droplet_positions(by_id[did], plan.droplet_trajectories[did][index]))
            assert not occupied.intersection(cells), (index, did)
            occupied.update(cells)
        assert len(occupied) == height * width, index
        assert occupied == set(zip(*np.where(frame == 1))), index
    active = plan.active_droplets_per_frame[-1]
    assert len(active) == 4
    final_cells = []
    for did in active:
        child = by_id[did]
        assert child.shape == {(r, c) for r in range(height // 2) for c in range(width // 2)}
        final_cells.append(set(get_droplet_positions(child, plan.droplet_trajectories[did][-1])))
    for i, cells in enumerate(final_cells):
        halo = {(r + dr, c + dc) for r, c in cells
                for dr in (-1, 0, 1) for dc in (-1, 0, 1)}
        for other in final_cells[i + 1:]:
            assert not halo.intersection(other)
    # Signed steps specify symmetric separation, so the occupied result is sign invariant.
    expected = {(r, c)
                for row_start in (49 - 2, 49 + height // 2 + 2)
                for col_start in (79 - 2, 79 + width // 2 + 2)
                for r in range(row_start, row_start + height // 2)
                for c in range(col_start, col_start + width // 2)}
    assert set(zip(*np.where(plan.frames[-1] == 1))) == expected


def test_preflight_rejects_inward_assignment_before_mutation():
    original = source()
    droplets = [original]
    def inward(halves, positions, *args):
        return sorted(halves, key=lambda shape: min(c for _, c in shape), reverse=True), positions
    with patch("droplogic.utils.advanced_drop.splitting._assign_shapes_to_directions", inward):
        with pytest.raises(IsometricSplitGeometryError, match="overlap|separat"):
            isometric_split(droplets, np.zeros((128, 128), dtype=np.int32),
                            207, [(0, -2)], logger=LOGGER)
    assert droplets == [original]
    assert original.origin_corner == (49, 79)
    assert len(original.shape) == 16


@pytest.mark.parametrize("simultaneous", [False, True])
def test_recursive_splits_cannot_cross_other_branches(simultaneous):
    original = source(2, 8, (40, 40))
    droplets = [original]
    with pytest.raises(IsometricSplitGeometryError, match="overlap"):
        isometric_split(droplets, np.zeros((128, 128), dtype=np.int32), 207,
                        [(0, 1), (0, 10)], simultaneous=simultaneous, logger=LOGGER)
    assert droplets == [original]
    assert original.origin_corner == (40, 40)


def test_negative_split_bounds_are_checked_before_mutation():
    original = source(origin=(49, 0))
    droplets = [original]
    with pytest.raises(IsometricSplitGeometryError) as raised:
        isometric_split(droplets, np.zeros((128, 128), dtype=np.int32),
                        207, [(0, -2)], logger=LOGGER)
    assert raised.value.diagnostics["reason"] == "isometric_split_path_out_of_bounds"
    assert droplets == [original]
    assert original.origin_corner == (49, 0)


def test_preflight_rejects_touching_final_children_before_mutation():
    original = source()
    droplets = [original]
    def no_separation(halves, positions, *args):
        return halves, [(49, 79), (49, 79)]
    with patch("droplogic.utils.advanced_drop.splitting._assign_shapes_to_directions", no_separation):
        with pytest.raises(IsometricSplitGeometryError) as raised:
            isometric_split(droplets, np.zeros((128, 128), dtype=np.int32),
                            207, [(0, 2)], logger=LOGGER)
    assert raised.value.diagnostics["reason"] == "isometric_split_children_not_separated"
    assert droplets == [original]
    assert original.origin_corner == (49, 79)


@pytest.mark.parametrize("reason", ["isometric_split_children_overlap",
                                    "isometric_split_children_not_separated"])
def test_mcp_failure_preserves_collision_diagnostics_and_recovery(reason):
    from droplogic.mcp.runtime import DropLogicMCPRuntime
    runtime = object.__new__(DropLogicMCPRuntime)
    error = IsometricSplitGeometryError("Child collision before mutation", {"reason": reason})
    payload = runtime._advanced_drop_failure_payload(
        "isometric_split", {"droplet_id": 207, "steps": [[0, 2]]}, error)
    assert payload["diagnostics"]["reason"] == reason
    assert payload["retry"]["allowed"] is True
    assert "crossing" in payload["retry"]["instruction"]
    assert "force_isometric_shape" not in payload["retry"]["arguments"]
