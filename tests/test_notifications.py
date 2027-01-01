"""
Notifications: who gets which errors, by email and on the channels, and what is recorded on each error. What each type
of channel sends, and how it reads the answer.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests

from errorengine.encryption import PREFIX
from errorengine.models import db, CHANNEL_CLEAR, ErrorRecord, NotificationChannel
from errorengine.notifications.channels import CHANNEL_TYPES
from errorengine.notifications.channels.base import ChannelType, Sent, preview
from errorengine.notifications.email_service import email_service
from errorengine.notifications.notification_service import notification_service
from errorengine.utils import get_utc_now
from tests import edges
from tests.helpers import MovingClock, active_errors, check, make_channel, make_query

PED, IT, PED2 = {'ID': 1, 'TEAM': 'PED'}, {'ID': 2, 'TEAM': 'IT'}, {'ID': 3, 'TEAM': 'PED'}


class TestWhoGetsWhat:
    """A realistic case: the helpdesk is in every rule and in the default recipients."""
    RULES = {'routing_default_recipients': 'helpdesk@x.it',
             'rules': [('ped@x.it, helpdesk@x.it', [('TEAM', 'PED')]), ('it@x.it, helpdesk@x.it', [('TEAM', 'IT')])]}

    @pytest.mark.parametrize('routing, sent', [
        ({'routing_aggregation': 'per_error'}, [(['b@x.it', 'a@x.it'], [1, 2, 3])]),
        ({'routing_enabled': True}, [(['ped@x.it'], [1, 3]), (['helpdesk@x.it'], [1, 2, 3]), (['it@x.it'], [2])]),
        ({'routing_enabled': True, 'routing_aggregation': 'per_error'},
         [(['ped@x.it'], [1]), (['ped@x.it'], [3]), (['helpdesk@x.it'], [1]), (['helpdesk@x.it'], [2]),
          (['helpdesk@x.it'], [3]), (['it@x.it'], [2])])])
    def test_the_emails(self, app, routing, sent):
        """With routing off, one for everyone. With routing on, one for each recipient, or for each of their errors."""
        query = make_query(email_recipients='b@x.it, a@x.it', **routing, **self.RULES)
        _, emails = check(query, PED, IT, PED2)
        assert [(call.kwargs['recipients'], [error['ID'] for error in call.kwargs['errors']])
                for call in emails.call_args_list] == sent
        assert [error.get_notified_to() for error in active_errors(query)] == (
            [['ped@x.it', 'helpdesk@x.it'], ['it@x.it', 'helpdesk@x.it'], ['ped@x.it', 'helpdesk@x.it']]
            if query.routing_enabled else [['b@x.it', 'a@x.it']] * 3)

    def test_the_recipients_of_an_error_are_listed_as_in_the_rules_with_who_gets_them_all_last(self, app):
        """Also those that a reminder adds, because the rules have changed since."""
        query = make_query(routing_enabled=True, routing_default_recipients='helpdesk@x.it', reminder_enabled=True,
                           reminder_interval_minutes=60, rules=[
                               ('anna@x.it, luca@x.it, helpdesk@x.it', [('TEAM', 'IT')]),
                               ('giulia@x.it, anna@x.it, helpdesk@x.it', [('ID', '2')])])
        check(query, IT)
        error, = active_errors(query)
        assert error.get_notified_to() == ['anna@x.it', 'luca@x.it', 'giulia@x.it', 'helpdesk@x.it']
        query.routing_rules[0].recipients = 'new@x.it, helpdesk@x.it'
        error.email_sent_at = get_utc_now() - timedelta(hours=2)
        check(query, IT)
        assert error.get_notified_to() == ['anna@x.it', 'luca@x.it', 'giulia@x.it', 'new@x.it', 'helpdesk@x.it']

    def test_the_channels(self, app):
        """
        Each gets its errors once, with their ids, and a reminder is marked as one. With routing, only the errors of its
        rules.
        """
        query = make_query(channels=[make_channel('All'), make_channel('PED room')], routing_enabled=True,
                           reminder_enabled=True, reminder_interval_minutes=60, routing_no_match_action='skip',
                           rules=[('', [('TEAM', 'PED')], {'channel_ids': '1,2'}), ('', [('TEAM', 'IT')],
                                                                                    {'channel_ids': '1'})])
        for reminder in (False, True):
            with edges.channel_send(return_value=Sent(True, 'OK')) as send:
                result, emails = check(query, PED, IT, PED2)
            assert [(call.args[0].name, *call.args[2:]) for call in send.call_args_list] == [
                ('All', [PED, IT, PED2], reminder, [1, 2, 3]), ('PED room', [PED, PED2], reminder, [1, 3])]
            assert (result['reminders_sent'], result['emails_sent']) == (2 if reminder else 0, 0) and not emails.called
            assert all(error.email_sent and error.get_notified_to() == [] for error in active_errors(query))
            ErrorRecord.query.update({'email_sent_at': get_utc_now() - timedelta(hours=2)})
        assert [error.reminder_count for error in active_errors(query)] == [1, 1, 1]


SETTINGS = {
    'webhook': {'url': 'https://example.invalid/hook', 'method': 'PUT', 'headers': {'X-Team': 'ops'}},
    'telegram': {'bot_token': 'T', 'chat_id': '1'},
    'teams': {'webhook_url': 'https://example.invalid/workflow'},
    'slack': {'webhook_url': 'https://hooks.slack.example/services/T/B/X'},
}
ANSWERED = {'body': {'ok': True}}


@pytest.fixture(params=SETTINGS)
def channel(request, app):
    channel = NotificationChannel(name='Ops', channel_type=request.param, total_sent=0, is_active=True)
    channel.set_config(SETTINGS[request.param])
    db.session.add(channel)
    db.session.commit()
    return channel


def received(channel, query, errors=None, answer=ANSWERED, error=None, **message):
    """
    How the send of these errors went, or of a message about ErrorEngine itself, and what the service received: the text
    of Telegram, or the JSON.
    """
    calls = []

    def service(*args, **kwargs):
        calls.append((args, kwargs))
        if error:
            raise error
        return edges.answer(**answer)
    with edges.http_request(side_effect=service), edges.http_post(side_effect=service):
        sent = (notification_service.send_to_channel(channel, query, errors, **message) if errors else
                notification_service.send_system_message(query, 'monitor_failed', channels=[channel], **message))
    (args, kwargs), = calls
    received.request = args, kwargs
    return sent, kwargs['json']['text'] if 'json' in kwargs else json.loads(kwargs['data'])


class TestWhatEachTypeSends:
    """
    In full: for new errors, for a reminder and for a message about ErrorEngine itself. The data of a source stays text.
    """
    ERRORS = [{'ID': 1, 'NOTE': 'qty < 0 & <!channel>'}, {'ID': 2, 'NOTE': 'x' * 290}]
    LONG = f"ID: 2 | NOTE: {'x' * 285}…"
    QUERY = {'id': 1, 'name': 'Orders <B2B>', 'description': 'The orders'}
    CARD = {'@type': 'MessageCard', '@context': 'http://schema.org/extensions', 'themeColor': 'd63384'}

    @staticmethod
    def slack(text, title, body):
        return {'text': text, 'blocks': [
            {'type': 'header', 'text': {'type': 'plain_text', 'text': title, 'emoji': False}},
            {'type': 'section', 'text': {'type': 'plain_text', 'text': body, 'emoji': False}}]}

    def errors(self, kind, reminder):
        title, many = ('ErrorEngine: reminder', 'Errors still active') if reminder else ('ErrorEngine', 'New errors')
        if kind == 'webhook':
            return {'event': 'errors_reminder' if reminder else 'errors_detected', 'timestamp': '2026-11-27T09:30:15Z',
                    'query': self.QUERY, 'errors_count': 2, 'errors': self.ERRORS, 'error_ids': [7, 8]}
        if kind == 'telegram':
            return (f'<b>{title}</b>\n\n<b>Query:</b> Orders &lt;B2B&gt;\n<b>{many}:</b> 2\n'
                    f'<b>Time:</b> 27/11/2026 09:30\n\n<b>Details:</b>\n'
                    f'• ID: 1 | NOTE: qty &lt; 0 &amp; &lt;!channel&gt;\n• {self.LONG}')
        how_many = '2 errors still active' if reminder else '2 new errors'
        if kind == 'teams':
            return {**self.CARD, 'summary': f"ErrorEngine{' reminder' if reminder else ''}: {how_many}", 'sections': [{
                'activityTitle': 'Orders <B2B>', 'markdown': False,
                'activitySubtitle': 'Reminder: errors not resolved yet' if reminder else 'New errors detected',
                'facts': [{'name': many, 'value': '2'}, {'name': 'Time', 'value': '27/11/2026 09:30'},
                          {'name': 'Error 1', 'value': 'ID: 1 | NOTE: qty < 0 & <!channel>'},
                          {'name': 'Error 2', 'value': self.LONG}]}]}
        return self.slack(f'{title}: {how_many} in Orders &lt;B2B&gt;', title, (
            f'Query: Orders <B2B>\n{many}: 2\nTime: 27/11/2026 09:30\n\n• ID: 1 | NOTE: qty < 0 & <!channel>\n'
            f'• {self.LONG}'))

    def alert(self, kind):
        return {
            'webhook': {'event': 'monitor_failed', 'timestamp': '2026-11-27T09:30:15Z', 'query': self.QUERY,
                        'title': 'Failing <x>', 'message': 'Last error: <y>\nAgain'},
            'telegram': '<b>Failing &lt;x&gt;</b>\n\nLast error: &lt;y&gt;\nAgain',
            'teams': {**self.CARD, 'summary': 'Failing <x>', 'sections': [
                {'activityTitle': 'Failing <x>', 'text': 'Last error: <y>\n\nAgain', 'markdown': False}]},
            'slack': self.slack('Failing &lt;x&gt;', 'Failing <x>', 'Last error: <y>\nAgain')}[kind]

    def test_the_messages(self, app, channel):
        query, kind = make_query('Orders <B2B>', description='The orders'), channel.channel_type
        with MovingClock(datetime(2026, 11, 27, 9, 30, 15, tzinfo=timezone.utc)).running():
            for reminder in (False, True):
                sent, body = received(channel, query, self.ERRORS, reminder=reminder, error_ids=[7, 8])
                assert sent.success and body == self.errors(kind, reminder)
            reached, body = received(channel, query, title='Failing <x>', lines=['Last error: <y>', 'Again'])
            assert reached is True and body == self.alert(kind)
        args, kwargs = received.request
        assert args == {'webhook': ('PUT', 'https://example.invalid/hook'),
                        'telegram': ('https://api.telegram.org/botT/sendMessage',)}.get(
                            kind, ('POST', SETTINGS[kind].get('webhook_url')))
        assert kwargs['timeout'] == 30
        if kind == 'telegram':
            assert (kwargs['json']['chat_id'], kwargs['json']['parse_mode']) == ('1', 'HTML')
        else:
            own = {'X-Team': 'ops'} if kind == 'webhook' else {}
            assert kwargs['headers'] == {'Content-Type': 'application/json', **own}
            assert kwargs['stream'] is True   # the rest of an answer may never end
        # The statistics count only the notifications
        assert channel.total_sent == 2 and channel.last_sent_at is not None

    def test_the_links_to_errorengine(self, app, channel):
        """With ERRORENGINE_URL: to the active errors of the query, to the query, or to the dashboard."""
        query, about = make_query(), {'title': 'Failing', 'lines': ['x']}
        errorengine = SimpleNamespace(id=None, name='ErrorEngine', description='')
        assert 'Open in ErrorEngine' not in str(received(channel, query, self.ERRORS)[1])
        app.config['URL'] = 'https://errors.example.com'
        for body, page in ((received(channel, query, self.ERRORS)[1], 'errors?query_id=1'),
                           (received(channel, query, **about)[1], 'queries/1'),
                           (received(channel, errorengine, **about)[1], '')):
            link = f'https://errors.example.com/{page}'
            assert {'webhook': lambda: body['url'] == link,
                    'telegram': lambda: body.endswith(f'\n\nOpen in ErrorEngine: {link}'),
                    'teams': lambda: body['sections'][1] == {'text': f'[Open in ErrorEngine]({link})'},
                    'slack': lambda: body['blocks'][2]['text'] == {
                        'type': 'mrkdwn', 'text': f'<{link}|Open in ErrorEngine>'},
                    }[channel.channel_type]()

    def test_many_errors(self, app, channel):
        """The first ones, and how many more."""
        body = received(channel, make_query(), [{'ID': i} for i in range(1, 61)], error_ids=list(range(101, 161)))[1]
        if channel.channel_type == 'webhook':
            assert body['errors_count'] == 60 and len(body['errors']) == 50 and body['error_ids'][-1] == 150
        elif channel.channel_type == 'teams':
            facts = [(fact['name'], fact['value']) for fact in body['sections'][0]['facts']]
            assert facts[0] == ('New errors', '60')
            assert facts[-2:] == [('Error 3', 'ID: 3'), ('Others', '...and 57 more')]
        else:
            text = body if channel.channel_type == 'telegram' else body['blocks'][1]['text']['text']
            assert re.search(r'• ID: 5\n(<i>)?\.\.\.and 55 more(</i>)?$', text)

    def test_what_a_chat_would_refuse_is_cut(self, app):
        assert preview({'ID': 1, 'NOTE': 'two\nlines', 'TEAM': 'IT'}) == 'ID: 1 | NOTE: two lines | TEAM: IT'
        assert preview({'A': 'x' * 297}) == f"A: {'x' * 297}" and preview({'A': 'x' * 298}) == f"A: {'x' * 296}…"
        blocks = CHANNEL_TYPES['slack']._plain('T' * 151, ['L' * 3001])['blocks']
        assert [len(block['text']['text']) for block in blocks] == [150, 3000]


class TestTheAnswer:

    @pytest.mark.parametrize('status, permanent', [(400, True), (404, True), (410, True), (408, False), (429, False),
                                                   (500, False), (503, False)])
    def test_a_refusal_is_for_good_or_not(self, status, permanent):
        assert ChannelType.http_failure(status, 'Why') == Sent(False, f'HTTP {status} Why', permanent)

    def test_a_server_that_does_not_answer_may_have_taken_it(self, channel):
        """
        no_answer, which counts as an attempt: each one may deliver one more message. Not when the server was not even
        reached.
        """
        for error, no_answer in ((requests.ReadTimeout('Too long'), True), (requests.ConnectionError('No'), False)):
            sent, _ = received(channel, make_query(no_answer), [PED], error=error)
            assert sent == Sent(False, str(error), no_answer=no_answer)
            assert (channel.last_error, channel.total_sent) == (str(error), 0)

    @pytest.mark.parametrize('channel, answer, says', [
        ('telegram', {'body': {'ok': False, 'description': 'Bad Request: chat not found'}, 'status': 400},
         'Bad Request: chat not found'), ('telegram', {'body': b'<html>', 'status': 400}, 'HTTP 400'),
        ('slack', {'body': b'no_service', 'status': 404, 'reason': 'Not Found'}, 'HTTP 404 Not Found: no_service'),
        ('slack', {'body': b'<html>\n<p>no</p>', 'status': 403, 'reason': 'Forbidden'}, 'HTTP 403 Forbidden'),
        ('webhook', {'body': b'nothing at /hook', 'status': 410, 'reason': 'Gone'}, 'HTTP 410 Gone: nothing at /***'),
    ], indirect=['channel'])
    def test_why_it_refused(self, channel, answer, says):
        assert received(channel, make_query(), [PED], answer)[0] == Sent(False, says, permanent=True)

    @pytest.mark.parametrize('channel', ['webhook', 'teams', 'slack'], indirect=True)
    def test_a_redirect_is_not_followed(self, channel):
        """It would take the message, and the headers, to a server that the check of the address has not seen."""
        sent, _ = received(channel, make_query(), [PED], {'status': 307, 'Location': 'http://169.254.169.254/x'})
        assert not sent.success and sent.permanent
        assert 'the webhook redirects to http://169.254.169.254/x' in sent.message
        assert received.request[1]['allow_redirects'] is False
        assert received(channel, make_query('Other'), [PED], {'status': 202})[0].success   # Accepted, from Workflows

    def test_a_mistake_in_the_sending_is_a_failure_of_the_channel(self, app):
        channel = make_channel('Hook')
        channel.config = '{"url": 5}'
        assert notification_service.send_to_channel(channel, make_query(), [PED]).success is False


def test_what_each_type_declares(app):
    for name, kind in CHANNEL_TYPES.items():
        assert kind.name == name and all((kind.label, kind.short_name, kind.icon, kind.color, kind.tint, kind.guide))
        assert kind.fields and kind.send != ChannelType.send
    # A name is secret for every type, or for none
    secret = {field.name for kind in CHANNEL_TYPES.values() for field in kind.fields if field.secret}
    assert CHANNEL_CLEAR == ('method', 'chat_id') and not secret & {*CHANNEL_CLEAR}
    channel = NotificationChannel(name='Bot', channel_type='telegram')
    channel.set_config({'bot_token': '1:secret', 'chat_id': '-100'})
    stored = channel.stored_config()
    assert stored['chat_id'] == '-100' and stored['bot_token'].startswith(PREFIX)


def test_the_links_in_the_emails(app):
    query = make_query()
    for address, page in (('', None), ('https://errors.example.com', 'https://errors.example.com/errors?query_id=1')):
        app.config['URL'] = address
        with edges.email_delivery(return_value={}) as deliver:
            email_service.send_error_notification(query=query, errors=[PED], columns=['ID'], recipients=['a@x.it'])
        html, text = deliver.call_args.args[2:4]
        assert re.findall(r'<a href="([^"]+)"[^>]*>Open in ErrorEngine</a>', html) == ([page] if page else [])
        assert (f'\nOpen in ErrorEngine: {page}' in text) is bool(page)
