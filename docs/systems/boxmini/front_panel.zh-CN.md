# BOXMini — 前面板

## 在此装置中的作用

可选 LED 前面板显示文字、表情和仪器状态，为成像、移动及加热等动作提供视觉提示，独立于液滴操作和光学硬件。

## DropLogic 控制

仅在 `front_panel.enabled` 为真时创建 `system.front_panel`。它使用 `FrontPanelModule` 和 `DroptiBotV1`，支持文字、表情及动作提示。如果 MCP 已管理面板，`BOXMini` 可以共享该控制对象，并在关闭后归还控制权。

`BOXMini` → `FrontPanelModule` → `DroptiBotV1`

## 配置

`config.json`: `front_panel`. 设备设置和校准见[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
