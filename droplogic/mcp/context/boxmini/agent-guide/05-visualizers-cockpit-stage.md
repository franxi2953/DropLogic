## Visualizers, Cockpit, And Stage

This shard covers visualizer lifecycle and direct stage presets. Execution view policy belongs to `09-execution-view-modes-diagnostics.md`; Dashboard-specific behavior belongs to `cockpit-mode.md`.

## Visualizers

- In cockpit mode, the browser/dashboard is the visualizer surface. Do not raise OpenCV windows unless the user explicitly asks.
- Outside cockpit mode, prepare both visualizers early unless the user says not to. `load_system(system="boxmini")` should prepare them without forcing OS focus.
- If an external window is needed and not visible, call `visualizer_status`, then `bring_visualizer_to_front("streamer")` or `bring_visualizer_to_front("matrix")`.
- The matrix visualizer shows logical electrode plan/executor progression. The streamer shows live physical feedback from the microscope or whole-chip camera.
- Use `set_streamer_source(source="microscope")` for droplet-scale work. Selecting `camera` alone does not choose the fixed stage/executor view required for whole-cartridge observation.
- The normal streamer is microscope feed with electrode overlay enabled and coordinates disabled unless debugging.
- Use `visualizer_frame(visualizer="streamer", frame_source="processed")` for annotated views and `frame_source="raw"` for unannotated views when available.
- If no live frame appears after warmup, pause hardware work and ask the user.
- Stop visualizers with `stop_visualizer("streamer")` and `stop_visualizer("matrix")` when finished or before closing; `close_system` should also release them.

## Stage Presets

- Prefer `move_stage(preset=...)` for direct stage moves, such as `manual_injection` or `whole_chip_camera`.
- Use execution view modes for stage changes during execution; follow the view rules in shard 09.
- Never call guessed stage methods such as `xy_stage.move_to`. If a low-level fallback is unavoidable, read the named preset from the current `config.json` and pass that value; never use memorized absolute coordinates.
