"""
The statistics, counted by the database: reading the errors one by one took seconds with some months of them. The
average time to resolve, the trend, and the errors of each local day, days of 23 and 25 hours included.
"""
import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event

from errorengine.models import db, ErrorRecord
from errorengine.utils import get_utc_now, local_to_utc
from tests.helpers import fixed_clock, make_query


def error(query, first_seen, resolved=None):
    db.session.add(ErrorRecord(query_id=query.id, error_hash=f'{first_seen}', error_data='{}', first_seen_at=first_seen,
                               resolved_at=resolved))
    db.session.commit()


def test_each_query_and_all_of_them(app, client):
    orders, stock, now = make_query('Orders'), make_query('Stock'), get_utc_now()
    for query, seen, resolved in ((orders, 5, 3), (orders, 10, 6), (orders, 1, None), (stock, 31, 1),
                                  (orders, 40 * 24, 31 * 24)):   # a month ago: not counted
        error(query, now - timedelta(hours=seen), None if resolved is None else now - timedelta(hours=resolved))
    for which, average, week, active in (('&query_id=1', 3.0, 3, 1), ('&query_id=2', 30.0, 1, 0), ('', 12.0, 4, 1)):
        answer = client.get(f'/api/stats/overview?days=7{which}').get_json()
        assert [answer[name] for name in ('avg_resolution_hours', 'errors_week', 'errors_active')] == [
            average, week, active]
        assert sum(day['count'] for day in client.get(f'/api/stats/timeline?{which}').get_json()) == week
    assert client.get('/api/stats/by-query?query_id=1').get_json() == {'total_errors': 3, 'active_errors': 1}
    assert [(row['name'], row['error_count'], row['active_count'])
            for row in client.get('/api/stats/all-queries').get_json()] == [('Orders', 3, 1), ('Stock', 1, 0)]


@pytest.mark.parametrize('days_ago, says', [((), (0, 0, 'stable')), ((1,), (1, 100, 'up')),
                                            ((1, 8, 9), (1, -50, 'down')), ((1, 8, 15), (1, 0, 'stable'))])
def test_the_trend_compares_with_the_days_before(app, client, days_ago, says):
    query, now = make_query(), get_utc_now()
    for days in days_ago:
        error(query, now - timedelta(days=days))
    answer = client.get('/api/stats/overview?days=7').get_json()
    assert (answer['errors_week'], answer['trend_percent'], answer['trend_direction']) == says


@pytest.mark.parametrize('days', [('2026-03-28', '2026-03-29', '2026-03-30'),
                                  ('2026-10-24', '2026-10-25', '2026-10-26')])
def test_days_of_23_and_25_hours(app, client, days):
    """They go from local midnight to local midnight."""
    app.config['TIMEZONE'] = 'Europe/Rome'
    query = make_query()
    for day in days:
        for minute in ('00:01', '23:59'):
            error(query, local_to_utc(datetime.fromisoformat(f'{day} {minute}')))
    with fixed_clock(datetime.fromisoformat(f'{days[-1]} 23:59:30')):
        timeline = client.get('/api/stats/timeline?days=3').get_json()
    assert [(day['date'], day['count']) for day in timeline] == [(day, 2) for day in days]


def test_the_errors_are_not_read_one_by_one(app, client):
    error(make_query(), get_utc_now() - timedelta(hours=2), get_utc_now())
    reads = []

    def read(connection, cursor, statement, *_):
        if 'error_records' in statement:
            reads.append(statement.split('\nFROM')[0])
    event.listen(db.engine, 'before_cursor_execute', read)
    for path in ('overview', 'timeline', 'by-query?query_id=1', 'all-queries'):
        assert client.get(f'/api/stats/{path}').status_code == 200
    assert reads and all(re.search(r'\b(count|avg|max)\(', read) for read in reads)
