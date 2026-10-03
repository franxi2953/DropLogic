## Droplets, Reservoirs, And Injection

Cartridge loading and routing:
- The current BoxMini cartridge has four manual injection regions, all at column 127: rows 22-26, 48-53, 73-77, and 99-105. These are edge loading regions, not normal working positions. After injection, move the reservoir inward before extraction or routing and keep the full footprint and vital space away from the border.
- Plan the shortest safe route from each injection region to the nearest suitable interior workspace. Preserve droplets that are already in good interior positions; do not send them across the cartridge simply to align a layout.
Droplet tools:
- A requested fresh BoxMini start with deactivated electrodes should use `load_system(system="boxmini", reset_matrix=true)` or `restart_system(system="boxmini", reset_matrix=true)`, according to whether a system is already loaded. Do not follow a successful clean initialization with `clear_droplet_state` or `emergency_stop`.
- Use `clear_droplet_state(reset_executor=true)` only to discard a known logical droplet/plan state while intentionally keeping the current loaded runtime. It does not deactivate physical electrodes. Use `emergency_stop` only for an explicit emergency or an MCP-directed fault response, not as a routine deactivation tool.
- `create_droplet` and `add_droplets` register logical footprints; they do not create liquid. Use them to define a reservoir that will receive an injection, to register a visually/user-confirmed physical droplet, or as a narrowly controlled state-recovery operation from a saved checkpoint. During recovery, compare the checkpoint with current matrix/visual evidence, record the reconstruction and its uncertainty, and warn that the virtual twin may diverge from the cartridge. Do not use them to invent products, fill a requested count, or replace an extraction/split that failed.
- Every ordinary product must be derived from an active source through an executed extraction, split, merge, or other physical transformation. Keep the source/product lineage in the plan and do not claim a product exists while its source operation is only planned. If the source or physical evidence is missing, pause and report the inconsistency; repair the real state or ask for an explicit operator-directed reconstruction.
- Use `create_droplet(droplet_id=1, origin=[row, col], target=[row, col], width=1, height=1)` for one droplet.
- Use `add_droplets(droplets=[...])` for batches. Each entry needs `id`/`droplet_id` and `origin`; include `target` unless explicitly optional.
- Valid batch entry: `{"id": 1, "origin": [42, 1], "target": [30, 30], "width": 1, "height": 1}`.
- After `add_droplets`, verify `created_count == requested_count` and `droplets.total_droplets` increased; otherwise stop and report the error.
- Retarget with `update_droplet_targets(targets=[{"id": 1, "target": [30, 30]}])` or `update_droplet_targets(targets={"1": [30, 30]})`; do not delete/recreate just to retarget.
- Choose all movement targets so final footprints and vital spaces do not overlap any active droplet's current or final footprint. If the final target for a droplet uses space currently occupied or protected by another active droplet, first move the blocker to an intermediate parking position, execute that segment, then retarget to the final layout.
- Except for injection/loading regions and explicit waste/trash routing, keep droplets and their routes away from cartridge borders. When geometry, `vital_space`, and routing corridors allow, retain at least about `5` electrodes of inward margin and more for large droplets or operations that expand/move their footprint.
- Passing target validation only proves the final footprint is legal; SIPP can still fail when a target is tight against an edge or leaves poor approach corridors. For larger footprints or larger `vital_space`, keep extra margin beyond the validated footprint/vital space, and use nearer/intermediate targets after one failed edge-side target attempt. If an edge-near layout is requested, reach those targets through staged/intermediate moves when needed.
- Use `update_droplet_position` only after visual/user confirmation that the physical droplet is at that coordinate.
- `update_droplet_targets` returns compact count/id summary by default. Set `include_summary=true` only when the full droplet summary is needed.
- `delete_droplet(droplet_id=...)` removes the logical droplet and, by default, clears that droplet's electrodes in the next plan frame (`persist_electrodes=false`). Use `persist_electrodes=true` only for explicit supervised debugging where the physical/electrical footprint must remain active; otherwise it leaves ghost electrodes that can confuse later planning and visual interpretation.
- Do not use `delete_droplet` to make room for routing, splitting, recombination, or mixing. A tracked droplet may contain physical liquid, and deleting its logical record does not move or remove that liquid. Move the active blocker to a safe parking position with sufficient clearance instead. Delete only for an explicit disposal/cleanup objective or when there is no physically valid alternative and the consequence is understood. Inactive parent IDs already consumed by a merge or split are historical records, not movable blockers.
- For droplets larger than `1 x 1`, default `vital_space=2` and at least `2` electrodes between extraction targets/reservoir exits unless specified otherwise.
- SIPP gets expensive with many droplets, dense routes, narrow corridors, overlapping vital spaces, or crossing/reordering. For hardware, keep each movement planning batch to `5-10` droplets maximum and prefer `5` in crowded or crossing layouts.
- Check that intended final positions and vital spaces do not intersect current droplet positions. If they do, do not ask SIPP to solve the swap in one call; move the blockers to intermediate parking positions first.
- Load `agent-guide/14-routing-collisions-recovery.md` when targets overlap, SIPP fails, or blockers need staged parking. Load `agent-guide/13-split-mix-merge-geometry.md` for mixing or other geometry primitives.

