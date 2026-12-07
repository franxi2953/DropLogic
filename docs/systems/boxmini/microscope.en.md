# BOXMini — Microscope

## Role in this setup

We retained the original 4× objective, tube lenses and illumination condenser. A motorized two-position filter-cube mechanism adds switching between brightfield and FAM fluorescence. A 490 nm LED supplies excitation, and a HIKROBOT MV-CS050-60GM monochrome camera replaces the original microscope camera.

![Adapted microscope photograph and annotated optical cross-section](../../assets/hardware/boxmini-microscope.webp)

*The microscope assembly and its optical path, combining retained optics with the added filter mechanism, illumination and camera.*

## Control in DropLogic

`system.microscope` uses `MicroscopeModule` and `MicroscopeV1`. It handles the microscope camera, exposure and filter-channel selection. The selector uses a servo controlled over serial by a XIAO ESP32C3. The supported channel names are `Brightfield` and `FAM`, set through `microscope_settings.current_channel`. Illumination is controlled separately by the [light module](light.md).

`BOXMini` → `MicroscopeModule` → `MicroscopeV1`

## Configuration

`config.json`: `microscope_settings`. See [Configuration](../../configuration.md) for device settings and calibration.

Back to [BOXMini](index.md).
