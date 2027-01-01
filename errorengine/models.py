"""
The records of the internal database: queries, connections, channels, routing rules, errors and logs.
"""
import hashlib
import json
import logging
from datetime import datetime, time, timedelta

from flask_sqlalchemy import SQLAlchemy

from errorengine.encryption import encrypt, decrypt, encrypt_fields, decrypt_fields, unreadable, UnreadableSecret
from errorengine.notifications.channels import CLEAR_SETTINGS
from errorengine.sources import db_drivers
from errorengine.utils import (comma_list, field_value, get_local_now, get_utc_now, local_to_utc, utc_to_local,
                               whole_text)

logger = logging.getLogger(__name__)

db = SQLAlchemy()

# A saved time further ahead than this comes from a clock that was wrong, and has been corrected since
CLOCK_SLACK = timedelta(minutes=5)
# The longest wait before trying again, for a source and for a notification (monitor_service.py)
LONGEST_WAIT = timedelta(minutes=60)

# The subject of the notification emails, unless the query has its own
DEFAULT_SUBJECT = '[ErrorEngine] New errors: {query_name}'

# The settings that the forms show, saved as they are. Every other text of the settings is encrypted (encryption.py), so
# a field that nobody listed is encrypted too. Those of an HTTP source:
SOURCE_CLEAR = ('url', 'method', 'auth_type', 'auth_username', 'api_key_name', 'api_key_in', 'response_path')
# Those of a channel, as its type declares them:
CHANNEL_CLEAR = CLEAR_SETTINGS


