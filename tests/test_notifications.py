"""
Notification delivery tests: email per recipient, recording who received each
error, channels sent only once and their messages, queries with channels only.
"""
import json
import re
from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from errorengine.models import db, RoutingRule, ErrorRecord, NotificationChannel
from errorengine.notifications.channels import CHANNEL_TYPES
from errorengine.notifications.channels.base import Message, Sent
from errorengine.utils import get_utc_now
from tests import edges
from tests.helpers import make_query, read


def every_channel_takes_them(query, errors, channel_ids=None, reminder=False, error_ids=None):
    """The answer of send_to_all_channels when every channel of the query takes the errors."""
    results = [{**asdict(Sent(True, 'OK')), 'channel_name': channel.name, 'channel_id': channel.id}
               for channel in query.notification_channels if channel_ids is None or channel.id in channel_ids]
    return {'total': len(results), 'success': len(results), 'results': results}


def emails_sent(mock_send):
    """[(recipients, error IDs)] for each email sent, in order."""
    return [(tuple(c.kwargs['recipients']), [e['ID'] for e in c.kwargs['errors']])
            for c in mock_send.call_args_list]


ERRORS = [
    {'ID': 1, 'TEAM': 'PED'},
    {'ID': 2, 'TEAM': 'IT'},
    {'ID': 3, 'TEAM': 'PED'},
]

# As in production: the helpdesk is in every rule and in the default recipients
ROUTING_HELPDESK = dict(
    routing_enabled=True, routing_no_match_action='send_default', routing_default_recipients='helpdesk@x.it',
    rules=[('user.ped@x.it, helpdesk@x.it', [('TEAM', 'PED')]),
           ('user1.it@x.it, user2.it@x.it, helpdesk@x.it', [('TEAM', 'IT')])],
)


def make_old_error(query):
    """An error notified 5 hours ago: a reminder is due."""
    error = ErrorRecord(query_id=query.id, email_sent=True,
                        error_hash=ErrorRecord.calculate_hash(ERRORS[0], query.get_key_fields_list()),
                        email_sent_at=get_utc_now() - timedelta(hours=5))
    error.set_error_data(ERRORS[0])
    db.session.add(error)
    db.session.commit()
    return error


def remind(query, errors=ERRORS):
    """The reminders of these errors, as records not saved with ids from 11: (emails, channel deliveries, those of
    the errors that reached somebody)."""
    from errorengine.monitor_service import monitor_service
    records = [ErrorRecord(id=error_id, query_id=query.id) for error_id in range(11, 11 + len(errors))]
    for record, error in zip(records, errors):
        record.set_error_data(error)
    return monitor_service._send_reminders(query, records, ['ID'])


@pytest.fixture
def channel(app):
    channel = NotificationChannel(name='Telegram', channel_type='telegram', config='{}')
    db.session.add(channel)
    db.session.commit()
    return channel


@pytest.fixture
def send_email():
    with edges.emails(return_value={'success': True}) as mock_send:
        yield mock_send


@pytest.fixture
def send_channels():
    with edges.channels_send(side_effect=every_channel_takes_them) as mock_send:
        yield mock_send


class TestEmailDelivery:
    """Emails: one for everyone with routing off, one per recipient with routing on, or per error."""

    def test_routing_off_one_email_to_everyone(self, app, send_email, send_channels):
        query = make_query(email_recipients='a@x.it, b@x.it')

        assert remind(query) == (1, 0, {0, 1, 2})
        assert emails_sent(send_email) == [(('a@x.it', 'b@x.it'), [1, 2, 3])]

    def test_routing_one_email_per_recipient(self, app, send_email, send_channels):
        query = make_query(**ROUTING_HELPDESK)

        assert remind(query) == (4, 0, {0, 1, 2})
        assert sorted(emails_sent(send_email)) == [
            (('helpdesk@x.it',), [1, 2, 3]),
            (('user.ped@x.it',), [1, 3]),
            (('user1.it@x.it',), [2]),
            (('user2.it@x.it',), [2]),
        ]

    def test_per_error_one_email_per_error_and_recipient(self, app, send_email, send_channels):
        query = make_query(routing_aggregation='per_error', **ROUTING_HELPDESK)

        assert remind(query) == (7, 0, {0, 1, 2})   # helpdesk 3 + PED user 2 + 2 IT users x 1


