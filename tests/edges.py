"""
Stand-ins for what is outside ErrorEngine (a source, a mail server, a web service, the clock) and for the services
a check calls. Each is a patch, told what to return or raise; the places in the code are named only here, so a
moved module changes this file, not the tests (tests/test_edges.py keeps it so).
"""
import io
import json
import sqlite3
from contextlib import contextmanager
from unittest.mock import patch

import requests
import urllib3
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

NOTIFICATIONS = 'errorengine.notifications.notification_service.notification_service'


# --- Outside ErrorEngine ---

def source(*args, **kwargs):
    """The rows a check reads: return_value=read(columns, rows), or side_effect=the error of the source."""
    return patch('errorengine.monitor_service.execute_query_source', *args, **kwargs)


def source_test(*args, **kwargs):
    """The test of a source asked through the API."""
    return patch('errorengine.pages.routes.api.test_query_source', *args, **kwargs)


def database_open(*args, **kwargs):
    """A connection that a driver opens to a database."""
    return patch('errorengine.sources.db_drivers.base.DatabaseDriver.open', *args, **kwargs)


def database_query(*args, **kwargs):
    """A query that a connection runs on its database."""
    return patch('errorengine.models.DatabaseConnection.execute_query', *args, **kwargs)


def ibm_db(*args, **kwargs):
    """The ibm_db library, as the AS/400 driver sees it."""
    return patch('errorengine.sources.db_drivers.as400.ibm_db', *args, **kwargs)


def smtp(*args, **kwargs):
    """A mail server reached with SMTP (STARTTLS or none)."""
    return patch('smtplib.SMTP', *args, **kwargs)


def smtp_ssl(*args, **kwargs):
    """A mail server reached with SMTP over SSL."""
    return patch('smtplib.SMTP_SSL', *args, **kwargs)


def http_request(*args, **kwargs):
    """An HTTP request with its method: HTTP sources and webhooks."""
    return patch('requests.request', *args, **kwargs)


def http_post(*args, **kwargs):
    """An HTTP POST: Teams, Slack, Telegram and Microsoft Graph."""
    return patch('requests.post', *args, **kwargs)


def answer(body=b'', status=200, reason=None, url=None, **headers):
    """What a web server answers, read once and a piece at a time as from the network: bytes, or what becomes JSON."""
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    response = requests.Response()
    response.status_code, response.reason, response.url = status, reason, url
    response.headers.update({name.replace('_', '-'): value for name, value in headers.items()})
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    response.raw = urllib3.HTTPResponse(io.BytesIO(data), headers=dict(response.headers), status=status,
                                        preload_content=False)
    return response


def dns(*args, **kwargs):
    """The addresses a host name resolves to."""
    return patch('socket.getaddrinfo', *args, **kwargs)


@contextmanager
def full_disk(*statements):
    """The disk of the internal database fills up: SQLite refuses the statements that start so."""
    from errorengine.models import db

    def refuse(connection, cursor, statement, parameters, context, many):
        if statement.startswith(statements):
            raise OperationalError(statement, parameters, sqlite3.OperationalError('database or disk is full'))
    engine = db.engine
    event.listen(engine, 'before_cursor_execute', refuse)
    try:
        yield
    finally:
        event.remove(engine, 'before_cursor_execute', refuse)


def clock(*args, **kwargs):
    """The time everything in ErrorEngine reads: clock(a class with now())."""
    return patch('errorengine.utils.datetime', *args, **kwargs)


def check_time(*args, **kwargs):
    """The time a check reads, and only a check: return_value=the time."""
    return patch('errorengine.monitor_service.get_utc_now', *args, **kwargs)


# --- The services a check, the scheduler or the API calls ---

def emails(*args, **kwargs):
    """The notification emails a check sends; return_value or side_effect says how each went."""
    return patch('errorengine.monitor_service.email_service.send_error_notification', *args, **kwargs)


def system_emails(*args, **kwargs):
    """The emails about ErrorEngine itself (a query that keeps failing) a check sends."""
    return patch('errorengine.monitor_service.email_service.send_system_notification', *args, **kwargs)


def email_delivery(*args, **kwargs):
    """An email, once written, handed to the mail server or to Microsoft 365."""
    return patch('errorengine.notifications.email_service.EmailService._deliver', *args, **kwargs)


def email_test(*args, **kwargs):
    """The test email asked from Settings."""
    return patch('errorengine.notifications.email_service.email_service.test_email', *args, **kwargs)


def csv_attachment_limit(*args, **kwargs):
    """The largest file of rows attached to an email, in bytes."""
    return patch('errorengine.notifications.email_service.CSV_MAX_BYTES', *args, **kwargs)


def channel_send(*args, **kwargs):
    """What one channel is sent: a stand-in answers as the send does, with a channels.base.Sent."""
    return patch(f'{NOTIFICATIONS}.send_to_channel', *args, **kwargs)


def channels_send(*args, **kwargs):
    """What the channels of a query are sent."""
    return patch(f'{NOTIFICATIONS}.send_to_all_channels', *args, **kwargs)


def channel_system_message(*args, **kwargs):
    """The messages about ErrorEngine itself sent to the channels."""
    return patch(f'{NOTIFICATIONS}.send_system_message', *args, **kwargs)


def checks(*args, **kwargs):
    """The check of a query, as the scheduler and the API start it."""
    return patch('errorengine.monitor_service.monitor_service.check_query', *args, **kwargs)


def scheduler_status(*args, **kwargs):
    """What the scheduler says of itself."""
    return patch('errorengine.scheduler.get_scheduler_status', *args, **kwargs)


def errors_per_day(*args, **kwargs):
    """The errors counted day by day for Statistics."""
    return patch('errorengine.pages.routes.api.errors_per_local_day', *args, **kwargs)
