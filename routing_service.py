"""
Routing Service - Conditional routing of notifications.
Sends errors to different recipients depending on the field values.
"""
import re
import logging
from collections import defaultdict
from models import MonitoredQuery, RoutingRule, RoutingCondition

logger = logging.getLogger(__name__)


# Operators available for the conditions
OPERATORS = {
    'equals': {
        'label': 'Equals',
        'fn': lambda f, v, cs: f == v,
        'needs_value': True,
    },
    'not_equals': {
        'label': 'Not equal to',
        'fn': lambda f, v, cs: f != v,
        'needs_value': True,
    },
    'contains': {
        'label': 'Contains',
        'fn': lambda f, v, cs: v in f,
        'needs_value': True,
    },
    'not_contains': {
        'label': 'Does not contain',
        'fn': lambda f, v, cs: v not in f,
        'needs_value': True,
    },
    'startswith': {
        'label': 'Starts with',
        'fn': lambda f, v, cs: f.startswith(v),
        'needs_value': True,
    },
    'endswith': {
        'label': 'Ends with',
        'fn': lambda f, v, cs: f.endswith(v),
        'needs_value': True,
    },
    'in': {
        'label': 'In list',
        'fn': lambda f, v, cs: (f if cs else f.lower()) in [x.strip() if cs else x.strip().lower() for x in v.split(',')],
        'needs_value': True,
        'value_hint': 'Comma-separated values',
    },
    'not_in': {
        'label': 'Not in list',
        'fn': lambda f, v, cs: (f if cs else f.lower()) not in [x.strip() if cs else x.strip().lower() for x in v.split(',')],
        'needs_value': True,
        'value_hint': 'Comma-separated values',
    },
    'gt': {
        'label': 'Greater than',
        'fn': lambda f, v, cs: _numeric_compare(f, v, lambda a, b: a > b),
        'needs_value': True,
        'value_hint': 'Number',
    },
    'gte': {
        'label': 'Greater than or equal to',
        'fn': lambda f, v, cs: _numeric_compare(f, v, lambda a, b: a >= b),
        'needs_value': True,
        'value_hint': 'Number',
    },
    'lt': {
        'label': 'Less than',
        'fn': lambda f, v, cs: _numeric_compare(f, v, lambda a, b: a < b),
        'needs_value': True,
        'value_hint': 'Number',
    },
    'lte': {
        'label': 'Less than or equal to',
        'fn': lambda f, v, cs: _numeric_compare(f, v, lambda a, b: a <= b),
        'needs_value': True,
        'value_hint': 'Number',
    },
    'is_empty': {
        'label': 'Is empty',
        'fn': lambda f, v, cs: not f or str(f).strip() == '',
        'needs_value': False,
    },
    'is_not_empty': {
        'label': 'Is not empty',
        'fn': lambda f, v, cs: bool(f and str(f).strip() != ''),
        'needs_value': False,
    },
    'regex': {
        'label': 'Matches regex',
        'fn': lambda f, v, cs: _regex_match(f, v, cs),
        'needs_value': True,
        'value_hint': 'Regular expression',
    },
}


def _numeric_compare(field_value, compare_value, comparator):
    """Helper for numeric comparisons with error handling."""
    try:
        num_field = float(field_value)
        num_compare = float(compare_value)
        return comparator(num_field, num_compare)
    except (ValueError, TypeError):
        return False


def _regex_match(field_value, pattern, case_sensitive):
    """Helper for regex matching with error handling."""
    try:
        flags = 0 if case_sensitive else re.IGNORECASE
        return bool(re.search(pattern, str(field_value), flags))
    except re.error:
        logger.warning(f"Invalid regex pattern: {pattern}")
        return False


def get_field_value(error: dict, field_name: str):
    """Value of a field of the error, looked up case-insensitively."""
    for key, value in error.items():
        if key.upper() == field_name.upper():
            return value
    return None


def evaluate_condition(error: dict, condition: RoutingCondition) -> bool:
    """Whether the error satisfies a single condition."""
    field_value = get_field_value(error, condition.field_name)
    if field_value is None:
        if condition.operator == 'is_empty':
            return True
        elif condition.operator == 'is_not_empty':
            return False
        field_value = ''
    field_str = str(field_value)
    compare_value = condition.value or ''
    
    # Case sensitivity. Not for regular expressions: lowercase \D, \S, \W would mean
    # the opposite; _regex_match uses re.IGNORECASE instead.
    if not condition.case_sensitive and condition.operator != 'regex':
        field_str = field_str.lower()
        compare_value = compare_value.lower()
    operator_def = OPERATORS.get(condition.operator)
    if not operator_def:
        logger.warning(f"Unknown operator: {condition.operator}")
        return False
    
    try:
        return operator_def['fn'](field_str, compare_value, condition.case_sensitive)
    except Exception as e:
        logger.error(f"Condition evaluation error: {e}")
        return False


def evaluate_rule(error: dict, rule: RoutingRule) -> bool:
    """Whether the error satisfies the conditions of a rule (AND or OR)."""
    if not rule.is_active:
        return False
    
    if not rule.conditions:
        # A rule without conditions always matches (catch-all)
        return True
    
    results = [evaluate_condition(error, cond) for cond in rule.conditions]
    
    if rule.condition_logic == 'OR':
        return any(results)
    else:  # AND (default)
        return all(results)


