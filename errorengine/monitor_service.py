"""
Checks a query: reads its source, compares the rows with the active errors and notifies the new ones. Also sends the
reminders, the notifications to try again and the alerts about ErrorEngine itself.
"""
import logging
import time
from collections import defaultdict
from datetime import timedelta
from types import SimpleNamespace

from flask import current_app
from sqlalchemy.exc import SQLAlchemyError

from errorengine.models import db, MonitoredQuery, ErrorRecord, NotificationChannel, QueryLog
from errorengine.notifications.email_service import email_service
from errorengine.notifications.notification_pause import paused_until
from errorengine.notifications.notification_service import notification_service
from errorengine.notifications.routing_service import route
from errorengine.sources.data_sources import execute_query_source
from errorengine.sources.db_drivers.base import BINARY
from errorengine.utils import comma_list, counted, field_value, first_line, format_local, get_utc_now, redact_secrets

logger = logging.getLogger(__name__)

# Minutes to wait before trying a notification again: after the first failed attempt, after the second and so on. The
# last value counts for all the others
RETRY_WAITS = (1, 5, 15, 60)
# The longest wait, in minutes, before a source that keeps failing is read again (see _failure_retry_at)
FAILURE_MAX_WAIT = 60
ALREADY_RUNNING = 'Query already running in another process'
# What a check uses of its query, and its lock: if one of these changes during the check, the rows are those of another
# query
READ_FIELDS = ('locked_at', 'source_type', 'db_connection_id', 'sql_query', 'source_config', 'key_fields')
# What an alert is about when it is not about one query
SERVICE = SimpleNamespace(id=None, name='ErrorEngine', description='ErrorEngine itself')


def listed(items, limit: int = 10) -> str:
    """The items, each once: the first ones, and how many more there are."""
    items = list(dict.fromkeys(items))
    more = f' and {len(items) - limit} more' if len(items) > limit else ''
    return ', '.join(items[:limit]) + more


class RoundOutcome:
    """
    What a round of notifications delivered, and why the rest did not go out, by position of the error in the round. The
    destinations are addresses and ids of channels, as in ErrorRecord.
    """

    def __init__(self, channels=()):
        self.channel_names = {channel.id: channel.name for channel in channels}
        self.delivered = defaultdict(list)
        self.refused = defaultdict(list)    # the channels that refused the error for good
        self.failures = defaultdict(dict)   # the reasons, by destination
        # The failures that count as an attempt: an address refused, an email that the server would not take, a channel
        # that got the message and did not answer. A service that is down, or that asks to try later, does not count
        self.denied = defaultdict(list)
        self.pending, self.lost = {}, {}    # still to deliver, and given up (see _settle)
        self.emails_sent = self.channels_sent = 0

    def names(self, by_position: dict) -> list:
        """The destinations of these errors, each once: the addresses, and the names of the channels."""
        every = dict.fromkeys(destination for of_one in by_position.values() for destination in of_one)
        return [self.channel_names.get(destination, destination) for destination in every]

    def why(self, positions=None, destinations=None) -> str:
        """The reasons of these errors and destinations (all of them if not given): each once, after those it is for."""
        by_reason = defaultdict(list)
        for i in self.failures if positions is None else positions:
            for destination, reason in self.failures[i].items():
                if destinations is None or destination in destinations:
                    by_reason[reason].append(self.channel_names.get(destination, destination))
        return '; '.join(f'{listed(of_it, 5)}: {reason}' for reason, of_it in by_reason.items())

    def note(self) -> str:
        """What did not go out, and why; empty when everything did."""
        parts = [f"{counted(len(missing), 'error')} {what} {listed(self.names(missing))}"
                 for missing, what in ((self.pending, 'still to be delivered to'), (self.lost, 'not delivered to'))
                 if missing]
        why = self.why()
        return f"{'; '.join(parts) or 'not everything went out'} ({why})"[:500] if why else ''


