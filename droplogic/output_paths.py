"""Operator-configured destinations for generated data (not a filesystem sandbox).

Configure before constructing hardware, MCP runtimes or recorders. Existing
objects keep their open files; changing destinations never moves old data.
"""
from __future__ import annotations

import os
import re
import threading
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path

from platformdirs import user_documents_path

_lock = threading.RLock()
_overrides = {}
_loaded_config = None
_default_run_id = None
_CATEGORIES = {"root", "captures", "logs", "runtime"}
_ENV = {"root": "DROPLOGIC_OUTPUT_ROOT", "captures": "DROPLOGIC_CAPTURE_ROOT",
        "logs": "DROPLOGIC_LOG_DIR", "runtime": "DROPLOGIC_RUNTIME_DIR"}


def create_run_id(name=None):
    """Create a filesystem-safe run identity shared by DropLogic and Harness."""
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    parts = [timestamp]
    if name:
        ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:48].rstrip("-")
        if slug:
            parts.append(slug)
    parts.append(uuid.uuid4().hex[:8])
    return "_".join(parts)


def _absolute(value, base=None):
    path = Path(os.path.expandvars(os.path.expanduser(os.fspath(value))))
    return (path if path.is_absolute() else Path(base or Path.cwd()) / path).resolve()


def _read_config(config_file):
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    path = _absolute(config_file)
    with path.open("rb") as handle:
        raw = tomllib.load(handle)
    values = raw.get("paths", {}).get("droplogic", {})
    unknown = set(values) - _CATEGORIES
    if unknown:
        raise ValueError(f"Unknown paths.droplogic settings: {sorted(unknown)}")
    return {key: _absolute(value, path.parent) for key, value in values.items()}


def configure_output_paths(config_file=None, *, root=None, captures=None, logs=None, runtime=None):
    """Set process-wide output destinations from TOML and/or Python arguments.

    Explicit Python arguments win over TOML, which wins over legacy environment
    defaults. Relative TOML paths use the TOML directory; Python paths use cwd.
    A root supplies captures/, logs/ and runtime/ unless individually overridden.
    Call before creating the system. Existing managed log handlers are reopened.
    """
    global _loaded_config
    values = _read_config(config_file) if config_file else {}
    values.update({key: _absolute(value) for key, value in
                   {"root": root, "captures": captures, "logs": logs, "runtime": runtime}.items()
                   if value is not None})
    with _lock:
        if "root" in values:
            _overrides.clear()
        _overrides.update(values)
        if config_file:
            _loaded_config = str(_absolute(config_file))
    # Imported lazily to keep configuration usable before heavy hardware imports.
    from .utils.logging_config import reconfigure_output_logging
    reconfigure_output_logging()
    return get_output_paths()


def get_output_paths():
    """Return effective absolute paths; does not create directories."""
    global _loaded_config, _default_run_id
    with _lock:
        config_file = os.environ.get("DROPLOGIC_OUTPUT_CONFIG")
        if config_file and _loaded_config != str(_absolute(config_file)):
            values = _read_config(config_file)
            # Explicit Python settings retain priority over environment config.
            for key, value in values.items():
                _overrides.setdefault(key, value)
            _loaded_config = str(_absolute(config_file))
        root = _overrides.get("root") or os.environ.get(_ENV["root"])
        if not root:
            if _default_run_id is None:
                _default_run_id = create_run_id()
            root = user_documents_path() / "DropLogic" / "Runs" / _default_run_id
        root = _absolute(root)
        defaults = {"captures": root / "captures", "logs": root / "logs",
                    "runtime": root / "runtime"}
        paths = {"root": root}
        for key in ("captures", "logs", "runtime"):
            value = _overrides.get(key)
            if value is None and "root" not in _overrides:
                value = os.environ.get(_ENV[key])
            paths[key] = _absolute(value or defaults[key])
        return paths


def output_path(category, path, *, create_parent=False):
    """Resolve a relative generated filename under its configured category.

    Absolute caller-selected filenames retain their meaning. Relative names
    cannot escape the selected category via '..'. This is routing, not access
    control; trusted Python callers can still explicitly choose absolute paths.
    """
    roots = get_output_paths()
    if category in roots:
        base = roots[category]
    elif category in {"recordings", "plans", "diagnostics", "vision", "analysis", "snapshots"}:
        base = roots["captures"] / category
    else:
        raise ValueError(f"Unknown output category: {category}")
    raw = Path(os.path.expandvars(os.path.expanduser(os.fsdecode(path))))
    resolved = _absolute(raw, base)
    if not raw.is_absolute():
        try:
            resolved.relative_to(base.resolve())
        except ValueError:
            raise ValueError(f"Relative output path must remain inside {base}") from None
    if create_parent:
        resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def default_log_file():
    paths = get_output_paths()
    if not (set(_overrides) & {"root", "logs"}) and os.environ.get("DROPLOGIC_LOG_FILE"):
        return _absolute(os.environ["DROPLOGIC_LOG_FILE"])
    return paths["logs"] / "droplogic_debug.log"


def runtime_state_path(config_file):
    """Keep legacy sidecars unless a runtime/root destination is configured."""
    return persistent_state_path(config_file, ".runtime-state" + (Path(config_file).suffix or ".json"))


def persistent_state_path(config_file, suffix):
    """Resolve matrix/experiment sidecars with the same config identity."""
    get_output_paths()
    if not (set(_overrides) & {"root", "runtime"} or
            os.environ.get("DROPLOGIC_OUTPUT_ROOT") or os.environ.get("DROPLOGIC_RUNTIME_DIR")):
        root, _ = os.path.splitext(os.path.abspath(config_file))
        return f"{root}{suffix}"
    # Distinguish different calibration files with the same basename.
    import hashlib
    source = _absolute(config_file)
    digest = hashlib.sha256(str(source).encode()).hexdigest()[:12]
    return str(output_path("runtime", f"{source.stem}-{digest}{suffix}"))
