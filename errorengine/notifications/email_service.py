"""
Email delivery: any SMTP server (with or without login) or Microsoft 365 through
Microsoft Graph. With neither configured, email is off and the notifications go
only to the channels.
Supports conditional routing and reminders.
"""
import base64
import csv
import io
import logging
import re
import smtplib
import ssl
import threading
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from email import charset, encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid, parseaddr
from html import escape
from urllib.parse import quote

import requests
from flask import current_app
from jinja2.sandbox import ImmutableSandboxedEnvironment

from errorengine import EMAIL_TEMPLATES
from errorengine.models import db, DEFAULT_SUBJECT, EmailLog
from errorengine.utils import first_line, format_local, format_local_now, page_link, redact_secrets

logger = logging.getLogger(__name__)

# Names allowed for file templates: {name} is name.html in EMAIL_TEMPLATES
TEMPLATE_NAME_RE = re.compile(r'^[A-Za-z0-9_-]+$')

EMAIL_OFF_MESSAGE = 'Email is off: set MAIL_SERVER, or the Microsoft 365 settings, in .env'
SECURITY_LABELS = {'starttls': 'STARTTLS', 'ssl': 'SSL/TLS', 'none': 'no encryption'}

SUBJECT_PLACEHOLDERS = ('query_name', 'error_count')
_SUBJECT_FIELD_RE = re.compile(r'\{([^{}]*)\}')

# The SMTP connection shared by the emails of a check (see EmailService.batch), per thread
_batch = threading.local()

# The largest CSV attached: Microsoft 365 takes emails up to 4 MB, and an attachment grows by a third on the way
CSV_MAX_BYTES = 2 * 1024 * 1024
# The longest text of a value in an email: with a few whole files in the rows, mail servers would refuse it. The CSV
# and the pages have the whole value
VALUE_MAX_CHARS = 2000
# The text of the emails, in short lines whatever it holds: a line of more than 998 characters is refused
EMAIL_TEXT = charset.Charset('utf-8')
EMAIL_TEXT.body_encoding = charset.QP
# A text that starts so is a formula for spreadsheet programs, which would run it when the file is opened
FORMULA_START = ('=', '+', '-', '@', '\t', '\r')
# The same inside a text, after what separates the values for a program set for another separator than the file's
FORMULA_INSIDE = {separator: re.compile(rf'(?<=[{others}\t\r\n])(?=[=+@-])') for separator, others in (',;', ';,')}
# A decimal number as the saved data has it, 1.500 or -0.25
DECIMAL = re.compile(r'-?\d+\.\d+')


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def csv_cell(value, separator: str = ',') -> str:
    """
    A value for the CSV: empty for none, a quote in front of a text that would be run as a formula. With ; the
    decimal numbers get the comma: Excel set for a comma decimal separator reads 1.500 as 1500, 1.5 as a text.
    """
    if value is None:
        return ''
    text = str(value)
    if separator == ';' and DECIMAL.fullmatch(text):
        return text.replace('.', ',')
    if isinstance(value, str) and not _is_number(text):
        text = FORMULA_INSIDE[separator].sub("'", text)
        if text.startswith(FORMULA_START):
            return "'" + text
    return text


