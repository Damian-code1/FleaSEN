"""Proxy package."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .master import ProxyMaster, check_and_patch_running_roblox_ca
    from .replacer import AssetReplacer

__all__ = ['AssetReplacer', 'ProxyMaster', 'check_and_patch_running_roblox_ca']


def __getattr__(name: str) -> Any:
    if name == 'AssetReplacer':
        from .replacer import AssetReplacer

        return AssetReplacer
    if name in {'ProxyMaster', 'check_and_patch_running_roblox_ca'}:
        from .master import ProxyMaster, check_and_patch_running_roblox_ca

        return {
            'ProxyMaster': ProxyMaster,
            'check_and_patch_running_roblox_ca': check_and_patch_running_roblox_ca,
        }[name]
    raise AttributeError(name)
