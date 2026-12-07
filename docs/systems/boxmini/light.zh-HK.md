# BOXMini — 照明

## 喺呢個裝置嘅作用

環形照明用於概覽相機，同軸照明用於顯微鏡。改裝顯微鏡用 490 nm LED 取代原白光 LED，由 Thorlabs UPLED 驅動，提供螢光激發光。

## DropLogic 控制

`system.light` 用 `LightModule`。UPLED 配置使用 `LightV2`，分別控制環形照明連接同 LED 驅動器。強度路徑係 `light_settings.ring_intensity` 同 `light_settings.coaxial_intensity`；通道選擇由[顯微鏡模組](microscope.md)負責。

`BOXMini` → `LightModule` → `LightV2`

## 配置

`config.json`: `light_settings`. 裝置設定同校準請睇[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
