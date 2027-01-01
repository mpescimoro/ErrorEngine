"""
Stand-ins for what is outside ErrorEngine (a source, a mail server, a web service, the clock) and for the services that
a check calls. Each is a patch that takes what to return or to raise, such as edges.smtp(side_effect=OSError('down')).
Only this file names the places in the code: when a module moves this file changes, and the tests do not
(tests/test_edges.py makes sure of it).
"""
import io
import json
import sqlite3
from contextlib import contextmanager
from functools import partial
from unittest.mock import patch

import requests
import urllib3
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from errorengine.models import db

# --- Outside ErrorEngine ---

# The rows that a check reads: return_value=read(columns, rows), or side_effect=the error of the source
source = partial(patch, 'errorengine.monitor_service.execute_query_source')
# The same for the test of a query through the API
source_test = partial(patch, 'errorengine.pages.routes.api.test_query_source')
# The ibm_db library, as the AS/400 driver sees it
ibm_db = partial(patch, 'errorengine.sources.db_drivers.as400.ibm_db')
# A mail server: with STARTTLS or no encryption, and with SSL
smtp = partial(patch, 'smtplib.SMTP')
smtp_ssl = partial(patch, 'smtplib.SMTP_SSL')
# HTTP sources, webhooks, Teams and Slack; Telegram and Microsoft Graph
http_request = partial(patch, 'requests.request')
http_post = partial(patch, 'requests.post')
# The addresses a host name resolves to
dns = partial(patch, 'socket.getaddrinfo')
# The time that all of ErrorEngine reads: a class with now(), see helpers.MovingClock
clock = partial(patch, 'errorengine.utils.datetime')

# --- The services that a check, the scheduler or the API calls ---

# The notification emails of a check, and those about ErrorEngine itself, such as a query that keeps failing
emails = partial(patch, 'errorengine.monitor_service.email_service.send_error_notification')
system_emails = partial(patch, 'errorengine.monitor_service.email_service.send_system_notification')
# An email, written and handed to the mail server or to Microsoft 365
email_delivery = partial(patch, 'errorengine.notifications.email_service.EmailService._deliver')
# The largest file of rows attached to an email, in bytes
csv_attachment_limit = partial(patch, 'errorengine.notifications.email_service.CSV_MAX_BYTES')
# What goes to one channel, which answers with a channels.base.Sent; and the messages about ErrorEngine itself
channel_send = partial(patch, 'errorengine.monitor_service.notification_service.send_to_channel')
channel_system_message = partial(patch, 'errorengine.monitor_service.notification_service.send_system_message')
# The check of a query, as the scheduler and the API start it
checks = partial(patch, 'errorengine.monitor_service.monitor_service.check_query')
# What the scheduler says about itself
scheduler_status = partial(patch, 'errorengine.scheduler.get_scheduler_status')
# The errors counted day by day for Statistics
errors_per_day = partial(patch, 'errorengine.pages.routes.api.errors_per_local_day')


def answer(body=b'', status=200, reason=None, url=None, **headers):
    """
    The answer of a web server, read once and a piece at a time, as from the network: bytes, or an object that becomes
    JSON.
    """
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    response = requests.Response()
    response.status_code, response.reason, response.url = status, reason, url
    response.headers.update({name.replace('_', '-'): value for name, value in headers.items()})
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    response.raw = urllib3.HTTPResponse(io.BytesIO(data), headers=dict(response.headers), status=status,
                                        preload_content=False)
    return response


@contextmanager
def full_disk(*statements):
    """The internal database behaves as with a full disk: SQLite refuses the statements that start like this."""
    def refuse(connection, cursor, statement, parameters, context, many):
        if statement.startswith(statements):
            raise OperationalError(statement, parameters, sqlite3.OperationalError('database or disk is full'))
    engine = db.engine
    event.listen(engine, 'before_cursor_execute', refuse)
    try:
        yield
    finally:
        event.remove(engine, 'before_cursor_execute', refuse)
