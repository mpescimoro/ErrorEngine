"""Routing: the operators of the conditions, and how the rules choose the recipients and the channels of each error."""
import threading
import time

import pytest

from errorengine.models import NotificationChannel, RoutingCondition, db
from errorengine.notifications import regex_process, routing_service
from errorengine.notifications.routing_service import (OPERATORS, evaluate_condition, get_operators_list, route,
                                                        route_each)
from tests.helpers import make_query

CRITICAL = [('SEVERITY', 'CRITICAL')]


def matches(value, operator, compared, case_sensitive=False):
    return evaluate_condition({'CODE': value}, RoutingCondition(field_name='code', operator=operator, value=compared,
                                                                case_sensitive=case_sensitive))


@pytest.mark.parametrize('operator, compared, true, false', [
    ('equals', 'abc', 'ABC', 'abcd'), ('not_equals', 'abc', 'abcd', 'ABC'),
    ('contains', 'B', 'abc', 'xyz'), ('not_contains', 'B', 'xyz', 'abc'),
    ('startswith', 'ab', 'ABC', 'cab'), ('endswith', 'bc', 'ABC', 'bca'),
    ('in', 'apple, banana', 'Banana', 'pear'), ('not_in', 'apple, banana', 'pear', 'Banana'),
    ('gt', '5', 10, 5), ('gte', '10', 10, 9.5), ('lt', '10', '9.5', 10), ('lte', '10', 10, 'text'),
    ('is_empty', '', '  ', 'x'), ('is_not_empty', '', 0, None),
    ('regex', r'^err-\D+$', 'ERR-x', 'ERR-1'),   # \D does not become \d
])
def test_operators(operator, compared, true, false):
    assert matches(true, operator, compared) is True and matches(false, operator, compared) is False


def test_every_operator_is_in_the_form_and_tried_here():
    tried = {case[0] for case in test_operators.pytestmark[0].args[1]}
    assert tried == set(OPERATORS) == {operator['value'] for operator in get_operators_list()}


def test_conditions_that_look_at_the_case():
    assert not any(matches('ABC', operator, 'abc', case_sensitive=True) for operator in ('equals', 'contains', 'regex'))


def test_a_field_missing_or_null_is_empty():
    for error in ({'CODE': None}, {}):
        condition = RoutingCondition(field_name='CODE', operator='is_empty', case_sensitive=False)
        assert evaluate_condition(error, condition) is True


class TestRules:
    ERRORS = [{'ID': '1', 'SEVERITY': 'CRITICAL', 'STATUS': 'OPEN'},
              {'ID': '2', 'SEVERITY': 'WARNING', 'STATUS': 'OPEN'},
              {'ID': '3', 'SEVERITY': 'CRITICAL', 'STATUS': 'CLOSED'}]

    def recipients(self, *rules, **settings):
        """Who gets each of the ERRORS, with routing on and these rules (see tests/helpers.make_query)."""
        query = make_query(routing_enabled=True, rules=rules, **settings)
        found = [' '.join(error.recipients) for error in route(query, self.ERRORS)]
        db.session.delete(query)
        db.session.commit()
        return found

    def test_each_rule_has_its_errors_and_the_default_recipients_the_rest(self, app):
        critical = ('critical@x.it', CRITICAL)
        default = {'routing_default_recipients': 'help@x.it'}
        assert self.recipients(critical, ('open@x.it, critical@x.it', [('STATUS', 'OPEN')])) == [
            'critical@x.it open@x.it', 'open@x.it critical@x.it', 'critical@x.it']
        assert self.recipients(critical, **default) == ['critical@x.it', 'help@x.it', 'critical@x.it']
        assert self.recipients(critical, routing_no_match_action='skip', **default) == ['critical@x.it', '',
                                                                                       'critical@x.it']

    def test_conditions_with_or_with_and_and_none(self, app):
        conditions = [('SEVERITY', 'CRITICAL'), ('STATUS', 'OPEN')]
        assert self.recipients(('a@x.it', conditions, {'condition_logic': 'OR'})) == ['a@x.it'] * 3
        assert self.recipients(('a@x.it', conditions, {'condition_logic': 'AND'})) == ['a@x.it', '', '']
        assert self.recipients(('a@x.it', [])) == ['a@x.it'] * 3

    def test_order_stop_and_rules_turned_off(self, app):
        late, early = ('late@x.it', [], {'priority': 10}), ('early@x.it', [], {'priority': 0, 'stop_on_match': True})
        assert self.recipients(late, early) == ['early@x.it'] * 3
        assert self.recipients(late, (*early[:2], {**early[2], 'is_active': False})) == ['late@x.it'] * 3

    def test_routing_off_every_recipient(self, app):
        query = make_query(email_recipients='a@x.it, b@x.it', rules=[('c@x.it', [])])
        assert [found.recipients for found in route(query, self.ERRORS)] == [['a@x.it', 'b@x.it']] * 3


