## Planning And Execution Rhythm

This shard owns the plan -> execute -> wait -> verify loop. Use `agent-guide/14-routing-collisions-recovery.md` for routing/collisions and recovery, shard 08 for extraction, `agent-guide/13-split-mix-merge-geometry.md` for split/mix/merge, and shard 09 for execution views. Imaging and verification details are canonical in shard 10.

## Harness And Waits

- When Harness orchestration tools are present, use `dashboard_wait_for_event` with the start result's exact `dashboard_operation.event_types` and `filter`. Arm it, end the turn, and inspect the terminal outcome on wakeup.
- Without Harness, use the MCP status tool and its returned wait interval. Do not infer completion from an earlier wait job or poll immediately in a loop. For an inline result use its `wait_status`; for a background wait call `execution_wait_status(wait_seconds=<recommended_wait_seconds>)` and repeat only when it returns `running=true`.

## Physical Segment Rhythm

1. Planning changes logical state only. Pool compatible low-risk operations until the next required observation or decision; never plan dependent work past that checkpoint.
2. Inspect `ok`, `planning_success`, validation fields, frame count, targets, and endpoints. The result normally contains the plan summary; Do not call `plan_summary()` again unless evidence is missing, ambiguous, or explicitly requested.
3. Execute one bounded segment with `execute_segment_to_breakpoint`, using the active execution view (see shard 09).
4. For ordinary plans, verify only at a required checkpoint: injection/extraction, a fault or recovery that affects the next action, or an explicit user request. Narrow-droplet transport is the exception: every checkpoint returned by `transport_checkpoint_schedule()` is mandatory, not optional. Then plan the next dependent segment. A simple square path may be planned as one bounded segment when no intermediate observation can change the remaining work.

## Long Transport Checkpoints

- Plan the protocol globally before extracting narrow droplets. Choose their next operations and staging positions first, keep them close to those positions, and minimize their total travel; do not create small droplets early and move them long distances later when reordering the protocol would avoid that movement.
- Never send a long transport of roughly `10` or more electrode steps as one unobserved movement for a droplet whose bounding box has `height == 1` or `width == 1`. Call `transport_checkpoint_schedule()` first. By default it selects only these narrow droplets, uses four travelled electrode steps between checks, and returns frame numbers, expected positions, and IDs; stable footprints with both dimensions greater than one are skipped unless `include_stable=true`.
- Verify the starting checkpoint once before transport so recovery has a positively confirmed origin. For each returned frame, call `execute_segment_to_breakpoint(frame_number=...)`, then verify all selected movers with one `verify_droplets(frame_idx=..., droplet_ids=..., verify_voltage=false)` call. The executor is already at the last applied frame; never return to the old origin just to verify. Verification takes three fresh frames internally (500 ms apart); `null` is unknown/unverified, not missing. See shard 10 for detector and voltage rules.
- For eligible `1x1`, `1xN`, or `Nx1` droplets with `false`, call `recover_transport_checkpoint()` once. It trims only unexecuted frames, keeps passing droplets at confirmed sites, and appends one hold frame at each failed droplet's earlier verified position; do not trim/correct IDs manually. Execute its returned `frame_number`, verify `recovered_ids` once, and replan nearer cardinal targets using `destination_positions`. Recovery is a hypothesis: it sets recovered droplets to `null`, does not prove liquid returned, and never rewinds executed history.
- If recovery is refused for stale/missing checkpoints, shape changes, or collisions, inspect the diagnosis and saved frames. Search only from the confirmed region toward the failed endpoint and correct positions from visual evidence. In autonomous runs use bounded safe recovery/replacement attempts before requesting an unscheduled handoff. A checkpoint is a recovery boundary, not proof of the final destination; continue only after listed droplets are present or supervised recovery establishes a new position. Detailed mixed-result handling is in shard 14.

## Safety And Lifecycle

- A clean user-requested initialization is one call: `load_system(system="boxmini", reset_matrix=true)` when no system is loaded, or `restart_system(system="boxmini", reset_matrix=true)` when it is loaded. Do not add `emergency_stop` or `clear_droplet_state` afterward. Reserve `emergency_stop` for an explicit emergency or an MCP fault result that recommends it.
- `start_plan` starts at frame `0`; never use it to continue a partial run. Use `resume_plan` only for an inspected partial plan or explicit recovery. If a call would restart from frame 0, stop and inspect state. `current_frame` is the next frame; `executor_status.last_frame.index` is the last physical frame sent.
- `start_plan`, `resume_plan`, and `execute_segment_to_breakpoint` reject failed plans by default. Never execute `ok=false`, `planning_success=false`, `primitive_validation.ok=false`, or `result=null`.
- `pause_timeline` records a Harness idle interval; `pause_plan` affects hardware execution. Resume the timeline before a new active work block when paused and the system is loaded. `cancel_execution_wait()` cancels only a wait job; use `pause_plan()` or `stop_plan()` to affect hardware, and `cancel_planning_job()` for cooperative planning cancellation.

## Batching And Recovery

- `plan_move` rejects a route whose actual Manhattan travel is roughly `10` or more electrode steps when the affected droplet is one-electrode wide in either dimension (`1x1`, `1xN`, or `Nx1`). The rejection applies to that droplet only and leaves the plan rolled back; treat returned IDs, distance, and dimensions as the safety diagnosis.
- Route rejected narrow droplets in short cardinal segments with `transport_checkpoint_schedule`; execute and verify each checkpoint. `force_long_move` defaults to `false` and is a last-resort, operator-approved override only; it never replaces the checkpoint schedule or per-checkpoint visual verification.
- Keep physical movement batches at `5-10` active droplets, preferring `5` for dense, crossing, or large-footprint layouts. Follow target-validation warnings. For a large coordinated move within that limit use `plan_move(planning_timeout=1200, background=true)`, then wait on `planning_job_status()` at the returned interval; split larger requests into executed batches.
- Do not put labels, checkpoints, notes, or metadata in `plan_move(options=...)`; unknown options are ignored and reported. Leave `remove_duplicate_frames=false` unless explicitly debugging duplicate frames after inspecting the plan. Omit `frame_delay` unless the user requests another speed.
- If visual validation fails, preserve the liquid and logical identity, mark it unvalidated, and make a bounded corrective attempt; never silently count it as validated. If a long call times out and later tools report `No system loaded`, assume the MCP may have restarted. Reload only after physical safety is established, compare the saved checkpoint with current evidence, reconstruct only for entries supported by that comparison, and warn before using an uncertain reconstruction.

## Planning Primitives

- Use `plan_activation_frame(event_type="activation")` only for droplets already active in the latest plan frame; `event_data.droplet_ids` is metadata and cannot reactivate inactive droplets.
- Use `plan_move(...)` after `update_droplet_target(s)` and `trim_plan_tail(keep_frames=N)` only for unexecuted planned frames. Use `plan_reservoir_extraction(...)`, `plan_isometric_split(...)`, `plan_mix(...)`, and `plan_merge(...)` for named operations, then load their dedicated shard. These tools update logical plan only; inspect results before execution and never use a plan as physical completion evidence.
