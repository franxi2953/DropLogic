# BOXMini

`BOXMini` controla un [BOXmini de ACX Instruments](https://www.acxinst.com/products) modificado. Está compuesto por los siete módulos que se describen más abajo. Las modificaciones del hardware y su uso con DropLogic se describen en el [paper de la plataforma](#platform-paper), actualmente en preparación.

!!! info "Origen del hardware"
    El instrumento BOXmini original y los cartuchos de matriz activa AM16K son de [ACX Instruments](https://www.acxinst.com/products). Las figuras muestran nuestras modificaciones de ese instrumento.

Sustituimos el controlador original de la matriz por DMLite y modificamos el microscopio y el conjunto de la plataforma que aloja el cartucho. El microscopio permite obtener imágenes de campo claro y fluorescencia FAM; la plataforma conserva el movimiento XYZ, pero incorpora una nueva cámara de incubación alrededor del cartucho y su conector.

<div class="grid cards" markdown>

-   [![Plataforma del cartucho y cámara de incubación](../../assets/hardware/boxmini-incubator.webp)](temperature.md)

    **[Plataforma del cartucho y cámara de incubación](temperature.md)**

-   [![Microscopio e imágenes de fluorescencia](../../assets/hardware/boxmini-microscope.webp)](microscope.md)

    **[Microscopio e imágenes de fluorescencia](microscope.md)**

</div>

## Construir un sistema similar

Reconocemos que reproducir exactamente este montaje del BOXmini puede resultar complicado. Su propósito es mostrar lo que permiten hacer estos módulos junto con la microfluídica digital de matriz activa y DropLogic, y servir como referencia para otros montajes.

Para futuros usuarios, una ruta más sencilla puede ser integrar [DMLite](../dmlite/index.md) en su propio equipo de laboratorio y escribir wrappers para su plataforma, cámaras, iluminación y controlador de temperatura. Así pueden ofrecer funciones similares a las de los módulos de BOXMini con los dispositivos disponibles en su laboratorio. [Crear sistemas nuevos](../../creating_systems.md) explica cómo conectarlos a DropLogic.

También se puede modificar un BOXmini como hemos hecho nosotros, aunque puede requerir más trabajo. Si quieres seguir esa ruta, [contacta con nosotros](https://github.com/franxi2953) para comentar las modificaciones.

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

!!! warning "Lectura capacitiva — En desarrollo"
    [La lectura capacitiva está en desarrollo y todavía no está disponible en BOXMini.](capacitive_feedback.md)

## Uso del sistema

`BOXMini` hereda de `DropSystem` y reúne los módulos descritos arriba. También incorpora la planificación con `AdvancedDrop` y los visualizadores de matriz y cámaras. Los comandos se dirigen al módulo correspondiente a través del estado del sistema.

!!! warning "Controladores y configuración"
    Instala los controladores y runtimes nativos descritos en [Instalación](../../installation.md), y configura los dispositivos y su calibración en [Configuración](../../configuration.md). Que el adaptador DMLite admita varias plataformas no implica que el BOXmini completo tenga esa misma compatibilidad.

```python
from droplogic.hardware.box_mini1 import BOXMini

system = BOXMini(config_file="config.json")
```

## Referencia

<span id="platform-paper"></span>

*Agent-Orchestrated Molecular Biology on Reprogrammable Active-Matrix Digital Microfluidics.* Paper in preparation.
