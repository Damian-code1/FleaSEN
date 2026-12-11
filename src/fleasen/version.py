"""Project version helpers."""

from __future__ import annotations

import sys
import tomllib
from importlib.metadata import PackageNotFoundError, version as distribution_version
from pathlib import Path

from packaging.version import InvalidVersion, Version

_DISTRIBUTION_NAME = 'fleasen'
_UNKNOWN_VERSION = '0.0.0'


def read_project_version(pyproject_path: Path = Path('pyproject.toml')) -> str:
    """Read and validate the canonical version from a project file.

    Parameters
    ----------
    pyproject_path
        Location of the ``pyproject.toml`` that declares the project.

    Returns
    -------
    str
        The validated version string.
    """
    pyproject = tomllib.loads(pyproject_path.read_text(encoding='utf-8'))
    project = pyproject.get('project')
    if not isinstance(project, dict) or project.get('name') != _DISTRIBUTION_NAME:
        raise ValueError(f'{pyproject_path} does not describe the {_DISTRIBUTION_NAME} project.')

    project_version = project.get('version')
    if not isinstance(project_version, str) or not project_version:
        raise ValueError(f'{pyproject_path} does not contain a project version.')

    Version(project_version)
    return project_version


def _read_pyproject_version() -> str | None:
    module_path = Path(__file__).resolve()
    try:
        project_root = module_path.parents[2]
    except IndexError:
        return None

    source_module_path = project_root / 'src' / 'fleasen' / module_path.name
    if source_module_path.resolve() != module_path:
        return None

    pyproject_path = project_root / 'pyproject.toml'
    if not pyproject_path.is_file():
        return None

    try:
        return read_project_version(pyproject_path)
    except InvalidVersion, ValueError, OSError:
        return None


def _read_installed_version() -> str | None:
    try:
        return distribution_version(_DISTRIBUTION_NAME)
    except PackageNotFoundError:
        return None


def read_version() -> str:
    """Return the running application version."""
    if getattr(sys, 'frozen', False):
        return _read_installed_version() or _UNKNOWN_VERSION
    return _read_pyproject_version() or _read_installed_version() or _UNKNOWN_VERSION
