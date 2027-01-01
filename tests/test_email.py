"""
Email through any SMTP server (with or without login, with STARTTLS, SSL or no encryption) or Microsoft 365, and email
off. The templates of the queries, the rows in an email and the CSV with all of them, and the sample email of the form.
"""
import base64
import email
import re
import runpy
import smtplib
import ssl
from email.utils import parsedate_to_datetime

import certifi
import pytest
import requests

from errorengine import ROOT
from errorengine.models import EmailLog, ErrorRecord
from errorengine.monitor_service import monitor_service
from errorengine.notifications import email_service as module
from errorengine.notifications.channels.base import Sent
from errorengine.notifications.email_service import (EMAIL_OFF_MESSAGE, SentEmail, attachment_name, email_service,
                                                     errors_csv, format_subject, graph_mailer, subject_warning)
from tests import edges, helpers
from tests.helpers import active_errors, another_start, check, make_channel, read

UNKNOWN = {'bad@x.it': (550, b'5.1.1 User\n unknown')}
ROW = {'ID': 'E-1', 'MSG': '<b>bold</b>', 'NOTE': None}


def make_query(name='Orders', **fields):
    return helpers.make_query(name, **{'email_recipients': 'ops@x.it, it@x.it', **fields})


@pytest.fixture
def server(app):
    """The mail server in the settings, which takes every email."""
    with edges.smtp_ssl() as smtp:
        smtp.return_value.sendmail.return_value = {}
        yield smtp


def notify(query, *rows, email_type='new_errors'):
    """Sends a notification of these rows (one if not given), and returns how it went."""
    rows = rows or (ROW,)
    return email_service.send_error_notification(query=query, errors=list(rows), columns=list(rows[0]),
                                                 recipients=query.get_recipients_list(), email_type=email_type)


def sent(server) -> tuple:
    """The last email as the mail server got it: the message, and its parts by type (decoded)."""
    message = email.message_from_string(server.return_value.sendmail.call_args.args[2])
    return message, {part.get_content_type(): part.get_payload(decode=True).decode('utf-8') for part in message.walk()
                     if not part.is_multipart()}


@pytest.mark.parametrize('env, expected', [
    ({}, ('', 'starttls', 587, '')), ({'MAIL_PORT': '465'}, ('', 'ssl', 465, '')),
    ({'MAIL_SECURITY': 'SSL'}, ('', 'ssl', 465, '')), ({'MAIL_SECURITY': 'none'}, ('', 'none', 25, '')),
    ({'MAIL_SERVER': ' mail.x.it ', 'MAIL_SECURITY': 'none', 'MAIL_PORT': '2525', 'MAIL_USERNAME': 'alerts@x.it'},
     ('mail.x.it', 'none', 2525, 'alerts@x.it')),
    ({'MAIL_USERNAME': 'alerts@x.it', 'MAIL_DEFAULT_SENDER': 'noreply@x.it'}, ('', 'starttls', 587, 'noreply@x.it'))])
def test_the_settings(monkeypatch, env, expected):
    for name in ('MAIL_SERVER', 'MAIL_SECURITY', 'MAIL_PORT', 'MAIL_USERNAME', 'MAIL_DEFAULT_SENDER'):
        monkeypatch.setenv(name, env.get(name, ''))
    config = runpy.run_path(str(ROOT / 'errorengine' / 'config.py'))['Config']
    assert (config.MAIL_SERVER, config.MAIL_SECURITY, config.MAIL_PORT, config.MAIL_DEFAULT_SENDER) == expected


