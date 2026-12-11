"""Settings and replacement-rule storage for FleaSEN."""

from __future__ import annotations

import json
import threading
import uuid
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from ..utils.paths import CONFIG_DIR, CONFIG_FILE, PROFILES_DIR

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

__all__ = ['DEFAULT_SETTINGS', 'SETTINGS_VERSION', 'ConfigManager', 'ReplacementRule']

_INVALID_FILENAME_CHARS: Final = frozenset('\\/:*?"<>|')

# Roblox reserves low numbers for asset *type* identifiers, never asset IDs.
MIN_ASSET_ID: Final = 100

DEFAULT_PROFILE_NAME: Final = 'Default'

# 2: byte-exact response passthrough became the default, because rebuilding
# response framing is what a corrupt texture looks like from inside Roblox.
SETTINGS_VERSION: Final = 2

DEFAULT_SETTINGS: Final[dict[str, Any]] = {
    # Interception
    'proxy_enabled': True,
    'clear_cache_on_launch': True,
    'auto_delete_cache_on_exit': True,
    'close_roblox_on_exit': True,
    'auto_relaunch_roblox': True,
    # Shell
    'open_dashboard_on_launch': True,
    'close_to_tray': True,
    'run_on_boot': False,
    'show_notifications': True,
    'window_geometry': '',
    'first_run_complete': False,
    # Glass look
    'accent': 'violet',
    'glass_opacity': 72,
    'glass_blur': True,
    'reduce_motion': False,
    'background_picture': True,
    'background_dim': 68,
    'snow_enabled': True,
    # Replacement profiles
    'active_profile': DEFAULT_PROFILE_NAME,
    'enabled_profiles': [DEFAULT_PROFILE_NAME],
    # Advanced transport settings
    'upstream_transport_mode': 'auto',
    'wire_preserving_passthrough': True,
    'max_assetdelivery_connections': 16,
    'max_cdn_connections': 32,
    # Diagnostics
    'debug_logging': False,
    'tunnel_only_mode': False,
    # Bumped when a stored value has to be migrated, never edited by hand.
    'settings_version': SETTINGS_VERSION,
}


@dataclass(frozen=True, slots=True)
class ReplacementRule:
    """One local asset swap.

    Attributes
    ----------
    rule_id
        Stable identifier used by the user interface.
    label
        Free-form name shown in the rules table.
    target_id
        The Roblox asset ID that the game is about to download.
    replacement_id
        The Roblox asset ID served instead. ``0`` removes the asset.
    enabled
        Whether this rule takes part in interception.
    """

    rule_id: str
    label: str
    target_id: int
    replacement_id: int
    enabled: bool = True

    @property
    def removes(self) -> bool:
        """Return whether the rule strips the asset instead of swapping it."""
        return self.replacement_id == 0

    def to_json(self) -> dict[str, Any]:
        """Return the JSON representation stored in a profile file."""
        return {
            'id': self.rule_id,
            'label': self.label,
            'target_id': self.target_id,
            'replacement_id': self.replacement_id,
            'enabled': self.enabled,
        }

    @classmethod
    def from_json(cls, data: object) -> ReplacementRule | None:
        """Build a rule from stored JSON, or ``None`` when it is unusable."""
        if not isinstance(data, dict):
            return None
        target = parse_asset_id(data.get('target_id'))
        if target is None:
            return None
        replacement = parse_asset_id(data.get('replacement_id'), allow_zero=True)
        if replacement is None:
            replacement = 0
        rule_id = data.get('id')
        label = data.get('label')
        return cls(
            rule_id=str(rule_id) if isinstance(rule_id, str) and rule_id else new_rule_id(),
            label=str(label) if isinstance(label, str) else '',
            target_id=target,
            replacement_id=replacement,
            enabled=bool(data.get('enabled', True)),
        )


def new_rule_id() -> str:
    """Return a fresh rule identifier."""
    return uuid.uuid4().hex


