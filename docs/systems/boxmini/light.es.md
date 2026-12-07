# BOXMini — Iluminación

## Papel en este montaje

El equipo combina iluminación anular para la cámara general e iluminación coaxial a través del microscopio. Para el microscopio adaptado, sustituimos el LED blanco original por uno de 490 nm con un controlador Thorlabs UPLED que proporciona la excitación de fluorescencia.

## Control en DropLogic

`system.light` utiliza `LightModule`. El montaje con UPLED utiliza `LightV2`, que controla la conexión de la iluminación anular y el controlador LED independiente. Las intensidades se ajustan mediante `light_settings.ring_intensity` y `light_settings.coaxial_intensity`. La selección del canal corresponde al [módulo de microscopio](microscope.md).

`BOXMini` → `LightModule` → `LightV2`

## Configuración

`config.json`: `light_settings`. Consulta [Configuración](../../configuration.md) para los dispositivos y su calibración.

Volver a [BOXMini](index.md).
