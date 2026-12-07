# BOXMini — 显微镜

## 在此装置中的作用

保留原有 4× 物镜、镜筒透镜和聚光镜。新增电动双位置滤光块机构，在明场与 FAM 荧光之间切换。490 nm LED 提供激发光，HIKROBOT MV-CS050-60GM 单色相机替换原显微镜相机。

![改装显微镜照片及标注光路剖面](../../assets/hardware/boxmini-microscope.webp)

*显微镜及光路，将保留的光学组件与新增滤光机构、照明和相机组合。*

## DropLogic 控制

`system.microscope` 使用 `MicroscopeModule` 和 `MicroscopeV1`，管理显微镜相机、曝光及光学通道。XIAO ESP32C3 通过串口控制切换机构的舵机。`microscope_settings.current_channel` 支持 `Brightfield` 和 `FAM`。照明由[照明模块](light.md)独立控制。

`BOXMini` → `MicroscopeModule` → `MicroscopeV1`

## 配置

`config.json`: `microscope_settings`. 设备设置和校准见[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
