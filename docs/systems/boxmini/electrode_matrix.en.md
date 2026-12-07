# BOXMini — Electrode Matrix

## Role in this setup

The AM16K cartridge contains a 128 × 128 array of individually addressed electrodes. We replaced the original BOXmini matrix controller with [DMLite](https://github.com/ACXELTEK/DM-lite-4K) because it is open source and less expensive. The original controller is closed source, without public documentation for programmatic integration.

Using DMLite means we can use the same controller and Python adapter in both the standalone DMLite system and the modified BOXmini, instead of maintaining integrations for two different controllers. It also shows how DMLite can be integrated into other laboratory hardware: users can reuse the electrode-control module and write wrappers for their own devices.

## Control in DropLogic

`system.electrode_matrix` applies electrode patterns, sets operating voltages and clears the matrix. `AdvancedDrop` uses this module to execute droplet operations. The module wrapper is `ElectrodeMatrixModule`, using the `DMLite` implementation shared with the smaller DMLite system. See the [DMLite electrode-matrix page](../dmlite/electrode_matrix.md) for native runtimes and backend details.

`BOXMini` → `ElectrodeMatrixModule` → `DMLite`

## Configuration

`config.json`: `electrode_matrix`. See [Configuration](../../configuration.md) for device settings and calibration.

Back to [BOXMini](index.md).
