"""Append exact executor-applied frames without changing model tool payloads."""
import gzip
import hashlib
import json
from pathlib import Path
import threading

from droplogic.utils.advanced_drop.checkpoint import (
    droplet_to_data, matrix_to_data, plan_to_data,
)


class AppliedFrameRecorder:
    def __init__(self, runtime, executor, previous_callback=None):
        self.runtime = runtime
        self.executor = executor
        self.previous_callback = previous_callback
        self._lock = threading.RLock()
        self._plan_key = None
        self._plan_ref = None
        self._sequence = 0
        self._root = None

    def __call__(self, applied):
        # Keep existing observers intact; recording uses only the confirmed
        # last-applied snapshot, never a planned future matrix.
        if self.previous_callback is not None:
            self.previous_callback(applied)
        with self._lock:
            root = Path(self.runtime.capture_root) / 'execution_trace'
            root.mkdir(parents=True, exist_ok=True)
            executor = self.executor
            plan = executor.last_applied_frame_plan
            index = int(executor.last_applied_frame_index)
            if root != self._root:
                self._sequence = 0
                self._root = root
            key = (str(root), id(plan), len(plan.frames), len(plan.events),
                   getattr(plan, '_next_event_id', None))
            if key != self._plan_key:
                encoded = json.dumps(plan_to_data(plan), sort_keys=True,
                                     separators=(',', ':'), allow_nan=False).encode('utf-8')
                digest = hashlib.sha256(encoded).hexdigest()
                target = root / ('plan-' + digest + '.json.gz')
                if not target.exists():
                    target.write_bytes(gzip.compress(encoded))
                self._plan_key = key
                self._plan_ref = target.name
            droplets = [droplet_to_data(d) for d in executor.last_applied_frame_droplets]
            active_ids = list(executor.last_applied_frame_active_droplet_ids)
            positions = {}
            for droplet_id in active_ids:
                path = plan.droplet_trajectories.get(droplet_id, [])
                position = path[index] if index < len(path) else None
                positions[str(droplet_id)] = list(position) if position is not None else None
            record = {
                'format': 'droplogic-applied-frame', 'version': 1,
                'sequence': self._sequence, 'applied_at': executor.last_applied_frame_at,
                'execution_id': getattr(executor, 'execution_id', None),
                'frame_index': index, 'plan_ref': self._plan_ref,
                'matrix': matrix_to_data(executor.last_applied_frame_matrix),
                'active_droplet_ids': active_ids, 'positions': positions,
                'droplets': droplets,
                'stage_tracking_mode': executor.stage_tracking_mode,
                'stage_target_position': executor.last_stage_target_position,
                'position_semantics': 'Executor-applied prediction; not camera detection',
            }
            with (root / 'applied_frames.jsonl').open('a', encoding='utf-8') as handle:
                handle.write(json.dumps(record, separators=(',', ':'), allow_nan=False) + '\n')
                handle.flush()
            self._sequence += 1
