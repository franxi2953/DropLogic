# Configure generated output destinations

By default, captures and logs share a run directory in your system's Documents folder:

```text
Documents/DropLogic/Runs/20261207T143000Z_a1b2c3d4/
├── captures/
└── logs/
```

Each Python process generates one identifier on its first output-path lookup and
reuses it for subsequent outputs. The identifier combines a UTC timestamp and a
random suffix. Looking up paths does not create directories; saving output does.
Existing files from previous runs are not moved.

The Documents folder is resolved with `platformdirs`: Windows uses the user's
Documents location (including redirected folders), macOS normally uses
`~/Documents`, and Linux respects XDG user-directory settings, including translated
folder names. Without a configured Linux Documents directory, it uses `~/Documents`.
Explicit roots or per-category paths override these defaults and are used as given;
no `Runs/<id>` suffix is added to an explicitly configured root.

When launched by DropLogic Harness, the selected Harness run supplies the shared root and run identity. Harness and the MCP child use the same `captures/` and `logs/` directories. Changing runs updates generated outputs without restarting hardware; explicitly configured hardware recovery storage remains shared.

Configure once before creating a system or MCP runtime:

```python
from droplogic import configure_output_paths, get_output_paths

configure_output_paths(config_file="config.toml")
# Or directly from Python:
configure_output_paths(root="D:/Experiments/DropLogic", captures="E:/Images")
print(get_output_paths())
```

```toml
[paths.droplogic]
root = 'D:\Experiments\DropLogic'
captures = 'E:\Images'
# logs = 'D:\HardwareLogs'
# runtime = 'D:\HardwareState'
```

Relative TOML paths are based on the file's directory. Relative Python paths are
based on cwd at configuration time. Python arguments override TOML; explicit
configuration overrides legacy environment defaults. Setting a new root resets
previous programmatic overrides; supplying just one category updates that category.
Unknown category names fail with an error instead of silently using another path.

For MCP: `droplogic-mcp --output-config config.toml --config config.json`, or set
`DROPLOGIC_OUTPUT_CONFIG` to the TOML file before starting Python. The harness
can also pass `DROPLOGIC_OUTPUT_ROOT`, `DROPLOGIC_CAPTURE_ROOT`, `DROPLOGIC_LOG_DIR`
and `DROPLOGIC_RUNTIME_DIR` to its child process. `config.json` remains hardware
configuration and calibration; output TOML is independent.

`root` supplies `captures/`, `logs/`, `runtime/`. Captures include melting series
and metadata, camera/microscope images, visualizer snapshots, `recordings/`,
`plans/`, `vision/`, `analysis/`, and executor `diagnostics/`. Log destinations
include the debug log, planning steps and panel trace. Runtime contains persistent
matrix state, the latest experiment checkpoint (where the recovery module is
installed), temporary panel BMPs and EQ INI files. Runtime-state filenames include
a hash of the source calibration path so different `config.json` files cannot collide.

Explicit absolute output filenames passed to existing APIs retain their meaning.
Relative output filenames now resolve into their category and cannot use `..` to
escape it. These settings route output; they are not an OS filesystem sandbox and
do not grant any MCP tool access to the agent.

Existing objects keep their open files/destinations; managed library log handlers
are reopened when configured. Configure before initializing hardware and before
starting captures or recordings. No data is moved or removed. With no root/runtime
setting, matrix persistence retains its legacy sidecar beside the calibration file.
Setting a runtime directory starts a distinct store; no matrix state is implicitly
imported or applied to hardware.

Input models, calibration, vendor DLLs and animation assets are unchanged. The
machine-wide MCP hardware ownership lock intentionally remains in OS temp to keep
mutual exclusion across configurations. Third-party caches are outside this API.
See `config.example.toml`; TOML parsing uses tomllib on Python 3.11+, tomli on older
supported Python versions.