class TestRecordedRecipients:
    """For each error, who received the notification is recorded."""

    @edges.source()
    def test_each_error_has_its_recipients(self, mock_execute, app, send_email, send_channels):
        from errorengine.monitor_service import monitor_service
        query = make_query(**ROUTING_HELPDESK)
        mock_execute.return_value = read(['ID', 'TEAM'], ERRORS)

        monitor_service.check_query(query, force=True)

        notified = {e.get_error_data()['ID']: e.get_notified_to()
                    for e in ErrorRecord.query.filter_by(query_id=query.id)}
        # Specific recipients first, the helpdesk (present in every rule) last
        assert notified == {
            1: ['user.ped@x.it', 'helpdesk@x.it'],
            2: ['user1.it@x.it', 'user2.it@x.it', 'helpdesk@x.it'],
            3: ['user.ped@x.it', 'helpdesk@x.it'],
        }

    @edges.source()
    def test_error_of_several_teams_in_configuration_order(self, mock_execute, app, send_email, send_channels):
        """An error that matches two rules: addresses in configuration order, the helpdesk last."""
        from errorengine.monitor_service import monitor_service
        query = make_query(routing_enabled=True, routing_default_recipients='helpdesk@x.it', rules=[
            ('anna@x.it, luca@x.it, helpdesk@x.it', [('USER', 'USER01')]),
            ('giulia@x.it, anna@x.it, helpdesk@x.it', [('USER', 'USER01')]),
        ])
        mock_execute.return_value = read(['ID', 'USER'], [{'ID': 1, 'USER': 'USER01'}])

        monitor_service.check_query(query, force=True)

        assert ErrorRecord.query.filter_by(query_id=query.id).one().get_notified_to() == \
            ['anna@x.it', 'luca@x.it', 'giulia@x.it', 'helpdesk@x.it']

    @edges.source()
    def test_routing_off_all_recipients_in_configuration_order(self, mock_execute, app, send_email, send_channels):
        from errorengine.monitor_service import monitor_service
        query = make_query(email_recipients='b@x.it, a@x.it, c@x.it')
        mock_execute.return_value = read(['ID', 'TEAM'], [ERRORS[0]])

        monitor_service.check_query(query, force=True)

        assert ErrorRecord.query.filter_by(query_id=query.id).one().get_notified_to() == \
            ['b@x.it', 'a@x.it', 'c@x.it']

    @edges.source()
    def test_failed_email_recipient_not_recorded(self, mock_execute, app, send_channels):
        from errorengine.monitor_service import monitor_service
        query = make_query(**ROUTING_HELPDESK)
        mock_execute.return_value = read(['ID', 'TEAM'], [ERRORS[1]])

        def send(**kwargs):
            return {'success': kwargs['recipients'] != ['user2.it@x.it']}

        with edges.emails(side_effect=send):
            monitor_service.check_query(query, force=True)

        assert ErrorRecord.query.filter_by(query_id=query.id).one().get_notified_to() == \
            ['user1.it@x.it', 'helpdesk@x.it']

    @edges.source()
    def test_reminder_adds_the_new_recipients(self, mock_execute, app, send_email, send_channels):
        """If the rules change, whoever receives the reminder is added to the list."""
        from errorengine.monitor_service import monitor_service
        query = make_query(reminder_enabled=True, reminder_interval_minutes=60, reminder_max_count=3,
                           **ROUTING_HELPDESK)
        mock_execute.return_value = read(['ID', 'TEAM'], [ERRORS[0]])
        monitor_service.check_query(query, force=True)
        error = ErrorRecord.query.filter_by(query_id=query.id).one()
        assert error.get_notified_to() == ['user.ped@x.it', 'helpdesk@x.it']

        # New recipient in the PED rule, and the reminder is due
        rule = RoutingRule.query.filter_by(query_id=query.id, priority=0).one()
        rule.recipients = 'new.ped@x.it, user.ped@x.it, helpdesk@x.it'
        error.email_sent_at = get_utc_now() - timedelta(hours=2)
        db.session.commit()
        query.locked_at = None
        monitor_service.check_query(query, force=True)

        assert error.reminder_count == 1
        assert error.get_notified_to() == ['new.ped@x.it', 'user.ped@x.it', 'helpdesk@x.it']

    @edges.source()
    def test_channel_only_no_address(self, mock_execute, app, channel, send_email, send_channels):
        from errorengine.monitor_service import monitor_service
        query = make_query(channels=[channel], email_recipients='')
        mock_execute.return_value = read(['ID', 'TEAM'], [ERRORS[0]])

        monitor_service.check_query(query, force=True)

        error = ErrorRecord.query.filter_by(query_id=query.id).one()
        assert error.get_notified_to() == []
        assert error.email_sent is True


