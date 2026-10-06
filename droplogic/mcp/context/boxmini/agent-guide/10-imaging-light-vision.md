## Imaging, Light, And Vision

This shard owns image acquisition and visual evidence. View switching belongs to shard 09; temperature control belongs to shard 11; Dashboard artifact delivery belongs to `cockpit-mode.md`.

## Light And Presets

- Use low coaxial light and longer exposure while moving or monitoring droplets. Restore conservative settings after fluorescence.
- Turn illumination off with `light_off()`. Outside captures, use `set_light_state(light_on=..., coaxial_intensity=..., ring_intensity=...)`; intensities are `0-99`.
- The current selected `config.json.presets` is the source for imaging, light, and named stage positions. Do not copy numeric exposure, gain, illumination, or stage coordinates from this guide or old history.
- Use `microscope_fam` for FAM fluorescence, `microscope_brightfield` for brightfield inspection, and the named `whole_chip_camera` preset through the view tools. Pass channel/preset names rather than hardcoded settings.
- `detect_condensates` expects a microscope FAM image and reports candidate detections, not identity, concentration, or absence. `debug=true` is mock output and must never be reported as a measurement.

## Capture

- Prefer `capture_droplet_images(...)` over raw `module_call(... capture_image ...)` for repeated droplet images. It confirms stage arrival, applies the preset, acquires a fresh exposure, and returns artifact metadata.
- Use managed artifact paths or an explicit absolute run path. Do not use bare filenames or repo-root paths. If returned metadata points to a missing file, retake the capture.
- Persisted droplet captures use `capture_source="pause_streamer"`; the live streamer is for viewing, not experimental acquisition.
- Multi-channel captures keep light configured for the current droplet and restore it afterward. Use returned stage-arrival, settings, timing, and save metadata for audit.
- For a curve with an image at every step, use `start_melting_curve_capture(...)`. If doing it manually, repeat `temperature_hold(...)`, wait for that step, then `capture_droplet_images(...)`; do not use one temperature-only routine for an image series.
- Do not capture while the executor is moving or fixed whole-chip execution is active. Pause at a breakpoint and switch deliberately to microscope/follow mode first.

## Verification

- `verify_droplets` moves to expected positions, checks brightfield presence, and returns the updated droplet summary. Save verification frames to a run-specific managed folder and inspect `frame_files` before trusting a failed check.
- Automated verification is supported for regular droplets with at most `9` electrodes in total, including a `3 x 3` footprint, and is hardest-tested at `2 x 2`. Do not use it as authoritative for droplets with more than `9` electrodes, reservoirs, merged droplets, or irregular shapes. Use execution/status evidence instead, unless the user explicitly requests a delicate human approval.
- `verified=true` means the latest supported check found the droplet, `false` means it did not, and `null` means unknown or invalidated. Any plan/matrix mutation clears verification; only a later supported check restores it.
- If visual feedback disagrees with the plan, do not trust planner position. Use `update_droplet_position` only after visual/user confirmation; otherwise pause, save evidence, or ask.
- `verify_droplets` outside the supported size/shape limit is inconclusive and must not update logical positions.
