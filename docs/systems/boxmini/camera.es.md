# BOXMini — Cámara

## Papel en este montaje

El módulo de cámara proporciona la vista general del cartucho. Es independiente del recorrido óptico ampliado, cuya cámara monocroma pertenece al [módulo de microscopio](microscope.md). Así, el sistema dispone de una vista amplia y otra de una región más pequeña.

## Control en DropLogic

`system.camera` utiliza `CameraModule` y `CameraV1` con el runtime MVS de HIKROBOT. Permite capturar imágenes, ajustar exposición y ganancia y consultar el estado de adquisición. La vista general se configura en `camera_settings` y el microscopio en `microscope_settings`. La implementación actual utiliza los índices de dispositivo 0 y 1 para la cámara general y la del microscopio, respectivamente.

`BOXMini` → `CameraModule` → `CameraV1`

## Configuración

`config.json`: `camera_settings`. Consulta [Configuración](../../configuration.md) para los dispositivos y su calibración.

Volver a [BOXMini](index.md).