class TestChannels:
    """
    Channels (Telegram, Teams, webhook): a single delivery, even without email;
    messages they accept and their answers read correctly.
    """

    def test_channel_sent_once_with_several_recipients(self, app, channel, send_email, send_channels):
        query = make_query(channels=[channel], email_recipients='a@x.it, b@x.it')

        assert remind(query) == (1, 1, {0, 1, 2})
        assert send_channels.call_count == 1
        assert send_channels.call_args.args[1] == ERRORS

    def test_with_routing_a_channel_gets_the_errors_of_its_rules(self, app, channel, send_email, send_channels):
        """In no rule it gets nothing; named by the PED rule, the PED errors."""
        query = make_query(channels=[channel], **ROUTING_HELPDESK)
        assert remind(query) == (4, 0, {0, 1, 2})
        assert send_channels.call_count == 0

        query.routing_rules[0].channel_ids = str(channel.id)
        assert remind(query) == (4, 1, {0, 1, 2})
        assert send_channels.call_args.args[1] == [ERRORS[0], ERRORS[2]]
        assert send_channels.call_args.kwargs['error_ids'] == [11, 13]

    def test_channel_only_without_email_recipients(self, app, channel, send_email, send_channels):
        query = make_query(channels=[channel], email_recipients='')

        assert remind(query) == (0, 1, {0, 1, 2})
        assert send_email.call_count == 0
        assert send_channels.call_count == 1

    @edges.source()
    def test_no_delivery_errors_not_notified(self, mock_execute, app, channel, send_email):
        """If the channel fails, the error is not marked as notified."""
        from errorengine.monitor_service import monitor_service
        query = make_query(channels=[channel], email_recipients='')
        mock_execute.return_value = read(['ID', 'TEAM'], [ERRORS[0]])

        with edges.channel_send(return_value=Sent(False, 'HTTP 503')):
            monitor_service.check_query(query, force=True)

        assert ErrorRecord.query.filter_by(query_id=query.id).one().email_sent is False

    def test_teams_202_response_is_a_successful_delivery(self, app):
        with edges.http_post(return_value=edges.answer(status=202)):
            assert CHANNEL_TYPES['teams']().post_card('https://example.invalid/workflow', {}).success is True

    def test_telegram_converts_html_characters(self, app):
        query = MagicMock(name='Q')
        query.name = 'Orders <B2B>'
        with edges.http_post() as post:
            post.return_value.json.return_value = {'ok': True}
            message = Message(query, 'errors_detected', errors=[{'NOTE': 'qty < 0 & stock > 5'}])
            CHANNEL_TYPES['telegram']().send({'bot_token': 'T', 'chat_id': '1'}, message)
        message = post.call_args.kwargs['json']['text']
        assert 'Orders &lt;B2B&gt;' in message
        assert 'qty &lt; 0 &amp; stock &gt; 5' in message
        assert message.startswith('<b>ErrorEngine</b>')

    def test_webhook_with_decimal_values(self, app):
        query = MagicMock(id=1, description='')
        query.name = 'IBM i'
        with edges.http_request(return_value=edges.answer()) as request:
            message = Message(query, 'errors_detected', errors=[{'AMOUNT': Decimal('12.50')}])
            result = CHANNEL_TYPES['webhook']().send({'url': 'https://example.invalid/hook'}, message)
        assert result.success is True
        assert json.loads(request.call_args.kwargs['data'])['errors'] == [{'AMOUNT': '12.50'}]

    def test_new_errors_reach_the_channels_with_their_ids(self, app, channel, send_email, send_channels):
        from errorengine.monitor_service import monitor_service
        query = make_query(channels=[channel], email_recipients='')
        with edges.source(return_value=read(['ID', 'TEAM'], ERRORS[:2])):
            monitor_service.check_query(query, force=True)
        ids = [e.id for e in ErrorRecord.query.filter_by(query_id=query.id).order_by(ErrorRecord.id)]
        assert send_channels.call_args.kwargs['error_ids'] == ids
        assert not send_channels.call_args.kwargs.get('reminder')


CHANNEL_CONFIGS = {
    'webhook': {'url': 'https://example.invalid/hook'},
    'telegram': {'bot_token': 'T', 'chat_id': '1'},
    'teams': {'webhook_url': 'https://example.invalid/workflow'},
    'slack': {'webhook_url': 'https://hooks.slack.example/services/T/B/X'},
}


def received_by(channel_type, query, errors=ERRORS[:2], **kwargs):
    """What the channel receives: the webhook JSON, the Telegram text, the Teams card or the Slack message."""
    from errorengine.notifications.notification_service import notification_service
    channel = NotificationChannel(name=channel_type, channel_type=channel_type,
                                  config=json.dumps(CHANNEL_CONFIGS[channel_type]))
    db.session.add(channel)
    db.session.commit()
    with edges.http_request(return_value=edges.answer()) as request, \
         edges.http_post(return_value=edges.answer({'ok': True})) as post:
        assert notification_service.send_to_channel(channel, query, errors, **kwargs).success is True
    if channel_type == 'webhook':
        return json.loads(request.call_args.kwargs['data'])
    if channel_type == 'telegram':
        return post.call_args.kwargs['json']['text']
    return json.loads(post.call_args.kwargs['data'])


