"""
Validators - Input validation functions for the APIs.
"""
import re
from typing import Tuple, List

from errorengine.notifications.routing_service import OPERATORS

# The rule of the page too (static/js/app.js): ASCII without spaces, as smtplib cannot send to
# andrea.bianchì@..., and the email then goes to none of its recipients
EMAIL_PATTERN = re.compile(r'^[\x21-\x3f\x41-\x7e]+@[\x21-\x3f\x41-\x7e]+\.[\x21-\x3f\x41-\x7e]+$')


def validate_email(email: str) -> Tuple[bool, str]:
    """Validates an email address: (is_valid, error_message)."""
    if not email:
        return False, "Email cannot be empty"
    
    email = email.strip()
    
    if len(email) > 254:
        return False, "Email too long (max 254 characters)"
    
    if not EMAIL_PATTERN.match(email):
        return False, f"Invalid email format: {email}"
    
    return True, ""


def validate_email_list(emails_str: str) -> Tuple[bool, str, List[str]]:
    """Validates comma-separated emails: (is_valid, error_message, emails)."""
    if not emails_str:
        return True, "", []
    
    emails = [e.strip() for e in emails_str.split(',') if e.strip()]
    validated = []
    
    for email in emails:
        is_valid, error = validate_email(email)
        if not is_valid:
            return False, error, []
        validated.append(email)
    
    return True, "", validated


def validate_routing_rule(data: dict) -> Tuple[bool, str]:
    """Validates the data of a routing rule: (is_valid, error_message)."""
    if not isinstance(data, dict):
        return False, "The rule must be a JSON object"
    if not isinstance(data.get('name', ''), str):
        return False, "Rule name: text"
    recipients = data.get('recipients', '')
    if not isinstance(recipients, str):
        return False, "Rule recipients: comma-separated addresses, as text"
    is_valid, error, _ = validate_email_list(recipients)
    if not is_valid:
        return False, f"Rule recipients: {error}"
    channel_ids = data.get('channel_ids', [])
    if not isinstance(channel_ids, list) or not all(isinstance(i, int) and not isinstance(i, bool)
                                                    for i in channel_ids):
        return False, "Rule channels: a list of channel ids, as numbers"
    
    if not recipients.strip() and not channel_ids:
        return False, "The rule needs at least one recipient or channel"
    
    logic = data.get('condition_logic', 'AND')
    if logic not in ('AND', 'OR'):
        return False, "Logic must be 'AND' or 'OR'"
    # "false" as text would be read as true
    for flag in ('stop_on_match', 'is_active'):
        if flag in data and not isinstance(data[flag], bool):
            return False, f"{flag}: true or false"
    
    try:
        priority = int(data.get('priority', 0))
        if priority < 0 or priority > 1000:
            return False, "Priority must be between 0 and 1000"
    except (TypeError, ValueError):
        return False, "Priority must be a number"
    
    conditions = data.get('conditions', [])
    if not isinstance(conditions, list) or not all(isinstance(cond, dict) for cond in conditions):
        return False, "Conditions must be a list of objects"
    for i, cond in enumerate(conditions):
        field, operator, value = cond.get('field_name'), cond.get('operator'), cond.get('value')
        if not isinstance(field, str) or not field.strip():
            return False, f"Condition {i+1}: field is required"
        if not operator:
            return False, f"Condition {i+1}: operator is required"
        if not isinstance(operator, str) or operator not in OPERATORS:
            # Saved, it would never match
            return False, f"Condition {i+1}: unknown operator {operator!r}"
        if 'case_sensitive' in cond and not isinstance(cond['case_sensitive'], bool):
            return False, f"Condition {i+1}: case_sensitive is true or false"
        # A number from a script is kept as the page sends it, as text
        if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int, float))):
            return False, f"Condition {i+1}: the value is text or a number"
        if operator == 'regex':
            try:
                re.compile('' if value is None else str(value))
            except re.error as e:
                return False, f"Condition {i+1}: invalid regular expression ({e})"

    return True, ""


def sanitize_string(value: str, max_length: int = 500) -> str:
    """Removes control characters and truncates to max_length."""
    if not value:
        return ""
    value = ''.join(char for char in value if ord(char) >= 32 or char in '\n\r\t')
    return value[:max_length].strip()
