# BOXMini — 照明

## 在此装置中的作用

环形照明用于概览相机，同轴照明用于显微镜。改装显微镜使用 490 nm LED 替换原白光 LED，由 Thorlabs UPLED 驱动以提供荧光激发光。

## DropLogic 控制

`system.light` 使用 `LightModule`。UPLED 配置使用 `LightV2`，分别控制环形照明连接及 LED 驱动器。强度路径为 `light_settings.ring_intensity` 和 `light_settings.coaxial_intensity`；通道选择由[显微镜模块](microscope.md)负责。

`BOXMini` → `LightModule` → `LightV2`

## 配置

`config.json`: `light_settings`. 设备设置和校准见[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
