"""Tool audiences, also published in MCP Tool._meta for harness discovery."""

EXPOSURE_META_KEY = "droplogic/exposure"
UI_TOOLS = frozenset({
    "bring_visualizer_to_front", "start_visualizer", "stop_visualizer",
    "prepare_visualizers", "visualizer_status", "calibration_stage_jog",
    "calibration_stage_move_to_target", "calibration_stage_set_speed",
    "calibration_stage_position", "dashboard_scene", "select_guide_context",
    "configure_run_output",
})
DEBUG_TOOLS = frozenset({
    "capabilities", "system_call", "set_system_state", "list_advanced_drop_methods",
    "advanced_drop_call", "start_advanced_drop_call", "advanced_drop_job_status",
    "cancel_advanced_drop_job", "read_large_state",
})


def tool_exposure(name: str) -> dict:
    kind = "ui" if name in UI_TOOLS else "debug" if name in DEBUG_TOOLS else "harness"
    return {"harness": kind == "harness", "kind": kind}