class TestSmtp:

    @pytest.mark.parametrize('security, username, starttls', [
        ('ssl', 'me', False), ('starttls', 'me', True), ('starttls', '', True), ('none', '', False)])
    def test_the_connection(self, app, server, security, username, starttls):
        app.config.update(MAIL_SECURITY=security, MAIL_USERNAME=username, MAIL_TIMEOUT_SECONDS=12)
        with edges.smtp() as plain:
            plain.return_value.sendmail.return_value = {}
            assert email_service.test_email('ops@x.it')['success']
        used, other = (server, plain) if security == 'ssl' else (plain, server)
        assert not other.called and used.call_args.kwargs['timeout'] == 12
        assert used.return_value.starttls.called is starttls and used.return_value.quit.called
        assert [call.args for call in used.return_value.login.call_args_list] == ([('me', 'test')] if username else [])
        # The certificate and its name are checked, which smtplib alone does not do
        if security != 'none':
            call = used.call_args if security == 'ssl' else used.return_value.starttls.call_args
            context = call.kwargs['context']
            assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname

    def test_an_internal_certificate_authority(self, app, server, tmp_path):
        """It is the only one trusted, and as it is: the strict checks of Python 3.13 refuse many of them."""
        by_default, end = ssl.create_default_context(), '-----END CERTIFICATE-----'
        (tmp_path / 'ca.pem').write_text(certifi.contents().split(end)[0] + end)
        for file, trusted, strict in (('', len(by_default.get_ca_certs()), by_default.verify_flags),
                                      (str(tmp_path / 'ca.pem'), 1, 0)):
            app.config['MAIL_CA_FILE'] = file
            email_service.test_email('ops@x.it')
            context = server.call_args.kwargs['context']
            assert len(context.get_ca_certs()) == trusted and context.check_hostname
            assert context.verify_flags & ssl.VERIFY_X509_STRICT == strict & ssl.VERIFY_X509_STRICT

    @pytest.mark.parametrize('config, says', [
        ({'MAIL_SECURITY': 'none'}, 'would send the password unencrypted'),
        ({'MAIL_DEFAULT_SENDER': '', 'MAIL_USERNAME': ''}, 'MAIL_DEFAULT_SENDER is missing'),
        ({'MAIL_SECURITY': 'starttls'}, 'The server does not support STARTTLS')])
    def test_settings_that_send_nothing(self, app, config, says):
        app.config.update(config)
        with edges.smtp() as plain, edges.smtp_ssl() as encrypted:
            plain.return_value.starttls.side_effect = smtplib.SMTPNotSupportedError('not supported')
            result = email_service.test_email('ops@x.it')
        assert not result['success'] and says in result['message'] and not encrypted.called
        assert not plain.called or plain.return_value.close.called

    @pytest.mark.parametrize('subject, email_type, as_sent', [
        ('Late: {query_name}', 'new_errors', 'Late: Orders'),
        ('', 'reminder', '[REMINDER] [ErrorEngine] New errors: Orders'),
        ('Reminder of {error_count} {query}', 'reminder', 'Reminder of 1 {query}')])
    def test_the_message_and_its_line_in_the_email_log(self, app, server, subject, email_type, as_sent):
        app.config['MAIL_DEFAULT_SENDER'] = 'Città <test@test.com>'
        query = make_query(email_subject=subject)
        assert notify(query, email_type=email_type) == SentEmail(True)
        message, parts = sent(server)
        assert (message['Subject'], message['To'], message['From']) == (as_sent, 'ops@x.it, it@x.it',
                                                                        '=?utf-8?b?Q2l0dMOg?= <test@test.com>')
        # Spam filters hold it against the sender when they are missing
        assert parsedate_to_datetime(message['Date']).tzinfo and message['Message-ID'].endswith('@test.com>')
        for part in parts.values():
            assert 'E-1' in part and '—' in part and ('REMINDER' in part) is (email_type == 'reminder')
        log = EmailLog.query.one()
        assert (log.query_id, log.recipients, log.subject, log.email_type, log.error_count, log.status) == (
            query.id, 'ops@x.it, it@x.it', as_sent, email_type, 1, 'sent')

    def test_its_lines_are_as_short_as_mail_servers_take_them(self, server):
        """998 characters at most, whatever the rows hold: Exchange refused a line of 5000."""
        value = 'à' * 1900
        notify(make_query(), {'ID': value})
        text = server.return_value.sendmail.call_args.args[2]
        assert max(map(len, text.splitlines())) < 200 and text.isascii()
        assert all(value in part for part in sent(server)[1].values())

    @pytest.mark.parametrize('failure, result', [
        (OSError('535 Authentication failed'), SentEmail(False, '535 Authentication failed', unavailable=True)),
        # 4xx, for example when the server gets too many, can be tried later; 5xx refuses this email for good
        (smtplib.SMTPDataError(451, b'later'), SentEmail(False, "(451, b'later')", try_later=True)),
        (smtplib.SMTPDataError(552, b'too big'), SentEmail(False, "(552, b'too big')")),
        (smtplib.SMTPRecipientsRefused(UNKNOWN), SentEmail(
            False, 'Refused by the mail server: bad@x.it: 550 5.1.1 User unknown',
            {'bad@x.it': '550 5.1.1 User unknown'})),
        (None, SentEmail(True, 'Refused by the mail server: bad@x.it: 550 5.1.1 User unknown',
                         {'bad@x.it': '550 5.1.1 User unknown'}))])
    def test_what_goes_wrong(self, server, failure, result):
        server.return_value.sendmail.return_value = UNKNOWN   # the others got it
        (server.return_value.login if result.unavailable else server.return_value.sendmail).side_effect = failure
        assert notify(make_query()) == result
        log = EmailLog.query.one()
        assert (log.status, log.error_message) == ('sent' if result.success else 'failed', result.message)
        assert server.return_value.close.called or server.return_value.quit.called

    def test_one_connection_for_the_emails_of_a_check(self, server):
        """And for those of a delivery between the checks. One that was dropped is opened again."""
        query = make_query(routing_enabled=True, routing_aggregation='per_error',
                           routing_default_recipients='a@x.it, b@x.it')
        server.return_value.sendmail.side_effect = [{}, smtplib.SMTPServerDisconnected('gone'), {}, {}]
        with edges.source(return_value=read(['ID'], [{'ID': 1}, {'ID': 2}])):
            monitor_service.check_query(query)
        assert server.return_value.sendmail.call_count == 4 and server.call_count == 2
        ErrorRecord.query.update({'notify_retry_at': None, 'notified_to': None})
        server.return_value.sendmail.side_effect = None
        monitor_service.deliver_pending(query)
        assert server.return_value.sendmail.call_count == 6 and server.call_count == 3


