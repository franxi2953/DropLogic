# BOXMini — Front Panel

## Role in this setup

The optional front panel is an LED display for text, expressions and instrument status. It provides visual feedback about actions such as imaging, movement and heating; it is separate from the fluid-handling and imaging hardware.

## Control in DropLogic

`system.front_panel` is created only when `front_panel.enabled` is true. It uses `FrontPanelModule` with the `DroptiBotV1` implementation. The module can display text and expressions and react to system actions. When an MCP runtime already owns the panel, `BOXMini` can share that handler and return control when it closes.

`BOXMini` → `FrontPanelModule` → `DroptiBotV1`

## Configuration

`config.json`: `front_panel`. See [Configuration](../../configuration.md) for device settings and calibration.

Back to [BOXMini](index.md).