class TestChannelMessages:
    """Webhooks, Telegram, Teams and Slack tell reminders from new errors; webhooks carry the error ids."""

    def test_webhook(self, app):
        query = make_query()
        payload = received_by('webhook', query, error_ids=[7, 8])
        assert payload['event'] == 'errors_detected'
        assert payload['errors'] == ERRORS[:2] and payload['error_ids'] == [7, 8]
        assert payload['errors_count'] == 2
        # UTC, and it says so
        assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', payload['timestamp'])
        payload = received_by('webhook', query, reminder=True, error_ids=[7, 8])
        assert payload['event'] == 'errors_reminder' and payload['error_ids'] == [7, 8]
        # The ids follow the errors sent: the first 50
        rows = [{'ID': i} for i in range(60)]
        payload = received_by('webhook', query, errors=rows, error_ids=list(range(100, 160)))
        assert payload['errors_count'] == 60
        assert len(payload['errors']) == len(payload['error_ids']) == 50
        assert payload['error_ids'][-1] == 149

    def test_telegram(self, app):
        query = make_query()
        new = received_by('telegram', query)
        reminder = received_by('telegram', query, reminder=True)
        assert new.splitlines()[0] != reminder.splitlines()[0]
        assert 'reminder' in reminder.splitlines()[0].lower()
        assert '<b>Time:</b>' in new and 'Data:' not in new

    def test_teams(self, app):
        query = make_query()
        new = received_by('teams', query)['sections'][0]
        reminder = received_by('teams', query, reminder=True)['sections'][0]
        assert new['activitySubtitle'] != reminder['activitySubtitle']
        assert 'reminder' in reminder['activitySubtitle'].lower()
        assert [f['name'] for f in new['facts']][:2] == ['New errors', 'Time']
        # Values of the source as text: [text](address) is not a link
        assert new['markdown'] is False and reminder['markdown'] is False

    def test_slack(self, app):
        """Plain text: a value with * or <...> does not format, mention or link."""
        query = make_query(name='Orders <!channel>')
        errors = [{'ID': 1, 'NOTE': '*bold* <https://x.example|click>'}, *[{'ID': i} for i in range(2, 8)]]
        new = received_by('slack', query, errors)
        reminder = received_by('slack', query, errors, reminder=True)
        assert new['text'] == 'ErrorEngine: 7 new errors in Orders &lt;!channel&gt;'
        assert reminder['blocks'][0]['text']['text'] == 'ErrorEngine: reminder'
        assert all(block['text']['type'] == 'plain_text' and block['text']['emoji'] is False
                   for message in (new, reminder) for block in message['blocks'])
        lines = new['blocks'][1]['text']['text'].splitlines()
        assert lines[:2] == ['Query: Orders <!channel>', 'New errors: 7']
        assert lines[4] == '• ID: 1 | NOTE: *bold* <https://x.example|click>'
        assert lines[-2:] == ['• ID: 5', '...and 2 more']

    def test_slack_says_why_it_refused(self, app):
        with edges.http_post(return_value=edges.answer(b'no_service', 404, 'Not Found')):
            result = CHANNEL_TYPES['slack']().post_card('https://hooks.slack.example/services/T/B/X', {})
        assert result == Sent(False, 'HTTP 404 Not Found: no_service', permanent=True)
        # A word or two: not the page of a proxy
        for page in (b'<html>\n<p>no</p>', b'x' * 101):
            with edges.http_post(return_value=edges.answer(page, 502, 'Bad Gateway')):
                result = CHANNEL_TYPES['slack']().post_card('https://hooks.slack.example/services/T/B/X', {})
            assert result == Sent(False, 'HTTP 502 Bad Gateway')

    def test_teams_and_slack_do_not_follow_redirects(self, app):
        """Followed, a redirect would take the errors to a server the address check has not seen."""
        with edges.http_post(return_value=edges.answer(status=307, Location='http://169.254.169.254/x')) as post:
            result = CHANNEL_TYPES['slack']().post_card('https://hooks.slack.example/services/T/B/X', {})
        assert post.call_args.kwargs['allow_redirects'] is False
        assert result.permanent and 'redirects to http://169.254.169.254/x' in result.message

    def test_slack_failing_query_alert(self, app):
        from errorengine.notifications.notification_service import notification_service
        query = make_query()
        query.notification_channels.append(NotificationChannel(
            name='Slack', channel_type='slack', config=json.dumps(CHANNEL_CONFIGS['slack'])))
        db.session.commit()
        with edges.http_post(return_value=edges.answer()) as post:
            sent = notification_service.send_system_message(query, 'monitor_failed', 'Failing', ['Last error: <x>'])
        message = json.loads(post.call_args.kwargs['data'])
        assert sent == {'total': 1, 'success': 1}
        assert message['text'] == 'Failing' and message['blocks'][1]['text']['text'] == 'Last error: <x>'

    def test_teams_failing_query_alert_is_text(self, app):
        from errorengine.notifications.notification_service import notification_service
        query = make_query()
        query.notification_channels.append(NotificationChannel(
            name='Teams', channel_type='teams', config=json.dumps(CHANNEL_CONFIGS['teams'])))
        db.session.commit()
        with edges.http_post(return_value=edges.answer()) as post:
            notification_service.send_system_message(query, 'monitor_failed', 'Failing', ['Last error: [x](y)'])
        assert json.loads(post.call_args.kwargs['data'])['sections'][0]['markdown'] is False

    def test_webhook_failing_query_alert_in_utc(self, app):
        from errorengine.notifications.notification_service import notification_service
        query = make_query()
        query.notification_channels.append(NotificationChannel(
            name='Hook', channel_type='webhook', config=json.dumps(CHANNEL_CONFIGS['webhook'])))
        db.session.commit()
        with edges.http_request(return_value=edges.answer()) as request:
            notification_service.send_system_message(query, 'monitor_failed', 'Failing', ['Last error: x'])
        payload = json.loads(request.call_args.kwargs['data'])
        assert payload['event'] == 'monitor_failed'
        assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', payload['timestamp'])

    def test_no_links_to_errorengine_unless_it_knows_its_address(self, app):
        from errorengine.notifications.email_service import email_service
        query = make_query()
        assert 'url' not in received_by('webhook', query)
        assert 'http' not in received_by('telegram', query)
        assert 'http' not in json.dumps(received_by('teams', query)['sections'])
        with patch.object(email_service, '_deliver') as deliver:
            email_service.send_error_notification(query, ERRORS[:1], ['ID', 'TEAM'], ['a@x.it'])
        assert 'href=' not in deliver.call_args.args[2] and 'Open in' not in deliver.call_args.args[3]

    def test_the_links_to_errorengine(self, app):
        """With ERRORENGINE_URL: to the active errors of the query, or to the query an alert is about."""
        from errorengine.notifications.email_service import email_service
        from errorengine.notifications.notification_service import notification_service
        app.config['URL'] = 'https://errors.example.com'
        query = make_query()
        errors, page = (f'https://errors.example.com/{path}' for path in (f'errors?query_id={query.id}',
                                                                         f'queries/{query.id}'))
        channels = [NotificationChannel(name=kind, channel_type=kind, config=json.dumps(config), is_active=True)
                    for kind, config in CHANNEL_CONFIGS.items()]

        def alert(about):
            """What the four channels receive for a message of the service, by type."""
            with edges.http_request(return_value=edges.answer()) as request, \
                 edges.http_post(return_value=edges.answer({'ok': True})) as post:
                post.side_effect = lambda *args, **kwargs: edges.answer({'ok': True})
                notification_service.send_system_message(about, 'monitor_failed', 'Failing', ['x'], channels=channels)
            telegram, teams, slack = post.call_args_list
            return {'webhook': json.loads(request.call_args.kwargs['data']),
                    'telegram': telegram.kwargs['json']['text'],
                    'teams': json.loads(teams.kwargs['data']), 'slack': json.loads(slack.kwargs['data'])}

        def links(received):
            assert received['telegram'].splitlines()[-2:-1] == [''] and len(received['teams']['sections']) == 2
            assert received['slack']['blocks'][-1]['text']['type'] == 'mrkdwn'
            return {received['webhook']['url'], received['telegram'].splitlines()[-1].split('ErrorEngine: ')[1],
                    re.fullmatch(r'\[Open in ErrorEngine\]\((.+)\)', received['teams']['sections'][1]['text'])[1],
                    re.fullmatch(r'<(.+)\|Open in ErrorEngine>', received['slack']['blocks'][-1]['text']['text'])[1]}

        assert links({kind: received_by(kind, query) for kind in CHANNEL_CONFIGS}) == {errors}
        assert links(alert(query)) == {page}
        # About ErrorEngine itself, or about a query that is not saved: the dashboard
        assert links(alert(SimpleNamespace(id=None, name='ErrorEngine', description=''))) == {
            'https://errors.example.com/'}
        with patch.object(email_service, '_deliver', return_value={}) as deliver, \
             patch.object(email_service, 'is_enabled', return_value=True):
            email_service.send_error_notification(query, ERRORS[:1], ['ID', 'TEAM'], ['a@x.it'])
            email_service.send_system_notification(['a@x.it'], 'S', 'T', ['line'], query, 'monitor_failed')
        for sent, link in zip(deliver.call_args_list, (errors, page), strict=True):
            html, text = sent.args[2:4]
            assert re.findall(r'<a href="([^"]+)"[^>]*>Open in ErrorEngine</a>', html) == [link]
            assert f'\nOpen in ErrorEngine: {link}' in text

    def test_reminders_reach_the_channels_as_reminders(self, app, channel, send_email, send_channels):
        from errorengine.monitor_service import monitor_service
        query = make_query(channels=[channel], email_recipients='', reminder_enabled=True,
                           reminder_interval_minutes=60, reminder_max_count=3)
        error = make_old_error(query)
        monitor_service._process_reminders(query, ['ID'])
        assert send_channels.call_args.kwargs['reminder'] is True
        assert send_channels.call_args.kwargs['error_ids'] == [error.id]


