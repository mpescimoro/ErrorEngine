"""
Routing: field names in any case, every operator, how rules and conditions pick the recipients and the channels.
"""
import itertools
import threading
import time

import pytest

from errorengine.models import NotificationChannel, RoutingCondition, db
from errorengine.notifications import regex_process, routing_service
from errorengine.notifications.routing_service import (OPERATORS, apply_routing_rules, channels_for,
                                                       evaluate_condition, get_operators_list, route_each)
from errorengine.utils import field_value
from tests.helpers import make_query

CRITICAL = [('SEVERITY', 'CRITICAL')]
names = itertools.count()


def routed(errors, *rules, **settings):
    """Where each error goes, routing on with the given rules (see tests/helpers.make_query)."""
    query = make_query(name=f'Routed {next(names)}', routing_enabled=True, rules=rules, **settings)
    return apply_routing_rules(query, errors)


def test_field_names_in_any_case():
    error = {'STATUS': 'ERROR', 'CODE': '001'}
    assert field_value(error, 'STATUS') == field_value(error, 'status') == field_value(error, 'Status') == 'ERROR'
    assert field_value(error, 'MISSING') is None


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
    def matches(operator, compared, value):
        condition = RoutingCondition(field_name='CODE', operator=operator, value=compared, case_sensitive=False)
        return evaluate_condition({'CODE': value}, condition)
    assert matches('equals', 'abc', 'ABC') and matches('contains', 'B', 'abc')
    assert matches('in', 'APPLE, BANANA', 'banana') and not matches('not_in', 'APPLE, BANANA', 'banana')
    assert matches('regex', r'^\D+$', 'ABC') and not matches('regex', r'^\D+$', '123')
    assert matches('regex', '^abc$', 'ABC')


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
        nowhere = route_each(query, self.ERRORS)[1]
        assert (nowhere['rules'], nowhere['recipients'], nowhere['channels']) == ([], [], [])

    def test_a_channel_in_no_rule_receives_nothing(self, app, channels):
        query = make_query(name='Routed', channels=channels, routing_enabled=True,
                           routing_default_recipients='help@x.it', rules=[('ped@x.it', [('TEAM', 'PED')])])
        assert channels_for(query, self.ERRORS) == [[], []]
        assert route_each(query, self.ERRORS)[1] == {'error': self.ERRORS[1], 'rules': [], 'recipients': ['help@x.it'],
                                                    'channels': []}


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


class TestRegularExpressions:
    """In a process of their own: some take years on a few dozen characters, and Python cannot stop one."""
    YEARS = RoutingCondition(field_name='CODE', operator='regex', value='(a+)+$', case_sensitive=True)
    ERROR = {'CODE': 'a' * 50 + '!'}

    def test_one_that_takes_years_does_not_match_and_is_not_tried_for_every_error(self, app, caplog, monkeypatch):
        monkeypatch.setattr(routing_service, 'REGEX_SECONDS', 0.3)
        started = time.monotonic()
        assert not any(evaluate_condition(self.ERROR, self.YEARS) for _ in range(20))
        assert time.monotonic() - started < 10   # 3 of 0.3 seconds, and the process started again each time
        said = [record.getMessage() for record in caplog.records]
        assert len(said) == 3 and all('(a+)+$ takes too long on a value of CODE' in line for line in said)
        assert ['nor on the next errors of this round' in line for line in said] == [False, False, True]
        # The other conditions go on
        fast = RoutingCondition(field_name='CODE', operator='regex', value='PERÒ$', case_sensitive=False)
        assert evaluate_condition({'CODE': 'Però'}, fast) is True

    def test_the_other_threads_work_meanwhile(self):
        ended = []

        def search():
            with pytest.raises(TimeoutError, match='no answer within 0.5 seconds'):
                regex_process.found('(a+)+$', self.ERROR['CODE'], ignore_case=False, seconds=0.5)
            ended.append(time.monotonic())
        thread, longest, last = threading.Thread(target=search), 0, time.monotonic()
        thread.start()
        while thread.is_alive():
            time.sleep(0.005)
            now = time.monotonic()
            longest, last = max(longest, now - last), now
        assert ended and longest < 0.3

    def test_a_process_that_somebody_stopped_starts_again(self):
        assert regex_process.found('a.c', 'xabcx', ignore_case=False, seconds=1) is True
        regex_process._process.kill()
        regex_process._process.wait()
        assert regex_process.found('A.C', 'xabcx', ignore_case=True, seconds=1) is True
        assert regex_process.found('A.C', 'xabcx', ignore_case=False, seconds=1) is False


def test_the_rule_tester_names_a_rule_without_name_by_its_place(app):
    query = make_query(name='Unnamed rules', routing_enabled=True,
                       rules=[('a@x.it', CRITICAL), ('b@x.it', [('SEVERITY', 'LOW')]), ('c@x.it', CRITICAL)])
    for rule in query.routing_rules:
        rule.name = ''
    db.session.commit()
    route = route_each(query, [{'ID': 1, 'SEVERITY': 'CRITICAL'}])[0]
    assert route['rules'] == ['Rule 1', 'Rule 3']
