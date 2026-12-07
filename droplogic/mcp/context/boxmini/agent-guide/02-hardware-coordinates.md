## Hardware And Coordinates

## Hardware

- System: `boxmini`; matrix: Acxel 16k, `128 x 128` logical electrodes.
- Core modules: `electrode_matrix`, `xy_stage`, `camera`, `microscope`, `light`, `temperature`, `capacitive_feedback`.

## Coordinate Rules

- Matrix coordinates are `[row, column]`. `[0,0]` identifies the matrix's upper-left electrode. Rows increase downward and columns increase to the right.
- For a rectangular droplet placed at any chosen `[row,column]`, `origin` identifies that droplet's own upper-left electrode; `target` identifies the same corner at the desired destination. These coordinates do not prescribe placement at `[0,0]` or at any matrix edge. `height` occupies rows `row..row+height-1`; `width` occupies columns `column..column+width-1` (inclusive). Custom `shape` cells are relative `[row_offset,column_offset]` added to the supplied coordinate anchor.
- Check the complete footprint at creation, destinations, and along routes. For a rectangular footprint on an `R x C` matrix: `row>=0`, `column>=0`, `row+height<=R`, and `column+width<=C`. On BoxMini, valid indices are `0..127`. Reserve the required clearance from every edge of the footprint, including vital space and injection margins; a legal corner alone does not prove that a droplet fits.
- Camera and microscope views are rotated relative to logical matrix. The current working assumption is that the cartridge appears 90 degrees clockwise in camera view.
- Never treat electrode coordinates, stage coordinates, and camera pixels as interchangeable. Use configured presets and calibration helpers; do not invent absolute coordinates.
