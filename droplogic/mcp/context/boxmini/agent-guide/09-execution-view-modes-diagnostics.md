## Execution View Modes And Diagnostics

This shard owns the execution view and diagnostics. Visualizer lifecycle belongs to shard 05; image/verification rules belong to shard 10.

## View Policy

- Default execution view is `follow_droplets` with microscope brightfield. If a previous step used `whole_chip_camera` and no persistent whole-cartridge request is active, explicitly restore `follow_droplets`.
- Use `execute_segment_to_breakpoint(execution_view_mode="whole_chip_camera", verify_positions=false)` or `set_execution_view_mode(mode="whole_chip_camera")` only for an explicit whole-cartridge request or a fixed-view protocol segment.
- Whole-chip execution applies the current `config.json.presets.imaging.whole_chip_camera` preset, uses the fixed stage view, and disables droplet-follow tracking. Do not compute stage coordinates from calibration.
- `whole_chip_camera` and `follow_droplets` are mutually exclusive. Do not switch streamer or stage while a segment is running.
- In fixed-stage execution keep `verify_positions=false`; executor verification moves the stage and changes imaging.

## Diagnostics

- If execution returns `started_wait=false` or `reason="execution_view_not_ready"`, do not restart hardware. Inspect the view and retry after correcting it.
- In `whole_chip_camera`, the stage and camera/light preset should not change frame by frame. If the view is black, frames are slow, or the stage moves unexpectedly, pause/stop and inspect diagnostics.
- If the stage moves but the matrix visualizer or physical matrix does not update, pause/stop and inspect `executor_status`, `runtime_status(detail="full")`, `matrix_summary(source="state")`, and `visualizer_status`.
- Empty queues mean no pending commands, not success. Check `executor_status.last_frame` and `runtime_status(detail="full").system.queues.*.last_command_error`.
- A transient matrix write retry is reported in `executor_status.last_frame.matrix_queue_wait.successful_attempt`; report it. If all attempts fail, stop and diagnose before retrying.
- Do not verify every frame. Use the checkpoint policy in shard 06 and the supported vision rules in shard 10.
