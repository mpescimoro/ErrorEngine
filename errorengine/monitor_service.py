"""
Main monitoring service.
Runs the queries periodically, with conditional routing and reminders.
"""
import logging
from datetime import timedelta
from flask import current_app
from sqlalchemy.exc import IntegrityError
from errorengine.utils import get_utc_now, format_local, redact_secrets
import time
from collections import defaultdict
from errorengine.models import db, MonitoredQuery, ErrorRecord, QueryLog
from errorengine.notifications.notification_pause import paused_until
from errorengine.sources.data_sources import execute_query_source
from errorengine.notifications.routing_service import apply_routing_rules, channels_for
from errorengine.notifications.email_service import email_service

logger = logging.getLogger(__name__)

# Minutes before trying a notification again, after the first failed attempt, the second...
# (the last one again beyond these)
RETRY_WAITS = (1, 5, 15, 60)
# Longest wait, in minutes, before reading again a source that keeps failing (see _failure_retry_at)
FAILURE_MAX_WAIT = 60


class RoundOutcome:
    """What a round of notifications delivered, and why the rest did not go out, by position of the error."""

    def __init__(self):
        self.delivered = defaultdict(list)           # recipients reached
        self.delivered_channels = defaultdict(list)  # channels reached
        self.refused_channels = defaultdict(list)    # channels that refused the error for good
        self.failures = defaultdict(list)            # reasons for the deliveries that failed
        # Errors with a failure that is not a service or channel that did not answer (an address refused, an
        # email the service would not take): only these use up their attempts
        self.refusals = set()
        self.pending, self.given_up = {}, {}         # recipients and channels still missing (see _settle)
        self.emails_sent = 0


