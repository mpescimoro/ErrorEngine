"""
Time windows: within a day, past midnight, the last slot of the window, the days of the week.
"""
import logging
import re
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path

import pytest

from errorengine import STATIC
from errorengine.utils import local_to_utc
from tests.helpers import MovingClock, make_query

ROOT = Path(__file__).resolve().parent.parent


class TestTimeWindows:
    FRIDAY = datetime(2026, 10, 30)          # a Friday

    def at(self, day_offset, hh, mm, ss=0):
        return self.FRIDAY + timedelta(days=day_offset, hours=hh, minutes=mm, seconds=ss)

    @pytest.mark.parametrize('start, end, days, day, hour, inside', [
        (None, None, '', 0, 10, True),                         # no window: always
        (dtime(8, 0), dtime(18, 0), '', 0, 12, True),
        (dtime(8, 0), dtime(18, 0), '', 0, 6, False),          # before the start
        (dtime(8, 0), dtime(18, 0), '', 0, 20, False),         # after the end
        (None, None, '1,2,3,4,5', 0, 12, True),                # Friday
        (None, None, '1,2,3,4,5', 1, 12, False),               # Saturday
    ])
    def test_window_within_a_day(self, app, start, end, days, day, hour, inside):
        q = make_query(schedule_start_time=start, schedule_end_time=end, schedule_days=days)
        assert q.is_in_schedule(self.at(day, hour, 0)) is inside

    def test_the_first_run_is_at_once_and_never_outside_the_window(self, app):
        q = make_query(schedule_start_time=dtime(8, 0), schedule_end_time=dtime(18, 0))
        assert q.should_run_now(self.at(0, 10, 0)) == (True, 'First run')
        assert q.should_run_now(self.at(0, 22, 0))[0] is False

    def test_window_past_midnight(self, app):
        q = make_query(schedule_start_time=dtime(22, 0), schedule_end_time=dtime(6, 0))
        assert q.is_in_schedule(self.at(0, 23, 30))
        assert q.is_in_schedule(self.at(1, 6, 0, 20))    # the last slot, after midnight
        assert not q.is_in_schedule(self.at(1, 6, 1))
        assert not q.is_in_schedule(self.at(0, 12, 0))

    def test_night_belongs_to_the_day_it_starts(self, app):
        q = make_query(schedule_start_time=dtime(22, 0), schedule_end_time=dtime(6, 0),
                       schedule_days='1,2,3,4,5')
        assert q.is_in_schedule(self.at(1, 2, 0))       # Saturday 02:00: Friday night
        assert not q.is_in_schedule(self.at(1, 23, 0))  # Saturday night
        assert not q.is_in_schedule(self.at(3, 2, 0))   # Monday 02:00: Sunday night

    def test_last_slot_of_the_window_runs(self, app):
        q = make_query(schedule_start_time=dtime(8, 0), schedule_end_time=dtime(18, 0),
                       check_interval_minutes=60)
        assert q.is_in_schedule(self.at(0, 18, 0, 20))
        assert not q.is_in_schedule(self.at(0, 18, 1))
        q.last_check_at = self.at(0, 17, 0, 30) - timedelta(hours=1)   # UTC, Rome is +1
        with app.app_context():
            app.config['TIMEZONE'] = 'Europe/Rome'
            should, reason = q.should_run_now(self.at(0, 18, 0, 20))
        assert should, reason

    def test_next_run_of_a_night_window(self, app):
        q = make_query(schedule_start_time=dtime(22, 0), schedule_end_time=dtime(6, 0),
                       check_interval_minutes=60)
        assert q.get_next_run_time(self.at(0, 12, 0)) == self.at(0, 22, 0)

    def test_no_days_means_every_day(self, app):
        assert make_query(schedule_days='').get_schedule_days_list() == [1, 2, 3, 4, 5, 6, 7]

    def test_form_warns_when_no_day_is_selected(self, app, client):
        q = make_query(schedule_days='')
        html = client.get(f'/queries/{q.id}/edit').get_data(as_text=True)
        assert 'id="noDaysModal"' in html and 'js/pages/query_form.js' in html
        page_js = (STATIC / 'js' / 'pages' / 'query_form.js').read_text(encoding='utf-8')
        assert 'scheduleCheck.noDays()' in page_js
        # An empty value saved earlier shows every day, so it is not taken for "no days"
        assert re.search(r'name="schedule_days" id="schedule_days"\s+value="1,2,3,4,5,6,7"', html)


