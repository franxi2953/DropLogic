# Split and Extract

DropLogic has two public split-style operations:

- `reservoir_extraction()`: create one or more droplets from a reservoir droplet.
- `isometric_split()`: split one droplet into symmetric subdroplets.

Both functions extend `system.advanced_drop.plan` and return the IDs of newly created droplets.

The `1to3` extraction mode is included for compact reservoir geometries where
temporarily opening space around the daughter droplet can improve pinch-off
control and repeatability.<sup class="dl-cite dl-cite--right"><a href="#ref-hu-2022" aria-describedby="cite-hu-2022">1</a><span id="cite-hu-2022" class="dl-cite__preview" role="tooltip"><span class="dl-cite__label">Reference</span><span class="dl-cite__meta">APL 2022</span><strong class="dl-cite__title">A geometrical model of pinch-off in digital microfluidics underpins 'one-to-three' droplet generation</strong><span class="dl-cite__authors">C. Hu, H. Zhang, C. Jiang and H. Ma</span><span class="dl-cite__summary">Geometrical model explaining why one-to-three pinch-off can produce controlled daughter droplets in compact DMF layouts.</span></span></sup><sup class="dl-cite dl-cite--right"><a href="#ref-jin-2021" aria-describedby="cite-jin-2021">2</a><span id="cite-jin-2021" class="dl-cite__preview" role="tooltip"><span class="dl-cite__label">Reference</span><span class="dl-cite__meta">LOC 2021</span><strong class="dl-cite__title">'One-to-three' droplet generation in digital microfluidics for parallel chemiluminescence immunoassays</strong><span class="dl-cite__authors">K. Jin, C. Hu, S. Hu, C. Hu, J. Li and H. Ma</span><span class="dl-cite__summary">Experimental use of one-to-three droplet generation for parallel immunoassay workflows on a digital microfluidic platform.</span></span></sup>

## Reservoir Extraction

```python
new_ids = system.advanced_drop.reservoir_extraction(
    reservoir_droplet_id=1,
    split_mode="1to2",
    steps=(0, 10),
    split_size={(2, 2), (2, 3), (3, 2), (3, 3)},
    new_droplet_id=10,
)
```

Arguments:

- `reservoir_droplet_id`: ID of the reservoir droplet.
- `split_mode`: `"1to2"`, `"1to3"`, or `"linear"`.
- `steps`: displacement from reservoir corner for `"1to2"` and `"1to3"`.
- `split_size`: extracted product footprint. Use `[height, width]` for a
  rectangular footprint, or `[[row, col], ...]` for an explicit set of
  reservoir-relative cells. The explicit-cell form is for `1to2`; do not pass
  an electrode count such as `4`, and do not pass `split_size` to
  `plan_isometric_split`.
- `new_droplet_id`: optional first new ID. If omitted, IDs are generated.
- `halo_size`: inactive halo around extracted droplet for `"1to2"`.
- `separation_steps`: separation distance for `"1to3"`.
- `remove_duplicate_frames`: trim repeated frames after extension.

`steps` are `(row_delta, col_delta)`. Negative row moves upward. Positive column moves rightward.

For `"1to2"`, pass `[height, width]` for a rectangular product, or an
explicit list of reservoir-relative coordinates when you need a specific
region. For example, `[[2, 2], [2, 3], [3, 2], [3, 3]]` extracts the central
`2x2` area of a `6x6` reservoir.

## `1to2`

Extract one droplet from the reservoir.

<figure class="dl-plan-demo" markdown>
  ![Executor-recorded simulator GIF showing reservoir_extraction(split_mode="1to2") creating a central 2x2 droplet from a 6x6 reservoir](../../assets/advanced-drop/reservoir-extraction-1to2.gif)
  <figcaption><code>PlanExecutor</code> recording of <code>reservoir_extraction(split_mode="1to2")</code>: 6x6 reservoir, central 2x2 extracted droplet</figcaption>
</figure>

```python
ad.droplets.create_droplet(
    1,
    origin=(20, 16),
    target=(20, 16),
    width=6,
    height=6,
)

new_ids = ad.reservoir_extraction(
    reservoir_droplet_id=1,
    split_mode="1to2",
    steps=(0, 10),
    split_size={(2, 2), (2, 3), (3, 2), (3, 3)},
    halo_size=1,
)
```

Use this when you want a reservoir to keep most of its footprint while producing one smaller droplet.

## `1to3`

Extract a central droplet and separate the resulting pieces.

<figure class="dl-plan-demo" markdown>
  ![Executor-recorded simulator GIF showing reservoir_extraction(split_mode="1to3") extracting a central 2x2 droplet from a 12x12 reservoir](../../assets/advanced-drop/reservoir-extraction-1to3.gif)
  <figcaption><code>PlanExecutor</code> recording of <code>reservoir_extraction(split_mode="1to3")</code>: 12x12 reservoir, central 2x2 extracted droplet, reservoir pieces separated</figcaption>
</figure>

```python
ad.droplets.create_droplet(
    1,
    origin=(24, 16),
    target=(24, 16),
    width=12,
    height=12,
)

new_ids = ad.reservoir_extraction(
    reservoir_droplet_id=1,
    split_mode="1to3",
    steps=(0, 14),
    split_size=(2, 2),
    separation_steps=4,
)
```

For `"1to3"`, `split_size` is interpreted as `(height, width)`.

Use this when direct reservoir dispensing is geometrically constrained.

## `linear`

Create multiple droplets in a linear sweep from a reservoir.

