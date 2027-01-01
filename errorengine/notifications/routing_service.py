"""Conditional routing: where each error goes, depending on the values of its fields."""
import logging
from dataclasses import dataclass
from operator import ge, gt, le, lt

from errorengine.models import MonitoredQuery, RoutingRule, RoutingCondition
from errorengine.notifications import regex_process
from errorengine.utils import counted, field_value

logger = logging.getLogger(__name__)

# The longest time a regular expression can take on a value, in seconds, and after how many timeouts the round skips it
# (regex_process.py)
REGEX_SECONDS = 1
REGEX_TIMEOUTS = 3


def _as_numbers(comparison):
    """Compares two texts as numbers; False when one of them is not a number."""
    def compare(field: str, value: str) -> bool:
        try:
            return comparison(float(field), float(value))
        except ValueError:
            return False
    return compare


# The operators of the conditions: the label in the form, and the test of the field against the value. Both are texts,
# in lower case unless the condition is case sensitive. regex has a function of its own (_regex_match)
OPERATORS = {
    'equals': ('Equals', lambda field, value: field == value),
    'not_equals': ('Not equal to', lambda field, value: field != value),
    'contains': ('Contains', lambda field, value: value in field),
    'not_contains': ('Does not contain', lambda field, value: value not in field),
    'startswith': ('Starts with', str.startswith),
    'endswith': ('Ends with', str.endswith),
    'in': ('In list', lambda field, value: field in [item.strip() for item in value.split(',')]),
    'not_in': ('Not in list', lambda field, value: field not in [item.strip() for item in value.split(',')]),
    'gt': ('Greater than', _as_numbers(gt)),
    'gte': ('Greater than or equal to', _as_numbers(ge)),
    'lt': ('Less than', _as_numbers(lt)),
    'lte': ('Less than or equal to', _as_numbers(le)),
    'is_empty': ('Is empty', lambda field, value: not field.strip()),
    'is_not_empty': ('Is not empty', lambda field, value: bool(field.strip())),
    'regex': ('Matches regex', None),
}


@dataclass
class Route:
    """Where an error goes: the rules it matches, its recipients, the ids of its channels."""
    rules: list
    recipients: list
    channels: list


def _regex_match(text: str, condition: RoutingCondition) -> bool:
    """Whether the regular expression of the condition is found in the text; False when it takes too long."""
    # Kept on the condition, which lives as long as the round
    timeouts = getattr(condition, 'timeouts', 0)
    if timeouts >= REGEX_TIMEOUTS:
        return False
    try:
        return regex_process.found(condition.value or '', text, ignore_case=not condition.case_sensitive,
                                   seconds=REGEX_SECONDS)
    except TimeoutError:
        condition.timeouts = timeouts + 1
        logger.warning(f"The regular expression {condition.value} takes too long on a value of "
                       f"{condition.field_name}: the rule does not match")
        return False


def evaluate_condition(error: dict, condition: RoutingCondition) -> bool:
    """Whether the error meets a condition. A field that is missing or NULL counts as empty."""
    found = field_value(error, condition.field_name)
    text, value = '' if found is None else str(found), condition.value or ''
    if condition.operator == 'regex':
        return _regex_match(text, condition)
    if not condition.case_sensitive:
        text, value = text.lower(), value.lower()
    return OPERATORS[condition.operator][1](text, value)


def _matches(error: dict, rule: RoutingRule) -> bool:
    """Whether the error meets the conditions of a rule (AND or OR). A rule without conditions takes every error."""
    results = (evaluate_condition(error, condition) for condition in rule.conditions)
    return any(results) if rule.condition_logic == 'OR' and rule.conditions else all(results)


def _matching_rules(rules: list, error: dict) -> list:
    """The rules that the error matches, in order of priority, up to the first one with Stop on match."""
    matched = []
    for rule in rules:
        if _matches(error, rule):
            matched.append(rule)
            if rule.stop_on_match:
                break
    return matched


def route(query: MonitoredQuery, errors: list) -> list:
    """
    The Route of each error, in order. With routing off, every error goes to every recipient and active channel of the
    query. With routing on, it goes to those of the rules it matches, and when there are none to the default ones, or to
    nobody.
    """
    active = [channel.id for channel in query.notification_channels if channel.is_active]
    if not query.routing_enabled:
        return [Route([], list(dict.fromkeys(query.get_recipients_list())), active) for _ in errors]
    rules = [rule for rule in query.routing_rules if rule.is_active]
    to_default = query.routing_no_match_action == 'send_default'
    routes = []
    for error in errors:
        matched = _matching_rules(rules, error)
        recipients = [address for rule in matched for address in rule.get_recipients_list()]
        channels = [channel_id for rule in matched for channel_id in rule.get_channel_ids()]
        if not matched and to_default:
            recipients, channels = query.get_default_routing_recipients(), query.get_default_channel_ids()
        routes.append(Route(matched, list(dict.fromkeys(recipients)), [i for i in active if i in channels]))
    skipped = sum(not found.rules for found in routes)
    if skipped and not to_default:
        logger.warning(f"Query {query.name}: {counted(skipped, 'error')} without a routing match (skipped)")
    return routes


def route_each(query: MonitoredQuery, errors: list) -> list:
    """Where each error goes, by name, for the test of the rules in the page."""
    channel_names = {channel.id: channel.name for channel in query.notification_channels}
    return [{
        'error': error,
        'rules': [rule.name or f'Rule {query.routing_rules.index(rule) + 1}' for rule in found.rules],
        'recipients': found.recipients,
        'channels': [channel_names[channel_id] for channel_id in found.channels],
    } for error, found in zip(errors, route(query, errors))]


def get_operators_list() -> list:
    """The operators as the rule form offers them: [{'value': 'equals', 'label': 'Equals'}, ...]."""
    return [{'value': value, 'label': label} for value, (label, _) in OPERATORS.items()]
