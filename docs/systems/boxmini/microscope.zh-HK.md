# BOXMini — 顯微鏡

## 喺呢個裝置嘅作用

保留原有 4× 物鏡、鏡筒透鏡同聚光鏡。新增電動雙位置濾光塊機構，切換明場同 FAM 螢光。490 nm LED 提供激發光，HIKROBOT MV-CS050-60GM 單色相機取代原顯微鏡相機。

![改裝顯微鏡相片同標註光路剖面](../../assets/hardware/boxmini-microscope.webp)

*顯微鏡同光路，將保留嘅光學組件同新增濾光機構、照明及相機組合。*

## DropLogic 控制

`system.microscope` 用 `MicroscopeModule` 同 `MicroscopeV1`，管理顯微鏡相機、曝光同光學通道。XIAO ESP32C3 透過串口控制切換機構嘅伺服馬達。`microscope_settings.current_channel` 支援 `Brightfield` 同 `FAM`。照明由[照明模組](light.md)獨立控制。

`BOXMini` → `MicroscopeModule` → `MicroscopeV1`

## 配置

`config.json`: `microscope_settings`. 裝置設定同校準請睇[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
