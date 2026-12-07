# BOXMini — 電極矩陣

## 喺呢個裝置嘅作用

AM16K 晶片有 128 × 128 個可獨立定址嘅電極。我哋用 [DMLite](https://github.com/ACXELTEK/DM-lite-4K) 取代原裝 BOXmini 矩陣控制器，驅動液滴移動同操作。

## DropLogic 控制

`system.electrode_matrix` 透過 `ElectrodeMatrixModule` 同 `DMLite` 實現套用電極圖案、設定電壓同清空矩陣。`AdvancedDrop` 透過呢個模組執行液滴操作。實現同較細嘅 DMLite 系統共用，原生 runtime 請睇 [DMLite 電極矩陣](../dmlite/electrode_matrix.md)。

`BOXMini` → `ElectrodeMatrixModule` → `DMLite`

## 配置

`config.json`: `electrode_matrix`. 裝置設定同校準請睇[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
