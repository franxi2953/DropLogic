# BOXMini

`BOXMini` is the DropLogic system for the modified BOXmini used in our experiments. It brings together electrode actuation, positioning, imaging, illumination and temperature control. The original XYZ stage and part of the optics are retained; the matrix controller, incubation chamber and fluorescence imaging setup are adapted.

!!! info "Hardware origin"
    The base BOXmini instrument and AM16K active-matrix cartridges are from [ACX Instruments](https://www.acxinst.com/products). This section describes our modified setup and the Python modules that control it. The adaptations shown here are specific to this build.

## Modules

| Modules | Role in this setup |
| --- | --- |
| [Electrode Matrix](electrode_matrix.md) | Actuation through the replacement DMLite controller. |
| [XYZ Stage](xy_stage.md) | Original stage for positioning and focus. |
| [Microscope](microscope.md) | Adapted brightfield and FAM imaging. |
| [Camera](camera.md) | Overview imaging of the cartridge. |
| [Illumination](light.md) | Ring illumination and microscope excitation. |
| [Temperature](temperature.md) | Recirculating-air incubator around the cartridge and connector. |
| [Front Panel](front_panel.md) | Optional status display. |
| [Capacitive Feedback](capacitive_feedback.md) | Stored-state reader; no live sensing implementation. |

Each module page describes its hardware, its role in the system and the relevant software interface. The figures focus on the incubation and microscope adaptations.

## Using the system

`BOXMini` derives from `DropSystem` and composes the modules below. It also provides `AdvancedDrop` planning and matrix and camera visualizers. Hardware commands are routed to the relevant module through the system state.

!!! warning "Hardware drivers and configuration"
    Install the device drivers and native runtimes described in [Installation](../../installation.md), and configure the connected devices and calibration in [Configuration](../../configuration.md). The DMLite adapter supports several host platforms; that does not imply that the complete BOXmini setup has the same platform support.

```python
from droplogic.hardware.box_mini1 import BOXMini

system = BOXMini(config_file="config.json")
```
