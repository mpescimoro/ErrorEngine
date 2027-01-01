"""
What the types of channel share: the message, how a send went, the fields of the form, the card of the setup guide, and
the way to read the answer of a server.
"""
import json
from dataclasses import dataclass, field
from urllib.parse import urljoin

import requests
import urllib3

from errorengine.utils import REDIRECTS, counted, forbidden_destination, page_link, redact_secrets

ERROR_EVENTS = ('errors_detected', 'errors_reminder')
# In a chat an error is its values, one after the other, cut to this many characters
PREVIEW_CHARS = 300


@dataclass
class Message:
    """
    What goes to a channel, which each type writes in its own way. Either the errors of a query, new or still active (a
    reminder), with their ids in ErrorEngine in the same order; or a message about ErrorEngine itself, a title and its
    lines, for example when a query cannot read its source. event says which: errors_detected, errors_reminder, or the
    name of the alert.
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
    def how_many(self) -> str:
        """How many errors, for the line that Slack and Teams show in their notification."""
        if self.reminder:
            return f"{counted(len(self.errors), 'error')} still active"
        return counted(len(self.errors), 'new error')

    @property
    def link(self) -> str:
        """The page of ErrorEngine to open; empty without ERRORENGINE_URL."""
        return page_link(self.query, errors=self.about_errors)


@dataclass
class Sent:
    """
    How a send went. permanent: the server refused it for good, for example because the address is wrong, and it is not
    tried again. no_answer: the server got the message but did not say how it went, so each new attempt may deliver it
    once more.
    """
    success: bool
    message: str
    permanent: bool = False
    no_answer: bool = False


@dataclass(frozen=True)
class Field:
    """A setting of a type of channel, as its form asks for it. The field of the form is <type>_<name>."""
    name: str
    label: str
    # text, url, select, or headers: a JSON object whose saved values the form shows as (saved)
    input: str = 'text'
    # Saved encrypted and never shown. If the form leaves it empty, the saved value stays
    secret: bool = False
    required: bool = True
    placeholder: str = ''
    # HTML: it can link to the place where the value is found
    help: str = ''
    # For a select; the first one is the default
    options: tuple = ()
    mono: bool = False

    @property
    def default(self) -> str:
        return self.options[0] if self.options else ''


@dataclass(frozen=True)
class Guide:
    """The card of the type in the setup guide, on the page of the channels."""
    title: str
    subtitle: str
    about: str
    # HTML: the steps, numbered, or what the type offers, with a tick. Without style attributes, which the CSP refuses;
    # the links take the color of the type
    points: tuple
    numbered: bool = True
    # (text, address) of the guide of the service
    link: tuple = ()


class ChannelType:
    """
    A type of channel. It declares what the pages show of it and the fields of its form, and reads that form. New
    errors, reminders, alerts about ErrorEngine itself and the test all go out through send.
    """
    name = ''          # saved as the type of the channel
    label = ''         # in the list of types of the form
    short_name = ''    # on the badge, and in the title of its settings
    icon = ''          # a Bootstrap icon
    color = ''         # a CSS color, like tint: the pages take both from the sheet /channel-types.css
    tint = ''          # behind its icon in the guide
    fields = ()
    guide = None

    def __init__(self, timeout: float = 30):
        self.timeout = timeout

    @classmethod
    def typed(cls, form, name: str) -> str:
        """What the form holds for a field of this type."""
        return form.get(f'{cls.name}_{name}', '').strip()

    @classmethod
    def read_form(cls, form, kept: dict, problems: list) -> dict:
        """
        Reads the settings typed in the form, and adds what is wrong with them to problems. kept: the saved ones,
        encrypted.
        """
        raise NotImplementedError

    def send(self, config: dict, message: Message) -> Sent:
        """Sends the message with these settings of the channel, secrets decrypted."""
        raise NotImplementedError

    @staticmethod
    def failed(error: requests.RequestException, secrets: list) -> Sent:
        """
        A send that got no HTTP answer, or only part of one. secrets: those of the channel, kept out of the reason.
        """
        return Sent(False, redact_secrets(str(error), secrets), no_answer=isinstance(error, requests.ReadTimeout))

    @staticmethod
    def http_failure(status: int, reason: str = '') -> Sent:
        """
        A failed HTTP answer. 4xx is a refusal for good (a wrong address, wrong credentials...), and trying again does
        not help. 408 and 429 are not: they ask to try later.
        """
        permanent = 400 <= status < 500 and status not in (408, 429)
        return Sent(False, f"HTTP {status}{' ' + reason if reason else ''}", permanent)

    def send_json(self, url: str, payload: dict, headers: dict = None, method: str = 'POST') -> Sent:
        """
        Sends the payload to the address. The address and the headers are secret: no reason of a failure shows them.
        """
        refusal = forbidden_destination(url)
        if refusal:
            return Sent(False, refusal, permanent=True)
        headers = headers or {}
        secrets = [url, *headers.values()]
        try:
            # A redirect is not followed: it would take the errors, and the headers, to a server that the check above
            # has not seen. stream: the first lines of the answer say how it went, and the rest may never end
            with requests.request(method, url, data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                  headers={'Content-Type': 'application/json', **headers}, timeout=self.timeout,
                                  stream=True, allow_redirects=False) as response:
                if 200 <= response.status_code < 300:   # Workflows webhooks answer 202 Accepted
                    return Sent(True, 'Sent')
                if response.status_code in REDIRECTS:
                    target = redact_secrets(urljoin(url, response.headers.get('Location', '')), secrets)
                    return Sent(False, f"HTTP {response.status_code}: the webhook redirects to {target}. Put that "
                                       "address in the channel: redirects are not followed", permanent=True)
                failure = self.http_failure(response.status_code, response.reason)
                said = self._said(response)
                if said:
                    failure.message += f': {redact_secrets(said, secrets)}'
                return failure
        except requests.RequestException as e:
            return self.failed(e, secrets)

    @staticmethod
    def _said(response) -> str:
        """
        What a refusal says, when it is a word or two, such as no_service from Slack for a webhook that was removed.
        """
        try:
            text = response.raw.read1(200, decode_content=True).decode('utf-8', 'replace').strip()
        except urllib3.exceptions.HTTPError:
            return ''
        return text if len(text) <= 100 and '\n' not in text else ''


class CardChannel(ChannelType):
    """A service that takes a JSON message at the webhook address of the channel, such as Teams and Slack."""

    @classmethod
    def read_form(cls, form, kept, problems):
        typed = cls.typed(form, 'webhook_url')
        config = {'webhook_url': typed or kept.get('webhook_url', '')}
        if not config['webhook_url'] or (typed and not typed.startswith(('http://', 'https://'))):
            problems.append(f'{cls.short_name}: the webhook URL, which starts with https://')
        return config

    def send(self, config, message):
        return self.send_json(config.get('webhook_url'), self.card(message))

    def card(self, message: Message) -> dict:
        """The message, in the form the service expects."""
        raise NotImplementedError


def preview(error: dict) -> str:
    """The values of an error in one line, cut to PREVIEW_CHARS."""
    text = ' | '.join(f'{key}: {value}' for key, value in error.items())
    text = ' '.join(text.split())
    return text[:PREVIEW_CHARS - 1] + '…' if len(text) > PREVIEW_CHARS else text
