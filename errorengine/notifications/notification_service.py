"""
Sends to the channels, each through its type (channels/): the errors of a query, the reminders, the messages about
ErrorEngine itself and the test.
"""
import logging
from types import SimpleNamespace

from flask import current_app

from errorengine.models import db
from errorengine.notifications.channels import CHANNEL_TYPES
from errorengine.notifications.channels.base import Message, Sent
from errorengine.utils import get_utc_now, redact_secrets

logger = logging.getLogger(__name__)

# What the test of a channel sends
TEST_QUERY = SimpleNamespace(id=0, name='Test query', description='Test message')
TEST_ERRORS = [{'field1': 'value1', 'field2': 'value2'}, {'field1': 'value3', 'field2': 'value4'}]


class NotificationService:

    @staticmethod
    def _send(channel, message: Message) -> Sent:
        """Sends the message through the type of the channel."""
        kind = CHANNEL_TYPES[channel.channel_type]
        try:
            return kind(current_app.config['HTTP_TIMEOUT_SECONDS']).send(channel.get_config(), message)
        except Exception as e:
            logger.error(f"Error sending to {channel.name}: {e}")
            return Sent(False, redact_secrets(str(e)))

    def send_to_channel(self, channel, query, errors: list, reminder: bool = False, error_ids: list = None) -> Sent:
        """
        Sends errors to a channel, and counts the message in its statistics. reminder: the errors were already notified
        and are still active; error_ids: their ids in ErrorEngine, in the same order (sent to webhooks).
        """
        result = self._send(channel, Message(query, 'errors_reminder' if reminder else 'errors_detected',
                                             errors=errors, error_ids=error_ids))
        if result.success:
            channel.total_sent += 1
            channel.last_sent_at = get_utc_now()
        channel.last_error = None if result.success else result.message
        db.session.commit()
        return result

    def send_system_message(self, query, event: str, title: str, lines: list, channels: list) -> bool:
        """
        Sends a message about ErrorEngine itself, for example that a query cannot read its source, to the active ones of
        these channels. Their statistics do not count it. Returns whether one of them got it.
        """
        reached = False
        for channel in channels:
            if channel.is_active:
                result = self._send(channel, Message(query, event, title=title, lines=lines))
                if result.success:
                    reached = True
                else:
                    logger.error(f"Message not sent to {channel.name}: {result.message}")
        return reached

    def test_channel(self, channel) -> Sent:
        """Sends made-up errors to a channel."""
        if not channel.is_active:
            return Sent(False, 'Channel inactive')
        return self.send_to_channel(channel, TEST_QUERY, TEST_ERRORS)


notification_service = NotificationService()
