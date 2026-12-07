# BOXMini — Temperature

## Role in this setup

We replaced the original copper heating socket with a recirculating-air chamber enclosing the cartridge and its electrical connector. The existing Peltier element heats or cools the air, and a fan circulates it to improve temperature uniformity. A grounded ITO-coated glass window permits imaging from above and provides electrostatic shielding.

![Adapted incubator with a section showing the ITO window, cartridge, fan, Peltier element and airflow](../../assets/hardware/boxmini-incubator.webp)

*The adapted incubator and a simplified component guide. Arrows indicate recirculating airflow schematically.*

## Control in DropLogic

`system.temperature` sets the target temperature and reads the controller temperature. The current `BOXMini` system selects `TemperatureModule` with `TemperatureV1`; targets are routed through `temperature.target`. The physical chamber design and the controller implementation are separate parts of this module. Temperature readings describe the controller sensor, rather than a measurement at every droplet.

`BOXMini` → `TemperatureModule` → `TemperatureV1`

## Configuration

`config.json`: `temperature`. See [Configuration](../../configuration.md) for device settings and calibration.

Back to [BOXMini](index.md).
