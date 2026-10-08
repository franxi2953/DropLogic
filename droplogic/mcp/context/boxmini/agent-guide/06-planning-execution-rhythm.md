## Planning And Execution Rhythm

This shard owns the plan -> execute -> wait -> verify loop. Use `agent-guide/14-routing-collisions-recovery.md` for routing/collisions, shard 08 for extraction, `agent-guide/13-split-mix-merge-geometry.md` for split/mix/merge, and shard 09 for execution views.

## Harness And Waits

- When Harness orchestration tools are present, use `dashboard_wait_for_event` with the start result's exact `dashboard_operation.event_types` and `filter`. Arm it, end the turn, and inspect the terminal outcome on wakeup.
- Without Harness, use the MCP status tool and its returned wait interval. Do not infer completion from an earlier wait job or poll immediately in a loop.
- For an inline result, use its returned `wait_status`. For a background wait, call `execution_wait_status(wait_seconds=<recommended_wait_seconds>)` and repeat only when it returns `running=true`.

## Physical Segment Rhythm

1. Planning changes logical state only. Pool compatible low-risk operations until the next required observation or decision; never plan dependent work past that checkpoint.
2. Inspect the planning result: `ok`, `planning_success`, validation fields, frame count, targets, and endpoints. The result normally contains the plan summary; Do not call `plan_summary()` again unless evidence is missing, ambiguous, or explicitly requested.
3. Execute one bounded segment with `execute_segment_to_breakpoint`. Use the active execution view; view-specific behavior is defined in shard 09.
4. For ordinary plans, verify only at a required checkpoint: injection/extraction, a fault or recovery whose outcome affects the next action, or an explicit user request. Narrow-droplet transport is the exception: every checkpoint returned by `transport_checkpoint_schedule()` is mandatory, not optional. Then plan the next dependent segment.

- A simple square path may be planned as one bounded segment when no intermediate physical observation can change the remaining work.

## Long Transport Checkpoints

- Plan the protocol globally before extracting narrow droplets. Choose their next operations and staging positions first, keep them close to those positions, and minimize their total travel; do not create small droplets early and move them long distances later when reordering the protocol would avoid that movement.
- Never send a long transport of roughly `10` or more electrode steps as one
  unobserved movement for a droplet whose bounding box has `height == 1` or
  `width == 1`. Call `transport_checkpoint_schedule()` first. It selects only
  those narrow droplets by default, uses four travelled electrode steps between
  checks, and returns frame numbers, expected positions, and IDs to verify.
  Stable footprints with both dimensions greater than one are skipped unless
  `include_stable=true` is explicitly requested.
- Execute one returned checkpoint with
  `execute_segment_to_breakpoint(frame_number=...)`. After the segment stops,
  call `verify_droplets(frame_idx=..., droplet_ids=...)` before continuing to
  the next checkpoint. The executor is already at the last applied frame;
  never move a droplet back to its old origin just to verify it.
- Verify all selected movers at the stopped checkpoint with one
  `verify_droplets(verify_voltage=false)` call. The tool takes three fresh images
  per droplet, 500 ms apart, at the same position. It reports `true` if any
  frame detects presence and `false` only if all three miss. Do not make three
  MCP calls or change voltage as a routine retry. `null` is unknown/unverified,
  not missing.
- Before the first transport, verify the starting checkpoint once so recovery has a positively confirmed origin for each small droplet.
- For eligible `1x1`, `1xN`, or `Nx1` droplets with `false`, call `recover_transport_checkpoint()` once. It selects every failed droplet from that batch, trims only unexecuted frames, keeps passed droplets at their current confirmed sites, and appends one recovery hold frame at each failed droplet's own earlier verified position. Do not trim/correct each droplet manually.
- Execute only the returned `frame_number`, then call `verify_droplets(droplet_ids=<recovered_ids>)` once. Recovery is a hypothesis that must be checked: it sets recovered droplets to `null`, does not prove the liquid returned, and never rewinds executed history. If recovered, set nearer cardinal targets and replan, using returned `destination_positions` to preserve the remaining objective.
- If recovery is refused for stale/missing checkpoints, shape changes, or collisions, inspect the returned diagnosis and saved frames. If the liquid is not at its checkpoint, search between that region and the failed endpoint; correct positions only from visual evidence. In autonomous runs use bounded safe recovery/replacement attempts before requesting an unscheduled handoff.
- A checkpoint is a recovery boundary, not proof that the final destination is
  correct. Continue only after the listed droplets are present or an explicit
  supervised recovery has established a new position.

