# 視覺同修正

Vision helpers 係可選嘅。只有當系統具備所需嘅 camera、microscope 同/或 XY stage 模組時，佢哋先工作。

Simulator 同 DMLite 工作流仍然可以使用 debug modes 同邏輯修正工具。

## 驗證液滴

`verify_droplets()` 透過顯微鏡/YOLO 檢查液滴存在。省略 `frame_idx` 時會用最後實際套用嘅幀同其活躍液滴，唔係計劃尾端或執行器下一幀嘅游標。呼叫前要暫停執行。

```python
results, frame_files = system.advanced_drop.verify_droplets(
    droplet_ids=[1, 2],
    save_frames_path="runs/verification_frames",
)
```

未有已執行計劃時，可以指定已註冊液滴嘅預期左上角 `[row, col]`：

```python
results, frame_files = system.advanced_drop.verify_droplets(
    expected_positions={1: [34, 42]},
    save_frames_path="runs/verification_frames",
)
```

液滴形狀必須已註冊，顯微鏡先可以對準中心。呢個呼叫唔會建立液體或更改邏輯位置。省略 `droplet_ids` 會檢查全部目標，亦可傳入子集。唔可以同時提供 `expected_positions` 同 `frame_idx`。指定幀號屬於最後套用嘅計劃；未套用或未來嘅幀會被拒絕。舊幀號代表喺歷史座標檢查目前液體，唔係讀取歷史影像。

MCP 工具接受相同參數（JSON 鍵例如 `"1"`），返回 `validation_results`、`frame_files`、`stage_movements`、解析後嘅 `frame_idx`、`position_source`、`expected_positions` 同 `simulated`。MCP 相對路徑位於託管擷取目錄；直接 Python 呼叫使用指定檔案路徑。

Python 方法返回：

- `results`：由 `droplet_id` 到 `True` 或 `False`。
- `frame_files`：提供 `save_frames_path` 時保存嘅圖像路徑。

要求：

- XY stage module
- camera 或 microscope module
- 初始化過嘅 `DropletPositionValidator`
- 正常運作嘅顯微鏡 streamer 同已載入嘅液滴 YOLO 模型（真實驗證）

驗證會移動 stage 同暫時改變成像/照明。真實檢查應保存影像；冇可用影像嘅 `False` 唔能夠證明液體唔存在。檢測只確認預期中心附近有液滴，唔能夠確認液滴身份。

冇硬件視覺時，可以用 `verify_droplets(expected_positions={1: [34, 42]}, debug=True)` 測試 recovery logic。先註冊液滴 1 嘅形狀；毋須已執行計劃。`debug=True` 只返回模擬布爾值同可選黑色影像，唔會執行 YOLO。

## 修正邏輯位置

當物理液滴位於 planner 以為位置以外嘅電極時，使用 `correct_droplet_position()`。

```python
ad.correct_droplet_position(
    droplet_id=1,
    correct_pos=(34, 42),
)
```

佢會追加 correction frame，更新液滴 trajectory，並更新液滴物件嘅目前 corner。protocol script 入面唔好直接賦值 `droplet.origin_corner = ...`。

## 將 Stage 移到液滴中心

```python
ok = ad.move_to_droplet_center(
    droplet_id=1,
    wait_before_check=0.5,
    wait_after_check=0.5,
)
```

佢計算液滴中心，轉換為 stage coordinates，更新 `xy_stage.position`，並等待移動完成。

## 偵測 Condensates

`detect_condensates()` 喺傳入 frame 或新擷取嘅 microscope frames 上運行液滴同 condensate detection。

```python
results, annotated = ad.detect_condensates(
    confidence_threshold=0.25,
    crop_droplet=True,
    crop_padding=50,
    return_annotated=True,
    save_image_path="runs/condensates.png",
)
```

返回 `results` 同可選嘅 annotated image。`debug=True` 會建立 mock detections。

當 `frame=None` 時，函數會透過系統 camera/microscope pathway 擷取 fluorescence 同 brightfield frames，並嘗試恢復之前嘅 microscope/light settings。