class MonitoredQuery(db.Model):
    """A query to monitor: its source, its schedule, who gets its errors, and how its last checks went."""
    __tablename__ = 'monitored_queries'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    description = db.Column(db.Text)

    # === DATA SOURCE ===
    source_type = db.Column(db.String(20), default='database')  # database, http

    # Database connection (for SQL sources)
    db_connection_id = db.Column(db.Integer, db.ForeignKey('database_connections.id'), nullable=True)

    sql_query = db.Column(db.Text)

    # HTTP sources, JSON: the address, the request, its authentication and the path to the rows (see HttpSource)
    source_config = db.Column(db.Text)

    # Fields that uniquely identify an error (comma-separated)
    key_fields = db.Column(db.String(500), nullable=False)
    # Checks in a row without an error before it is resolved: more than 1 for data that comes and goes (0, which an
    # upgraded database gets, counts as 1)
    resolve_after_checks = db.Column(db.Integer, default=1)

    # === EMAIL ===
    email_subject = db.Column(db.String(200), default=DEFAULT_SUBJECT)
    email_recipients = db.Column(db.Text)  # Comma-separated emails
    email_template = db.Column(db.Text)  # empty: the default; {name}: a file, see docs/templates.md; or HTML

    # === SCHEDULE ===
    check_interval_minutes = db.Column(db.Integer, default=15)
    is_active = db.Column(db.Boolean, default=True)

    # Time window
    schedule_start_time = db.Column(db.Time)  # e.g. 08:00
    schedule_end_time = db.Column(db.Time)    # e.g. 20:00; before the start: the window crosses midnight
    schedule_days = db.Column(db.String(20))  # ISO weekdays, e.g. "1,2,3,4,5" (Mon-Fri); empty: every day
    schedule_reference_time = db.Column(db.Time)  # Reference time for the runs (e.g. 00:00)

    # === REMINDER ===
    reminder_enabled = db.Column(db.Boolean, default=False)
    reminder_interval_minutes = db.Column(db.Integer, default=60)
    reminder_max_count = db.Column(db.Integer, default=5)  # Max reminders per error

    # === CONDITIONAL ROUTING ===
    routing_enabled = db.Column(db.Boolean, default=False)
    routing_default_recipients = db.Column(db.Text)  # Fallback when no rule matches
    routing_default_channel_ids = db.Column(db.Text, default='')  # and its channels of the query, by id
    # per_recipient, one email to each with all of their errors, or per_error, one email for each error
    routing_aggregation = db.Column(db.String(20), default='per_recipient')
    # When no rule matches: send_default, to the default recipients and channels, or skip, to nobody
    routing_no_match_action = db.Column(db.String(20), default='send_default')

    # === TIMESTAMPS ===
    created_at = db.Column(db.DateTime, default=get_utc_now)
    last_check_at = db.Column(db.DateTime)
    locked_at = db.Column(db.DateTime, nullable=True)
    last_error_at = db.Column(db.DateTime)

    # === STATISTICS ===
    total_errors_found = db.Column(db.Integer, default=0)
    total_emails_sent = db.Column(db.Integer, default=0)

    # === SOURCE STATE ===
    # Failed runs in a row (source unreachable, SQL or API failing)
    consecutive_failures = db.Column(db.Integer, default=0)
    failing_since = db.Column(db.DateTime)        # first failure of the streak
    failure_alerted_at = db.Column(db.DateTime)   # "query failing" alert sent
    last_failure_message = db.Column(db.Text)
    # After failed runs, no run before this time: the waits grow while the source keeps failing
    failure_retry_at = db.Column(db.DateTime)

    # === RELATIONSHIPS ===
    errors = db.relationship('ErrorRecord', backref='monitored_query', lazy='dynamic',
                            cascade='all, delete-orphan')
    logs = db.relationship('QueryLog', backref='monitored_query', lazy='dynamic',
                          cascade='all, delete-orphan')
    routing_rules = db.relationship('RoutingRule', backref='monitored_query',
                                   cascade='all, delete-orphan',
                                   order_by='RoutingRule.priority')

    # === NOTIFICATIONS ===
    notification_channels = db.relationship('NotificationChannel',
                                           secondary='query_notification_channels',
                                           backref='queries')

    # === TAGS ===
    tags = db.Column(db.String(500), default='')  # Comma-separated tags

    def get_recipients_list(self) -> list:
        return comma_list(self.email_recipients)

    def get_default_routing_recipients(self) -> list:
        return comma_list(self.routing_default_recipients)

    def get_default_channel_ids(self) -> list:
        return [int(i) for i in comma_list(self.routing_default_channel_ids) if i.isdigit()]

    def get_key_fields_list(self) -> list:
        return comma_list(self.key_fields)

    def get_schedule_days_list(self) -> list:
        """The active days as ISO weekdays (1 = Monday, 7 = Sunday); every day when none is chosen."""
        if not self.schedule_days:
            return [1, 2, 3, 4, 5, 6, 7]
        return [int(d) for d in comma_list(self.schedule_days) if d in ('1', '2', '3', '4', '5', '6', '7')]

    def stored_source_config(self) -> dict:
        """The source settings as saved, with the secrets encrypted: the form shows them without decrypting anything."""
        return json.loads(self.source_config) if self.source_config else {}

    def get_source_config(self):
        """The source settings, with the secrets decrypted."""
        try:
            return decrypt_fields(self.stored_source_config(), SOURCE_CLEAR)
        except UnreadableSecret:
            raise unreadable('A token or header', f'the query {self.name}') from None

    def get_tags_list(self) -> list:
        return comma_list(self.tags)

    def set_source_config(self, config):
        """Saves the source settings, with the secrets encrypted (one that is already encrypted stays as it is)."""
        self.source_config = json.dumps(encrypt_fields(config, SOURCE_CLEAR), ensure_ascii=False)

    def connection_disabled(self) -> bool:
        """
        Whether it reads a database through a connection that is disabled: then it does not run until that is enabled.
        """
        return (self.source_type != 'http' and self.db_connection is not None
                and not self.db_connection.is_active)

    def is_failing(self) -> bool:
        """Whether it cannot read its source. Never while its connection is disabled, because then it does not run."""
        return bool(self.is_active and self.consecutive_failures and not self.connection_disabled())

    def is_in_schedule(self, moment=None) -> bool:
        """
        Whether a local time (now, if not given) is in the active days and in the time window.

        - Seconds do not count: a check at 18:00:20 is still in a window that ends at 18:00.
        - A window that ends before it starts (e.g. 22:00-06:00) crosses midnight. The hours after midnight belong to
          the day when the window opened, so a Friday night ends on Saturday.
        """
        moment = moment or get_local_now()
        current = moment.time().replace(second=0, microsecond=0)
        start, end = self.schedule_start_time, self.schedule_end_time
        day = moment.date()

        if start and end and start > end:
            if current >= start:
                window_day = day
            elif current <= end:
                window_day = day - timedelta(days=1)
            else:
                return False
        else:
            if start and current < start:
                return False
            if end and current > end:
                return False
            window_day = day

        return window_day.isoweekday() in self.get_schedule_days_list()

    def _before_first_run(self, moment) -> bool:
        """
        Whether a local time comes before First run at, counting from the opening of the window (or from midnight).
        Nothing runs then, so every day starts at First run at. A First run at outside the window sets only the rhythm,
        and so does one after midnight in a window that crosses it: 00:00, the default, does not cut 22:00-06:00 at
        midnight.
        """
        first = self.schedule_reference_time or time(0, 0)
        opening, end = self.schedule_start_time or time(0, 0), self.schedule_end_time
        if end and opening <= end < first:
            return False
        if not opening <= moment.time().replace(second=0, microsecond=0) < first:
            return False
        # Compared in UTC: when the clock goes back an hour comes twice, and its second round is after a First run at in
        # the first
        return local_to_utc(moment) < local_to_utc(datetime.combine(moment.date(), first))

    def get_next_scheduled_time(self, now=None):
        """
        The current slot and the next one, as local times: one slot at the reference time of each day, and one after
        every interval. In the two nights of the year when the clock changes:

        - With an interval of up to an hour, the slots follow real time. When the clock goes back they keep their
          rhythm through the hour that comes twice, and when it goes forward there is none in the hour it skips.
        - With a longer interval, they follow the clock (a daily query at 08:00 stays at 08:00). In the hour that comes
          twice they run the first time, and a time that the clock skips, such as 02:30, comes an hour later.
        - The next slot is always the first one after now: a day of 23 or 25 hours can start before the last slot plus
          the interval.

        In the hour that comes twice, the local times carry fold, Python's mark for the second time. local_to_utc reads
        it, so compare them in UTC.
        """
        if now is None:
            now = get_local_now()

        # Without a reference_time, use midnight
        ref_time = self.schedule_reference_time or time(0, 0)
        interval = timedelta(minutes=self.check_interval_minutes)
        now_utc = local_to_utc(now)

        def first_slot(day):
            """The reference time of a day, in UTC."""
            return local_to_utc(datetime.combine(day, ref_time))

        if interval <= timedelta(hours=1):
            # From the reference time of today, or of yesterday before it
            day = now.date() if now_utc >= first_slot(now.date()) else now.date() - timedelta(days=1)
            start = first_slot(day)
            current_slot = start + (now_utc - start) // interval * interval
            next_slot = min(current_slot + interval, first_slot(day + timedelta(days=1)))
        else:
            # The local times of yesterday, today and tomorrow (at most 24 a day), in UTC
            slots = sorted({local_to_utc(datetime.combine(day, ref_time) + timedelta(minutes=minutes))
                            for day in (now.date() + timedelta(days=offset) for offset in (-1, 0, 1))
                            for minutes in range(0, 24 * 60, self.check_interval_minutes)})
            current_slot = max(slot for slot in slots if slot <= now_utc)
            next_slot = min(slot for slot in slots if slot > now_utc)

        return utc_to_local(current_slot), utc_to_local(next_slot)

    def _last_check(self, now_utc):
        """When it last ran, None if never. A time in the future does not count, or nothing would run until then."""
        ahead = self.last_check_at is not None and self.last_check_at > now_utc + CLOCK_SLACK
        return None if ahead else self.last_check_at

    def _retry_at(self, now_utc):
        """
        Until when a source that keeps failing is left alone; None when it is not failing, or when the time is beyond
        any possible wait.
        """
        ahead = self.failure_retry_at is not None and self.failure_retry_at > now_utc + LONGEST_WAIT + CLOCK_SLACK
        return None if ahead else self.failure_retry_at

    def get_next_run_time(self, now=None):
        """When the query will run next, given its days, its time window and its failures."""
        if now is None:
            now = get_local_now()

        current_slot, next_slot = self.get_next_scheduled_time(now)
        last_check, retry_at = self._last_check(local_to_utc(now)), self._retry_at(local_to_utc(now))

        # The next slot, or now when the current one has not run yet: it runs as soon as the days and hours allow it.
        # Compared in UTC: in the hour that comes twice, local times do not say which came first
        done = last_check is not None and last_check >= local_to_utc(current_slot)
        target_slot = next_slot if done else now

        # A source that keeps failing is tried again when its wait is over (should_run_now)
        if retry_at is not None and retry_at > local_to_utc(target_slot):
            target_slot = utc_to_local(retry_at)

        # Move forward until the slot is in the active days and in the time window, and not before First run at. A query
        # that can run finds one within 8 days: a week of days off, and the day it starts from
        searched_from, last = target_slot, target_slot + timedelta(days=8)
        while target_slot <= last:
            if self.is_in_schedule(target_slot):
                if not self._before_first_run(target_slot):
                    return target_slot
                target_slot = datetime.combine(target_slot.date(), self.schedule_reference_time)
                continue
            # The window opens later today (for example 22:00-06:00, seen at 12:00), or another day
            opening = self.schedule_start_time or time(0, 0)
            later_today = target_slot.time() < opening
            target_slot = datetime.combine(target_slot.date() + timedelta(days=0 if later_today else 1), opening)
        logger.error(f"Query {self.name}: no time to run it in the 8 days after {searched_from:%d/%m/%Y %H:%M}, "
                     "with its days and time window")
        return None

    def should_run_now(self, now=None):
        """Whether the query must run now, and why."""
        if now is None:
            now = get_local_now()

        if not self.is_in_schedule(now):
            return False, "Outside schedule window"

        # Every day starts at First run at: a slot left over from the day before does not run earlier
        if self._before_first_run(now):
            first = self.schedule_reference_time or time(0, 0)
            return False, f"Waiting for first run at {first.strftime('%H:%M')}"

        # After failed runs the next one waits (MonitorService._mark_failure), so that a failing source does not take a
        # thread at every round. Compared in UTC: in the hour that comes twice, local times do not say which came first
        now_utc = local_to_utc(now)
        retry_at = self._retry_at(now_utc)
        if retry_at is not None and now_utc < retry_at:
            return False, f"Source failing: next attempt at {utc_to_local(retry_at).strftime('%H:%M')}"

        current_slot, next_slot = self.get_next_scheduled_time(now)

        # Never run yet: run now
        last_check = self._last_check(now_utc)
        if last_check is None:
            return True, "First run"

        # If the last run is before the current slot, run now
        if last_check < local_to_utc(current_slot):
            return True, "Current slot not run yet"

        return False, f"Next run: {next_slot.strftime('%H:%M')}"


