# BOXMini — Illumination

## Role in this setup

The instrument combines ring illumination for the overview camera with coaxial illumination through the microscope. For the adapted microscope, we replaced the original white LED with a 490 nm LED driven by a Thorlabs UPLED controller to provide fluorescence excitation.

## Control in DropLogic

`system.light` uses `LightModule`. The adapted UPLED setup uses `LightV2`, which controls the ring-light connection and the separate LED driver. Ring and coaxial intensities are exposed through `light_settings.ring_intensity` and `light_settings.coaxial_intensity`. Channel selection remains the responsibility of the [microscope module](microscope.md).

`BOXMini` → `LightModule` → `LightV2`

## Configuration

`config.json`: `light_settings`. See [Configuration](../../configuration.md) for device settings and calibration.

Back to [BOXMini](index.md).
