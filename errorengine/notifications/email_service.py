"""
The emails: notifications, alerts about ErrorEngine itself, the sample and the test. They go out through any SMTP
server, with or without login, or through Microsoft 365 with Microsoft Graph. When neither is set up email is off, and
the notifications go only to the channels.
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
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email import charset, encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid, parseaddr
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

# Anything in braces in a subject
SUBJECT_FIELD = re.compile(r'\{([^{}]*)\}')
SUBJECT_PLACEHOLDERS = ('query_name', 'error_count')

# The SMTP connection shared by the emails of one check (see EmailService.batch), one for each thread
_batch = threading.local()

# The largest CSV attached: Microsoft 365 takes emails of up to 4 MB, and an attachment grows by a third when it is sent
CSV_MAX_BYTES = 2 * 1024 * 1024
# The longest text of a value in an email: mail servers would refuse one with a few whole files in its rows. The CSV and
# the pages have the whole value
VALUE_MAX_CHARS = 2000
# The encoding of the text of the emails, which keeps every line short: mail servers refuse a line of more than 998
# characters
EMAIL_TEXT = charset.Charset('utf-8')
EMAIL_TEXT.body_encoding = charset.QP
# Spreadsheet programs take a text that starts like this for a formula, and run it when the file is opened
FORMULA_START = ('=', '+', '-', '@', '\t', '\r')
# A decimal number as it is in the saved data: 1.500 or -0.25
DECIMAL = re.compile(r'-?\d+\.\d+')


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def csv_cell(value, separator: str = ',') -> str:
    """
    A value for the CSV: empty for none, and with a quote in front when a spreadsheet would run it as a formula. With ;
    as the separator the decimal numbers get a comma: where Excel expects a decimal comma, it reads 1.500 as 1500 and
    1.5 as a text.
    """
    if value is None:
        return ''
    text = str(value)
    if separator == ';' and DECIMAL.fullmatch(text):
        return text.replace('.', ',')
    if isinstance(value, str) and text.startswith(FORMULA_START) and not _is_number(text):
        return "'" + text
    return text


def errors_csv(errors: list, columns: list, separator: str) -> bytes:
    """The errors as a CSV file, in UTF-8 with the mark that tells Excel so: without it the accents would be wrong."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=separator)
    writer.writerow([csv_cell(column, separator) for column in columns])
    writer.writerows([csv_cell(row.get(column), separator) for column in columns] for row in errors)
    return out.getvalue().encode('utf-8-sig')


def attachment_name(query_name: str) -> str:
    """
    The name of the CSV, from that of the query, with only the characters that every mail program keeps (à becomes a).
    """
    plain = unicodedata.normalize('NFKD', query_name).encode('ascii', 'ignore').decode('ascii')
    return (re.sub(r'[^A-Za-z0-9_]+', '-', plain).strip('-') or 'errors') + '.csv'


def notification_text(query, errors: list, listed: list, columns: list, email_type: str, attachment) -> str:
    """The plain-text part, for mail programs that show only text: the rows of the HTML, one on each line."""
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
                      f"{attachment[0]}, and in the pages of ErrorEngine."]
    elif not_listed:
        lines += ['', f"+ {not_listed} more not listed here, too many for an attachment: "
                      "the pages of ErrorEngine show them all."]
    return '\n'.join(lines) + '\n'


def format_subject(subject: str, **values) -> str:
    """Replaces {query_name} and {error_count}. Anything else between braces is sent as written."""
    return SUBJECT_FIELD.sub(lambda found: str(values.get(found.group(1), found.group())), subject)


def subject_warning(subject):
    """The warning for a subject with {...} that are not placeholders; None when there are none."""
    unknown = [name for name in SUBJECT_FIELD.findall(subject or '') if name not in SUBJECT_PLACEHOLDERS]
    if not unknown:
        return None
    return (f"The email subject contains {', '.join(f'{{{name}}}' for name in unknown)}: only {{query_name}} and "
            "{error_count} are replaced, the rest is sent as written.")


def refusals(refused: dict) -> dict:
    """{address: '550 5.1.1 User unknown'}, from what sendmail of smtplib returns for the refused addresses."""
    # A reply can have several lines: here they become one, as the text goes into the log
    return {address: ' '.join(f"{code} {reply.decode(errors='replace')}".split())
            for address, (code, reply) in (refused or {}).items()}


