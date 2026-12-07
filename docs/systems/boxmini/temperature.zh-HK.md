# BOXMini — 溫度

## 喺呢個裝置嘅作用

用循環空氣孵育腔取代原銅製加熱座，同時包圍晶片同電連接器。保留 Peltier 元件加熱或冷卻空氣，由風扇循環以改善溫度均勻性。接地嘅 ITO 鍍膜玻璃窗口容許由上方成像，亦提供靜電屏蔽。

![改裝孵育腔同剖面，展示 ITO 窗口、晶片、風扇、Peltier 元件同氣流](../../assets/hardware/boxmini-incubator.webp)

*改裝孵育腔同主要組件。箭嘴示意循環氣流。*

## DropLogic 控制

`system.temperature` 設定目標並讀取控制器溫度。目前 `BOXMini` 用 `TemperatureModule` 同 `TemperatureV1`，目標路徑係 `temperature.target`。腔體設計同控制器實現係唔同部分。讀數來自控制器感測器，唔係每粒液滴嘅獨立測量。

`BOXMini` → `TemperatureModule` → `TemperatureV1`

## 配置

`config.json`: `temperature`. 裝置設定同校準請睇[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
