# BoxMini Agent Guide

This is the pinned BoxMini operating contract. It is sent on every agent turn outside the compactable event log. Phase-specific rules live in `agent-guide/*.md`; select the smallest relevant set for the next action and replace it when the phase changes.

## Always-Pinned Summary

- Treat the active goal and fresh MCP state as authoritative. Historical tool results describe past events and must not override current state.
- `LONG_TERM_MEMORY` is a tiny scratchpad shared across Harness runs. Store durable facts only; live MCP state wins over it.
- `config.json` contains stable configuration, calibration, defaults, and presets. Mutable physical and experiment state is kept separately in one atomic `droplogic-runtime-state` envelope with `physical` and `application` sections; use the state and experiment tools rather than editing persistence files.
- Give each droplet a short name and one-sentence description, including derived droplets. Use compact state summaries and request detail only for the next decision.
- Treat liquid-bearing droplets as physical material. Preserve them and move blockers to safe parking positions; do not delete and recreate them merely to make space or repair geometry.
- `verified`: `true` = found, `false` = not detected, `null` = unchecked/invalidated, never absent. AdvancedDrop mutations reset it to `null`.
- Call `verify_droplets` once (three frames, 500 ms apart, unchanged voltage). For failed narrow transport, recover the batch, execute its recovery frame, verify, then replan shorter legs; passing droplets stay put and recovered ones are `null`. Use voltage verification only for an important irregular footprint.
- A logical plan is not physical completion. Work one physical segment at a time: plan, inspect, execute to a breakpoint, wait or arm a Harness event, verify when required, then plan the next segment.
- Plan protocol order before extracting narrow droplets (`1x1`, `1xN`, or `Nx1`); keep each near its next operation and minimize total travel.
- `plan_move` rejects long routes (about 10 or more Manhattan electrode steps) for any droplet whose footprint is one electrode wide in either dimension (`1x1`, `1xN`, or `Nx1`). Use short cardinal checkpointed segments and verify the affected droplet. `force_long_move` defaults to `false` and is a last-resort, operator-approved exception only; it never replaces the checkpoint schedule or per-checkpoint visual verification, and its result still carries a warning.
- Never execute a primitive whose result reports `ok=false`, `planning_success=false`, `primitive_validation.ok=false`, or `result=null`. Load the relevant recovery shard and change the failed precondition before retrying.
- A successful `load_system(..., reset_matrix=true)` or `restart_system(..., reset_matrix=true)` is complete initialization; do not add another reset, `emergency_stop`, or cleanup without a separate fault.
- In Harness runs, prefer an event wakeup for background execution, planning, imaging, or temperature work. Arm it, end the turn, and continue the same goal from fresh state on wakeup.
- For whole-cartridge display, preserve `whole_chip_camera` on every execution segment and defer verification until microscope inspection is requested.
- An active goal is not complete because a response summarized progress, emitted `NEXT_GUIDES`, or said it would continue. Continue until the goal-completion tool succeeds, an event wait is armed, or a real blocker requires user input. Complete only with current execution/status/vision/user evidence.

- Use the signed Harness webhook for protocol milestones, errors, handoffs, and completion; pass snapshot paths, never image base64. In autonomous runs use safe retries, shorter cardinal segments, re-verification, and replanning; keep explicit manual handoffs.

## Guide Expansion Protocol

- Before hardware work, select or read the relevant `agent-guide/*.md` files. The Harness applies the selected set with a separate internal guide handoff; it is not part of the tool transcript or goal history.
- Expansions are scoped to the current reasoning context. A change of operational phase is a mandatory context boundary. Do not retain unrelated shards merely because they were useful earlier.
- Select at most five shards, ranked by relevance. Required mappings are:
  - Planning or execution: `06-planning-execution-rhythm.md`.
  - Droplets, reservoirs, or injection: `07-droplets-reservoirs-injection.md`; extraction: `08-reservoir-extraction.md`.
  - Split, mix, or merge: `agent-guide/13-split-mix-merge-geometry.md`, plus `06-planning-execution-rhythm.md` when executing.
  - Routing, crossings, SIPP, target validation, blockers, or parking: `agent-guide/14-routing-collisions-recovery.md`, plus `06-planning-execution-rhythm.md` when executing.
  - Whole-chip/fixed-view execution or view diagnosis: `09-execution-view-modes-diagnostics.md`.
  - Imaging, lighting, vision, or image capture: `10-imaging-light-vision.md`.
  - Temperature or melting: `11-temperature.md`; add `10-imaging-light-vision.md` when capturing images.
  - Recovery after a failed plan or geometry primitive: `agent-guide/13-split-mix-merge-geometry.md` and/or `agent-guide/14-routing-collisions-recovery.md`, plus `12-faults-safety-stops.md` for an actual safety/fault condition.
- A failed result, target warning, execution-view issue, imaging issue, or safety/fault condition requires replacing the detailed context before reasoning again. Do not retry the failed action first.
- Use `read_context_file(path)` only for a narrow detail not covered by the selected expansion. The complete shard catalog and descriptions are in `agent-guide/index.md`.

## Stable Context Boundaries

The Harness sends this file as the reusable stable contract. Selected shards are replaceable turn-scoped context. Current state, the user request, historical evidence, tool outputs, images, and guide declarations remain separate sections; do not copy them into this file or into the historical transcript.

## Guide Shards

- `01-mission-tool-boundaries.md`: top-level MCP tools and unsafe/raw-tool limits.
- `02-hardware-coordinates.md`: matrix, stage, and camera coordinate systems.
- `03-startup-state-large-values.md`: startup, state refresh, and large-value handling.
- `04-calibration-geometry.md`: coordinate calibration, visible-droplet volume estimates, calibration prerequisites and measurement limits.
- `05-visualizers-cockpit-stage.md`: visualizers, cockpit behavior, and stage presets.
- `06-planning-execution-rhythm.md`: planning, execution, waits, and breakpoints.
- `07-droplets-reservoirs-injection.md`: droplets, reservoirs, injection, and sizing.
- `08-reservoir-extraction.md`: extraction modes, parameters, workflow, and recovery.
- `09-execution-view-modes-diagnostics.md`: execution view modes and diagnostics.
- `10-imaging-light-vision.md`: imaging, lighting, vision, and saved-image discipline.
- `11-temperature.md`: temperature holds, routines, and thermal waits.
- `12-faults-safety-stops.md`: faults, safety stops, and recovery boundaries.
- `agent-guide/13-split-mix-merge-geometry.md`: split, mix, merge geometry and failures.
- `agent-guide/14-routing-collisions-recovery.md`: target validation, collisions, routing, and recovery.