def matching_rules(rules: list, error: dict) -> list:
    """The rules, in priority order, that the error matches: up to the first one with Stop on match."""
    matched = []
    for rule in rules:
        if evaluate_rule(error, rule):
            matched.append(rule)
            if rule.stop_on_match:
                break
    return matched


def apply_routing_rules(query: MonitoredQuery, errors: list) -> dict:
    """
    Groups the errors by recipient, applying the rules.
    Routing off: {tuple(recipients): all errors}; on: {recipient: [errors]}.
    """
    if not query.routing_enabled:
        # Classic behaviour: every error to every recipient
        recipients = tuple(query.get_recipients_list())
        if recipients:
            return {recipients: errors}
        return {}
    
    # Routing enabled: evaluate the rules for each error
    recipient_errors = defaultdict(list)
    unmatched_errors = []
    rules = sorted(query.routing_rules, key=lambda r: r.priority)
    
    for error in errors:
        matched = matching_rules(rules, error)
        # A rule with channels only sends no email: the error has matched a rule all the same
        for recipient in dict.fromkeys(r for rule in matched for r in rule.get_recipients_list()):
            recipient_errors[recipient].append(error)
        if not matched:
            unmatched_errors.append(error)
    
    # Errors without a match
    if unmatched_errors:
        if query.routing_no_match_action == 'send_default':
            default_recipients = query.get_default_routing_recipients()
            for recipient in default_recipients:
                recipient_errors[recipient].extend(unmatched_errors)
        else:
            # 'skip': not sent, but logged
            logger.warning(
                f"Query {query.name}: {len(unmatched_errors)} errors without a routing match (skipped)"
            )
    
    return dict(recipient_errors)


def channels_for(query: MonitoredQuery, errors: list) -> list:
    """
    For each error, in order, the ids of the active channels of the query that receive it. Routing off, every
    channel receives every error; on, a channel receives the errors of the rules that name it, and a default
    channel those that match no rule, as the default recipients.
    """
    active = [channel.id for channel in query.notification_channels if channel.is_active]
    if not query.routing_enabled:
        return [list(active) for _ in errors]
    rules = sorted(query.routing_rules, key=lambda r: r.priority)
    defaults = set(query.get_default_channel_ids()) if query.routing_no_match_action == 'send_default' else set()
    routed = []
    for error in errors:
        matched = matching_rules(rules, error)
        named = {channel_id for rule in matched for channel_id in rule.get_channel_ids()} if matched else defaults
        routed.append([channel_id for channel_id in active if channel_id in named])
    return routed


def route_each(query: MonitoredQuery, errors: list) -> list:
    """
    Where each error goes, for the rule tester: [{'error': the error, 'rules': names of the rules it matches,
    'recipients': [...], 'channels': names of the channels}]. Routing off: no rules, the query's own.
    """
    by_recipient = apply_routing_rules(query, errors)
    channel_names = {channel.id: channel.name for channel in query.notification_channels}
    rules = sorted(query.routing_rules, key=lambda r: r.priority) if query.routing_enabled else []
    routes = []
    for error, channel_ids in zip(errors, channels_for(query, errors)):
        matched = matching_rules(rules, error)
        recipients = [r for key, routed in by_recipient.items() if any(e is error for e in routed)
                      for r in (key if isinstance(key, tuple) else (key,))]
        routes.append({
            'error': error,
            'rules': [rule.name or f'Rule {position}' for position, rule in enumerate(rules, 1) if rule in matched],
            'recipients': list(dict.fromkeys(recipients)),
            'channels': [channel_names[channel_id] for channel_id in channel_ids],
        })
    return routes


def get_routing_summary(query: MonitoredQuery, errors: list) -> dict:
    """
    How many errors each recipient gets: {'total_errors', 'routing_enabled', 'recipients': {recipient: count},
    'unmatched': errors that reach no recipient and no channel (0 with routing off)}.
    """
    summary = {
        'total_errors': len(errors),
        'routing_enabled': query.routing_enabled,
        'recipients': {},
        'unmatched': 0
    }
    by_recipient = apply_routing_rules(query, errors)
    for recipient, recipient_errors in by_recipient.items():
        for r in (recipient if isinstance(recipient, tuple) else (recipient,)):
            summary['recipients'][r] = len(recipient_errors)
    if query.routing_enabled:
        reached = {id(error) for routed in by_recipient.values() for error in routed}
        summary['unmatched'] = sum(1 for error, channel_ids in zip(errors, channels_for(query, errors))
                                   if id(error) not in reached and not channel_ids)
    return summary


def get_operators_list():
    """
    Returns the list of operators available to the UI.
    
    Returns:
        list: [{'value': 'equals', 'label': 'Equals', 'needs_value': True}, ...]
    """
    return [
        {
            'value': key,
            'label': op['label'],
            'needs_value': op['needs_value'],
            'value_hint': op.get('value_hint', '')
        }
        for key, op in OPERATORS.items()
    ]
