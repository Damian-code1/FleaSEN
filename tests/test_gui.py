"""The window, its pages and the theme."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from fleasen.config import DEFAULT_PROFILE_NAME, ReplacementRule
from fleasen.gui.theme import ACCENTS, accent_for, build_stylesheet, glass_tint

if TYPE_CHECKING:
    from pytestqt.qtbot import QtBot

    from fleasen.config import ConfigManager

pytest.importorskip('PyQt6.QtWidgets')


class _StubController:
    """Stands in for the application while the window is under test."""

    def __init__(self) -> None:
        self.running = False
        self.restarts = 0

    @property
    def proxy_running(self) -> bool:
        return self.running

    def start_proxy(self) -> None:
        self.running = True

    def stop_proxy(self) -> None:
        self.running = False

    def restart_proxy(self) -> None:
        self.restarts += 1


# Theme


@pytest.mark.parametrize('accent', [accent.key for accent in ACCENTS])
def test_every_accent_builds_a_stylesheet(accent: str) -> None:
    sheet = build_stylesheet(accent, 72)
    assert accent_for(accent).primary in sheet
    assert 'QWidget#GlassFrame' in sheet
    assert '{{' not in sheet


def test_an_unknown_accent_falls_back() -> None:
    assert accent_for('chartreuse') is ACCENTS[0]


@pytest.mark.parametrize('opacity', [35, 72, 100])
def test_the_glass_tint_stays_in_range(opacity: int) -> None:
    tint = glass_tint(opacity)
    assert len(tint) == 4
    assert all(0 <= channel <= 255 for channel in tint)


def test_a_lower_opacity_is_more_transparent() -> None:
    assert glass_tint(35)[0] < glass_tint(100)[0]


# Window


@pytest.fixture
def dashboard(config: ConfigManager, qtbot: QtBot):
    from fleasen.gui.dashboard import Dashboard
    from fleasen.proxy.replacer import AssetReplacer

    window = Dashboard(config, AssetReplacer(config), _StubController())
    qtbot.addWidget(window)
    yield window
    window.shutdown()


def test_the_window_opens_with_every_page(dashboard) -> None:
    assert dashboard._pages.count() == 4
    for index in range(4):
        dashboard.show_page(index)
        assert dashboard._pages.currentIndex() == index


def test_the_theme_can_be_reapplied(dashboard, config: ConfigManager) -> None:
    config.accent = 'lime'
    config.glass_opacity = 40
    dashboard.apply_theme()
    assert accent_for('lime').primary in dashboard.styleSheet()


def test_the_power_button_follows_the_proxy(dashboard) -> None:
    dashboard.refresh_status()
    assert dashboard._power_button.text() == 'Encender'
    dashboard._toggle_proxy()
    assert dashboard._power_button.text() == 'Apagar'
    assert dashboard._config.proxy_enabled is True
    dashboard._toggle_proxy()
    assert dashboard._config.proxy_enabled is False


def test_the_geometry_survives_a_close(dashboard, config: ConfigManager) -> None:
    dashboard.resize(1024, 700)
    dashboard._store_geometry()
    assert config.window_geometry.count(',') == 3


# Rules page


def test_a_rule_can_be_added_from_the_form(dashboard, config: ConfigManager) -> None:
    view = dashboard.replacer_view
    view._label_input.setText('Espada')
    view._target_input.setText('1111111111')
    view._replacement_input.setText('2222222222')
    view._commit_rule()

    rules = config.get_rules(DEFAULT_PROFILE_NAME)
    assert [(rule.label, rule.target_id, rule.replacement_id) for rule in rules] == [
        ('Espada', 1111111111, 2222222222)
    ]


def test_an_empty_replacement_means_removal(dashboard, config: ConfigManager) -> None:
    view = dashboard.replacer_view
    view._target_input.setText('1111111111')
    view._commit_rule()

    rules = config.get_rules(DEFAULT_PROFILE_NAME)
    assert rules[0].removes is True


def test_a_bad_id_is_refused(dashboard, config: ConfigManager) -> None:
    view = dashboard.replacer_view
    view._target_input.setText('no soy una id')
    view._commit_rule()

    assert config.get_rules(DEFAULT_PROFILE_NAME) == []
    assert view._editor_hint.text()


def test_two_rules_cannot_share_a_target(dashboard, config: ConfigManager) -> None:
    config.set_rules(
        DEFAULT_PROFILE_NAME,
        [ReplacementRule('a', '', 1111111111, 2222222222)],
    )
    view = dashboard.replacer_view
    view.reload()
    view._target_input.setText('1111111111')
    view._replacement_input.setText('3333333333')
    view._commit_rule()

    assert len(config.get_rules(DEFAULT_PROFILE_NAME)) == 1


def test_the_table_lists_the_stored_rules(dashboard, config: ConfigManager) -> None:
    config.set_rules(
        DEFAULT_PROFILE_NAME,
        [
            ReplacementRule('a', 'uno', 1111111111, 2222222222),
            ReplacementRule('b', 'dos', 3333333333, 0),
        ],
    )
    view = dashboard.replacer_view
    view.reload()
    assert view._table.rowCount() == 2
    assert view._table.item(1, 3).text() == 'quitar'


def test_search_hides_rows(dashboard, config: ConfigManager) -> None:
    config.set_rules(
        DEFAULT_PROFILE_NAME,
        [
            ReplacementRule('a', 'uno', 1111111111, 2222222222),
            ReplacementRule('b', 'dos', 3333333333, 4444444444),
        ],
    )
    view = dashboard.replacer_view
    view.reload()
    view._search_input.setText('dos')
    assert view._table.isRowHidden(0) is True
    assert view._table.isRowHidden(1) is False


# Settings page


def test_settings_write_through_to_the_configuration(dashboard, config: ConfigManager) -> None:
    view = dashboard.settings_view
    view._close_to_tray.setChecked(False)
    assert config.close_to_tray is False
    view._opacity.setValue(44)
    assert config.glass_opacity == 44


def test_changing_the_transport_asks_for_a_restart(dashboard, config: ConfigManager) -> None:
    controller = dashboard._controller
    controller.running = True
    view = dashboard.settings_view
    index = view._transport.findData('direct_ip')
    view._transport.setCurrentIndex(index)
    assert config.upstream_transport_mode == 'direct_ip'
    assert controller.restarts == 1


# Activity page


def test_a_swap_reaches_the_activity_feed(dashboard, config: ConfigManager) -> None:
    import json

    config.set_rules(
        DEFAULT_PROFILE_NAME,
        [ReplacementRule('a', '', 1111111111, 2222222222)],
    )
    body = json.dumps([{'assetId': 1111111111, 'requestId': 'r'}]).encode('utf-8')
    dashboard._replacer.process_batch_request(body)

    feed = dashboard.activity_view._feed
    assert feed.rowCount() == 1
    assert feed.item(0, 2).text() == '2222222222'
