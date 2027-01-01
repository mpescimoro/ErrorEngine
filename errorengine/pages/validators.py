"""What is wrong with the addresses of an email, and with a routing rule."""
import re

from errorengine.notifications.routing_service import OPERATORS
from errorengine.utils import comma_list

# The page has the same rule (static/js/app.js): ASCII without spaces, because smtplib cannot send to
# andrea.bianchì@..., and the email would then reach none of its recipients
EMAIL_PATTERN = re.compile(r'^[\x21-\x3f\x41-\x7e]+@[\x21-\x3f\x41-\x7e]+\.[\x21-\x3f\x41-\x7e]+$')


def emails_problem(emails: list) -> str:
    """What is wrong with these addresses, for the first one that is wrong; empty when nothing is."""
    for email in emails:
        if len(email) > 254:
            return 'Email too long (max 254 characters)'
        if not EMAIL_PATTERN.match(email):
            return f'Invalid email format: {email}'
    return ''


def routing_rule_problem(rule: dict) -> str:
    """What is wrong with a routing rule as the page sends it; empty when nothing is."""
    recipients = comma_list(rule['recipients'])
    problem = emails_problem(recipients)
    if problem:
        return f"Rule recipients: {problem}"
    if not recipients and not rule['channel_ids']:
        return "The rule needs at least one recipient or channel"
    if not 0 <= rule['priority'] <= 1000:
        return "Priority must be between 0 and 1000"
    for number, condition in enumerate(rule['conditions'], 1):
        if not condition['field_name'].strip():
            return f"Condition {number}: field is required"
        if condition['operator'] not in OPERATORS:
            return f"Condition {number}: unknown operator {condition['operator']}"
        if condition['operator'] == 'regex':
            try:
                re.compile(condition['value'])
            except re.error as e:
                return f"Condition {number}: invalid regular expression ({e})"
    return ''
