"""Ask Roblox where an asset's bytes live, and fetch them.

``assetdelivery.roblox.com`` answers ``401 Authentication required`` to
anyone without a session, so resolving an asset id needs the same cookie
the Roblox client uses. FleaSEN never reads it from the machine and never
writes it anywhere: it is held in memory for as long as the window is
open and pasted by hand.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    'AssetLocation',
    'AssetResolutionError',
    'RobloxAssetClient',
    'looks_like_roblosecurity',
]

_ASSET_ENDPOINT: Final = 'https://assetdelivery.roblox.com/v2/assetId/{asset_id}'
_USER_AGENT: Final = 'Roblox/WinInet'
_TIMEOUT: Final = 20.0
_MAX_ASSET_BYTES: Final = 64 * 1024 * 1024
# Roblox prefixes the cookie value with this warning banner.
_COOKIE_BANNER: Final = '_|WARNING:-DO-NOT-SHARE-THIS.'


class AssetResolutionError(RuntimeError):
    """Raised when Roblox will not say where an asset's bytes are."""


@dataclass(slots=True, frozen=True)
class AssetLocation:
    """Where Roblox says an asset's content can be downloaded."""

    asset_id: int
    url: str
    asset_type_id: int


def looks_like_roblosecurity(value: str) -> bool:
    """Return True when *value* has the shape of a .ROBLOSECURITY cookie."""
    cleaned = value.strip()
    return len(cleaned) > 64 and _COOKIE_BANNER in cleaned


class RobloxAssetClient:
    """Resolves and downloads assets with a pasted session cookie."""

    def __init__(self, cookie: str = '') -> None:
        self._cookie = cookie.strip()

    @property
    def has_cookie(self) -> bool:
        """Return True when a cookie has been provided."""
        return bool(self._cookie)

    def set_cookie(self, cookie: str) -> None:
        """Replace the session cookie held in memory."""
        self._cookie = cookie.strip()

    def _request(self, url: str) -> urllib.request.Request:
        request = urllib.request.Request(url)  # noqa: S310
        request.add_header('User-Agent', _USER_AGENT)
        if self._cookie:
            request.add_header('Cookie', f'.ROBLOSECURITY={self._cookie}')
        return request

    def resolve(self, asset_id: int) -> AssetLocation:
        """Return where the bytes of *asset_id* can be downloaded.

        Raises
        ------
        AssetResolutionError
            When Roblox refuses, which for a private or paid asset means
            the session cookie is missing, expired, or belongs to an
            account without access to it.
        """
        url = _ASSET_ENDPOINT.format(asset_id=asset_id)
        try:
            with urllib.request.urlopen(self._request(url), timeout=_TIMEOUT) as response:  # noqa: S310
                payload: Any = json.load(response)
        except urllib.error.HTTPError as exc:
            msg = f'Roblox answered HTTP {exc.code} for asset {asset_id}'
            raise AssetResolutionError(msg) from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            msg = f'Could not reach Roblox for asset {asset_id}: {exc}'
            raise AssetResolutionError(msg) from exc

        if not isinstance(payload, dict):
            msg = f'Roblox sent an unexpected answer for asset {asset_id}'
            raise AssetResolutionError(msg)

        errors = payload.get('errors')
        if errors:
            first = errors[0] if isinstance(errors, list) and errors else {}
            message = first.get('message') if isinstance(first, dict) else None
            code = first.get('code') if isinstance(first, dict) else None
            if code == 401:
                msg = (
                    f'Asset {asset_id} needs a session: paste your .ROBLOSECURITY '
                    f'cookie in FleaSEN first'
                )
                raise AssetResolutionError(msg)
            msg = f'Roblox refused asset {asset_id}: {message or errors}'
            raise AssetResolutionError(msg)

        locations = payload.get('locations')
        if not isinstance(locations, list) or not locations:
            msg = f'Roblox returned no download location for asset {asset_id}'
            raise AssetResolutionError(msg)

        location = locations[0]
        content_url = location.get('location') if isinstance(location, dict) else None
        if not isinstance(content_url, str) or not content_url:
            msg = f'Roblox returned an empty location for asset {asset_id}'
            raise AssetResolutionError(msg)

        asset_type = payload.get('assetTypeId')
        return AssetLocation(
            asset_id=asset_id,
            url=content_url,
            asset_type_id=int(asset_type) if isinstance(asset_type, int) else 0,
        )

    def download(self, location: AssetLocation) -> bytes:
        """Download the bytes of a resolved asset."""
        try:
            with urllib.request.urlopen(self._request(location.url), timeout=_TIMEOUT) as response:  # noqa: S310
                body = response.read(_MAX_ASSET_BYTES + 1)
        except urllib.error.HTTPError as exc:
            msg = f'The CDN answered HTTP {exc.code} for asset {location.asset_id}'
            raise AssetResolutionError(msg) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            msg = f'Could not download asset {location.asset_id}: {exc}'
            raise AssetResolutionError(msg) from exc

        if not body:
            msg = f'Asset {location.asset_id} downloaded as zero bytes'
            raise AssetResolutionError(msg)
        if len(body) > _MAX_ASSET_BYTES:
            msg = f'Asset {location.asset_id} is larger than {_MAX_ASSET_BYTES} bytes'
            raise AssetResolutionError(msg)
        return body