Reservoir and injection rules:
- Default cartridge family: Acxel 16k.
- User injections enter from lateral input holes; hole definitions belong in cartridge JSON.
- Manual injection/loading position is `config.json.presets.stage.manual_injection.position`; use `move_stage(preset="manual_injection")` instead of hardcoded stage coordinates.
- Unless user or cartridge JSON defines blocked/no-go regions, assume the matrix is usable.
- Reservoirs for injected liquid should be near the relevant border but not on the border. Leave at least one row/column margin.
- Before asking the user to inject, reservoir electrodes must already be active on the real matrix. Create reservoir, execute activation, verify/inspect it, then move to injection position or tell the user to inject.
- Create-only reservoir activation is a valid physical segment when the plan is executable; do not add fake moves just to make an activation visible.
- After moving to manual injection position, wait for user confirmation that injection is complete.
- After confirmation, return to the previous Y position unless the protocol profile defines another operating/imaging position.
- Before extraction/downstream operations, move injected reservoir `5-10` electrodes from the edge. Execute and verify this relocation before extracting.
- Keep experiment-specific stage or imaging overrides in a protocol profile.
- A dry/synthetic rehearsal is not a physical cartridge state. Only create synthetic droplets when the user explicitly asks for a simulation and label the run and all reports as synthetic; never present those entries as loaded liquid or use them to justify hardware execution.

Reservoir sizing:
- Decide reservoir size before `create_droplet`, activation, or any move. Do not start with a convenient small reservoir and defer this decision to the extraction planner.
- First budget the entire protocol from this reservoir: every intended product count and footprint, expected failed/retry allowance, planned extraction direction, batch geometry, and residual liquid.
- Product area is `count * width * height`; use that formula for any droplet footprint rather than assuming a fixed shape. The reservoir area must be at least `max(2 * product_area, product_area + 20)` electrodes unless the user explicitly gives a different volume budget. The doubled term is the default operational margin; the extra-20 term protects small protocols.
- Select explicit `width` and `height` that meet that area minimum and also fit the planned extraction geometry. For horizontal linear extraction, the reservoir height must contain the product height, stagger/offset, and vital-space clearance; for vertical extraction, apply the same requirement to reservoir width. Do this before the first extraction plan, not after it rejects a batch.
- Example: 20 products of `2 x 2` consume `20 * 2 * 2 = 80` electrodes, so the minimum reservoir budget is `max(160, 100) = 160` electrodes. A `4 x 4` reservoir has 16 electrodes and is invalid for that protocol even if a small first batch can be planned.
- Extra area covers residual liquid, edge loss, imperfect splitting, and dead volume. If the required footprint cannot fit at the chosen injection geometry, stop before activation and choose another injection/loading or refill strategy; never silently downsize the reservoir.
