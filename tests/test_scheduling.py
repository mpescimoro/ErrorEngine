"""
When a query runs: its time window and days, First run at, the nights when the clock changes (Europe/Rome, 2026), and
the wait of a source that fails. The checks are run minute by minute, with the local time that the scheduler gets from
the clock.
"""
from datetime import datetime, time, timedelta, timezone

import pytest

from errorengine.models import MonitoredQuery
from errorengine.utils import format_local, local_to_utc, utc_to_local
from tests.helpers import MovingClock

OFFICE = {'schedule_start_time': time(8, 0), 'schedule_end_time': time(18, 0)}
NIGHT = {'schedule_start_time': time(22, 0), 'schedule_end_time': time(6, 0)}
WEEKDAYS = {'schedule_days': '1,2,3,4,5'}


@pytest.fixture(autouse=True)
def rome(app):
    app.config['TIMEZONE'] = 'Europe/Rome'


def query(minutes=60, first_run_at=None, **settings):
    return MonitoredQuery(check_interval_minutes=minutes, schedule_reference_time=first_run_at, **settings)


def rounds(start, hours):
    """The rounds of the scheduler, one a minute from a local time: in UTC, and as the clock shows them."""
    start = local_to_utc(datetime.fromisoformat(start))
    for minute in range(hours * 60):
        yield start + timedelta(minutes=minute), utc_to_local(start + timedelta(minutes=minute))


def runs(query, start, hours):
    """The local times at which the query runs, as 'Fri 08:00', from a local time."""
    done = []
    for moment, shown in rounds(start, hours):
        if query.should_run_now(shown)[0]:
            query.last_check_at = moment
            done.append(f'{shown:%a %H:%M}')
    return done


@pytest.mark.parametrize('settings, moment, inside', [
    ({}, '2026-10-30 03:00', True),                      # a Friday
    (OFFICE, '2026-10-30 07:59', False),
    (OFFICE, '2026-10-30 18:00:20', True),               # the last slot
    (OFFICE, '2026-10-30 18:01', False),
    (WEEKDAYS, '2026-10-31 12:00', False),
    (NIGHT, '2026-10-30 12:00', False),
    ({**NIGHT, **WEEKDAYS}, '2026-10-31 06:00', True),   # a night belongs to the day it starts
    ({**NIGHT, **WEEKDAYS}, '2026-10-31 23:00', False),
    ({**NIGHT, **WEEKDAYS}, '2026-11-02 02:00', False),
])
def test_the_time_window(settings, moment, inside):
    assert query(**settings).is_in_schedule(datetime.fromisoformat(moment)) is inside


@pytest.mark.parametrize('settings, start, hours, expected', [
    # Every day starts at First run at, and not when the window opens, even on Monday, after the days off
    (dict(OFFICE, **WEEKDAYS, minutes=240, first_run_at=time(9, 0)), '2026-11-28 00:00', 72,
     ['Mon 09:00', 'Mon 13:00', 'Mon 17:00']),
    (dict(WEEKDAYS, minutes=1440, first_run_at=time(8, 0)), '2026-11-27 00:00', 96, ['Fri 08:00', 'Mon 08:00']),
    (dict(NIGHT, minutes=180, first_run_at=time(23, 0)), '2026-11-28 12:00', 24,
     ['Sat 23:00', 'Sun 02:00', 'Sun 05:00']),
    # Midnight, the default, does not cut a night
    (dict(NIGHT, minutes=180), '2026-11-28 12:00', 24, ['Sat 22:00', 'Sun 00:00', 'Sun 03:00', 'Sun 06:00']),
    # Outside the window it sets only the rhythm
    (dict(OFFICE, minutes=1440, first_run_at=time(20, 0)), '2026-11-28 00:00', 48, ['Sat 08:00', 'Sun 08:00']),
    # The last slot of a day can be less than an interval before the first of the next one
    (dict(minutes=420), '2026-11-28 20:00', 10, ['Sat 20:00', 'Sat 21:00', 'Sun 00:00']),
    # A longer interval keeps its local times through a night of 25 hours, or of 23
    (dict(minutes=360), '2026-10-24 18:00', 20, ['Sat 18:00', 'Sun 00:00', 'Sun 06:00', 'Sun 12:00']),
    (dict(minutes=360), '2026-03-28 18:00', 20, ['Sat 18:00', 'Sun 00:00', 'Sun 06:00', 'Sun 12:00']),
    # In the hour that comes twice, it runs the first time. 02:30 does not exist on the other night: it runs an hour
    # later
    (dict(minutes=1440, first_run_at=time(2, 30)), '2026-10-25 00:00', 30, ['Sun 02:30', 'Mon 02:30']),
    (dict(minutes=1440, first_run_at=time(2, 30), last_check_at=datetime(2026, 3, 28, 1, 30)), '2026-03-29 00:00', 30,
     ['Sun 03:30', 'Mon 02:30']),
])
def test_the_runs(settings, start, hours, expected):
    assert runs(query(**settings), start, hours) == expected


