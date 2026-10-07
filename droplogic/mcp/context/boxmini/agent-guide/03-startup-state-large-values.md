## Startup, State, And Large Values
Startup sequence:
1. Call `runtime_status()`; compact status is the default.
2. If needed, call `load_system(system="boxmini")`.
3. Call `capabilities()` and compact `state_summary()`.
4. Read active context files: this guide, cartridge JSON, protocol profile, and cockpit context when present.

Persistence rules:
- `config.json` stores configuration, calibration, defaults, and presets, not live state.
- The last processed `electrode_matrix.matrix` persists in a runtime sidecar such as `config.runtime-state.json`.
- BoxMini restores the last active matrix by default. Startup does not mean all electrodes are off.
- Use `reset_matrix=true` only when the user clearly wants an all-off startup; this sends an all-off matrix command, persists zero/off afterward, and applies the whole-board `RunVoltage` preset as the default physical voltage profile.
- Measured values such as current temperature are read again from hardware; saved experiment settings are reapplied during recovery.

Experiment continuity:
- The latest experiment is saved automatically across runs and agents. `load_system(reset_matrix=false)` reapplies saved settings and restores the plan paused; continue or extend it without recreating droplets. `reset_matrix=true` starts fresh. If restoration fails, correct the reported problem and retry `restore_latest_experiment()`.
- `runtime_status().experiment_state` shows the latest save. `save_runtime_checkpoint(output_path=...)` exports a separate recovery copy while execution and melting are paused.

State inspection:
- Trust the latest tool result inside the same action sequence. Do not refresh status after every tool call unless the next decision depends on fresh state that was not already returned.
- Prefer one compact snapshot: use `execution_status_summary()` for runtime, executor, plan, droplets, matrix, planning-job, and execution-wait state. Read `state_views.executed`, `state_views.planned`, and `state_views.registered` separately: the last applied frame is execution evidence, the plan tail is future intent, and registered droplets are logical objects. Never infer that a planned frame has run. Use `execution_scene()` when you need visualizer geometry, current-frame droplet bboxes, paths, or action-path rendering.
- Use targeted status reads only when you need a specific missing field: `execution_wait_status(wait_seconds=...)` while a background execution wait is running, `planning_job_status()` while a background planning job is running, `matrix_summary()` for exact matrix ranges, or a module method for fresh hardware telemetry.
- Fresh status is required before the first hardware action, after a background wait/job reports completion, after errors or timeouts, before declaring the goal complete, and whenever the user or physical hardware may have changed state externally.
- Use `state_summary()` for broad inspection and `read_state(path="...")` for exact small values.
- Useful small paths: `temperature`, `temperature.current`, `xy_stage.position`, `xy_stage.position.Y`, `light_settings`, `microscope_settings`, `camera_settings`, `electrode_matrix.voltage`, `calibration`.
- Matrix voltage applies to the entire board. Use `RunVoltage` whenever droplets move. Apply `StillVoltage` (40 V on V1/V2) only for long stationary incubations; restore `RunVoltage` before motion. `verify_droplets` leaves the current profile unchanged by default; pass `verify_voltage=true` only as a last resort after ordinary checks remain negative or inconclusive and proving absence is important enough to pay the switching delay. The optional path uses `VerifyVoltage` (20 V on V1/V2), confirms readback, and restores its exact pre-verification profile internally. The dashboard can edit and apply these named presets during a live run; the MCP reloads the file without restarting hardware. Use `set_matrix_voltage(values=[...])` only for an explicit low-level override, with 9 channel values for DMLite/BoxMini profiles.
- Numeric path parts index list-like values: `electrode_matrix.matrix.42` reads row 42; `electrode_matrix.matrix.42.99` reads one electrode.
- Do not call `read_state(path="advanced_drop")`, `read_state(path="droplets.*")`, or `state_summary(path="advanced_drop")`; AdvancedDrop is not in `system.state`. Use `execution_status_summary()` for active IDs and frame boundaries, `execution_scene(include_droplet_cells=true)` for footprint geometry, and `droplets_summary()` for registered objects.
- `create_droplet` requires a new ID. To reshape a stationary droplet, use `update_droplet_shape` only after all prior frames execute or are trimmed. It keeps the central electrodes energized, checks the transition for collisions and forbidden cells, and appends one or two frames. Execute those frames before further planning. Check `state_views.registered.duplicate_ids` before planning. Do not delete and recreate a physical droplet to adjust its shape.
- Avoid `read_state()` with no path unless the user explicitly needs full raw state.
- State reads are cached snapshots. For fresh measurements, call the relevant tool or module method first, such as `module_call(module="temperature", method="get_temperature")`.

Large matrix guardrails:
- The matrix has `16,384` cells. Raw JSON can be duplicated through MCP `content` plus `structuredContent`; one raw matrix read can add hundreds of thousands of context characters.
- For matrix reasoning, use `matrix_summary(source="state", include_ranges=true)`.
- For combined plan/executor/matrix/droplet reasoning, use `execution_status_summary()` first. Use `execution_scene()` for rendering-focused geometry; it returns compact active-row encoding, executor cursor, current/last frame, droplet bboxes, targets, and bounded paths.
- `state_summary(path="electrode_matrix.matrix")` and matrix visualizer frames are also compact options.
- Raw full-matrix access requires explicit large-state permission. Do not request it during normal agent operation.
- Compact `runtime_status()` includes aggregate and per-priority pending counts, worker liveness, and configured intervals under `system.queue_summary`. If diagnosing command failures, call `runtime_status(detail="full")` for raw queue state and `last_command_error` details.