class TestAnEmailOfErrorEngine:

    def test_it_is_in_the_email_log_with_who_was_refused(self, server, caplog):
        server.return_value.sendmail.return_value = UNKNOWN
        assert email_service.send_system_notification(['ops@x.it', 'bad@x.it'], 'S', 'T <b>', ['a < b'], make_query(),
                                                      'monitor_failed') is True
        _, parts = sent(server)
        assert 'T &lt;b&gt;' in parts['text/html'] and 'a &lt; b' in parts['text/html']
        assert parts['text/plain'] == 'T <b>\n\na < b'
        log = EmailLog.query.one()
        assert (log.query_id, log.recipients, log.subject, log.email_type, log.status) == (
            1, 'ops@x.it, bad@x.it', 'S', 'monitor_failed', 'sent')
        assert 'bad@x.it: 550 5.1.1 User unknown' in log.error_message and log.error_message in caplog.text

    def test_one_that_cannot_be_recorded_has_gone_all_the_same(self, server):
        """For example because the disk is full, which may be what the email is about."""
        with edges.full_disk('INSERT INTO email_logs'):
            assert email_service.send_system_notification(['ops@x.it'], 'S', 'T', ['x'], make_query(), 'monitor_late')


@pytest.fixture
def microsoft(app, monkeypatch):
    """Microsoft 365 set up: its answers to the emails, of which the last one repeats, and what it was asked."""
    app.config.update(M365_TENANT_ID='contoso.com', M365_CLIENT_ID='app-123', M365_CLIENT_SECRET='s3cret~value',
                      MAIL_DEFAULT_SENDER='Alerts <alerts@contoso.com>', MAIL_TIMEOUT_SECONDS=12)
    monkeypatch.setattr(graph_mailer, '_token', None)

    class Microsoft:
        token = {'status': 200, 'body': {'expires_in': 3599}}
        emails = [{'status': 202}]
        tokens, sent = [], []

        def __call__(self, url, **asked):
            assert asked.pop('timeout') == 12
            if url == 'https://login.microsoftonline.com/contoso.com/oauth2/v2.0/token':
                self.tokens.append(asked['data'])
                body = {'access_token': f'token-{len(self.tokens)}', **self.token['body']}
                return edges.answer(body if self.token['status'] == 200 else self.token['body'], self.token['status'])
            assert url == 'https://graph.microsoft.com/v1.0/users/alerts@contoso.com/sendMail'
            self.sent.append(asked)
            return edges.answer(**(self.emails.pop(0) if len(self.emails) > 1 else self.emails[0]))
    fake = Microsoft()
    fake.tokens, fake.sent = [], []
    with edges.http_post(side_effect=fake), edges.smtp() as plain, edges.smtp_ssl() as encrypted:
        yield fake
    assert not plain.called and not encrypted.called


