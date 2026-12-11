"""Settings, profiles and rules."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from fleasen.config import (
    DEFAULT_PROFILE_NAME,
    DEFAULT_SETTINGS,
    ConfigManager,
    ReplacementRule,
    is_valid_profile_name,
    parse_asset_id,
)

if TYPE_CHECKING:
    from pathlib import Path


def _rule(target: int, replacement: int, *, enabled: bool = True) -> ReplacementRule:
    return ReplacementRule(
        rule_id=f'r{target}',
        label=f'rule {target}',
        target_id=target,
        replacement_id=replacement,
        enabled=enabled,
    )


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        (123456, 123456),
        ('123456', 123456),
        ('  123456  ', 123456),
        ('0', None),
        (0, None),
        (99, None),
        (-5, None),
        ('12a', None),
        ('', None),
        (True, None),
        (None, None),
        (12.5, None),
    ],
)
def test_parse_asset_id(value: object, expected: int | None) -> None:
    assert parse_asset_id(value) == expected


def test_parse_asset_id_allows_zero_for_removal() -> None:
    assert parse_asset_id(0, allow_zero=True) == 0
    assert parse_asset_id('0', allow_zero=True) == 0


@pytest.mark.parametrize(
    ('name', 'valid'),
    [
        ('Default', True),
        ('mi perfil', True),
        ('', False),
        ('   ', False),
        ('.', False),
        ('..', False),
        ('bad/name', False),
        ('bad\\name', False),
        ('bad:name', False),
        ('x' * 65, False),
    ],
)
def test_is_valid_profile_name(name: str, valid: bool) -> None:
    assert is_valid_profile_name(name) is valid


def test_defaults_are_applied(config: ConfigManager) -> None:
    assert config.close_roblox_on_exit is DEFAULT_SETTINGS['close_roblox_on_exit']
    assert config.accent == DEFAULT_SETTINGS['accent']
    assert config.glass_opacity == DEFAULT_SETTINGS['glass_opacity']
    assert config.active_profile == DEFAULT_PROFILE_NAME


def test_settings_survive_a_reload(config: ConfigManager) -> None:
    config.accent = 'cyan'
    config.glass_opacity = 55
    config.background_dim = 40
    reloaded = ConfigManager()
    assert reloaded.accent == 'cyan'
    assert reloaded.glass_opacity == 55
    assert reloaded.background_dim == 40


def test_glass_opacity_is_clamped(config: ConfigManager) -> None:
    config.glass_opacity = 5
    assert config.glass_opacity >= 35
    config.glass_opacity = 400
    assert config.glass_opacity <= 100


def test_rules_round_trip(config: ConfigManager) -> None:
    rules = [_rule(111111, 222222), _rule(333333, 0)]
    config.set_rules(DEFAULT_PROFILE_NAME, rules)
    stored = config.get_rules(DEFAULT_PROFILE_NAME)
    assert [(rule.target_id, rule.replacement_id) for rule in stored] == [
        (111111, 222222),
        (333333, 0),
    ]
    assert stored[1].removes is True


def test_profile_lifecycle(config: ConfigManager) -> None:
    assert config.create_profile('Verano') is True
    assert config.create_profile('Verano') is False
    assert 'Verano' in config.profile_names()

    config.set_rules('Verano', [_rule(111111, 222222)])
    assert config.duplicate_profile('Verano', 'Verano copia') is True
    assert len(config.get_rules('Verano copia')) == 1

    assert config.rename_profile('Verano copia', 'Invierno') is True
    assert 'Verano copia' not in config.profile_names()
    assert 'Invierno' in config.profile_names()

    assert config.delete_profile('Invierno') is True
    assert 'Invierno' not in config.profile_names()


def test_last_profile_cannot_be_deleted(config: ConfigManager) -> None:
    assert config.profile_names() == [DEFAULT_PROFILE_NAME]
    assert config.delete_profile(DEFAULT_PROFILE_NAME) is False


def test_only_enabled_profiles_and_rules_reach_the_swapper(config: ConfigManager) -> None:
    config.set_rules(
        DEFAULT_PROFILE_NAME,
        [_rule(111111, 222222), _rule(444444, 555555, enabled=False), _rule(666666, 0)],
    )
    config.create_profile('Extra')
    config.set_rules('Extra', [_rule(777777, 888888)])

    replacements, removals = config.get_all_replacements()
    assert replacements == {111111: 222222, 777777: 888888}
    assert removals == {666666}

    config.set_profile_enabled('Extra', enabled=False)
    replacements, removals = config.get_all_replacements()
    assert replacements == {111111: 222222}
    assert removals == {666666}


def test_generation_changes_when_rules_change(config: ConfigManager) -> None:
    before = config.replacements_generation
    config.set_rules(DEFAULT_PROFILE_NAME, [_rule(111111, 222222)])
    assert config.replacements_generation != before


def test_export_and_import_a_profile(config: ConfigManager, tmp_path: Path) -> None:
    config.set_rules(DEFAULT_PROFILE_NAME, [_rule(111111, 222222)])
    target = tmp_path / 'Compartido.json'
    assert config.export_profile(DEFAULT_PROFILE_NAME, target) is True

    name = config.import_profile(target)
    assert name == 'Compartido'
    assert [rule.target_id for rule in config.get_rules('Compartido')] == [111111]
    assert config.is_profile_enabled('Compartido') is True


def test_import_rejects_a_file_without_rules(config: ConfigManager, tmp_path: Path) -> None:
    broken = tmp_path / 'roto.json'
    broken.write_text('{"name": "roto"}', encoding='utf-8')
    assert config.import_profile(broken) is None


def test_unusable_stored_rules_are_dropped(config: ConfigManager) -> None:
    path = config._profile_path(DEFAULT_PROFILE_NAME)
    path.write_text(
        '{"name": "Default", "rules": ['
        '{"target_id": 111111, "replacement_id": 222222},'
        '{"target_id": "nope", "replacement_id": 1},'
        '{"target_id": 5, "replacement_id": 222222},'
        '"not a rule"]}',
        encoding='utf-8',
    )
    rules = config.get_rules(DEFAULT_PROFILE_NAME)
    assert [rule.target_id for rule in rules] == [111111]


def test_a_settings_file_from_the_proxy_build_drops_its_proxy_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fleasen.config import SETTINGS_VERSION, manager as manager_module

    config_file = tmp_path / 'settings.json'
    config_file.write_text(
        json.dumps(
            {
                'proxy_enabled': True,
                'wire_preserving_passthrough': False,
                'upstream_transport_mode': 'direct_ip',
                'accent': 'lime',
                'settings_version': 2,
            }
        ),
        encoding='utf-8',
    )
    monkeypatch.setattr(manager_module, 'CONFIG_FILE', config_file)
    monkeypatch.setattr(manager_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(manager_module, 'PROFILES_DIR', tmp_path / 'profiles')

    migrated = manager_module.ConfigManager()
    assert migrated.accent == 'lime'
    assert migrated.settings['settings_version'] == SETTINGS_VERSION
    for gone in ('proxy_enabled', 'wire_preserving_passthrough', 'upstream_transport_mode'):
        assert gone not in migrated.settings


def test_a_settings_file_written_now_keeps_its_choices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fleasen.config import SETTINGS_VERSION, manager as manager_module

    config_file = tmp_path / 'settings.json'
    config_file.write_text(
        json.dumps({'snow_enabled': False, 'settings_version': SETTINGS_VERSION}),
        encoding='utf-8',
    )
    monkeypatch.setattr(manager_module, 'CONFIG_FILE', config_file)
    monkeypatch.setattr(manager_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(manager_module, 'PROFILES_DIR', tmp_path / 'profiles')

    kept = manager_module.ConfigManager()
    assert kept.snow_enabled is False
