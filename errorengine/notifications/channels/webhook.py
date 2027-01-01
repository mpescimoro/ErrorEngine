"""Generic webhook: the errors, or the message about ErrorEngine itself, as JSON to any address."""
from errorengine.form_secrets import headers_from_form, saved_server, server_of
from errorengine.utils import get_utc_now, utc_iso
from .base import ChannelType, Field, Guide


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
              help='Saved values show as <code>(saved)</code>: leave them as they are to keep them.'),
    )
    guide = Guide('Webhook', 'Generic', 'Sends JSON to any URL. Ideal for n8n, Make, Zapier or custom systems.',
                  ('Standard JSON payload: query and errors', 'Custom headers', 'POST or PUT'), numbered=False)

    @classmethod
    def read_form(cls, form, kept, problems):
        typed = cls.typed(form, 'url')
        config = {'url': typed or kept.get('url', ''), 'method': cls.typed(form, 'method') or 'POST'}
        if not config['url'] or (typed and not typed.startswith(('http://', 'https://'))):
            problems.append('URL: an address that starts with http:// or https://')
        # If the address has moved to another server, the saved header values do not go there
        moved = bool(typed) and server_of(typed) != saved_server(kept.get('url'))
        config['headers'] = headers_from_form(cls.typed(form, 'headers'), kept.get('headers') or {}, moved, problems)
        return config

    def send(self, config, message):
        query = message.query
        payload = {'event': message.event, 'timestamp': utc_iso(get_utc_now()),
                   'query': {'id': query.id, 'name': query.name, 'description': query.description}}
        if message.about_errors:
            errors = message.errors
            payload['errors_count'] = len(errors)
            payload['errors'] = errors[:50]
            # In the same order as errors: they identify an error across messages (null in the test of a channel)
            payload['error_ids'] = (message.error_ids or [None] * len(errors))[:50]
        else:
            payload['title'] = message.title
            payload['message'] = '\n'.join(message.lines)
        if message.link:
            payload['url'] = message.link
        return self.send_json(config.get('url'), payload, config.get('headers'), config.get('method', 'POST'))