class DatabaseConnection(db.Model):
    """Connection to an external database."""
    __tablename__ = 'database_connections'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    db_type = db.Column(db.String(20), nullable=False)
    host = db.Column(db.String(255))
    port = db.Column(db.Integer)
    database = db.Column(db.String(255))  # database name, or service_name for Oracle
    username = db.Column(db.String(100))
    # Encrypted: read and written through the property password
    _password = db.Column('password', db.Text)
    is_active = db.Column(db.Boolean, default=True)
    # Whether it can run statements that change data (INSERT, UPDATE, DELETE, procedures)
    allow_writes = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=get_utc_now)

    queries = db.relationship('MonitoredQuery', backref='db_connection', lazy='dynamic')

    @property
    def password(self):
        """The password, decrypted."""
        try:
            return decrypt(self._password)
        except UnreadableSecret:
            raise unreadable('The password', f'the connection {self.name}') from None

    @password.setter
    def password(self, value):
        self._password = encrypt(value)

    def get_driver(self):
        """
        The driver for this type of database, with the configured timeouts and row limit, and whether it may write.
        """
        return db_drivers.get_driver(self.db_type, max_rows=db_drivers.row_limit(), writes=bool(self.allow_writes),
                                     **db_drivers.driver_timeouts())

    def test_connection(self) -> dict:
        try:
            password = self.password
        except UnreadableSecret as e:
            return {'status': 'error', 'message': str(e)}
        return self.get_driver().test_connection(self.host, self.port, self.database, self.username, password)

    def write_keyword(self, sql: str):
        """
        The word that lets the statement change data, as the database of this connection reads it; None if it only
        reads.
        """
        return db_drivers.ALL_DRIVERS[self.db_type].reading.write_keyword(sql)

    def write_refusal(self, sql: str) -> str:
        """Why this connection does not run a statement that can change data; empty when it does."""
        keyword = self.write_keyword(sql)
        if keyword and not self.allow_writes:
            return (f"The query contains {keyword}, and the connection {self.name} only allows queries that read: "
                    "correct the query, or allow statements that change data in the connection")
        return ''

    def execute_query(self, sql: str) -> tuple:
        refusal = self.write_refusal(sql)
        if refusal:
            raise ValueError(refusal)
        return self.get_driver().read(self.host, self.port, self.database, self.username, self.password, sql)