def errors_csv(errors: list, columns: list, separator: str) -> bytes:
    """The errors as a CSV file, in UTF-8 with the mark that tells Excel so (the accents stay right)."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=separator)
    writer.writerow([csv_cell(column, separator) for column in columns])
    writer.writerows([csv_cell(row.get(column), separator) for column in columns] for row in errors)
    return out.getvalue().encode('utf-8-sig')


def attachment_name(query_name: str) -> str:
    """The name of the CSV, from that of the query, in the characters that every mail program keeps (à as a)."""
    plain = unicodedata.normalize('NFKD', query_name).encode('ascii', 'ignore').decode('ascii')
    return (re.sub(r'[^A-Za-z0-9_]+', '-', plain).strip('-') or 'errors') + '.csv'


def notification_text(query, errors: list, listed: list, columns: list, email_type: str, attachment) -> str:
    """The plain-text part, for mail programs that show only text: the rows of the HTML, one line each."""
    reminder = email_type == 'reminder'
    lines = [f"{'[REMINDER] ' if reminder else ''}Errors detected - {query.name}", '',
             f"Query: {query.name}",
             f"Description: {query.description or 'N/A'}",
             f"Check time: {format_local_now()}",
             f"{'Errors still active (REMINDER)' if reminder else 'New errors'}: {len(errors)}", '']
    if reminder:
        lines += ['⚠️ This is a reminder - these errors have not been resolved yet.', '']
    link = page_link(query, errors=True)
    if link:
        lines += [f'Open in ErrorEngine: {link}', '']
    lines += [' | '.join(f"{column}: {'—' if row.get(column) is None else row.get(column)}" for column in columns)
              for row in listed]
    not_listed = len(errors) - len(listed)
    if not_listed and attachment:
        lines += ['', f"+ {not_listed} more not listed here: all {len(errors)} are in the attached file "
                      f"{attachment[0]}, and on the dashboard."]
    elif not_listed:
        lines += ['', f"+ {not_listed} more not listed here, too many for an attachment: "
                      "the dashboard shows them all."]
    return '\n'.join(lines) + '\n'


def format_subject(subject: str, **values) -> str:
    """
    Replaces {query_name} and {error_count}, also with a format such as {error_count:03d}.
    Anything else between braces is sent as written: a typo must not block the email.
    """
    def replace(match):
        name, _, spec = match.group(1).partition(':')
        if name not in values:
            return match.group(0)
        try:
            return format(values[name], spec)
        except (TypeError, ValueError):
            return str(values[name])
    return _SUBJECT_FIELD_RE.sub(replace, subject or '')


def unknown_subject_placeholders(subject) -> list:
    """The {...} of a subject that are not placeholders, so they would be sent as written."""
    return [m.group(0) for m in _SUBJECT_FIELD_RE.finditer(subject or '')
            if m.group(1).partition(':')[0] not in SUBJECT_PLACEHOLDERS]


def subject_warning(subject):
    """What to tell whoever writes a subject with {...} that are not placeholders; None if there are none."""
    unknown = unknown_subject_placeholders(subject)
    if not unknown:
        return None
    return (f"The email subject contains {', '.join(unknown)}: only {{query_name}} and {{error_count}} "
            "are replaced, the rest is sent as written.")


def refusals(refused: dict) -> dict:
    """{address: '550 5.1.1 User unknown'} from what smtplib's sendmail returns for the refused ones."""
    # A reply can span several lines: one line here, as it goes into the log
    return {address: ' '.join(f"{code} {reply.decode(errors='replace')}".split())
            for address, (code, reply) in (refused or {}).items()}


def refusal_text(refused: dict):
    """'Refused by the mail server: address: reason; ...', or None when nobody was refused."""
    if not refused:
        return None
    return 'Refused by the mail server: ' + '; '.join(f"{a}: {reason}" for a, reason in refused.items())


def notification_subject(query, error_count: int, email_type: str = 'new_errors') -> str:
    """The query's subject (the default one when empty), with [REMINDER] in front of reminders."""
    # An empty field means the default subject, the one the form shows as a hint
    subject = query.email_subject or DEFAULT_SUBJECT
    if email_type == 'reminder' and 'REMINDER' not in subject.upper():
        subject = '[REMINDER] ' + subject
    return format_subject(subject, query_name=query.name, error_count=error_count)


def cut_values(rows: list) -> list:
    """The rows with their longest texts cut to VALUE_MAX_CHARS."""
    return [{column: value[:VALUE_MAX_CHARS] + '…' if isinstance(value, str) and len(value) > VALUE_MAX_CHARS
             else value for column, value in row.items()} for row in rows]


class EmailUnavailable(Exception):
    """The email service does not answer or refuses the sign-in: no email can go out now."""


class EmailOff(Exception):
    """Neither an SMTP server nor Microsoft 365 is configured."""


class RecipientsRefused(Exception):
    """The SMTP server refused every address of the email; refused: {address: reason}."""

    def __init__(self, refused: dict):
        super().__init__(refusal_text(refused))
        self.refused = refused