class MonitorService:

    def __init__(self):
        # By query, the addresses and channels that do not get its notifications, once an alert has said so
        self._told_undelivered = defaultdict(set)
        # Who got the alerts that queries are not being checked: addresses, and ids of channels (tell_late)
        self._late_told = set(), set()

    def check_query(self, query: MonitoredQuery) -> dict:
        """
        Checks a query: reads its source, saves what changed and notifies. The days and hours of the query do not count
        here: Run now ignores them, and the scheduler has already looked at them (should_run_now).
        """
        start_time, query_id = time.time(), query.id
        result = {'query_id': query_id, 'query_name': query.name, 'status': 'success', 'rows_returned': 0,
                  'new_errors': 0, 'resolved_errors': 0, 'reminders_sent': 0, 'emails_sent': 0, 'error_message': None}
        skip = None
        if query.connection_disabled():
            skip = f'The database connection "{query.db_connection.name}" is disabled'
        elif not self._acquire_lock(query):
            skip = ALREADY_RUNNING
        if skip:
            # Not a failure of the source. Not in the run log either: skipped checks would only fill it
            result.update(status='skipped', error_message=skip)
            return result

        read = {field: getattr(query, field) for field in READ_FIELDS}
        logger.info(f"Running query: {query.name} (source: {query.source_type})")
        try:
            columns, rows = execute_query_source(query)
            result['rows_returned'] = len(rows)
            saved = self._save_errors(query, columns, rows, read, result)
            if saved is None:
                return self._drop(query_id, read, result)
            self._notify(query, *saved, columns, result)
            self._record_success(query, result, start_time)
        except Exception as e:
            # Before anything else: after a save that failed, the session cannot even read the name of the query
            db.session.rollback()
            if not self._unchanged(query_id, read):
                return self._drop(query_id, read, result)
            logger.error(f"Error while checking {result['query_name']}: {e}")
            try:
                self._record_failure(query, e, result, start_time)
            except SQLAlchemyError:
                # The internal database cannot be written, for example because the disk is full: the scheduler says that
                # the query is not checked
                self._release(query_id, read)
                raise
            return result

        logger.info(f"Query {query.name} done: {counted(result['rows_returned'], 'row')}, "
                    f"{counted(result['new_errors'], 'new error')}, {result['resolved_errors']} resolved, "
                    f"{counted(result['reminders_sent'], 'reminder')}")
        return result

    @staticmethod
    def _unchanged(query_id: int, read: dict) -> bool:
        """
        Whether the query is still the one that was read, and the lock is still ours. This is a write, so nobody else
        can change or delete the query from here to the end of the transaction.
        """
        same = [getattr(MonitoredQuery, field) == value for field, value in read.items()]
        return MonitoredQuery.query.filter(MonitoredQuery.id == query_id, *same).update(
            {MonitoredQuery.locked_at: read['locked_at']}, synchronize_session=False) > 0

    @staticmethod
    def _release(query_id: int, read: dict):
        """Releases the lock of a check that saves nothing."""
        db.session.rollback()
        MonitoredQuery.query.filter_by(id=query_id, locked_at=read['locked_at']).update(
            {MonitoredQuery.locked_at: None}, synchronize_session=False)
        db.session.commit()

    def _drop(self, query_id: int, read: dict, result: dict) -> dict:
        """Ends a check whose query was changed or deleted in the meantime: what was read is not saved."""
        self._release(query_id, read)
        result.update(status='skipped', rows_returned=0,
                      error_message='The query was changed or deleted during its check: what was read is not saved, '
                                    'and the next check uses the query as it is now')
        logger.info(f"Query {result['query_name']}: {result['error_message']}")
        return result

    def _save_errors(self, query: MonitoredQuery, columns: list, rows: list, read: dict, result: dict):
        """
        Compares the rows with the active errors, by identity, and saves the result before any delivery, so that a
        delivery problem does not lose it. Returns (new errors, errors seen again), in the order of the rows, or None
        when the query is no longer the one that was read (read: see READ_FIELDS).
        """
        key_fields = query.get_key_fields_list()
        self._check_key_fields(key_fields, columns, rows)
        found = {ErrorRecord.calculate_hash(row, key_fields): row for row in rows}
        active = {e.error_hash: e for e in ErrorRecord.query.filter_by(query_id=query.id, resolved_at=None)}
        new_records, seen_again = [], []
        for error_hash, row in found.items():
            error = active.get(error_hash)
            if error is None:
                error = ErrorRecord(query_id=query.id, error_hash=error_hash, email_sent=False, notify_pending=True)
                db.session.add(error)
                new_records.append(error)
            else:
                # The saved data follows the source: the fields outside the key may have changed
                error.last_seen_at = get_utc_now()
                error.occurrence_count += 1
                error.missing_checks = 0
                seen_again.append(error)
            error.set_error_data(row)

        # An error that is no longer returned is resolved after resolve_after_checks checks in a row without it
        resolved = 0
        for error_hash, error in active.items():
            if error_hash in found:
                continue
            error.missing_checks += 1
            if error.missing_checks >= (query.resolve_after_checks or 1):
                error.resolved_at = get_utc_now()
                error.notify_pending = False
                resolved += 1
        db.session.flush()
        if not self._unchanged(query.id, read):
            return None
        db.session.commit()
        result.update(new_errors=len(new_records), resolved_errors=resolved)
        if len(found) < len(rows):
            result['error_message'] = (f"{len(rows)} rows are {counted(len(found), 'error')}: those with the same "
                                       f"{', '.join(key_fields)} count as one")
        return new_records, seen_again

    def _notify(self, query: MonitoredQuery, new_records: list, seen_again: list, columns: list, result: dict):
        """
        Sends the new errors and those still to be delivered to someone, when their wait is over, then the reminders. A
        problem here does not count as a failed read of the source.
        """
        try:
            now = get_utc_now()
            pending = new_records + [
                error for error in seen_again if error.notify_pending and error.state != 'ignored'
                and (error.notify_retry_at is None or error.notify_retry_at <= now)]
            with email_service.batch():
                if pending:
                    outcome = self._notify_pending(query, pending, columns)
                    result['emails_sent'] += outcome.emails_sent
                    result['error_message'] = '. '.join(filter(None, (result['error_message'], outcome.note()))) or None
                if query.reminder_enabled and not paused_until():
                    outcome = self._send_reminders(query, {e.id for e in pending}, columns)
                    result['reminders_sent'] = outcome.emails_sent + outcome.channels_sent
                    result['emails_sent'] += outcome.emails_sent
        except Exception as e:
            db.session.rollback()
            logger.exception(f"Error sending the notifications for {query.name}: {e}")
            result['error_message'] = f"Notifications not completed: {redact_secrets(str(e))}"

    def _record_success(self, query: MonitoredQuery, result: dict, start_time: float):
        """
        The source was read: updates the statistics of the query, releases its lock and, if the query was failing, sends
        the alert that it works again.
        """
        failures, failing_since = query.consecutive_failures, query.failing_since
        query.consecutive_failures = 0
        query.failing_since = query.failure_retry_at = query.last_failure_message = None
        # The last alert said that the query was failing. Nothing is sent during a pause, so this alert can wait for the
        # first check that works after it
        recovered = query.failure_alerted_at is not None and not paused_until()
        if recovered:
            query.failure_alerted_at = None
        query.last_check_at = get_utc_now()
        query.locked_at = None
        query.total_errors_found += result['new_errors']
        query.total_emails_sent += result['emails_sent']
        if result['new_errors'] > 0:
            query.last_error_at = get_utc_now()
        self._log_execution(result, start_time)
        db.session.commit()

        if recovered:
            self._send_monitor_alert(query, 'recovered', failures, failing_since)

    def _record_failure(self, query: MonitoredQuery, error: Exception, result: dict, start_time: float):
        """The check failed: releases the lock, counts the failure and sends the alert when there are enough of them."""
        # Of an error in the internal database, only the first line: the others contain the statement
        said = first_line(error) if isinstance(error, SQLAlchemyError) else redact_secrets(str(error))
        result.update(status='error', error_message=said)
        query.locked_at = None
        alert_due = self._mark_failure(query, result['error_message'])
        self._log_execution(result, start_time)
        db.session.commit()

        # If the alert does not go out, the next failure tries again
        if alert_due and self._send_monitor_alert(query, 'failed', query.consecutive_failures, query.failing_since):
            query.failure_alerted_at = get_utc_now()
            db.session.commit()

    @staticmethod
    def _check_key_fields(key_fields: list, columns: list, rows: list):
        """
        Key fields that are missing from the results, or hold binary data, or are not set at all, would give every row
        the same identity and merge all the errors into one. It is a configuration error, reported as a failed run.
        """
        if not key_fields:
            raise ValueError("No key fields: choose the columns that tell one error from another")
        if not rows:
            return
        available = {name.upper() for name in columns}
        missing = [field for field in key_fields if field.upper() not in available]
        if missing:
            raise ValueError(f"Key fields not in the results: {', '.join(missing)} "
                             f"(columns: {', '.join(columns)})")
        binary = [field for field in key_fields if any(field_value(row, field) == BINARY for row in rows)]
        if binary:
            raise ValueError(f"Key fields with binary data, which cannot tell one error from another: "
                             f"{', '.join(binary)}. Choose other columns, or turn them into text in the query")

    # --- Notifications: retried until delivered, or given up ---

    def _notify_pending(self, query: MonitoredQuery, records: list, columns: list) -> RoundOutcome:
        """
        Sends the notifications not yet delivered (of new errors, or that failed earlier), only to the recipients and
        channels still missing.
        """
        until = paused_until()
        if until:
            # Paused for planned work: the notifications are held, without using up an attempt, and go out when the
            # pause ends
            for record in records:
                record.notify_pending, record.held_until, record.notify_retry_at = True, until, until
            db.session.commit()
            logger.info(f"Query {query.name}: {counted(len(records), 'notification')} held, notifications paused "
                        f"until {format_local(until)}")
            return RoundOutcome()
        errors = [record.get_error_data() for record in records]
        intended = self._destinations(query, errors)
        outcome = self._send(query, records, errors, columns,
                             [record.missing(intended[i]) for i, record in enumerate(records)])
        self._settle(query, records, outcome, intended)
        db.session.commit()
        self._log_round(query, 'notifications', records, outcome)
        self._tell_undelivered(query, outcome)
        return outcome

    def _send_reminders(self, query: MonitoredQuery, just_notified: set, columns: list) -> RoundOutcome:
        """Sends the reminders that are due, grouped like the notifications, except for the errors just notified."""
        records = [record for record in self._notified_errors(query)
                   if record.id not in just_notified and record.needs_reminder(query)]
        if not records:
            return RoundOutcome()
        errors = [record.get_error_data() for record in records]
        intended = self._destinations(query, errors)
        outcome = self._send(query, records, errors, columns, intended, reminder=True)
        order = self._listed_last(query)
        for i, record in enumerate(records):
            if outcome.delivered[i]:
                # Saved also for those who had not received the error, because the rules have changed since
                record.add_notified(outcome.delivered[i], order)
                record.last_reminder_at = get_utc_now()
                record.reminder_count += 1
        db.session.commit()
        self._log_round(query, 'reminders', records, outcome)
        return outcome

    @staticmethod
    def _destinations(query: MonitoredQuery, errors: list) -> list:
        """For each error, the addresses and the channels it goes to. When email is off, only the channels."""
        email_on = email_service.is_enabled()
        return [(found.recipients if email_on else []) + found.channels for found in route(query, errors)]

    def _send(self, query: MonitoredQuery, records: list, errors: list, columns: list, missing: list,
              reminder: bool = False) -> RoundOutcome:
        """
        Sends the errors to the destinations still missing (missing: a list for each error). First the emails, then the
        channels, each with the errors it has not received. When the email service does not answer, the other emails are
        not tried.
        """
        outcome = RoundOutcome(query.notification_channels)
        email_down = False
        for recipients, positions in self._plan_emails(query, missing):
            if email_down:
                for i in positions:
                    outcome.failures[i].update(dict.fromkeys(recipients, 'email service unreachable'))
                continue
            sent = email_service.send_error_notification(
                query=query, errors=[errors[i] for i in positions], columns=columns, recipients=recipients,
                email_type='reminder' if reminder else 'new_errors')
            reached = [address for address in recipients if address not in sent.refused] if sent.success else []
            # 4xx: the server asks to try later, as some do with a sender they do not know yet (greylisting)
            denied = [address for address, reason in sent.refused.items() if not reason.startswith('4')]
            if not (sent.success or sent.refused or sent.unavailable or sent.try_later):
                denied = recipients
            for i in positions:
                outcome.delivered[i] += reached
                outcome.denied[i] += denied
                outcome.failures[i].update(sent.refused if sent.success or sent.refused
                                           else dict.fromkeys(recipients, sent.message))
            outcome.emails_sent += sent.success
            email_down = sent.unavailable
            if reached and len(positions) == 1:
                # One email for each error: saved one by one, so that a stop halfway does not send them again
                records[positions[0]].add_notified(reached)
                db.session.commit()

        for channel in query.notification_channels:
            positions = [i for i, destinations in enumerate(missing) if channel.id in destinations]
            if not positions:
                continue
            sent = notification_service.send_to_channel(channel, query, [errors[i] for i in positions], reminder,
                                                        [records[i].id for i in positions])
            outcome.channels_sent += sent.success
            for i in positions:
                if sent.success:
                    outcome.delivered[i].append(channel.id)
                    continue
                outcome.failures[i][channel.id] = sent.message
                if sent.permanent:
                    outcome.refused[i].append(channel.id)
                elif sent.no_answer:
                    outcome.denied[i].append(channel.id)
        return outcome

    @staticmethod
    def _plan_emails(query: MonitoredQuery, missing: list) -> list:
        """
        The emails to send, as [(recipients, positions of the errors)]. With routing off, one email to all the
        recipients. With routing on, one to each recipient, with all of their errors or with one error each, as the
        query says.
        """
        groups = defaultdict(list)
        for i, destinations in enumerate(missing):
            addresses = [d for d in destinations if isinstance(d, str)]
            for recipients in [(address,) for address in addresses] if query.routing_enabled else [tuple(addresses)]:
                groups[recipients].append(i)
        emails = [(list(recipients), positions) for recipients, positions in groups.items() if recipients]
        if query.routing_enabled and query.routing_aggregation != 'per_recipient':
            return [(recipients, [i]) for recipients, positions in emails for i in positions]
        return emails

    def _settle(self, query: MonitoredQuery, records: list, outcome: RoundOutcome, intended: list):
        """
        Saves on each error what the round delivered. What is still missing is tried again after the RETRY_WAITS. After
        NOTIFY_ATTEMPTS a destination that refused is given up, while one that does not answer keeps one attempt an
        hour.
        """
        now, most = get_utc_now(), current_app.config['NOTIFY_ATTEMPTS']
        order = self._listed_last(query)
        for i, record in enumerate(records):
            if outcome.delivered[i]:
                record.add_notified(outcome.delivered[i], order)
                if not record.email_sent:
                    # Delivered for the first time: the reminders are counted from here
                    record.email_sent, record.email_sent_at = True, now

            # A channel that refused for good (e.g. 404, 410) is not tried again
            refused = outcome.refused[i]
            missing = [d for d in record.missing(intended[i]) if d not in refused]
            given_up = []
            if missing:
                record.notify_attempts += 1
                if record.notify_attempts >= most:
                    # With a single attempt there are no retries: every destination it did not reach is given up
                    given_up = [d for d in missing if d in outcome.denied[i] or most == 1]
                    missing = [d for d in missing if d not in given_up]
            if given_up:
                record.add_undeliverable(given_up, f"Not delivered after {counted(record.notify_attempts, 'attempt')}: "
                                                   f"{outcome.why([i], given_up)}")
            if refused:
                record.add_undeliverable(refused, f'Not delivered: {outcome.why([i], refused)}')
            if given_up or refused:
                outcome.lost[i] = given_up + refused

            record.notify_pending = bool(missing)
            record.held_until = record.notify_retry_at = record.last_notify_error = None
            if missing:
                # The scheduler sends it again when the wait is over, without waiting for the next check of the query
                wait = RETRY_WAITS[min(record.notify_attempts, len(RETRY_WAITS)) - 1]
                record.notify_retry_at = now + timedelta(minutes=wait)
                record.last_notify_error = outcome.why([i], missing)[:2000]
                outcome.pending[i] = missing

    @staticmethod
    def _listed_last(query: MonitoredQuery):
        """
        The key that sorts the recipients of an error. Those who appear in every rule (e.g. the IT team) go last, so the
        first addresses are the ones specific to that error.
        """
        lists = [rule.get_recipients_list() for rule in query.routing_rules if rule.is_active]
        lists.append(query.get_default_routing_recipients())
        lists = [{address.lower() for address in recipients} for recipients in lists if recipients]
        everywhere = set.intersection(*lists) if query.routing_enabled and len(lists) > 1 else set()
        return lambda address: address.lower() in everywhere

    @staticmethod
    def _log_round(query: MonitoredQuery, what: str, records: list, outcome: RoundOutcome):
        """Logs a round in one line, however many errors it has: who received them, who did not, and why."""
        reached, note = listed(outcome.names(outcome.delivered)), outcome.note()
        level = logging.ERROR if outcome.lost else logging.WARNING if note else logging.INFO
        logger.log(level, f"Query {query.name}: {what} of {counted(len(records), 'error')}"
                          + (f", delivered to {reached}" if reached else '') + (f", {note}" if note else '')
                          + ('' if reached or note else ', nobody to tell: only the pages show them'))

    # --- The lock of a query, and its deliveries to try again ---

    @staticmethod
    def longest_check() -> timedelta:
        """
        How long the lock of a check lasts: more than a check can take (connection and query timeouts, notifications).
        """
        cfg = current_app.config
        return timedelta(seconds=cfg['DB_CONNECT_TIMEOUT_SECONDS'] + cfg['DB_QUERY_TIMEOUT_SECONDS'] + 600)

    def _acquire_lock(self, query: MonitoredQuery) -> bool:
        """
        One check or delivery at a time for each query, even across processes (the conditional UPDATE is atomic). A lock
        older than the longest possible check is taken over.
        """
        now = get_utc_now()
        free = db.or_(MonitoredQuery.locked_at.is_(None), MonitoredQuery.locked_at < now - self.longest_check())
        updated = MonitoredQuery.query.filter(MonitoredQuery.id == query.id, free).update(
            {MonitoredQuery.locked_at: now}, synchronize_session=False)
        db.session.commit()
        return updated > 0

    def deliver_pending(self, query: MonitoredQuery):
        """
        Sends again the notifications whose wait is over, without reading the source. The scheduler calls it every
        minute, so that a failed notification of a daily query does not wait for the next day.
        """
        if not self._acquire_lock(query):
            return
        try:
            records = (ErrorRecord.query.filter(ErrorRecord.query_id == query.id, ErrorRecord.delivery_due())
                       .order_by(ErrorRecord.id).all())
            if records:
                # The columns of the saved rows, in the order of the query
                columns = list(dict.fromkeys(key for record in records for key in record.get_error_data()))
                with email_service.batch():
                    query.total_emails_sent += self._notify_pending(query, records, columns).emails_sent
        except Exception as e:
            db.session.rollback()
            logger.exception(f"Pending notifications of {query.name} not sent: {e}")
        finally:
            query.locked_at = None
            db.session.commit()

    # --- Queries that cannot read their source ---

    @staticmethod
    def _failure_retry_at(query: MonitoredQuery):
        """
        When to read a failing source again: after 1, 1, 2, 4, 8... minutes, but never later than the interval of the
        query or FAILURE_MAX_WAIT.
        """
        wait = min(2 ** max(query.consecutive_failures - 2, 0), query.check_interval_minutes, FAILURE_MAX_WAIT)
        # From the start of the minute, because the scheduler works in whole minutes
        return get_utc_now().replace(second=0, microsecond=0) + timedelta(minutes=wait)

    def _mark_failure(self, query: MonitoredQuery, message: str) -> bool:
        """Counts a failed run and sets the wait before the next one. True when the alert is due."""
        query.consecutive_failures += 1
        if not query.failing_since:
            query.failing_since = get_utc_now()
        query.last_failure_message = message[:2000]
        query.failure_retry_at = self._failure_retry_at(query)
        if query.failure_alerted_at:
            return False  # already alerted for this streak of failures
        # 0 = no alerts. With 3, the alert comes about 2 minutes after the first failure, whatever the interval
        threshold = current_app.config['MONITOR_FAILURE_THRESHOLD']
        return threshold > 0 and query.consecutive_failures >= threshold

    @staticmethod
    def _monitor_alert_recipients(query: MonitoredQuery) -> list:
        """ERRORENGINE_ADMIN_EMAILS if set, otherwise the recipients of the query."""
        admins = comma_list(current_app.config['ADMIN_EMAILS'])
        if admins:
            return admins
        recipients = query.get_recipients_list()
        if query.routing_enabled:
            recipients += query.get_default_routing_recipients()
        return list(dict.fromkeys(recipients))

    def _send_monitor_alert(self, query: MonitoredQuery, event: str, failures: int, failing_since) -> bool:
        """
        Sends the alert that the query cannot read its source ('failed') or that it works again ('recovered'). True if
        it reached someone.
        """
        if paused_until():
            # Not marked as sent: if the source still fails after the pause, the alert goes out then
            logger.info(f"Query {query.name}: '{event}' alert not sent, notifications paused")
            return False
        if event == 'failed':
            subject = f"[ErrorEngine] Query failing: {query.name}"
            title = f"The query \"{query.name}\" cannot read its data"
            lines = [f"Failed runs in a row: {failures}, the first on {format_local(failing_since)}.",
                     f"Last error: {query.last_failure_message}",
                     "While the problem lasts, ErrorEngine cannot detect new errors for this query."]
        else:
            subject = f"[ErrorEngine] Query recovered: {query.name}"
            title = f"The query \"{query.name}\" works again"
            # After a pause there can be no failed runs to count: the query recovered during it
            lines = ["The check works again" + (f" after {counted(failures, 'failed run')} (failing since "
                                                f"{format_local(failing_since)})." if failures else ".")]
        delivered = self._alert(query, event, subject, title, lines, self._monitor_alert_recipients(query),
                                query.notification_channels)
        log = logger.warning if event == 'failed' else logger.info
        log(f"Query {query.name}: '{event}' alert {'sent' if delivered else 'NOT sent'}")
        return delivered

    @staticmethod
    def _alert(query, event: str, subject: str, title: str, lines: list, recipients: list, channels: list) -> bool:
        """
        Sends a message about ErrorEngine itself to these addresses and channels; True if it reached someone. query: the
        one it is about, or SERVICE.
        """
        kind = f'monitor_{event}'   # in the email log and in what a webhook receives
        by_email = bool(recipients) and email_service.is_enabled() and email_service.send_system_notification(
            recipients, subject, title, lines, query, kind)
        return notification_service.send_system_message(query, kind, title, lines, channels) or by_email

    def _tell_undelivered(self, query: MonitoredQuery, outcome: RoundOutcome):
        """
        Sends an alert about the destinations that did not get a notification and are not tried again, once for each of
        them. The pages mark the error as Not delivered, but there may be nobody looking at them.
        """
        lost = {destination for of_one in outcome.lost.values() for destination in of_one}
        told = self._told_undelivered[query.id]
        told -= {destination for of_one in outcome.delivered.values() for destination in of_one}
        if not lost - told:
            return
        lines = [f"ErrorEngine does not try again for: {', '.join(sorted(outcome.names(outcome.lost)))}.",
                 f"Why: {outcome.why(destinations=lost)}"[:1000],
                 "Correct the address or the channel, and the next errors will arrive. The ones that did not are "
                 "among the active errors, marked Not delivered."]
        if self._alert(query, 'undelivered', f"[ErrorEngine] Not delivered: {query.name}",
                       f"Notifications of \"{query.name}\" that did not arrive", lines,
                       [address for address in self._monitor_alert_recipients(query) if address not in lost],
                       [channel for channel in query.notification_channels if channel.id not in lost]):
            told |= lost

    def tell_late(self, query_ids: set, reasons: dict) -> bool:
        """
        Sends the alert that these queries are due and are not being checked. With no queries, sends to those who got
        the earlier alerts that every query is checked again. reasons: why, by query, where known. False when it still
        has to be sent.
        """
        if paused_until():
            return False
        if query_ids:
            queries = MonitoredQuery.query.filter(MonitoredQuery.id.in_(query_ids)).order_by(MonitoredQuery.name).all()
            event, title = 'late', f"ErrorEngine is not checking {counted(len(queries), 'query', 'queries')}"
            lines = [f'Due but not checked: {listed((query.name for query in queries), 20)}.',
                     *[f'Why: {reason}' for reason in dict.fromkeys(reasons.values())][:3],
                     'New errors are not found until the checks start again. The log of the server says more: '
                     'logs/errorengine.log.']
            recipients = list(dict.fromkeys(r for query in queries for r in self._monitor_alert_recipients(query)))
            channels = list({c.id: c for query in queries for c in query.notification_channels}.values())
        else:
            event, title = 'recovered', 'ErrorEngine checks every query again'
            lines = ['The queries that were late have been checked.']
            recipients, channel_ids = sorted(self._late_told[0]), self._late_told[1]
            channels = NotificationChannel.query.filter(NotificationChannel.id.in_(channel_ids)).all()
        if channels or recipients and email_service.is_enabled():
            if not self._alert(SERVICE, event, f'[ErrorEngine] {title}', title, lines, recipients, channels):
                return False
        if query_ids:
            self._late_told[0].update(recipients)
            self._late_told[1].update(channel.id for channel in channels)
        else:
            self._late_told = set(), set()
        return True

    @staticmethod
    def _log_execution(result: dict, start_time: float):
        """Adds the run to the log, which is saved together with the changes to its query."""
        db.session.add(QueryLog(
            query_id=result['query_id'],
            status=result['status'],
            rows_returned=result['rows_returned'],
            new_errors=result['new_errors'],
            resolved_errors=result['resolved_errors'],
            reminders_sent=result['reminders_sent'],
            emails_sent=result['emails_sent'],
            execution_time_ms=int((time.time() - start_time) * 1000),
            error_message=result['error_message']
        ))

    @staticmethod
    def _notified_errors(query: MonitoredQuery):
        """The active errors already notified: only these can need a reminder."""
        return ErrorRecord.query.filter_by(query_id=query.id, resolved_at=None, email_sent=True)

    def get_query_status(self, query: MonitoredQuery) -> dict:
        """The current state of a query."""
        # Without the ignored ones, as in the pages
        active_errors = ErrorRecord.query.filter(ErrorRecord.query_id == query.id, ErrorRecord.active()).count()
        pending_reminders = (sum(1 for error in self._notified_errors(query) if error.needs_reminder(query))
                             if query.reminder_enabled else 0)
        last_log = QueryLog.query.filter_by(query_id=query.id).order_by(QueryLog.executed_at.desc()).first()

        return {
            'query_id': query.id,
            'name': query.name,
            'source_type': query.source_type,
            'is_active': query.is_active,
            'is_in_schedule': query.is_in_schedule(),
            'last_check_at': query.last_check_at,
            'last_error_at': query.last_error_at,
            'active_errors': active_errors,
            'pending_reminders': pending_reminders,
            'total_errors_found': query.total_errors_found,
            'total_emails_sent': query.total_emails_sent,
            'routing_enabled': query.routing_enabled,
            'routing_rules_count': len(query.routing_rules),
            'last_execution': {
                'status': last_log.status,
                'rows_returned': last_log.rows_returned,
                'execution_time_ms': last_log.execution_time_ms,
                'executed_at': last_log.executed_at
            } if last_log else None
        }

    def get_active_errors(self, query_id: int = None, state: str = None) -> list:
        """
        The active errors, of one query if query_id is given. Without a state the ignored ones are left out, as in the
        pages; with a state, only the errors in it.
        """
        errors = ErrorRecord.query.filter_by(resolved_at=None)
        errors = errors.filter_by(state=state) if state else errors.filter(ErrorRecord.listed())
        if query_id:
            errors = errors.filter_by(query_id=query_id)

        return [{
            'id': e.id,
            'query_id': e.query_id,
            'query_name': e.monitored_query.name,
            'error_hash': e.error_hash[:12] + '...',
            'error_data': e.get_error_data(),
            'first_seen_at': e.first_seen_at,
            'last_seen_at': e.last_seen_at,
            'occurrence_count': e.occurrence_count,
            'email_sent': e.email_sent,
            'email_sent_at': e.email_sent_at,
            'reminder_count': e.reminder_count,
            'last_reminder_at': e.last_reminder_at,
            'state': e.state,
            'assigned_to': e.assigned_to
        } for e in errors.order_by(ErrorRecord.first_seen_at.desc())]

    def get_query_available_fields(self, query_id: int) -> list:
        """
        The fields for the routing conditions, from the last error found. Opening the form must not run the query, which
        can be slow and reads production data. Test query in the form suggests the fields too.
        """
        last = ErrorRecord.query.filter_by(query_id=query_id).order_by(ErrorRecord.id.desc()).first()
        return list(last.get_error_data()) if last else []


monitor_service = MonitorService()
