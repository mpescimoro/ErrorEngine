"""
Notification Service: the errors of a query, the reminders, the messages of the service and the test, to the
channels of the query, each through its type (channels/).
"""
import logging
from dataclasses import asdict

from errorengine.notifications.channels import CHANNEL_TYPES
from errorengine.notifications.channels.base import Message, Sent
from errorengine.utils import get_utc_now, redact_secrets

logger = logging.getLogger(__name__)


class NotificationService:

    def __init__(self, app=None):
        self.app = app
        self.timeout = 30

    def init_app(self, app):
        self.app = app
        self.timeout = app.config['HTTP_TIMEOUT_SECONDS']

    def _send(self, channel, message: Message):
        """The message through the type of the channel; None for a type ErrorEngine does not know."""
        config = channel.get_config()
        kind = CHANNEL_TYPES.get(channel.channel_type)
        return kind(self.timeout).send(config, message) if kind else None

    def send_to_channel(self, channel, query, errors: list, reminder: bool = False,
                        error_ids: list = None) -> Sent:
        """
        Sends errors to a channel, and counts the send on it. reminder: errors already notified and still
        active; error_ids: their ids in ErrorEngine, in the same order (sent to webhooks).
        """
        if not channel.is_active:
            return Sent(False, 'Channel inactive')
        try:
            message = Message(query, 'errors_reminder' if reminder else 'errors_detected', errors=errors,
                              error_ids=error_ids)
            result = self._send(channel, message)
            if result is None:
                return Sent(False, f'Unsupported type: {channel.channel_type}')
            if result.success:
                channel.total_sent += 1
                channel.last_sent_at = get_utc_now()
                channel.last_error = None
            else:
                channel.last_error = result.message
            from errorengine.models import db
            db.session.commit()
            return result
        except Exception as e:
            logger.error(f"Error sending to {channel.name}: {e}")
            return Sent(False, redact_secrets(str(e)))

    def send_to_all_channels(self, query, errors: list, channel_ids=None, reminder: bool = False,
                             error_ids: list = None) -> dict:
        """
        Sends to all the active channels of the query
        (only those in channel_ids, if given: used to retry the channels that failed).
        """
        results = []
        for channel in query.notification_channels:
            if channel_ids is not None and channel.id not in channel_ids:
                continue
            if channel.is_active:
                result = self.send_to_channel(channel, query, errors, reminder, error_ids)
                results.append({**asdict(result), 'channel_name': channel.name, 'channel_id': channel.id})
        success_count = sum(1 for result in results if result['success'])
        return {
            'total': len(results),
            'success': success_count,
            'failed': len(results) - success_count,
            'results': results
        }

    def send_system_message(self, query, event: str, title: str, lines: list) -> dict:
        """
        Service message to the active channels of the query (e.g. query failing or recovered): the counters of
        a channel stay those of the notifications. Returns {'total': channels contacted, 'success': channels
        reached}.
        """
        total = success = 0
        for channel in query.notification_channels:
            if not channel.is_active:
                continue
            total += 1
            try:
                result = (self._send(channel, Message(query, event, title=title, lines=lines))
                          or Sent(False, f'Unsupported type: {channel.channel_type}'))
            except Exception as e:
                result = Sent(False, redact_secrets(str(e)))
            if result.success:
                success += 1
            else:
                logger.error(f"Service message not sent to {channel.name}: {result.message}")
        return {'total': total, 'success': success}

    def test_channel(self, channel) -> Sent:
        """Test with dummy data."""
        class MockQuery:
            id = 0
            name = "Test query"
            description = "Test message"

        test_errors = [
            {'field1': 'value1', 'field2': 'value2'},
            {'field1': 'value3', 'field2': 'value4'}
        ]

        return self.send_to_channel(channel, MockQuery(), test_errors)


notification_service = NotificationService()
