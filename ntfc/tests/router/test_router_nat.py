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

"""NAT44 and NAT66 MASQUERADE on the node's B interface.

While the rule is set host B has no route back to subnet A, so only
translated traffic is answered.

NuttX NAT (Documentation/os/networking/nat.rst): "All packets from
**LAN** and targeting at **WAN** will be masqueraded with ``local
ip:port`` changed to ``external ip:port``." and "Packets from **WAN**
will try to be changed back from ``external ip:port`` to ``local
ip:port`` and send to **LAN**."
"""

import errno
import re
import select
import socket
import struct
import threading
from typing import Iterator, List

import pytest
from _host_services import TcpEchoServer, UdpEchoServer
from _net_common import (
    VERDICT_RE,
    host_tcp_echo_check,
    host_udp_echo_check,
    pattern,
)
from _router_common import (
    HOSTS,
    HOSTS6,
    NODES,
    NODES6,
    core,
    masquerade,
    netns,
    ping_ok,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_NAT"),
    pytest.mark.usefixtures("router_ifs"),
]

#: Concurrent connections in the tracking test.
STREAMS = 4

FAMILIES = [
    pytest.param(
        False, id="ipv4", marks=pytest.mark.dep_config("CONFIG_NET_NAT44")
    ),
    pytest.param(
        True, id="ipv6", marks=pytest.mark.dep_config("CONFIG_NET_NAT66")
    ),
]

#: ``IP_RECVERR`` of Linux (``<linux/in.h>``).
IP_RECVERR = 11
#: ``SO_EE_ORIGIN_ICMP`` of ``<linux/errqueue.h>``.
SO_EE_ORIGIN_ICMP = 2
#: ``struct sock_extended_err``: errno, origin, type, code, pad, info,
#: data.
EE_FMT = "=IBBBBII"


def _host(side: int, ipv6: bool) -> str:
    """Return a host address.

    :param side: 0 for host A, 1 for host B
    :param ipv6: IPv6 instead of IPv4
    :return: address of that host
    """
    return HOSTS6[side] if ipv6 else HOSTS[side]


def _node(side: int, ipv6: bool) -> str:
    """Return a node address.

    :param side: 0 for side A, 1 for side B
    :param ipv6: IPv6 instead of IPv4
    :return: node address on that side
    """
    return NODES6[side] if ipv6 else NODES[side]


def _echo(sock: socket.socket, offset: int, nbytes: int) -> bool:
    """Echo ``nbytes`` of the nettl pattern over a connected socket.

    :param sock: TCP socket connected to an echo server
    :param offset: stream offset of the first byte
    :param nbytes: bytes to send
    :return: True when every echoed byte matches
    """
    end = offset + nbytes
    while offset < end:
        chunk = pattern(offset, min(512, end - offset))
        sock.sendall(chunk)
        echo = b""
        while len(echo) < len(chunk):
            data = sock.recv(len(chunk) - len(echo))
            if not data:
                return False
            echo += data
        if echo != chunk:
            return False
        offset += len(chunk)
    return True


