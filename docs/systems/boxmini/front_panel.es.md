# BOXMini — Panel frontal

## Papel en este montaje

El panel frontal opcional es una pantalla LED para mostrar texto, expresiones y el estado del instrumento. Da información visual sobre acciones como adquirir imágenes, mover o calentar; es independiente de la manipulación de gotas y del sistema óptico.

## Control en DropLogic

`system.front_panel` solo se crea si `front_panel.enabled` está activado. Utiliza `FrontPanelModule` con la implementación `DroptiBotV1`. Puede mostrar texto y expresiones y reaccionar a las acciones del sistema. Si el runtime MCP ya controla el panel, `BOXMini` puede compartir ese controlador y devolverle el control al cerrarse.

`BOXMini` → `FrontPanelModule` → `DroptiBotV1`

## Configuración

`config.json`: `front_panel`. Consulta [Configuración](../../configuration.md) para los dispositivos y su calibración.

Volver a [BOXMini](index.md).
