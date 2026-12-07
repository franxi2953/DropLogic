# BOXMini — 相机

## 在此装置中的作用

此模块提供芯片概览图像，独立于放大的显微成像光路。显微镜的单色相机归属[显微镜模块](microscope.md)，两者分别提供广域和局部图像。

## DropLogic 控制

`system.camera` 使用 `CameraModule`、`CameraV1` 及 HIKROBOT MVS 运行时，提供图像采集、曝光和增益控制及采集状态查询。概览相机设置位于 `camera_settings`，显微镜位于 `microscope_settings`。当前设备索引分别为 0 和 1。

`BOXMini` → `CameraModule` → `CameraV1`

## 配置

`config.json`: `camera_settings`. 设备设置和校准见[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
