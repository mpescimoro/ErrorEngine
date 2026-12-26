"""
Routing: field names in any case, every operator, how rules and conditions pick the recipients, the summary.
"""
import itertools

import pytest

from errorengine.models import NotificationChannel, RoutingCondition, db
from errorengine.notifications.routing_service import (OPERATORS, apply_routing_rules, channels_for, evaluate_condition, get_field_value,
                             get_operators_list, get_routing_summary, route_each)
from tests.helpers import make_query

CRITICAL = [('SEVERITY', 'CRITICAL')]
names = itertools.count()


def routed(errors, *rules, **settings):
    """Where each error goes, routing on with the given rules (see tests/helpers.make_query)."""
    query = make_query(name=f'Routed {next(names)}', routing_enabled=True, rules=rules, **settings)
    return apply_routing_rules(query, errors)


def test_field_names_in_any_case():
    error = {'STATUS': 'ERROR', 'CODE': '001'}
    assert get_field_value(error, 'STATUS') == get_field_value(error, 'status') == get_field_value(error, 'Status')
    assert get_field_value(error, 'Status') == 'ERROR' and get_field_value(error, 'MISSING') is None


@pytest.mark.parametrize('operator, cases', [
    ('equals', [('test', 'test', True), ('test', 'TEST', False), ('test', 'other', False)]),
    ('not_equals', [('test', 'other', True), ('test', 'test', False)]),
    ('contains', [('hello world', 'world', True), ('hello world', 'WORLD', False), ('hello', 'world', False)]),
    ('not_contains', [('hello', 'world', True), ('hello world', 'world', False)]),
    ('startswith', [('hello world', 'hello', True), ('hello world', 'world', False)]),
    ('endswith', [('hello world', 'world', True), ('hello world', 'hello', False)]),
    ('in', [('apple', 'apple,banana,cherry', True), ('APPLE', 'apple,banana,cherry', False)]),
    ('not_in', [('grape', 'apple,banana', True), ('apple', 'apple,banana', False)]),
    ('gt', [('10', '5', True), ('5', '10', False), ('invalid', '5', False)]),
    ('gte', [('10', '10', True), ('10', '5', True), ('5', '10', False)]),
    ('lt', [('5', '10', True), ('10', '5', False)]),
    ('lte', [('10', '10', True), ('5', '10', True), ('15', '10', False)]),
    ('is_empty', [('', '', True), ('   ', '', True), ('text', '', False)]),
    ('is_not_empty', [('text', '', True), ('', '', False)]),
    ('regex', [('ERROR-001', r'ERROR-\d+', True), ('WARNING-001', r'ERROR-\d+', False)]),
])
def test_operators_matching_the_case(operator, cases):
    for value, compared, result in cases:
        assert OPERATORS[operator]['fn'](value, compared, True) is result, (value, compared)


def test_operators_ignoring_the_case():
    """A regular expression keeps its meaning: \\D is not lowered to \\d, the match ignores the case instead."""
    assert OPERATORS['in']['fn']('apple', 'APPLE,BANANA', False) is True
    assert OPERATORS['regex']['fn']('error-001', r'ERROR-\d+', False) is True

    def matches(pattern, value):
        condition = RoutingCondition(field_name='CODE', operator='regex', value=pattern, case_sensitive=False)
        return evaluate_condition({'CODE': value}, condition)
    assert matches(r'^\D+$', 'ABC') and not matches(r'^\D+$', '123')
    assert matches('^abc$', 'ABC')


def test_operators_for_the_form():
    operators = get_operators_list()
    assert [op['value'] for op in operators] == list(OPERATORS)
    assert all({'label', 'needs_value'} <= set(op) for op in operators)