class TestMicrosoft365:

    def test_the_request(self, app, microsoft):
        app.config['EMAIL_MAX_ROWS'] = 1
        assert notify(make_query(), ROW, ROW).success
        assert microsoft.tokens == [{'grant_type': 'client_credentials', 'client_id': 'app-123', 'client_secret':
                                     's3cret~value', 'scope': 'https://graph.microsoft.com/.default'}]
        asked, = microsoft.sent
        message = asked['json']['message']
        assert asked['headers'] == {'Authorization': 'Bearer token-1'}
        assert message['subject'] == '[ErrorEngine] New errors: Orders' and message['body']['contentType'] == 'HTML'
        assert [r['emailAddress']['address'] for r in message['toRecipients']] == ['ops@x.it', 'it@x.it']
        attachment, = message['attachments']
        assert attachment['name'] == 'Orders.csv' and b'E-1' in base64.b64decode(attachment['contentBytes'])

    def test_the_token_is_used_until_shortly_before_its_end(self, microsoft, monkeypatch):
        """
        It lasts 3599 seconds: there is a new one from five minutes before the end, or after Microsoft has refused it.
        """
        clock = [1000.0]
        monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
        microsoft.emails = [{'status': 202}] * 3 + [{'status': 401}, {'status': 202}]
        for seconds, tokens, success in ((0, 1, True), (3298, 1, True), (2, 2, True), (0, 2, False), (0, 3, True)):
            clock[0] += seconds
            assert email_service.test_email('a@x.it')['success'] is success and len(microsoft.tokens) == tokens

    @pytest.mark.parametrize('token, answer, result', [
        ({'status': 401, 'body': {'error_description': 'AADSTS7000215: Invalid secret.\r\nTrace ID: 1'}}, None,
         SentEmail(False, 'Microsoft 365 sign-in failed: AADSTS7000215: Invalid secret.', unavailable=True)),
        (None, {'status': 403, 'body': {'error': {'code': 'ErrorAccessDenied', 'message': 'Access is denied.'}}},
         SentEmail(False, 'Microsoft 365: HTTP 403 ErrorAccessDenied: Access is denied.', unavailable=True)),
        # Only for this email: an invalid address, or a message too large
        (None, {'status': 400, 'body': {'error': {'code': 'ErrorInvalidRecipients'}}},
         SentEmail(False, 'Microsoft 365 refused the email: HTTP 400 ErrorInvalidRecipients'))])
    def test_what_goes_wrong(self, microsoft, token, answer, result):
        microsoft.token = token or microsoft.token
        microsoft.emails = [answer]
        assert notify(make_query()) == result

    def test_it_cannot_be_reached(self, microsoft):
        with edges.http_post(side_effect=requests.ConnectionError('proxy refused')):
            assert notify(make_query()) == SentEmail(False, 'Microsoft 365 sign-in: proxy refused', unavailable=True)


def test_settings_say_how_the_emails_go_out_without_the_secrets(app, client):
    def block():
        html = client.get('/settings').get_data(as_text=True)
        assert 's3cret' not in html
        return html[html.index('id="emailStatus"'):html.index('Database connections')]
    app.config.update(MAIL_SERVER='smtp.x.it', MAIL_PORT=587, MAIL_SECURITY='starttls', MAIL_PASSWORD='s3cret')
    assert all(text in block() for text in ('SMTP', 'smtp.x.it:587', 'STARTTLS', 'test@test.com'))
    app.config.update(M365_TENANT_ID='t', M365_CLIENT_ID='app-123', M365_CLIENT_SECRET='s3cret')
    assert 'Microsoft 365 (Graph)' in block() and 'app app-123' in block()
    app.config.update(M365_TENANT_ID='', MAIL_SERVER='')
    assert 'Email is off' in block() and 'id="testEmailBtn"' not in block()


@pytest.mark.parametrize('config, says', [({'MAIL_SERVER': ''}, 'Email is off'),
                                          ({'M365_TENANT_ID': 't'}, 'are all needed')])
def test_incomplete_settings_are_said_at_startup(caplog, config, says):
    with another_start(**config):
        assert says in caplog.text