# Association table for query-notification channels (many-to-many)
query_notification_channels = db.Table('query_notification_channels',
    db.Column('query_id', db.Integer, db.ForeignKey('monitored_queries.id'), primary_key=True),
    db.Column('channel_id', db.Integer, db.ForeignKey('notification_channels.id'), primary_key=True)
)


class NotificationChannel(db.Model):
    """A notification channel: its type, one of channels/, and the settings of that type."""
    __tablename__ = 'notification_channels'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    channel_type = db.Column(db.String(20), nullable=False)  # a key of channels.CHANNEL_TYPES

    # Type-specific JSON configuration
    config = db.Column(db.Text, nullable=False, default='{}')

    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=get_utc_now)

    # Statistics
    total_sent = db.Column(db.Integer, default=0)
    last_sent_at = db.Column(db.DateTime)
    last_error = db.Column(db.Text)

    def stored_config(self) -> dict:
        """The settings as saved, with the secrets encrypted: the form shows them without decrypting anything."""
        return json.loads(self.config) if self.config else {}

    def get_config(self):
        """The settings, with the secrets decrypted."""
        try:
            return decrypt_fields(self.stored_config(), CHANNEL_CLEAR)
        except UnreadableSecret:
            raise unreadable('An address, token or header', f'the channel {self.name}') from None

    def set_config(self, config_dict):
        """Saves the settings, with the secrets encrypted (one that is already encrypted stays as it is)."""
        self.config = json.dumps(encrypt_fields(config_dict, CHANNEL_CLEAR), ensure_ascii=False)


