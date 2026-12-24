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

"""Multicast (IGMP/MLD) on the ip-pair bridge.

The host bridge is the IGMP/MLD querier while these tests run: it sends a
General Query every 5 s and drops a membership after 15 s without a
report (timers set by testenv/ip-pair.sh). Its group table
(``bridge mdb``) shows what the nodes reported.
"""

import json
import re
import socket
import struct
import subprocess
import time
from typing import Iterator, List

import pytest
from _net_common import (
    HOST_IP,
    HOST_IP6,
    NODE_IP6S,
    NODE_IPS,
    host_udp_echo_check,
    nettl_client,
    nettl_server,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_UDP"),
    pytest.mark.cmd_check("nettl_main"),
]

BRIDGE = "tl-br0"
GROUPS = {False: "239.42.0.1", True: "ff12::42"}
# Joined by no other test, so no other node holds it.
LIFETIME_GROUPS = {False: "239.42.0.2", True: "ff12::43"}
ALL_NODES = "ff02::1"
# RFC 4291, 2.7.1: ff02::1:ff00:0/104 and the low 24 bits of NODE_IP6S.
SOLICITED_NODES = ("ff02::1:ff00:10", "ff02::1:ff00:11")
SERVER_VERDICT_RE = r"nettl: (PASS|FAIL) rx=\d+ err=\d+"
MEMBERSHIP_S = 15  # mcast_membership_interval in testenv/ip-pair.sh

IGMP_QUERY_BUG = (
    "net/igmp/igmp_input.c:250: igmp_input() creates a group "
    "(igmp_grpallocfind()) for every Group-Specific Query sent to "
    "224.0.0.1, so the node reports groups it is not a member of"
)
NOT_MEMBER_GROUP = "239.42.0.9"
ALL_SYSTEMS = "224.0.0.1"
IGMP_QUERY = 0x11
IP_ROUTER_ALERT = b"\x94\x04\x00\x00"

SOLICITED_NODE_BUG = (
    "net/icmpv6 and net/mld: no code joins the solicited-node group of an "
    "address that is assigned to a device (mld_joingroup() is only called "
    "for IPV6_JOIN_GROUP of a socket), so the node never reports the group"
)

FAMILIES = [pytest.param(False, id="v4"), pytest.param(True, id="v6")]

MLD_LIFETIME_BUG = (
    "IPv6 membership expires or the report on close is missed on some "
    "targets only, cause not analysed"
)

LIFETIME_FAMILIES = [
    pytest.param(False, id="v4"),
    pytest.param(
        True, id="v6", marks=pytest.mark.skip(reason=MLD_LIFETIME_BUG)
    ),
]


class KnownBugError(Exception):
    """The node shows exactly the symptom of a known bug."""


def _querier(on: bool) -> None:
    """Turn the host bridge IGMP/MLD querier on or off.

    :param on: querier state
    """
    subprocess.run(
        ["ip", "link", "set", BRIDGE, "type", "bridge", "mcast_querier"]
        + ["1" if on else "0"],
        check=True,
    )


