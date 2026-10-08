"""Versioned runtime checkpoints. JSON data only; never unpickle input files."""
import gzip
import base64
import json
import os
import tempfile
from dataclasses import asdict

import numpy as np

from .common import Droplet, DropletPlan


def matrix_to_data(matrix):
    if matrix is None:
        return None
    matrix = np.asarray(matrix)
    if matrix.ndim != 2:
        raise ValueError("Checkpoint matrices must be two-dimensional")
    rows, cols = np.nonzero(matrix)
    return {"shape": list(matrix.shape), "cells": [
        [int(r), int(c), int(matrix[r, c])] for r, c in zip(rows, cols)
    ]}


def matrix_from_data(data):
    if data is None:
        return None
    shape = data["shape"]
    if len(shape) != 2 or any(type(n) is not int or n <= 0 or n > 4096 for n in shape):
        raise ValueError("Invalid checkpoint matrix dimensions")
    matrix = np.zeros(shape, dtype=np.int32)
    for row, col, value in data["cells"]:
        if not (0 <= row < shape[0] and 0 <= col < shape[1]):
            raise ValueError("Checkpoint matrix cell is out of bounds")
        matrix[row, col] = value
    return matrix


def droplet_to_data(droplet):
    result = asdict(droplet)
    result["shape"] = sorted(droplet.shape)
    return result


def droplet_from_data(data):
    # Older runtime snapshots could record an existing merge target as one of
    # its own parents.  That lineage is meaningless and the Droplet invariant
    # correctly rejects it during construction.  Repair only this legacy
    # checkpoint boundary; live droplet creation remains strict.
    droplet_id = int(data["id"])
    parent_ids = []
    for value in data.get("parent_ids") or []:
        parent_id = int(value)
        if parent_id != droplet_id and parent_id not in parent_ids:
            parent_ids.append(parent_id)
    parent = data.get("parent")
    if parent is not None and int(parent) == droplet_id:
        parent = None
    return Droplet(**{
        **data,
        "id": droplet_id,
        "parent": parent,
        "parent_ids": parent_ids,
        "shape": {tuple(p) for p in data["shape"]},
        "origin_corner": tuple(data["origin_corner"]),
        "target_corner": tuple(data["target_corner"]),
    })


def _json_plan_value(value):
    """Encode plan metadata, including nested electrode sets, as JSON values."""
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {str(key): _json_plan_value(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return [_json_plan_value(item) for item in sorted(value, key=repr)]
    if isinstance(value, (list, tuple)):
        return [_json_plan_value(item) for item in value]
    return value


def plan_to_data(plan):
    if plan is None:
        return None
    result = {key: value for key, value in vars(plan).items() if key in DropletPlan.__dataclass_fields__}
    return {**_json_plan_value(result), "frames": [matrix_to_data(frame) for frame in plan.frames],
            "next_event_id": getattr(plan, "_next_event_id", 1)}


def plan_from_data(data):
    if data is None:
        return None
    frames = [matrix_from_data(frame) for frame in data["frames"]]
    if int(data["frame_count"]) != len(frames):
        raise ValueError("Checkpoint plan frame count mismatch")
    plan = DropletPlan(**{
        **{key: value for key, value in data.items() if key != "next_event_id"}, "frames": frames,
        "droplet_trajectories": {int(did): [tuple(p) if p is not None else None for p in path]
                                 for did, path in data["droplet_trajectories"].items()},
        "targets_reached": {int(did): value for did, value in data["targets_reached"].items()},
    })
    plan._next_event_id = int(data.get("next_event_id", 1))
    return plan


def write_checkpoint(path, payload):
    from droplogic.output_paths import output_path
    path = str(output_path("plans", path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".checkpoint-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb") as compressed:
                compressed.write(json.dumps(payload, allow_nan=False).encode("utf-8"))
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def read_checkpoint(path):
    from droplogic.output_paths import output_path
    path = output_path("plans", path)
    # The live runtime now stores the experiment payload in the same atomic
    # JSON sidecar as physical state. Keep this reader compatible for tools and
    # older callers that still pass the canonical runtime-state path.
    if str(path).endswith(".runtime-state.json"):
        with open(path, "r", encoding="utf-8") as handle:
            envelope = json.load(handle)
        payload = (envelope.get("application") or {}).get("experiment")
        if payload is None:
            raise ValueError("Unified runtime state has no saved experiment")
        if payload.get("encoding") == "gzip+base64":
            payload = json.loads(gzip.decompress(base64.b64decode(payload["data"])).decode("utf-8"))
        return payload
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    if payload.get("format") != "droplogic-runtime" or payload.get("version") != 1:
        raise ValueError("Unsupported runtime checkpoint format/version")
    return payload