def parse_asset_id(value: object, *, allow_zero: bool = False) -> int | None:
    """Return a usable Roblox asset ID, or ``None`` when *value* is not one.

    Parameters
    ----------
    value
        Raw user or JSON input.
    allow_zero
        When true, ``0`` is accepted and means "remove the asset".
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            return None
        number = int(text)
    else:
        return None

    if allow_zero and number == 0:
        return 0
    if number < MIN_ASSET_ID:
        return None
    return number


def is_valid_profile_name(name: str) -> bool:
    """Return whether *name* is safe to use as a profile file name."""
    stripped = name.strip()
    if not stripped or len(stripped) > 64:
        return False
    if stripped in {'.', '..'}:
        return False
    return not any(char in _INVALID_FILENAME_CHARS for char in stripped)


class ConfigManager:
    """Reads and writes FleaSEN's settings and replacement profiles."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._generation = 0
        self._replacements_cache: tuple[dict[int, int], set[int]] | None = None
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        PROFILES_DIR.mkdir(parents=True, exist_ok=True)
        self.settings: dict[str, Any] = self._load_settings()
        self._ensure_default_profile()
        self.reconcile_profiles()

    # Settings file

    def _load_settings(self) -> dict[str, Any]:
        settings = deepcopy(DEFAULT_SETTINGS)
        try:
            raw = CONFIG_FILE.read_text(encoding='utf-8-sig')
        except OSError:
            return settings
        try:
            stored = json.loads(raw)
        except ValueError:
            return settings
        if isinstance(stored, dict):
            for key, value in stored.items():
                if key in settings:
                    settings[key] = value
            self._migrate(settings, stored)
        return settings

    @staticmethod
    def _migrate(settings: dict[str, Any], stored: dict[str, Any]) -> None:
        """Bring a settings file written by an older build up to date.

        Only values whose default changed for a reason are rewritten, and only
        once: a setting the user has since chosen themselves is written back by
        :meth:`save` with the current version and is never touched again.
        """
        version = stored.get('settings_version')
        if not isinstance(version, int) or isinstance(version, bool):
            version = 1
        if version < 2:
            settings['wire_preserving_passthrough'] = True
        settings['settings_version'] = SETTINGS_VERSION

    def save(self) -> None:
        """Persist the settings file."""
        with self._lock:
            payload = json.dumps(self.settings, indent=2)
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(payload, encoding='utf-8')

    def _get(self, key: str) -> Any:
        with self._lock:
            return self.settings.get(key, DEFAULT_SETTINGS.get(key))

    def _set(self, key: str, value: Any) -> None:
        with self._lock:
            if self.settings.get(key) == value:
                return
            self.settings[key] = value
        self.save()

    # Typed settings

    @property
    def proxy_enabled(self) -> bool:
        return bool(self._get('proxy_enabled'))

    @proxy_enabled.setter
    def proxy_enabled(self, value: bool) -> None:
        self._set('proxy_enabled', bool(value))

    @property
    def clear_cache_on_launch(self) -> bool:
        return bool(self._get('clear_cache_on_launch'))

    @clear_cache_on_launch.setter
    def clear_cache_on_launch(self, value: bool) -> None:
        self._set('clear_cache_on_launch', bool(value))

    @property
    def auto_delete_cache_on_exit(self) -> bool:
        return bool(self._get('auto_delete_cache_on_exit'))

    @auto_delete_cache_on_exit.setter
    def auto_delete_cache_on_exit(self, value: bool) -> None:
        self._set('auto_delete_cache_on_exit', bool(value))

    @property
    def close_roblox_on_exit(self) -> bool:
        return bool(self._get('close_roblox_on_exit'))

    @close_roblox_on_exit.setter
    def close_roblox_on_exit(self, value: bool) -> None:
        self._set('close_roblox_on_exit', bool(value))

    @property
    def auto_relaunch_roblox(self) -> bool:
        return bool(self._get('auto_relaunch_roblox'))

    @auto_relaunch_roblox.setter
    def auto_relaunch_roblox(self, value: bool) -> None:
        self._set('auto_relaunch_roblox', bool(value))

    @property
    def open_dashboard_on_launch(self) -> bool:
        return bool(self._get('open_dashboard_on_launch'))

    @open_dashboard_on_launch.setter
    def open_dashboard_on_launch(self, value: bool) -> None:
        self._set('open_dashboard_on_launch', bool(value))

    @property
    def close_to_tray(self) -> bool:
        return bool(self._get('close_to_tray'))

    @close_to_tray.setter
    def close_to_tray(self, value: bool) -> None:
        self._set('close_to_tray', bool(value))

    @property
    def run_on_boot(self) -> bool:
        return bool(self._get('run_on_boot'))

    @run_on_boot.setter
    def run_on_boot(self, value: bool) -> None:
        self._set('run_on_boot', bool(value))

    @property
    def show_notifications(self) -> bool:
        return bool(self._get('show_notifications'))

    @show_notifications.setter
    def show_notifications(self, value: bool) -> None:
        self._set('show_notifications', bool(value))

    @property
    def window_geometry(self) -> str:
        value = self._get('window_geometry')
        return value if isinstance(value, str) else ''

    @window_geometry.setter
    def window_geometry(self, value: str) -> None:
        self._set('window_geometry', str(value))

    @property
    def first_run_complete(self) -> bool:
        return bool(self._get('first_run_complete'))

    @first_run_complete.setter
    def first_run_complete(self, value: bool) -> None:
        self._set('first_run_complete', bool(value))

    @property
    def accent(self) -> str:
        value = self._get('accent')
        return value if isinstance(value, str) and value else 'violet'

    @accent.setter
    def accent(self, value: str) -> None:
        self._set('accent', str(value))

    @property
    def glass_opacity(self) -> int:
        value = self._get('glass_opacity')
        number = value if isinstance(value, int) and not isinstance(value, bool) else 72
        return max(35, min(100, number))

    @glass_opacity.setter
    def glass_opacity(self, value: int) -> None:
        self._set('glass_opacity', max(35, min(100, int(value))))

    @property
    def glass_blur(self) -> bool:
        return bool(self._get('glass_blur'))

    @glass_blur.setter
    def glass_blur(self, value: bool) -> None:
        self._set('glass_blur', bool(value))

    @property
    def reduce_motion(self) -> bool:
        return bool(self._get('reduce_motion'))

    @reduce_motion.setter
    def reduce_motion(self, value: bool) -> None:
        self._set('reduce_motion', bool(value))

    @property
    def upstream_transport_mode(self) -> str:
        value = self._get('upstream_transport_mode')
        return value if isinstance(value, str) and value else 'auto'

    @upstream_transport_mode.setter
    def upstream_transport_mode(self, value: str) -> None:
        self._set('upstream_transport_mode', str(value))

    @property
    def background_picture(self) -> bool:
        return bool(self._get('background_picture'))

    @background_picture.setter
    def background_picture(self, value: bool) -> None:
        self._set('background_picture', bool(value))

    @property
    def background_dim(self) -> int:
        value = self._get('background_dim')
        number = value if isinstance(value, int) and not isinstance(value, bool) else 68
        return max(0, min(100, number))

    @background_dim.setter
    def background_dim(self, value: int) -> None:
        self._set('background_dim', max(0, min(100, int(value))))

    @property
    def snow_enabled(self) -> bool:
        return bool(self._get('snow_enabled'))

    @snow_enabled.setter
    def snow_enabled(self, value: bool) -> None:
        self._set('snow_enabled', bool(value))

    @property
    def tunnel_only_mode(self) -> bool:
        return bool(self._get('tunnel_only_mode'))

    @tunnel_only_mode.setter
    def tunnel_only_mode(self, value: bool) -> None:
        self._set('tunnel_only_mode', bool(value))

    @property
    def debug_logging(self) -> bool:
        return bool(self._get('debug_logging'))

    @debug_logging.setter
    def debug_logging(self, value: bool) -> None:
        self._set('debug_logging', bool(value))

    @property
    def wire_preserving_passthrough(self) -> bool:
        return bool(self._get('wire_preserving_passthrough'))

    @wire_preserving_passthrough.setter
    def wire_preserving_passthrough(self, value: bool) -> None:
        self._set('wire_preserving_passthrough', bool(value))

    @property
    def max_assetdelivery_connections(self) -> int:
        value = self._get('max_assetdelivery_connections')
        number = value if isinstance(value, int) and not isinstance(value, bool) else 16
        return max(0, min(256, number))

    @max_assetdelivery_connections.setter
    def max_assetdelivery_connections(self, value: int) -> None:
        self._set('max_assetdelivery_connections', max(0, min(256, int(value))))

    @property
    def max_cdn_connections(self) -> int:
        value = self._get('max_cdn_connections')
        number = value if isinstance(value, int) and not isinstance(value, bool) else 32
        return max(0, min(256, number))

    @max_cdn_connections.setter
    def max_cdn_connections(self, value: int) -> None:
        self._set('max_cdn_connections', max(0, min(256, int(value))))

    # Profiles

    @staticmethod
    def _profile_path(name: str) -> Path:
        return PROFILES_DIR / f'{name}.json'

    def profile_names(self) -> list[str]:
        """Return every stored profile name, sorted."""
        try:
            entries = [path.stem for path in PROFILES_DIR.glob('*.json') if path.is_file()]
        except OSError:
            return [DEFAULT_PROFILE_NAME]
        return sorted(entries, key=str.casefold)

    def _ensure_default_profile(self) -> None:
        if not self.profile_names():
            self._write_rules(DEFAULT_PROFILE_NAME, [])

    def reconcile_profiles(self) -> None:
        """Drop references to profiles whose files have disappeared."""
        names = set(self.profile_names())
        with self._lock:
            enabled = [name for name in self._enabled_profiles_raw() if name in names]
            if not enabled and names:
                enabled = [min(names, key=str.casefold)]
            active = self.settings.get('active_profile')
            if not isinstance(active, str) or active not in names:
                active = enabled[0] if enabled else DEFAULT_PROFILE_NAME
            changed = (
                self.settings.get('enabled_profiles') != enabled
                or self.settings.get('active_profile') != active
            )
            self.settings['enabled_profiles'] = enabled
            self.settings['active_profile'] = active
        if changed:
            self.save()
        self.invalidate_replacements()

    def _enabled_profiles_raw(self) -> list[str]:
        value = self.settings.get('enabled_profiles')
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, str)]

    @property
    def enabled_profiles(self) -> list[str]:
        with self._lock:
            return list(self._enabled_profiles_raw())

    @property
    def active_profile(self) -> str:
        value = self._get('active_profile')
        return value if isinstance(value, str) and value else DEFAULT_PROFILE_NAME

    @active_profile.setter
    def active_profile(self, value: str) -> None:
        self._set('active_profile', str(value))

    def is_profile_enabled(self, name: str) -> bool:
        """Return whether *name* contributes rules to interception."""
        return name in self.enabled_profiles

    def set_profile_enabled(self, name: str, enabled: bool) -> None:
        """Enable or disable a profile and refresh the replacement cache."""
        with self._lock:
            current = self._enabled_profiles_raw()
            if enabled and name not in current:
                current.append(name)
            elif not enabled and name in current:
                current.remove(name)
            else:
                return
            self.settings['enabled_profiles'] = current
        self.save()
        self.invalidate_replacements()

    def create_profile(self, name: str) -> bool:
        """Create an empty profile; return whether it was created."""
        if not is_valid_profile_name(name) or self._profile_path(name).exists():
            return False
        self._write_rules(name, [])
        self.set_profile_enabled(name, True)
        return True

    def delete_profile(self, name: str) -> bool:
        """Delete a profile file; return whether it was removed."""
        if len(self.profile_names()) <= 1:
            return False
        try:
            self._profile_path(name).unlink()
        except OSError:
            return False
        self.reconcile_profiles()
        return True

    def rename_profile(self, old_name: str, new_name: str) -> bool:
        """Rename a profile, keeping its enabled state."""
        if not is_valid_profile_name(new_name) or self._profile_path(new_name).exists():
            return False
        try:
            self._profile_path(old_name).rename(self._profile_path(new_name))
        except OSError:
            return False
        with self._lock:
            enabled = self._enabled_profiles_raw()
            self.settings['enabled_profiles'] = [
                new_name if name == old_name else name for name in enabled
            ]
            if self.settings.get('active_profile') == old_name:
                self.settings['active_profile'] = new_name
        self.save()
        self.invalidate_replacements()
        return True

    def duplicate_profile(self, name: str, new_name: str) -> bool:
        """Copy a profile's rules into a new profile."""
        if not is_valid_profile_name(new_name) or self._profile_path(new_name).exists():
            return False
        self._write_rules(new_name, self.get_rules(name))
        self.set_profile_enabled(new_name, True)
        return True

    # Rules

    def get_rules(self, profile_name: str) -> list[ReplacementRule]:
        """Return the rules stored in *profile_name*."""
        try:
            raw = self._profile_path(profile_name).read_text(encoding='utf-8-sig')
        except OSError:
            return []
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        entries = data.get('rules') if isinstance(data, dict) else data
        if not isinstance(entries, list):
            return []
        rules: list[ReplacementRule] = []
        for entry in entries:
            rule = ReplacementRule.from_json(entry)
            if rule is not None:
                rules.append(rule)
        return rules

    def set_rules(self, profile_name: str, rules: Iterable[ReplacementRule]) -> None:
        """Replace every rule in *profile_name*."""
        self._write_rules(profile_name, rules)
        self.invalidate_replacements()

    def _write_rules(self, profile_name: str, rules: Iterable[ReplacementRule]) -> None:
        payload = {
            'name': profile_name,
            'rules': [rule.to_json() for rule in rules],
        }
        PROFILES_DIR.mkdir(parents=True, exist_ok=True)
        self._profile_path(profile_name).write_text(
            json.dumps(payload, indent=2),
            encoding='utf-8',
        )

    def import_profile(self, path: Path) -> str | None:
        """Import a profile JSON file; return the stored profile name."""
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except OSError, ValueError:
            return None
        entries = data.get('rules') if isinstance(data, dict) else data
        if not isinstance(entries, list):
            return None
        rules = [rule for entry in entries if (rule := ReplacementRule.from_json(entry))]
        name = path.stem if is_valid_profile_name(path.stem) else 'Imported'
        candidate = name
        index = 2
        while self._profile_path(candidate).exists():
            candidate = f'{name} ({index})'
            index += 1
        self._write_rules(candidate, rules)
        self.set_profile_enabled(candidate, True)
        return candidate

    def export_profile(self, profile_name: str, path: Path) -> bool:
        """Write *profile_name* to *path*; return whether it succeeded."""
        payload = {
            'name': profile_name,
            'rules': [rule.to_json() for rule in self.get_rules(profile_name)],
        }
        try:
            path.write_text(json.dumps(payload, indent=2), encoding='utf-8')
        except OSError:
            return False
        return True

    # Replacement view used by the proxy

    @property
    def replacements_generation(self) -> int:
        """Return a counter that changes whenever the rule set changes."""
        with self._lock:
            return self._generation

    def invalidate_replacements(self) -> None:
        """Drop the cached replacement map and bump the generation counter."""
        with self._lock:
            self._replacements_cache = None
            self._generation += 1

    def iter_active_rules(self) -> Iterator[ReplacementRule]:
        """Yield every enabled rule of every enabled profile."""
        for profile_name in self.enabled_profiles:
            for rule in self.get_rules(profile_name):
                if rule.enabled:
                    yield rule

    def get_all_replacements(self) -> tuple[dict[int, int], set[int]]:
        """Return ``(replacements, removals)`` for the proxy.

        Returns
        -------
        tuple
            ``replacements`` maps an original asset ID to its substitute,
            ``removals`` holds asset IDs that must be stripped entirely.
        """
        with self._lock:
            cached = self._replacements_cache
        if cached is not None:
            return cached

        replacements: dict[int, int] = {}
        removals: set[int] = set()
        for rule in self.iter_active_rules():
            if rule.removes:
                removals.add(rule.target_id)
                replacements.pop(rule.target_id, None)
            else:
                replacements[rule.target_id] = rule.replacement_id
                removals.discard(rule.target_id)

        result = (replacements, removals)
        with self._lock:
            self._replacements_cache = result
        return result
