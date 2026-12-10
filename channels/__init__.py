"""
The types of notification channel: one line each in REGISTRY. A type is a module of this folder with its class,
which declares what the pages show of it and the fields of its form, reads its form and sends a message (see
ChannelType in base.py).
"""
import importlib

# The type a channel saves: the module of this folder and the class of the type
REGISTRY = {
    'webhook': 'webhook.Webhook',
    'telegram': 'telegram.Telegram',
    'teams': 'teams.Teams',
    'slack': 'slack.Slack',
}


def _type_class(path: str):
    module, name = path.rsplit('.', 1)
    return getattr(importlib.import_module(f'.{module}', __name__), name)


CHANNEL_TYPES = {name: _type_class(path) for name, path in REGISTRY.items()}
# The settings saved in clear, as the types declare them: the others are secrets, saved encrypted
CLEAR_SETTINGS = tuple(dict.fromkeys(field.name for kind in CHANNEL_TYPES.values() for field in kind.fields
                                     if not field.secret))
