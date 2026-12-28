"""Microsoft Teams: a card at the address of a Workflows webhook."""
from errorengine.utils import format_local_now
from .base import CardChannel, Field, Guide, preview


class Teams(CardChannel):
    name = 'teams'
    label = 'Microsoft Teams'
    short_name = 'Teams'
    icon = 'bi-microsoft-teams'
    color = '#6264a7'
    tint = '#ede7f6'
    fields = (
        Field('webhook_url', 'Webhook URL', input='url', secret=True, mono=True,
              placeholder='https://....logic.azure.com/workflows/...',
              help='Workflows in Teams → "Send webhook alerts to a channel" → webhook URL. The old Office 365 '
                   'connector URLs no longer work.'),
    )
    guide = Guide('Microsoft Teams', 'Workflows',
                  'Messages in a Teams channel through a Workflows webhook. Office 365 connectors stopped working in '
                  'May 2026.',
                  ('In Teams, open Workflows', 'Template "Send webhook alerts to a channel", choose team and channel',
                   'Save and copy the webhook URL'),
                  link=('Microsoft guide', 'https://support.microsoft.com/en-us/teams/apps-service/'
                                           'create-incoming-webhooks-with-workflows-for-microsoft-teams'))

    def card(self, message):
        if message.about_errors:
            errors, reminder = message.errors, message.reminder
            facts = [
                {"name": "Errors still active" if reminder else "New errors", "value": str(len(errors))},
                {"name": "Time", "value": format_local_now('%d/%m/%Y %H:%M')},
            ]
            facts += [{"name": f"Error {i + 1}", "value": preview(error)} for i, error in enumerate(errors[:3])]
            if len(errors) > 3:
                facts.append({"name": "Others", "value": f"...and {len(errors) - 3} more"})
            summary = (f"ErrorEngine reminder: {len(errors)} errors still active" if reminder
                       else f"ErrorEngine: {len(errors)} new errors")
            section = {"activityTitle": f"{message.query.name}",
                       "activitySubtitle": "Reminder: errors not resolved yet" if reminder else "New errors detected",
                       "facts": facts}
        else:
            summary = message.title
            section = {"activityTitle": message.title, "text": "\n\n".join(message.lines)}
        # The values come from the source: as text, so that [text](address) is not a link in the card
        section["markdown"] = False
        sections = [section]
        if message.link:
            # In the text: a Workflows webhook does not show the buttons of a card
            sections.append({"text": f"[Open in ErrorEngine]({message.link})"})
        return {"@type": "MessageCard", "@context": "http://schema.org/extensions", "themeColor": "d63384",
                "summary": summary, "sections": sections}
