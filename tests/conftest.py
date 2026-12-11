"""Shared fixtures."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest

from fleasen.config import ConfigManager
from fleasen.utils.paths import CONFIG_FILE, PROFILES_DIR

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def config() -> Iterator[ConfigManager]:
    """Return a configuration manager over an empty application directory."""
    shutil.rmtree(PROFILES_DIR, ignore_errors=True)
    CONFIG_FILE.unlink(missing_ok=True)
    manager = ConfigManager()
    manager.reconcile_profiles()
    yield manager
    shutil.rmtree(PROFILES_DIR, ignore_errors=True)
    CONFIG_FILE.unlink(missing_ok=True)