class TestWhatEachTypeSends:
    """
    What each type of channel sends, whole, for new errors and for a message of the service; and the counters of
    a channel, which count the notifications only.
    """
    ERRORS = [{'ID': 1, 'NOTE': 'qty < 0 & <!channel>'}, {'ID': 2, 'NOTE': 'x' * 290}]
    QUERY = {'id': 1, 'name': 'Orders <B2B>', 'description': 'The orders'}
    NEW = {
        'webhook': {'event': 'errors_detected', 'timestamp': '2026-11-27T09:30:15Z', 'query': QUERY, 'errors_count': 2,
                    'errors': ERRORS, 'error_ids': [7, 8]},
        'telegram': ('<b>ErrorEngine</b>\n\n<b>Query:</b> Orders &lt;B2B&gt;\n<b>New errors:</b> 2\n'
                     '<b>Time:</b> 27/11/2026 09:30\n\n<b>Details:</b>\n'
                     '• ID: 1 | NOTE: qty &lt; 0 &amp; &lt;!channel&gt;\n'
                     f"• ID: 2 | NOTE: {'x' * 285}…"),
        'teams': {'@type': 'MessageCard', '@context': 'http://schema.org/extensions', 'themeColor': 'd63384',
                  'summary': 'ErrorEngine: 2 new errors', 'sections': [{
                      'activityTitle': 'Orders <B2B>', 'activitySubtitle': 'New errors detected',
                      'facts': [{'name': 'New errors', 'value': '2'}, {'name': 'Time', 'value': '27/11/2026 09:30'},
                                {'name': 'Error 1', 'value': 'ID: 1 | NOTE: qty < 0 & <!channel>'},
                                {'name': 'Error 2', 'value': f"ID: 2 | NOTE: {'x' * 285}…"}],
                      'markdown': False}]},
        'slack': {'text': 'ErrorEngine: 2 new errors in Orders &lt;B2B&gt;', 'blocks': [
            {'type': 'header', 'text': {'type': 'plain_text', 'text': 'ErrorEngine', 'emoji': False}},
            {'type': 'section', 'text': {'type': 'plain_text', 'emoji': False, 'text': (
                'Query: Orders <B2B>\nNew errors: 2\nTime: 27/11/2026 09:30\n\n• ID: 1 | NOTE: qty < 0 & <!channel>\n'
                f"• ID: 2 | NOTE: {'x' * 285}…")}}]},
    }
    ALERT = {
        'webhook': {'event': 'monitor_failed', 'timestamp': '2026-11-27T09:30:15Z', 'query': QUERY,
                    'title': 'Failing <x>', 'message': 'Last error: <y>\nAgain'},
        'telegram': '<b>Failing &lt;x&gt;</b>\n\nLast error: &lt;y&gt;\nAgain',
        'teams': {'@type': 'MessageCard', '@context': 'http://schema.org/extensions', 'themeColor': 'd63384',
                  'summary': 'Failing <x>',
                  'sections': [{'activityTitle': 'Failing <x>', 'text': 'Last error: <y>\n\nAgain',
                                'markdown': False}]},
        'slack': {'text': 'Failing &lt;x&gt;', 'blocks': [
            {'type': 'header', 'text': {'type': 'plain_text', 'text': 'Failing <x>', 'emoji': False}},
            {'type': 'section', 'text': {'type': 'plain_text', 'text': 'Last error: <y>\nAgain', 'emoji': False}}]},
    }

    @pytest.mark.parametrize('kind', ['webhook', 'telegram', 'teams', 'slack'])
    def test_new_errors_and_a_message_of_the_service(self, app, kind):
        from datetime import datetime, timezone
        from errorengine.notifications.notification_service import notification_service

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                moment = datetime(2026, 11, 27, 9, 30, 15, tzinfo=timezone.utc)
                return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

        channel = NotificationChannel(name=kind, channel_type=kind, config=json.dumps(CHANNEL_CONFIGS[kind]))
        query = make_query(name='Orders <B2B>', description='The orders', channels=[channel])
        sent = []
        with edges.clock(Clock), edges.http_request() as request, edges.http_post() as post:
            answer = {'body': {'ok': True}, 'status': 200}
            for call in (request, post):
                call.side_effect = lambda *args, **kwargs: (sent.append(kwargs), edges.answer(**answer))[1]
            assert notification_service.send_to_channel(channel, query, self.ERRORS, error_ids=[7, 8]).success
            assert (channel.total_sent, channel.last_error) == (1, None) and channel.last_sent_at is not None
            notification_service.send_system_message(query, 'monitor_failed', 'Failing <x>',
                                                     ['Last error: <y>', 'Again'])
            # A message of the service that does not get there: the counters stay those of the notifications
            answer.update(body={}, status=500)
            notification_service.send_system_message(query, 'monitor_failed', 'Failing', ['x'])
        assert (channel.total_sent, channel.last_error) == (1, None)
        bodies = [call['json']['text'] if kind == 'telegram' else json.loads(call['data']) for call in sent]
        assert bodies[:2] == [self.NEW[kind], self.ALERT[kind]]


