# BOXMini — XYZ 平台

## 喺呢個裝置嘅作用

保留原裝 BOXmini XYZ 平台。X、Y 將目標區域移到顯微鏡下，Z 調節焦點。平台移動晶片，電極矩陣就移動晶片上嘅液滴。

## DropLogic 控制

`system.xy_stage` 用 `XYStageModule` 同 `XYStageV1`，提供定位、歸零、連續移動同運動狀態查詢。狀態路徑係 `xy_stage.position` 同 `xy_stage.continuous_movement`。電極同平台坐標轉換請睇[硬件工具](../../utilities/hardware_utilities.md)。

`BOXMini` → `XYStageModule` → `XYStageV1`

## 配置

`config.json`: `xy_stage`. 裝置設定同校準請睇[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
