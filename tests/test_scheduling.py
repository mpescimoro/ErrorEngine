"""
Time windows: within a day, past midnight, the last slot of the window, the days of the week.
"""
import re
from datetime import datetime, time as dtime, timedelta

import pytest

from tests.helpers import make_query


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
        assert 'id="noDaysModal"' in html and 'scheduleCheck.noDays()' in html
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

    def test_an_interval_that_does_not_divide_the_day_is_not_cut(self, app):
        """Every 7 hours from 09:00 the times shift across days: 06:00 too, as the form has not checked it."""
        q = make_query(check_interval_minutes=420, schedule_reference_time=dtime(9, 0))
        assert {'06:00', '09:00', '16:00', '23:00'} <= {m.strftime('%H:%M') for m in self.runs(app, q)}

    def test_a_daily_check_after_a_day_off(self, app):
        """Not at 00:00 on Monday for the slot of Sunday: at 08:00."""
        q = make_query(check_interval_minutes=1440, schedule_reference_time=dtime(8, 0), schedule_days='1,2,3,4,5')
        assert [m.strftime('%a %H:%M') for m in self.runs(app, q)] == ['Mon 08:00', 'Tue 08:00']