class TestChannelTypes:
    """Each type of channel declares what the pages and the encryption of its settings need."""

    def test_every_type_declares_itself(self):
        from errorengine.notifications.channels import REGISTRY
        from errorengine.notifications.channels.base import ChannelType, Field, Guide
        assert list(CHANNEL_TYPES) == list(REGISTRY)
        for key, kind in CHANNEL_TYPES.items():
            assert kind.name == key and kind.label and kind.short_name and kind.icon and kind.color and kind.tint
            assert kind.fields and all(isinstance(field, Field) for field in kind.fields)
            assert isinstance(kind.guide, Guide)
            assert kind.send is not ChannelType.send and kind.read_form.__func__ is not ChannelType.read_form.__func__

    def test_the_settings_not_declared_secret_are_the_only_ones_in_clear(self, app):
        from errorengine.encryption import PREFIX
        from errorengine.models import CHANNEL_CLEAR
        assert CHANNEL_CLEAR == ('method', 'chat_id')
        channel = NotificationChannel(name='Bot', channel_type='telegram')
        channel.set_config({'bot_token': '1:secret', 'chat_id': '-100'})
        stored = channel.stored_config()
        assert stored['chat_id'] == '-100' and stored['bot_token'].startswith(PREFIX)

    def test_a_setting_secret_in_one_type_is_secret_in_all(self):
        """The settings in clear are one list for all the types: a url in clear for a new type would be for webhooks."""
        from errorengine.notifications.channels import CLEAR_SETTINGS
        secret = {field.name for kind in CHANNEL_TYPES.values() for field in kind.fields if field.secret}
        assert secret & set(CLEAR_SETTINGS) == set()


