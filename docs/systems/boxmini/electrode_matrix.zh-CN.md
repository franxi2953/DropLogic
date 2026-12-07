# BOXMini — 电极矩阵

## 在此装置中的作用

AM16K 芯片包含 128 × 128 个可独立寻址的电极。我们用 [DMLite](https://github.com/ACXELTEK/DM-lite-4K) 替换原 BOXmini 矩阵控制器，因为它开源且价格更低。原控制器闭源，没有用于程序化集成的公开文档。

使用 DMLite 后，独立 DMLite 系统和改装 BOXmini 可以共用同一控制器及 Python 适配器，无需维护两个不同控制器的集成。这也展示了如何将 DMLite 集成到其他实验室硬件：用户可以复用电极控制模块，并为自己的设备编写封装模块。

## DropLogic 控制

`system.electrode_matrix` 通过 `ElectrodeMatrixModule` 和 `DMLite` 实现应用电极图案、设置电压及清空矩阵。`AdvancedDrop` 通过该模块执行液滴操作。与较小的 DMLite 系统共用实现，原生运行时详见 [DMLite 电极矩阵](../dmlite/electrode_matrix.md)。

`BOXMini` → `ElectrodeMatrixModule` → `DMLite`

## 配置

`config.json`: `electrode_matrix`. 设备设置和校准见[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
