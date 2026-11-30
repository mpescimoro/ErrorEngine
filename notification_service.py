"""
Notification Service - Sends notifications to Webhook, Telegram, Teams, Slack.
"""
import json
import logging
import requests
from html import escape
from urllib.parse import urljoin
from data_sources import REDIRECTS
from utils import forbidden_destination, format_local_now, get_utc_now, redact_secrets, utc_iso

logger = logging.getLogger(__name__)


class NotificationService:
    
    def __init__(self, app=None):
        self.app = app
        self.timeout = 30
    
    def init_app(self, app):
        self.app = app
        self.timeout = app.config.get('HTTP_TIMEOUT_SECONDS', 30)
    
    def send_to_channel(self, channel, query, errors: list, reminder: bool = False,
                        error_ids: list = None) -> dict:
        """
        Sends errors to a channel. reminder: errors already notified and still active;
        error_ids: their ids in ErrorEngine, in the same order (sent to webhooks).
        """
        if not channel.is_active:
            return {'success': False, 'message': 'Channel inactive'}
        
        try:
            config = channel.get_config()
            
            if channel.channel_type == 'webhook':
                result = self._send_webhook(config, query, errors, reminder, error_ids)
            elif channel.channel_type == 'telegram':
                result = self._send_telegram(config, query, errors, reminder)
            elif channel.channel_type == 'teams':
                result = self._send_teams(config, query, errors, reminder)
            elif channel.channel_type == 'slack':
                result = self._send_slack(config, query, errors, reminder)
            else:
                return {'success': False, 'message': f'Unsupported type: {channel.channel_type}'}
            if result['success']:
                channel.total_sent += 1
                channel.last_sent_at = get_utc_now()
                channel.last_error = None
            else:
                channel.last_error = result.get('message', 'Error')
            
            from models import db
            db.session.commit()
            
            return result
            
        except Exception as e:
            logger.error(f"Error sending to {channel.name}: {e}")
            return {'success': False, 'message': redact_secrets(str(e))}
    
    def send_to_all_channels(self, query, errors: list, channel_ids=None, reminder: bool = False,
                             error_ids: list = None) -> dict:
        """
        Sends to all the active channels of the query
        (only those in channel_ids, if given: used to retry the channels that failed).
        """
        results = []
        success_count = 0

        for channel in query.notification_channels:
            if channel_ids is not None and channel.id not in channel_ids:
                continue
            if channel.is_active:
                result = self.send_to_channel(channel, query, errors, reminder, error_ids)
                result['channel_name'] = channel.name
                result['channel_id'] = channel.id
                results.append(result)
                if result['success']:
                    success_count += 1
        
        return {
            'total': len(results),
            'success': success_count,
            'failed': len(results) - success_count,
            'results': results
        }
    
    def _send_webhook(self, config: dict, query, errors: list, reminder: bool = False,
                      error_ids: list = None) -> dict:
        """Sends to a generic webhook."""
        url = config.get('url')
        if not url:
            return {'success': False, 'message': 'URL not configured'}
        
        method = config.get('method', 'POST').upper()
        headers = config.get('headers', {})
        headers.setdefault('Content-Type', 'application/json')
        
        payload = {
            'event': 'errors_reminder' if reminder else 'errors_detected',
            'timestamp': utc_iso(get_utc_now()),
            'query': {
                'id': query.id,
                'name': query.name,
                'description': query.description
            },
            'errors_count': len(errors),
            'errors': errors[:50],
            # Same order as errors: they identify an error across messages (null in a channel test)
            'error_ids': (error_ids or [None] * len(errors))[:50],
        }
        return self._post_json(url, payload, headers, method)

    def _post_json(self, url: str, payload: dict, headers: dict, method: str = 'POST') -> dict:
        """POST/PUT of a JSON; non-standard values (Decimal, dates) become text."""
        refusal = forbidden_destination(url)
        if refusal:
            return {'success': False, 'permanent': True, 'message': refusal}
        secrets = [url, *headers.values()]
        try:
            body = json.dumps(payload, default=str, ensure_ascii=False).encode('utf-8')
            # Followed, a redirect would take the saved headers to the server it names
            response = requests.request(method, url, data=body, headers=headers, timeout=self.timeout,
                                        allow_redirects=False)
            if 200 <= response.status_code < 300:
                return {'success': True, 'message': f'OK ({response.status_code})'}
            if response.status_code in REDIRECTS:
                target = redact_secrets(urljoin(url, response.headers.get('Location', '')), secrets)
                return {'success': False, 'permanent': True,
                        'message': f"HTTP {response.status_code}: the webhook redirects to {target}. Put that "
                                   "address in the channel: redirects are not followed"}
            return self._http_failure(response.status_code, response.reason)
        except requests.RequestException as e:
            return {'success': False, 'message': redact_secrets(str(e), secrets)}

    @staticmethod
    def _http_failure(status: int, reason: str = '') -> dict:
        """
        A failed HTTP answer. 4xx (except 408 and 429) is a definitive refusal
        (wrong URL, credentials...): retrying does not help.
        """
        permanent = 400 <= status < 500 and status not in (408, 429)
        reason = reason if isinstance(reason, str) else ''
        return {'success': False, 'permanent': permanent,
                'message': f"HTTP {status}{' ' + reason if reason else ''}"}
    
    def _send_telegram(self, config: dict, query, errors: list, reminder: bool = False) -> dict:
        """Sends a Telegram message."""
        bot_token = config.get('bot_token')
        chat_id = config.get('chat_id')
        
        if not bot_token or not chat_id:
            return {'success': False, 'message': 'Bot token or chat_id missing'}
        
        # Format the message (parse_mode HTML: data must be converted to entities,
        # otherwise Telegram rejects messages containing <, > or &)
        lines = [
            "<b>ErrorEngine: reminder</b>" if reminder else "<b>ErrorEngine</b>",
            "",
            f"<b>Query:</b> {escape(str(query.name))}",
            f"<b>{'Errors still active' if reminder else 'New errors'}:</b> {len(errors)}",
            f"<b>Time:</b> {format_local_now('%d/%m/%Y %H:%M')}",
        ]

        if errors:
            lines.append("")
            lines.append("<b>Details:</b>")
            for error in errors[:5]:
                preview = " | ".join([f"{k}: {v}" for k, v in list(error.items())[:2]])
                if len(preview) > 80:
                    preview = preview[:77] + "..."
                lines.append(f"• {escape(preview)}")
            if len(errors) > 5:
                lines.append(f"<i>...and {len(errors) - 5} more</i>")

        return self._post_telegram(bot_token, chat_id, "\n".join(lines))

    def _post_telegram(self, bot_token: str, chat_id: str, message: str) -> dict:
        """Sends a message already formatted in HTML (with the data already converted to entities)."""
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = {
            'chat_id': chat_id,
            'text': message,
            'parse_mode': 'HTML',
            'disable_web_page_preview': True
        }

        try:
            response = requests.post(url, json=payload, timeout=self.timeout)
            try:
                data = response.json()
            except ValueError:
                data = {}
            if data.get('ok'):
                return {'success': True, 'message': 'Sent'}
            result = self._http_failure(response.status_code)
            result['message'] = data.get('description') or result['message']
            return result
        except requests.RequestException as e:
            return {'success': False, 'message': redact_secrets(str(e), [bot_token])}
    
    def _send_teams(self, config: dict, query, errors: list, reminder: bool = False) -> dict:
        """Sends to Microsoft Teams through a webhook."""
        webhook_url = config.get('webhook_url')
        if not webhook_url:
            return {'success': False, 'message': 'Webhook URL missing'}
        facts = [
            {"name": "Errors still active" if reminder else "New errors", "value": str(len(errors))},
            {"name": "Time", "value": format_local_now('%d/%m/%Y %H:%M')},
        ]
        for i, error in enumerate(errors[:3]):
            preview = " | ".join([f"{k}: {v}" for k, v in list(error.items())[:2]])
            if len(preview) > 60:
                preview = preview[:57] + "..."
            facts.append({"name": f"Error {i+1}", "value": preview})
        
        card = {
            "@type": "MessageCard",
            "@context": "http://schema.org/extensions",
            "themeColor": "d63384",
            "summary": (f"ErrorEngine reminder: {len(errors)} errors still active" if reminder
                        else f"ErrorEngine: {len(errors)} new errors"),
            "sections": [{
                "activityTitle": f"{query.name}",
                "activitySubtitle": "Reminder: errors not resolved yet" if reminder else "New errors detected",
                "facts": facts,
                # The values come from the source: as text, so that [text](address) is not a link in the card
                "markdown": False
            }]
        }
        return self._post_card(webhook_url, card)

    def _send_slack(self, config: dict, query, errors: list, reminder: bool = False) -> dict:
        """Sends to Slack through an Incoming Webhook."""
        webhook_url = config.get('webhook_url')
        if not webhook_url:
            return {'success': False, 'message': 'Webhook URL missing'}
        lines = [
            f"Query: {query.name}",
            f"{'Errors still active' if reminder else 'New errors'}: {len(errors)}",
            f"Time: {format_local_now('%d/%m/%Y %H:%M')}",
        ]
        if errors:
            lines.append("")
            for error in errors[:5]:
                preview = " | ".join([f"{k}: {v}" for k, v in list(error.items())[:2]])
                lines.append(f"• {preview[:77] + '...' if len(preview) > 80 else preview}")
            if len(errors) > 5:
                lines.append(f"...and {len(errors) - 5} more")
        title = "ErrorEngine: reminder" if reminder else "ErrorEngine"
        summary = f"{len(errors)} {'errors still active' if reminder else 'new errors'} in {query.name}"
        return self._post_card(webhook_url, self._slack_message(title, lines, summary))

    @staticmethod
    def _slack_message(title: str, lines: list, summary: str = None) -> dict:
        """
        A Slack message in plain text, so that a value with * or <...> in it does not format, mention or link.
        The notification shows the title, and the summary after it.
        """
        def markup_off(text: str) -> str:
            # In the notification text Slack reads &, < and > as markup: <!channel> would call everyone
            return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        return {
            'text': markup_off(f"{title}: {summary}" if summary else title),
            'blocks': [
                {'type': 'header', 'text': {'type': 'plain_text', 'text': title[:150], 'emoji': False}},
                {'type': 'section', 'text': {'type': 'plain_text', 'text': '\n'.join(lines)[:3000], 'emoji': False}},
            ],
        }

    def _post_card(self, webhook_url: str, card: dict) -> dict:
        """Sends a message to the webhook of Teams or Slack."""
        refusal = forbidden_destination(webhook_url)
        if refusal:
            return {'success': False, 'permanent': True, 'message': refusal}
        try:
            body = json.dumps(card, default=str, ensure_ascii=False).encode('utf-8')
            # Followed, a redirect would take the errors to a server the address check has not seen
            response = requests.post(webhook_url, data=body, timeout=self.timeout,
                                     headers={'Content-Type': 'application/json'}, allow_redirects=False)
            # Workflows webhooks answer 202 Accepted: any 2xx means delivered
            if 200 <= response.status_code < 300:
                return {'success': True, 'message': 'Sent'}
            if response.status_code in REDIRECTS:
                target = redact_secrets(urljoin(webhook_url, response.headers.get('Location', '')), [webhook_url])
                return {'success': False, 'permanent': True,
                        'message': f"HTTP {response.status_code}: the webhook redirects to {target}. Put that "
                                   "address in the channel: redirects are not followed"}
            result = self._http_failure(response.status_code, response.reason)
            # Slack says why in a word, as no_service for a webhook removed
            said = response.text.strip() if isinstance(response.text, str) else ''
            if said and len(said) <= 100 and '\n' not in said:
                result['message'] += f": {redact_secrets(said, [webhook_url])}"
            return result
        except requests.RequestException as e:
            return {'success': False, 'message': redact_secrets(str(e), [webhook_url])}

    def send_system_message(self, query, event: str, title: str, lines: list) -> dict:
        """
        Service message to the active channels of the query (e.g. query failing or
        recovered). Returns {'total': channels contacted, 'success': channels reached}.
        """
        total = success = 0
        for channel in query.notification_channels:
            if not channel.is_active:
                continue
            total += 1
            try:
                config = channel.get_config()
                if channel.channel_type == 'webhook':
                    if not config.get('url'):
                        result = {'success': False, 'message': 'URL not configured'}
                    else:
                        headers = dict(config.get('headers', {}))
                        headers.setdefault('Content-Type', 'application/json')
                        payload = {
                            'event': event,
                            'timestamp': utc_iso(get_utc_now()),
                            'query': {'id': query.id, 'name': query.name, 'description': query.description},
                            'title': title,
                            'message': '\n'.join(lines),
                        }
                        result = self._post_json(config['url'], payload, headers,
                                                 config.get('method', 'POST').upper())
                elif channel.channel_type == 'telegram':
                    if not config.get('bot_token') or not config.get('chat_id'):
                        result = {'success': False, 'message': 'Bot token or chat_id missing'}
                    else:
                        text = "\n".join([f"<b>{escape(title)}</b>", ""] + [escape(line) for line in lines])
                        result = self._post_telegram(config['bot_token'], config['chat_id'], text)
                elif channel.channel_type == 'teams':
                    if not config.get('webhook_url'):
                        result = {'success': False, 'message': 'Webhook URL missing'}
                    else:
                        card = {
                            "@type": "MessageCard",
                            "@context": "http://schema.org/extensions",
                            "themeColor": "d63384",
                            "summary": title,
                            "sections": [{"activityTitle": title, "text": "\n\n".join(lines), "markdown": False}]
                        }
                        result = self._post_card(config['webhook_url'], card)
                elif channel.channel_type == 'slack':
                    if not config.get('webhook_url'):
                        result = {'success': False, 'message': 'Webhook URL missing'}
                    else:
                        result = self._post_card(config['webhook_url'], self._slack_message(title, lines))
                else:
                    result = {'success': False, 'message': f'Unsupported type: {channel.channel_type}'}
            except Exception as e:
                result = {'success': False, 'message': redact_secrets(str(e))}

            if result['success']:
                success += 1
            else:
                logger.error(f"Service message not sent to {channel.name}: {result['message']}")
        return {'total': total, 'success': success}
    
    def test_channel(self, channel) -> dict:
        """Test with dummy data."""
        class MockQuery:
            id = 0
            name = "Test query"
            description = "Test message"
        
        test_errors = [
            {'field1': 'value1', 'field2': 'value2'},
            {'field1': 'value3', 'field2': 'value4'}
        ]
        
        return self.send_to_channel(channel, MockQuery(), test_errors)


notification_service = NotificationService()