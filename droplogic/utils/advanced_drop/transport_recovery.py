"""Batch recovery beside transport planning; no camera or hardware commands here."""
import copy
import hashlib

import numpy as np

from .common import get_droplet_positions, next_event_id
from .validation import validate_droplet_target_layout


def _signature(plan, index):
    frame = np.asarray(plan.frames[index])
    return hashlib.sha256(frame.tobytes() + repr(frame.shape).encode()).hexdigest()


def record_transport_verification(advanced, index, source, positions, droplets, results, simulated):
    """Persist previous/current confirmed boundaries in the existing plan snapshot."""
    plan = getattr(advanced, "plan", None)
    executor = getattr(advanced, "executor", None)
    applied_plan = getattr(executor, "last_applied_frame_plan", None)
    applied_index = getattr(executor, "last_applied_frame_index", None)
    by_id = {int(d.id): d for d in droplets}
    # Keep the latest camera outcome per droplet, independently of recovery's
    # last batch. Verifying another droplet must not resurrect an older pass.
    if applied_plan is not None and applied_index is not None:
        evidence_state = copy.deepcopy(getattr(applied_plan, "transport_checkpoints", {}) or {})
        observations = evidence_state.setdefault("observations", {})
        for did, value in results.items():
            did = int(did)
            if did in positions and did in by_id:
                observations[str(did)] = {
                    "result": value, "frame_index": applied_index,
                    "position": list(positions[did]),
                    "shape": [list(cell) for cell in sorted(by_id[did].shape)],
                    "position_source": source, "simulated": bool(simulated),
                }
        applied_plan.transport_checkpoints = evidence_state
    if plan is None:
        return
    # Explicit/historical camera searches are useful but not transport boundaries.
    if (source == "explicit_positions" or index is None
            or index != getattr(executor, "last_applied_frame_index", None)
            or plan is not getattr(executor, "last_applied_frame_plan", None)):
        plan.transport_checkpoints = {**getattr(plan, "transport_checkpoints", {}), "last_verification": None}
        return
    state = copy.deepcopy(getattr(plan, "transport_checkpoints", {}) or {})
    confirmed = state.setdefault("confirmed", {})
    previous = {str(did): copy.deepcopy(confirmed.get(str(did))) for did in positions}
    batch = {
        "frame_idx": index, "frame_signature": _signature(plan, index),
        "results": {str(did): value for did, value in results.items()},
        "positions": {str(did): list(pos) for did, pos in positions.items()},
        "shapes": {str(did): [list(cell) for cell in sorted(by_id[int(did)].shape)] for did in positions},
        "previous": previous, "simulated": bool(simulated), "recovered": False,
    }
    for did, value in results.items():
        if value is True and int(did) in positions:
            confirmed[str(did)] = {
                "position": list(positions[int(did)]), "frame_idx": index,
                "shape": [list(cell) for cell in sorted(by_id[int(did)].shape)],
                "simulated": bool(simulated),
            }
    state["last_verification"] = batch
    plan.transport_checkpoints = state


