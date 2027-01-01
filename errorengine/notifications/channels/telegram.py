"""Telegram: a message of a bot to a chat, in HTML with the data as entities."""
from html import escape

import requests

from errorengine.utils import format_local_now
from .base import ChannelType, Field, Guide, Sent, preview


class Telegram(ChannelType):
    name = 'telegram'
    label = 'Telegram'
    short_name = 'Telegram'
    icon = 'bi-telegram'
    color = '#0074ad'
    tint = '#e3f2fd'
    fields = (
        Field('bot_token', 'Bot Token', secret=True, mono=True, placeholder='123456789:ABCdefGHI...',
              help='From <a href="https://t.me/BotFather" target="_blank">@BotFather</a>'),
        Field('chat_id', 'Chat ID', mono=True, placeholder='-1001234567890',
              help='Use <a href="https://t.me/userinfobot" target="_blank">@userinfobot</a> to find it'),
    )
    guide = Guide('Telegram', 'Bot API',
                  'Instant notifications through a Telegram bot. You need a bot token and a chat ID.',
                  ('Create a bot with <a href="https://t.me/BotFather" target="_blank">@BotFather</a>',
                   'Get the chat ID with <a href="https://t.me/userinfobot" target="_blank">@userinfobot</a>',
                   'Write the token and the chat ID in a new channel'))

    @classmethod
    def read_form(cls, form, kept, problems):
        config = {'bot_token': cls.typed(form, 'bot_token') or kept.get('bot_token', ''),
                  'chat_id': cls.typed(form, 'chat_id')}
        if not (config['bot_token'] and config['chat_id']):
            problems.append('Telegram: bot token and chat ID are both required')
        return config

    def send(self, config, message):
        # The text is HTML (parse_mode), and the data is escaped: Telegram refuses a message with <, > or & left in it
        if message.about_errors:
            text = self._errors_text(message)
        else:
            text = "\n".join([f"<b>{escape(message.title)}</b>", ""] + [escape(line) for line in message.lines])
        if message.link:
            # The address in full: Telegram does not make a link of one without a dot, such as http://server:5000
            text += f"\n\nOpen in ErrorEngine: {escape(message.link)}"
        return self._send_text(config.get('bot_token'), config.get('chat_id'), text)

    @staticmethod
    def _errors_text(message) -> str:
        errors, reminder = message.errors, message.reminder
        lines = [
            "<b>ErrorEngine: reminder</b>" if reminder else "<b>ErrorEngine</b>",
            "",
            f"<b>Query:</b> {escape(message.query.name)}",
            f"<b>{'Errors still active' if reminder else 'New errors'}:</b> {len(errors)}",
            f"<b>Time:</b> {format_local_now('%d/%m/%Y %H:%M')}",
            "",
            "<b>Details:</b>",
            *(f"• {escape(preview(error))}" for error in errors[:5]),
        ]
        if len(errors) > 5:
            lines.append(f"<i>...and {len(errors) - 5} more</i>")
        return "\n".join(lines)

    def _send_text(self, bot_token: str, chat_id: str, text: str) -> Sent:
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = {'chat_id': chat_id, 'text': text, 'parse_mode': 'HTML', 'disable_web_page_preview': True}
        try:
            response = requests.post(url, json=payload, timeout=self.timeout)
            try:
                data = response.json()
            except ValueError:
                data = {}
            if data.get('ok'):
                return Sent(True, 'Sent')
            failure = self.http_failure(response.status_code)
            failure.message = data.get('description') or failure.message
            return failure
        except requests.RequestException as e:
            return self.failed(e, [bot_token])
