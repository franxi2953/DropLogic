# BOXMini — 电极矩阵

## 在此装置中的作用

AM16K 芯片包含 128 × 128 个可独立寻址的电极。我们用 [DMLite](https://github.com/ACXELTEK/DM-lite-4K) 替换原装 BOXmini 矩阵控制器，以驱动液滴移动和操作。

## DropLogic 控制

`system.electrode_matrix` 通过 `ElectrodeMatrixModule` 和 `DMLite` 实现应用电极图案、设置电压及清空矩阵。`AdvancedDrop` 通过该模块执行液滴操作。与较小的 DMLite 系统共用实现，原生运行时详见 [DMLite 电极矩阵](../dmlite/electrode_matrix.md)。

`BOXMini` → `ElectrodeMatrixModule` → `DMLite`

## 配置

`config.json`: `electrode_matrix`. 设备设置和校准见[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
