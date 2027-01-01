"""
What is wrong with the addresses of an email, and with a routing rule.
"""
import pytest

from errorengine.pages.validators import emails_problem, routing_rule_problem


@pytest.mark.parametrize('addresses, problem', [
    ([], ''), (['user@mail.example.com', 'b@x.it'], ''), (['a@x.it', 'wrong'], 'Invalid email format: wrong'),
    (['andrea.bianchì@example.com'], 'Invalid email format: andrea.bianchì@example.com'),
    (['a' * 250 + '@example.com'], 'Email too long (max 254 characters)')])
def test_email_addresses(addresses, problem):
    assert emails_problem(addresses) == problem


@pytest.mark.parametrize('changes, says', [
    ({}, ''), ({'value': '([a-z'}, ''),
    ({'recipients': '', 'channel_ids': [1]}, ''),
    ({'recipients': ''}, 'The rule needs at least one recipient or channel'),
    ({'recipients': 'wrong'}, 'Rule recipients: Invalid email format: wrong'),
    ({'priority': 1001}, 'Priority must be between 0 and 1000'), ({'priority': -1}, 'Priority must be between 0 and'),
    ({'field_name': ' '}, 'Condition 1: field is required'),
    ({'operator': 'equal'}, 'Condition 1: unknown operator equal'),   # once saved, it would fail at every error
    ({'operator': 'regex', 'value': '([a-z'}, 'Condition 1: invalid regular expression ('),
])
def test_routing_rule(changes, says):
    condition = {'field_name': 'STATUS', 'operator': 'equals', 'value': 'ERROR'}
    rule = {'recipients': 'a@x.it', 'channel_ids': [], 'priority': 0, 'conditions': [condition], **changes}
    condition.update((name, value) for name, value in changes.items() if name in condition)
    found = routing_rule_problem(rule)
    assert found.startswith(says) and bool(found) is bool(says)
