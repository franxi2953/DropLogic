# BOXMini — Lectura capacitiva

## Papel en este montaje

El sistema también instancia `CapacitiveFeedbackModule`. La implementación actual lee valores que ya están guardados en el estado del sistema, utilizando una cuadrícula de 10 × 10. No adquiere medidas de un sensor capacitivo.

## Control en DropLogic

`system.capacitive_feedback.read_feedback(x, y)` consulta el valor guardado en una posición. Esta interfaz no representa detección de gotas en vivo ni un bucle de realimentación demostrado en el BOXmini modificado. La versión del módulo es `CapacitiveFeedbackV1`.

`BOXMini` → `CapacitiveFeedbackModule` → `CapacitiveFeedbackV1`

Volver a [BOXMini](index.md).
