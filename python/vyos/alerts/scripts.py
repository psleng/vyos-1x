"""Script validation shared by alert configuration and script execution."""

import os
from pathlib import Path

def validate_script_path(value, *, executable=False):
    """Return an absolute script path; check the executable at delivery time."""
    if not isinstance(value, str) or not value:
        raise ValueError('Alert script must be an absolute path')
    path = Path(value)
    if not path.is_absolute():
        raise ValueError('Alert script must be an absolute path')
    try:
        resolved = path.resolve(strict=executable)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError('Alert script path cannot be resolved') from exc
    if executable and (not resolved.is_file() or not os.access(resolved, os.X_OK)):
        raise ValueError('Alert script must be an executable file')
    return resolved
