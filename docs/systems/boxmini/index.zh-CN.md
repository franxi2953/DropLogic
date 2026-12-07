# BOXMini

`BOXMini` 控制经过改装的 [ACX Instruments BOXmini](https://www.acxinst.com/products)，由下方列出的七个模块组成。硬件改装及其与 DropLogic 的使用见[平台论文](#platform-paper)，论文目前正在准备中。

!!! info "硬件来源"
    原装 BOXmini 仪器和 AM16K 有源矩阵芯片来自 [ACX Instruments](https://www.acxinst.com/products)。图中展示我们对该仪器的改装。

我们用 DMLite 替换原矩阵控制器，并改装显微镜和承载芯片的平台组件。显微镜支持明场与 FAM 荧光成像；平台保留 XYZ 运动机构，但在芯片和连接器周围增加新的孵育腔。

<div class="grid cards" markdown>

-   [![芯片平台与孵育腔](../../assets/hardware/boxmini-incubator.webp)](temperature.md)

    **[芯片平台与孵育腔](temperature.md)**

-   [![显微镜与荧光成像](../../assets/hardware/boxmini-microscope.webp)](microscope.md)

    **[显微镜与荧光成像](microscope.md)**

</div>

## 搭建类似系统

我们理解，完全复现这套 BOXmini 装置可能比较困难。这个实例旨在展示这些模块结合有源矩阵数字微流控和 DropLogic 能实现哪些功能，并为其他硬件实现提供参考。

对于未来用户，更简单的路线可能是将 [DMLite](../dmlite/index.md) 集成到自己的实验室设备中，为平台、相机、照明和温度控制器编写封装模块。这样可以用实验室已有的设备实现类似 BOXMini 模块的功能。[创建新系统](../../creating_systems.md)介绍如何连接到 DropLogic。

也可以像我们一样改装现有 BOXmini，不过可能需要更多工作。如果希望采用这条路线，可以[联系我们](https://github.com/franxi2953)讨论改装。

## 模块

| 模块 | 在此装置中的作用 |
| --- | --- |
| [电极矩阵](electrode_matrix.md) | 通过替换原控制器的 DMLite 驱动电极。 |
| [XYZ 平台](xy_stage.md) | 保留原平台，用于定位和调焦。 |
| [显微镜](microscope.md) | 改装的明场及 FAM 荧光成像。 |
| [相机](camera.md) | 芯片概览成像。 |
| [照明](light.md) | 环形照明和显微镜激发光。 |
| [温度](temperature.md) | 包围芯片和连接器的循环空气孵育腔。 |
| [前面板](front_panel.md) | 可选状态显示屏。 |

!!! warning "电容反馈 — 开发中"
    [电容反馈仍在开发中，目前尚未在 BOXMini 中提供。](capacitive_feedback.md)

## 使用系统

`BOXMini` 继承 `DropSystem`，组合下列模块，并提供 `AdvancedDrop` 规划以及矩阵和相机可视化。系统通过状态更新将命令发送到对应模块。

!!! warning "驱动程序与配置"
    请安装[安装指南](../../installation.md)中的设备驱动及原生运行时，并在[配置](../../configuration.md)中设置设备与校准。DMLite 适配器支持多个平台，并不代表整个 BOXmini 装置具有相同的平台兼容性。

```python
from droplogic.hardware.box_mini1 import BOXMini

system = BOXMini(config_file="config.json")
```

## 参考文献

<span id="platform-paper"></span>

*Agent-Orchestrated Molecular Biology on Reprogrammable Active-Matrix Digital Microfluidics.* Paper in preparation.
