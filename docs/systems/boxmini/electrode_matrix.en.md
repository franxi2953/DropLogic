# BOXMini — Electrode Matrix

## Role in this setup

The AM16K cartridge contains a 128 × 128 array of individually addressed electrodes. We replaced the original BOXmini matrix controller with [DMLite](https://github.com/ACXELTEK/DM-lite-4K), retaining the active-matrix approach to moving and manipulating droplets.

## Control in DropLogic

`system.electrode_matrix` applies electrode patterns, sets operating voltages and clears the matrix. `AdvancedDrop` uses this module to execute droplet operations. The module wrapper is `ElectrodeMatrixModule`, using the `DMLite` implementation shared with the smaller DMLite system. See the [DMLite electrode-matrix page](../dmlite/electrode_matrix.md) for native runtimes and backend details.

`BOXMini` → `ElectrodeMatrixModule` → `DMLite`

## Configuration

`config.json`: `electrode_matrix`. See [Configuration](../../configuration.md) for device settings and calibration.

Back to [BOXMini](index.md).
