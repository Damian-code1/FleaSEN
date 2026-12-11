"""Names, credits and the packaged icon."""

from __future__ import annotations

from pathlib import Path

import pytest

import fleasen
from fleasen.utils import APP_CREDITS, APP_NAME, APP_REPO, APP_VERSION, get_icon_path

_SOURCE = Path(fleasen.__file__).parent


def test_application_identity() -> None:
    assert APP_NAME == 'FleaSEN'
    assert APP_CREDITS == '@evoosen'
    assert APP_REPO == 'https://github.com/Damian-code1/FleaSEN'
    assert fleasen.__version__ == APP_VERSION


def test_the_version_is_readable() -> None:
    assert APP_VERSION
    assert APP_VERSION[0].isdigit()


def test_no_source_file_still_says_fleasion() -> None:
    # The GPL attribution of the project this one derives from is the single
    # allowed mention, and it has to stay.
    allowed = 'deriva de fleasion'
    offenders: list[str] = []
    for path in _SOURCE.rglob('*.py'):
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if 'fleasion' in line.casefold() and allowed not in line.casefold():
                offenders.append(f'{path.relative_to(_SOURCE).as_posix()}:{number}')
    assert offenders == []


def test_the_icon_ships_with_the_package() -> None:
    icon = get_icon_path()
    assert icon is not None
    assert icon.suffix == '.ico'
    assert icon.stat().st_size > 1024


def test_the_icon_holds_every_expected_size() -> None:
    icon = get_icon_path()
    assert icon is not None
    image = pytest.importorskip('PIL.Image')
    with image.open(icon) as handle:
        sizes = set(handle.info['sizes'])
    assert (256, 256) in sizes
    assert (32, 32) in sizes
    assert (16, 16) in sizes
