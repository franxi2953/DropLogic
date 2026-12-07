# BOXMini — XYZ Stage

## Role in this setup

We retained the original BOXmini XYZ stage. X and Y bring the region of interest under the microscope; Z controls focus. The stage moves the cartridge, while the electrode matrix moves droplets on its surface.

## Control in DropLogic

`system.xy_stage` uses `XYStageModule` and `XYStageV1`. It provides positioning, homing, continuous movement and motion-status queries. System commands use `xy_stage.position` and `xy_stage.continuous_movement`. Calibration maps electrode coordinates to stage coordinates; see [Hardware Utilities](../../utilities/hardware_utilities.md).

`BOXMini` → `XYStageModule` → `XYStageV1`

## Configuration

`config.json`: `xy_stage`. See [Configuration](../../configuration.md) for device settings and calibration.

Back to [BOXMini](index.md).
