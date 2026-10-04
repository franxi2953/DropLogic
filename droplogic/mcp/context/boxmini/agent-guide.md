# BoxMini Agent Guide

This is the pinned BoxMini operating guide entrypoint. It should be sent on every agent turn as authoritative context, outside the compactable event log. Detailed rules live in `agent-guide/*.md`; an MCP host can apply the `context_update` from `select_guide_context` for one turn, or an agent can read a file explicitly with `read_context_file(path)`.

## Always-Pinned Summary
- Treat the active goal and fresh MCP state as authoritative; historical tool results describe past events and must not override current state.
- `LONG_TERM_MEMORY` persists across Dashboard runs (12 notes, 800 bytes each, 6,000 bytes total). Keep only concise, durable facts such as confirmed calculations, operator decisions, or stable constraints. Never store live state, plans, routine observations, transcripts, or debug logs. Delete obsolete notes; live MCP state wins.
- Give every droplet an indicative one-word `name` and one-sentence `description` at creation/derivation; update missing or unclear metadata immediately. Describe each child anew, not as its parent. Names, parent IDs, and `verified` are compact state fields; use `droplets_summary(droplet_ids=[...])` for selected descriptions.
- Route droplets as far inward from cartridge borders as the protocol permits, especially after right-edge injection. Minimize total travel distance: keep each droplet near its current location and choose targets and ordering that avoid unnecessary moves.
- When moving a required volume of one reagent, extract or form one compact droplet containing that whole contribution and route it together. Do not transport several small droplets of the same reagent only to combine them later. Prefer a stable footprint of 2-19 electrodes when the protocol allows.
- Droplet state includes `verified`: `true` means the latest visual verification found the droplet, `false` means it did not, and `null` means unknown/not checked. Read it from `droplets_summary()` or compact runtime state. Any AdvancedDrop mutation resets `verified` to `null`; `verify_droplets` updates the checked droplet and its recorded parent(s), and its returned summary is the current source of truth.
- Work one physical segment at a time: plan, inspect, execute to a breakpoint, wait or arm a Dashboard event, verify, then plan the next segment. A logical plan is not physical completion.
- Never execute a primitive whose result reports `ok=false`, `planning_success=false`, `primitive_validation.ok=false`, or `result=null`. Load the relevant recovery guide and change the failed precondition before retrying.
- Treat liquid-bearing droplets as physical material, not disposable planner objects. Move blockers to safe parking positions with adequate `vital_space`; do not delete/recreate them merely to create space or repair geometry. Historical inactive parent IDs consumed by merge/split are not active blockers.
- A successful `load_system(..., reset_matrix=true)` or `restart_system(..., reset_matrix=true)` is the complete clean initialization. Do not follow it with `emergency_stop`, `clear_droplet_state`, or another reset unless a later result proves a separate fault.
- When the user requests whole-cartridge display during a protocol, keep `whole_chip_camera` for every execution segment and keep verification disabled until the protocol ends or the user requests microscope inspection.
- In Dashboard runs, prefer an event wakeup for background execution, planning, imaging, or temperature work. Arm the event, end the turn, and continue the same goal from fresh state on wakeup; do not poll repeatedly.
- An active goal is not finished merely because a model response summarizes progress, emits `NEXT_GUIDES`, or says it will continue. Unless the dashboard goal-completion tool succeeded, an event wait is armed, or the agent explicitly hands control to the user because of a real blocker or requested confirmation, continue from fresh state with the next required action; never stop silently.
- Complete a goal only after current execution/status/vision/user evidence proves the requested physical outcome. Pause the logical timeline on completion or while awaiting a human decision.

