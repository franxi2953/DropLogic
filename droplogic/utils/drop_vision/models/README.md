# Vision models

This directory contains the models used by the vision modules:

- `droplets.pt`: default YOLO11 model for `DropletDetector` and the droplet stage of `CondensateDetector`.
- `condensates.pt`: default YOLO11 model for condensate detection in `CondensateDetector`.

Both checkpoints record AGPL-3.0 in their metadata. See [Ultralytics licensing](https://www.ultralytics.com/license) and the repository's `THIRD_PARTY_NOTICES.md`; DropLogic's MIT license does not replace the model terms.

Keep these filenames when replacing the bundled models. To use models stored elsewhere, pass `model_path` to `DropletDetector`, or `droplet_model_path` and `condensate_model_path` to `CondensateDetector`.

Models must be compatible with the installed `ultralytics` version and the detector's expected classes and task. The detectors use an input size of 640 by default; configure `image_size` for your model as needed.

To try the droplet detector, supply a local microscopy image at `droplogic/utils/drop_vision/test_images/test.jpg` and run this command from the repository root:

```bash
python -m droplogic.utils.drop_vision.test_detector
```

Test images and generated detection output are local files excluded from Git. If loading fails, check that the selected model exists and that `ultralytics` and its PyTorch dependencies are installed.
