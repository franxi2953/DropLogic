# BOXMini — 前面板

## 喺呢個裝置嘅作用

可選 LED 前面板顯示文字、表情同儀器狀態，為成像、移動同加熱等動作提供視覺提示，同液滴操作及光學硬件分開。

## DropLogic 控制

只喺 `front_panel.enabled` 為真時建立 `system.front_panel`。佢用 `FrontPanelModule` 同 `DroptiBotV1`，支援文字、表情同動作提示。如果 MCP 已經管理面板，`BOXMini` 可以共用控制物件，並喺關閉後交還控制權。

`BOXMini` → `FrontPanelModule` → `DroptiBotV1`

## 配置

`config.json`: `front_panel`. 裝置設定同校準請睇[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
