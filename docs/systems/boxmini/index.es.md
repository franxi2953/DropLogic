# BOXMini

`BOXMini` es el sistema de DropLogic para el BOXmini modificado que utilizamos en nuestros experimentos. Integra la actuación de electrodos, el posicionamiento, las imágenes, la iluminación y el control de temperatura. Conservamos la plataforma XYZ y parte de la óptica original, y adaptamos el controlador de la matriz, la cámara de incubación y el montaje de fluorescencia.

!!! info "Origen del hardware"
    El instrumento BOXmini original y los cartuchos de matriz activa AM16K son de [ACX Instruments](https://www.acxinst.com/products). Esta sección describe nuestro montaje modificado y los módulos Python que lo controlan. Las adaptaciones que se muestran corresponden a esta versión del equipo.

## Módulos

| Módulos | Papel en este montaje |
| --- | --- |
| [Matriz de electrodos](electrode_matrix.md) | Actuación mediante el controlador DMLite que sustituye al original. |
| [Plataforma XYZ](xy_stage.md) | Plataforma original para posicionamiento y enfoque. |
| [Microscopio](microscope.md) | Montaje adaptado para campo claro y fluorescencia FAM. |
| [Cámara](camera.md) | Vista general del cartucho. |
| [Iluminación](light.md) | Iluminación anular y excitación del microscopio. |
| [Temperatura](temperature.md) | Incubador con recirculación de aire alrededor del cartucho y el conector. |
| [Panel frontal](front_panel.md) | Pantalla opcional de estado. |
| [Lectura capacitiva](capacitive_feedback.md) | Lectura del estado guardado; sin adquisición capacitiva en vivo. |

Cada página de módulo describe su hardware, su función y la interfaz de software correspondiente. Las figuras se centran en las adaptaciones del incubador y del microscopio.

## Uso del sistema

`BOXMini` hereda de `DropSystem` y reúne los módulos que se describen a continuación. También incorpora la planificación con `AdvancedDrop` y los visualizadores de matriz y cámaras. Los comandos se dirigen al módulo correspondiente a través del estado del sistema.

!!! warning "Controladores y configuración"
    Instala los controladores y runtimes nativos descritos en [Instalación](../../installation.md), y configura los dispositivos y su calibración en [Configuración](../../configuration.md). Que el adaptador DMLite admita varias plataformas no implica que el BOXmini completo tenga esa misma compatibilidad.

```python
from droplogic.hardware.box_mini1 import BOXMini

system = BOXMini(config_file="config.json")
```
