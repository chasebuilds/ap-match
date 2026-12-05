"""Path helpers that behave the same on Windows and Linux."""

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath


def is_absolute_any(text: str) -> bool:
    """True if text is absolute on either Windows or POSIX (C:\\x, \\\\srv\\x, /x)."""
    win = PureWindowsPath(text)
    return PurePosixPath(text).is_absolute() or win.is_absolute() or bool(win.drive)


def escapes(text: str) -> bool:
    """True if a relative path climbs out of its base with '..'."""
    parts = PureWindowsPath(text).parts if "\\" in text else PurePosixPath(text).parts
    depth = 0
    for part in parts:
        depth += -1 if part == ".." else (0 if part == "." else 1)
        if depth < 0:
            return True
    return False


def display_name(path: Path) -> str:
    """What outputs show for an input file: the file name only, never a full local path."""
    return path.name
