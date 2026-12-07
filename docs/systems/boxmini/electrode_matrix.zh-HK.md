# BOXMini — 電極矩陣

## 喺呢個裝置嘅作用

AM16K 晶片有 128 × 128 個可獨立定址嘅電極。我哋用 [DMLite](https://github.com/ACXELTEK/DM-lite-4K) 取代原 BOXmini 矩陣控制器，因為佢開源而且較便宜。原控制器閉源，冇公開嘅程式整合文件。

用 DMLite 之後，獨立 DMLite 系統同改裝 BOXmini 可以共用同一控制器及 Python 適配器，唔使維護兩個唔同控制器嘅整合。呢個例子亦展示點樣將 DMLite 整合到其他實驗室硬件：用戶可以重用電極控制模組，再為自己嘅裝置寫封裝模組。

## DropLogic 控制

`system.electrode_matrix` 透過 `ElectrodeMatrixModule` 同 `DMLite` 實現套用電極圖案、設定電壓同清空矩陣。`AdvancedDrop` 透過呢個模組執行液滴操作。實現同較細嘅 DMLite 系統共用，原生 runtime 請睇 [DMLite 電極矩陣](../dmlite/electrode_matrix.md)。

`BOXMini` → `ElectrodeMatrixModule` → `DMLite`

## 配置

`config.json`: `electrode_matrix`. 裝置設定同校準請睇[配置](../../configuration.md)。

返回 [BOXMini](index.md)。
