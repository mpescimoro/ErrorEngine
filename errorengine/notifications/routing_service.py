"""
Routing Service - Conditional routing of notifications.
Sends errors to different recipients depending on the field values.
"""
import logging
import re
from collections import defaultdict
from operator import ge, gt, le, lt

from errorengine.models import MonitoredQuery, RoutingRule, RoutingCondition
from errorengine.notifications import regex_process
from errorengine.utils import field_value

logger = logging.getLogger(__name__)

# The longest a regular expression may take on a value, in seconds, and how many times in a round (regex_process.py)
REGEX_SECONDS = 1
REGEX_TIMEOUTS = 3

# The operators of the conditions. fn(field, value, case_sensitive) takes texts, in lower case already unless the
# condition is case sensitive (evaluate_condition)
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
        'fn': lambda f, v, cs: _in_list(f, v),
        'needs_value': True,
        'value_hint': 'Comma-separated values',
    },
    'not_in': {
        'label': 'Not in list',
        'fn': lambda f, v, cs: not _in_list(f, v),
        'needs_value': True,
        'value_hint': 'Comma-separated values',
    },
    'gt': {
        'label': 'Greater than',
        'fn': lambda f, v, cs: _numeric_compare(f, v, gt),
        'needs_value': True,
        'value_hint': 'Number',
    },
    'gte': {
        'label': 'Greater than or equal to',
        'fn': lambda f, v, cs: _numeric_compare(f, v, ge),
        'needs_value': True,
        'value_hint': 'Number',
    },
    'lt': {
        'label': 'Less than',
        'fn': lambda f, v, cs: _numeric_compare(f, v, lt),
        'needs_value': True,
        'value_hint': 'Number',
    },
    'lte': {
        'label': 'Less than or equal to',
        'fn': lambda f, v, cs: _numeric_compare(f, v, le),
        'needs_value': True,
        'value_hint': 'Number',
    },
    'is_empty': {
        'label': 'Is empty',
        'fn': lambda f, v, cs: not f.strip(),
        'needs_value': False,
    },
    'is_not_empty': {
        'label': 'Is not empty',
        'fn': lambda f, v, cs: bool(f.strip()),
        'needs_value': False,
    },
    'regex': {
        'label': 'Matches regex',
        'fn': lambda f, v, cs: _regex_match(f, v, cs),
        'needs_value': True,
        'value_hint': 'Regular expression',
    },
}


def _in_list(text: str, values: str) -> bool:
    """Whether the text is one of the comma-separated values."""
    return text in [value.strip() for value in values.split(',')]


def _numeric_compare(text: str, number: str, comparator) -> bool:
    """The comparison of the two as numbers; False when one is not a number."""
    try:
        return comparator(float(text), float(number))
    except ValueError:
        return False


def _regex_match(text: str, pattern: str, case_sensitive: bool) -> bool:
    """Whether the regular expression is found in the text; False when it is not a valid one."""
    try:
        return regex_process.found(pattern, text, ignore_case=not case_sensitive, seconds=REGEX_SECONDS)
    except re.error:
        logger.warning(f"Invalid regex pattern: {pattern}")
        return False


def evaluate_condition(error: dict, condition: RoutingCondition) -> bool:
    """Whether the error satisfies a single condition. A field that is missing, or NULL, reads as empty."""
    found = field_value(error, condition.field_name)
    text = '' if found is None else str(found)
    compare_value = condition.value or ''

    # Case sensitivity. Not for regular expressions: lowercase \D, \S, \W would mean
    # the opposite; _regex_match has its own way.
    if not condition.case_sensitive and condition.operator != 'regex':
        text = text.lower()
        compare_value = compare_value.lower()
    operator_def = OPERATORS.get(condition.operator)
    if not operator_def:
        logger.warning(f"Unknown operator: {condition.operator}")
        return False

    # On the condition, which lives as long as the round
    timeouts = getattr(condition, 'timeouts', 0)
    if timeouts >= REGEX_TIMEOUTS:
        return False
    try:
        return operator_def['fn'](text, compare_value, condition.case_sensitive)
    except TimeoutError:
        condition.timeouts = timeouts + 1
        logger.warning(f"The regular expression {compare_value} takes too long on a value of {condition.field_name}: "
                       "the rule does not match" + (", nor on the next errors of this round"
                                                    if condition.timeouts == REGEX_TIMEOUTS else ''))
        return False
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
    return any(results) if rule.condition_logic == 'OR' else all(results)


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
    Groups the errors by recipient, applying the rules: {(recipients): [errors]}. Routing off, one key with all
    the recipients of the query; on, a key for each recipient.
    """
    if not query.routing_enabled:
        # Classic behaviour: every error to every recipient
        recipients = tuple(query.get_recipients_list())
        return {recipients: errors} if recipients else {}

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
            for recipient in query.get_default_routing_recipients():
                recipient_errors[recipient].extend(unmatched_errors)
        else:
            # 'skip': not sent, but logged
            logger.warning(
                f"Query {query.name}: {len(unmatched_errors)} errors without a routing match (skipped)"
            )

    return {(recipient,): routed for recipient, routed in recipient_errors.items()}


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
        recipients = [r for key, routed in by_recipient.items() if any(e is error for e in routed) for r in key]
        routes.append({
            'error': error,
            'rules': [rule.name or f'Rule {position}' for position, rule in enumerate(rules, 1) if rule in matched],
            'recipients': list(dict.fromkeys(recipients)),
            'channels': [channel_names[channel_id] for channel_id in channel_ids],
        })
    return routes


def get_operators_list() -> list:
    """The operators as the rule form offers them: [{'value': 'equals', 'label': 'Equals', ...}, ...]."""
    return [
        {
            'value': key,
            'label': op['label'],
            'needs_value': op['needs_value'],
            'value_hint': op.get('value_hint', '')
        }
        for key, op in OPERATORS.items()
    ]
