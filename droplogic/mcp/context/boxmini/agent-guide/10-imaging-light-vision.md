## Imaging, Light, And Vision
Light safety:
- Cartridges can leak or degrade under strong light. Use low coaxial light and longer exposure while moving or monitoring droplets.
- Higher illumination may be acceptable for static fluorescence; restore conservative settings quickly.
- Avoid leaving high coaxial light on after fluorescence capture.
- To turn illumination off, call top-level `light_off()`. Do not guess low-level `module_call(module="light", method="switch_light", ...)`.
- To set illumination outside an imaging capture, call `set_light_state(light_on=..., coaxial_intensity=..., ring_intensity=...)`. Intensities are `0` to `99`; positive coaxial/ring values turn the master light on automatically. Passing both intensities as `0` turns the master light off.

Preset-based imaging settings:
- `config.json.presets` is the source of truth for imaging, light, and named stage positions. Do not copy numeric exposure, gain, illumination, or stage coordinates from this guide or from old run history.
- For FAM fluorescence, melting curves, or fluorescence time series, use the current `config.json.presets.imaging.microscope_fam` preset. Inspect or apply the preset at run time; do not hardcode FAM exposure/gain/light values in tool arguments unless the user explicitly overrides them.
- For brightfield inspection or droplet verification, use the current `config.json.presets.imaging.microscope_brightfield` preset unless a tool documents its own internal verification settings.
- For melting-curve captures, pass a channel name such as `channels=["FAM"]` or a preset reference; let the tool resolve current saved preset values. Do not restate or send exposure/gain/light numbers just because an older document or run mentioned them.
- For fixed whole-cartridge overview, use `config.json.presets.imaging.whole_chip_camera` via `execute_segment_to_breakpoint(execution_view_mode="whole_chip_camera", verify_positions=false)`, `set_execution_view_mode(mode="whole_chip_camera")`, or `move_stage(preset="whole_chip_camera")` as appropriate. Return to microscope before droplet/model checks.
- Manual injection monitoring should use the configured brightfield/manual-injection presets where available. If hardware rejects an exposure/gain change, do not retry blindly; inspect state and only use low-level `module_call(...)` with values read from the current preset or explicit user instructions.
- IVT RNA condensate detection is protocol-specific. Use `detect_condensates` with its documented arguments and current imaging presets rather than embedding fixed FAM/Brightfield camera values.

Batch imaging:
- For repeated droplet imaging, prefer `capture_droplet_images(...)` over raw `module_call(... capture_image ...)`.
- `capture_droplet_images` handles positioning, preset application, settling, fresh exposure and saving automatically. Long exposures take time; do not add manual camera preparation or timing calls.
- Do not save images with bare filenames or repo-root paths such as `cartridge_30C.png` or `run_images`. Use the managed capture output returned by the tool, or an explicit absolute user/run artifact path. Relative image paths are resolved under `DROPLOGIC_CAPTURE_ROOT` or, by default, `Documents/DropLogic/captures`.
- If metadata points to missing files, retake those captures with `capture_droplet_images`.
- Keep capture defaults to restore live viewing and low light afterward. Preview images are not measurement evidence. Check returned errors; detailed acquisition evidence is saved at `metadata_path` when an audit is needed.
- For melting curves/time series, use `start_melting_curve_capture(...)` to handle temperature, hold and imaging at each step. Use `capture_mode="droplets", channels=["FAM"]` for per-droplet fluorescence, or `capture_mode="whole_chip_camera"` for requested overview photos. Use host event notifications when available; otherwise follow `melting_curve_capture_status()` wait recommendations. Use `cancel_melting_curve_capture()` to stop, or `pause_melting_curve_capture()` / `resume_melting_curve_capture()` to continue later.
- If you do not use `start_melting_curve_capture`, you must explicitly repeat one step at a time: `temperature_hold(...)`, wait for that single step to complete, then `capture_droplet_images(droplet_ids=[...], channels=["FAM"], output_dir=..., temperature_label=..., metadata={...})`. Do not start one long background temperature routine for a curve that needs images at every step.
- Do not batch-image while executor is moving or `whole_chip_camera` fixed-stage execution is active. Pause at breakpoint and switch to microscope/follow mode first.

Vision tools:
- `verify_droplets`: moves to expected positions, checks brightfield droplet presence, restores previous settings when possible.
- Normally call `verify_droplets(droplet_ids=[7], save_frames_path="verification")`: omitted `frame_idx` selects the last successfully applied frame and its active droplets, never the planned tail or the executor's next-frame cursor. Omit `droplet_ids` to check all active droplets at that frame.
- Without an executed plan, use `verify_droplets(expected_positions={"7": [60, 60]}, save_frames_path="verification")`. Coordinates are the expected top-left `[row, col]`; droplet IDs must have registered footprints for microscope centering. This checks physical presence and does not create/move liquid or change logical positions. Do not combine `expected_positions` and `frame_idx`.
- Explicit `frame_idx` refers to the last applied plan; future/unapplied frames are rejected. An older index inspects live liquid at historical coordinates, not historical images. Pause execution before verification; it moves the stage and temporarily changes imaging. Preserve a requested whole-cartridge view outside deliberate microscope inspections.
- Read returned `position_source`, resolved `frame_idx`, `expected_positions`, and per-ID `validation_results`. A failed check without a saved image is inconclusive, not proof that liquid is absent. Normally set `save_frames_path` for inspectable evidence.
- `debug=true` is a hardware-free mock that returns simulated booleans (and optional black debug frames); it does not run YOLO and must never be treated as experimental validation.
- `detect_condensates`: IVT RNA condensates only; uses FAM fluorescence plus brightfield cropping when `crop_droplet=true`.
- Default models: droplets `droplogic/utils/drop_vision/models/droplets.pt`; condensates `droplogic/utils/drop_vision/models/condensates.pt`.
- If feedback disagrees with the plan, do not trust the planner position. Use `update_droplet_position` only after visual/user confirmation; otherwise pause and ask or save frames.
