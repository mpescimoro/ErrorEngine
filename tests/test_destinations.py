"""
HTTP sources, webhooks and Teams do not call link-local addresses, where cloud servers have their metadata service,
which gives out the credentials of the machine. Loopback and private networks are allowed: the APIs are usually there.
"""
import socket

import pytest

from errorengine.models import MonitoredQuery
from errorengine.notifications.channels import CHANNEL_TYPES
from errorengine.notifications.channels.base import Message
from errorengine.sources.data_sources import HttpSource
from errorengine.utils import forbidden_destination
from tests import edges

REFUSED = 'link-local or a cloud metadata service'


@pytest.mark.parametrize('url, refused', [
    ('http://169.254.169.254/latest/meta-data/', True), ('http://2852039166/', True),   # the same, as a number
    ('http://[fe80::1%25eth0]/x', True), ('http://[::ffff:169.254.169.254]/', True),
    ('http://100.100.100.200/', True), ('http://[fd00:ec2::254]/', True),               # Alibaba Cloud, AWS over IPv6
    ('http://127.0.0.1:8080/api', False), ('http://10.1.2.3/api', False), ('https://[::1]/x', False),
    ('not an address', False),   # left to requests, which says what is wrong with it
])
def test_an_address(url, refused):
    assert (REFUSED in (forbidden_destination(url) or '')) is refused


@pytest.mark.parametrize('addresses, refused', [
    (['10.0.0.5', '169.254.169.254'], True), (['93.184.216.34'], False), (socket.gaierror('not known'), False)])
def test_a_name_that_leads_there(addresses, refused):
    found = addresses if isinstance(addresses, Exception) else [[(2, 1, 6, '', (each, 80)) for each in addresses]]
    with edges.dns(side_effect=found):
        assert (REFUSED in (forbidden_destination('https://api.example.com/x') or '')) is refused


def test_nobody_calls_it(app):
    message = Message(MonitoredQuery(id=1, name='Orders'), 'errors_detected', errors=[{'a': 1}])
    with edges.http_request() as request:
        with pytest.raises(ValueError, match=REFUSED):
            HttpSource().execute({'url': 'http://169.254.169.254/latest/meta-data/'})
        for channel, field in (('webhook', 'url'), ('teams', 'webhook_url')):
            sent = CHANNEL_TYPES[channel]().send({field: 'http://[fe80::1]/hook'}, message)
            assert not sent.success and sent.permanent and REFUSED in sent.message   # trying again does not help
    assert not request.called
