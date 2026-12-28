"""Path helpers behind the ``-o/--output`` overwrite guard.

``infereval structure -o`` and ``infereval model -o`` each write a JSON
file beside the files they read, and neither may write over one of its
own inputs: a capture cannot be regenerated identically. Both commands
ask the two questions below in the same order, before loading anything
and again once the output directory exists.
"""

from __future__ import annotations

import os
from pathlib import Path


def _same_file(a: Path, b: Path) -> bool:
    """True when both paths name one existing file. A path that cannot
    be stat'ed is not the same file as an input that can."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _real(path: Path) -> Path:
    """``realpath``, which raises only when it needs the working
    directory and the working directory cannot be read."""
    try:
        return Path(os.path.realpath(path))
    except OSError:
        return Path(os.path.normpath(path))
