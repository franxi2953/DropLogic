# Hardware

DropLogic integra la actuación de electrodos, el posicionamiento, la adquisición de imágenes y el control de temperatura mediante módulos de hardware. La plataforma que mostramos aquí es el **BOXmini modificado** que utilizamos en nuestros experimentos: conserva la plataforma XYZ y parte de la óptica original, con adaptaciones para controlar las gotas, incubarlas y obtener imágenes de fluorescencia.

El instrumento original y los cartuchos de matriz activa son de [ACX Instruments](https://www.acxinst.com/products). DropLogic aporta la capa de control e integración en Python; el hardware que se muestra a continuación es una configuración concreta de esos módulos.

## Hardware y módulos

| Subsistema | Hardware conservado o adaptado | Módulo de DropLogic |
| --- | --- | --- |
| Actuación de gotas | Cartucho de matriz activa AM16K; un [controlador DMLite](https://github.com/ACXELTEK/DM-lite-4K) sustituye al controlador original de la matriz | `electrode_matrix` |
| Posicionamiento | Plataforma XYZ original del BOXmini, que posiciona el cartucho para obtener imágenes | `xy_stage` |
| Temperatura | Peltier existente integrado en una nueva cámara de incubación con recirculación de aire | `temperature` |
| Microscopía | Objetivo original y parte del recorrido óptico, con un selector motorizado para campo claro y fluorescencia FAM | `microscope` |
| Adquisición de imágenes | Cámara monocroma que sustituye a la cámara original | `camera` |
| Iluminación | LED de 490 nm y controlador USB para el microscopio adaptado | `light` |

El sistema `BOXMini` reúne estos módulos para que un protocolo pueda mover gotas, posicionar el cartucho, fijar la temperatura y adquirir imágenes desde una misma interfaz de control.

## Cámara de incubación

Sustituimos el soporte de cobre original por una cámara que rodea tanto el cartucho como su conector eléctrico. Un ventilador hace circular el aire calentado o enfriado por el Peltier para mejorar la uniformidad de temperatura en el cartucho. Una ventana de vidrio con ITO conectada a tierra permite observarlo desde arriba y proporciona apantallamiento electrostático.

![Vista del incubador adaptado y sección que muestra el cartucho, la ventana de ITO, el ventilador, el Peltier y la recirculación del aire](assets/hardware/boxmini-incubator.webp)

*El incubador adaptado, con una guía simplificada de sus componentes. Las flechas de la sección representan la recirculación del aire de forma esquemática.*

## Imágenes de campo claro y fluorescencia

Conservamos el objetivo 4×, las lentes de tubo y el condensador de iluminación originales, y añadimos un selector motorizado de cubos de filtros para alternar entre campo claro y fluorescencia FAM. Un LED de 490 nm proporciona la excitación y una cámara monocroma registra las imágenes. DropLogic controla la selección del canal, la iluminación y la adquisición mediante los módulos correspondientes.

![Fotografía del microscopio adaptado junto a una sección óptica que identifica la cámara, el selector de filtros, la iluminación y el objetivo](assets/hardware/boxmini-microscope.webp)

*El microscopio montado y su recorrido óptico. La óptica original se combina con el mecanismo de filtros, la iluminación y la cámara monocroma añadidos.*

## Otras configuraciones

Este BOXmini es un ejemplo de cómo se combinan los módulos de hardware. El [sistema DMLite](systems/dmlite/index.md), más sencillo, utiliza únicamente el módulo de matriz de electrodos, mientras que el [Simulador](systems/simulator.md) ofrece un entorno completamente software. Otros sistemas pueden combinar módulos existentes y añadir implementaciones para sus dispositivos.

Consulta [Sistemas y módulos](systems/index.md) para conocer la estructura del software y [Crear sistemas nuevos](creating_systems.md) para la guía de implementación.
