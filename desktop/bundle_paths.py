"""Portable manifest paths; filesystem access still uses native pathlib.Path."""
import os
from pathlib import PurePath, PurePosixPath, PureWindowsPath


def posix_path(value):
    """Interpret either separator without depending on the build host OS."""
    text = value.as_posix() if isinstance(value, PurePath) else os.fspath(value)
    return PurePosixPath(text.replace("\\", "/"))


def relative_resource_path(value):
    """Canonical bundle destination, never an absolute or escaping path."""
    path = posix_path(value)
    windows = PureWindowsPath(path.as_posix())
    if windows.drive or windows.root or path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"Expected a bundle-relative resource path: {value}")
    return path
