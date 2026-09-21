# Vision and Correction

Vision helpers are optional. They only work when the system has the required camera, microscope, and/or XY stage modules.

Simulator and DMLite workflows can still use debug modes and logical correction utilities.

## Verify Droplets

`verify_droplets()` checks droplet presence near expected positions with microscope/YOLO. Omit `frame_idx` to use the last successfully applied frame and its active droplets, not the planned tail or the executor's next-frame cursor. Pause execution before calling it.

```python
results, frame_files = system.advanced_drop.verify_droplets(
    droplet_ids=[1, 2],
    save_frames_path="runs/verification_frames",
)
```

Without an executed plan, provide registered droplets' expected top-left `[row, col]` coordinates:

```python
results, frame_files = system.advanced_drop.verify_droplets(
    expected_positions={1: [34, 42]},
    save_frames_path="runs/verification_frames",
)
```

The footprint must be registered so the microscope can center on it; this call does not create liquid or change logical positions. Omit `droplet_ids` to inspect all resolved targets, or pass a subset. Do not combine `expected_positions` and `frame_idx`. Explicit `frame_idx` refers to the last applied plan, rejects future/unapplied indices, and inspects live liquid at historical coordinates; it does not retrieve historical images.

The MCP tool accepts the same arguments (JSON keys such as `"1"`) and returns `validation_results`, `frame_files`, `stage_movements`, resolved `frame_idx`, `position_source`, `expected_positions`, and `simulated`. MCP relative capture paths use the managed capture directory; direct Python calls use the supplied filesystem path.

The Python method returns:

- `results`: dictionary mapping `droplet_id` to `True` or `False`.
- `frame_files`: dictionary mapping `droplet_id` to saved image paths when `save_frames_path` is provided.

Requirements:

- XY stage module.
- camera or microscope module.
- an initialized `DropletPositionValidator`.
- a working microscope streamer and loaded droplet YOLO model for real verification.

Verification moves the stage and temporarily changes illumination/imaging. Save evidence for real checks: `False` without a usable image is inconclusive, not proof that liquid is absent. Detection checks presence near the expected center, not droplet identity. Inspect a mismatch before changing logical positions or deleting anything.

Use debug mode to test recovery logic without hardware vision:

```python
results, frame_files = ad.verify_droplets(
    expected_positions={1: [34, 42]},
    debug=True,
    save_frames_path="runs/debug_verification",
)
```

`debug=True` returns simulated booleans and optional black images; it does not run YOLO. Register droplet 1's footprint first; no executed plan is needed for this example.

## Correct Logical Position

Use `correct_droplet_position()` when the physical droplet is at a different electrode than the planner believes.

```python
ad.correct_droplet_position(
    droplet_id=1,
    correct_pos=(34, 42),
)
```

This appends a correction frame, updates the droplet trajectory, and updates the droplet object's current corner.

Do this instead of assigning `droplet.origin_corner = ...` in a protocol script.

## Move Stage to Droplet Center

```python
ok = ad.move_to_droplet_center(
    droplet_id=1,
    wait_before_check=0.5,
    wait_after_check=0.5,
)
```

This computes the droplet center, converts it to stage coordinates, updates `xy_stage.position`, and waits for motion completion.

It returns `True` on success and `False` if the droplet is missing, motion times out, or the stage command fails.

## Detect Condensates

`detect_condensates()` runs droplet and condensate detection on a supplied frame or on newly captured microscope frames.

```python
results, annotated = ad.detect_condensates(
    confidence_threshold=0.25,
    crop_droplet=True,
    crop_padding=50,
    return_annotated=True,
    save_image_path="runs/condensates.png",
)
```

Returns:

- `results`: dictionary keyed by normalized droplet center coordinates.
- `annotated`: annotated image when `return_annotated=True`.

Debug mode creates mock detections:

```python
results, annotated = ad.detect_condensates(
    debug=True,
    return_annotated=True,
)
```

## Capture Settings

When `frame=None`, `detect_condensates()` captures fluorescence and brightfield frames using the system camera/microscope pathway, then attempts to restore the previous microscope and light settings.

The main capture options are:

- `fluo_exposure`
- `fluo_light`
- `brightfield_exposure`
- `brightfield_light`

Use explicit frames when you want full control over acquisition:

```python
frame = system.visualizers.streamer.get_raw_frame()
results, annotated = ad.detect_condensates(frame=frame, return_annotated=True)
```
