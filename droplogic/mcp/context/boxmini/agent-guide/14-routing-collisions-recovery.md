## Routing, Collisions, And Recovery
Use this guide for target validation, SIPP failures, swaps, crossings, blockers, parking moves, and recovery after a product-forming segment.

Distance and workspace policy:
- Keep targets and routes away from cartridge borders whenever possible, while respecting injection, waste, and explicit edge operations. Use inward parking with enough room for the entire droplet footprint, vital space, and turns.
- Minimize travelled distance globally and per droplet. Prefer the closest legal target and reuse the current workspace when it satisfies the protocol; avoid needless out-and-back moves or rearrangements for visual symmetry.
- When a mixture needs a contribution from one reagent, extract or form that contribution as one compact droplet containing the whole requested volume (for example, one 7-electrode droplet), rather than seven one-electrode droplets that are merged later. Then route that single contribution to the mixing area. If several reagent contributions are needed, make one such droplet per reagent and mix those contributions; do not split one reagent into multiple small transport droplets unless the protocol or safe geometry requires it.
- A stable merged or mixed droplet with more than one and fewer than twenty electrodes is often easier to route as one body. Prefer moving that large product directly over routing multiple small droplets and mixing them later when the protocol permits.

Target and batch discipline:
- `plan_move` plans every active droplet whose target differs from its current position, not only droplets named in the latest update. Before each batch, reset non-batch targets to their current positions or include those droplets deliberately.
- `update_droplet_target(s)` validates the proposed final layout and current-space reservations before mutating targets. If `target_validation.ok=false`, do not call `plan_move`; use `suggested_targets` when present or choose explicit parking/intermediate targets.
- Treat `pending_targets_not_in_request` as evidence that an older target will still move. Resolve it before planning.
- After planning or execution, `targets_reached` is authoritative only for the ids it lists. Do not credit unreported droplets with reaching their targets.
- Minimize total motion and unnecessary direction changes. For footprints larger than `3 x 3`, prefer movement perpendicular to the wider leading edge: move a wider-than-tall footprint vertically and a taller-than-wide footprint horizontally when routing constraints allow. Avoid diagonal-like alternation and repeated turns.
- Keep routes away from exact cartridge borders whenever possible. Edge-near final positions may be necessary, but approach them through open intermediate targets with margin beyond footprint and vital space.

Collisions and staged routing:
- SIPP reserves every active droplet's current/initial footprint. It cannot assume one droplet may enter another active start footprint merely because that blocker will leave later in the same call.
- For swaps, crossings, reordering, or a target/vital space overlapping another current footprint, first move blockers to explicit parking positions, execute and inspect that segment, then route to final targets in later batches.
- For visual crossing tests, create staging lanes or parking space before crossing near the center. A correct crossing may require multiple executed segments.
- Preserve liquid-bearing blockers. Move them; do not delete them merely to create routing or mixing space. Logical deletion does not remove the physical liquid.

Recovery:
- If planning fails or times out, reduce the move to nearer waypoints or smaller groups. Do not increase scope or repeat equivalent arguments.
- After extraction or any product-forming segment has executed, preserve those products. Do not call `clear_droplet_state` and recreate equivalent final droplets because target validation or SIPP failed; only an operator-explicit protocol abort may discard that state.
- Recovery from `target_validation.ok=false` or failed SIPP is: refresh `execution_status_summary`, keep each non-batch droplet at its current target, identify blockers, move at most five blockers to open parking positions, execute and inspect, then route preserved products in later batches.
- After a failed split/mix/merge, also load `agent-guide/13-split-mix-merge-geometry.md`; repair the reported geometric or spatial precondition before routing onward.
- Completion evidence must contain `targets_reached` for every final product batch. A successful plan without execution is not completion.

Long transport checkpoints:
- `plan_move` / `AdvancedDrop.move` return `transport_warnings` when an actual new route travels more than `10` electrode steps. The warning is advisory, not a failed plan. It measures Manhattan travel along the route, including detours; waiting frames add no distance.
- Before executing a warned physical transport, call `transport_checkpoint_schedule(droplet_ids=[...], checkpoint_distance=10)` for exact global stop frames. Prefer `5` for fragile one-electrode droplets or a route that has already failed. The MCP defaults to the remaining plan, starting at the last applied frame; pass `start_frame` only when deliberately inspecting a specific range.
- Execute to each checkpoint and check the listed IDs at the returned `frame_number` before continuing. Apply the normal droplet-size detection limits: use `verify_droplets` for eligible footprints; for large droplets follow the existing status/visual-evidence policy rather than invoking unsupported YOLO verification. Follow the existing special visual fallback for 6-9 electrodes; do not change those rules.
- The schedule is read-only. It does not arm breakpoints, take images, shorten the route, or perform recovery. All moving droplets pause together at a global breakpoint. If the initial checkpoint has already been applied, verify it without replaying it. Refresh the schedule after modifying/replanning the tail.
- If a droplet is absent, stop before the next checkpoint. Locate the liquid visually along the last confirmed segment, keep other droplets stationary, correct/replan only the affected droplet when supported by physical evidence, and reverify. Never rewind all plan frames to recover one failed droplet or assume it is at its old logical position.