def _pin_neighbors() -> List[str]:
    """Resolve the IPv6 addresses of host and nodes among each other.

    The nodes keep a resolved neighbor; the host drops an unused entry
    after a while, so its entries of the nodes are made permanent.

    :return: pinned node addresses
    """
    if not pytest.products[0].core(0).conf.kv_check("CONFIG_NET_IPv6"):
        return []
    for node, addr in enumerate(NODE_IP6S):
        for peer in (HOST_IP6, NODE_IP6S[1 - node]):
            ret = (
                pytest.products[node]
                .core(0)
                .sendCommand(
                    f"ping6 -c 2 {peer}", " 0% packet loss", timeout=15
                )
            )
            assert ret == 0, f"no echo reply from {peer} to {addr}"
    for addr in NODE_IP6S:
        out = subprocess.run(
            ["ip", "-j", "neigh", "show", addr, "dev", BRIDGE],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        mac = json.loads(out)[0]["lladdr"]
        _host_neigh(addr, "lladdr", mac, "nud", "permanent")
    return list(NODE_IP6S)


def _host_neigh(addr: str, *entry: str) -> None:
    """Replace the entry of a node in the host neighbor table.

    :param addr: node IPv6 address
    :param entry: ``ip neigh replace`` arguments of the entry
    """
    subprocess.run(
        ["ip", "neigh", "replace", addr, "dev", BRIDGE, *entry], check=True
    )


@pytest.fixture(scope="module", autouse=True)
def querier() -> Iterator[None]:
    """Make the host bridge the querier for the tests in this module.

    With a querier the bridge forwards a Neighbor Solicitation only to
    the ports that reported the solicited-node group.  That is the
    subject of :func:`test_mcast_solicited_node_report`; the other tests
    must not depend on it, nor on what earlier modules left in the
    neighbor tables, so all addresses are resolved before.
    """
    pinned = _pin_neighbors()
    _querier(True)
    yield
    _querier(False)
    for addr in pinned:
        _host_neigh(addr, "nud", "stale")


def _skip_unless(ipv6: bool) -> None:
    """Skip when the node lacks IGMP (IPv4) or MLD (IPv6).

    :param ipv6: IPv6 variant
    """
    option = "CONFIG_NET_MLD" if ipv6 else "CONFIG_NET_IGMP"
    if not pytest.products[0].core(0).conf.kv_check(option):
        pytest.skip(f"no {option}")


def _member(group: str) -> bool:
    """Check the host bridge group table for ``group``.

    :param group: multicast group address
    :return: True when a node port is a member of ``group``
    """
    out = subprocess.run(
        ["bridge", "-j", "mdb", "show", "dev", BRIDGE],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for entry in json.loads(out or "[]"):
        for mdb in entry.get("mdb", []):
            if mdb.get("grp") == group and mdb.get("port") != BRIDGE:
                return True
    return False


def _wait_member(group: str, present: bool, timeout: float) -> bool:
    """Wait until ``group`` is (or is no longer) in the group table.

    :param group: multicast group address
    :param present: wait for presence (True) or absence (False)
    :param timeout: seconds to wait
    :return: True when the state was reached
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _member(group) == present:
            return True
        time.sleep(0.5)
    return False


def _end_server(addr: str, port: int) -> None:
    """Make a nettl UDP server exit (and so leave its group).

    :param addr: node unicast address
    :param port: server port
    """
    fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
    with socket.socket(fam, socket.SOCK_DGRAM) as sock:
        sock.sendto(struct.pack(">I", 0xFFFFFFFF), (addr, port))


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mcast_host_to_node(ipv6: bool) -> None:
    """Node 0 joins a group; host datagrams to the group come back."""
    _skip_unless(ipv6)
    group = GROUPS[ipv6]
    addr = NODE_IP6S[0] if ipv6 else NODE_IPS[0]
    nettl_server(0, True, 5230, addr, ipv6=ipv6, group=group)
    assert _wait_member(group, True, 10), "no membership report"
    assert host_udp_echo_check(group, 5230, 50, mcast_dev=BRIDGE)


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mcast_node_to_node(ipv6: bool) -> None:
    """Node 1 joins a group; node 0 sends to the group."""
    _skip_unless(ipv6)
    group = GROUPS[ipv6]
    addr = NODE_IP6S[1] if ipv6 else NODE_IPS[1]
    nettl_server(1, True, 5231, addr, ipv6=ipv6, group=group)
    assert _wait_member(group, True, 10), "no membership report"
    verdict = nettl_client(0, group, True, 5231, 50)
    assert verdict.startswith("nettl: PASS"), verdict


@pytest.mark.parametrize("ipv6", LIFETIME_FAMILIES)
def test_mcast_membership_lifetime(ipv6: bool) -> None:
    """A membership survives General Queries and ends when the node leaves.

    The node must answer the bridge queries for longer than the
    membership interval, and leave the group when the socket closes.
    The querier is off for the leave, so only the leave report of the
    node removes the group.
    """
    _skip_unless(ipv6)
    group = LIFETIME_GROUPS[ipv6]
    addr = NODE_IP6S[0] if ipv6 else NODE_IPS[0]
    nettl_server(0, True, 5232, addr, ipv6=ipv6, group=group)
    assert _wait_member(group, True, 10), "no membership report"
    time.sleep(MEMBERSHIP_S + 5)
    assert _member(group), "membership expired: queries not answered"
    _querier(False)
    try:
        _end_server(addr, 5232)
        assert _wait_member(group, False, 10), "group not left on close"
    finally:
        _querier(True)


@pytest.mark.xfail(
    strict=True, reason=SOLICITED_NODE_BUG, raises=KnownBugError
)
@pytest.mark.parametrize("node", [0, 1])
def test_mcast_solicited_node_report(node: int) -> None:
    """The node reports the solicited-node group of its address.

    RFC 4861, 7.2.1: "When a multicast-capable interface becomes enabled,
    the node MUST join the all-nodes multicast address on that interface,
    as well as the solicited-node multicast address corresponding to each
    of the IP addresses assigned to the interface." and "Joining the
    solicited-node multicast address is done using a Multicast Listener
    Discovery such as [MLD] or [MLDv2] protocols."

    The bridge sends a General Query every 5 s, so a member shows up in
    its group table within the 10 s.

    :param node: product index
    """
    _skip_unless(True)
    group = SOLICITED_NODES[node]
    if not _wait_member(group, True, 10):
        raise KnownBugError(f"no report for {group}")


def _igmp_group_query(group: str) -> None:
    """Send an IGMPv2 Group-Specific Query for ``group`` to 224.0.0.1.

    :param group: queried IPv4 group
    """
    msg = struct.pack(">BBH4s", IGMP_QUERY, 10, 0, socket.inet_aton(group))
    words = struct.unpack(">4H", msg)
    csum = sum(words)
    csum = (csum & 0xFFFF) + (csum >> 16)
    msg = msg[:2] + struct.pack(">H", ~csum & 0xFFFF) + msg[4:]
    with socket.socket(
        socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_IGMP
    ) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_OPTIONS, IP_ROUTER_ALERT)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.setsockopt(
            socket.IPPROTO_IP,
            socket.IP_MULTICAST_IF,
            socket.inet_aton(HOST_IP),
        )
        sock.sendto(msg, (ALL_SYSTEMS, 0))


@pytest.mark.xfail(strict=True, reason=IGMP_QUERY_BUG)
def test_mcast_igmp_query_not_member() -> None:
    """No report for a Group-Specific Query of a group the node never joined.

    RFC 2236, 3: "When a host receives a Group-Specific Query, it sets a
    delay timer to a random value selected from the range (0, Max
    Response Time] as above for the group being queried if it is a member
    on the interface from which it received the query."
    """
    _skip_unless(False)
    assert not _member(NOT_MEMBER_GROUP)
    for _ in range(3):
        _igmp_group_query(NOT_MEMBER_GROUP)
        time.sleep(0.2)
    assert not _wait_member(
        NOT_MEMBER_GROUP, True, 3
    ), "report for a group the node is not a member of"


def test_mcast_all_nodes_join_leave() -> None:
    """An explicit join and leave of ff02::1 keeps the all-nodes group.

    The node is always a member of the all-nodes group: RFC 4291, 2.8:
    "A host is required to recognize the following addresses as
    identifying itself: ... The All-Nodes multicast addresses defined in
    Section 2.7.1."  A socket may still join it (RFC 3493, 5.2:
    IPV6_JOIN_GROUP "Join a multicast group on a specified local
    interface") and leave it again when it closes.  Two such cycles must
    both echo host datagrams sent to ff02::1, so the first leave did not
    drop the group.  The echoes go to the host's link-local address by
    way of the node's router, which the node pings first.
    """
    _skip_unless(True)
    core = pytest.products[0].core(0)
    resolved = core.sendCommand(
        f"ping6 -c 1 {HOST_IP6}", " 0% packet loss", timeout=15
    )
    assert resolved == 0, "node 0 does not reach its router"
    for port in (5233, 5234):
        nettl_server(0, True, port, NODE_IP6S[0], ipv6=True, group=ALL_NODES)
        assert host_udp_echo_check(
            ALL_NODES, port, 20, mcast_dev=BRIDGE
        ), f"port {port}: no echo from ff02::1"
        _end_server(NODE_IP6S[0], port)
        out = (
            pytest.products[0]
            .core(0)
            .readUntilPattern(SERVER_VERDICT_RE, timeout=10)
            .output
        )
        found = re.search(SERVER_VERDICT_RE, out)
        assert found and found.group(1) == "PASS", out
