# Measurement capture and planned MCP restarts

Droplet measurement capture must finish stage motion before acquiring an image.
The capture path waits for the hardware command queue, reads each target axis,
requires motion completion and position within tolerance, and then waits for a
continuous settling interval. A movement failure aborts that droplet's capture;
it must not save a picture from the previous droplet's position.

Brightfield/FAM measurement images use the microscope's fresh-acquisition path,
including when the caller requests the streamer capture source. Streamer preview
frames are not measurement frames. The camera checks exposure readback, starts
acquisition if necessary, clears the SDK buffer while acquisition is running,
discards the in-flight frame, and takes the next frame. MVS can reject clearing
while stopped with a function-order error. A clear failure leaves acquisition
running and reports failure, without returning a cached preview. This can take
approximately two exposures plus
transfer time. A 5-second exposure must never silently return a buffered image
in less than 5 seconds. Unsupported fresh acquisition, mismatched exposure,
duplicate frame IDs and premature frames produce errors instead of a fallback
to another camera. Metadata records stage arrival, exposure, acquisition times,
SDK frame identifiers when available, and file-save time.

Fresh-frame checks have simulated regression coverage. Validate the acquisition
metadata against real hardware after deploying a new SDK or camera version.

## Latest experiment state

The DropLogic runtime owns one durable latest experiment per hardware configuration:
`config.experiment.json.gz` beside `config.json` (the basename follows a custom
configuration filename). It is independent of dashboard run IDs, agents and browser
storage. Starting another dashboard run does not reset it or import an old goal/chat.

Saving runs automatically approximately once per second and after non-passive MCP
operations. It copies state under the runtime/planner and executor locks, at a
completed frame boundary with an empty command queue. Busy mutations are retried on
the next pass. The immutable copy is written outside those locks using compressed
JSON and atomic replacement. An orderly close pauses the executor and flushes the
latest coherent state. Abrupt termination can lose work since the last successful
save; `runtime_status().experiment_state.saved_at` exposes that boundary. A failed
write retains the previous copy and reports a save error.

The snapshot contains the complete plan, planning droplets, last applied droplets
and matrix, next-frame cursor, breakpoints, timeline, camera/view settings, hardware
settings and melting progress. Planning positions and applied positions are distinct.
Configuration paths/ports, live readings and process/thread handles are not replayed.

`load_system(reset_matrix=false)` restores the latest experiment automatically,
without requesting confirmation. Saved hardware settings are applied through the
same command processing path used by MCP operations: matrix/voltage, temperature
target, camera/microscope, stage position, illumination and camera view. Command
failures abort restoration; stage movement waits for arrival. Observed values such
as current temperature are never substituted for new measurements. Software state
is installed only after the hardware commands succeed. Execution remains paused,
ready to continue or extend; unfinished melting holds repeat when explicitly resumed.

The empty state of a newly initialized runtime cannot overwrite a pending saved
experiment. Failed automatic recovery leaves the original file intact and exposes
`restore_latest_experiment()` for retry. The dashboard displays the failure and a
retry button. `reset_matrix=true` explicitly starts fresh and archives the previous
experiment file. It is not implied by switching dashboard runs.

`save_runtime_checkpoint(output_path=...)` remains available to export an additional
copy while execution/melting are paused. `restore_runtime_checkpoint(input_path=...)`
applies that exported state in the same way. A dashboard scene/browser preview and
`save_protocol` alone are not equivalent to a full runtime snapshot. Legacy sessions
that never saved one cannot retroactively recover missing executable frames.

## MCP information boundary

Tool descriptions and selected agent guides describe task-level behavior,
arguments, preconditions, results and recovery actions. Camera buffer management,
SDK frame identifiers, worker lifecycles and serialization formats belong in
this developer document and saved diagnostics, not the always-pinned guide.

The capture tool returns image paths with droplet/channel identity, success or
failure, actionable errors and `metadata_path`. The complete runtime result is
saved to that artifact before the MCP response is projected to its public fields.
Acquisition diagnostics are also omitted from routine dashboard photo events;
the metadata reference remains available for an explicit audit. New internal
capture fields do not automatically become new model-context fields.
