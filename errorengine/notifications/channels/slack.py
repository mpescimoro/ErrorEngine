"""Slack: a message in plain text at the address of an Incoming Webhook."""
from errorengine.utils import format_local_now
from .base import CardChannel, Field, Guide, preview


class Slack(CardChannel):
    name = 'slack'
    label = 'Slack'
    short_name = 'Slack'
    icon = 'bi-slack'
    color = '#4a154b'
    tint = '#f4ede4'
    fields = (
        Field('webhook_url', 'Webhook URL', input='url', secret=True, mono=True,
              placeholder='https://hooks.slack.com/services/...',
              help='A Slack app with Incoming Webhooks turned on → Add New Webhook to Workspace → the channel → '
                   'webhook URL.'),
    )
    guide = Guide('Slack', 'Incoming Webhooks',
                  'Messages in a Slack channel through an Incoming Webhook. The values of the errors arrive as plain '
                  'text.',
                  ('Create a Slack app and turn on Incoming Webhooks',
                   'Add New Webhook to Workspace, choose the channel', 'Copy the webhook URL'),
                  link=('Slack guide', 'https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks'))

    def card(self, message):
        if not message.about_errors:
            return self._plain(message.title, message.lines, link=message.link)
        errors, reminder, query = message.errors, message.reminder, message.query
        lines = [
            f"Query: {query.name}",
            f"{'Errors still active' if reminder else 'New errors'}: {len(errors)}",
            f"Time: {format_local_now('%d/%m/%Y %H:%M')}",
        ]
        if errors:
            lines.append("")
            lines += [f"• {preview(error)}" for error in errors[:5]]
            if len(errors) > 5:
                lines.append(f"...and {len(errors) - 5} more")
        title = "ErrorEngine: reminder" if reminder else "ErrorEngine"
        summary = f"{len(errors)} {'errors still active' if reminder else 'new errors'} in {query.name}"
        return self._plain(title, lines, summary, message.link)

    @staticmethod
    def _plain(title: str, lines: list, summary: str = None, link: str = '') -> dict:
        """
        In plain text, so that a value with * or <...> in it does not format, mention or link; the link to
        ErrorEngine apart. The notification shows the title, and the summary after it.
        """
        def markup_off(text: str) -> str:
            # In the notification text Slack reads &, < and > as markup: <!channel> would call everyone
            return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        blocks = [
            {'type': 'header', 'text': {'type': 'plain_text', 'text': title[:150], 'emoji': False}},
            {'type': 'section', 'text': {'type': 'plain_text', 'text': '\n'.join(lines)[:3000], 'emoji': False}},
        ]
        if link:
            blocks.append({'type': 'section', 'text': {'type': 'mrkdwn', 'text': f'<{link}|Open in ErrorEngine>'}})
        return {'text': markup_off(f"{title}: {summary}" if summary else title), 'blocks': blocks}
