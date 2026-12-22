############################################################################
#
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License"); you
# may not use this file except in compliance with the License.  You
# may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.  See the
# License for the specific language governing permissions and limitations
# under the License.
#
############################################################################

"""IPv4 and IPv6 multicast forwarding between host A and host B.

The node runs a routing application that uses the Linux ``MRT_*`` socket
options; expectations follow RFC 1812, RFC 1122 and the Linux behaviour of
those options.
"""

from typing import Iterator, List

import pytest
from _mroute_common import (
    GROUP,
    GROUP6,
    Receiver,
    add_route,
    add_vifs,
    daemon,
    forwarded,
    link_capture,
    mr,
    received_ipv4,
    send_group,
)
from _router_common import HOSTS, HOSTS6, nsh

pytestmark = pytest.mark.dep_config("CONFIG_NET_IPFORWARD_MULTICAST")

DIRECTIONS = [pytest.param(0, id="a_to_b"), pytest.param(1, id="b_to_a")]
FAMILIES = [pytest.param(False, id="ipv4"), pytest.param(True, id="ipv6")]
PORT = 5800


@pytest.fixture
def router(router_ifs: List[str]) -> Iterator[List[str]]:
    """Run the IPv4 routing daemon with a vif on each node interface.

    :param router_ifs: node interface names
    :return: node interface names
    """
    with daemon():
        add_vifs(router_ifs)
        yield router_ifs


def test_mrouter_no_daemon(router_ifs: List[str]) -> None:
    """Without a multicast routing application nothing is forwarded."""
    assert forwarded(0, GROUP, PORT) == []


@pytest.mark.parametrize("ipv6", FAMILIES)
@pytest.mark.parametrize("src", DIRECTIONS)
def test_mrouter_forward(router_ifs: List[str], src: int, ipv6: bool) -> None:
    """A group with an entry is forwarded; the TTL drops by one.

    RFC 1812 5.3.1: "When a router forwards a packet, it MUST reduce the
    TTL by at least one." Source and payload are unchanged.
    """
    group = GROUP6 if ipv6 else GROUP
    source = (HOSTS6 if ipv6 else HOSTS)[src]
    with daemon(ipv6):
        add_vifs(router_ifs)
        add_route(group, src)
        got = forwarded(src, group, PORT, ttl=8)
    assert got == [(b"mroute", source, 7)] * 3


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mrouter_other_group(router_ifs: List[str], ipv6: bool) -> None:
    """A group without an entry is not forwarded."""
    group, other = (GROUP6, "ff05::1:2") if ipv6 else (GROUP, "239.1.1.2")
    with daemon(ipv6):
        add_vifs(router_ifs)
        add_route(group, 0)
        assert len(forwarded(0, group, PORT)) == 3
        assert forwarded(0, other, PORT) == []


def test_mrouter_wrong_parent(router: List[str]) -> None:
    """A datagram that arrives on another vif than the parent is dropped.

    RFC 1812 5.2.1.3 (5a): "the router determines whether the datagram has
    been received on the proper interface for forwarding. If not, the
    datagram is dropped silently."
    """
    add_route(GROUP, 1)
    assert forwarded(0, GROUP, PORT) == []
    assert len(forwarded(1, GROUP, PORT)) == 3


def test_mrouter_oif_list(router: List[str]) -> None:
    """An entry whose only vif is the parent forwards nothing."""
    add_route(GROUP, 0, "1,0")
    assert forwarded(0, GROUP, PORT) == []
    add_route(GROUP, 0, "1,1")
    assert len(forwarded(0, GROUP, PORT)) == 3


@pytest.mark.parametrize(
    "ttl,passed", [(5, True), (4, False)], ids=["above", "equal"]
)
def test_mrouter_ttl_threshold(
    router: List[str], ttl: int, passed: bool
) -> None:
    """A vif gets a datagram only if its TTL is above the vif's threshold.

    Linux ``mfcc_ttls`` behaviour (``ip_mr_forward()``).
    """
    add_route(GROUP, 0, "1,4")
    assert len(forwarded(0, GROUP, PORT, ttl=ttl)) == (3 if passed else 0)


def test_mrouter_ttl_expired(router: List[str]) -> None:
    """A TTL 1 datagram is not forwarded and gets no ICMP error.

    RFC 1122 3.2.2: "An ICMP error message MUST NOT be sent as the result
    of receiving: ... a datagram destined to an IP broadcast or IP
    multicast address".
    """
    add_route(GROUP, 0)
    with link_capture(0) as cap, Receiver(1, GROUP, PORT) as rx:
        send_group(0, GROUP, PORT, b"mroute", ttl=1)
        errors = [p for p in received_ipv4(cap) if p[9] == 1]
        assert rx.datagrams(0.5) == []
    assert errors == []


@pytest.mark.parametrize("group", ["224.0.0.1", "224.0.0.251"])
def test_mrouter_link_local(router: List[str], group: str) -> None:
    """Local Network Control Block groups stay on their link.

    RFC 5771 4: "Addresses in the Local Network Control Block are used for
    protocol control traffic that is not forwarded off link."
    """
    add_route(group, 0)
    add_route(GROUP, 0)
    assert forwarded(0, group, PORT) == []
    assert len(forwarded(0, GROUP, PORT)) == 3


@pytest.mark.parametrize("size", [1472, 4000], ids=["mtu", "fragmented"])
def test_mrouter_large(router: List[str], size: int) -> None:
    """MTU sized and fragmented datagrams arrive intact (as on Linux)."""
    data = bytes(i % 251 for i in range(size))
    add_route(GROUP, 0)
    got = forwarded(0, GROUP, PORT, data=data)
    assert [item[0] for item in got] == [data] * 3


@pytest.mark.parametrize(
    "op",
    [
        "delmfc 239.1.1.1 0",
        "delvif 1",
        "flush mfc",
        "flush vifs",
        "done",
        "reopen",
        "quit",
    ],
    ids=[
        "delmfc",
        "delvif",
        "flush_mfc",
        "flush_vifs",
        "done",
        "close",
        "exit",
    ],
)
def test_mrouter_remove(router_ifs: List[str], op: str) -> None:
    """Forwarding stops when the entry, the vif or the router goes away.

    As on Linux, closing the routing socket releases it like ``MRT_DONE``.
    """
    with daemon():
        add_vifs(router_ifs)
        add_route(GROUP, 0)
        assert len(forwarded(0, GROUP, PORT)) == 3
        if op != "quit":
            assert mr(op) == "PASS"
            assert forwarded(0, GROUP, PORT) == []
    if op == "quit":
        assert forwarded(0, GROUP, PORT) == []


def test_mrouter_dup(router: List[str]) -> None:
    """A duplicate of the routing socket keeps the router (Linux)."""
    add_route(GROUP, 0)
    assert mr("dup") == "PASS"
    assert mr("other init") == "EADDRINUSE"
    assert len(forwarded(0, GROUP, PORT)) == 3


def test_mrouter_link_down(router: List[str]) -> None:
    """Vifs and entries survive ``ifdown``/``ifup`` of an egress (Linux)."""
    add_route(GROUP, 0)
    assert len(forwarded(0, GROUP, PORT)) == 3
    try:
        assert "OK" in nsh(f"ifdown {router[1]}")
        assert forwarded(0, GROUP, PORT) == []
    finally:
        assert "OK" in nsh(f"ifup {router[1]}")
        nsh("sleep 2")
    assert len(forwarded(0, GROUP, PORT)) == 3
