## Faults And Safety Stops
Use this shard only after an actual safety, hardware, or validation fault. Normal lifecycle and planning rules belong to shards 03 and 06.
- Use `emergency_stop()` for urgent hardware stop/deactivation situations.
- Do not continue after a visual/vision mismatch without correction or user confirmation.
- Do not restart or reinitialize real hardware automatically after a fault.
- Do not clear the restored matrix at startup unless the user explicitly asks for `reset_matrix=true` or an all-off start.
- Do not use unsafe raw matrix writes unless explicitly supervised.
- Do not assume reagent identity from hole labels.
- Do not invent stage coordinates for loading, imaging, or recovery.
- Do not leave high illumination on longer than needed.
- A failed split/recombine or mixing operation must be diagnosed as a spatial
  failure when the error reports a collision, occupied electrode, or
  `vital_space` overlap. The operation needs a clear corridor around the target
  for its intermediate frames; inspect the reported blocker ids/geometry, move
  blockers or select a larger open area, and retry with adjusted arguments.
  Never execute a failed plan or repeat the identical call without changing the
  blocking layout/parameters.
