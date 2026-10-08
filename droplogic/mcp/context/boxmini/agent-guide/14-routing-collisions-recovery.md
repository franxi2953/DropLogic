## Routing, Collisions, And Recovery
Use this guide for target validation, SIPP failures, swaps, crossings, blockers, parking moves, and recovery after a product-forming segment.
Planning cadence belongs to shard 06; extraction-specific parameters belong to shard 08; split, mix, and merge geometry belongs to shard 13.

Distance and workspace policy:
- Keep targets and routes away from cartridge borders whenever possible, while respecting injection, waste, and explicit edge operations. Use inward parking with enough room for the entire droplet footprint, vital space, and turns.
- Minimize travelled distance globally and per droplet. Prefer the closest legal target and reuse the current workspace when it satisfies the protocol; avoid needless out-and-back moves or rearrangements for visual symmetry.
- Plan the complete protocol before extracting narrow droplets (`1x1`, `1xN`, or `Nx1`). Keep small droplets near their next operation and minimize their total travel; choose extraction and staging order so they do not need a later long relocation.
- A stable merged or mixed droplet with more than one and fewer than twenty electrodes is often easier to route as one body. Prefer moving that large product directly over routing multiple small droplets and mixing them later when the protocol permits.

Target and batch discipline:
- `plan_move` plans every active droplet whose target differs from its current position, not only droplets named in the latest update. Before each batch, reset non-batch targets to their current positions or include those droplets deliberately.
- `update_droplet_target(s)` validates the proposed final layout and current-space reservations before mutating targets. If `target_validation.ok=false`, do not call `plan_move`; use `suggested_targets` when present or choose explicit parking/intermediate targets.
- Treat `pending_targets_not_in_request` as evidence that an older target will still move. Resolve it before planning.
- After planning or execution, `targets_reached` is authoritative only for the ids it lists. Do not credit unreported droplets with reaching their targets.
- Minimize total motion and unnecessary direction changes. For footprints larger than `3 x 3`, prefer movement perpendicular to the wider leading edge: move a wider-than-tall footprint vertically and a taller-than-wide footprint horizontally when routing constraints allow. Avoid diagonal-like alternation and repeated turns.
- Keep routes away from exact cartridge borders whenever possible. Edge-near final positions may be necessary, but approach them through open intermediate targets with margin beyond footprint and vital space.

Collisions and staged routing:
- A long route for a droplet with a one-electrode-wide dimension is unsafe by
  default. `plan_move` rejects it before accepting the plan; use short
  horizontal/vertical segments with `transport_checkpoint_schedule()` (four
  steps by default), execute, and verify before continuing. `force_long_move`
  defaults to `false` and is a last-resort, operator-approved override only; it
  never replaces the checkpoint schedule or per-checkpoint verification. This
  rule is per droplet, not a blanket rejection of unrelated droplets in the
  same batch.
- SIPP reserves every active droplet's current/initial footprint. It cannot assume one droplet may enter another active start footprint merely because that blocker will leave later in the same call.
- For swaps, crossings, reordering, or a target/vital space overlapping another current footprint, first move blockers to an intermediate parking position, execute and inspect that segment, then route to final targets in later batches.
- For visual crossing tests, create staging lanes or parking space before crossing near the center. A correct crossing may require multiple executed segments.
- Preserve liquid-bearing blockers. Move them; do not delete them merely to create routing or mixing space. Logical deletion does not remove the physical liquid.

Recovery:
- If planning fails or times out, reduce the move to nearer waypoints or smaller groups. Do not increase scope or repeat equivalent arguments.
- After extraction or any product-forming segment has executed, preserve those products. Do not call `clear_droplet_state` and recreate equivalent final droplets because target validation or SIPP failed; only an operator-explicit protocol abort may discard that state.
- Recovery from `target_validation.ok=false` or failed SIPP is: refresh `execution_status_summary`, keep each non-batch droplet at its current target, identify blockers, move at most five blockers to open parking positions, execute and inspect, then route preserved products in later batches.
- After a failed split/mix/merge, also load `agent-guide/13-split-mix-merge-geometry.md`; repair the reported geometric or spatial precondition before routing onward.
- Completion evidence must contain `targets_reached` for every final product batch. A successful plan without execution is not completion.

Batch checkpoint recovery (including mixed verification results):
- A global checkpoint pauses all moving droplets together. Verify all moving small droplets in one `verify_droplets` call; its three checks are internal. `true` means found, `false` means three misses, `null` means unchecked or invalidated and is not evidence of absence.
- Immediately use `recover_transport_checkpoint()` for failed eligible `1x1`, `1xN`, or `Nx1` droplets. AdvancedDrop handles the batch deterministically: it discards only unexecuted tail frames, preserves passing droplets, checks footprint/vital-space/bounds, and appends a single frame activating each failed droplet's last positively verified checkpoint. No per-ID trim/correction loop is needed.
- Execute the returned recovery `frame_number`, then verify `recovered_ids` once. Recovered positions are not confirmed until that check passes; they remain `null`. A last verified region is a recovery/search reference, not proof of present liquid. Never report the recovery activation as a completed reverse transport.
- After successful recovery, route shorter cardinal legs from those confirmed sites. Use `destination_positions` returned by recovery to retain final objectives. Hold passing droplets at their confirmed sites while recovering others. If a recovered droplet is still not found, inspect the saved image, search the short interval, and correct only an observed position. Follow the autonomous recovery policy when the operator requested no disturbance.
- If a narrow droplet fails again, treat it as an alarm: attempt a safe parking or
  quarantine move for that droplet alone. If no safe parking move can be planned,
  leave it at its last confirmed physical position, keep it unvalidated (`null`),
  and report the blocker. Never delete or recreate liquid to hide the failure.
- For an important ambiguous irregular footprint (for example `1x3`, `1x4`, `1x5`, `3x1` or `5x1`) or a regular footprint near `6-9` electrodes, inspect the saved frames before treating a detector miss as absence. A deliberate `verify_voltage=true` check may help an irregular shape; it is not an automatic fourth check. Do not automate absence decisions for reservoirs or footprints above nine electrodes.