class RoutingRule(db.Model):
    """A routing rule of a query: the errors that meet its conditions go to its recipients and channels."""
    __tablename__ = 'routing_rules'

    id = db.Column(db.Integer, primary_key=True)
    query_id = db.Column(db.Integer, db.ForeignKey('monitored_queries.id'), nullable=False)

    # Descriptive name (optional, for the UI)
    name = db.Column(db.String(100))

    condition_logic = db.Column(db.String(5), default='AND')  # 'AND' / 'OR'

    # Action: recipients on match (comma-separated)
    recipients = db.Column(db.Text, nullable=False)
    # and the channels of the query, by id (comma-separated)
    channel_ids = db.Column(db.Text, default='')

    # Priority (evaluation order, lower = first)
    priority = db.Column(db.Integer, default=0)

    # If True, later rules are not evaluated after a match
    stop_on_match = db.Column(db.Boolean, default=False)

    is_active = db.Column(db.Boolean, default=True)

    conditions = db.relationship('RoutingCondition', backref='rule',
                                cascade='all, delete-orphan',
                                order_by='RoutingCondition.id')

    def get_recipients_list(self) -> list:
        return comma_list(self.recipients)

    def get_channel_ids(self) -> list:
        return [int(i) for i in comma_list(self.channel_ids) if i.isdigit()]


class RoutingCondition(db.Model):
    """A condition of a routing rule, on any column of the query."""
    __tablename__ = 'routing_conditions'

    id = db.Column(db.Integer, primary_key=True)
    rule_id = db.Column(db.Integer, db.ForeignKey('routing_rules.id'), nullable=False)

    field_name = db.Column(db.String(100), nullable=False)
    operator = db.Column(db.String(20), nullable=False)  # one of routing_service.OPERATORS
    value = db.Column(db.String(500))  # Can be empty for is_empty/is_not_empty

    # Case sensitivity for text comparisons
    case_sensitive = db.Column(db.Boolean, default=False)


