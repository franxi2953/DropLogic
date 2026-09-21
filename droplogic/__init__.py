from .output_paths import configure_output_paths, get_output_paths


def __getattr__(name):
    if name == "DropSystem":
        from .base import DropSystem
        return DropSystem
    raise AttributeError(name)

__version__ = "0.1.0"

# Define what gets imported when using `from droplogic import *`
__all__ = [
    "DropSystem",
    "configure_output_paths",
    "get_output_paths",
]
