import threading
from types import SimpleNamespace
from unittest.mock import Mock

from droplogic.utils.advanced_drop.plan_executor import PlanExecutor


def make_executor(trajectories):
    executor = PlanExecutor.__new__(PlanExecutor)
    executor.system = SimpleNamespace()
    executor.executor_thread = None
    executor.state = SimpleNamespace(is_executing=False)
    executor.stop_event = threading.Event()
    executor.keyboard_thread = None
    executor.keyboard_stop_event = threading.Event()
    executor.visualizer = None
    executor._executor_synced_matrix_recorder = None
    executor._executor_synced_streamer_recorder = None
    executor.stage_tracking_mode = "follow_droplets"
    executor.breakpoint_reached = threading.Event()
    executor.manual_stage_target = None
    executor.manual_stage_target_expires_at = None
    executor.execution_lock = threading.RLock()
    executor.current_plan = SimpleNamespace(droplet_trajectories=trajectories)
    executor._move_stage_to_target = Mock()
    return executor


def test_follow_droplets_keeps_current_field_when_active_droplets_do_not_move():
    executor = make_executor({
        1: [(3, 3), (3, 3)],
        2: [(7, 7), (7, 7)],
    })

    executor._handle_stage_movements(
        frame_idx=1,
        active_droplets=[SimpleNamespace(id=1), SimpleNamespace(id=2)],
    )

    executor._move_stage_to_target.assert_not_called()


def test_follow_droplets_does_not_select_first_droplet_on_initial_static_frame():
    executor = make_executor({
        1: [(3, 3)],
        2: [(7, 7)],
    })

    executor._handle_stage_movements(
        frame_idx=0,
        active_droplets=[SimpleNamespace(id=1), SimpleNamespace(id=2)],
    )

    executor._move_stage_to_target.assert_not_called()