class ErrorRecord(db.Model):
    """An error that a query found: a row it returned, known by the hash of its key fields."""
    __tablename__ = 'error_records'

    id = db.Column(db.Integer, primary_key=True)
    query_id = db.Column(db.Integer, db.ForeignKey('monitored_queries.id'), nullable=False)

    # Its identity (calculate_hash)
    error_hash = db.Column(db.String(64), nullable=False)

    # Error data in JSON format
    error_data = db.Column(db.Text, nullable=False)

    # Whether the notification has reached someone, and when
    email_sent = db.Column(db.Boolean, default=False)
    email_sent_at = db.Column(db.DateTime)

    # Recipients who received the notification by email (JSON list)
    notified_to = db.Column(db.Text)

    # Not yet delivered to every recipient and channel: tried again later, only for those still missing
    notify_pending = db.Column(db.Boolean, default=False)
    notified_channels = db.Column(db.Text)  # ids of the channels reached (JSON list)
    notify_attempts = db.Column(db.Integer, default=0)  # failed attempts
    last_notify_error = db.Column(db.Text)
    notify_retry_at = db.Column(db.DateTime)  # no attempt before this time: the waits grow
    # Given up: the destinations that refused it for good, and those still missing after the last attempt (JSON,
    # get_undeliverable)
    undeliverable = db.Column(db.Text)

    # Reminder
    last_reminder_at = db.Column(db.DateTime)
    reminder_count = db.Column(db.Integer, default=0)

    # Timestamps
    first_seen_at = db.Column(db.DateTime, default=get_utc_now)
    last_seen_at = db.Column(db.DateTime, default=get_utc_now)
    resolved_at = db.Column(db.DateTime)

    # Counter: how many times it has been seen
    occurrence_count = db.Column(db.Integer, default=1)
    # Checks in a row that did not return it, while it waits to be resolved (see resolve_after_checks)
    missing_checks = db.Column(db.Integer, default=0)

    # Set by a person: 'ignored' (out of the lists and counts, and nothing is sent) or 'assigned' (assigned_to is
    # working on it); empty for an open error. Both stop the reminders
    state = db.Column(db.String(20))
    assigned_to = db.Column(db.String(100))
    state_changed_at = db.Column(db.DateTime)
    # Held by a pause of the notifications that ends at this time: it is sent then, if the error is still open
    held_until = db.Column(db.DateTime)

    __table_args__ = (
        # The active errors of a query, at every check
        db.Index('ix_error_records_query_active', 'query_id', 'resolved_at'),
        # The active errors of every query (scheduler, dashboard) and the resolved ones to delete
        db.Index('ix_error_records_resolved_at', 'resolved_at'),
        # The statistics and the errors page, by time of detection
        db.Index('ix_error_records_first_seen_at', 'first_seen_at'),
        # One active error per identity
        db.Index('ix_error_records_active_identity', 'query_id', 'error_hash', unique=True,
                 sqlite_where=db.text('resolved_at IS NULL')),
    )

    def get_error_data(self):
        return json.loads(self.error_data) if self.error_data else {}

    def set_error_data(self, data):
        self.error_data = whole_text(json.dumps(data, default=str, ensure_ascii=False))

    def get_notified_to(self) -> list:
        """The recipients who received the notification by email."""
        return json.loads(self.notified_to) if self.notified_to else []

    def get_undeliverable(self) -> dict:
        """The channels and recipients for which the notification was given up, and why."""
        return {'channels': [], 'recipients': [], 'why': '', **json.loads(self.undeliverable or '{}')}

    def undelivered_to(self, channel_names: dict) -> list:
        """The destinations for which the notification was given up: the addresses, then the channels ({id: name})."""
        given = self.get_undeliverable()
        return given['recipients'] + [channel_names.get(c, f'deleted channel {c}') for c in given['channels']]

    # The destinations of a notification, in one list: an address is a text, a channel is its id

    def missing(self, destinations: list) -> list:
        """The destinations still to reach: not those for which the notification was given up."""
        given = self.get_undeliverable()
        channels = {*json.loads(self.notified_channels or '[]'), *given['channels']}
        addresses = {address.lower() for address in self.get_notified_to() + given['recipients']}
        return [d for d in destinations if d not in channels and str(d).lower() not in addresses]

    def add_notified(self, destinations: list, order=None):
        """Adds destinations to those the notification has reached; order: the key that sorts the addresses."""
        addresses = dict.fromkeys(self.get_notified_to() + [d for d in destinations if isinstance(d, str)])
        channels = dict.fromkeys(json.loads(self.notified_channels or '[]')
                                 + [d for d in destinations if not isinstance(d, str)])
        self.notified_to = json.dumps(sorted(addresses, key=order) if order else list(addresses))
        self.notified_channels = json.dumps(list(channels))

    def add_undeliverable(self, destinations: list, why: str):
        """Gives up the notification for these destinations."""
        given = self.get_undeliverable()
        for destination in destinations:
            given['recipients' if isinstance(destination, str) else 'channels'].append(destination)
        given['why'] = '. '.join(filter(None, (given['why'], why)))[:2000]
        self.undeliverable = json.dumps(given)

    def needs_reminder(self, query) -> bool:
        """
        Whether a reminder is due for this error, which must be open and already notified. Never while it waits to be
        resolved, nor when it is assigned or ignored.
        """
        last_notification = self.last_reminder_at or self.email_sent_at
        if (not query.reminder_enabled or not last_notification or self.missing_checks or self.state
                or self.reminder_count >= query.reminder_max_count):
            return False
        elapsed_minutes = (get_utc_now() - last_notification).total_seconds() / 60
        # The wait is measured from the end of one check to the start of another, so it is a little shorter than the
        # interval. Without a margin every other reminder would be a moment too early, and would not go out
        margin = min((query.check_interval_minutes or 0) / 2, 5)
        return elapsed_minutes >= query.reminder_interval_minutes - margin

    @staticmethod
    def calculate_hash(data: dict, key_fields: list) -> str:
        """
        The identity of an error: the hash of the values of its key fields, as a JSON list. In a list, a comma inside a
        value does not join it to the next one, and NULL (or a missing field) is not an empty value. It can change only
        together with a migration of the saved hashes, as number 2 was (migrations.py): otherwise every open error would
        look new.
        """
        values = [field_value(data, field) for field in key_fields]
        key_values = [str(value) if value is not None else None for value in values]
        hash_string = whole_text(json.dumps(key_values, ensure_ascii=False, separators=(',', ':')))
        return hashlib.sha256(hash_string.encode()).hexdigest()

    @classmethod
    def carry_open_errors(cls, query) -> int:
        """
        When the key fields of a query change, its open errors take the identity of the new ones, so that nothing is
        notified again. Their saved data is their row, as the last check read it. When several errors become the same
        one, the oldest stays and the others are resolved; returns how many. An error whose row lacks a new key field,
        for example because the SQL changed too, keeps its identity: the next check decides, as for a new query.
        """
        key_fields = query.get_key_fields_list()
        fields = {field.upper() for field in key_fields}
        errors = cls.query.filter_by(query_id=query.id, resolved_at=None).order_by(cls.id).all()
        # Those that keep their identity come first: another error that takes the same one is a copy
        kept = {e.error_hash: e for e in errors if not fields <= {name.upper() for name in e.get_error_data()}}
        staying, merged = {e.id for e in kept.values()}, 0
        for error in errors:
            if error.id in staying:
                continue
            identity = cls.calculate_hash(error.get_error_data(), key_fields)
            if identity in kept:
                error.resolved_at, error.notify_pending = get_utc_now(), False
                merged += 1
            else:
                kept[identity] = error
        # In two steps, because an error may take the identity that another one still has: each identity has one active
        # error
        for error in kept.values():
            error.error_hash = f'~{error.id}'
        db.session.flush()
        for identity, error in kept.items():
            error.error_hash = identity
        return merged

    @classmethod
    def listed(cls):
        """The errors of the lists and counts: all but the ignored ones, which have a list of their own."""
        return db.func.coalesce(cls.state, '') != 'ignored'

    @classmethod
    def active(cls):
        """The errors open now, as the lists and counts show them."""
        return db.and_(cls.resolved_at.is_(None), cls.listed())

    @classmethod
    def delivery_due(cls):
        """The active errors with a notification still to deliver, whose wait is over."""
        now = get_utc_now()
        # Longer than any possible wait, apart from a pause: the clock was ahead when it was set
        too_long = db.and_(cls.held_until.is_(None), cls.notify_retry_at > now + LONGEST_WAIT + CLOCK_SLACK)
        return db.and_(cls.active(), cls.notify_pending.is_(True),
                       db.or_(cls.notify_retry_at.is_(None), cls.notify_retry_at <= now, too_long))

    @classmethod
    def active_summary(cls) -> dict:
        """
        For the pages that update themselves: how many active errors there are, without the ignored ones, and a
        signature. It changes when an error appears, is resolved or is ignored, and not when a known one is only seen
        again.
        """
        active, last_id, last_resolved = db.session.query(
            db.func.coalesce(db.func.sum(db.case((cls.active(), 1), else_=0)), 0),
            db.func.max(cls.id),
            db.func.max(cls.resolved_at),
        ).one()
        return {
            'active': int(active),
            'signature': f"{int(active)}-{last_id or 0}-{last_resolved or ''}",
        }


