"""FleaSEN - local Roblox asset replacer."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .version import read_version

if TYPE_CHECKING:
    from .app import main

__all__ = ['__version__', 'main']
__version__ = read_version()


def __getattr__(name: str) -> Any:
    if name == 'main':
        from .app import main

        return main
    raise AttributeError(name)
