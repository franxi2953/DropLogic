# BOXMini

`BOXMini` controls a modified [BOXmini from ACX Instruments](https://www.acxinst.com/products). It is composed of the seven modules listed below. The hardware modifications and its use with DropLogic are described in the [platform paper](#platform-paper), currently in preparation.

!!! info "Hardware origin"
    The original BOXmini instrument and AM16K active-matrix cartridges are from [ACX Instruments](https://www.acxinst.com/products). The figures show our modifications to that instrument.

We replaced the original matrix controller with DMLite and modified the microscope and the cartridge stage assembly. The microscope supports brightfield and FAM fluorescence imaging; the stage retains its XYZ motion system but has a new incubation chamber around the cartridge and its connector.

<div class="grid cards" markdown>

-   [![Cartridge stage and incubation chamber](../../assets/hardware/boxmini-incubator.webp)](temperature.md)

    **[Cartridge stage and incubation chamber](temperature.md)**

-   [![Microscope and fluorescence imaging](../../assets/hardware/boxmini-microscope.webp)](microscope.md)

    **[Microscope and fluorescence imaging](microscope.md)**

</div>

## Building a similar system

We recognise that this particular BOXmini build may be difficult to reproduce exactly. Its purpose is to show what these modules can do with active-matrix digital microfluidics and DropLogic, and to provide a reference for other hardware implementations.

For future users, a simpler route may be to integrate [DMLite](../dmlite/index.md) into their own laboratory hardware and write wrappers for their stage, cameras, lighting and temperature controller. These can provide similar functions to the BOXMini modules using the devices available in their lab. See [Creating New Systems](../../creating_systems.md) for how to connect them to DropLogic.

Modifying an existing BOXmini as we did is also an option, although it may involve more work. If you want to follow that route, [contact us](https://github.com/franxi2953) to discuss the modifications.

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

!!! warning "Capacitive Feedback — In development"
    [Capacitive feedback is under development and is not yet available in BOXMini.](capacitive_feedback.md)

## Using the system

`BOXMini` derives from `DropSystem` and composes the modules listed above. It also provides `AdvancedDrop` planning and matrix and camera visualizers. Hardware commands are routed to the relevant module through the system state.

!!! warning "Hardware drivers and configuration"
    Install the device drivers and native runtimes described in [Installation](../../installation.md), and configure the connected devices and calibration in [Configuration](../../configuration.md). The DMLite adapter supports several host platforms; that does not imply that the complete BOXmini setup has the same platform support.

```python
from droplogic.hardware.box_mini1 import BOXMini

system = BOXMini(config_file="config.json")
```

## Reference

<span id="platform-paper"></span>

*Agent-Orchestrated Molecular Biology on Reprogrammable Active-Matrix Digital Microfluidics.* Paper in preparation.
