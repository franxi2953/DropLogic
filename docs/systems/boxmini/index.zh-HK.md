# BOXMini

`BOXMini` 係實驗中改裝 BOXmini 嘅 DropLogic 系統，整合電極驅動、定位、成像、照明同溫度控制。我哋保留原有 XYZ 平台同部分光學組件，並改裝矩陣控制器、孵育腔同螢光成像裝置。

!!! info "硬件來源"
    原裝 BOXmini 儀器同 AM16K 有源矩陣晶片來自 [ACX Instruments](https://www.acxinst.com/products)。本節介紹我哋嘅改裝裝置同 Python 控制模組；圖中改裝只對應呢個配置。

## 模組

| 模組 | 喺呢個裝置嘅作用 |
| --- | --- |
| [電極矩陣](electrode_matrix.md) | 透過取代原控制器嘅 DMLite 驅動電極。 |
| [XYZ 平台](xy_stage.md) | 保留原平台，用嚟定位同調焦。 |
| [顯微鏡](microscope.md) | 改裝嘅明場同 FAM 螢光成像。 |
| [相機](camera.md) | 晶片概覽成像。 |
| [照明](light.md) | 環形照明同顯微鏡激發光。 |
| [溫度](temperature.md) | 包圍晶片同連接器嘅循環空氣孵育腔。 |
| [前面板](front_panel.md) | 可選狀態顯示屏。 |
| [電容回饋](capacitive_feedback.md) | 讀取已儲存狀態；未實現即時電容擷取。 |

各模組頁面介紹硬件、用途同軟件介面。圖示重點展示孵育腔同顯微鏡嘅改裝。

## 使用系統

`BOXMini` 繼承 `DropSystem`，組合下列模組，並提供 `AdvancedDrop` 規劃以及矩陣同相機視覺化。系統透過狀態更新將命令送去相應模組。

!!! warning "驅動程式同配置"
    請安裝[安裝指南](../../installation.md)中嘅裝置驅動同原生 runtime，並喺[配置](../../configuration.md)設定裝置同校準。DMLite 適配器支援多個平台，唔代表整個 BOXmini 裝置有相同嘅平台兼容性。

```python
from droplogic.hardware.box_mini1 import BOXMini

system = BOXMini(config_file="config.json")
```
