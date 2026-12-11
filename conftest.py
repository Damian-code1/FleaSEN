"""Point every test at a throwaway application directory.

``fleasen.utils.paths`` resolves its directories once, at import time, from
``LOCALAPPDATA``.  This file runs before any test module is imported, so the
redirection has to happen here.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TEST_ROOT = Path(tempfile.mkdtemp(prefix='fleasen-tests-'))
os.environ['LOCALAPPDATA'] = str(_TEST_ROOT)
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