def refusal_text(refused: dict):
    """'Refused by the mail server: address: reason; ...', or None when nobody was refused."""
    if not refused:
        return None
    return 'Refused by the mail server: ' + '; '.join(f"{a}: {reason}" for a, reason in refused.items())


def notification_subject(query, error_count: int, email_type: str = 'new_errors') -> str:
    """The subject of the query (the default one when empty), with [REMINDER] in front for a reminder."""
    # An empty field means the default subject, which the form shows as a hint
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


class RecipientsRefused(Exception):
    """The SMTP server refused every address of the email; refused: {address: reason}."""

    def __init__(self, refused: dict):
        super().__init__(refusal_text(refused))
        self.refused = refused


@dataclass
class SentEmail:
    """How a notification email went."""
    success: bool
    message: str = None
    # The addresses that the server refused, with its reasons, even if others got the email
    refused: dict = field(default_factory=dict)
    # The email service does not answer: the other emails of the round are not worth trying
    unavailable: bool = False
    # 4xx: the server asks to send this email later
    try_later: bool = False


# Templates can also be written in the query form, so they run in a sandbox, without access to Python objects, settings
# or files of the server
_email_env = ImmutableSandboxedEnvironment(autoescape=True)
_email_env.filters['localtime'] = format_local


def render_email_template(template: str, **context) -> str:
    """Renders an email template in the sandbox."""
    return _email_env.from_string(template).render(**context)


def load_email_template(name: str) -> str:
    """The content of name.html in EMAIL_TEMPLATES; ValueError when there is none."""
    if not TEMPLATE_NAME_RE.match(name):
        raise ValueError(f"{{{name}}} is not a template name: letters, digits, - and _ only")
    try:
        return (EMAIL_TEMPLATES / f'{name}.html').read_text(encoding='utf-8')
    except FileNotFoundError:
        raise ValueError(f"errorengine/pages/templates/email/{name}.html not found") from None


def resolve_template(field) -> str:
    """
    The template that the email_template field of a query means: empty, the default one; {name}, a file; otherwise the
    HTML in the field itself.
    """
    field = (field or '').strip()
    # {{ ... }}, {% ... %} and {# ... #} are Jinja: HTML that starts and ends with code, not a name
    if field.startswith('{') and field.endswith('}') and not field.startswith(('{{', '{%', '{#')):
        return load_email_template(field[1:-1].strip())
    return field or load_email_template('default')


