## Split, Mix, And Merge Geometry
Use this shard for split, mix, and merge geometry. General planning/execution sequencing belongs to shard 06; route blockers belong to shard 14.
These primitives only update the logical plan. Inspect the primitive result, including its embedded plan summary; do not make a redundant `plan_summary()` call unless required evidence is missing or ambiguous. Treat `ok=false`, `primitive_validation.ok=false`, `result=null`, or `planning_success=false` as failure: do not execute, continue, or use it as completion evidence.

State integrity:
- `plan_activation_frame` holds exactly the droplets already active in the latest frame. Its `event_data`, including `event_data.droplet_ids`, is metadata; it cannot select or reactivate inactive droplets.
- Split, mix, and merge must preserve every unrelated active droplet in every generated frame. If a primitive unexpectedly omits one, treat the plan as corrupt. Do not try to restore it with `plan_activation_frame`.
- Never delete and recreate an executed liquid-bearing product merely to repair geometry. Move or reshape it through supported primitives; delete only when the operator explicitly abandons that liquid or no safe alternative exists.
- For an already executed, stationary droplet, `update_droplet_shape(droplet_id, origin, width, height)` or `shape=[[row,col],...]` can contract, expand, or rearrange its footprint. Keep at least one old central electrode in the new footprint. The tool checks the full transition against matrix bounds, forbidden electrodes, and other droplets' vital space; a rearrangement may append a union frame before the final shape. Inspect and execute the appended frame(s) before another operation. This changes electrode coverage, not the physical liquid volume.

Isometric split:
- `plan_isometric_split` has no `split_size` argument. For reservoir extraction with `split_mode="1to2"`, `split_size` describes the extracted product footprint: `[height, width]` or an explicit `[[row, col], ...]` list.
- `plan_isometric_split` requires a rectangular footprint that can be recursively bisected into two equal coherent rectangles along every requested axis.
- It is appropriate for deliberate symmetric division. Do not use it while the source is near a cartridge edge: first move the source inward far enough for its footprint, `vital_space`, and every symmetric child displacement. Every child footprint and intermediate trajectory must remain inside the matrix.
- Each item in `steps` moves in one direction only: up, down, left, or right. One item performs one 1-to-2 split; two items recursively produce four children. Do not encode two child directions as separate opposing steps.
- An incompatibility error reports the relative shape, electrode count, bounding box, failing step/axis, required divisibility, compatible same-electrode rectangle dimensions, and exact retry arguments.
- Each item is `[row_delta, col_delta]`: only one value is nonzero, and the two children move symmetrically in opposite directions by that many electrodes. Prefer 2-3 steps per side; use 4 only when clearance requires it. For a four-way split, use one call such as `steps=[[0,2],[2,0]]` rather than two separate split calls. If a side needs more than 3 steps, subsequently set compact targets and use `plan_move` to bring the children back together without overlap.
- When compatible dimensions are offered and there is clear space, retry once with `force_isometric_shape=true`. It chooses the nearest safe same-electrode rectangle, appends an explicit `reshape_isometric` frame, and then splits. Inspect the reshape before execution. It fails without mutation if every placement is out of bounds, forbidden, or blocked by another droplet or vital space.
- If no compatible rectangle exists, change the recursive axes or form a compatible rectangle upstream with `plan_merge(forced_width=..., forced_height=...)`; do not loop over equivalent `steps` encodings.

Mixing:
- Both `plan_mix(mode="split_recombine")` and `plan_mix(mode="2d_loop")` require free electrodes around the target throughout every intermediate frame. A legal final position can still fail because another active body or `vital_space` blocks the split strokes or 2-D corridor.
- Use reported blocker ids and geometry as the cause. Move blockers to open parking positions or choose a larger clear `mixing_area_size`, execute that space-making segment, then retry with changed arguments. Do not delete blockers or repeat the identical call.
- `split_recombine` additionally requires a symmetric recursively splittable rectangle. For a non-symmetric product, use `mode="2d_loop"`; when the intent is visible motion rather than mixing, use staged cardinal `plan_move` segments instead.
- A 2-D loop does not bypass collisions. Every intermediate body and vital-space footprint must remain clear.

Merge:
- Stage the inputs before forming the product. First move each source droplet
  into a nearby, open staging area around the intended merge hub, execute and
  inspect that short segment, then call `plan_merge`. Do not ask one merge call
  to bring widely separated droplets together and immediately rely on the
  product frame; this makes a long transport harder to observe and recover.
- `plan_merge` carries the same narrow-transport diagnostics as `plan_move`.
  A `1x1`, `1xN`, or `Nx1` source travelling a long distance must produce a
  transport warning and a `transport_checkpoint_schedule` recommendation. Use
  those checkpoints for the staging segment before retrying the merge.
- Move non-merge droplets away from the merge target first. Prefer an open hub roughly 4-8 electrodes from nearby droplets, then execute the merge before mixing or final routing.
- The merged product inherits the largest `vital_space` of every liquid input, including an existing target droplet. Treat the returned merged `vital_space` as authoritative and never delete/recreate a product merely to rebind this metadata.
- A default merged product can be compact but non-rectangular. If it will later be split isometrically, request compatible dimensions before executing the merge, for example `forced_width=4, forced_height=2` for eight electrodes.
- If `primitive_validation.merge_target_validation` fails, move its `blocker_parking_suggestions` first. Otherwise retry with `suggested_target.retry_arguments` when present, falling back to `suggested_target.target` only when retry arguments are absent.
- A successful merge returns the merged droplet id. Merged-away inputs can remain in `droplets_summary()` as history, but `active=false` and absence from `plan.active_droplet_ids` mean they are not planning candidates or collision blockers.

After any failed split, mix, or merge, refresh `execution_status_summary(include_droplets=true, include_plan=true)` and reason from the last executed frame. An unexecuted failed plan is not physical position evidence. Load `agent-guide/14-routing-collisions-recovery.md` when blockers must be moved or routing must be repaired.
