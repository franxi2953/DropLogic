<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/droplets-mark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/droplets-mark-light.svg">
    <img src="docs/assets/droplets-mark-light.svg" alt="DropLogic logo" width="120">
  </picture>
</p>

<h1 align="center">DropLogic</h1>

<p align="center">
  <strong>A Python library for digital microfluidics control.</strong>
</p>

<p align="center">
  <a href="https://franxi2953.github.io/DropLogic/"><img alt="Docs" src="https://img.shields.io/badge/docs-online-0969da?style=flat-square&amp;labelColor=111111"></a>
  <img alt="Version" src="https://img.shields.io/badge/version-v1.0.0-2da44e?style=flat-square&amp;labelColor=111111">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-d29922?style=flat-square&amp;labelColor=111111"></a>
  <img alt="Python" src="https://img.shields.io/badge/python-3.8%2B-3776ab?style=flat-square&amp;labelColor=111111">
  <img alt="OS" src="https://img.shields.io/badge/os-DMLite%3A%20Windows%20%7C%20macOS%20%7C%20Linux%20%7C%20Raspberry%20Pi-0078d4?style=flat-square&amp;labelColor=111111">
</p>

<p align="center">
  <a href="https://www.occhipintigroup.com/"><img src="docs/assets/logos/occhipinti.png" alt="Occhipinti Group" width="160"></a>
  &nbsp;
  <a href="https://www.dimichelelab.org/"><img src="docs/assets/logos/dimichele.png" alt="Di Michele Lab" width="145"></a>
</p>

<p align="center">
  <a href="https://franxi2953.github.io/DropLogic/">Documentation</a>
  ·
  <a href="https://franxi2953.github.io/DropLogic/getting_started/">Getting Started</a>
  ·
  <a href="https://franxi2953.github.io/DropLogic/systems/">Systems</a>
  ·
  <a href="https://franxi2953.github.io/DropLogic/planning/">Planning</a>
  ·
  <a href="https://franxi2953.github.io/DropLogic/visualization/">Visualization</a>
</p>

DropLogic is a Python library for digital microfluidics (DMF): systems, modules, SIPP-based droplet planning, synchronized execution, visualization, and hardware-facing utilities in one library.

The project began as **Fran Quero's PhD project at the [University of Cambridge](https://www.cam.ac.uk/)**, developed across the **[Occhipinti Group](https://www.occhipintigroup.com/)** and the **[Di Michele Lab](https://www.dimichelelab.org/)** with support from **[UKRI](https://www.ukri.org/)**, **[EPSRC](https://www.ukri.org/councils/epsrc/)**, and the **[Sensor CDT](https://cdt.sensors.cam.ac.uk/)**. It is designed to make DMF control scripts readable while keeping the hardware-specific details isolated inside systems and modules.

> DMLite and BOXMini are hardware platforms from [Acxel](https://www.acxel.com/). This repository contains Python integration layers for supported hardware; it does not include vendor hardware or native runtime assets.

## Quick Start

```bash
git clone https://github.com/franxi2953/DropLogic.git
cd DropLogic
pip install .
```

## Configuration Files

Hardware settings and output destinations are configured separately:

| File | Purpose | How it is used |
| --- | --- | --- |
| [`config.json`](config.json) | Hardware modules, calibration, voltage and imaging presets. | Loaded by default from the current working directory by Simulator, DMLite, BOXMini and MCP. |
| `local_config.json` | Your machine-specific copy of `config.json`. | Copy the default file, edit your settings and pass its path explicitly. Ignored by Git. |
| [`config.example.toml`](config.example.toml) | Example settings for capture, log and runtime destinations. | Optional template; it is not loaded automatically and does not replace the hardware JSON. |
| `config.toml` | Your copy of the output-path template. | Load with `configure_output_paths(config_file="config.toml")`, `DROPLOGIC_OUTPUT_CONFIG`, or MCP's `--output-config`. Ignored by Git. |
| `*.runtime-state.json` | Generated execution and recovery state. | Managed by the library, stored separately from stable configuration and ignored by Git. |

For example, after copying `config.json` to `local_config.json` and optionally `config.example.toml` to `config.toml`:

```python
from droplogic import configure_output_paths
from droplogic.hardware.simulator import Simulator

# Optional: omit this line to use the default output directories.
configure_output_paths(config_file="config.toml")
system = Simulator(config_file="local_config.json")
```

Configure output paths before creating a system. Without output overrides, captures and logs are stored in the system Documents folder under `DropLogic/Runs/<run_id>/captures/` and `logs/`. Standalone Python processes generate their own run ID; Harness and its MCP child share the selected run. Explicitly configured roots are used as given, without appending another run folder.

Runtime state stays beside the hardware JSON unless a root or runtime directory is explicitly configured. Keep private credentials and machine-specific settings in local files.

See [hardware configuration](https://franxi2953.github.io/DropLogic/configuration/) and [output-path configuration](docs/output-paths.md) for details.

## What DropLogic Provides

- **Systems**: high-level machines such as `Simulator` and `DMLite`.
- **Modules**: reusable hardware components and version-specific implementations.
- **AdvancedDrop**: public planning API for droplets, movement, splitting, merging, mixing, and correction.
- **PlanExecutor**: synchronized frame execution, breakpoints, pause/resume, protocol saving, and video recording.
- **Visualizers**: matrix and live-stream views for execution, snapshots, and diagnostics.
- **Utilities**: calibration, coordinate conversion, drop vision, runtime checks, and plan debugging.

## Documentation

Full documentation is available at:

**[franxi2953.github.io/DropLogic](https://franxi2953.github.io/DropLogic/)**

Start with the [Getting Started Guide](https://franxi2953.github.io/DropLogic/getting_started/), then move to [Systems](https://franxi2953.github.io/DropLogic/systems/) and [Planning](https://franxi2953.github.io/DropLogic/planning/).

## Native Runtime Support

For native control of physical hardware devices, an additional DropLogic Runtime Installer may be required. The runtime installer is distributed separately from the Python library so that vendor SDKs and native binaries do not live in the public source repository.

`DMLite` native hardware control is supported on Windows x86_64, macOS Apple Silicon, Linux x86_64, Raspberry Pi OS 64-bit, and Raspberry Pi OS 32-bit when the matching DropLogic native runtime is installed.

On Linux and Raspberry Pi OS, install the `libusb` runtime dependency before using DMLite hardware:

```bash
sudo apt update
sudo apt install -y libusb-1.0-0
```

On macOS Apple Silicon, install `libusb` with Homebrew unless it is bundled by your runtime package:

```bash
brew install libusb
```

See the installation guide in the documentation for the full runtime layout and setup notes.

## License

DropLogic source code is released under the [MIT License](LICENSE). Bundled vision models and laboratory logos retain their own terms; see [Third-party notices](THIRD_PARTY_NOTICES.md).