@pytest.fixture(autouse=True)
def nat(router_ifs: List[str]) -> Iterator[None]:
    """MASQUERADE on the B interface for each test.

    Each host first pings the node's IPv6 address on its side, so the
    node has both hosts in its neighbor table.

    :param router_ifs: node interface name per side
    """
    for side in (0, 1):
        assert ping_ok(side, NODES6[side])
    with masquerade(router_ifs[1]):
        yield


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_nat_ping(ipv6: bool) -> None:
    """Host A pings host B through the NAT."""
    assert ping_ok(0, _host(1, ipv6))


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_nat_tcp(ipv6: bool) -> None:
    """Host B sees the connection from the node's B address."""
    port = 5740
    with netns(1):
        srv = TcpEchoServer(_host(1, ipv6), port)
    with srv, netns(0):
        assert host_tcp_echo_check(_host(1, ipv6), port, 64 * 1024)
    assert [addr for addr, _ in srv.peers] == [_node(1, ipv6)]


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_nat_udp(ipv6: bool) -> None:
    """Host B sees the datagrams from the node's B address."""
    port = 5741
    with netns(1):
        srv = UdpEchoServer(_host(1, ipv6), port)
    with srv, netns(0):
        assert host_udp_echo_check(
            _host(1, ipv6), port, 50, length=512, timeout=1
        )
    assert [addr for addr, _ in srv.peers] == [_node(1, ipv6)]


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_nat_tracking(ipv6: bool) -> None:
    """Concurrent connections get their own mapping and their own data."""
    port = 5742
    results: List[bool] = []

    def client() -> None:
        """Echo one stream from host A."""
        with netns(0):
            results.append(
                host_tcp_echo_check(_host(1, ipv6), port, 64 * 1024)
            )

    with netns(1):
        srv = TcpEchoServer(_host(1, ipv6), port)
    with srv:
        threads = [threading.Thread(target=client) for _ in range(STREAMS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
    assert results == [True] * STREAMS
    assert {addr for addr, _ in srv.peers} == {_node(1, ipv6)}
    assert len({port for _, port in srv.peers}) == STREAMS


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_nat_port_inuse(ipv6: bool) -> None:
    """A port held by a NAT mapping cannot be bound on the node.

    Host A opens a TCP stream from port P through the NAT; the node keeps
    P as the external port (host B sees it).  A node socket bound to the
    wildcard address and P would get host B's segments of that stream.

    POSIX bind(): "The bind() function shall fail if: ... [EADDRINUSE]
    The specified address is already in use."  NuttX nat_port_inuse()
    (net/nat/nat.h): "Check whether a port is currently used by NAT."

    The node's bind() must fail with EADDRINUSE and the stream must keep
    echoing intact.
    """
    port = 5743
    sport = 5746 if ipv6 else 5745
    fam = socket.AF_INET6 if ipv6 else socket.AF_INET
    with netns(1):
        srv = TcpEchoServer(_host(1, ipv6), port)
    with netns(0):
        sock = socket.socket(fam, socket.SOCK_STREAM)
    with srv, sock:
        sock.settimeout(10)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((_host(0, ipv6), sport))
        sock.connect((_host(1, ipv6), port))
        assert _echo(sock, 0, 16 * 1024)
        assert srv.peers == [(_node(1, ipv6), sport)], srv.peers
        cmd = f"nettl -b tcp-inuse -p {sport}" + (" -6" if ipv6 else "")
        ret = core().sendCommandReadUntilPattern(
            cmd, pattern=VERDICT_RE, timeout=30
        )
        found = re.search(VERDICT_RE, ret.output)
        verdict = found.group(0).strip() if found else ""
        assert _echo(sock, 16 * 1024, 16 * 1024)
    assert verdict.startswith("nettl: PASS"), verdict


@pytest.mark.dep_config("CONFIG_NET_NAT44")
def test_nat_icmp_error() -> None:
    """An ICMP error from host B reaches host A's own UDP flow.

    Host A sends a datagram through the NAT to a closed UDP port of host
    B; host B answers with ICMP port unreachable to the node's B address.
    Host A's kernel queues the error only on the socket whose addresses
    and ports equal the embedded header, and returns the embedded
    payload with it.

    RFC 5508, REQ-4: "If the NAT has active mapping for the embedded
    payload, then the NAT MUST do the following prior to forwarding the
    packet, unless explicitly overridden by local policy: a) Revert the
    IP and transport headers of the embedded IP packet to their original
    form, using the matching mapping; and b) Leave the ICMP Error type
    and code unchanged; and c) Modify the destination IP address of the
    outer IP header to be the same as the source IP address of the
    embedded packet after translation."
    """
    port = 5747
    payload = pattern(0, 64)
    with netns(0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    with sock:
        sock.setsockopt(socket.IPPROTO_IP, IP_RECVERR, 1)
        sock.bind((HOSTS[0], 5748))
        sock.connect((HOSTS[1], port))
        sock.send(payload)
        poller = select.poll()
        poller.register(sock, select.POLLIN)
        events = poller.poll(5000)
        assert (
            events and events[0][1] & select.POLLERR
        ), "no ICMP error queued on host A's flow"
        data, anc, _flags, _addr = sock.recvmsg(
            1024, 1024, socket.MSG_ERRQUEUE
        )
    errs = [
        d
        for lvl, typ, d in anc
        if (lvl, typ) == (socket.IPPROTO_IP, IP_RECVERR)
    ]
    assert len(errs) == 1, anc
    ee_errno, origin, typ, code, _pad, _info, _data = struct.unpack_from(
        EE_FMT, errs[0]
    )
    offender = socket.inet_ntoa(errs[0][struct.calcsize(EE_FMT) + 4 :][:4])
    assert (ee_errno, origin, typ, code) == (
        errno.ECONNREFUSED,
        SO_EE_ORIGIN_ICMP,
        3,
        3,
    )
    assert offender == HOSTS[1]
    assert data == payload
