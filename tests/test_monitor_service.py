"""
The check of a query: errors found, seen again and resolved, reminders, what the run says, key fields, disabled
connections, a query that changes during its check, a full disk.
"""
from datetime import timedelta
from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError

from errorengine import scheduler
from errorengine.models import db, ErrorRecord, MonitoredQuery, QueryLog
from errorengine.monitor_service import monitor_service
from errorengine.notifications.email_service import SentEmail
from errorengine.utils import get_utc_now
from tests import edges
from tests.helpers import active_errors, check, make_connection, make_query, read

ONE, TWO = {'ID': '001', 'CODE': 'ERR001'}, {'ID': '002', 'CODE': 'ERR002'}


def counts(result):
    return result['status'], result['new_errors'], result['resolved_errors']


class TestErrors:

    def test_found_seen_again_and_resolved(self, app):
        query = make_query(email_recipients='ops@x.it')
        result, emails = check(query, ONE, TWO)
        assert counts(result) == ('success', 2, 0) and emails.call_args.kwargs['email_type'] == 'new_errors'
        first = active_errors(query)[0]
        first.last_seen_at = query.last_error_at = long_ago = get_utc_now() - timedelta(days=1)
        # The same error, whatever changes outside its key fields: it is not new, and its data follows the source
        result, emails = check(query, {'ID': '001', 'CODE': 'changed', 'OWNER': 'Anna'})
        assert counts(result) == ('success', 0, 1) and not emails.called
        again, = active_errors(query)
        assert (again.id, again.occurrence_count, query.last_error_at) == (first.id, 2, long_ago)
        assert again.last_seen_at > long_ago
        assert again.get_error_data() == {'ID': '001', 'CODE': 'changed', 'OWNER': 'Anna'}
        # Back after it was resolved, it is a new one
        check(query)
        assert counts(check(query, ONE)[0]) == ('success', 1, 0) and active_errors(query)[0].id != first.id
        assert query.last_error_at > long_ago

    def test_resolved_after_some_checks_in_a_row_without_it(self, app):
        query = make_query(email_recipients='ops@x.it', resolve_after_checks=3)
        check(query, ONE, TWO)
        ids = [error.id for error in active_errors(query)]
        # Back before then, it is the same error; a check that fails does not count
        for rows in ((), (), (ONE, TWO), (), (RuntimeError('down'),), ()):
            result, emails = check(query, *rows)
            assert counts(result)[1:] == (0, 0) and not emails.called
            assert [error.id for error in active_errors(query)] == ids
        assert counts(check(query, ONE)[0]) == ('success', 0, 1)

    @pytest.mark.parametrize('failure', [RuntimeError('ORA-12541'), 'MAX_ROWS', 'key fields'])
    def test_a_check_that_fails_changes_nothing(self, app, failure):
        query = make_query()
        check(query, ONE)
        app.config['MAX_ROWS'] = 1
        query.source_type = 'http'
        query.set_source_config({'url': 'https://api.x.com/items'})
        db.session.commit()
        answer = [{'ID': 2}, {'ID': 3}] if failure == 'MAX_ROWS' else [{'CODE': 2}]
        with edges.http_request(side_effect=failure if isinstance(failure, Exception) else None,
                                return_value=edges.answer(answer)):
            result = monitor_service.check_query(query)
        assert counts(result) == ('error', 0, 0) and str(failure).lower() in result['error_message'].lower()
        assert query.consecutive_failures == 1 and len(active_errors(query)) == 1

    def test_rows_with_the_same_key_fields_are_one_error_and_the_run_says_so(self, app):
        query = make_query(key_fields='CODE')
        result, _ = check(query, ONE, {**TWO, 'CODE': 'ERR001'}, TWO)
        assert counts(result) == ('success', 2, 0)
        assert result['error_message'] == '3 rows are 2 errors: those with the same CODE count as one'
        assert check(query, ONE, TWO)[0]['error_message'] is None

    def test_half_a_character_does_not_stop_the_query(self, app):
        """
        An API that cuts a text at a fixed length can leave half an emoji, which no database accepts: a ? takes its
        place.
        """
        query = make_query()
        assert [check(query, {'ID': 'a \ud83d'})[0]['new_errors'] for _ in range(2)] == [1, 0]
        assert active_errors(query)[0].get_error_data() == {'ID': 'a ?'}


class TestKeyFields:

    @pytest.mark.parametrize('key_fields, says', [
        ('ID, NAME', 'Key fields not in the results: NAME (columns: ID, CODE)'), (' , ', 'No key fields'),
        ('ID,CODE', 'Key fields with binary data, which cannot tell one error from another: CODE')])
    def test_without_which_every_row_would_be_one_error(self, app, key_fields, says):
        query = make_query(key_fields=key_fields)
        result, _ = check(query, {'ID': 1, 'CODE': '<binary>'}, {'ID': 2, 'CODE': '<binary>'})
        assert result['status'] == 'error' and says in result['error_message'] and active_errors(query) == []

    def test_names_in_any_case_and_no_columns_without_rows(self, app):
        query = make_query(key_fields=' id ,, code,')
        assert check(query, ONE, TWO)[0]['new_errors'] == 2
        with edges.source(return_value=([], [])):   # an HTTP source without rows has no columns either
            assert monitor_service.check_query(query)['resolved_errors'] == 2


