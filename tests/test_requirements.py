"""
What pip installs: every package is pinned to a version, and so are those that the others need, so that two
installations are the same.
"""
import importlib.metadata
import re

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from errorengine import ROOT
from errorengine.sources.db_drivers.as400 import AS400Driver

SYSTEMS = [dict(zip(('sys_platform', 'platform_system', 'os_name', 'platform_machine'), names)) for names in (
    ('win32', 'Windows', 'nt', 'AMD64'), ('linux', 'Linux', 'posix', 'x86_64'), ('linux', 'Linux', 'posix', 'aarch64'),
    ('darwin', 'Darwin', 'posix', 'arm64'))]


def packages(text) -> dict:
    lines = [Requirement(line) for line in text.splitlines() if line and not line.startswith('#')]
    return {canonicalize_name(requirement.name): requirement for requirement in lines}


def test_every_package_is_pinned_and_so_is_what_it_needs():
    """On Windows, Linux and macOS, with the Python that runs the tests: CI runs them with each version."""
    core, drivers = ((ROOT / f'requirements{name}.txt').read_text(encoding='utf-8') for name in ('', '-drivers'))
    listed, needed = {**packages(core), **packages(drivers)}, set()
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
    monkeypatch.setattr(AS400Driver, 'library', 'not_installed_here')
    lines = (ROOT / 'requirements-drivers.txt').read_text(encoding='utf-8')
    assert AS400Driver.needs() == re.findall(r'^# (ibm_db==[\d.]+)$', lines, re.M)