class TestFirstRunAt:
    """The first check of every day, from the opening of the window; outside the window it sets only the minutes."""
    SUNDAY = datetime(2026, 11, 29)

    def runs(self, app, query, days=3):
        """The local times of the runs, minute by minute from Sunday 00:00, as the scheduler sees them (UTC)."""
        app.config['TIMEZONE'] = 'UTC'
        done, moment = [], self.SUNDAY
        while moment < self.SUNDAY + timedelta(days=days):
            if query.should_run_now(moment)[0]:
                done.append(moment)
                query.last_check_at = moment
            moment += timedelta(minutes=1)
        return done

    def first_of_each_day(self, moments):
        return [min(m for m in moments if m.date() == day).strftime('%a %H:%M')
                for day in sorted({m.date() for m in moments})]

    def test_every_day_from_first_run_at_inside_the_window(self, app):
        """It was 09:00 on Monday, after a day off, and 08:00 on the other days."""
        q = make_query(check_interval_minutes=60, schedule_reference_time=dtime(9, 0), schedule_days='1,2,3,4,5',
                       schedule_start_time=dtime(8, 0), schedule_end_time=dtime(18, 0))
        done = self.runs(app, q, days=4)
        assert self.first_of_each_day(done) == ['Mon 09:00', 'Tue 09:00', 'Wed 09:00']
        assert len(done) == 3 * 10   # 09:00 to 18:00
        app.config['TIMEZONE'] = 'UTC'
        assert q.get_next_run_time(self.SUNDAY + timedelta(days=2, hours=8, minutes=30)) == \
            self.SUNDAY + timedelta(days=2, hours=9)

    def test_nothing_before_it_without_a_window(self, app):
        q = make_query(check_interval_minutes=240, schedule_reference_time=dtime(9, 0))
        assert {m.strftime('%H:%M') for m in self.runs(app, q)} == {'09:00', '13:00', '17:00', '21:00'}

    def test_a_window_past_midnight(self, app):
        q = make_query(check_interval_minutes=60, schedule_start_time=dtime(22, 0), schedule_end_time=dtime(6, 0))
        assert len(self.runs(app, q, days=2)) == 7 + 9 + 2    # 00-06, 22-06, 22-23: midnight cuts nothing
        q = make_query('Night', check_interval_minutes=60, schedule_reference_time=dtime(23, 0),
                       schedule_start_time=dtime(22, 0), schedule_end_time=dtime(6, 0))
        done = self.runs(app, q, days=2)
        assert '22:00' not in {m.strftime('%H:%M') for m in done} and '05:00' in {m.strftime('%H:%M') for m in done}
        app.config['TIMEZONE'] = 'UTC'
        assert q.get_next_run_time(self.SUNDAY + timedelta(hours=12)) == self.SUNDAY + timedelta(hours=23)

    def test_outside_the_window_it_sets_the_rhythm_only(self, app):
        """A daily check at 20:00 with a window 08-18 runs when the window opens: on Monday too, which it skipped."""
        q = make_query(check_interval_minutes=1440, schedule_reference_time=dtime(20, 0), schedule_days='1,2,3,4,5',
                       schedule_start_time=dtime(8, 0), schedule_end_time=dtime(18, 0))
        assert self.first_of_each_day(self.runs(app, q, days=4)) == ['Mon 08:00', 'Tue 08:00', 'Wed 08:00']

    def test_a_daily_check_after_a_day_off(self, app):
        """Not at 00:00 on Monday for the slot of Sunday: at 08:00."""
        q = make_query(check_interval_minutes=1440, schedule_reference_time=dtime(8, 0), schedule_days='1,2,3,4,5')
        assert [m.strftime('%a %H:%M') for m in self.runs(app, q)] == ['Mon 08:00', 'Tue 08:00']


