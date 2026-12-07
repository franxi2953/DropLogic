# Hardware

DropLogic brings electrode actuation, positioning, imaging and temperature control together through hardware modules. The platform described here is the modified **BOXmini** used in our experiments: it retains the XYZ stage and part of the original optics, with adaptations for droplet control, incubation and fluorescence imaging.

The base instrument and active-matrix cartridges come from [ACX Instruments](https://www.acxinst.com/products). DropLogic provides the Python control and integration layer; the hardware shown below is one configuration of those modules.

## Hardware and modules

| Subsystem | Retained or adapted hardware | DropLogic module |
| --- | --- | --- |
| Droplet actuation | AM16K active-matrix cartridge; a [DMLite controller](https://github.com/ACXELTEK/DM-lite-4K) replaces the original matrix controller | `electrode_matrix` |
| Positioning | Original BOXmini XYZ stage, used to position the cartridge for imaging | `xy_stage` |
| Temperature | Existing Peltier element integrated into a new recirculating-air incubation chamber | `temperature` |
| Microscopy | Original objective and part of the optical train, with a motorized selector for brightfield and FAM fluorescence | `microscope` |
| Image acquisition | Monochrome camera replacing the original camera | `camera` |
| Illumination | 490 nm LED and USB-controlled driver for the adapted microscope | `light` |

The `BOXMini` system combines these modules so a protocol can move droplets, position the cartridge, set the temperature and acquire images through the same control interface.

## Incubation chamber

We replaced the original copper heating socket with a chamber enclosing both the cartridge and its electrical connector. A fan circulates air heated or cooled by the Peltier element to improve temperature uniformity across the cartridge. A grounded ITO-coated glass window allows imaging from above while providing electrostatic shielding.

![Exploded view of the adapted incubator and a cross-section showing the cartridge, ITO window, fan, Peltier element and recirculating airflow](assets/hardware/boxmini-incubator.webp)

*The adapted incubator, with a simplified component guide. Arrows in the cross-section indicate the recirculating airflow schematically.*

## Brightfield and fluorescence imaging

We retained the original 4× objective, tube lenses and illumination condenser, and added a motorized filter-cube selector to switch between brightfield and FAM fluorescence imaging. A 490 nm LED provides excitation, and a monochrome camera records the images. DropLogic controls channel selection, illumination and acquisition through the corresponding modules.

![Photograph of the adapted microscope alongside an annotated optical cross-section showing the camera, filter-cube selector, illumination and objective](assets/hardware/boxmini-microscope.webp)

*The assembled microscope and its optical path. The original optics are combined with the added filter mechanism, illumination and monochrome camera.*

## Other configurations

This BOXmini is one example of how the hardware modules fit together. The smaller [DMLite system](systems/dmlite/index.md) uses the electrode-matrix module on its own, while the [Simulator](systems/simulator.md) provides a software-only environment. New systems can combine existing modules and add device-specific implementations as needed.

See [Systems and Modules](systems/index.md) for the software structure and [Creating New Systems](creating_systems.md) for the implementation guide.