@pytest.mark.parametrize('minutes', [5, 15, 60])
@pytest.mark.parametrize('night', ['2026-10-25', '2026-03-29'])
def test_up_to_an_hour_the_rhythm_does_not_change_with_the_clock(minutes, night):
    """No hour without runs, and no two runs together, on the nights when 02:00-03:00 comes twice or does not exist."""
    times, checked = [], query(minutes)
    for moment, shown in rounds(f'{night} 00:00', 5):
        if checked.should_run_now(shown)[0]:
            checked.last_check_at = moment
            times.append(moment)
    assert {later - earlier for earlier, later in zip(times, times[1:])} == {timedelta(minutes=minutes)}


@pytest.mark.parametrize('settings', [
    dict(minutes=15), dict(minutes=50), dict(OFFICE, **WEEKDAYS, first_run_at=time(9, 30)),
    dict(WEEKDAYS, minutes=1440, first_run_at=time(8, 0)), dict(NIGHT, minutes=30),
    dict(minutes=120, first_run_at=time(2, 30), schedule_days='6,7'),
    dict(minutes=1440, schedule_start_time=time(12, 0)),
])
def test_the_next_check_on_the_pages_is_the_round_that_runs_it(settings):
    """
    From a Friday through the night when the clock goes back: every round before a run had shown the time of that run.
    """
    checked, shown_as_next, ran = query(**settings), set(), 0
    for moment, shown in rounds('2026-10-23 10:17', 72):
        following = local_to_utc(checked.get_next_run_time(shown))
        if checked.should_run_now(shown)[0]:
            assert following <= moment and shown_as_next <= {moment}, (shown, shown_as_next)
            checked.last_check_at, shown_as_next, ran = moment, set(), ran + 1
        else:
            shown_as_next.add(following)
    assert ran


@pytest.mark.parametrize('first_run_at, following', [(time(12, 0), '2026-12-01 12:00'),
                                                     (time(6, 0), '2026-12-01 08:00')])
def test_a_slot_missed_while_errorengine_was_stopped(first_run_at, following):
    """It runs when the window opens again, and the page does not show a time in the past."""
    missed = query(1440, first_run_at, **OFFICE, last_check_at=datetime(2026, 11, 29, 11, 0))
    assert missed.get_next_run_time(datetime(2026, 11, 30, 19, 0)) == datetime.fromisoformat(following)


@pytest.mark.parametrize('field, ahead, runs', [
    ('last_check_at', 4, False), ('last_check_at', 6, True),
    ('failure_retry_at', 64, False), ('failure_retry_at', 66, True),   # a wait lasts an hour at most
])
def test_a_time_saved_with_a_clock_that_was_ahead(field, ahead, runs):
    """
    It would stop the checks until the clock gets there. A few minutes of difference between two clocks are normal.
    """
    now = datetime(2026, 11, 16, 9, 2)
    checked = query(15, **{'last_check_at': now - timedelta(minutes=30), field: now + timedelta(minutes=ahead)})
    with MovingClock(now.replace(tzinfo=timezone.utc)).running():
        assert checked.should_run_now()[0] is runs
        assert (local_to_utc(checked.get_next_run_time()) <= now) is runs


def test_the_wait_of_a_source_that_fails_in_the_hour_that_comes_twice():
    """It ends at 02:55 summer time: at 02:00 winter time, 5 minutes later, it is over."""
    failing = query(15, last_check_at=datetime(2026, 10, 25, 0, 45), failure_retry_at=datetime(2026, 10, 25, 0, 55))
    assert failing.should_run_now(utc_to_local(datetime(2026, 10, 25, 0, 54)))[0] is False
    assert failing.should_run_now(utc_to_local(datetime(2026, 10, 25, 1, 0)))[0] is True


def test_dates_are_shown_in_local_time():
    assert format_local(datetime(2026, 1, 15, 9, 30)) == '15/01/2026 10:30'
    assert format_local(datetime(2026, 7, 15, 9, 30), '%H:%M:%S') == '11:30:00'
