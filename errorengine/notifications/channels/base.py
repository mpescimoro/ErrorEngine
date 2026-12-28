"""
What the types of channel share: the message, how a send went, the fields of the form and the card of the guide,
and the answers of a server that every type reads the same way.
"""
import json
from dataclasses import dataclass, field
from urllib.parse import urljoin

import requests
import urllib3

from errorengine.utils import REDIRECTS, forbidden_destination, page_link, redact_secrets

ERROR_EVENTS = ('errors_detected', 'errors_reminder')
# Of an error in a chat: its values one after the other, as far as they fit
PREVIEW_CHARS = 300


@dataclass
class Message:
    """
    What goes to a channel, which each type writes its own way: the errors of a query, new or still active (a
    reminder), with their ids in ErrorEngine in the same order; or a message of the service, a title and its
    lines, as for a query that cannot read its source. event names it: errors_detected, errors_reminder, or the
    event of the service.
    """
    query: object
    event: str
    errors: list = field(default_factory=list)
    error_ids: list = None
    title: str = ''
    lines: list = field(default_factory=list)

    @property
    def about_errors(self) -> bool:
        return self.event in ERROR_EVENTS

    @property
    def reminder(self) -> bool:
        return self.event == 'errors_reminder'

    @property
    def link(self) -> str:
        """The page of ErrorEngine to open; empty without ERRORENGINE_URL."""
        return page_link(self.query, errors=self.about_errors)


@dataclass
class Sent:
    """
    How a send went. permanent: the server refused it for good, as a wrong address, so it is not tried again.
    no_answer: the server got it and did not say how it went, so each attempt may be one more message.
    """
    success: bool
    message: str
    permanent: bool = False
    no_answer: bool = False


@dataclass(frozen=True)
class Field:
    """A setting of a type of channel, as its form asks for it: in the form <type>_<name>."""
    name: str
    label: str
    # text, url, select, or headers: a JSON object whose saved values the form shows as (saved)
    input: str = 'text'
    # Saved encrypted and never shown: left empty, the saved value stays
    secret: bool = False
    required: bool = True
    placeholder: str = ''
    # HTML: it can link to where the value is found
    help: str = ''
    # Of a select, the first one the default
    options: tuple = ()
    mono: bool = False

    @property
    def default(self) -> str:
        return self.options[0] if self.options else ''


@dataclass(frozen=True)
class Guide:
    """The card of the type in the setup guide of the channel list."""
    title: str
    subtitle: str
    about: str
    # HTML: the steps, numbered, or with a tick what the type offers; no style attribute (the CSP refuses it),
    # its links take the color of the type
    points: tuple
    numbered: bool = True
    # (text, address) of the guide of the service
    link: tuple = ()


class ChannelType:
    """
    A type of channel. It declares what the pages show of it and the fields of its form, reads its form and sends
    a message: new errors, reminders, the messages of the service and the test all go through send.
    """
    name = ''          # saved as the type of the channel
    label = ''         # in the list of types of the form
    short_name = ''    # on the badge, and in the title of its settings
    icon = ''          # a Bootstrap icon
    color = ''         # a CSS color, as tint: the pages have them from the sheet /channel-types.css
    tint = ''          # behind its icon in the guide
    fields = ()
    guide = None

    def __init__(self, timeout: float = 30):
        self.timeout = timeout

    @classmethod
    def typed(cls, form, name: str) -> str:
        """What the form holds for a field of the type."""
        return form.get(f'{cls.name}_{name}', '').strip()

    @classmethod
    def read_form(cls, form, kept: dict, problems: list) -> dict:
        """The settings typed in the form, what is wrong with them in problems. kept: the saved ones, encrypted."""
        raise NotImplementedError

    def send(self, config: dict, message: Message) -> Sent:
        """The message to the channel with these settings, secrets in clear."""
        raise NotImplementedError

    @staticmethod
    def failed(error: requests.RequestException, secrets: list) -> Sent:
        """A send that got no HTTP answer, or not a whole one: secrets, those of the channel, stay out of the reason."""
        return Sent(False, redact_secrets(str(error), secrets), no_answer=isinstance(error, requests.ReadTimeout))

    @staticmethod
    def http_failure(status: int, reason: str = '') -> Sent:
        """
        A failed HTTP answer. 4xx, but 408 and 429, is a refusal for good (a wrong address, credentials...):
        trying again does not help.
        """
        permanent = 400 <= status < 500 and status not in (408, 429)
        reason = reason if isinstance(reason, str) else ''
        return Sent(False, f"HTTP {status}{' ' + reason if reason else ''}", permanent)

    @staticmethod
    def redirect_refusal(response, url: str, secrets: list) -> Sent:
        """A redirect is not followed: it would take the message, and the secrets sent with it, to another server."""
        target = redact_secrets(urljoin(url, response.headers.get('Location', '')), secrets)
        return Sent(False, f"HTTP {response.status_code}: the webhook redirects to {target}. Put that address in the "
                           "channel: redirects are not followed", permanent=True)


class CardChannel(ChannelType):
    """A service that takes a JSON message at the webhook address of the channel, as Teams and Slack."""

    @classmethod
    def read_form(cls, form, kept, problems):
        typed = cls.typed(form, 'webhook_url')
        config = {'webhook_url': typed or kept.get('webhook_url', '')}
        if not config['webhook_url'] or (typed and not typed.startswith(('http://', 'https://'))):
            problems.append(f'{cls.short_name}: the webhook URL, which starts with https://')
        return config

    def send(self, config, message):
        webhook_url = config.get('webhook_url')
        if not webhook_url:
            return Sent(False, 'Webhook URL missing')
        return self.post_card(webhook_url, self.card(message))

    def card(self, message: Message) -> dict:
        """The message as the service takes it."""
        raise NotImplementedError

    @staticmethod
    def _said(response) -> str:
        """What a refusal says when it is a word or two, as Slack's no_service for a webhook removed."""
        try:
            text = response.raw.read1(200, decode_content=True).decode('utf-8', 'replace').strip()
        except urllib3.exceptions.HTTPError:
            return ''
        return text if len(text) <= 100 and '\n' not in text else ''

    def post_card(self, webhook_url: str, card: dict) -> Sent:
        refusal = forbidden_destination(webhook_url)
        if refusal:
            return Sent(False, refusal, permanent=True)
        try:
            body = json.dumps(card, default=str, ensure_ascii=False).encode('utf-8')
            # Followed, a redirect would take the errors to a server the address check has not seen. stream: how it
            # went is in the first lines of the answer, and the rest may never end
            with requests.post(webhook_url, data=body, timeout=self.timeout, stream=True,
                               headers={'Content-Type': 'application/json'}, allow_redirects=False) as response:
                # Workflows webhooks answer 202 Accepted: any 2xx means delivered
                if 200 <= response.status_code < 300:
                    return Sent(True, 'Sent')
                if response.status_code in REDIRECTS:
                    return self.redirect_refusal(response, webhook_url, [webhook_url])
                failure = self.http_failure(response.status_code, response.reason)
                said = self._said(response)
                if said:
                    failure.message += f": {redact_secrets(said, [webhook_url])}"
                return failure
        except requests.RequestException as e:
            return self.failed(e, [webhook_url])


def preview(error: dict) -> str:
    """The values of an error in one line, cut to PREVIEW_CHARS."""
    text = ' | '.join(f'{key}: {value}' for key, value in error.items())
    text = ' '.join(text.split())
    return text[:PREVIEW_CHARS - 1] + '…' if len(text) > PREVIEW_CHARS else text