def test_email_off(app):
    """Nothing is sent, and no error waits for it: only the channels count."""
    app.config['MAIL_SERVER'] = ''
    assert email_service.test_email('a@x.it') == {'success': False, 'message': EMAIL_OFF_MESSAGE}
    app.config['MONITOR_FAILURE_THRESHOLD'] = 1
    for channels in ([], [make_channel('Ops')]):
        query = make_query(f'{len(channels)} channels', channels=channels, reminder_enabled=True)
        with edges.channel_send(return_value=Sent(True, 'OK')) as send, edges.system_emails() as alert:
            _, emails = check(query, ROW)
            check(query, RuntimeError('down'))
        assert not emails.called and not alert.called and send.called is bool(channels)
        error, = active_errors(query)
        assert (error.notify_pending, error.email_sent) == (False, bool(channels))


class TestTemplates:

    @pytest.mark.parametrize('template, html', [
        ('', '&lt;b&gt;bold&lt;/b&gt;'), ('{default}', '&lt;b&gt;bold&lt;/b&gt;'),
        ("<h1>{{ query_name }}</h1>{% for e in errors %}{{ e['MSG'] }}{% endfor %}{{ check_time|localtime('.') }}",
         '<h1>Orders</h1>&lt;b&gt;bold&lt;/b&gt;.'),
        ('{{ error_count }}|{{ errors|length }}|{{ errors_not_listed }}', '1|1|0')])
    def test_the_ones_that_can_be_used(self, server, template, html):
        """Empty, the default one; {name}, a file; or the HTML itself, even when it starts and ends with code."""
        notify(make_query(email_template=template))
        assert html in sent(server)[1]['text/html']

    @pytest.mark.parametrize('template', ["<p>{{ cycler.__init__.__globals__.os.environ['EE_MARKER'] }}</p>",
                                          '<p>{% for e in errors %}', '{../login}', '{no_such_template}'])
    def test_the_default_one_in_place_of_one_that_cannot(self, server, monkeypatch, template):
        """They run in a sandbox, without Python objects, settings or files of the server."""
        monkeypatch.setenv('EE_MARKER', 'read-from-the-server')
        assert notify(make_query(email_template=template)).success
        html = sent(server)[1]['text/html']
        assert 'E-1' in html and 'read-from-the-server' not in html and 'Sign in' not in html

    def test_without_the_configuration(self, app, server):
        notify(make_query(email_template='<p>[{{ config }}]</p>'))
        assert '<p>[]</p>' in sent(server)[1]['text/html']


def test_the_subject():
    assert format_subject('{query_name}: {error_count} of {custmer} {', query_name='Orders', error_count=3) == (
        'Orders: 3 of {custmer} {')
    assert '{custmer}, {}' in subject_warning('{query_name} {custmer} {}') and subject_warning(None) is None


