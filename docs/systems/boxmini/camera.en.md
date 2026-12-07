# BOXMini — Camera

## Role in this setup

The camera module provides the overview view of the cartridge. It is separate from the magnified imaging path, whose monochrome camera belongs to the [microscope module](microscope.md). This gives the system both a broad view and a view of a smaller region.

## Control in DropLogic

`system.camera` uses `CameraModule` and `CameraV1` with the HIKROBOT MVS runtime. It supports image capture, exposure and gain control, and acquisition-status queries. Overview settings live in `camera_settings`; microscope settings live in `microscope_settings`. In the current implementation, the overview and microscope cameras use device indices 0 and 1 respectively.

`BOXMini` → `CameraModule` → `CameraV1`

## Configuration

`config.json`: `camera_settings`. See [Configuration](../../configuration.md) for device settings and calibration.

Back to [BOXMini](index.md).