# Email templates can also be written in the query form: they run in a
# sandbox, with no access to Python objects, configuration or server files
_email_env = ImmutableSandboxedEnvironment(autoescape=True)
_email_env.filters['localtime'] = format_local


def render_email_template(template: str, **context) -> str:
    """Renders an email template in the sandbox."""
    return _email_env.from_string(template).render(**context)


def load_email_template(template_name=None, strict=False):
    """
    Content of <template_name>.html in EMAIL_TEMPLATES (default.html when None). A name that
    cannot be used gives the default template, or raises ValueError with strict.
    """
    if template_name is None:
        template_name = 'default'

    if not TEMPLATE_NAME_RE.match(template_name):
        # No paths: only files in EMAIL_TEMPLATES
        if strict:
            raise ValueError(f"{{{template_name}}} is not a template name: letters, digits, - and _ only")
        logger.warning(f"Invalid email template name: {template_name!r}, using the default")
        template_name = 'default'

    template_path = EMAIL_TEMPLATES / f'{template_name}.html'

    try:
        return template_path.read_text(encoding='utf-8')
    except FileNotFoundError:
        if strict:
            raise ValueError(f"errorengine/pages/templates/email/{template_name}.html not found") from None
        logger.warning(f"Email template not found: {template_path}")
        if template_name != 'default':
            logger.info("Falling back to the default template")
            return load_email_template('default')
        # Inline fallback if the default is missing too
    return """
<table cellpadding="5" cellspacing="0" border="1" style="border-collapse:collapse;font-family:Arial;font-size:12px;">
<tr style="background:#0f766e;color:#fff;">
    <th colspan="{{ columns|length }}" align="left">{{ query_name }}</th>
</tr>
<tr>
    <td colspan="{{ columns|length }}">
        {{ check_time|localtime('%d/%m/%Y %H:%M:%S') }} · Errors: {{ error_count }}
    </td>
</tr>
<tr>{% for c in columns %}<th>{{ c }}</th>{% endfor %}</tr>
{% for e in errors %}
<tr>{% for c in columns %}<td>{{ e[c] or '' }}</td>{% endfor %}</tr>
{% endfor %}
</table>
"""


def resolve_template(template_field, strict=False):
    """
    Template of a query's email_template field: empty → default.html,
    {name} → name.html in EMAIL_TEMPLATES, anything else is the HTML itself.
    """
    if not template_field or not template_field.strip():
        return load_email_template('default')

    template_field = template_field.strip()

    if template_field.startswith('{') and template_field.endswith('}'):
        template_name = template_field[1:-1].strip()
        # {{ ... }}, {% ... %} and {# ... #} are Jinja: HTML that starts and ends with code, not a name
        if not template_name.startswith(('{', '%', '#')):
            return load_email_template(template_name or 'default', strict)

    return template_field


