"""
What pip installs: every package pinned to a version, those that the others need too, so that two installations are
the same. The drivers chosen in place of all are in tests/test_first_start.py.
"""
import importlib.metadata
import re
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
FILES = ('requirements.txt', 'requirements-drivers.txt')
SYSTEMS = (
    {'sys_platform': 'win32', 'platform_system': 'Windows', 'os_name': 'nt', 'platform_machine': 'AMD64'},
    {'sys_platform': 'linux', 'platform_system': 'Linux', 'os_name': 'posix', 'platform_machine': 'x86_64'},
    {'sys_platform': 'linux', 'platform_system': 'Linux', 'os_name': 'posix', 'platform_machine': 'aarch64'},
    {'sys_platform': 'darwin', 'platform_system': 'Darwin', 'os_name': 'posix', 'platform_machine': 'arm64'},
)


def packages(text) -> dict:
    lines = [Requirement(line) for line in text.splitlines() if line and not line.startswith('#')]
    return {canonicalize_name(requirement.name): requirement for requirement in lines}


def test_every_package_is_pinned_and_so_is_what_it_needs():
    """On Windows, Linux and macOS, with the Python that runs the tests: CI runs them with each version."""
    core, drivers = [(ROOT / name).read_text(encoding='utf-8') for name in FILES]
    listed = {**packages(core), **packages(drivers)}
    needed = set()
    for name, requirement in listed.items():
        assert re.fullmatch(r'==[\w.]+', str(requirement.specifier)), requirement
        try:
            needs = importlib.metadata.requires(name) or []
        except importlib.metadata.PackageNotFoundError:
            pytest.skip(f'{name} is not installed here')
        for need in map(Requirement, needs):
            wanted = need.marker is None or any(need.marker.evaluate({**system, 'extra': extra})
                                                for system in SYSTEMS for extra in requirement.extras or {''})
            # psycopg asks for its own version of psycopg-binary: that is pinned already
            if wanted and not str(need.specifier).startswith('=='):
                needed.add(canonicalize_name(need.name))
    assert needed - set(listed) == set(), 'needed by a package, missing from requirements.txt'
    last_part = core.split('# What the packages above and the drivers need', 1)[1].split('\n', 1)[1]
    assert set(packages(last_part)) - needed == set(), 'in the last part of requirements.txt, needed by no package'


def test_a_driver_not_installed_by_default_names_the_line_to_turn_on(monkeypatch):
    from errorengine.sources.db_drivers.as400 import AS400Driver
    monkeypatch.setattr(AS400Driver, 'installed', classmethod(lambda cls: False))
    line = re.search(r'^# (ibm_db==[\d.]+)$', (ROOT / 'requirements-drivers.txt').read_text(encoding='utf-8'), re.M)
    assert AS400Driver.needs() == [line[1]]