## Safety And Lifecycle

- A clean user-requested initialization is one call: `load_system(system="boxmini", reset_matrix=true)` when no system is loaded, or `restart_system(system="boxmini", reset_matrix=true)` when it is loaded. Do not add `emergency_stop` or `clear_droplet_state` afterward.
- Reserve `emergency_stop` for an explicit emergency or an MCP fault result that recommends it.
- `start_plan` starts at frame `0`; never use it to continue a partial run. Use `resume_plan` only for an already inspected partial plan or explicit recovery. If a call would restart from frame 0, stop and inspect state.
- `current_frame` is the next frame to execute; `executor_status.last_frame.index` is the last physical frame sent.
- `start_plan`, `resume_plan`, and `execute_segment_to_breakpoint` reject failed plans by default. Never execute `ok=false`, `planning_success=false`, `primitive_validation.ok=false`, or `result=null`.
- `pause_timeline` records a harness idle interval; `pause_plan` affects hardware execution. Resume the timeline before a new active work block when its status is paused and the system is loaded.
- `cancel_execution_wait()` cancels only the wait job. Use `pause_plan()` or `stop_plan()` to affect hardware. `cancel_planning_job()` requests cooperative cancellation.

## Batching And Recovery

- `plan_move` rejects a route whose actual Manhattan travel is long (roughly
  `10` or more electrode steps) when the affected droplet is one-electrode
  wide in either dimension: `1x1`, `1xN`, or `Nx1`. The rejection applies to
  that droplet only and leaves the plan rolled back. Treat the returned IDs,
  distance, and dimensions as a required safety diagnosis.
- The normal recovery is to route that droplet in short cardinal segments:
  call `transport_checkpoint_schedule`, execute one checkpoint, verify the
  listed droplet, and continue from the last confirmed frame. Do not bypass
  this gate casually. `force_long_move` defaults to `false` and is a last-resort,
  operator-approved override for `plan_move`; it never replaces the checkpoint
  schedule or per-checkpoint visual verification. Its result carries a warning.

- Keep physical movement batches at `5-10` active droplets, preferring `5` for dense, crossing, or large-footprint layouts. Follow target-validation warnings instead of overriding them.
- For a large coordinated move within that batch limit, use `plan_move(planning_timeout=1200, background=true)`, then wait on `planning_job_status()` at its returned interval. Split larger requests into executed batches instead of increasing the timeout.
- Do not put labels, checkpoints, notes, or other metadata in `plan_move(options=...)`; unknown options are ignored and reported.
- Leave `remove_duplicate_frames=false` during normal hardware operation. Use it only for explicit duplicate-frame debugging after inspecting the resulting plan.
- Keep the normal frame delay at its configured default; omit `frame_delay` unless the user explicitly requests another speed.
- If visual validation fails, preserve the liquid and logical identity, mark it unvalidated, and make a bounded corrective attempt. Never silently count it as validated.
- If a long call times out and later tools report `No system loaded`, assume the MCP process may have restarted. Reload only after physical safety is established, compare the saved checkpoint with current evidence, and reconstruct only for entries supported by that comparison; warn before using an uncertain reconstruction.

## Planning Primitives

- Use `plan_activation_frame(event_type="activation")` only for droplets already active in the latest plan frame; its `event_data.droplet_ids` is metadata and cannot reactivate inactive droplets.
- Use `plan_move(...)` after `update_droplet_target(s)`. Use `trim_plan_tail(keep_frames=N)` only for unexecuted planned frames.
- Use `plan_reservoir_extraction(...)`, `plan_isometric_split(...)`, `plan_mix(...)`, and `plan_merge(...)` for their named operations, then load their dedicated shard before reasoning about parameters.
- These tools update the logical plan only. Inspect their result before execution and do not use a plan as physical completion evidence.
