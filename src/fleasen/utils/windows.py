"""Windows desktop helpers.

FleaSEN is Windows-only: this module keeps the import path stable while the
implementation lives in :mod:`fleasen.utils.platform_windows`.
"""

from __future__ import annotations

import sys

if sys.platform != 'win32':
    raise RuntimeError('FleaSEN supports Windows only.')

from .platform_windows import *