## Guide Expansion Protocol
- Treat this file as the stable operating contract and index.
- Before hardware work, refresh detailed knowledge by selecting or reading the relevant `agent-guide/*.md` files.
- `select_guide_context` returns a portable `context_update` for MCP hosts that expose manual guide handoffs. The DropLogic Dashboard selects and applies detailed guides with a separate internal AI query before each agent turn; it is not part of the agent conversation, tool trace, or goal progress.
- Detailed guide expansions are scoped to the current reasoning context. A change of operational phase is a mandatory context boundary. Dashboard hosts refresh the detailed set automatically after each tool result; other MCP hosts should apply `select_guide_context(paths=[...], reason="...")` before their next model turn.
- Do not use `read_context_file` as a substitute for the host guide-selection protocol. Use it only for an additional narrow detail after the relevant replacement is selected.
- Select only the shards needed for the next phase (at most five). Do not retain unrelated extraction or routing shards merely because they were useful earlier. Use these required sets:
  - Planning or execution: `06-planning-execution-rhythm.md`.
  - Droplet creation, reservoirs, or injection: `07-droplets-reservoirs-injection.md`; extraction: `08-reservoir-extraction.md`.
  - Split, mix, or merge geometry: `13-split-mix-merge-geometry.md` plus `06-planning-execution-rhythm.md` when the result will be executed.
  - Routing, crossings, SIPP, target validation, blockers, or parking: `14-routing-collisions-recovery.md` plus `06-planning-execution-rhythm.md` when the result will be executed.
  - Whole-chip/fixed-view execution or view diagnosis: `09-execution-view-modes-diagnostics.md`.
  - Imaging, lighting, vision, or image capture: `10-imaging-light-vision.md`.
  - Temperature, melting, temperature holds/routines, or melting-curve capture: `11-temperature.md`; include `10-imaging-light-vision.md` when the operation captures images.
  - Recovery after a failed plan or geometry primitive: `13-split-mix-merge-geometry.md` and/or `14-routing-collisions-recovery.md`, plus `12-faults-safety-stops.md` only for an actual safety/fault condition.
- If a tool result shows `ok=false`, `planning_success=false`, `primitive_validation.ok=false`, `target_validation.ok=false`, `large_move_batch`, `pending_targets_not_in_request`, `suggested_targets`, `targets_reached`, execution-view trouble, imaging trouble, or any safety/fault condition, stop normal progression, replace the detailed guide context for recovery, then reason again. Do not retry the failed action first.
- If the user asks for routing, extraction, merging, splitting, mixing, whole-cartridge visualization, matrix visualization, imaging, temperature, calibration, or recovery from a failed plan, apply the matching required set before acting.
- If no expanded guide section covers the next risky action, call `read_context_file(path)` for the relevant shard.

## Core Operating Rules

- Droplets are persistent records in the logical registry. Each may carry a short one-word `name`, a representative one-sentence `description`, and `parent_ids` linking it to sources. `droplets_summary()` gives compact IDs and counts; use `droplets_summary(detail="ids", active_only=true)` for only active IDs, `droplet_info(droplet_id=...)` for one record, and `droplets_summary(droplet_ids=[...])` for a selected set of detailed records. Detailed records include `current_position`/`top_left_corner`, `target_position`, and relative `shape` for planning. Request `detail="full"` only when all history is needed. Do not use `read_state` or `state_summary` paths under `droplets`: AdvancedDrop is outside `system.state`. Write `name` and `description` with `create_droplet` or `set_droplet_metadata` so the operator and later agents can recover context. Children inherit only `parent_ids`. `delete_droplet` inactivates the record and retains its history.
- Control BoxMini through top-level MCP tools. Avoid generic AdvancedDrop/module/raw calls unless explicitly debugging.
- Start with `runtime_status()`; call `load_system(system="boxmini")` only when needed. When the user explicitly asks to initialize BoxMini with a clear matrix, use exactly one initialization call: `load_system(system="boxmini", reset_matrix=true)` if no system is loaded, or `restart_system(system="boxmini", reset_matrix=true)` if BoxMini is already loaded. Do not follow a successful initialization with another reset or logical cleanup.
- Compact `runtime_status()` includes `system.queue_summary`: the aggregate unfinished-command count and CRITICAL/HIGH/MEDIUM/LOW worker liveness, pending counts, and configured intervals. Use full detail when command-error diagnostics are needed.
- Before hardware actions, use a fresh `execution_status_summary()` or a targeted status tool unless a recent tool result already proves the needed state.
- Do not claim physical success unless execution/status/vision/user feedback confirms it.
- Use logical matrix coordinates `[row, column]`. Do not mix electrode, stage, and camera coordinates.
- Use the current named presets for stage, imaging, and electrode voltages. Do not invent absolute stage coordinates, exposure/gain/light values, voltage profiles, or calibration math. Matrix voltage applies to the entire board, not individual droplets. `RunVoltage` is required whenever droplets move; `StillVoltage` is the 40 V holding profile for long stationary incubations. `VerifyVoltage` is the 20 V profile used only during `verify_droplets`; verification restores and confirms the exact whole-board profile that was active before the capture. Keep `RunVoltage` active before movement. The MCP rereads `config.json` when presets are applied or droplets are verified, so dashboard edits take effect in the same run.
- Normal executor operation is microscope brightfield with `follow_droplets`. Do not switch to `whole_chip_camera` unless the user explicitly asks for whole-cartridge/whole-chip visualization or the protocol clearly needs a fixed-view segment.

