# BOXMini

`BOXMini` 控制經過改裝嘅 [ACX Instruments BOXmini](https://www.acxinst.com/products)，由下方列出嘅七個模組組成。硬件改裝同配合 DropLogic 嘅使用方式見[平台論文](#platform-paper)，論文目前準備中。

!!! info "硬件來源"
    原裝 BOXmini 儀器同 AM16K 有源矩陣晶片來自 [ACX Instruments](https://www.acxinst.com/products)。圖中展示我哋對呢部儀器嘅改裝。

我哋用 DMLite 取代原矩陣控制器，並改裝顯微鏡同承載晶片嘅平台組件。顯微鏡支援明場同 FAM 螢光成像；平台保留 XYZ 運動機構，但喺晶片同連接器周圍加入新嘅孵育腔。

<div class="grid cards" markdown>

-   [![晶片平台同孵育腔](../../assets/hardware/boxmini-incubator.webp)](temperature.md)

    **[晶片平台同孵育腔](temperature.md)**

-   [![顯微鏡同螢光成像](../../assets/hardware/boxmini-microscope.webp)](microscope.md)

    **[顯微鏡同螢光成像](microscope.md)**

</div>

## 建立類似系統

我哋明白，完全複製呢套 BOXmini 裝置可能比較困難。呢個例子旨在展示呢啲模組結合有源矩陣數碼微流控同 DropLogic 可以做到啲乜，並為其他硬件實現提供參考。

對未來用戶而言，較簡單嘅路線可能係將 [DMLite](../dmlite/index.md) 整合到自己嘅實驗室設備，為平台、相機、照明同溫度控制器寫封裝模組。咁就可以用實驗室現有裝置提供類似 BOXMini 模組嘅功能。[建立新系統](../../creating_systems.md)介紹點樣接入 DropLogic。

亦可以好似我哋咁改裝現有 BOXmini，不過可能要做更多工作。如果想採用呢條路線，可以[聯絡我哋](https://github.com/franxi2953)討論改裝。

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

!!! warning "電容回饋 — 開發中"
    [電容回饋仍然開發中，目前未喺 BOXMini 提供。](capacitive_feedback.md)

## 使用系統

`BOXMini` 繼承 `DropSystem`，組合下列模組，並提供 `AdvancedDrop` 規劃以及矩陣同相機視覺化。系統透過狀態更新將命令送去相應模組。

!!! warning "驅動程式同配置"
    請安裝[安裝指南](../../installation.md)中嘅裝置驅動同原生 runtime，並喺[配置](../../configuration.md)設定裝置同校準。DMLite 適配器支援多個平台，唔代表整個 BOXmini 裝置有相同嘅平台兼容性。

```python
from droplogic.hardware.box_mini1 import BOXMini

system = BOXMini(config_file="config.json")
```

## 參考文獻

<span id="platform-paper"></span>

*Agent-Orchestrated Molecular Biology on Reprogrammable Active-Matrix Digital Microfluidics.* Paper in preparation.
