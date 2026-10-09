# BoxMini Agent Guide Shards

This directory contains task-scoped expansions of `../agent-guide.md`. An MCP host may apply the `context_update` returned by `select_guide_context` for a single model turn; agents may also read them with `read_context_file(path)` when details matter.

## Selection Order

Load only the shards needed for the next action. The stable parent guide carries cross-cutting rules; shards below are replaceable and should not be retained after the operational phase changes.

- Start and inspect: `03`, then `04` for calibration or `05` for visualizers.
- Plan and execute: `06`, plus the operation-specific shard.
- Create/load liquid: `07`; extract: `08`; route or recover collisions: `14`.
- Change geometry: `13`; change view: `09`; image or verify: `10`; temperature: `11`.
- Actual hardware fault: `12`.

## Files
- `agent-guide/01-mission-tool-boundaries.md`: mission and top-level tool boundaries.
- `agent-guide/02-hardware-coordinates.md`: matrix, stage, and camera coordinate systems.
- `agent-guide/03-startup-state-large-values.md`: startup, state refresh, and large-value handling.
- `agent-guide/04-calibration-geometry.md`: coordinate calibration, visible-droplet volumes, candidate selection and measurement limits.
- `agent-guide/05-visualizers-cockpit-stage.md`: visualizers, cockpit behavior, and stage presets.
- `agent-guide/06-planning-execution-rhythm.md`: segment planning, execution, waits, and breakpoints.
- `agent-guide/07-droplets-reservoirs-injection.md`: droplets, reservoirs, injection, and reservoir sizing.
- `agent-guide/08-reservoir-extraction.md`: extraction modes, parameters, workflow, and troubleshooting.
- `agent-guide/09-execution-view-modes-diagnostics.md`: execution view modes and diagnostics.
- `agent-guide/10-imaging-light-vision.md`: imaging, lighting, vision, and saved-image discipline.
- `agent-guide/11-temperature.md`: temperature tools, holds, routines, and thermal waits.
- `agent-guide/12-faults-safety-stops.md`: faults, safety stops, and recovery boundaries.
- `agent-guide/13-split-mix-merge-geometry.md`: split, mix, and merge geometry and failures.
- `agent-guide/14-routing-collisions-recovery.md`: target validation, collisions, staged routing, and recovery.
