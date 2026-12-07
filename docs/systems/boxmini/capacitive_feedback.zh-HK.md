# BOXMini — 電容回饋

## 喺呢個裝置嘅作用

系統亦會建立 `CapacitiveFeedbackModule`。目前實現只讀取系統狀態入面已有嘅值，用 10 × 10 網格，唔會從電容感測器擷取量度。

## DropLogic 控制

`system.capacitive_feedback.read_feedback(x, y)` 讀取指定位置嘅儲存值。呢個介面唔代表即時液滴偵測或已驗證嘅閉環回饋。模組版本係 `CapacitiveFeedbackV1`。

`BOXMini` → `CapacitiveFeedbackModule` → `CapacitiveFeedbackV1`

返回 [BOXMini](index.md)。
