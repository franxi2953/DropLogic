# 硬件

DropLogic 透過硬件模組整合電極驅動、定位、影像擷取同溫度控制。呢度介紹嘅係實驗中使用嘅**改裝 BOXmini**：保留原有 XYZ 平台同部分光學組件，並針對液滴控制、孵育同螢光成像作出改裝。

原裝儀器同有源矩陣晶片來自 [ACX Instruments](https://www.acxinst.com/products)。DropLogic 提供 Python 控制同整合層；下方展示嘅係呢啲模組嘅其中一種硬件配置。

## 硬件同模組

| 子系統 | 保留或改裝嘅硬件 | DropLogic 模組 |
| --- | --- | --- |
| 液滴驅動 | AM16K 有源矩陣晶片；用 [DMLite 控制器](https://github.com/ACXELTEK/DM-lite-4K) 取代原本嘅矩陣控制器 | `electrode_matrix` |
| 定位 | 保留 BOXmini 原有 XYZ 平台，用嚟將晶片移到成像位置 | `xy_stage` |
| 溫度 | 將原有 Peltier 元件整合到新嘅循環空氣孵育腔 | `temperature` |
| 顯微成像 | 保留原有物鏡同部分光路，加入切換明場同 FAM 螢光嘅電動濾光塊機構 | `microscope` |
| 影像擷取 | 用單色相機取代原本嘅相機 | `camera` |
| 照明 | 為改裝顯微鏡加入 490 nm LED 同 USB 控制嘅驅動器 | `light` |

`BOXMini` 系統將呢啲模組組合起嚟，令實驗流程可以透過同一個控制介面移動液滴、定位晶片、設定溫度同擷取影像。

## 孵育腔

我哋將原有銅製加熱座換成一個同時包圍晶片同電連接器嘅腔體。風扇令經 Peltier 元件加熱或冷卻嘅空氣循環，改善晶片各處嘅溫度均勻性。接地嘅 ITO 鍍膜玻璃窗口容許由上方成像，同時提供靜電屏蔽。

![改裝孵育器嘅分解圖同剖面圖，展示晶片、ITO 窗口、風扇、Peltier 元件同循環氣流](assets/hardware/boxmini-incubator.webp)

*改裝孵育器同主要組件。剖面入面嘅箭嘴示意空氣循環方向。*

## 明場同螢光成像

我哋保留原有 4× 物鏡、鏡筒透鏡同照明聚光鏡，並加入電動濾光塊切換機構，喺明場同 FAM 螢光成像之間切換。490 nm LED 提供激發光，單色相機擷取影像。DropLogic 透過相應模組控制通道選擇、照明同影像擷取。

![改裝顯微鏡相片同光路剖面圖，標示相機、濾光塊切換機構、照明同物鏡](assets/hardware/boxmini-microscope.webp)

*組裝好嘅顯微鏡同光路。原有光學組件配合新增濾光機構、照明同單色相機使用。*

## 其他配置

呢個 BOXmini 展示咗硬件模組嘅其中一種組合方式。較簡單嘅 [DMLite 系統](systems/dmlite/index.md) 只用電極矩陣模組，而[模擬器](systems/simulator.md) 提供純軟件環境。其他系統可以組合現有模組，再按需要加入特定裝置嘅實現。

軟件結構請睇[系統同模組](systems/index.md)，實現方法請睇[建立新系統](creating_systems.md)。