def _json(response) -> dict:
    """Body of an HTTP answer as a dict ({} when it is not JSON)."""
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class GraphMailer:
    """
    Microsoft 365 through Microsoft Graph, with an app registered in Entra ID that has
    the Mail.Send application permission (client credentials: no user signs in).
    Needs neither SMTP AUTH nor a password of the mailbox.
    """

    TOKEN_URL = 'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token'
    SEND_URL = 'https://graph.microsoft.com/v1.0/users/{sender}/sendMail'

    def __init__(self):
        # Queries run in parallel: one token at a time, reused until shortly before it expires
        self._lock = threading.Lock()
        self._token = None
        self._token_for = None
        self._expires_at = 0.0

    def _access_token(self, tenant, client_id, secret, timeout, renew=False):
        key = (tenant, client_id, secret)
        with self._lock:
            if not renew and self._token and self._token_for == key and time.monotonic() < self._expires_at:
                return self._token
            try:
                response = requests.post(
                    self.TOKEN_URL.format(tenant=quote(tenant, safe='')),
                    data={'grant_type': 'client_credentials', 'client_id': client_id,
                          'client_secret': secret, 'scope': 'https://graph.microsoft.com/.default'},
                    timeout=timeout)
            except requests.RequestException as e:
                raise EmailUnavailable(f"Microsoft 365 sign-in: {redact_secrets(str(e))}") from e
            data = _json(response)
            if response.status_code != 200 or not data.get('access_token'):
                # e.g. "AADSTS7000215: Invalid client secret provided..." (first line only)
                detail = str(data.get('error_description') or data.get('error') or f'HTTP {response.status_code}')
                raise EmailUnavailable(f"Microsoft 365 sign-in failed: {detail.splitlines()[0]}")
            self._token, self._token_for = data['access_token'], key
            self._expires_at = time.monotonic() + max(int(data.get('expires_in') or 3600) - 300, 60)
            return self._token

    @staticmethod
    def status(config, sender: str) -> dict:
        return {'method': 'Microsoft 365 (Graph)', 'server': 'graph.microsoft.com', 'security': 'HTTPS',
                'login': 'app ' + config['M365_CLIENT_ID'], 'sender': sender}

    def send(self, config, sender: str, recipients: list, subject: str, html: str, text: str = None,
             attachment=None) -> dict:
        """
        Sends one email in HTML, with attachment (name, bytes) if any; raises EmailUnavailable when none can go
        out now. Refuses no address here: Microsoft 365 says it later, in an email to the sender.
        """
        timeout = config['MAIL_TIMEOUT_SECONDS']
        credentials = (config['M365_TENANT_ID'], config['M365_CLIENT_ID'], config['M365_CLIENT_SECRET'], timeout)
        payload = {'message': {
            'subject': subject,
            'body': {'contentType': 'HTML', 'content': html},
            'toRecipients': [{'emailAddress': {'address': address}} for address in recipients],
        }}
        if attachment:
            payload['message']['attachments'] = [{
                '@odata.type': '#microsoft.graph.fileAttachment', 'name': attachment[0], 'contentType': 'text/csv',
                'contentBytes': base64.b64encode(attachment[1]).decode('ascii')}]
        url = self.SEND_URL.format(sender=quote(sender, safe='@'))
        for attempt in (1, 2):
            token = self._access_token(*credentials, renew=attempt == 2)
            try:
                response = requests.post(url, json=payload, timeout=timeout,
                                         headers={'Authorization': f'Bearer {token}'})
            except requests.RequestException as e:
                raise EmailUnavailable(f"Microsoft 365: {redact_secrets(str(e))}") from e
            if response.status_code == 202:
                return {}
            if response.status_code != 401:
                break
            # 401: token expired or revoked, one more try with a new one

        error = _json(response).get('error') or {}
        detail = f"HTTP {response.status_code}"
        if isinstance(error, dict):
            detail += ''.join(part for part in (f" {error.get('code')}" if error.get('code') else '',
                                                f": {error.get('message')}" if error.get('message') else ''))
        if response.status_code in (400, 413):
            # This email only, e.g. an invalid recipient address or a message too large
            raise RuntimeError(f"Microsoft 365 refused the email: {detail}")
        # Permission missing (403), unknown sender mailbox (404), throttling (429), outage (5xx)
        raise EmailUnavailable(f"Microsoft 365: {detail}")