class TestReminders:

    @pytest.mark.parametrize('changes, due', [
        ({}, True), ({'sent': 10}, False),
        # Checked every hour, with a reminder every hour: the wait between two checks is a few seconds shorter
        ({'sent': 55.1, 'every': 60}, True), ({'sent': 54.9, 'every': 60}, False),
        ({'sent': 59.4, 'every': 1}, False), ({'sent': 59.6, 'every': 1}, True),
        ({'email_sent_at': None}, False), ({'reminder_count': 5}, False), ({'state': 'assigned'}, False),
        ({'state': 'ignored'}, False), ({'missing_checks': 1}, False),   # maybe resolved
    ])
    def test_when_one_is_due(self, app, changes, due):
        changes = dict(changes)
        sent = get_utc_now() - timedelta(minutes=changes.pop('sent', 120))
        query = make_query(reminder_enabled=True, reminder_interval_minutes=60, reminder_max_count=5,
                           check_interval_minutes=changes.pop('every', 15))
        error = ErrorRecord(**{'email_sent_at': sent, 'reminder_count': 0, **changes})
        assert error.needs_reminder(query) is due

    def test_what_is_still_open_with_its_latest_data(self, app):
        query, other = (make_query(name, email_recipients='ops@x.it', reminder_enabled=True,
                                   reminder_interval_minutes=60) for name in ('Orders', 'Invoices'))
        check(other, TWO)
        check(query, ONE)
        ErrorRecord.query.update({'email_sent_at': get_utc_now() - timedelta(hours=2)})
        result, emails = check(query, {**ONE, 'CODE': 'changed'})
        assert result['reminders_sent'] == emails.call_count == 1
        sent = emails.call_args.kwargs
        assert (sent['email_type'], sent['errors']) == ('reminder', [{'ID': '001', 'CODE': 'changed'}])
        # The next reminder counts from this one, and one that did not go out is tried again at the next check
        assert not check(query, ONE)[1].called
        ErrorRecord.query.update({'last_reminder_at': get_utc_now() - timedelta(hours=2)})
        for sent, count in ((SentEmail(False, 'refused'), 1), (SentEmail(True), 2)):
            assert check(query, ONE, sent=sent)[1].called and active_errors(query)[0].reminder_count == count


class TestTheRun:

    def test_its_log_and_the_statistics_of_the_query(self, app):
        query = make_query(email_recipients='ops@x.it', reminder_enabled=True, reminder_interval_minutes=15)
        check(query, ONE, TWO)
        ErrorRecord.query.update({'email_sent_at': get_utc_now() - timedelta(hours=1)})
        check(query, ONE)   # one resolved, and a reminder for the other
        assert (query.total_errors_found, query.total_emails_sent) == (2, 2) and query.last_check_at is not None
        assert [(log.status, log.rows_returned, log.new_errors, log.resolved_errors, log.reminders_sent,
                 log.emails_sent) for log in QueryLog.query] == [('success', 2, 2, 0, 0, 1), ('success', 1, 0, 1, 1, 1)]
        assert all(0 <= log.execution_time_ms < 10000 for log in QueryLog.query)

    def test_a_problem_of_the_notifications_is_not_a_failure_of_the_source(self, app):
        query = make_query(email_recipients='ops@x.it')
        with edges.source(return_value=read(['ID'], [ONE])), edges.emails(side_effect=RuntimeError('no template')):
            result = monitor_service.check_query(query)
        assert counts(result) == ('success', 1, 0) and query.consecutive_failures == 0
        assert QueryLog.query.one().error_message == 'Notifications not completed: no template'
        assert active_errors(query)[0].notify_pending

    def test_a_stop_before_the_delivery_loses_no_notification(self, app):
        """The new errors are saved as still to be notified: the next start sends them."""
        query = make_query(email_recipients='ops@x.it')
        with patch.object(monitor_service, '_notify', side_effect=SystemExit), pytest.raises(SystemExit):
            check(query, ONE)
        assert scheduler.queries_with_due_retries() == [query.id]
        scheduler.release_locks(app)   # as the start does
        with edges.emails(return_value=SentEmail(True)) as emails:
            monitor_service.deliver_pending(query)
        assert emails.call_args.kwargs['errors'] == [ONE]

    def test_one_at_a_time_for_each_query(self, app):
        """A lock older than the longest possible check is taken over."""
        query = make_query(locked_at=get_utc_now() - monitor_service.longest_check() + timedelta(minutes=1))
        result, _ = check(query, ONE)
        assert counts(result) == ('skipped', 0, 0) and 'already running' in result['error_message']
        query.locked_at -= timedelta(minutes=2)
        assert check(query, ONE)[0]['status'] == 'success' and query.locked_at is None
        # The connection and query timeouts, and ten minutes for the notifications
        assert monitor_service.longest_check() == timedelta(seconds=15 + 300 + 600)


