# Merge

`merge()` routes droplets into one merged footprint.

```python
merged_id = system.advanced_drop.merge(
    droplet_ids=[1, 2],
    target=(40, 40),
)
```

The function extends `system.advanced_drop.plan` and returns the ID of the merged droplet, or `None` if the merge could not create a valid merged droplet.

## Public Signature

```python
system.advanced_drop.merge(
    droplet_ids,
    target,
    forced_width=None,
    forced_height=None,
    hold_final_position=False,
    event_id=None,
    remove_duplicate_frames=False,
)
```

## Target Modes

`target` can be a coordinate:

```python
merged_id = ad.merge([1, 2, 3], target=(50, 50))
```

or an existing droplet ID:

```python
merged_id = ad.merge([1, 2], target=3)
```

When `target` is a droplet ID, the other droplets merge into that droplet's current position.

If the target droplet ID is also present in `droplet_ids`, it is treated as the merge destination and removed from the input list. At least one other input droplet is still required.

## Shape Control

By default, DropLogic builds a compact merged footprint from the total electrode count.

Use `forced_width` or `forced_height` when the merged droplet must fit a specific geometry:

```python
merged_id = ad.merge(
    droplet_ids=[1, 2, 3],
    target=(45, 45),
    forced_width=3,
    forced_height=2,
)
```

## Holding the Final Footprint

`hold_final_position=True` activates the merged footprint across the merge frames.

```python
merged_id = ad.merge(
    droplet_ids=[1, 2],
    target=(40, 40),
    hold_final_position=True,
)
```

This is useful when droplets need extra electrical support at the merge destination.

## Staging Before A Merge

Bring the source droplets into a nearby open staging area before forming the
product. Execute and inspect that short approach segment, then call `merge()`
or `plan_merge()` for the final docking and consolidation. A single merge call
can route its inputs, but widely separated narrow droplets receive the same
long-transport warning and checkpoint recommendation as ordinary movement; use
`transport_checkpoint_schedule()` and verify the staging route before merging.

## Target Validation

Use `validate_merge_target_layout()` to diagnose the merge hub before appending plan frames:

```python
validation = ad.validate_merge_target_layout(
    droplet_ids=[1, 2],
    target=(40, 40),
)

if not validation["ok"]:
    print(validation["blocking_issues"])
    print(validation.get("suggested_target"))
    print(validation.get("blocker_parking_suggestions"))
```

The helper is pure: it does not mutate droplets or `ad.plan`. It checks for missing inputs, out-of-bounds merged footprints, active non-merge droplets that overlap the target footprint or vital space, and merge inputs that start inside another active droplet's reserved current space. When possible it returns a nearby `suggested_target` and per-droplet `blocker_parking_suggestions`.

For merge-into-existing operations, the merged product keeps the target droplet's `vital_space`, including `0`. For coordinate targets that create a new merged droplet, the product defaults to `vital_space=1`.

MCP `plan_merge` calls this validation before planning. Unsafe hubs return `ok=false` with `primitive_validation.merge_target_validation` and may include `primitive_validation.recommended_action`. If a suggested target for an existing target droplet includes `retry_arguments`, use those arguments rather than only replacing the coordinate.

## Event Labels

```python
merged_id = ad.merge(
    droplet_ids=[1, 2],
    target=(40, 40),
    event_id="merge_reagents",
)
```

Events appear in the plan and in the plan debugger.

## Common Pattern

<figure class="dl-plan-demo" markdown>
  ![Executor-recorded simulator GIF showing merge() routing two 1x1 droplets into one merged footprint](../../assets/advanced-drop/merge-two-droplets.gif)
  <figcaption><code>PlanExecutor</code> recording of <code>merge()</code>: two 1x1 droplets routed into one merged footprint</figcaption>
</figure>

```python
ad.droplets.create_droplet(1, origin=(18, 18), target=(18, 18), width=1, height=1)
ad.droplets.create_droplet(2, origin=(18, 32), target=(18, 32), width=1, height=1)

merged_id = ad.merge(
    [1, 2],
    target=(24, 25),
    hold_final_position=True,
)

ad.executor.start(frame_delay=0.7, enable_visualizers=True)
```

The merge operation uses movement planning internally, so constrained layouts can still fail if droplets cannot route safely to the merge hub.
