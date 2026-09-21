# 视觉和校正

Vision helpers 是可选的。只有当系统具备所需的 camera、microscope 和/或 XY stage 模块时，它们才工作。

Simulator 和 DMLite 工作流仍可使用 debug modes 和逻辑校正工具。

## 验证液滴

`verify_droplets()` 通过显微镜/YOLO 检查液滴存在。省略 `frame_idx` 时，使用最后实际应用的帧及其活跃液滴，而不是计划末尾或执行器的下一帧游标。调用前暂停执行。

```python
results, frame_files = system.advanced_drop.verify_droplets(
    droplet_ids=[1, 2],
    save_frames_path="runs/verification_frames",
)
```

没有已执行的计划时，可指定已注册液滴的预期左上角 `[row, col]`：

```python
results, frame_files = system.advanced_drop.verify_droplets(
    expected_positions={1: [34, 42]},
    save_frames_path="runs/verification_frames",
)
```

液滴形状必须已注册，以便显微镜对准中心。此调用不会创建液体或修改逻辑位置。省略 `droplet_ids` 检查全部目标，或传入子集。不能同时提供 `expected_positions` 和 `frame_idx`。显式帧号属于最后应用的计划；未来或未应用的帧会被拒绝。旧帧号表示在历史坐标检查当前液体，并非读取历史图像。

MCP 工具接受相同参数（JSON 键如 `"1"`），返回 `validation_results`、`frame_files`、`stage_movements`、解析后的 `frame_idx`、`position_source`、`expected_positions` 和 `simulated`。MCP 相对路径位于托管捕获目录；直接 Python 调用使用给定文件路径。

Python 方法返回：

- `results`：从 `droplet_id` 到 `True` 或 `False`。
- `frame_files`：提供 `save_frames_path` 时保存的图像路径。

要求：

- XY stage module
- camera 或 microscope module
- 初始化过的 `DropletPositionValidator`
- 正常工作的显微镜 streamer 和已加载的液滴 YOLO 模型（真实验证）

验证会移动 stage 并临时改变成像/照明。真实检查应保存图像；没有可用图像的 `False` 不能证明液体不存在。检测只能确认预期中心附近的液滴存在，不能确认液滴身份。

没有硬件视觉时，可以用 debug mode 测试 recovery logic：

```python
results, frame_files = ad.verify_droplets(
    expected_positions={1: [34, 42]},
    debug=True,
    save_frames_path="runs/debug_verification",
)
```

`debug=True` 返回模拟布尔值和可选黑色图像，不执行 YOLO。先注册液滴 1 的形状；此例无需已执行的计划。

## 校正逻辑位置

当物理液滴位于 planner 认为位置以外的电极时，使用 `correct_droplet_position()`。

```python
ad.correct_droplet_position(
    droplet_id=1,
    correct_pos=(34, 42),
)
```

它会追加 correction frame，更新液滴 trajectory，并更新液滴对象的当前 corner。协议脚本中不要直接赋值 `droplet.origin_corner = ...`。

## 将 Stage 移到液滴中心

```python
ok = ad.move_to_droplet_center(
    droplet_id=1,
    wait_before_check=0.5,
    wait_after_check=0.5,
)
```

它计算液滴中心，转换为 stage coordinates，更新 `xy_stage.position`，并等待移动完成。

## 检测 Condensates

`detect_condensates()` 在传入 frame 或新捕获的 microscope frames 上运行液滴和 condensate detection。

```python
results, annotated = ad.detect_condensates(
    confidence_threshold=0.25,
    crop_droplet=True,
    crop_padding=50,
    return_annotated=True,
    save_image_path="runs/condensates.png",
)
```

返回 `results` 和可选的 annotated image。`debug=True` 会创建 mock detections。

当 `frame=None` 时，函数会通过系统 camera/microscope pathway 捕获 fluorescence 和 brightfield frames，并尝试恢复之前的 microscope/light settings。
