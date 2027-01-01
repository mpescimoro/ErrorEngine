"""
The types of notification channel, one line each in REGISTRY. A type is a module of this folder with a class, which
declares what the pages show of it and the fields of its form, reads that form and sends a message (see ChannelType in
base.py).
"""
import importlib

# What a channel saves as its type: the module of this folder, and the class in it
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
# The settings that are not secret, as the types declare them: every other one is saved encrypted
CLEAR_SETTINGS = tuple(dict.fromkeys(field.name for kind in CHANNEL_TYPES.values() for field in kind.fields
                                     if not field.secret))