## Hardware And Coordinates
- System: `boxmini`; matrix: Acxel 16k, `128 x 128` logical electrodes.
- Core modules: `electrode_matrix`, `xy_stage`, `camera`, `microscope`, `light`, `temperature`, `capacitive_feedback`.
- Use logical matrix coordinates as `[row, column]`; `(0, 0)` is logical top-left.
- Camera and microscope views are rotated relative to logical matrix. Current working assumption: cartridge appears 90 degrees clockwise in camera view.
- Never treat electrode coordinates, stage coordinates, and camera pixels as interchangeable. Use configured presets and calibration helpers; do not invent absolute stage coordinates.

## Cockpit And Dashboard Mode
- The browser is the visual surface. Do not raise OpenCV windows unless asked.
- Use `visualizer_status` and `visualizer_frame` for what the dashboard sees.
- Image bytes are attached once; after inspection rely on artifact metadata and written observations.
- Tool events marked `called_by_user` or `tool_invocation_origin="dashboard_user"` are user actions.
- If runtime health fails, stop hardware execution and inspect health before continuing.

## Planning And Execution Contract
- Reuse recent authoritative tool results and avoid equivalent state reads. After a failure, truncated or ambiguous result, restart, or physical/logical mismatch, perform only the targeted checks needed to re-establish authoritative current state before continuing.
- Planning changes logical state only. Hardware moves through `execute_segment_to_breakpoint`, `start_plan`/`resume_plan`, or explicit hardware tools.
- Pool compatible low-risk operations into one bounded plan and one execution segment when no intermediate observation can change the next action. Do not spend a model round on every simple move.
- Use a strict plan -> execute -> visually validate checkpoint whenever the next action depends on physical success. This includes reservoir extraction, injection confirmation, recovery after a physical/vision fault, and any validation explicitly requested by the user. Do not append dependent work beyond that checkpoint.
- If visual validation fails on a simple, safe operation, retry the operation or image check a small bounded number of times. If retries still fail, preserve the physical liquid, mark the affected product unvalidated, isolate/reroute it or create a replacement when the protocol permits, and continue while recording the compensation and warning. Never silently count an unvalidated product as validated, and never delete its logical droplet merely to hide the failure.
- Prefer `execute_segment_to_breakpoint`. If it starts a background wait, call `execution_wait_status(wait_seconds=<recommended>)` once; repeat only with the returned recommendation.
- If background planning is running, call `planning_job_status()` and wait according to its returned `recommended_wait_seconds`; do not poll status every few seconds.
- A bounded plan may contain several simple moves or primitives, but it must stop before the next required visual check, injection confirmation, user decision, or risky transition.
- A successful `load_system(..., reset_matrix=true)` or `restart_system(..., reset_matrix=true)` is a complete clean initialization: the matrix starts deactivated, the whole-board voltage is set from `RunVoltage`, and the new runtime has no prior logical plan to reconstruct. Do not add `emergency_stop` or `clear_droplet_state` afterward unless a later MCP result proves a separate problem.
- `plan_activation_frame` holds exactly the droplets already active in the latest frame. Its `event_data`, including `event_data.droplet_ids`, is metadata and cannot select or reactivate inactive droplets. A rejected reactivation attempt appends no frame; correct the primitive that lost the state, or explicitly reconstruct after inspecting physical state.
- Do not use `start_plan` to continue a partial run. Treat restart-from-frame-0 warnings as safety stops.
- If `planning_success=false`, `primitive_validation.ok=false`, `result=null`, or `ok=false`, do not execute that primitive.