class TestChannels:
    """A channel gets the errors of the rules that name it or, with routing off, every error."""
    ERRORS = [{'ID': '1', 'TEAM': 'PED'}, {'ID': '2', 'TEAM': 'IT'}]

    @pytest.fixture
    def channels(self, app):
        made = [NotificationChannel(name=name, channel_type='teams', config='{}', is_active=active)
                for name, active in (('PED room', True), ('IT room', True), ('Off', False))]
        db.session.add_all(made)
        db.session.commit()
        return made

    def test_routing_off_every_active_channel(self, channels):
        query = make_query(channels=channels, email_recipients='ops@x.it', rules=[('ped@x.it', [])])
        assert route_each(query, self.ERRORS)[0] == {'error': self.ERRORS[0], 'rules': [], 'recipients': ['ops@x.it'],
                                                     'channels': ['PED room', 'IT room']}

    def test_the_channels_of_the_rules_and_the_default_ones(self, channels):
        """
        An error that matched a rule with only a channel goes to no email address, not even to the default recipients.
        """
        ped, it, off = channels
        query = make_query(channels=channels, routing_enabled=True, routing_default_recipients='help@x.it',
                           routing_default_channel_ids=f'{it.id},{off.id}',
                           rules=[('', [('TEAM', 'PED')], {'channel_ids': f'{ped.id},{off.id}'})])
        query.routing_rules[0].name = ''
        assert [(found['rules'], found['recipients'], found['channels']) for found in route_each(query, self.ERRORS)] \
            == [(['Rule 1'], [], ['PED room']), ([], ['help@x.it'], ['IT room'])]
        query.routing_no_match_action = 'skip'
        assert route(query, self.ERRORS)[1].channels == []


class TestRegularExpressions:
    """They run in a process of their own: some take years on a few dozen characters, and Python cannot stop one."""
    YEARS = 'a' * 50 + '!'

    def test_one_that_takes_years_does_not_match_and_is_not_tried_for_every_error(self, caplog, monkeypatch):
        monkeypatch.setattr(routing_service, 'REGEX_SECONDS', 0.3)
        condition = RoutingCondition(field_name='CODE', operator='regex', value='(a+)+$', case_sensitive=True)
        assert not any(evaluate_condition({'CODE': self.YEARS}, condition) for _ in range(20))
        assert caplog.text.count('(a+)+$ takes too long on a value of CODE') == routing_service.REGEX_TIMEOUTS
        # The other conditions go on
        assert matches('Però', 'regex', 'PERÒ$')

    def test_the_other_threads_work_meanwhile(self):
        def search():
            with pytest.raises(TimeoutError):
                regex_process.found('(a+)+$', self.YEARS, ignore_case=False, seconds=0.5)
        thread, longest, last = threading.Thread(target=search), 0, time.monotonic()
        thread.start()
        while thread.is_alive():
            time.sleep(0.005)
            longest, last = max(longest, time.monotonic() - last), time.monotonic()
        assert longest < 0.3