class MonitorService:
    """
    Orchestrates error monitoring.
    Supports multiple sources, conditional routing and reminders.
    """
    
    def __init__(self, app=None):
        self.app = app
        
    def init_app(self, app):
        self.app = app
        app.extensions['monitor'] = self
    
    def check_query(self, query: MonitoredQuery, force: bool = False) -> dict:
        """The check of a query: read its source, save what changed, notify. force ignores the time window."""
        start_time = time.time()
        result = {'query_id': query.id, 'query_name': query.name, 'status': 'success', 'rows_returned': 0,
                  'new_errors': 0, 'resolved_errors': 0, 'reminders_sent': 0, 'emails_sent': 0, 'error_message': None}
        try:
            skip = self._skip_reason(query, force)
            if skip:
                # Not in the run log: skips would only fill it
                result.update(status='skipped', error_message=skip)
                return result
            logger.info(f"Running query: {query.name} (source: {query.source_type})")
            columns, rows = execute_query_source(query)
            result['rows_returned'] = len(rows)
            new_records, seen_again = self._save_errors(query, columns, rows, result)
            self._notify(query, new_records, seen_again, columns, result)
            self._record_success(query, result)
        except Exception as e:
            self._record_failure(query, e, result)

        self._log_execution(query, result, start_time)
        logger.info(f"Query {query.name} done: {result['rows_returned']} rows, {result['new_errors']} new errors, "
                    f"{result['resolved_errors']} resolved, {result['reminders_sent']} reminder")
        return result

    def _skip_reason(self, query: MonitoredQuery, force: bool):
        """Why the query is not checked now; None once its lock is taken."""
        if not force and not query.is_in_schedule():
            return 'Outside the configured time window'
        if query.connection_disabled():
            # Skipped, not a failure of the source
            return f'The database connection "{query.db_connection.name}" is disabled'
        try:
            locked = self._acquire_lock(query)
        except Exception as e:
            # ErrorEngine's own database, not the source: no failure of the source, and the lock may be another's
            db.session.rollback()
            reason = f'Not checked: the lock could not be taken ({redact_secrets(str(e))})'
            logger.error(f"{query.name}: {reason}")
            return reason
        return None if locked else 'Query already running in another process'

    def _save_errors(self, query: MonitoredQuery, columns: list, rows: list, result: dict) -> tuple:
        """
        The rows against the active errors, by identity, saved before any delivery, so that a delivery problem
        does not lose them: returns (new errors, errors seen again), in the order of the rows.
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
                # Its data follow the source: the fields outside the key may have changed
                error.last_seen_at = get_utc_now()
                error.occurrence_count += 1
                error.missing_checks = 0
                seen_again.append(error)
            error.set_error_data(row)
        result['new_errors'] = len(new_records)

        # Errors no longer returned: resolved after resolve_after_checks checks in a row without them
        needed = query.resolve_after_checks or 1
        for error_hash, error in active.items():
            if error_hash in found:
                continue
            error.missing_checks = (error.missing_checks or 0) + 1
            if error.missing_checks >= needed:
                error.resolved_at = get_utc_now()
                error.notify_pending = False
                result['resolved_errors'] += 1
        try:
            db.session.commit()
        except IntegrityError:
            # One active error per identity: another check of this query, running at the same time after taking
            # over the lock, saved the same errors first
            db.session.rollback()
            raise RuntimeError('Another check of this query saved the same errors at the same time: this one '
                               'stops, and the next one goes on from there') from None
        return new_records, seen_again

    def _notify(self, query: MonitoredQuery, new_records: list, seen_again: list, columns: list, result: dict):
        """
        The new errors and those still to be delivered to someone, once their wait is over, then the reminders. A
        problem here is not a failed read of the source.
        """
        try:
            now = get_utc_now()
            pending = new_records + [
                error for error in seen_again if error.notify_pending and error.state != 'ignored'
                and (error.notify_retry_at is None or error.notify_retry_at <= now)]
            with email_service.batch():
                if pending:
                    result['emails_sent'] += self._notify_pending(query, pending, columns)
                if query.reminder_enabled:
                    reminder_emails, reminder_channels = self._process_reminders(
                        query, columns, exclude_ids={e.id for e in pending})
                    result['reminders_sent'] = reminder_emails + reminder_channels
                    result['emails_sent'] += reminder_emails
        except Exception as e:
            logger.exception(f"Error sending the notifications for {query.name}: {e}")
            db.session.rollback()
            result['error_message'] = f"Notifications not completed: {redact_secrets(str(e))}"

    def _record_success(self, query: MonitoredQuery, result: dict):
        """The source was read: the statistics of the query, its lock released, the alert if it was failing."""
        alerted_at = query.failure_alerted_at
        recovery = self._mark_success(query)
        if recovery and paused_until():
            # Its last alert says it fails: told at the first check that works after the pause
            query.failure_alerted_at, recovery = alerted_at, None
        query.last_check_at = get_utc_now()
        query.locked_at = None
        query.total_errors_found += result['new_errors']
        query.total_emails_sent += result['emails_sent']
        if result['new_errors'] > 0:
            query.last_error_at = get_utc_now()
        db.session.commit()

        if recovery:
            try:
                self._send_monitor_alert(query, 'recovered', **recovery)
            except Exception as e:
                logger.error(f"Recovery alert not sent for {query.name}: {e}")
                db.session.rollback()

    def _record_failure(self, query: MonitoredQuery, error: Exception, result: dict):
        """The check failed: the lock released, the failure counted, the alert when there are enough of them."""
        result['status'] = 'error'
        result['error_message'] = redact_secrets(str(error))
        logger.error(f"Error while checking {query.name}: {error}")
        db.session.rollback()
        alert_due = False
        try:
            query.locked_at = None
            alert_due = self._mark_failure(query, result['error_message'])
            db.session.commit()
        except Exception:
            logger.exception(f"Cannot record the failure of {query.name}")
            db.session.rollback()

        # Tried again at the next failure if it does not go out
        if alert_due:
            try:
                if self._send_monitor_alert(query, 'failed', failures=query.consecutive_failures,
                                            failing_since=query.failing_since, message=query.last_failure_message):
                    query.failure_alerted_at = get_utc_now()
                    db.session.commit()
            except Exception as alert_error:
                logger.error(f"Failure alert not sent for {query.name}: {alert_error}")
                db.session.rollback()

    @staticmethod
    def _check_key_fields(key_fields: list, columns: list, rows: list):
        """
        Key fields missing from the results or with binary data, or none at all, would give every row the
        same identity and merge them into one error: a configuration error, reported as a failed run.
        """
        if not key_fields:
            raise ValueError("No key fields: name the columns that tell one error from another")
        if not rows:
            return
        available = {name.upper() for name in columns}
        for row in rows:
            available.update(name.upper() for name in row)
        missing = [field for field in key_fields if field.upper() not in available]
        if missing:
            raise ValueError(f"Key fields not in the results: {', '.join(missing)} "
                             f"(columns: {', '.join(columns)})")
        binary_columns = {name.upper() for row in rows for name in row.binary}
        binary = [field for field in key_fields if field.upper() in binary_columns]
        if binary:
            raise ValueError(f"Key fields with binary data, which cannot tell one error from another: "
                             f"{', '.join(binary)}. Choose other columns, or turn them into text in the query")

    @staticmethod
    def _recipients_sort_key(query: MonitoredQuery):
        """
        Order in which to list the recipients of an error: the configuration's
        order, with those who appear in every rule (e.g. the IT team) at the end,
        so the first addresses are the ones specific to that error.
        """
        if query.routing_enabled:
            rules = sorted((r for r in query.routing_rules if r.is_active), key=lambda r: r.priority)
            lists = [r.get_recipients_list() for r in rules]
            lists.append(query.get_default_routing_recipients())
        else:
            lists = [query.get_recipients_list()]
        lists = [[r.lower() for r in recipients] for recipients in lists if recipients]

        everywhere = set.intersection(*map(set, lists)) if len(lists) > 1 else set()
        first_seen = {}
        for recipients in lists:
            for recipient in recipients:
                first_seen.setdefault(recipient, len(first_seen))

        return lambda r: (r.lower() in everywhere, first_seen.get(r.lower(), len(first_seen)))
    
    # --- Pending notifications: retried until delivered, or given up ---

    def _notify_pending(self, query: MonitoredQuery, records: list, columns: list) -> int:
        """
        Sends the notifications not yet delivered (new errors, or deliveries that failed earlier) only to the
        recipients and channels still missing. Returns the number of emails sent.
        """
        until = paused_until()
        if until:
            # Paused for planned work: held without using up an attempt, they go out when the pause ends
            for record in records:
                record.notify_pending, record.held_until, record.notify_retry_at = True, until, until
            db.session.commit()
            logger.info(f"Query {query.name}: {len(records)} {'notification' if len(records) == 1 else 'notifications'}"
                        f" held, notifications paused until {format_local(until)}")
            return 0
        for record in records:
            record.held_until = None
        errors = [record.get_error_data() for record in records]
        position = {id(error): i for i, error in enumerate(errors)}
        routing_result = apply_routing_rules(query, errors)
        intended = self._intended_recipients(routing_result, position, len(errors))
        routed = channels_for(query, errors)
        missing = [record.missing_recipients(intended[i]) for i, record in enumerate(records)]
        missing_channels = [record.missing_channels(routed[i]) for i, record in enumerate(records)]
        channels = [c for c in query.notification_channels if c.is_active]
        names = {c.id: c.name for c in channels}
        attempts = [(record.notify_attempts or 0) + 1 for record in records]

        outcome = RoundOutcome()
        email_jobs = self._plan_email_jobs(query, routing_result, position, missing)
        self._send_emails(query, errors, columns, email_jobs, outcome)
        self._send_channels(query, records, errors, channels, missing_channels, outcome)
        self._settle(query, records, outcome, intended, routed, names)
        db.session.commit()
        self._log_attempt(query, records, attempts, outcome, names,
                          nobody=not any(intended) and not any(routed), email_off=not email_service.is_enabled())
        return outcome.emails_sent

    @staticmethod
    def _send_emails(query: MonitoredQuery, errors: list, columns: list, jobs: list, outcome: RoundOutcome):
        """The planned emails; when the email service does not answer, the others of the round are not tried."""
        email_down = False
        for recipients, idxs in jobs:
            if email_down:
                for i in idxs:
                    outcome.failures[i].append(f"{', '.join(recipients)}: email service unreachable")
                continue
            email_result = email_service.send_error_notification(
                query=query, errors=[errors[i] for i in idxs], columns=columns, recipients=recipients,
                email_type='new_errors', quiet=True)
            refused = email_result.get('refused') or {}
            for i in idxs:
                if email_result.get('success'):
                    outcome.delivered[i].extend(email_result.get('recipients', recipients))
                elif not refused:
                    outcome.failures[i].append(f"{', '.join(recipients)}: "
                                               f"{email_result.get('message', 'delivery failed')}")
                    if email_result.get('email_unavailable') is not True:
                        outcome.refusals.add(i)
                # Whether the others got it or not, the server's reason for each address it refused
                outcome.failures[i].extend(f"{address}: {reason}" for address, reason in refused.items())
                if refused:
                    outcome.refusals.add(i)
            if email_result.get('success'):
                outcome.emails_sent += 1
            else:
                email_down = email_result.get('email_unavailable') is True

    def _send_channels(self, query: MonitoredQuery, records: list, errors: list, channels: list,
                       missing_channels: list, outcome: RoundOutcome):
        """The channels still missing, each with the errors it has not received yet."""
        from errorengine.notifications.notification_service import notification_service
        for channel_ids, idxs in self._plan_channel_jobs(channels, missing_channels):
            try:
                channels_result = notification_service.send_to_all_channels(
                    query, [errors[i] for i in idxs], channel_ids=channel_ids,
                    error_ids=[records[i].id for i in idxs]
                )
            except Exception as e:
                logger.error(f"Notification channels error: {e}")
                for i in idxs:
                    outcome.failures[i].append(f"channels: {redact_secrets(str(e))}")
                    outcome.refusals.add(i)
                continue
            requested = channel_ids if channel_ids is not None else [c.id for c in channels]
            reached = self._channels_delivered(channels_result, requested)
            for i in idxs:
                outcome.delivered_channels[i].extend(cid for cid in reached if cid in missing_channels[i])
                for r in channels_result.get('results') or []:
                    if not r.get('success'):
                        outcome.failures[i].append(
                            f"{r.get('channel_name', 'channel')}: {r.get('message', 'delivery failed')}")
                        if r.get('permanent') and r.get('channel_id') is not None:
                            outcome.refused_channels[i].append(r['channel_id'])

    def _settle(self, query: MonitoredQuery, records: list, outcome: RoundOutcome, intended: list, routed: list,
                channel_names: dict):
        """
        Records on each error what the round delivered. What is still missing is tried again after the RETRY_WAITS,
        NOTIFY_ATTEMPTS times in all, then given up: not while the only failures are an email service or a channel
        that does not answer.
        """
        sort_key = self._recipients_sort_key(query)
        now = get_utc_now()
        max_attempts = current_app.config['NOTIFY_ATTEMPTS']
        for i, record in enumerate(records):
            if outcome.delivered.get(i):
                record.add_notified_to(sorted(dict.fromkeys(outcome.delivered[i]), key=sort_key), sort_key)
            if outcome.delivered_channels.get(i):
                record.add_notified_channels(outcome.delivered_channels[i])
            if (outcome.delivered.get(i) or outcome.delivered_channels.get(i)) and not record.email_sent:
                # Delivered at least once: reminder timing starts from here
                record.email_sent = True
                record.email_sent_at = now
            if outcome.refused_channels.get(i):
                # The channel answered with a definitive refusal (e.g. 404, 410): no retries
                record.add_undeliverable(channels=outcome.refused_channels[i])

            missing = record.missing_recipients(intended[i])
            missing_channels = record.missing_channels(routed[i])
            still_missing = missing + [channel_names[c] for c in missing_channels]
            reasons = '; '.join(outcome.failures.get(i) or [])

            if still_missing:
                record.notify_attempts = (record.notify_attempts or 0) + 1
                # A service that did not answer has not refused the notification: if nothing else went wrong it
                # waits, one attempt an hour, instead of being given up for good (with 1 attempt, no retries)
                waits_for_the_service = max_attempts > 1 and i not in outcome.refusals
                if record.notify_attempts >= max_attempts and not waits_for_the_service:
                    # Tried enough: given up, shown as not delivered
                    record.add_undeliverable(channels=missing_channels, recipients=missing)
                    record.notify_pending = False
                    record.notify_retry_at = None
                    record.last_notify_error = (f"Not delivered after {record.notify_attempts} attempts: "
                                                f"{reasons or ', '.join(still_missing)}")[:2000]
                    outcome.given_up[i] = still_missing
                else:
                    # The scheduler sends it again when the wait is over, not at the query's next check
                    wait = RETRY_WAITS[min(record.notify_attempts, len(RETRY_WAITS)) - 1]
                    record.notify_pending = True
                    record.notify_retry_at = now + timedelta(minutes=wait)
                    record.last_notify_error = (reasons or f"Not yet delivered to: {', '.join(still_missing)}")[:2000]
                    outcome.pending[i] = still_missing
            else:
                record.notify_pending = False
                record.notify_retry_at = None
                if outcome.refused_channels.get(i):
                    record.last_notify_error = f"Not delivered: {reasons}"[:2000]
                elif not record.undeliverable:
                    record.last_notify_error = None

    @staticmethod
    def _log_attempt(query: MonitoredQuery, records: list, attempts: list, outcome: RoundOutcome,
                     channel_names: dict, nobody: bool, email_off: bool):
        """
        One line for a delivery attempt, whatever the number of errors: what went out, what is
        still pending and when it is tried again, what was given up, and why.
        """
        def names(items, limit=10, sep=', '):
            items = list(dict.fromkeys(items))
            more = f" and {len(items) - limit} more" if len(items) > limit else ''
            return sep.join(str(item) for item in items[:limit]) + more

        reached = ([r for i in outcome.delivered for r in outcome.delivered[i]]
                   + [channel_names[c] for i in outcome.delivered_channels for c in outcome.delivered_channels[i]])
        refused = [channel_names.get(c, str(c))
                   for i in outcome.refused_channels for c in outcome.refused_channels[i]]
        reasons = [reason for i in sorted(outcome.failures) for reason in outcome.failures[i]]
        pending, given_up = outcome.pending, outcome.given_up
        low, high = min(attempts), max(attempts)
        parts = []
        if nobody:
            parts.append("no recipients" + (" (email is off)" if email_off else ""))
        if reached:
            parts.append(f"delivered to {names(reached)}")
        if pending:
            waits = [records[i].notify_retry_at - get_utc_now() for i in pending]
            minutes = max(1, round(min(waits).total_seconds() / 60))
            parts.append(f"{len(pending)} pending for {names(r for missing in pending.values() for r in missing)}, "
                         f"next attempt in {minutes} min")
        if given_up:
            parts.append(f"{len(given_up)} given up for {names(r for missing in given_up.values() for r in missing)} "
                         f"after {max(records[i].notify_attempts for i in given_up)} attempts")
        if refused:
            parts.append(f"refused for good by {names(refused)}")
        if reasons:
            # Reasons hold lists of recipients themselves: another separator
            parts.append(f"why: {names((reason[:200] for reason in reasons), limit=5, sep=' / ')}")

        level = logging.ERROR if given_up or refused else logging.WARNING if pending or nobody else logging.INFO
        errors = f"{len(records)} error{'s' if len(records) != 1 else ''}"
        attempt = f"attempt {high}" if low == high else f"attempts {low}-{high}"
        logger.log(level, f"Query {query.name}: notifications for {errors}, {attempt}: {'; '.join(parts)}")

    @staticmethod
    def _intended_recipients(routing_result: dict, position: dict, count: int) -> list:
        """
        The recipients of each error by position, in configuration order. None when email is off: then only the
        channels count, and nothing waits for an email.
        """
        intended = [{} for _ in range(count)]
        if email_service.is_enabled():
            for recipients, recipient_errors in routing_result.items():
                for error in recipient_errors:
                    intended[position[id(error)]].update(dict.fromkeys(recipients))
        return [list(recipients) for recipients in intended]

    @staticmethod
    def _plan_email_jobs(query: MonitoredQuery, routing_result: dict, position: dict, missing: list) -> list:
        """
        Emails to send, as [(recipients, error positions)]: the usual aggregation
        rules, but only towards those who have not received the error yet.
        """
        jobs = []
        if not query.routing_enabled:
            # One email to all recipients; errors with the same missing recipients together
            groups = {}
            for i, recipients in enumerate(missing):
                if recipients:
                    groups.setdefault(tuple(recipients), []).append(i)
            return [(list(recipients), idxs) for recipients, idxs in groups.items()]

        for recipients, recipient_errors in routing_result.items():
            recipients_list = list(recipients)
            idxs = [position[id(e)] for e in recipient_errors if id(e) in position]
            idxs = [i for i in idxs if all(r in missing[i] for r in recipients_list)]
            if not idxs:
                continue
            if query.routing_aggregation == 'per_recipient':
                jobs.append((recipients_list, idxs))
            else:
                jobs.extend((recipients_list, [i]) for i in idxs)
        return jobs

    @staticmethod
    def _plan_channel_jobs(channels: list, missing_channels: list) -> list:
        """
        Channel deliveries as [(channel ids or None = all, error positions)]:
        a single delivery to all channels the first time, then one per missing channel.
        """
        all_ids = [c.id for c in channels]
        idxs = [i for i, ids in enumerate(missing_channels) if ids]
        if not idxs:
            return []
        if all(missing_channels[i] == all_ids for i in range(len(missing_channels))):
            return [(None, idxs)]
        jobs = []
        for channel_id in all_ids:
            channel_idxs = [i for i in idxs if channel_id in missing_channels[i]]
            if channel_idxs:
                jobs.append(([channel_id], channel_idxs))
        return jobs

    @staticmethod
    def _channels_delivered(channels_result: dict, requested_ids: list) -> list:
        """Ids of the channels reached; without per-channel detail it is all or nothing."""
        results = channels_result.get('results') or []
        if results and all('channel_id' in r for r in results):
            return [r['channel_id'] for r in results if r.get('success')]
        total = channels_result.get('total') or 0
        if total and channels_result.get('success') == total:
            return list(requested_ids)
        return []

    # --- Queries that cannot read their source ---

    @staticmethod
    def _lock_ttl() -> timedelta:
        """Lock duration: beyond the longest possible check (connection and query timeouts)."""
        cfg = current_app.config
        seconds = cfg['DB_CONNECT_TIMEOUT_SECONDS'] + cfg['DB_QUERY_TIMEOUT_SECONDS'] + 600
        return timedelta(seconds=max(300, seconds))

    def _acquire_lock(self, query: MonitoredQuery) -> bool:
        """
        One check or delivery at a time per query, also across processes (the conditional
        UPDATE is atomic). A lock older than the longest possible check is taken over.
        """
        now = get_utc_now()
        updated = (
            db.session.query(MonitoredQuery)
            .filter(MonitoredQuery.id == query.id,
                    db.or_(MonitoredQuery.locked_at.is_(None),
                           MonitoredQuery.locked_at < now - self._lock_ttl()))
            .update({MonitoredQuery.locked_at: now}, synchronize_session=False)
        )
        db.session.commit()
        return updated > 0

    def deliver_pending(self, query: MonitoredQuery) -> dict:
        """
        Sends again the notifications whose wait is over, without reading the source.
        The scheduler calls it every minute: a failed notification of a daily query
        does not wait for the next day. Returns {'status', 'emails_sent'}.
        """
        result = {'status': 'success', 'emails_sent': 0}
        if not self._acquire_lock(query):
            result['status'] = 'skipped'
            return result
        try:
            now = get_utc_now()
            records = (
                ErrorRecord.query
                .filter(ErrorRecord.query_id == query.id,
                        ErrorRecord.resolved_at.is_(None),
                        ErrorRecord.notify_pending.is_(True),
                        ErrorRecord.listed(),
                        db.or_(ErrorRecord.notify_retry_at.is_(None), ErrorRecord.notify_retry_at <= now))
                .order_by(ErrorRecord.id)
                .all()
            )
            if records:
                # The columns of the rows as they were saved, in the query's order
                columns = list(dict.fromkeys(key for record in records for key in record.get_error_data()))
                with email_service.batch():
                    result['emails_sent'] = self._notify_pending(query, records, columns)
                query.total_emails_sent = (query.total_emails_sent or 0) + result['emails_sent']
        except Exception as e:
            logger.exception(f"Pending notifications of {query.name} not sent: {e}")
            db.session.rollback()
            result['status'] = 'error'
        finally:
            query.locked_at = None
            db.session.commit()
        return result

    @staticmethod
    def _failure_retry_at(query: MonitoredQuery):
        """
        When to read a failing source again: at the next round after the first failure, then after 1, 2, 4,
        8... minutes, never less often than the query's interval and at least once every FAILURE_MAX_WAIT
        minutes. None: at the next round.
        """
        failures = query.consecutive_failures or 0
        if failures < 2:
            return None
        wait = min(2 ** (failures - 2), query.check_interval_minutes or FAILURE_MAX_WAIT, FAILURE_MAX_WAIT)
        # From the minute of the failure: the scheduler works in whole minutes
        return get_utc_now().replace(second=0, microsecond=0) + timedelta(minutes=wait)

    def _mark_failure(self, query: MonitoredQuery, message: str) -> bool:
        """Counts a failed run and sets the wait before the next one. True when it is time to send the alert."""
        query.consecutive_failures = (query.consecutive_failures or 0) + 1
        if not query.failing_since:
            query.failing_since = get_utc_now()
        query.last_failure_message = (message or '')[:2000]
        query.failure_retry_at = self._failure_retry_at(query)
        if query.failure_alerted_at:
            return False  # already alerted for this streak of failures
        # 0 = alerts off. The first retries come at the next round and after 1 and 2 minutes (_failure_retry_at),
        # so with 3 the alert comes about 2 minutes after the first failure, whatever the interval
        threshold = current_app.config['MONITOR_FAILURE_THRESHOLD']
        return threshold > 0 and query.consecutive_failures >= threshold

    @staticmethod
    def _mark_success(query: MonitoredQuery):
        """Resets the failure state. Returns the data for the recovery alert, if an alert was sent."""
        recovery = None
        if query.failure_alerted_at:
            recovery = {'failures': query.consecutive_failures or 0, 'failing_since': query.failing_since}
        if query.consecutive_failures or query.failing_since or query.failure_alerted_at or query.failure_retry_at:
            query.consecutive_failures = 0
            query.failing_since = None
            query.failure_alerted_at = None
            query.last_failure_message = None
            query.failure_retry_at = None
        return recovery

    @staticmethod
    def _monitor_alert_recipients(query: MonitoredQuery) -> list:
        """ERRORENGINE_ADMIN_EMAILS if configured, otherwise the query's recipients."""
        admins = [r.strip() for r in (current_app.config.get('ADMIN_EMAILS') or '').split(',') if r.strip()]
        if admins:
            return admins
        recipients = query.get_recipients_list()
        if query.routing_enabled:
            recipients += query.get_default_routing_recipients()
        return list(dict.fromkeys(recipients))

    def _send_monitor_alert(self, query: MonitoredQuery, event: str, failures: int = 0,
                            failing_since=None, message: str = None) -> bool:
        """
        Alerts that the query cannot read its source ('failed')
        or that it works again ('recovered'). True if it reached someone.
        """
        if paused_until():
            # Not marked as sent: if the source still fails after the pause, the alert goes out then
            logger.info(f"Query {query.name}: '{event}' alert not sent, notifications paused")
            return False
        since = format_local(failing_since) if failing_since else None
        if event == 'failed':
            subject = f"[ErrorEngine] Query failing: {query.name}"
            title = f"The query \"{query.name}\" cannot read its data"
            lines = [
                f"Failed runs in a row: {failures}" + (f", the first on {since}." if since else "."),
                f"Last error: {message or 'not available'}",
                "While the problem lasts, ErrorEngine cannot detect new errors for this query.",
            ]
            email_type, channel_event = 'monitor_failed', 'monitor_failed'
        else:
            subject = f"[ErrorEngine] Query recovered: {query.name}"
            title = f"The query \"{query.name}\" works again"
            lines = [
                f"The check works again after {failures} failed runs" + (f" (failing since {since})." if since else ".")
                if failures else "The check works again: it recovered while the notifications were paused.",
            ]
            email_type, channel_event = 'monitor_recovered', 'monitor_recovered'

        delivered = False
        recipients = self._monitor_alert_recipients(query) if email_service.is_enabled() else []
        if recipients:
            email_result = email_service.send_system_notification(
                recipients, subject, title, lines, query=query, email_type=email_type)
            delivered = bool(email_result.get('success'))
        if query.notification_channels:
            from errorengine.notifications.notification_service import notification_service
            channels_result = notification_service.send_system_message(query, channel_event, title, lines)
            delivered = delivered or (channels_result.get('success') or 0) > 0
        if not recipients and not query.notification_channels:
            logger.warning(f"Query {query.name}: no recipients for the '{event}' alert")

        log = logger.warning if event == 'failed' else logger.info
        log(f"Query {query.name}: '{event}' alert {'sent' if delivered else 'NOT sent'}")
        return delivered

    def _process_reminders(self, query: MonitoredQuery, columns: list, exclude_ids=()) -> tuple:
        """
        Reminders for unresolved errors, except those just (re)notified (exclude_ids).
        Returns (reminder emails sent, channels reached).
        """
        if paused_until():
            # Paused for planned work: the reminders due go out at the first check after the pause
            return 0, 0
        notified = ErrorRecord.query.filter_by(query_id=query.id, resolved_at=None, email_sent=True)
        records = [record for record in notified if record.id not in exclude_ids and record.needs_reminder(query)]
        if not records:
            return 0, 0

        emails_sent, channels_sent = self._send_reminders(query, records, columns)

        # Counted even if it only reached the channels: otherwise it would repeat at every check
        if emails_sent + channels_sent > 0:
            for record in records:
                record.last_reminder_at = get_utc_now()
                record.reminder_count += 1
            db.session.commit()

        return emails_sent, channels_sent

    def _send_reminders(self, query: MonitoredQuery, records: list, columns: list) -> tuple:
        """
        The reminders of these errors, grouped as their notifications. Recipients who had not received an error
        (rules changed since) are added to it. Returns (emails sent, channels reached).
        """
        errors = [record.get_error_data() for record in records]
        position = {id(error): i for i, error in enumerate(errors)}
        routing_result = apply_routing_rules(query, errors)
        routed = channels_for(query, errors)
        if not routing_result and not any(routed):
            logger.warning(f"Query {query.name}: no recipients for {len(errors)} errors")

        emails_sent, delivered = 0, defaultdict(list)
        intended = self._intended_recipients(routing_result, position, len(errors))
        for recipients, idxs in self._plan_email_jobs(query, routing_result, position, intended):
            email_result = email_service.send_error_notification(
                query=query, errors=[errors[i] for i in idxs], columns=columns, recipients=recipients,
                email_type='reminder')
            if email_result.get('success'):
                emails_sent += 1
                for i in idxs:
                    delivered[i].extend(email_result.get('recipients', recipients))
        sort_key = self._recipients_sort_key(query)
        for i, recipients in delivered.items():
            records[i].add_notified_to(sorted(dict.fromkeys(recipients), key=sort_key), sort_key)

        from errorengine.notifications.notification_service import notification_service
        channels = [c for c in query.notification_channels if c.is_active]
        channels_sent = channels_total = 0
        for channel_ids, idxs in self._plan_channel_jobs(channels, routed):
            try:
                channels_result = notification_service.send_to_all_channels(
                    query, [errors[i] for i in idxs], channel_ids=channel_ids, reminder=True,
                    error_ids=[records[i].id for i in idxs]
                )
                channels_sent += channels_result['success']
                channels_total += channels_result['total']
            except Exception as e:
                logger.error(f"Notification channels error: {e}")
        if channels_total:
            logger.info(f"Query {query.name}: notification sent to {channels_sent}/{channels_total} channels")
        return emails_sent, channels_sent

    def _log_execution(self, query: MonitoredQuery, result: dict, start_time: float):
        """Records the run in the log."""
        execution_time = int((time.time() - start_time) * 1000)
        
        log_entry = QueryLog(
            query_id=query.id,
            status=result['status'],
            rows_returned=result['rows_returned'],
            new_errors=result['new_errors'],
            resolved_errors=result['resolved_errors'],
            reminders_sent=result.get('reminders_sent', 0),
            emails_sent=result['emails_sent'],
            execution_time_ms=execution_time,
            error_message=result['error_message']
        )
        db.session.add(log_entry)
        
        try:
            db.session.commit()
        except Exception as e:
            logger.error(f"Error saving the log: {e}")
            db.session.rollback()
    
    def get_query_status(self, query_id: int) -> dict:
        """Gets the current state of a query."""
        query = db.session.get(MonitoredQuery, query_id)
        if not query:
            return {'error': 'Query not found'}
        
        # Active errors, the ignored ones apart as in the pages
        active_errors = ErrorRecord.query.filter_by(
            query_id=query_id,
            resolved_at=None
        ).filter(ErrorRecord.listed()).count()
        
        # Errors with pending reminders
        pending_reminders = 0
        if query.reminder_enabled:
            for error in ErrorRecord.query.filter_by(
                query_id=query_id,
                resolved_at=None,
                email_sent=True
            ).all():
                if error.needs_reminder(query):
                    pending_reminders += 1
        
        # Last log
        last_log = QueryLog.query.filter_by(
            query_id=query_id
        ).order_by(QueryLog.executed_at.desc()).first()
        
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
    
    def get_active_errors(self, query_id: int = None, include_data: bool = True, state: str = None) -> list:
        """
        Active (unresolved) errors, of one query if query_id is given; include_data=False leaves out the rows.
        Without a state the ignored ones are left out, as in the pages; with one, only the errors in that state.
        """
        errors_query = ErrorRecord.query.filter_by(resolved_at=None)
        errors_query = errors_query.filter_by(state=state) if state else errors_query.filter(ErrorRecord.listed())
        
        if query_id:
            errors_query = errors_query.filter_by(query_id=query_id)
        
        errors = errors_query.order_by(ErrorRecord.first_seen_at.desc()).all()
        
        return [{
            'id': e.id,
            'query_id': e.query_id,
            'query_name': e.monitored_query.name,
            'error_hash': e.error_hash[:12] + '...',
            'error_data': e.get_error_data() if include_data else None,
            'first_seen_at': e.first_seen_at,
            'last_seen_at': e.last_seen_at,
            'occurrence_count': e.occurrence_count,
            'email_sent': e.email_sent,
            'email_sent_at': e.email_sent_at,
            'reminder_count': e.reminder_count,
            'last_reminder_at': e.last_reminder_at,
            'state': e.state,
            'assigned_to': e.assigned_to
        } for e in errors]
    
    def get_query_available_fields(self, query_id: int) -> list:
        """
        Fields for the routing conditions, from the last error found. Opening the form must
        not run the query: it can be slow and it reads production data (Test query in the
        form suggests the fields too).
        """
        last = ErrorRecord.query.filter_by(query_id=query_id).order_by(ErrorRecord.id.desc()).first()
        if last is None:
            return []
        return [{'name': name,
                 'type': 'number' if isinstance(value, (int, float)) and not isinstance(value, bool) else 'text',
                 'sample': str(value)[:100] if value is not None else None}
                for name, value in last.get_error_data().items()]


monitor_service = MonitorService()