def test_a_disabled_connection_stops_its_queries(app, client, scheduler_pool):
    """They are skipped and do not count as failing, even those that were failing."""
    connection = make_connection('AS400 prod')
    connection.is_active = False
    query = make_query(db_connection_id=connection.id, consecutive_failures=3)
    result, _ = check(query, ONE)
    assert counts(result) == ('skipped', 0, 0)
    assert result['error_message'] == 'The database connection "AS400 prod" is disabled'
    assert scheduler.dispatch_due_queries(app) == [] and not query.is_failing()
    assert client.get('/api/health').get_json()['checks']['queries_failing'] == 0
    assert 'Connection disabled' in client.get('/queries').get_data(as_text=True)


class TestAQueryThatChangesDuringItsCheck:
    """Its rows are those of the query as it was: they are not saved, and the next check reads the source again."""

    @staticmethod
    def check_while(query, change):
        """Runs a check, and during it saves this change from elsewhere, as a form does."""
        def source(_):
            MonitoredQuery.query.filter_by(id=query.id).update(change, synchronize_session=False)
            db.session.commit()
            return read(['ID', 'CODE'], [TWO])
        with edges.source(side_effect=source), edges.emails(return_value=SentEmail(True)) as emails:
            return monitor_service.check_query(query), emails

    @pytest.mark.parametrize('field, value', [
        ('sql_query', 'SELECT new'), ('key_fields', 'CODE'), ('source_type', 'http'), ('source_config', '{}'),
        ('db_connection_id', 7), ('locked_at', get_utc_now())])   # another check took its lock over
    def test_what_says_which_errors_it_finds(self, app, field, value):
        query = make_query(email_recipients='ops@x.it')
        check(query, ONE)
        result, emails = self.check_while(query, {field: value})
        assert counts(result) == ('skipped', 0, 0) and not emails.called
        assert 'changed or deleted during its check' in result['error_message']
        db.session.rollback()   # what a check has not saved is lost at its end
        assert [error.get_error_data() for error in active_errors(query)] == [ONE]
        assert (query.locked_at is None) is (field != 'locked_at')

    def test_the_rest_of_the_form_does_not_count(self, app):
        query = make_query(email_recipients='ops@x.it')
        result, emails = self.check_while(query, {'name': 'New', 'email_recipients': 'new@x.it', 'is_active': False})
        assert counts(result) == ('success', 1, 0) and emails.call_args.kwargs['recipients'] == ['new@x.it']

    @pytest.mark.parametrize('failure', [None, RuntimeError('no such table')])
    def test_deleted(self, app, failure):
        """Nothing of it is saved: an error without its query would go to the next query, which gets the same id."""
        query = make_query()

        def source(_):
            MonitoredQuery.query.delete()
            db.session.commit()
            if failure:
                raise failure
            return read(['ID'], [ONE])
        with edges.source(side_effect=source):
            result = monitor_service.check_query(query)
        assert (result['status'], result['query_name']) == ('skipped', 'Orders')
        assert ErrorRecord.query.count() == QueryLog.query.count() == 0


class TestAFullDisk:
    """A check that cannot save what it found does not end as if all were well."""

    def test_the_errors_not_saved_are_a_failure_of_the_query(self, app):
        query = make_query()
        with edges.full_disk('INSERT INTO error_records'):
            result, _ = check(query, ONE)
        assert counts(result) == ('error', 0, 0)
        assert result['error_message'] == '(sqlite3.OperationalError) database or disk is full'
        assert query.consecutive_failures == 1 and query.locked_at is None and active_errors(query) == []

    def test_when_nothing_can_be_saved_the_scheduler_gets_the_reason(self, app):
        """And the next check does not wait for the lock of this one to expire."""
        query = make_query()
        with edges.full_disk('INSERT'), pytest.raises(OperationalError, match='database or disk is full'):
            check(query, ONE)
        assert counts(check(query, ONE)[0]) == ('success', 1, 0)


def test_the_state_of_a_query(app):
    query, other = make_query(reminder_enabled=True, reminder_interval_minutes=60), make_query('Other')
    assert monitor_service.get_query_status(query)['last_execution'] is None
    check(query, ONE, TWO, {'ID': '003'})
    check(query, ONE, TWO)   # the third is resolved
    check(other, ONE, TWO)
    active_errors(query)[1].state = 'ignored'
    ErrorRecord.query.update({'email_sent': True, 'email_sent_at': get_utc_now() - timedelta(hours=2)})
    status = monitor_service.get_query_status(query)
    assert (status['active_errors'], status['pending_reminders']) == (1, 1)
    assert status['last_execution']['rows_returned'] == 2
    assert [error['error_data'] for error in monitor_service.get_active_errors(query.id)] == [ONE]
    assert len(monitor_service.get_active_errors()) == 3
    assert [error['error_data'] for error in monitor_service.get_active_errors(state='ignored')] == [TWO]
