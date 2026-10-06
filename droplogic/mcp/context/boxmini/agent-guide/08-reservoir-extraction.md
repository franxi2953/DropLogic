## Reservoir Extraction

This shard owns extraction mode and batch parameters. Injection setup and reservoir capacity belong to shard 07; routing blockers belong to shard 14; visual validation limits belong to shard 10.

## Mode Selection

- `split_mode="linear"`: first choice for at least three same-size products when the sweep geometry fits. Treat outputs as candidates until verified.
- `split_mode="1to2"`: preferred for different sizes, precise extraction, one-by-one validation, or recovery after unreliable linear separation.
- `split_mode="1to3"`: fallback for a specific geometry/liquid need or explicit user request; extract one droplet per call.
- For `N` usable same-size products, begin with about `ceil(1.5 * N)` linear candidates only when the reservoir budget supports the surplus. Count only physically confirmed products.

## Extraction Workflow

1. Confirm the full campaign capacity and reservoir dimensions before activation.
2. If the reservoir was injected at an edge, relocate it `5-10` electrodes inward, execute, and verify the relocation.
3. Plan one extraction batch or one unit extraction. Do not queue multiple batches before inspecting the current one.
4. Inspect `ok`, `primitive_validation`, and the embedded plan summary. If `planning_success=false`, do not execute; change geometry, direction, spacing, or reservoir size.
5. Execute with `execute_segment_to_breakpoint(frame_number=null)` and use the returned wait recommendation.
6. Verify extracted droplets before routing unless the user explicitly requests unattended execution. Use shard 10's supported verification rules.

## Parameters

- Linear extraction: set `linear_drop_shape`, scale `linear_space_per_row`/`linear_space_per_col` to the footprint, set `linear_vital_space`, keep `linear_post_separation_steps=3`, and stagger with `linear_offset` when possible. Spacing values are clear gaps, not origin pitch; do not reduce the safe gap merely to fit a batch.
- `2 x 2` is the hardest-tested footprint. `1 x 1` can be less stable because it has less volume/contact margin; use it only when required.
- For `split_mode="1to2"` or `"1to3"`, `steps` is one offset `[row_offset, col_offset]`. In normal `1to2`, omit `split_anchor` and `split_offset`; the library centers the extraction with `[0, 0]`. Use overrides only for a documented obstruction and record why.
- Start `1to2` with `halo_size=2`. After an executed, inspected separation failure, retry with `3`, then `4`; a halo above `4` requires inspected geometry and operator approval. Do not increase the halo for planner rejection or missing images.
- Before the next unit extraction, move the preceding product out of the next product path and reservoir vital-space clearance. Plan and execute that staging move first.

## Lineage And Recovery

- `plan_reservoir_extraction` is the normal source of new liquid-bearing droplets. Do not register an extraction product after a rejected or failed plan.
- A product exists only after extraction frames execute and status plus appropriate physical evidence support it.
- If routing rejects the extracted layout, retain the reservoir and products and use shard 14 for parking/recovery. Do not clear and recreate lookalikes except after an operator-declared abort.
- A failed separation may contract the reservoir footprint while liquid remains. Reinspect the current reservoir and retry only with changed, credible geometry; never replay an unchanged failure.