class TestAClockThatWasAhead:
    """And has been put right: a time saved with it would stop the checks until the clock gets there."""
    NOW = datetime(2026, 11, 16, 9, 2)   # UTC
    CLOCK = MovingClock(NOW.replace(tzinfo=timezone.utc))

    @pytest.mark.parametrize('ahead, runs', [(timedelta(minutes=4), False), (timedelta(minutes=6), True),
                                             (timedelta(days=300), True)])
    def test_the_last_check(self, app, ahead, runs):
        query = make_query(check_interval_minutes=15, last_check_at=self.NOW + ahead)
        with self.CLOCK.running():
            assert query.should_run_now()[0] is runs
            assert local_to_utc(query.get_next_run_time()) == (self.NOW if runs else self.NOW.replace(minute=15))

    @pytest.mark.parametrize('ahead, runs', [(timedelta(minutes=64), False), (timedelta(minutes=66), True),
                                             (timedelta(days=300), True)])
    def test_the_wait_of_a_source_that_fails(self, app, ahead, runs):
        """An hour at most (monitor_service.py)."""
        query = make_query(check_interval_minutes=15, last_check_at=self.NOW - timedelta(minutes=30),
                           failure_retry_at=self.NOW + ahead)
        with self.CLOCK.running():
            assert query.should_run_now()[0] is runs
            assert (local_to_utc(query.get_next_run_time()) <= self.NOW) is runs


def test_the_next_run_skips_the_days_off(app):
    # Mondays and Wednesdays, every hour: after Monday's last hour, Wednesday at midnight, not Tuesday or Thursday
    query = make_query(check_interval_minutes=60, schedule_days='1,3')
    monday = datetime(2026, 11, 30)
    query.last_check_at = monday.replace(hour=23)
    assert query.get_next_run_time(monday.replace(hour=23, minute=30)) == datetime(2026, 12, 2, 0, 0)
    # With First run at the hours fall at :30, and the day starts there
    query.schedule_reference_time = dtime(7, 30)
    query.last_check_at = monday.replace(hour=23, minute=30)
    assert query.get_next_run_time(monday.replace(hour=23, minute=45)) == datetime(2026, 12, 2, 7, 30)


def test_a_schedule_that_never_runs_says_so(app, caplog):
    query = make_query(name='Never', schedule_days='8')   # no day of the week, as only a hand-made row can hold
    with caplog.at_level(logging.ERROR, logger='errorengine.models'):
        assert query.get_next_run_time(datetime(2026, 11, 30, 10, 0)) is None
    assert 'Query Never: no time to run it in the 8 days after 30/11/2026' in caplog.text


@pytest.mark.parametrize('settings', [
    {'check_interval_minutes': 15},
    {'check_interval_minutes': 60, 'schedule_reference_time': dtime(7, 30), 'schedule_days': '1,2,3,4,5',
     'schedule_start_time': dtime(7, 0), 'schedule_end_time': dtime(19, 0)},
    {'check_interval_minutes': 1440, 'schedule_reference_time': dtime(8, 0), 'schedule_days': '1,2,3,4,5'},
    {'check_interval_minutes': 30, 'schedule_start_time': dtime(22, 0), 'schedule_end_time': dtime(6, 0)},
    {'check_interval_minutes': 120, 'schedule_reference_time': dtime(2, 30), 'schedule_days': '6,7'},
])
def test_the_pages_show_the_round_the_scheduler_runs_it_at(app, settings):
    """
    Minute by minute, as the scheduler, from a Friday at 10:17 through the night the clock goes back: every
    round before a run showed that round as the next run, the first one too, and at the round of a run the
    query showed as due.
    """
    from errorengine.utils import local_to_utc, utc_to_local
    app.config['TIMEZONE'] = 'Europe/Rome'
    query = make_query(name='Aligned', **settings)
    shown, runs = set(), 0
    first_round = local_to_utc(datetime(2026, 10, 23, 10, 17))
    for minute in range(3 * 24 * 60):
        now_utc = first_round + timedelta(minutes=minute)
        now = utc_to_local(now_utc)
        next_run = local_to_utc(query.get_next_run_time(now))
        if query.should_run_now(now)[0]:
            assert next_run <= now_utc and shown <= {now_utc}, (now, shown)
            shown, runs = set(), runs + 1
            query.last_check_at = now_utc
        else:
            shown.add(next_run)
    assert runs