def recover_transport_checkpoint(advanced):
    """Stage one activation frame for *all* failed narrow movers, atomically.

    Prior confirmed positions are recovery hypotheses, not detections. The
    caller executes the returned frame and verifies there before routing again.
    All validation occurs before trimming/mutation; successful droplets stay put.
    """
    plan = advanced.plan
    executor = advanced.executor
    status = executor.status()
    if status.get("is_executing"):
        raise ValueError("Pause execution before recovering a transport checkpoint.")
    batch = (getattr(plan, "transport_checkpoints", {}) or {}).get("last_verification")
    if not batch:
        raise ValueError("No current transport verification batch. Verify the stopped checkpoint first.")
    index = getattr(executor, "last_applied_frame_index", None)
    if (index != batch["frame_idx"]
            or index is None or index >= len(plan.frames)
            or _signature(plan, index) != batch["frame_signature"]):
        raise ValueError("Transport verification is stale. Verify the current applied checkpoint first.")
    if batch.get("recovered"):
        return copy.deepcopy(batch["recovery_result"])
    active_ids = list(executor.last_applied_frame_active_droplet_ids)
    by_id = {int(d.id): d for d in advanced.droplets}
    applied_droplets = {int(d.id): d for d in executor.last_applied_frame_droplets}
    positions, shapes = {}, {}
    for did in active_ids:
        droplet = by_id.get(did)
        path = plan.droplet_trajectories.get(did, [])
        if droplet is None or len(path) <= index or path[index] is None:
            raise ValueError(f"Missing applied footprint/position for droplet {did}.")
        if did not in applied_droplets or droplet.shape != applied_droplets[did].shape:
            raise ValueError(f"Droplet {did}'s footprint changed since the applied frame. Trim pending shape operations first.")
        positions[did] = tuple(path[index])
        shapes[did] = [list(cell) for cell in sorted(droplet.shape)]
        if str(did) in batch["positions"] and list(positions[did]) != batch["positions"][str(did)]:
            raise ValueError(f"Droplet {did}'s applied trajectory changed after verification.")
    failed = sorted(int(did) for did, value in batch["results"].items() if value is False)
    if not failed:
        return {"ok": True, "recovered_ids": [], "trimmed": False, "requires_verification": False}
    recovered = {}
    for did in failed:
        if did not in positions:
            raise ValueError(f"Failed droplet {did} is no longer active.")
        droplet = by_id[did]
        height = max(r for r, _ in droplet.shape) - min(r for r, _ in droplet.shape) + 1
        width = max(c for _, c in droplet.shape) - min(c for _, c in droplet.shape) + 1
        if min(height, width) != 1 or len(droplet.shape) > 9:
            raise ValueError(f"Droplet {did} is outside narrow-droplet recovery; inspect its image first.")
        previous = batch["previous"].get(str(did))
        if not previous or previous["frame_idx"] >= index:
            raise ValueError(f"Droplet {did} has no earlier verified checkpoint. Locate and verify it first.")
        if previous["shape"] != shapes[did] or previous["simulated"] != batch["simulated"]:
            raise ValueError(f"Droplet {did} changed shape or verification mode since its checkpoint.")
        recovered[did] = tuple(previous["position"])
    start = min(batch["previous"][str(did)]["frame_idx"] for did in failed)
    for did, position in positions.items():
        if str(did) not in batch["results"]:
            path = plan.droplet_trajectories[did]
            moved = any(point is None or tuple(point) != position for point in path[start:index + 1])
            confirmed = (plan.transport_checkpoints.get("confirmed", {}) or {}).get(str(did))
            if moved and (not confirmed or tuple(confirmed["position"]) != position):
                raise ValueError(f"Droplet {did} has no confirmed current position. Verify all moving droplets in one batch first.")
    final = {**positions, **recovered}
    # Validate from physical applied positions, never future planner origins.
    proxies = []
    for did in active_ids:
        proxy = copy.copy(by_id[did])
        proxy.origin_corner = positions[did]
        proxy.target_corner = positions[did]
        proxies.append(proxy)
    matrix = np.asarray(plan.frames[index])
    validation = validate_droplet_target_layout(proxies, final, matrix_shape=matrix.shape)
    if not validation["ok"]:
        raise ValueError(f"Recovery footprint/vital-space conflict: {validation.get('blocking_conflicts', validation)}")
    recovery_frame = matrix.copy()
    for did in failed:
        for cell in get_droplet_positions(by_id[did], positions[did]):
            recovery_frame[cell] = 0
    for did, position in recovered.items():
        for cell in get_droplet_positions(by_id[did], position):
            if matrix[cell] == -1:
                raise ValueError(f"Recovery droplet {did} overlaps forbidden electrode {cell}.")
            recovery_frame[cell] = 1
    destinations = {str(did): list(by_id[did].target_corner) for did in active_ids}
    verified_before = {did: True if batch["results"].get(str(did)) is True else by_id[did].verified for did in active_ids}
    trimmed = advanced.trim_plan_tail(index + 1)
    plan.frames.append(recovery_frame)
    plan.frame_count = len(plan.frames)
    plan.active_droplets_per_frame.append(list(active_ids))
    for did, path in plan.droplet_trajectories.items():
        path.append(final.get(did, path[-1] if path else None))
    eid = next_event_id(plan)
    while len(plan.event_id_per_frame) < index + 1:
        plan.event_id_per_frame.append(None)
    plan.event_id_per_frame.append(eid)
    frame_number = len(plan.frames) - 1
    plan.events.append((frame_number, "transport_recovery", {
        "event_id": eid, "recovered_ids": failed, "expected_positions": recovered,
        "requires_verification": True,
    }))
    for did in active_ids:
        by_id[did].origin_corner = final[did]
        by_id[did].target_corner = final[did]  # Hold all; return destinations separately.
        by_id[did].verified = None if did in recovered else verified_before[did]
    plan.targets_reached = {did: True for did in active_ids}
    plan.transport_warnings = []
    result = {
        "ok": True, "recovered_ids": failed,
        "preserved_ids": sorted(set(active_ids) - set(failed)),
        "frame_number": frame_number,
        "expected_positions": {str(did): list(pos) for did, pos in recovered.items()},
        "destination_positions": destinations,
        "removed_frames": trimmed["removed_frames"], "requires_verification": True,
        "simulated": batch["simulated"],
        "next_step": "Execute only frame_number, then verify recovered_ids once. Replan short remaining segments only after presence is confirmed.",
    }
    batch["recovered"] = True
    batch["recovery_result"] = copy.deepcopy(result)
    executor.current_plan = plan
    executor.state.total_frames = len(plan.frames)
    return result