class TestRules:
    ERRORS = [{'ID': '1', 'SEVERITY': 'CRITICAL', 'STATUS': 'OPEN'},
              {'ID': '2', 'SEVERITY': 'WARNING', 'STATUS': 'OPEN'},
              {'ID': '3', 'SEVERITY': 'CRITICAL', 'STATUS': 'CLOSED'}]

    def test_each_rule_sends_its_errors(self, app):
        critical, warning, closed = self.ERRORS
        result = routed(self.ERRORS, ('critical@x.it', CRITICAL), ('warning@x.it', [('SEVERITY', 'WARNING')]))
        assert result == {('critical@x.it',): [critical, closed], ('warning@x.it',): [warning]}

    def test_without_a_match(self, app):
        """send_default: to the default recipients; skip: nowhere."""
        critical, warning, closed = self.ERRORS
        result = routed(self.ERRORS, ('critical@x.it', CRITICAL), routing_default_recipients='default@x.it',
                        routing_no_match_action='send_default')
        assert result == {('critical@x.it',): [critical, closed], ('default@x.it',): [warning]}
        assert routed([warning], ('critical@x.it', CRITICAL), routing_default_recipients='default@x.it',
                      routing_no_match_action='skip') == {}

    def test_conditions_with_or_and_with_and(self, app):
        open_or_critical = [('SEVERITY', 'CRITICAL'), ('STATUS', 'OPEN')]
        assert routed(self.ERRORS, ('any@x.it', open_or_critical)) == {('any@x.it',): self.ERRORS}
        both = routed(self.ERRORS, ('both@x.it', open_or_critical, {'condition_logic': 'AND'}),
                      routing_no_match_action='skip')
        assert both == {('both@x.it',): [self.ERRORS[0]]}
        assert routed([{'ID': '4', 'SEVERITY': 'WARNING', 'STATUS': 'CLOSED'}], ('any@x.it', open_or_critical),
                      routing_no_match_action='skip') == {}

    def test_order_and_stop(self, app):
        """Without conditions a rule takes every error; the lowest priority value goes first, and a rule that
        stops keeps the later ones out."""
        error = [{'ID': '1'}]
        assert set(routed(error, ('first@x.it', []), ('second@x.it', []))) == {('first@x.it',), ('second@x.it',)}
        assert set(routed(error, ('first@x.it', [], {'stop_on_match': True}), ('second@x.it', []))) == {('first@x.it',)}
        assert set(routed(error, ('late@x.it', [], {'priority': 10, 'stop_on_match': True}),
                          ('early@x.it', [], {'priority': 0, 'stop_on_match': True}))) == {('early@x.it',)}

    def test_a_rule_turned_off_does_not_count(self, app):
        assert routed([{'ID': '1'}], ('off@x.it', [], {'is_active': False}), routing_no_match_action='skip') == {}

    def test_routing_off_sends_every_error_to_every_recipient(self, app):
        query = make_query(name='Classic', email_recipients='a@x.it, b@x.it')
        assert apply_routing_rules(query, self.ERRORS) == {('a@x.it', 'b@x.it'): self.ERRORS}