class TestEmailFromTheScheduler:
    """Emails are created by the scheduler, outside a web request."""

    def test_email_created_outside_a_request(self, app):
        """Template context processors (e.g. the signed-in user) must not block emails."""
        from flask import has_request_context
        from errorengine.notifications.email_service import email_service
        query = make_query(email_recipients='a@x.it, b@x.it')
        assert not has_request_context()

        with edges.smtp_ssl() as smtp_ssl, edges.smtp() as smtp:
            result = email_service.send_error_notification(
                query=query, errors=ERRORS, columns=['ID', 'TEAM'],
                recipients=['a@x.it', 'b@x.it'])

        assert result['success'], result.get('message')
        server = (smtp_ssl if smtp_ssl.called else smtp).return_value
        assert server.sendmail.call_args.args[1] == ['a@x.it', 'b@x.it']


class TestReminders:
    """Reminders to channels only, and what they count."""

    def test_a_reminder_that_reaches_nobody_is_not_counted(self, app):
        """It goes out at the next check."""
        from errorengine.monitor_service import monitor_service
        query = make_query(email_recipients='ops@x.it', reminder_enabled=True,
                           reminder_interval_minutes=60, reminder_max_count=3)
        error = make_old_error(query)
        with edges.emails(return_value={'success': False, 'message': 'Connection refused'}):
            assert monitor_service._process_reminders(query, ['ID']) == (0, 0)
        assert (error.reminder_count, error.last_reminder_at) == (0, None)

    def test_channel_only_reminder_updates_the_counters(self, app, channel, send_email, send_channels):
        """Without updating the counters the reminder would go out at every check."""
        from errorengine.monitor_service import monitor_service
        query = make_query(channels=[channel], email_recipients='', reminder_enabled=True,
                           reminder_interval_minutes=60, reminder_max_count=3)
        error = make_old_error(query)

        assert monitor_service._process_reminders(query, ['ID']) == (0, 1)
        assert error.reminder_count == 1
        assert error.last_reminder_at is not None

        # Right after, it must not go out again
        assert monitor_service._process_reminders(query, ['ID']) == (0, 0)
        assert send_channels.call_count == 1

    @edges.source()
    def test_reminders_counted_in_the_log(self, mock_execute, app, channel, send_email, send_channels):
        from errorengine.monitor_service import monitor_service
        query = make_query(channels=[channel], email_recipients='a@x.it', reminder_enabled=True,
                           reminder_interval_minutes=60, reminder_max_count=3)
        make_old_error(query)
        mock_execute.return_value = read(['ID', 'TEAM'], [ERRORS[0]])

        result = monitor_service.check_query(query, force=True)

        assert result['reminders_sent'] == 2   # 1 email + 1 channel
        assert result['emails_sent'] == 1

    def test_a_refused_recipient_is_not_counted_as_reminded(self, app):
        from errorengine.monitor_service import monitor_service
        query = make_query(email_recipients='ops@x.it, bad@x.it', reminder_enabled=True,
                           reminder_interval_minutes=60, reminder_max_count=3)
        error = make_old_error(query)
        with edges.smtp_ssl() as smtp:
            smtp.return_value.sendmail.return_value = {'bad@x.it': (550, b'5.1.1 User unknown')}
            monitor_service._process_reminders(query, ['ID'])
        assert error.get_notified_to() == ['ops@x.it']