<figure class="dl-plan-demo" markdown>
  ![Executor-recorded simulator GIF showing reservoir_extraction(split_mode="linear") sweeping a wide reservoir to create three complete lines of droplets](../../assets/advanced-drop/reservoir-extraction-linear.gif)
  <figcaption><code>PlanExecutor</code> recording of <code>reservoir_extraction(split_mode="linear")</code>: wide reservoir, three complete lines of 1x1 droplets produced in a horizontal sweep</figcaption>
</figure>

```python
ad.droplets.create_droplet(
    1,
    origin=(18, 18),
    target=(18, 18),
    width=10,
    height=14,
)

new_ids = ad.reservoir_extraction(
    reservoir_droplet_id=1,
    split_mode="linear",
    linear_drops_number=21,
    linear_offset=0,
    linear_space_per_col=3,
    linear_space_per_row=1,
    linear_drop_shape=(1, 1),
    linear_direction=(0, 1),
)
```

Use `linear_direction=(0, 1)` for a horizontal sweep to the right, `(1, 0)` for downward, and negative values for the opposite direction.

## Isometric Split

`isometric_split()` recursively splits a droplet into equal subdroplets and moves them symmetrically.

<figure class="dl-plan-demo" markdown>
  ![Executor-recorded simulator GIF showing isometric_split() splitting one 4x4 droplet into sixteen evenly spaced 1x1 droplets](../../assets/advanced-drop/isometric-split-1x1.gif)
  <figcaption><code>PlanExecutor</code> recording of <code>isometric_split()</code>: one 4x4 droplet split through 2x2 intermediates until the final active droplets are sixteen uniformly spaced 1x1 droplets</figcaption>
</figure>

```python
ad.droplets.create_droplet(
    1,
    origin=(28, 28),
    target=(28, 28),
    width=4,
    height=4,
)

new_ids = ad.isometric_split(
    droplet_id=1,
    steps=[(0, 8), (8, 0), (0, 4), (4, 0)],
    simultaneous=True,
    new_droplet_id=2,
    force_isometric_shape=False,
)
```

The example above:

- splits once horizontally and once vertically to create four active 2x2 droplets.
- splits each 2x2 droplet horizontally and vertically again.
- ends with sixteen active 1x1 droplets arranged as a uniformly spaced 4x4 grid.

Arguments:

- `droplet_id`: source droplet.
- `steps`: list of `(row_delta, col_delta)` displacement steps.
- `simultaneous`: move subdroplets within a split step together or sequentially.
- `new_droplet_id`: optional first new ID.
- `event_id`: optional event label for the plan.
- `remove_duplicate_frames`: trim repeated frames after extension.
- `force_isometric_shape`: opt-in recovery for incompatible geometry. When
  `True`, reshape the source to the nearest collision-free rectangle that has
  the same electrode count and supports every requested recursive split axis,
  then append the split. The reshape is recorded as an explicit
  `reshape_isometric` frame.

Each `steps` item is one axis-aligned displacement and one recursive
bisection. The source and every intermediate branch must be a rectangle that
divides into two equal coherent rectangles along that step's axis. If a merged
product will be split later, create it with compatible `forced_width` and
`forced_height`; the default compact merge shape may be non-rectangular.

When a source is incompatible, the error reports its exact footprint, bounding
box, failing recursive step and axis, required divisibility, compatible
same-electrode rectangles, and any placement blockers. If compatible geometry
exists, the MCP retry is:

```python
plan_isometric_split(
    droplet_id=8,
    steps=[[0, 4]],
    new_droplet_id=9,
    force_isometric_shape=True,
)
```

This recovery preserves electrode count; it never adds or removes presumed
liquid volume. It fails without changing the plan or droplet when no compatible
rectangle exists or every placement is outside the matrix, forbidden, or
blocked by another active droplet or its `vital_space`. For a non-symmetric
product whose intent is mixing rather than physical division, use
`mix(mode="2d_loop")`; for a cross-shaped motion path, use ordinary cardinal
move segments.

## Common Failure Cases

- The source droplet or reservoir ID does not exist.
- `steps` would place new droplets outside the matrix.
- The extracted droplet overlaps the reservoir.
- The source droplet does not have enough electrodes for the requested split.
- The source or an intermediate branch is non-rectangular or cannot be bisected equally along the requested axis. This is rejected before the plan or droplet state is changed.
- The surrounding area is too constrained for separation movement.

## References

<ol class="dl-references-list">
  <li id="ref-hu-2022">C. Hu, H. Zhang, C. Jiang and H. Ma, <a href="https://pubs.aip.org/aip/apl/article/120/12/121602/2833126/A-geometrical-model-of-pinch-off-in-digital">"A geometrical model of pinch-off in digital microfluidics underpins 'one-to-three' droplet generation"</a>, <em>Applied Physics Letters</em> 120, 121602 (2022), DOI: <a href="https://doi.org/10.1063/5.0086953">10.1063/5.0086953</a>.</li>
  <li id="ref-jin-2021">K. Jin, C. Hu, S. Hu, C. Hu, J. Li and H. Ma, <a href="https://pubs.rsc.org/it-it/content/articlelanding/2021/lc/d1lc00421b">"'One-to-three' droplet generation in digital microfluidics for parallel chemiluminescence immunoassays"</a>, <em>Lab on a Chip</em> 21, 2892-2900 (2021), DOI: <a href="https://doi.org/10.1039/D1LC00421B">10.1039/D1LC00421B</a>.</li>
</ol>