class TestChannels:
    """A channel receives the errors of the rules that name it; routing off, every error."""

    ERRORS = [{'ID': '1', 'TEAM': 'PED'}, {'ID': '2', 'TEAM': 'IT'}]

    @pytest.fixture
    def channels(self, app):
        made = [NotificationChannel(name=name, channel_type='teams', config='{}', is_active=active)
                for name, active in (('PED room', True), ('IT room', True), ('Off', False))]
        db.session.add_all(made)
        db.session.commit()
        return made

    def test_routing_off_every_active_channel(self, app, channels):
        query = make_query(name='Classic', channels=channels)
        assert channels_for(query, self.ERRORS) == [[channels[0].id, channels[1].id]] * 2

    def test_routing_on_the_channels_of_the_rules(self, app, channels):
        ped, it, off = channels
        query = make_query(name='Routed', channels=channels, routing_enabled=True, routing_no_match_action='skip',
                           rules=[('ped@x.it', [('TEAM', 'PED')], {'channel_ids': f'{ped.id},{off.id}'}),
                                  ('', [('TEAM', 'IT')], {'channel_ids': str(it.id)})])
        assert channels_for(query, self.ERRORS) == [[ped.id], [it.id]]
        # The IT error matched a rule with a channel only: no email, and not one for the default recipients
        assert apply_routing_rules(query, self.ERRORS) == {('ped@x.it',): [self.ERRORS[0]]}
        assert [(route['rules'], route['recipients'], route['channels']) for route in route_each(query, self.ERRORS)] \
            == [(['Rule 0'], ['ped@x.it'], ['PED room']), (['Rule 1'], [], ['IT room'])]

    def test_default_channels_get_the_errors_of_no_rule(self, app, channels):
        """As the default recipients, which a channel-only rule does not take away; with Don't send, nothing."""
        ped, it, off = channels
        query = make_query(name='Routed', channels=channels, routing_enabled=True,
                           routing_default_recipients='help@x.it', routing_default_channel_ids=f'{it.id},{off.id}',
                           rules=[('', [('TEAM', 'PED')], {'channel_ids': str(ped.id)})])
        assert channels_for(query, self.ERRORS) == [[ped.id], [it.id]]
        assert apply_routing_rules(query, self.ERRORS) == {('help@x.it',): [self.ERRORS[1]]}
        assert route_each(query, self.ERRORS)[1]['channels'] == ['IT room']
        query.routing_no_match_action = 'skip'
        assert channels_for(query, self.ERRORS) == [[ped.id], []]
        assert get_routing_summary(query, self.ERRORS)['unmatched'] == 1

    def test_a_channel_in_no_rule_receives_nothing(self, app, channels):
        query = make_query(name='Routed', channels=channels, routing_enabled=True,
                           routing_default_recipients='help@x.it', rules=[('ped@x.it', [('TEAM', 'PED')])])
        assert channels_for(query, self.ERRORS) == [[], []]
        assert route_each(query, self.ERRORS)[1] == {'error': self.ERRORS[1], 'rules': [], 'recipients': ['help@x.it'],
                                                    'channels': []}
        assert get_routing_summary(query, self.ERRORS)['unmatched'] == 0


def test_the_summary(app):
    query = make_query(name='Classic', email_recipients='test@x.it')
    summary = get_routing_summary(query, [{'ID': '1'}, {'ID': '2'}])
    assert (summary['total_errors'], summary['routing_enabled']) == (2, False) and 'test@x.it' in summary['recipients']
    query = make_query(name='Routed', routing_enabled=True, routing_no_match_action='skip',
                       rules=[('x@x.it', [('SEVERITY', 'IMPOSSIBLE')])])
    assert get_routing_summary(query, [{'ID': '1', 'SEVERITY': 'WARNING'}])['unmatched'] == 1


@pytest.mark.parametrize('operator, result', [('is_empty', True), ('is_not_empty', False), ('equals', False),
                                              ('not_equals', True)])
def test_a_field_missing_or_null(app, operator, result):
    # NULL from the database, or a column the query no longer returns: an empty value
    condition = RoutingCondition(field_name='OWNER', operator=operator, value='x', case_sensitive=True)
    assert evaluate_condition({'ID': 1, 'OWNER': None}, condition) is result
    assert evaluate_condition({'ID': 1}, condition) is result


def test_conditions_that_cannot_be_evaluated_do_not_match(app):
    # Saved before the form checked them, or an operator that fails: no match, and the check goes on
    broken = RoutingCondition(field_name='CODE', operator='regex', value='([a-z', case_sensitive=False)
    assert evaluate_condition({'CODE': 'abc'}, broken) is False
    failing = {'fn': lambda *args: 1 / 0, 'label': 'fails'}
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(OPERATORS, 'fails', failing)
        assert evaluate_condition({'CODE': 'abc'}, RoutingCondition(field_name='CODE', operator='fails',
                                                                    value='x')) is False


def test_the_rule_tester_names_a_rule_without_name_by_its_place(app):
    query = make_query(name='Unnamed rules', routing_enabled=True,
                       rules=[('a@x.it', CRITICAL), ('b@x.it', [('SEVERITY', 'LOW')]), ('c@x.it', CRITICAL)])
    for rule in query.routing_rules:
        rule.name = ''
    db.session.commit()
    route = route_each(query, [{'ID': 1, 'SEVERITY': 'CRITICAL'}])[0]
    assert route['rules'] == ['Rule 1', 'Rule 3']