class TestMessageLimits:
    """What the channels cut to their limits, the limit itself excluded, and what the sending counts."""

    def test_the_line_of_an_error_is_cut_past_its_limit(self, app):
        """Every column, one after the other on one line, as far as 300 characters go."""
        from errorengine.notifications.channels.base import preview
        assert preview({'ID': 1, 'NOTE': 'two\nlines', 'SITE': 'ROMA', 'TEAM': 'IT'}) == \
            'ID: 1 | NOTE: two lines | SITE: ROMA | TEAM: IT'
        query = make_query()
        telegram = received_by('telegram', query, errors=[{'ID': 'a' * 296}, {'ID': 'b' * 297}])
        lines = telegram.split('\n')
        assert f"• ID: {'a' * 296}" in lines and f"• ID: {'b' * 295}…" in lines
        facts = received_by('teams', query, errors=[{'ID': 'c' * 296}, {'ID': 'd' * 297}])['sections'][0]['facts']
        values = {fact['name']: fact['value'] for fact in facts}
        assert values['Error 1'] == f"ID: {'c' * 296}" and values['Error 2'] == f"ID: {'d' * 295}…"

    def test_the_errors_past_the_first_ones_are_counted(self, app):
        query, errors = make_query(), [{'ID': i} for i in range(1, 8)]
        assert received_by('telegram', query, errors).split('\n')[-2:] == ['• ID: 5', '<i>...and 2 more</i>']
        facts = received_by('teams', query, errors)['sections'][0]['facts']
        assert [(fact['name'], fact['value']) for fact in facts if fact['name'] != 'Time'] == [
            ('New errors', '7'), ('Error 1', 'ID: 1'), ('Error 2', 'ID: 2'), ('Error 3', 'ID: 3'),
            ('Others', '...and 4 more')]
        for sent, name, value in ((3, 'Error 3', 'ID: 3'), (4, 'Others', '...and 1 more')):
            last = received_by('teams', query, errors[:sent])['sections'][0]['facts'][-1]
            assert (last['name'], last['value']) == (name, value)

    def test_slack_title_and_text_are_cut_where_slack_would_refuse_them(self, app):
        from errorengine.notifications.notification_service import notification_service
        query = make_query()
        query.notification_channels.append(NotificationChannel(
            name='Slack', channel_type='slack', config=json.dumps(CHANNEL_CONFIGS['slack'])))
        db.session.commit()
        title = 'T' * 149 + 'xyz'
        with edges.http_post(return_value=edges.answer()) as post:
            notification_service.send_system_message(query, 'monitor_failed', title, ['L' * 2999 + 'xyz'])
        header, text = (block['text']['text'] for block in json.loads(post.call_args.kwargs['data'])['blocks'])
        assert header == 'T' * 149 + 'x' and text == 'L' * 2999 + 'x'

    def test_the_sending_counts_the_channels_reached(self, app):
        from errorengine.notifications.notification_service import notification_service
        good, also_good, down = (NotificationChannel(name=name, channel_type='webhook',
                                                     config=json.dumps({'url': f'https://example.invalid/{name}'}))
                                 for name in ('good', 'also-good', 'down'))
        query = make_query(channels=[good, also_good, down])
        with edges.http_request() as request:
            request.side_effect = lambda method, url, **kwargs: edges.answer(status=500 if 'down' in url else 200)
            result = notification_service.send_to_all_channels(query, ERRORS[:1])
        assert (result['total'], result['success']) == (3, 2)
        assert [(r['channel_name'], r['success']) for r in result['results']] == [
            ('good', True), ('also-good', True), ('down', False)]

    def test_a_service_message_to_a_webhook_uses_its_method_address_and_headers(self, app):
        from errorengine.notifications.notification_service import notification_service
        config = {'url': 'https://example.invalid/alerts', 'method': 'put', 'headers': {'X-Team': 'ops'}}
        query = make_query(channels=[NotificationChannel(name='Hook', channel_type='webhook',
                                                         config=json.dumps(config))])
        with edges.http_request(return_value=edges.answer()) as request:
            result = notification_service.send_system_message(query, 'monitor_failed', 'Failing', ['Last error: x'])
        assert result == {'total': 1, 'success': 1}
        method, url = request.call_args.args
        headers = request.call_args.kwargs['headers']
        assert (method, url) == ('PUT', 'https://example.invalid/alerts')
        assert headers == {'X-Team': 'ops', 'Content-Type': 'application/json'}