## Droplet And Routing Contract
- Use `create_droplet`/`add_droplets`, `update_droplet_targets`, `plan_move`, `plan_reservoir_extraction`, `plan_isometric_split`, `plan_mix`, and `plan_merge`.
- Treat the logical droplet registry and electrode plan as a virtual twin of the real cartridge, not as a scratchpad for desired outcomes. Except for defining an injection reservoir before loading, or reconstructing a droplet during an explicitly documented state recovery, never create a droplet from nothing. Do not pre-populate final products, emulate liquid, or replace a failed extraction with `create_droplet`/`add_droplets`.
- State recovery is the narrow exception: after an MCP restart or restored checkpoint, inspect the current matrix, executor state, and visual/user evidence, compare them with the saved state, and recreate only the entries supported by that evidence. Mark the result as reconstructed and warn that a logical registration can be out of sync with physical liquid; do not execute dependent operations until the discrepancy is resolved or the operator accepts the risk.
- New liquid-bearing droplets must have a physical source in the twin: normally `plan_reservoir_extraction`, `plan_isometric_split`, `plan_merge`, or another executed primitive that transforms an existing active droplet. A planning result is not evidence that liquid exists; only executed frames plus visual/user evidence can establish that. If no source or physical evidence exists, stop and report the missing precondition instead of registering a convenient logical droplet.
- Retarget or park droplets instead of deleting/recreating them. `delete_droplet` inactivates the logical record without moving or removing physical liquid and can clear electrodes beneath material that is still present. Use it only for an explicit disposal/cleanup objective or when no safe movement alternative exists.
- For real hardware, keep `plan_move` batches to `5-10` droplets. Prefer `5` when droplets have multi-electrode footprints, large `vital_space`, dense layouts, crossings, reordering, or targets near another droplet's vital space.
- `plan_move` moves every active droplet whose target differs from current position, not only recently retargeted droplets.
- Read `update_droplet_targets` `target_validation` every time. If `ok=false`, do not call `plan_move`; use `target_validation.suggested_targets` when present or choose staged parking/intermediate targets.
- Treat warnings such as `large_move_batch` and `pending_targets_not_in_request` as operational blockers for hardware unless you intentionally split/reset targets first.
- For swaps/crossings/overlaps, use staged parking moves. Do not expect SIPP to move one droplet into another active start footprint in one call.
- Use `plan_isometric_split` only for recursively bisectable rectangular footprints. For an incompatible source, read the verbose geometry diagnosis. If it lists compatible same-electrode rectangles, retry once with `force_isometric_shape=true`; this appends an explicit collision-checked `reshape_isometric` frame, preserves electrode count, and then splits. If no compatible rectangle exists, change the split axes or form a compatible product upstream with `plan_merge(forced_width=..., forced_height=...)`. Never delete/recreate an executed product to repair its geometry. For non-symmetric mixing or motion rather than physical division, use `plan_mix(mode="2d_loop")` or staged cardinal `plan_move` segments.
- Isometric split is valid for deliberate symmetric division, but do not perform it from an edge-near position. First move the source inward with enough margin for its footprint, `vital_space`, and every requested symmetric child displacement; the planner must confirm that every child footprint and trajectory stays in bounds.
- `plan_mix` requires free space around the target for every intermediate frame. `split_recombine` needs a symmetric recursively splittable rectangle; `2d_loop` needs a clear mixing corridor. Other droplets and their `vital_space` can cause direct collisions or block the corridor even when the final target looks valid. It operates only on an active target and must preserve every unrelated active droplet in every generated frame. On failure, use the reported blocker ids/geometry, move blockers or enlarge the clear mixing area, then retry with adjusted arguments rather than repeating the same call; never try to restore omitted ids with `plan_activation_frame`.
- After each segment, trust `targets_reached` only for the droplets reported in that segment.
- Except for injection/loading regions and explicit waste/trash routing, keep droplets and their routes away from cartridge borders. When geometry permits, keep at least about `5` electrodes of inward margin, and increase it for large footprints, large `vital_space`, splitting, mixing, or routes with turns.

