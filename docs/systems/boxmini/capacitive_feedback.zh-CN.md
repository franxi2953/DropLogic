# BOXMini — 电容反馈

## 在此装置中的作用

系统也实例化 `CapacitiveFeedbackModule`。当前实现只读取系统状态中已有的值，使用 10 × 10 网格，不从电容传感器采集测量。

## DropLogic 控制

`system.capacitive_feedback.read_feedback(x, y)` 读取指定位置的存储值。该接口不代表实时液滴检测或已验证的闭环反馈。模块版本为 `CapacitiveFeedbackV1`。

`BOXMini` → `CapacitiveFeedbackModule` → `CapacitiveFeedbackV1`

返回 [BOXMini](index.md)。
