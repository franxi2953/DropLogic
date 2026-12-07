# BOXMini — Temperatura

## Papel en este montaje

Sustituimos el soporte de cobre original por una cámara con recirculación de aire que rodea el cartucho y su conector eléctrico. El Peltier existente calienta o enfría el aire y un ventilador lo hace circular para mejorar la uniformidad térmica. Una ventana de vidrio con ITO conectada a tierra permite observar desde arriba y proporciona apantallamiento electrostático.

![Incubador adaptado con una sección de la ventana ITO, el cartucho, el ventilador, el Peltier y la circulación del aire](../../assets/hardware/boxmini-incubator.webp)

*El incubador adaptado y sus componentes principales. Las flechas representan la recirculación del aire de forma esquemática.*

## Control en DropLogic

`system.temperature` establece la temperatura objetivo y lee la temperatura del controlador. El sistema `BOXMini` actual selecciona `TemperatureModule` con `TemperatureV1`; los objetivos se envían mediante `temperature.target`. El diseño físico de la cámara y la implementación del controlador son partes distintas del módulo. La lectura corresponde al sensor del controlador, no a una medida individual de cada gota.

`BOXMini` → `TemperatureModule` → `TemperatureV1`

## Configuración

`config.json`: `temperature`. Consulta [Configuración](../../configuration.md) para los dispositivos y su calibración.

Volver a [BOXMini](index.md).