## Reservoir, Injection, And Extraction Contract
- Injection holes and matrix geometry come from `cartridge.default.json`.
- Before asking the user to inject, create/activate the reservoir on the real matrix, execute activation, verify/inspect, then `move_stage(preset="manual_injection")`.
- Keep an activated injection reservoir separated from the loading hole and cartridge edge by at least `2`, preferably `3`, inactive electrodes. The reservoir does not need to sit exactly underneath the hole: position the stage and use the reservoir side nearest the hole while preserving this buffer; never activate a footprint flush against the border.
- Wait for user confirmation after manual injection.
- Before extraction, relocate an injected reservoir `5-10` electrodes from the edge, execute, and verify.
- Before `create_droplet` or reservoir activation, budget the entire extraction campaign: product count including planned surplus/replacements, product footprint, extraction direction/batches, and residual margin. For product area `count * width * height`, choose a reservoir with at least `max(2 * product_area, product_area + 20)` electrodes and an orthogonal sweep dimension that can contain the planned staggered products and vital-space clearance. Do not create a provisional undersized reservoir and hope later smaller batches will compensate; if the required reservoir cannot fit at the injection geometry, stop before activation and choose a different loading/refill plan.
- Use `plan_reservoir_extraction` with `split_mode="1to2"` and `halo_size=2` as the normal default. For a mixture, calculate the required contribution and pass an explicit compact, near-square `split_size` for one droplet from each required reservoir, then merge those droplets; do not omit `split_size` unless a one-electrode product is genuinely intended. Avoid extracting many small portions from the same reservoir only to merge them later. Use `linear` only for a genuinely large batch of equal-size independent products when its sweep is safe; budget about 50% surplus candidates and count only verified products. If an executed `1to2` product fails to separate, inspect the reservoir and retry with halo `3`, then `4`; above `4` requires operator approval. Reserve `1to3` for a specific geometric need or failure of controlled `1to2` attempts.
- A completed extraction plan proves only that electrode frames ran. It does not prove that liquid separated or that the new ID contains a droplet. If inspection finds no product, retry the same controlled `1to2` extraction with increasing halo `2 -> 3 -> 4` before changing mode, direction, or geometry. Keep the new record unverified until visual or user evidence confirms it.
- For normal `1to2`, leave `split_anchor` and `split_offset` omitted: every requested shape is centred on the extraction edge with offset `[0,0]`. Use a non-zero centre-relative offset, or the advanced `split_anchor="exact"`, only when a specific obstruction/layout makes it necessary and record that justification.
- Choose `steps` from the reservoir origin, accounting for the product's starting position at the centre of the exit edge and at least `max(halo_size+2, vital_space+2)` clear electrodes beyond the original reservoir. The planner reports a longer suggested `steps` if the requested travel is too short; check matrix bounds and blockers before retrying. Avoid long strip products such as `1x5` or `1x7`; use a near-square footprint (aspect ratio at most `2:1`).
- Every executed droplet trajectory must use cardinal moves only: one row or one column changes per frame. If a target requires both coordinates to change, use two orthogonal legs; never generate or accept diagonal interpolation.
- Plan only the next extraction batch, inspect, execute, then verify before routing unless the user explicitly asks to skip verification or sets a maximum number of verification steps.
- For linear extraction, set `linear_drop_shape` to the intended droplet footprint, set `linear_vital_space` to the droplet vital space, keep clear row/column gaps scaled to the droplet dimensions, use `linear_post_separation_steps=3`, and stagger with `linear_offset` when possible.
- `2 x 2` is the hardest-tested BoxMini extraction footprint. Smaller `1 x 1` extractions can be harder because the droplet has less volume/contact margin and may be less stable during separation.
- Do not reduce row/column clear spacing below the droplet-scaled safe minimum on BoxMini hardware just to make a batch fit.

