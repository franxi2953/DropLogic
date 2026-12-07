# BOXMini — 温度

## 在此装置中的作用

用循环空气孵育腔替换原铜制加热座，同时包围芯片及电连接器。保留 Peltier 元件加热或冷却空气，由风扇循环以改善温度均匀性。接地的 ITO 镀膜玻璃窗口允许从上方成像并提供静电屏蔽。

![改装孵育腔及剖面，展示 ITO 窗口、芯片、风扇、Peltier 元件和气流](../../assets/hardware/boxmini-incubator.webp)

*改装孵育腔及主要组件。箭头示意循环气流。*

## DropLogic 控制

`system.temperature` 设置目标并读取控制器温度。当前 `BOXMini` 使用 `TemperatureModule` 和 `TemperatureV1`，目标路径为 `temperature.target`。腔体设计和控制器实现是不同部分。读数来自控制器传感器，并非每个液滴的单独测量。

`BOXMini` → `TemperatureModule` → `TemperatureV1`

## 配置

`config.json`: `temperature`. 设备设置和校准见[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
