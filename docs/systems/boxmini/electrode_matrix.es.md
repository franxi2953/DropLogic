# BOXMini — Matriz de electrodos

## Papel en este montaje

El cartucho AM16K contiene una matriz de 128 × 128 electrodos direccionables individualmente. Sustituimos el controlador original del BOXmini por [DMLite](https://github.com/ACXELTEK/DM-lite-4K) porque es de código abierto y más barato. El controlador original es cerrado y no dispone de documentación pública para su integración programática.

Utilizar DMLite permite usar el mismo controlador y adaptador Python tanto en el sistema DMLite independiente como en el BOXmini modificado, en lugar de mantener integraciones para dos controladores distintos. También muestra cómo integrar DMLite en otros equipos de laboratorio: los usuarios pueden reutilizar el módulo de control de electrodos y escribir wrappers para sus propios dispositivos.

## Control en DropLogic

`system.electrode_matrix` aplica patrones de electrodos, establece los voltajes de operación y limpia la matriz. `AdvancedDrop` utiliza este módulo para ejecutar operaciones con gotas. `ElectrodeMatrixModule` utiliza la implementación `DMLite`, compartida con el sistema DMLite más sencillo. Los runtimes nativos se describen en [Matriz de electrodos de DMLite](../dmlite/electrode_matrix.md).

`BOXMini` → `ElectrodeMatrixModule` → `DMLite`

## Configuración

`config.json`: `electrode_matrix`. Consulta [Configuración](../../configuration.md) para los dispositivos y su calibración.

Volver a [BOXMini](index.md).
