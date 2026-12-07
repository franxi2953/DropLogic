# 硬件

DropLogic 通过硬件模块整合电极驱动、定位、图像采集和温度控制。这里介绍的是实验中使用的**改装 BOXmini**：保留原有 XYZ 平台和部分光学组件，并针对液滴控制、孵育和荧光成像进行了改装。

原始仪器和有源矩阵芯片来自 [ACX Instruments](https://www.acxinst.com/products)。DropLogic 提供 Python 控制与集成层；下方展示的是这些模块的一种具体硬件配置。

## 硬件与模块

| 子系统 | 保留或改装的硬件 | DropLogic 模块 |
| --- | --- | --- |
| 液滴驱动 | AM16K 有源矩阵芯片；使用 [DMLite 控制器](https://github.com/ACXELTEK/DM-lite-4K) 替换原矩阵控制器 | `electrode_matrix` |
| 定位 | 保留 BOXmini 原有 XYZ 平台，用于将芯片移动到成像位置 | `xy_stage` |
| 温度 | 将原有 Peltier 元件集成到新的循环空气孵育腔中 | `temperature` |
| 显微成像 | 保留原有物镜及部分光路，加入用于明场和 FAM 荧光切换的电动滤光块机构 | `microscope` |
| 图像采集 | 使用单色相机替换原相机 | `camera` |
| 照明 | 为改装显微镜加入 490 nm LED 和 USB 控制的驱动器 | `light` |

`BOXMini` 系统组合这些模块，让实验流程通过同一个控制接口移动液滴、定位芯片、设定温度和采集图像。

## 孵育腔

我们将原有铜制加热座替换为同时包围芯片和电连接器的腔体。风扇使经过 Peltier 元件加热或冷却的空气循环，以改善芯片各处的温度均匀性。接地的 ITO 镀膜玻璃窗口既允许从上方成像，也提供静电屏蔽。

![改装孵育器的分解图及剖面图，展示芯片、ITO 窗口、风扇、Peltier 元件和循环气流](assets/hardware/boxmini-incubator.webp)

*改装孵育器及其主要组件。剖面中的箭头示意空气循环方向。*

## 明场与荧光成像

我们保留原有 4× 物镜、镜筒透镜和照明聚光镜，并加入电动滤光块切换机构，在明场和 FAM 荧光成像之间切换。490 nm LED 提供激发光，单色相机采集图像。DropLogic 通过相应模块控制通道选择、照明和图像采集。

![改装显微镜照片和光路剖面图，标出相机、滤光块切换机构、照明和物镜](assets/hardware/boxmini-microscope.webp)

*组装后的显微镜及其光路。原有光学组件与新增滤光机构、照明和单色相机组合使用。*

## 其他配置

这个 BOXmini 展示了硬件模块的一种组合方式。更简单的 [DMLite 系统](systems/dmlite/index.md) 仅使用电极矩阵模块，而[模拟器](systems/simulator.md) 提供纯软件环境。其他系统可以组合现有模块，并按需添加面向具体设备的实现。

软件结构见[系统与模块](systems/index.md)，实现方法见[创建新系统](creating_systems.md)。
