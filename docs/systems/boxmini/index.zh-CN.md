# BOXMini

`BOXMini` 是用于实验中改装 BOXmini 的 DropLogic 系统，整合电极驱动、定位、成像、照明和温度控制。我们保留原有 XYZ 平台和部分光学组件，并改装矩阵控制器、孵育腔和荧光成像装置。

!!! info "硬件来源"
    原装 BOXmini 仪器和 AM16K 有源矩阵芯片来自 [ACX Instruments](https://www.acxinst.com/products)。本节介绍我们的改装装置及其 Python 控制模块；图中改装仅对应此配置。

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
| [电容反馈](capacitive_feedback.md) | 读取已存储状态；尚未实现实时电容采集。 |

各模块页面介绍硬件、用途和软件接口。图示重点展示孵育腔和显微镜的改装。

## 使用系统

`BOXMini` 继承 `DropSystem`，组合下列模块，并提供 `AdvancedDrop` 规划以及矩阵和相机可视化。系统通过状态更新将命令发送到对应模块。

!!! warning "驱动程序与配置"
    请安装[安装指南](../../installation.md)中的设备驱动及原生运行时，并在[配置](../../configuration.md)中设置设备与校准。DMLite 适配器支持多个平台，并不代表整个 BOXmini 装置具有相同的平台兼容性。

```python
from droplogic.hardware.box_mini1 import BOXMini

system = BOXMini(config_file="config.json")
```
