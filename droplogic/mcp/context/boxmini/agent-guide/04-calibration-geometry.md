## Calibration And Geometry

Use this shard for coordinate conversion and calibration. Cartridge layout belongs to `cartridge.default.json`; runtime persistence belongs to `03-startup-state-large-values.md`.

## Sources Of Truth

- The selected `config.json` is the source for machine calibration, chip origin, electrode-to-stage mapping, backlash, and named imaging/stage presets.
- Cartridge JSON stores cartridge geometry such as input holes and blocked/no-go regions. Do not copy those values into this guide or invent them from a run.
- Use the current preset or calibration helper at run time. Do not hardcode stage coordinates, camera coordinates, exposure values, or calibration constants from old history.

## Helpers

These are Python helpers in `droplogic.utils.hardware_utils`, not MCP tool names. `module_call` exposes hardware modules only; it cannot call these helpers. For offline analysis, prefer these calibrated helpers to hand-written conversion math:

- `electrode_to_stage(row, col)`
- `stage_to_electrode((x, y))`, `stage_to_electrode_float((x, y))`
- `pixels_to_microns(...)`, `microns_to_pixels(...)`, `get_pixel_calibration_info(...)`
- `area_pixels_to_radius_microns(pixel_area)`

## Visible Droplet Volumes

Use `measure_droplet_volumes(droplet_id=...)` for a fresh microscope Brightfield image and volume estimates in nL; omit the ID to inspect the current field. It uses the last applied position/footprint, not a future plan target. Pause motion and wait for active capture/thermal routines first. Pixel conversion is internal; the agent does not need a separate pixels-to-volume tool.

The current lab cartridge uses an operator-confirmed **50 micron gap**, matching the existing converter default. A different gap can be configured in `calibration.droplet_volume.gap_height_microns` or passed as `gap_height_microns`; the result reports the value/source used. Confirm this prerequisite when changing cartridges. Select `camera_model` from the loaded `calibration.pixel_calibration` (automatic if there is one entry); its `microns_per_pixel` must match the current microscope magnification/acquisition. Volume is liquid area times gap; activated electrode count is not liquid volume.

The result lists visible candidates nearest the image center first and supplies an annotated native image. `detection_id` is local to that image, not a registered droplet ID. Inspect the image and select a usable centered candidate; an ambiguous center has no recommendation. Clipped or low-confidence candidates have `volume_nl=null`. Recenter or correct imaging and retry rather than treating missing volume as zero.

Current detection weights provide bounding boxes: `bbox_ellipse_times_gap` is an ellipse estimate, without liquid segmentation or validated uncertainty. A segmentation-capable model instead reports `segmented_area_times_gap`. Large/irregular droplets and merged or overlapping liquid may not be represented accurately; measure supported extracted parts, inspect the evidence and label estimates. Calibration alone does not validate the detector's area accuracy.

Establish the protocol's measurement method before mixing. Save selected volumes, units, method, calibration and image/manifest references in `run_note_write` as they are acquired. Record unknowns and achieved concentration estimates honestly; do not reconstruct unmeasured volumes from electrode counts in the final report.