class QueryLog(db.Model):
    """A run of a query: how it went, and what it found."""
    __tablename__ = 'query_logs'

    id = db.Column(db.Integer, primary_key=True)
    query_id = db.Column(db.Integer, db.ForeignKey('monitored_queries.id'), nullable=False)

    executed_at = db.Column(db.DateTime, default=get_utc_now)

    status = db.Column(db.String(20))  # 'success' or 'error': a check that is skipped leaves no log

    # Run statistics
    rows_returned = db.Column(db.Integer, default=0)
    new_errors = db.Column(db.Integer, default=0)
    resolved_errors = db.Column(db.Integer, default=0)
    reminders_sent = db.Column(db.Integer, default=0)
    emails_sent = db.Column(db.Integer, default=0)
    execution_time_ms = db.Column(db.Integer)

    # Error message or notes, if any
    error_message = db.Column(db.Text)

    __table_args__ = (
        # The latest runs of a query (its page, its state)
        db.Index('ix_query_logs_query_time', 'query_id', 'executed_at'),
        # The log page and the cleanup
        db.Index('ix_query_logs_executed_at', 'executed_at'),
    )


class EmailLog(db.Model):
    """An email that was sent, or that could not be."""
    __tablename__ = 'email_logs'

    id = db.Column(db.Integer, primary_key=True)
    query_id = db.Column(db.Integer, db.ForeignKey('monitored_queries.id'))

    sent_at = db.Column(db.DateTime, default=get_utc_now)
    recipients = db.Column(db.Text)
    subject = db.Column(db.String(200))

    # new_errors, reminder, or the kind of an alert, such as monitor_failed
    email_type = db.Column(db.String(20), default='new_errors')

    # Number of errors in the email
    error_count = db.Column(db.Integer, default=0)

    status = db.Column(db.String(20))  # 'sent', 'failed'
    error_message = db.Column(db.Text)

    __table_args__ = (
        # The emails of today (dashboard) and the cleanup
        db.Index('ix_email_logs_sent_at', 'sent_at'),
    )


class NotificationPause(db.Model):
    """The pause of the notifications for planned work, in one row: they are paused while until is in the future."""
    __tablename__ = 'notification_pause'

    id = db.Column(db.Integer, primary_key=True)
    until = db.Column(db.DateTime, nullable=False)


class SchemaMigration(db.Model):
    """A change that has been made to the data of this database, by number (migrations.py)."""
    __tablename__ = 'schema_migrations'

    number = db.Column(db.Integer, primary_key=True, autoincrement=False)
    name = db.Column(db.String(100), nullable=False)
    applied_at = db.Column(db.DateTime, default=get_utc_now)
