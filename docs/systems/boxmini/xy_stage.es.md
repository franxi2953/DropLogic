# BOXMini — Plataforma XYZ

## Papel en este montaje

Conservamos la plataforma XYZ original del BOXmini. X e Y sitúan la región de interés bajo el microscopio; Z permite enfocar. La plataforma mueve el cartucho, mientras la matriz de electrodos mueve las gotas sobre su superficie.

## Control en DropLogic

`system.xy_stage` utiliza `XYStageModule` y `XYStageV1`. Ofrece posicionamiento, búsqueda del origen, movimiento continuo y consultas del estado del movimiento. Los comandos del sistema utilizan `xy_stage.position` y `xy_stage.continuous_movement`. La calibración relaciona las coordenadas de los electrodos con las de la plataforma; consulta [Utilidades de hardware](../../utilities/hardware_utilities.md).

`BOXMini` → `XYStageModule` → `XYStageV1`

## Configuración

`config.json`: `xy_stage`. Consulta [Configuración](../../configuration.md) para los dispositivos y su calibración.

Volver a [BOXMini](index.md).
