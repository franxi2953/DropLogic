## Startup, State, And Large Values

This shard defines startup and state inspection. It does not define machine configuration or cartridge geometry; use `04-calibration-geometry.md` and `cartridge.default.json` for those.

## Startup

1. Call `runtime_status()`; compact status is the default.
2. If no system is loaded, call `load_system(system="boxmini")`.
3. Read `capabilities()` and a compact `state_summary()` when the available tools or state shape is unknown.
4. Read the stable guide, cartridge JSON, selected protocol profile, and Dashboard supplement when present.

## Persistence Boundaries

- The selected `config.json` is the source for configuration, calibration, defaults, and presets. It is not the live experiment state and must not be used as a runtime journal.
- The live runtime uses one atomic `droplogic-runtime-state` v2 envelope associated with the selected config. `physical.electrode_matrix` stores the persisted matrix; `application.experiment` stores the plan, droplets, executor, hardware settings, view, and related experiment snapshot. The automatic writer coalesces updates and replaces the envelope atomically, so do not edit or partially copy this file.
- The envelope is normally a `config.runtime-state.json` sidecar, or a generated file under the configured runtime destination. Do not infer or hardcode its path: inspect `experiment_state` or runtime status and use the MCP persistence tools. New application snapshots are encoded as `gzip+base64` when written and decoded by the runtime; older unencoded snapshots remain readable during migration.
- Legacy `config.experiment.json.gz` checkpoints are read only for migration/backward compatibility when no unified snapshot exists. Explicit `save_runtime_checkpoint(...)` exports remain separate compressed checkpoints; restore them with `restore_runtime_checkpoint(...)`.
- A normal startup may restore the latest active matrix and paused experiment. Startup does not imply an all-off matrix.
- Use `reset_matrix=true` only when the user explicitly requests an all-off fresh start. A successful reset starts a new experiment; do not follow it with `clear_droplet_state()` or `emergency_stop()`.
- Measured readings, such as current temperature, must be read from hardware. Restoration may reapply saved settings, but it must not treat saved measurements as current readings.
- If restoration fails, stop dependent work, inspect the reported error and current physical state, then retry `restore_latest_experiment()` only after the cause is corrected.

## State Evidence

- Trust the latest tool result within the same action sequence. Refresh only when the next decision needs a value that was not returned or when an external/hardware change may have occurred.
- Prefer one compact `execution_status_summary()` for runtime, executor, plan, droplets, matrix, planning jobs, and execution waits. Treat `state_views.executed` as physical evidence, `state_views.planned` as future intent, and `state_views.registered` as logical records. A planned frame has not run.
- Use `execution_scene()` for compact visualizer geometry, current-frame droplet boxes, targets, paths, and action-path rendering.
- Use targeted reads only for missing details: `execution_wait_status(...)`, `planning_job_status()`, `matrix_summary(...)`, or a module status method for fresh telemetry.
- Fresh status is required before the first hardware action, after a background job/wait, after an error or timeout, before completion, and whenever the operator or hardware may have changed state.
- Use `state_summary()` for broad inspection and `read_state(path="...")` for one small value. Do not read `advanced_drop` or `droplets.*` through `system.state`; use the dedicated execution and droplet tools.
- Useful small paths include `temperature`, `temperature.current`, `xy_stage.position`, `light_settings`, `microscope_settings`, `camera_settings`, `electrode_matrix.voltage`, and `calibration`. Use `set_matrix_voltage(values=[...])` for the complete configured voltage profile; do not write raw matrix state.
- Numeric path parts index list-like values, for example `electrode_matrix.matrix.42.99` for one cell. Avoid `read_state()` with no path unless the user explicitly needs raw state.
- State reads are snapshots. For a fresh measurement, call the relevant tool or module method first.

## Matrix And Payload Limits

- BoxMini has `16,384` matrix cells. A raw matrix read can be duplicated through MCP `content` and `structuredContent` and add hundreds of thousands of context characters.
- For matrix reasoning, use `matrix_summary(source="state", include_ranges=true)` or a matrix visualizer frame.
- For combined plan/executor/matrix/droplet reasoning, use `execution_status_summary()` first and `execution_scene()` for rendering-focused geometry.
- Raw full-matrix access requires explicit large-state permission and is not a normal agent operation.
- `runtime_status()` includes aggregate queue counts and worker liveness. Use `runtime_status(detail="full")` only for command-error diagnostics.