class SmtpMailer:
    """
    An SMTP server. Inside a batch the emails of a check share one connection, opened at the first one; elsewhere
    each email has its own.
    """

    @staticmethod
    def status(config, sender: str) -> dict:
        security = (config.get('MAIL_SECURITY') or 'starttls').lower()
        return {'method': 'SMTP', 'server': f"{config['MAIL_SERVER']}:{config['MAIL_PORT']}",
                'security': SECURITY_LABELS.get(security, security),
                'login': config.get('MAIL_USERNAME') or 'none (relay)', 'sender': sender}

    def send(self, config, sender: str, recipients: list, subject: str, html: str, text: str = None,
             attachment=None) -> dict:
        """
        Sends one email, with the text beside the HTML and the attachment (name, bytes) if any. Raises
        EmailUnavailable (nothing can go out now) or RecipientsRefused (every address refused); returns the
        addresses the server refused while it took the others: {address: reason}.
        """
        message = self._message(sender, recipients, subject, html, text, attachment)
        if not getattr(_batch, 'active', False):
            # A single email: its own connection, always closed, even on errors
            server = self.connect(config)
            try:
                return self._sendmail(server, sender, recipients, message)
            finally:
                self.close(server)

        if _batch.server is None:
            _batch.server = self.connect(config)
        try:
            return self._sendmail(_batch.server, sender, recipients, message)
        except Exception:
            # The connection may be broken: the next email of the check opens a new one
            server, _batch.server = _batch.server, None
            self.close(server)
            raise

    @staticmethod
    def _message(sender: str, recipients: list, subject: str, html: str, text: str = None, attachment=None):
        body = MIMEMultipart('alternative')
        if text:
            body.attach(MIMEText(text, 'plain', EMAIL_TEXT))
        body.attach(MIMEText(html, 'html', EMAIL_TEXT))
        message = body
        if attachment:
            message = MIMEMultipart('mixed')
            message.attach(body)
            csv_part = MIMEBase('text', 'csv', charset='utf-8')
            csv_part.set_payload(attachment[1])
            encoders.encode_base64(csv_part)
            csv_part.add_header('Content-Disposition', 'attachment', filename=attachment[0])
            message.attach(csv_part)
        message['Subject'] = subject
        message['From'] = sender
        message['To'] = ', '.join(recipients)
        # Not every server adds them, and spam filters count emails without them against the sender
        message['Date'] = formatdate(localtime=True)
        message['Message-ID'] = make_msgid(domain=parseaddr(sender)[1].rpartition('@')[2] or None)
        return message

    @staticmethod
    def _tls_context(config):
        """
        TLS that checks the server certificate and name (smtplib does not do it by
        itself). MAIL_CA_FILE: the CA, or the certificate, of an internal SMTP server.
        """
        ca_file = config.get('MAIL_CA_FILE') or None
        context = ssl.create_default_context(cafile=ca_file)
        if ca_file:
            # Python 3.13's strict RFC 5280 checks refuse many internal CAs ("Missing Authority
            # Key Identifier"): this CA is trusted as it is, chain and name are still checked
            context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        return context

    def connect(self, config):
        """
        Connects to the SMTP server (with a timeout: a server that does not answer does
        not block the checks) and signs in when MAIL_USERNAME is set.
        """
        timeout = config['MAIL_TIMEOUT_SECONDS']
        security = (config.get('MAIL_SECURITY') or 'starttls').lower()
        username = config.get('MAIL_USERNAME') or ''
        server = None
        try:
            if security not in SECURITY_LABELS:
                raise ValueError(f"MAIL_SECURITY must be starttls, ssl or none, not '{security}'")
            if security == 'none' and username:
                raise ValueError("MAIL_SECURITY=none would send the password unencrypted: use starttls "
                                 "or ssl, or leave MAIL_USERNAME empty for a relay without login")
            if security == 'ssl':
                server = smtplib.SMTP_SSL(config['MAIL_SERVER'], config['MAIL_PORT'], timeout=timeout,
                                          context=self._tls_context(config))
            else:
                server = smtplib.SMTP(config['MAIL_SERVER'], config['MAIL_PORT'], timeout=timeout)
                if security == 'starttls':
                    try:
                        server.starttls(context=self._tls_context(config))
                    except smtplib.SMTPNotSupportedError:
                        raise ValueError("The server does not support STARTTLS: MAIL_SECURITY=ssl if it "
                                         "uses SSL (usually port 465), or MAIL_SECURITY=none for a relay "
                                         "without encryption, only without login") from None
            if username:
                server.login(username, config.get('MAIL_PASSWORD') or '')
            return server
        except Exception as e:
            if server is not None:
                server.close()
            # Whoever sends the email reports the error, with the rest of its outcome
            logger.debug(f"SMTP connection error: {e}")
            raise EmailUnavailable(str(e)) from e

    @staticmethod
    def _sendmail(server, sender: str, recipients: list, message) -> dict:
        """sendmail, with the refused addresses in words: returned when some got it, raised when none did."""
        try:
            return refusals(server.sendmail(sender, recipients, message.as_string()))
        except smtplib.SMTPRecipientsRefused as e:
            raise RecipientsRefused(refusals(e.recipients)) from None

    @staticmethod
    def close(server):
        try:
            server.quit()
        except Exception:
            server.close()


