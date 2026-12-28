"""Generic webhook: the errors, or the message of the service, as JSON to any address."""
import json

import requests

from errorengine.form_secrets import headers_from_form, saved_server, server_of
from errorengine.utils import REDIRECTS, forbidden_destination, get_utc_now, utc_iso
from .base import ChannelType, Field, Guide, Sent


class Webhook(ChannelType):
    name = 'webhook'
    label = 'Generic webhook'
    short_name = 'Webhook'
    icon = 'bi-globe'
    color = 'var(--color-info-text)'
    tint = 'var(--color-info-bg)'
    fields = (
        Field('url', 'URL', input='url', secret=True, placeholder='https://example.com/webhook'),
        Field('method', 'Method', input='select', required=False, options=('POST', 'PUT')),
        Field('headers', 'Headers (JSON)', input='headers', secret=True, required=False, mono=True,
              placeholder='{"Authorization": "Bearer xxx"}',
              help='The saved values show as <code>(saved)</code>: leave them so to keep them.'),
    )
    guide = Guide('Webhook', 'Generic', 'Sends JSON to any URL. Ideal for n8n, Make, Zapier or custom systems.',
                  ('Standard JSON payload: query and errors', 'Custom headers', 'POST or PUT'), numbered=False)

    @classmethod
    def read_form(cls, form, kept, problems):
        typed = cls.typed(form, 'url')
        config = {'url': typed or kept.get('url', ''), 'method': cls.typed(form, 'method') or 'POST'}
        if not config['url'] or (typed and not typed.startswith(('http://', 'https://'))):
            problems.append('URL: an address that starts with http:// or https://')
        saved_headers = kept.get('headers') if isinstance(kept.get('headers'), dict) else {}
        # A new address on another server: the saved header values do not go there
        moved = bool(typed) and server_of(typed) != saved_server(kept.get('url'))
        config['headers'] = headers_from_form(cls.typed(form, 'headers'), {} if moved else saved_headers, problems,
                                              '{"Authorization": "Bearer xxx"}',
                                              elsewhere=saved_headers if moved else ())
        return config

    def send(self, config, message):
        url = config.get('url')
        if not url:
            return Sent(False, 'URL not configured')
        headers = dict(config.get('headers', {}))
        headers.setdefault('Content-Type', 'application/json')
        query = message.query
        payload = {'event': message.event, 'timestamp': utc_iso(get_utc_now()),
                   'query': {'id': query.id, 'name': query.name, 'description': query.description}}
        if message.about_errors:
            errors = message.errors
            payload['errors_count'] = len(errors)
            payload['errors'] = errors[:50]
            # Same order as errors: they identify an error across messages (null in a channel test)
            payload['error_ids'] = (message.error_ids or [None] * len(errors))[:50]
        else:
            payload['title'] = message.title
            payload['message'] = '\n'.join(message.lines)
        if message.link:
            payload['url'] = message.link
        return self._send_json(url, payload, headers, config.get('method', 'POST').upper())

    def _send_json(self, url: str, payload: dict, headers: dict, method: str) -> Sent:
        """The JSON with the method of the channel; values JSON does not have (Decimal, dates) become text."""
        refusal = forbidden_destination(url)
        if refusal:
            return Sent(False, refusal, permanent=True)
        secrets = [url, *headers.values()]
        try:
            body = json.dumps(payload, default=str, ensure_ascii=False).encode('utf-8')
            # Followed, a redirect would take the saved headers to the server it names. stream: how it went is in the
            # first lines of the answer, and the rest may never end
            with requests.request(method, url, data=body, headers=headers, timeout=self.timeout, stream=True,
                                  allow_redirects=False) as response:
                if 200 <= response.status_code < 300:
                    return Sent(True, f'OK ({response.status_code})')
                if response.status_code in REDIRECTS:
                    return self.redirect_refusal(response, url, secrets)
                return self.http_failure(response.status_code, response.reason)
        except requests.RequestException as e:
            return self.failed(e, secrets)