class TestTheRows:
    """EMAIL_MAX_ROWS: beyond it the email says how many more there are, and has all of them in a CSV."""

    @pytest.fixture
    def few(self, app):
        app.config['EMAIL_MAX_ROWS'] = 3

    @staticmethod
    def rows(count):
        return [{'ID': f'E-{i}', 'MSG': 'Order stuck'} for i in range(count)]

    def test_past_the_limit(self, few, server):
        notify(make_query(email_subject='{error_count} errors'), *self.rows(10), email_type='reminder')
        message, parts = sent(server)
        for kind in ('text/html', 'text/plain'):
            assert re.findall(r'\bE-\d+\b', parts[kind]) == ['E-0', 'E-1', 'E-2']
            assert '7 more not listed here: all 10 are in the attached file Orders.csv' in ' '.join(parts[kind].split())
        assert message['Subject'] == '[REMINDER] 10 errors' and EmailLog.query.one().error_count == 10
        assert parts['text/csv'].splitlines() == ['\ufeffID,MSG', *(f'E-{i},Order stuck' for i in range(10))]
        attachment = next(part for part in message.walk() if part.get_content_type() == 'text/csv')
        assert (attachment.get_filename(), attachment['Content-Transfer-Encoding']) == ('Orders.csv', 'base64')

    @pytest.mark.parametrize('limit, count', [(3, 3), (0, 10)])   # 0: every row
    def test_up_to_the_limit(self, app, server, limit, count):
        app.config['EMAIL_MAX_ROWS'] = limit
        notify(make_query(), *self.rows(count))
        _, parts = sent(server)
        assert set(parts) == {'text/html', 'text/plain'} and 'not listed' not in parts['text/plain']
        assert len(re.findall(r'\bE-\d+\b', parts['text/plain'])) == count

    def test_too_large_for_an_attachment(self, few, server):
        with edges.csv_attachment_limit(100):
            notify(make_query(), *self.rows(10))
        _, parts = sent(server)
        assert 'text/csv' not in parts
        for part in parts.values():
            assert '7 more not listed here, too many for an attachment' in ' '.join(part.split())

    def test_a_long_value_is_cut_in_the_email_and_whole_in_the_file(self, server):
        """For example the text of a whole file: mail servers refuse an email of some MB."""
        notify(make_query(), {'ID': 'x' * 2000})
        assert 'text/csv' not in sent(server)[1]
        notify(make_query('Other'), {'ID': 'x' * 2001})
        _, parts = sent(server)
        assert f"ID: {'x' * 2000}…\n" in parts['text/plain'] and 'x' * 2001 in parts['text/csv']

    def test_by_default_a_length_that_gmail_does_not_cut(self, server):
        notify(make_query(), *self.rows(2000))
        assert len(sent(server)[1]['text/html'].encode()) < 102 * 1024

    def test_the_csv(self):
        """A text that looks like a formula does not run as one. With ; the decimals get a comma, as Excel expects."""
        values = ['=HYPERLINK("x")', '+39 02 1234', '@SUM(A1)', '\t=A1', '-A1+3', '-5', '-2.5', -7, 'A=B', None, 1.5,
                  '1.2.3']
        for separator, decimals in ((',', ('-2.5', '1.5')), (';', ('-2,5', '1,5'))):
            lines = errors_csv([{'=A': value} for value in values], ['=A'], separator).decode('utf-8-sig').split('\r\n')
            assert lines == ["'=A", '"\'=HYPERLINK(""x"")"', "'+39 02 1234", "'@SUM(A1)", "'\t=A1", "'-A1+3", '-5',
                             decimals[0], '-7', 'A=B', '""', decimals[1], '1.2.3', '']

    @pytest.mark.parametrize('query_name, file_name', [('Late > 2h', 'Late-2h.csv'), ('Città/€', 'Citta.csv'),
                                                       ('***', 'errors.csv')])
    def test_the_name_of_the_file(self, query_name, file_name):
        assert attachment_name(query_name) == file_name


class TestSampleEmail:
    """The email of the query form, before saving."""

    @staticmethod
    def send(client, **form):
        return client.post('/api/test/sample-email', json={'recipients': 'me@x.it', 'name': 'Draft', **form})

    def test_what_the_form_shows(self, client, server):
        answer = self.send(client, email_subject='{query_name}: {error_count} {custmer}', columns=['ID'],
                           email_template='<p>{{ query_name }}{% for e in errors %} {{ e.ID }}{% endfor %}</p>',
                           rows=[{'ID': 'R-1'}, {'ID': 'R-2'}]).get_json()
        assert answer['success'] and 'rows of Test query' in answer['message'] and '{custmer}' in answer['warning']
        message, parts = sent(server)
        assert message['Subject'] == '[Sample] Draft: 2 {custmer}' and '<p>Draft R-1 R-2</p>' in parts['text/html']
        assert EmailLog.query.count() == 0   # not a notification

    def test_its_rows_without_a_test_of_the_query(self, client, server):
        """The latest errors or, for a new query, a made-up one with the key fields."""
        query = make_query()
        check(query, {'ID': 'STORED-1'})
        assert 'latest errors' in self.send(client, query_id=query.id).get_json()['message']
        assert 'STORED-1' in sent(server)[1]['text/html']
        assert 'made-up' in self.send(client, key_fields='ORDER_NO, ITEM').get_json()['message']
        assert 'ORDER_NO' in sent(server)[1]['text/html']

    def test_what_is_wrong_is_said(self, app, client, server):
        for template, why in (('<p>{% for e in errors %}</p>', 'endfor'),
                              ('{no_such_template}', 'email/no_such_template.html not found')):
            answer = self.send(client, email_template=template).get_json()
            assert answer['success'] is False and 'The email template cannot be used' in answer['message']
            assert why in answer['message']
        for recipients in ('not-an-address', ''):
            assert self.send(client, recipients=recipients).status_code == 400
        assert not server.called
        server.return_value.sendmail.return_value = UNKNOWN
        answer = self.send(client, recipients='me@x.it, bad@x.it').get_json()
        assert answer['message'].startswith('Sample email sent to me@x.it with') and '550 5.1.1' in answer['warning']
        app.config['MAIL_SERVER'] = ''
        assert self.send(client).get_json() == {'success': False, 'message': EMAIL_OFF_MESSAGE}