def _json(response) -> dict:
    """The body of an HTTP answer as a dict ({} when it is not JSON)."""
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class GraphMailer:
    """
    Microsoft 365 through Microsoft Graph, with an app registered in Entra ID that has the application permission
    Mail.Send (client credentials: no user signs in). It needs neither SMTP AUTH nor the password of a mailbox.
    """

    TOKEN_URL = 'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token'
    SEND_URL = 'https://graph.microsoft.com/v1.0/users/{sender}/sendMail'

    def __init__(self):
        # Queries run in parallel: they share one token, until shortly before it expires
        self._lock = threading.Lock()
        self._token = None
        self._expires_at = 0.0

    def _access_token(self, config):
        with self._lock:
            if self._token and time.monotonic() < self._expires_at:
                return self._token
            try:
                response = requests.post(
                    self.TOKEN_URL.format(tenant=quote(config['M365_TENANT_ID'], safe='')),
                    data={'grant_type': 'client_credentials', 'client_id': config['M365_CLIENT_ID'],
                          'client_secret': config['M365_CLIENT_SECRET'],
                          'scope': 'https://graph.microsoft.com/.default'},
                    timeout=config['MAIL_TIMEOUT_SECONDS'])
            except requests.RequestException as e:
                raise EmailUnavailable(f"Microsoft 365 sign-in: {redact_secrets(str(e))}") from e
            data = _json(response)
            if response.status_code != 200 or not data.get('access_token'):
                # e.g. "AADSTS7000215: Invalid client secret provided..." (first line only)
                detail = str(data.get('error_description') or data.get('error') or f'HTTP {response.status_code}')
                raise EmailUnavailable(f"Microsoft 365 sign-in failed: {detail.splitlines()[0]}")
            self._token = data['access_token']
            self._expires_at = time.monotonic() + max(int(data.get('expires_in') or 3600) - 300, 60)
            return self._token

    @staticmethod
    def status(config, sender: str) -> dict:
        return {'method': 'Microsoft 365 (Graph)', 'server': 'graph.microsoft.com', 'security': 'HTTPS',
                'login': 'app ' + config['M365_CLIENT_ID'], 'sender': sender}

    def send(self, config, sender: str, recipients: list, subject: str, html: str, text: str, attachment) -> dict:
        """
        Sends one email in HTML, with an attachment (name, bytes) if any; raises EmailUnavailable when no email can go
        out now. No address is refused here: Microsoft 365 says so later, in an email to the sender.
        """
        payload = {'message': {
            'subject': subject,
            'body': {'contentType': 'HTML', 'content': html},
            'toRecipients': [{'emailAddress': {'address': address}} for address in recipients],
        }}
        if attachment:
            payload['message']['attachments'] = [{
                '@odata.type': '#microsoft.graph.fileAttachment', 'name': attachment[0], 'contentType': 'text/csv',
                'contentBytes': base64.b64encode(attachment[1]).decode('ascii')}]
        token = self._access_token(config)
        try:
            response = requests.post(self.SEND_URL.format(sender=quote(parseaddr(sender)[1], safe='@')), json=payload,
                                     timeout=config['MAIL_TIMEOUT_SECONDS'],
                                     headers={'Authorization': f'Bearer {token}'})
        except requests.RequestException as e:
            raise EmailUnavailable(f"Microsoft 365: {redact_secrets(str(e))}") from e
        if response.status_code == 202:
            return {}
        if response.status_code == 401:
            self._token = None   # revoked: the next attempt asks for a new one

        error = _json(response).get('error')
        said = ': '.join(filter(None, (error.get('code'), error.get('message')))) if isinstance(error, dict) else ''
        detail = f"HTTP {response.status_code} {said}".strip()
        if response.status_code in (400, 413):
            # A problem of this email only, e.g. a recipient address that is not valid, or a message too large
            raise RuntimeError(f"Microsoft 365 refused the email: {detail}")
        # Permission missing (403), unknown sender mailbox (404), throttling (429), outage (5xx)
        raise EmailUnavailable(f"Microsoft 365: {detail}")


class SmtpMailer:
    """
    An SMTP server. In a batch the emails of a check share one connection, which the first one opens; elsewhere each
    email has its own.
    """

    @staticmethod
    def status(config, sender: str) -> dict:
        return {'method': 'SMTP', 'server': f"{config['MAIL_SERVER']}:{config['MAIL_PORT']}",
                'security': SECURITY_LABELS[config['MAIL_SECURITY']],
                'login': config['MAIL_USERNAME'] or 'none (relay)', 'sender': sender}

    def send(self, config, sender: str, recipients: list, subject: str, html: str, text: str, attachment) -> dict:
        """
        Sends one email, with the text beside the HTML and an attachment (name, bytes) if any. Raises EmailUnavailable
        (no email can go out now) or RecipientsRefused (every address was refused). Returns the addresses that were
        refused while the others got it: {address: reason}.
        """
        message = self._message(sender, recipients, subject, html, text, attachment)
        if not getattr(_batch, 'active', False):
            # An email on its own: its connection is always closed, even after an error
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
    def _message(sender: str, recipients: list, subject: str, html: str, text: str, attachment):
        body = MIMEMultipart('alternative')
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
        message['From'] = formataddr(parseaddr(sender))   # a name with accents is encoded, its address is not
        message['To'] = ', '.join(recipients)
        # Not every server adds these two, and spam filters hold it against the sender when they are missing
        message['Date'] = formatdate(localtime=True)
        message['Message-ID'] = make_msgid(domain=parseaddr(sender)[1].rpartition('@')[2] or None)
        return message

    @staticmethod
    def _tls_context(config):
        """
        TLS that checks the certificate and the name of the server, which smtplib does not do by itself. MAIL_CA_FILE:
        the CA, or the certificate, of an internal SMTP server.
        """
        context = ssl.create_default_context(cafile=config['MAIL_CA_FILE'] or None)
        if config['MAIL_CA_FILE']:
            # The strict RFC 5280 checks of Python 3.13 refuse many internal CAs ("Missing Authority Key Identifier"):
            # this CA is trusted as it is. The chain and the name are still checked
            context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        return context

    def connect(self, config):
        """
        Connects to the SMTP server and signs in when MAIL_USERNAME is set. The time limit keeps a server that does not
        answer from blocking the checks.
        """
        timeout = config['MAIL_TIMEOUT_SECONDS']
        security, username = config['MAIL_SECURITY'], config['MAIL_USERNAME']
        server = None
        try:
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
                        raise ValueError("The server does not support STARTTLS: set MAIL_SECURITY=ssl if it "
                                         "uses SSL (usually port 465), or MAIL_SECURITY=none for a relay "
                                         "without encryption and without login") from None
            if username:
                server.login(username, config['MAIL_PASSWORD'])
            return server
        except Exception as e:
            if server is not None:
                server.close()
            raise EmailUnavailable(str(e)) from e

    @staticmethod
    def _sendmail(server, sender: str, recipients: list, message) -> dict:
        """
        sendmail, with readable reasons for the refused addresses: returned when someone got the email, raised when
        nobody did.
        """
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
# The settings of Microsoft 365: when all three are set, the emails go through it
M365_SETTINGS = ('M365_TENANT_ID', 'M365_CLIENT_ID', 'M365_CLIENT_SECRET')