## Views, Imaging, And Temperature Contract
- Normal execution should stay in `follow_droplets`/microscope brightfield when the user has not requested another persistent view. If the current executor view might have been changed earlier, explicitly restore `follow_droplets` before normal droplet execution instead of assuming omission will switch it back.
- Use `set_execution_view_mode(mode="whole_chip_camera")` or `execute_segment_to_breakpoint(execution_view_mode="whole_chip_camera", verify_positions=false)` only for user-requested whole-cartridge overview or another clearly fixed-view segment.
- If the user asks to show the whole cartridge during the protocol, treat that as a persistent protocol constraint: set `whole_chip_camera` once, preserve it for every segment, and do not restore `follow_droplets` until the protocol ends or the user requests a microscope inspection.
- `whole_chip_camera` and `follow_droplets` are mutually exclusive during execution.
- In `whole_chip_camera` fixed execution, keep `verify_positions=false`; verification moves the stage and changes imaging.
- Automated droplet verification is not authoritative when either footprint dimension exceeds `3` electrodes, or for reservoirs, merged droplets, and irregular shapes. Do not call `verify_droplets` for those droplets as a normal checkpoint. Continue using execution/status evidence without claiming visual confirmation. Only when the step is exceptionally delicate and the user explicitly requested human approval for delicate steps, save a clear frame, pause, and ask the user to approve or reject the physical result before continuing. Do not escalate every oversized droplet to the user by default.
- For a large but regular droplet near the detector limit (roughly `6-9` electrodes total, or a footprint close to that size), if three verification attempts fail, inspect the saved visualizer frame directly before concluding that the droplet is absent. Large droplets can be physically present while YOLO misses them; treat the detector result as inconclusive until the frame or operator evidence resolves it.
- Use `capture_droplet_images` for repeated droplet imaging and `start_melting_curve_capture` for temperature curves with photos at each step.
- Use `temperature_hold` for short single setpoints and `start_temperature_routine` only for temperature-only routines with no per-step imaging.

## Fault Handling Contract
- Use `emergency_stop` only for an explicit human emergency request or when an MCP fault result recommends it. Never use it for routine initialization, matrix clearing, or normal completion.
- A BoxMini load is successful only after every core module, including the XY stage, initializes. A failed load releases the partial singleton and workers; report the error and do not retry real hardware automatically.
- Do not continue after visual/vision mismatch without correction or user confirmation.
- Do not automatically restart/reinitialize real hardware after a fault.
- If MCP restarts and state is lost, reload only after physical state is safe, then reconstruct logical droplets from current physical/visual state.

## Detailed Guide Files
- `agent-guide/01-mission-tool-boundaries.md`: MCP tool boundaries and unsafe/raw-tool limits.
- `agent-guide/02-hardware-coordinates.md`: matrix, stage, camera, and coordinate assumptions.
- `agent-guide/03-startup-state-large-values.md`: startup rhythm, state refresh, and large-value handling.
- `agent-guide/04-calibration-geometry.md`: calibration and geometry helpers.
- `agent-guide/05-visualizers-cockpit-stage.md`: dashboard visualizers, streamer, matrix view, and stage presets.
- `agent-guide/06-planning-execution-rhythm.md`: segment planning, execution, waits, breakpoints, activation, and background planning.
- `agent-guide/07-droplets-reservoirs-injection.md`: droplet creation/retargeting, reservoirs, injection, and reservoir sizing.
- `agent-guide/08-reservoir-extraction.md`: reservoir extraction modes, parameters, batch workflow, and troubleshooting.
- `agent-guide/09-execution-view-modes-diagnostics.md`: `whole_chip_camera`, `follow_droplets`, execution diagnostics, and executor/status checks.
- `agent-guide/10-imaging-light-vision.md`: imaging, capture tools, lights, YOLO/vision, and saved-image discipline.
- `agent-guide/11-temperature.md`: temperature tools, holds, routines, and thermal waits.
- `agent-guide/12-faults-safety-stops.md`: safety stops, fault handling, and recovery boundaries.
- `agent-guide/13-split-mix-merge-geometry.md`: primitive geometry, forced isometric reshaping, mixing clearance, merge layout, and failure semantics.
- `agent-guide/14-routing-collisions-recovery.md`: target validation, SIPP reservations, staged parking/crossings, movement geometry, and routing recovery.
