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
    from fleasen.cache import SwapActivity
    from fleasen.gui.dashboard import Dashboard

    window = Dashboard(config, SwapActivity())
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


def test_the_apply_button_waits_for_roblox_to_close(
    dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fleasen.gui import dashboard as dashboard_module

    monkeypatch.setattr(dashboard_module, 'is_roblox_running', lambda: False)
    dashboard.refresh_status()
    assert dashboard._apply_button.isEnabled() is True

    monkeypatch.setattr(dashboard_module, 'is_roblox_running', lambda: True)
    dashboard.refresh_status()
    assert dashboard._apply_button.isEnabled() is False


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


def test_a_rule_without_a_replacement_is_refused(dashboard, config: ConfigManager) -> None:
    view = dashboard.replacer_view
    view._target_input.setText('1111111111')
    view._commit_rule()

    assert config.get_rules(DEFAULT_PROFILE_NAME) == []
    assert view._editor_hint.text()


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
    assert view._table.item(1, 3).text() == 'sin objeto'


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


# Activity page


def test_a_written_swap_reaches_the_activity_feed(dashboard) -> None:
    dashboard._activity.record(
        target_id=1111111111,
        replacement_id=2222222222,
        status='applied',
        detail='7102 bytes written',
        ok=True,
    )

    feed = dashboard.activity_view._feed
    assert feed.rowCount() == 1
    assert feed.item(0, 1).text() == '1111111111'
    assert feed.item(0, 2).text() == '2222222222'
    assert feed.item(0, 3).text() == 'aplicado'
    assert dashboard.activity_view._applied_label.text() == '1'


def test_a_rule_waiting_for_a_first_load_is_counted_apart(dashboard) -> None:
    dashboard._activity.record(
        target_id=1111111111,
        replacement_id=2222222222,
        status='not_cached',
        detail='not in the cache yet',
        ok=False,
        pending=True,
    )

    view = dashboard.activity_view
    assert view._pending_label.text() == '1'
    assert view._failed_label.text() == '0'
    assert view._feed.item(0, 3).text() == 'falta cargarlo en el juego'