class EmailService:
    """Sends notification emails."""

    def init_app(self, app):
        """Logs at startup when the settings leave email off or incomplete."""
        set_up = [bool(app.config[name]) for name in M365_SETTINGS]
        if any(set_up) and not all(set_up):
            logger.warning("Microsoft 365: M365_TENANT_ID, M365_CLIENT_ID and M365_CLIENT_SECRET are all "
                           "needed; until then emails go through MAIL_SERVER, if it is set")
        if self._mailer(app.config) is None:
            logger.warning("Email is off (MAIL_SERVER is empty): notifications go only to the channels")

    @staticmethod
    def _mailer(config):
        """What sends the emails; None when neither Microsoft 365 nor an SMTP server is set up."""
        if all(config[name] for name in M365_SETTINGS):
            return graph_mailer
        return smtp_mailer if config['MAIL_SERVER'] else None

    def is_enabled(self) -> bool:
        return self._mailer(current_app.config) is not None

    @staticmethod
    def sender() -> str:
        """The address the emails are sent from."""
        return current_app.config['MAIL_DEFAULT_SENDER'] or current_app.config['MAIL_USERNAME']

    def status(self):
        """How emails go out, for the Settings page, without passwords or secrets; None when email is off."""
        mailer = self._mailer(current_app.config)
        return mailer.status(current_app.config, self.sender()) if mailer else None

    def _deliver(self, recipients: list, subject: str, html: str, text: str, attachment=None) -> dict:
        """
        Sends one email with the method that is set up, with an attachment (name, bytes) if any. Raises EmailUnavailable
        (no email can go out now), RecipientsRefused (every address was refused), or another error that concerns only
        this email. Returns the addresses that were refused while the others got it: {address: reason}.
        """
        sender = self.sender()
        if not sender:
            raise EmailUnavailable('MAIL_DEFAULT_SENDER is missing: the address the emails are sent from')
        return self._mailer(current_app.config).send(current_app.config, sender, recipients, subject, html, text,
                                                     attachment)

    @contextmanager
    def batch(self):
        """
        One SMTP connection for all the emails sent inside the block, as a check can send one for each recipient or
        error. The first email opens it, and the end of the block closes it.
        """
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
        The HTML, the plain text and the attachment of a notification email. When a custom template cannot be used the
        default one takes its place, so that the notification still goes out; with strict it raises instead.

        An email lists up to EMAIL_MAX_ROWS errors and says how many more there are. Then all of them are attached as
        CSV, (name, bytes), and so they are when a long value is cut. The attachment is None when the email has
        everything, or when the file would be too large.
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
            html_content = render_email_template(resolve_template(query.email_template), **context)
        except Exception as template_error:
            if strict:
                raise
            logger.warning(f"Email template not usable for {query.name} ({template_error}): using the default")
            html_content = render_email_template(load_email_template('default'), **context)

        return html_content, notification_text(query, errors, listed, columns, email_type, attachment), attachment

    def send_error_notification(self, query, errors: list, columns: list, recipients: list,
                                email_type: str = 'new_errors') -> SentEmail:
        """
        Sends the notification email for these errors to these recipients, and records it in the email log. email_type:
        'new_errors' or 'reminder'.
        """
        subject = notification_subject(query, len(errors), email_type)
        failure = None
        try:
            html_content, plain_text, attachment = self.render_notification(query, errors, columns, email_type)
            refused = self._deliver(recipients, subject, html_content, plain_text, attachment)
        except Exception as e:
            failure = e
            refused = e.refused if isinstance(e, RecipientsRefused) else {}
        message = redact_secrets(str(failure)) if failure else refusal_text(refused)
        db.session.add(EmailLog(query_id=query.id, recipients=', '.join(recipients), subject=subject,
                                error_count=len(errors), email_type=email_type, status='failed' if failure else 'sent',
                                error_message=message))
        db.session.commit()
        return SentEmail(failure is None, message, refused, unavailable=isinstance(failure, EmailUnavailable),
                         try_later=isinstance(failure, smtplib.SMTPResponseException) and failure.smtp_code < 500)

    def send_sample(self, query, errors: list, columns: list, recipients: list) -> dict:
        """
        Sends the notification email of a query, as its form is now, with sample rows. It has [Sample] in front of the
        subject and is not in the email log. A template that cannot be used is reported, not replaced. Returns
        {'success', 'message'}, and 'warning' when there is something to correct.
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
                                    html_content, plain_text, attachment)
        except Exception as e:
            return {'success': False, 'message': redact_secrets(str(e))}
        reached = [r for r in recipients if r not in refused]
        result = {'success': True, 'message': f"Sample email sent to {', '.join(reached)}"}
        warnings = [w for w in (refusal_text(refused), subject_warning(query.email_subject)) if w]
        if warnings:
            result['warning'] = ' '.join(w.rstrip('.') + '.' for w in warnings)
        return result

    def send_system_notification(self, recipients: list, subject: str, title: str,
                                 lines: list, query, email_type: str) -> bool:
        """
        Sends an email about ErrorEngine itself, on a query (failing, or working again) or on no query in particular
        (query.id is None). Its text is fixed: it does not use the templates of the queries. Returns whether it went
        out.
        """
        error, sent = None, True
        try:
            error = refusal_text(self._deliver(recipients, subject, *service_text(title, lines, page_link(query))))
        except Exception as e:
            error, sent = redact_secrets(str(e)), False
        if error:
            logger.error(f"Service email '{subject}': {error}")
        db.session.add(EmailLog(query_id=query.id, recipients=', '.join(recipients), subject=subject[:200],
                                error_count=0, email_type=email_type, status='sent' if sent else 'failed',
                                error_message=error))
        try:
            db.session.commit()
        except Exception as e:
            # For example because the disk is full, which may be what the email is about: it went out all the same
            db.session.rollback()
            logger.error(f"Service email '{subject}' not saved in the email log: {first_line(e)}")
        return sent

    def test_email(self, recipient: str) -> dict:
        """Sends a test email; returns {'success', 'message'}."""
        status = self.status()
        if status is None:
            return {'success': False, 'message': EMAIL_OFF_MESSAGE}
        lines = ['The email configuration of ErrorEngine works.',
                 f"Sent through {status['method']}, {status['server']} ({status['security']}), on "
                 f"{format_local_now()}."]
        try:
            self._deliver([recipient], '[ErrorEngine] Test email', *service_text('Email test successful', lines))
            return {'success': True, 'message': f'Test email sent to {recipient}'}
        except Exception as e:
            return {'success': False, 'message': redact_secrets(str(e))}


def service_text(title: str, lines: list, link: str = '') -> tuple:
    """The HTML and the plain text of an email about ErrorEngine itself."""
    html = ''.join(f'<p style="margin:0 0 10px 0;">{escape(line)}</p>' for line in lines)
    if link:
        html += f'<p><a href="{escape(link)}" style="color:#0f766e;">Open in ErrorEngine</a></p>'
    html = ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#333;">'
            '<div style="padding:14px 18px;background:#0f766e;color:#fff;font-size:16px;font-weight:bold;">'
            f'{escape(title)}</div><div style="padding:16px 18px;">{html}</div></div>')
    return html, '\n\n'.join([title, *lines, *([f'Open in ErrorEngine: {link}'] if link else [])])


email_service = EmailService()
