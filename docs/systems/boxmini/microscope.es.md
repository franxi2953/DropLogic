# BOXMini — Microscopio

## Papel en este montaje

Conservamos el objetivo 4×, las lentes de tubo y el condensador de iluminación originales. Un mecanismo motorizado de dos posiciones permite alternar entre campo claro y fluorescencia FAM. Un LED de 490 nm proporciona la excitación y una cámara monocroma HIKROBOT MV-CS050-60GM sustituye a la cámara original del microscopio.

![Fotografía del microscopio adaptado y sección de su recorrido óptico](../../assets/hardware/boxmini-microscope.webp)

*El microscopio montado y su recorrido óptico, combinando la óptica conservada con el mecanismo de filtros, la iluminación y la cámara añadidos.*

## Control en DropLogic

`system.microscope` utiliza `MicroscopeModule` y `MicroscopeV1`. Gestiona la cámara del microscopio, su exposición y la selección del canal óptico. El selector utiliza un servo controlado por puerto serie mediante un XIAO ESP32C3. Los canales son `Brightfield` y `FAM`, seleccionados mediante `microscope_settings.current_channel`. La iluminación se controla por separado con el [módulo de iluminación](light.md).

`BOXMini` → `MicroscopeModule` → `MicroscopeV1`

## Configuración

`config.json`: `microscope_settings`. Consulta [Configuración](../../configuration.md) para los dispositivos y su calibración.

Volver a [BOXMini](index.md).
