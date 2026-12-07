import gzip
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import numpy as np
from droplogic.mcp.execution_trace import AppliedFrameRecorder
from droplogic.utils.advanced_drop.common import Droplet, DropletPlan


class AppliedFrameRecorderTests(unittest.TestCase):
    def test_exact_applied_positions_and_matrix_survive_plan_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            runtime = SimpleNamespace(capture_root=temp)
            droplet = Droplet(id=1, shape={(0,0)}, origin_corner=(2,3), target_corner=(2,4))
            frames = [np.zeros((8,8),dtype=int) for _ in range(2)]
            frames[0][2,3] = 1; frames[1][2,4] = 1
            plan = DropletPlan(events=[],planning_success=True,conflicts_resolved=[],targets_reached={1:True},frames=frames,frame_count=2,droplet_trajectories={1:[(2,3),(2,4)]},active_droplets_per_frame=[[1],[1]])
            executor = SimpleNamespace(last_applied_frame_plan=plan,last_applied_frame_index=0,last_applied_frame_matrix=frames[0],last_applied_frame_at=1.0,last_applied_frame_droplets=[droplet],last_applied_frame_active_droplet_ids=[1],stage_tracking_mode='fixed_stage',last_stage_target_position={'X':1,'Y':2,'Z':3})
            callbacks=[]; recorder=AppliedFrameRecorder(runtime,executor,callbacks.append)
            recorder({'frame_index':0})
            executor.last_applied_frame_index=1;executor.last_applied_frame_matrix=frames[1];executor.last_applied_frame_at=2.0
            recorder({'frame_index':1})
            # The planner can replace a plan with another of the same length.
            changed = DropletPlan(events=[],planning_success=True,conflicts_resolved=[],targets_reached={1:True},frames=frames,frame_count=2,droplet_trajectories={1:[(4,3),(4,4)]},active_droplets_per_frame=[[1],[1]])
            executor.last_applied_frame_plan=changed;executor.last_applied_frame_matrix=np.zeros((8,8),dtype=int);executor.last_applied_frame_matrix[4,4]=1;executor.last_applied_frame_at=3.0
            recorder({'frame_index':1})
            root=Path(temp)/'execution_trace';records=[json.loads(s) for s in (root/'applied_frames.jsonl').read_text().splitlines()]
            self.assertEqual([r['sequence'] for r in records],[0,1,2])
            self.assertEqual([r['positions']['1'] for r in records],[[2,3],[2,4],[4,4]])
            self.assertEqual(records[2]['matrix']['cells'],[[4,4,1]])
            self.assertEqual(records[0]['plan_ref'],records[1]['plan_ref']);self.assertNotEqual(records[1]['plan_ref'],records[2]['plan_ref'])
            self.assertEqual(len(callbacks),3)
            old=json.load(gzip.open(root/records[0]['plan_ref'],'rt'));self.assertEqual(old['droplet_trajectories']['1'],[[2,3],[2,4]])
            runtime.capture_root=str(Path(temp)/'next-run');recorder({'frame_index':1})
            fresh=json.loads((Path(runtime.capture_root)/'execution_trace/applied_frames.jsonl').read_text());self.assertEqual(fresh['sequence'],0);self.assertTrue((Path(runtime.capture_root)/'execution_trace'/fresh['plan_ref']).exists())
