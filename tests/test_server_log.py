"""The log of the server, as serve.py sets it up: its level, and no secrets or rows of a source in it."""
import os
import subprocess
import sys

import pytest

from errorengine import ROOT
from errorengine.utils import format_size

SCRIPT = '''
import logging, serve
from sqlalchemy import text
from errorengine.app import create_app
from errorengine.models import db
print(logging.getLogger().level)
with create_app('testing').app_context():
    logging.getLogger('any').warning('GET https://api.example.com/rows?token=%s', 'the-secret')
    try:
        db.session.execute(text('INSERT INTO absent VALUES (:value)'), {'value': 'a row of a source'})
    except Exception as error:
        logging.getLogger('any').error(error)
'''


@pytest.mark.parametrize('level, used, warned', [('warning', '30', False), ('', '20', False), ('verbose', '20', True)])
def test_from_the_first_line(level, used, warned):
    out = subprocess.run([sys.executable, '-c', SCRIPT], cwd=ROOT, env=dict(os.environ, LOG_LEVEL=level),
                         capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == used
    assert ("LOG_LEVEL='VERBOSE' is not DEBUG, INFO, WARNING or ERROR: the log uses INFO" in out.stderr) is warned
    assert 'rows?token=***' in out.stderr and 'INSERT INTO absent' in out.stderr
    assert 'the-secret' not in out.stderr and 'a row of a source' not in out.stderr


def test_sizes_are_readable():
    assert [format_size(size) for size in (0, 1023, 1024, 1536, 250_000, 10 * 1024 ** 2, 5 * 1024 ** 3)] == [
        '0 B', '1023 B', '1.0 KB', '1.5 KB', '244 KB', '10 MB', '5.0 GB']
