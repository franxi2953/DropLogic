# BOXMini — XYZ 平台

## 在此装置中的作用

保留原装 BOXmini XYZ 平台。X、Y 将目标区域移动到显微镜下，Z 调节焦点。平台移动芯片，而电极矩阵移动芯片上的液滴。

## DropLogic 控制

`system.xy_stage` 使用 `XYStageModule` 和 `XYStageV1`，提供定位、归零、连续运动及运动状态查询。状态路径为 `xy_stage.position` 和 `xy_stage.continuous_movement`。电极与平台坐标转换见[硬件工具](../../utilities/hardware_utilities.md)。

`BOXMini` → `XYStageModule` → `XYStageV1`

## 配置

`config.json`: `xy_stage`. 设备设置和校准见[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
