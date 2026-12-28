"""
Saved objects for the tests: queries with their channels and routing rules, connections, channels; the rows of a
source, the result of a job, a clock that the test moves; a copy of the project, to start ErrorEngine for real.
"""
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone

from errorengine import ROOT
from errorengine.config import TestingConfig
from errorengine.models import (db, DatabaseConnection, MonitoredQuery, NotificationChannel, RoutingRule,
                                RoutingCondition)
from errorengine.sources.db_drivers.base import Row
from errorengine.utils import get_configured_timezone
from tests import edges


def make_query(name='Orders', channels=(), rules=(), **kwargs):
    """
    A saved query, SELECT 1 keyed on ID unless given. rules: (recipients, [(field, value)]), with a dict of
    RoutingRule fields as a third item if needed; conditions compare with equals, a rule joins them with OR
    unless it says otherwise, and the rules take priority in the order given.
    """
    kwargs.setdefault('sql_query', 'SELECT 1')
    kwargs.setdefault('key_fields', 'ID')
    query = MonitoredQuery(name=name, **kwargs)
    query.notification_channels.extend(channels)
    db.session.add(query)
    db.session.flush()
    for i, (recipients, conditions, *options) in enumerate(rules):
        fields = {'priority': i, 'is_active': True, 'condition_logic': 'OR', **(options[0] if options else {})}
        rule = RoutingRule(query_id=query.id, name=f'Rule {i}', recipients=recipients, **fields)
        db.session.add(rule)
        db.session.flush()
        db.session.add_all(RoutingCondition(rule_id=rule.id, field_name=field, operator='equals', value=value)
                           for field, value in conditions)
    db.session.commit()
    return query


def make_connection(name='ERP'):
    """A saved connection, to a SQLite database in memory."""
    connection = DatabaseConnection(name=name, db_type='sqlite', database=':memory:')
    db.session.add(connection)
    db.session.commit()
    return connection


def make_channel(name, channel_type='webhook'):
    channel = NotificationChannel(name=name, channel_type=channel_type, config='{}', is_active=True)
    db.session.add(channel)
    db.session.commit()
    return channel


def job_result(client, response, seconds=10):
    """
    What a Run now or a Test gives: they answer with a job, asked for until it is done, as the page does.
    An answer without a job (refused, or a confirmation asked) is given as it is.
    """
    answer = response.get_json()
    if response.status_code != 202:
        return answer
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{answer['job']}").get_json()
        if job['status'] == 'done':
            return job['result']
        assert job['status'] == 'running', job
        time.sleep(0.02)
    raise AssertionError(f'job not done in {seconds} s')


class MovingClock:
    """The clock of ErrorEngine, at a UTC time that the test changes: with clock.running(): clock.time += ..."""

    def __init__(self, time: datetime):
        self.time = time

    def running(self):
        moving = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return moving.time.astimezone(tz) if tz else moving.time.replace(tzinfo=None)
        return edges.clock(Clock)


def fixed_clock(local_moment):
    """The clock of ErrorEngine at that local time, in the configured time zone."""
    return MovingClock(local_moment.replace(tzinfo=get_configured_timezone()).astimezone(timezone.utc)).running()


def read(columns, rows) -> tuple:
    """What a source gives for these rows: the columns, and the rows as Row, as the drivers and HTTP give them."""
    return list(columns), [Row(row) for row in rows]


def project_copy(tmp_path):
    """A copy of the project, a free port and the settings: serve.py writes its log next to itself
    and reads the .env there."""
    project = tmp_path / 'ErrorEngine'
    shutil.copytree(ROOT, project, ignore=shutil.ignore_patterns(
        '.git', 'venv', '.venv', 'logs', 'instance', 'lib', 'docs', 'tests', '__pycache__', '*.db', '.env'))
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    env = {name: os.environ[name] for name in ('PATH', 'SYSTEMROOT') if name in os.environ}
    env.update(ERRORENGINE_HOST='127.0.0.1', ERRORENGINE_PORT=str(port),
               ERRORENGINE_ENCRYPTION_KEY=TestingConfig.ENCRYPTION_KEY,
               DATABASE_URL=f"sqlite:///{(tmp_path / 'ee.db').as_posix()}")
    return project, port, env


def start(project, port, env, command=('serve.py',), stderr=subprocess.DEVNULL, stdin=None):
    """serve.py, or another command of Python, once its port answers."""
    server = subprocess.Popen([sys.executable, *command], cwd=project, env=env, stderr=stderr, stdin=stdin)
    deadline = time.monotonic() + 60
    while True:
        try:
            socket.create_connection(('127.0.0.1', port), timeout=1).close()
            return server
        except OSError:
            assert server.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
