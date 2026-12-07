# BOXMini — 相機

## 喺呢個裝置嘅作用

呢個模組提供晶片概覽影像，同放大嘅顯微成像光路分開。顯微鏡嘅單色相機屬於[顯微鏡模組](microscope.md)，兩者分別提供廣域同局部影像。

## DropLogic 控制

`system.camera` 用 `CameraModule`、`CameraV1` 同 HIKROBOT MVS runtime，提供影像擷取、曝光同增益控制，以及擷取狀態查詢。概覽相機設定喺 `camera_settings`，顯微鏡喺 `microscope_settings`。目前裝置索引分別係 0 同 1。

`BOXMini` → `CameraModule` → `CameraV1`

## 配置

`config.json`: `camera_settings`. 裝置設定同校準請睇[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
