## Droplets, Reservoirs, And Injection

This shard owns logical droplet identity, injection setup, and reservoir sizing. Use shard 14 for route/collision recovery and shard 08 for extraction parameters.

## Cartridge And Injection

- The current BoxMini cartridge has four manual injection regions at column `127`: rows `22-26`, `48-53`, `73-77`, and `99-105`. These are edge loading regions, not normal working positions.
- Hole definitions and blocked/no-go regions belong to `cartridge.default.json`. The manual injection stage position belongs to the current `config.json` preset; use `move_stage(preset="manual_injection")`.
- Before asking the user to inject, create and activate the reservoir on the real matrix, execute that activation, inspect it, then move to the injection position. Wait for user confirmation before continuing.
- After injection, move the reservoir `5-10` electrodes inward, execute and verify that relocation before extraction or routing.
- Keep experiment-specific stage or imaging overrides in a protocol profile, not in this guide.

## Logical Droplet Rules

- `create_droplet` and `add_droplets` register logical footprints; they do not create liquid. Use them for an injection reservoir, a visually/user-confirmed droplet, or a narrowly controlled state reconstruction.
- Ordinary products must derive from an active source through an executed extraction, split, merge, or other physical transformation. Do not invent products or replace failed physical work by registering lookalikes.
- A fresh all-off start uses the lifecycle rule in shard 06. `clear_droplet_state(reset_executor=true)` discards logical state but does not deactivate physical electrodes.
- Give each droplet an indicative short one-word `name` and representative one-sentence `description` when creating or deriving it. Children get their own metadata; parent descriptions do not transfer.
- Use compact `droplets_summary(detail="ids", active_only=true)` for active IDs, `droplet_info(...)` for one record, and `droplets_summary(droplet_ids=[...])` for selected details. Request `detail="full"` only for complete history.
- Batch creation requires an `id`/`droplet_id` and `origin`; include `target` unless optional. After `add_droplets`, verify `created_count == requested_count` and the total increased.
- Retarget with `update_droplet_target(s)`; do not delete and recreate to move a droplet. Use `update_droplet_position` only after visual or user confirmation.
- `delete_droplet` retains history but inactivates the logical record and normally clears its electrodes in the next plan frame. Do not delete a liquid-bearing blocker to make space; move it or explicitly dispose of it.
- Synthetic droplets are allowed only for an explicitly requested simulation and must be labelled synthetic; they cannot justify hardware execution.

## Reservoir Sizing

- Decide reservoir dimensions before activation or extraction. Budget every intended product count and footprint, retry/surplus allowance, extraction direction, batch geometry, and residual liquid.
- For a linear campaign, start with `ceil(1.5 * needed_count)` candidates and include them in the budget. This is an allowance, not a measured success rate.
- Product area is `count * width * height`. Default reservoir area is at least `max(2 * product_area, product_area + 20)` electrodes, plus enough cross-sweep dimension for product shape, stagger, and vital-space clearance.
- Example: 20 products of `2 x 2` require `80` product electrodes and a minimum budget of `max(160, 100) = 160`; a `4 x 4` reservoir is invalid even if a small first batch fits.
- If the required reservoir cannot fit the injection geometry, stop before activation and choose another loading or refill strategy. Do not silently downsize it.