graph_mailer = GraphMailer()
smtp_mailer = SmtpMailer()
# The mailer of each method that _method_for chooses
MAILERS = {'microsoft365': graph_mailer, 'smtp': smtp_mailer}


class EmailService:
    """Sends notification emails."""

    def init_app(self, app):
        """Says in the log, at startup, when the settings leave email off or incomplete."""
        cfg = app.config
        m365 = [name for name in ('M365_TENANT_ID', 'M365_CLIENT_ID', 'M365_CLIENT_SECRET') if cfg.get(name)]
        if m365 and len(m365) < 3:
            logger.warning("Microsoft 365: M365_TENANT_ID, M365_CLIENT_ID and M365_CLIENT_SECRET are all "
                           "needed; until then emails go through MAIL_SERVER, if it is set")
        if self._method_for(cfg) is None and not cfg.get('TESTING'):
            logger.warning("Email is off (MAIL_SERVER is empty): notifications go only to the channels")

    @staticmethod
    def _method_for(config):
        if config.get('M365_TENANT_ID') and config.get('M365_CLIENT_ID') and config.get('M365_CLIENT_SECRET'):
            return 'microsoft365'
        if config.get('MAIL_SERVER'):
            return 'smtp'
        return None

    def method(self):
        """'microsoft365', 'smtp' or None when email is off."""
        return self._method_for(current_app.config)

    def is_enabled(self) -> bool:
        return self.method() is not None

    @staticmethod
    def sender() -> str:
        """Address the emails are sent from."""
        cfg = current_app.config
        return cfg.get('MAIL_DEFAULT_SENDER') or cfg.get('MAIL_USERNAME') or ''

    def mailer(self):
        """The mailer of the configured method; None when email is off."""
        return MAILERS.get(self.method())

    def status(self):
        """How emails go out, for the Settings page (never passwords or secrets); None when off."""
        mailer = self.mailer()
        return mailer.status(current_app.config, self.sender()) if mailer else None

    def _deliver(self, recipients: list, subject: str, html: str, text: str = None, attachment=None) -> dict:
        """
        Sends one email with the configured method, with attachment (name, bytes) if any. Raises EmailOff,
        EmailUnavailable (nothing can go out now), RecipientsRefused (every address refused) or another error
        for this email only. Returns the addresses refused while the others got it: {address: reason}.
        """
        mailer = self.mailer()
        if mailer is None:
            raise EmailOff(EMAIL_OFF_MESSAGE)
        sender = self.sender()
        if not sender:
            raise EmailUnavailable('MAIL_DEFAULT_SENDER is missing: the address the emails are sent from')
        return mailer.send(current_app.config, sender, recipients, subject, html, text, attachment)

    @contextmanager
    def batch(self):
        """
        One SMTP connection for the emails sent inside the block (a check sends one per
        recipient, or per error): opened at the first email, closed at the end.
        """
        if getattr(_batch, 'active', False):
            yield
            return
        _batch.active, _batch.server = True, None
        try:
            yield
        finally:
            server, _batch.server, _batch.active = _batch.server, None, False
            if server is not None:
                smtp_mailer.close(server)

    def render_notification(self, query, errors: list, columns: list, email_type: str = 'new_errors',
                            strict: bool = False) -> tuple:
        """
        HTML, plain text and attachment of a notification email. A custom template that cannot be used
        gives way to the default one, so the notification still goes out; strict raises instead.
        Past EMAIL_MAX_ROWS errors the email lists the first ones, says how many more there are and attaches them
        all as CSV, (name, bytes), as when it cuts a long value; None when it has them all whole, or the file would
        be too large.
        """
        limit = current_app.config['EMAIL_MAX_ROWS']
        listed = cut_values(errors[:limit] if limit else errors)
        attachment = None
        if listed != errors:
            data = errors_csv(errors, columns, current_app.config['CSV_SEPARATOR'])
            if len(data) <= CSV_MAX_BYTES:
                attachment = (attachment_name(query.name), data)
        context = dict(
            query_name=query.name,
            query_description=query.description,
            check_time=datetime.now(timezone.utc),
            error_count=len(errors),
            errors=listed,
            errors_not_listed=len(errors) - len(listed),
            attachment=attachment[0] if attachment else '',
            columns=columns,
            email_type=email_type,
            link=page_link(query, errors=True)
        )
        try:
            html_content = render_email_template(resolve_template(query.email_template, strict), **context)
        except Exception as template_error:
            if strict:
                raise
            logger.warning(f"Email template not usable for {query.name} ({template_error}): using the default")
            html_content = render_email_template(load_email_template('default'), **context)

        return html_content, notification_text(query, errors, listed, columns, email_type, attachment), attachment

    def send_error_notification(self, query, errors: list, columns: list, recipients: list,
                                email_type: str = 'new_errors', quiet: bool = False) -> dict:
        """
        Notification email for these errors to these recipients. email_type: 'new_errors' or 'reminder'.
        quiet: the caller writes the outcome in the log, one line for all the emails of a delivery attempt.
        Returns {'success', 'message', 'recipients', 'refused'} (plus 'email_off' / 'email_unavailable' / 'try_later'):
        'refused' {address: reason} are the addresses the server refused, 'recipients' when sent those who got it.
        """
        if not recipients:
            return {'success': False, 'message': 'No recipients configured', 'recipients': []}
        if not errors:
            return {'success': True, 'message': 'No errors to notify', 'recipients': []}
        if not self.is_enabled():
            # Not a failure to record: there is no way to send emails
            return {'success': False, 'message': EMAIL_OFF_MESSAGE, 'recipients': recipients, 'email_off': True}

        subject = notification_subject(query, len(errors), email_type)
        failure = None
        try:
            html_content, plain_text, attachment = self.render_notification(query, errors, columns, email_type)
            refused = self._deliver(recipients, subject, html_content, plain_text, attachment=attachment)
        except Exception as e:
            failure = e
            refused = e.refused if isinstance(e, RecipientsRefused) else {}
        message = redact_secrets(str(failure)) if failure else None
        db.session.add(EmailLog(query_id=query.id, recipients=', '.join(recipients), subject=subject,
                                error_count=len(errors), email_type=email_type, status='failed' if failure else 'sent',
                                error_message=message if failure else refusal_text(refused)))
        db.session.commit()

        if failure:
            if not quiet:
                logger.error(f"Error sending email for {query.name}: {message}")
            return {'success': False, 'message': message, 'recipients': recipients, 'refused': refused,
                    # Email service unreachable: no point trying the other emails of this round
                    'email_unavailable': isinstance(failure, EmailUnavailable),
                    # 4xx: the server does not take this email now, and says so
                    'try_later': isinstance(failure, smtplib.SMTPResponseException) and failure.smtp_code < 500}
        reached = [r for r in recipients if r not in refused]
        if not quiet:
            logger.log(logging.WARNING if refused else logging.INFO,
                       f"Email {email_type} sent for {query.name} to {len(reached)} recipients"
                       + (f"; {refusal_text(refused)}" if refused else ""))
        return {'success': True, 'message': f'Email sent to {len(reached)} recipients', 'recipients': reached,
                'refused': refused}

    def send_sample(self, query, errors: list, columns: list, recipients: list) -> dict:
        """
        The notification email of a query as its form is now, with sample rows: "[Sample]" in
        front of the subject, and not in the email log. A template that cannot be used is
        reported instead of replaced. Returns {'success', 'message'}, plus 'warning'.
        """
        if not self.is_enabled():
            return {'success': False, 'message': EMAIL_OFF_MESSAGE}
        try:
            html_content, plain_text, attachment = self.render_notification(query, errors, columns, strict=True)
        except Exception as e:
            message = (f"The email template cannot be used: {str(e).rstrip('.')}. "
                       "Until it is fixed, the notifications go out with the default template.")
            return {'success': False, 'message': message}
        try:
            refused = self._deliver(recipients, '[Sample] ' + notification_subject(query, len(errors)),
                                    html_content, plain_text, attachment=attachment)
        except Exception as e:
            return {'success': False, 'message': redact_secrets(str(e))}
        reached = [r for r in recipients if r not in refused]
        result = {'success': True, 'message': f"Sample email sent to {', '.join(reached)}"}
        warnings = [w for w in (refusal_text(refused), subject_warning(query.email_subject)) if w]
        if warnings:
            result['warning'] = ' '.join(w.rstrip('.') + '.' for w in warnings)
        return result

    def send_system_notification(self, recipients: list, subject: str, title: str,
                                 lines: list, query, email_type: str) -> dict:
        """
        ErrorEngine service email about a query (failing, or recovered) or about ErrorEngine itself (query.id
        None), with fixed text: it does not use the queries' custom templates.
        """
        if not recipients:
            return {'success': False, 'message': 'No recipients configured', 'recipients': []}
        if not self.is_enabled():
            return {'success': False, 'message': EMAIL_OFF_MESSAGE, 'recipients': recipients, 'email_off': True}

        link = page_link(query)
        html_lines = ''.join(
            f'<p style="margin:0 0 10px 0;">{escape(line)}</p>' for line in lines)
        if link:
            html_lines += f'<p><a href="{escape(link)}" style="color:#0f766e;">Open in ErrorEngine</a></p>'
        html_content = (
            '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#333;">'
            f'<div style="padding:14px 18px;background:#0f766e;color:#fff;font-size:16px;font-weight:bold;">'
            f'{escape(title)}</div><div style="padding:16px 18px;">{html_lines}</div></div>'
        )
        text = '\n\n'.join([title, *lines, *([f'Open in ErrorEngine: {link}'] if link else [])])
        try:
            refused = self._deliver(recipients, subject, html_content, text)
            error = refusal_text(refused)
            if error:
                logger.warning(f"Service email '{subject}': {error}")
            status = 'sent'
            result = {'success': True, 'message': 'Sent', 'recipients': [r for r in recipients if r not in refused]}
        except Exception as e:
            error = redact_secrets(str(e))
            logger.error(f"Error sending service email '{subject}': {error}")
            status = 'failed'
            result = {'success': False, 'message': error, 'recipients': recipients}

        db.session.add(EmailLog(
            query_id=query.id,
            recipients=', '.join(recipients),
            subject=subject[:200],
            error_count=0,
            email_type=email_type,
            status=status,
            error_message=error
        ))
        try:
            db.session.commit()
        except Exception as e:
            # As on a full disk, which may be what the email says: it has gone out all the same
            db.session.rollback()
            logger.error(f"Service email '{subject}' not saved in the email log: {first_line(e)}")
        return result

    def test_email(self, recipient: str) -> dict:
        """Sends a test email; returns {'success', 'message'}."""
        status = self.status()
        if status is None:
            return {'success': False, 'message': EMAIL_OFF_MESSAGE}
        html = """
            <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
                <h2 style="color: #0f766e;">Email test successful</h2>
                <p>The email configuration of ErrorEngine works.</p>
                <hr style="border: none; border-top: 1px solid #ddd; margin: 20px 0;">
                <p style="color: #666; font-size: 12px;">
                    <strong>Sent through:</strong> {method}, {server} ({security})<br>
                    <strong>Test date:</strong> {date}
                </p>
            </body>
            </html>
            """.format(method=escape(status['method']), server=escape(status['server']),
                       security=escape(status['security']), date=format_local_now())
        text = f"Email test successful: sent through {status['method']}, {status['server']}."
        try:
            self._deliver([recipient], '[ErrorEngine] Test email', html, text)
            return {'success': True, 'message': f'Test email sent to {recipient}'}
        except Exception as e:
            return {'success': False, 'message': redact_secrets(str(e))}


email_service = EmailService()
