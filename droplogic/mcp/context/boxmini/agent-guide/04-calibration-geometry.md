## Calibration And Geometry

Use this shard for coordinate conversion and calibration. Cartridge layout belongs to `cartridge.default.json`; runtime persistence belongs to `03-startup-state-large-values.md`.

## Sources Of Truth

- The selected `config.json` is the source for machine calibration, chip origin, electrode-to-stage mapping, backlash, and named imaging/stage presets.
- Cartridge JSON stores cartridge geometry such as input holes and blocked/no-go regions. Do not copy those values into this guide or invent them from a run.
- Use the current preset or calibration helper at run time. Do not hardcode stage coordinates, camera coordinates, exposure values, or calibration constants from old history.

## Helpers

Use `droplogic.utils.hardware_utils` rather than hand-written conversion math:

- `electrode_to_stage(row, col)`
- `stage_to_electrode((x, y))`, `stage_to_electrode_float((x, y))`
- `pixels_to_microns(...)`, `microns_to_pixels(...)`, `get_pixel_calibration_info(...)`
- `pixels_to_volume_nl(pixel_area, height_microns=50)`
- `area_pixels_to_radius_microns(pixel_area)`

For image-derived DMLite volume, use `height_microns=50`: `pixel_area * microns_per_pixel^2 * 50 / 1_000_000` nL.
