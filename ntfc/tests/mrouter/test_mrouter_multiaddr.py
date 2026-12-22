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

"""A second IPv4 subnet on the B side interface (interface aliases).

The node gets ``10.53.0.10/24`` as alias ``<B>:0`` and host B gets
``10.53.0.1/24``, both on the same wire as ``10.52.0.0/24``. Expectations
follow RFC 1122 and the Linux behaviour of aliases.
"""

import socket
import struct
from typing import Iterator, List

import pytest
from _host_services import TcpEchoServer, UdpEchoServer
from _mroute_common import (
    ipv4_packet,
    link_capture,
    node_mac_on,
    received_ipv4,
)
from _net_common import host_tcp_echo_check, nettl_client, nettl_server
from _net_frames import csum, eth
from _router_common import (
    HOSTS,
    NODES,
    configure,
    host_ping,
    masquerade,
    netns,
    ns_run,
    nsh,
    ping_ok,
)

pytestmark = pytest.mark.dep_config("CONFIG_NETDEV_MULTIPLE_IPv4")

NODE2 = "10.53.0.10"
HOST2 = "10.53.0.1"
NODE3 = "10.54.0.10"
HOST3 = "10.54.0.1"
NETMASK = "netmask 255.255.255.0"


def _alias(name: str, addr: str) -> None:
    """Add an address to an alias without changing the default router.

    :param name: alias name
    :param addr: address
    """
    nsh(f"ifconfig {name} {addr} dr {HOSTS[1]} {NETMASK}")


def _ping_node(cmd: str) -> bool:
    """Ping from the node.

    :param cmd: address
    :return: True when 3 of 3 echo requests were answered
    """
    return "3 packets transmitted, 3 received" in nsh(f"ping -c 3 {cmd}")


def _replies_from(side: int, addr: str) -> bool:
    """Ping and require every reply to come from the pinged address.

    :param side: host side
    :param addr: destination
    :return: True for 3 of 3 replies from ``addr``
    """
    out = host_ping(side, addr).stdout
    print(out)
    return out.count(f"bytes from {addr}:") == 3


@pytest.fixture
def alias(router_ifs: List[str]) -> Iterator[str]:
    """Add the second subnet on the B side for one test.

    :param router_ifs: node interface names
    :return: B side interface name
    """
    name = router_ifs[1]
    for addr in (HOST2, HOST3):
        ns_run(1, ["ip", "addr", "replace", f"{addr}/24", "dev", "tl-rb0"])
    try:
        _alias(f"{name}:0", NODE2)
        assert _ping_node(HOST2)
        yield name
    finally:
        nsh(f"ifup {name}")
        for index in (0, 1):
            nsh(f"routetl deladdr {name}:{index}")
        configure()
        for addr in (HOST2, HOST3):
            ns_run(1, ["ip", "addr", "del", f"{addr}/24", "dev", "tl-rb0"])


def test_mrouter_alias_listed(alias: str) -> None:
    """``ifconfig`` shows the primary and the added address."""
    out = nsh(f"ifconfig {alias}")
    assert f"inet addr:{NODES[1]} " in out, out
    assert f"inet addr:{NODE2} " in out, out


def test_mrouter_alias_ifaddr(alias: str) -> None:
    """``SIOCGIFADDR`` of an alias returns its address (Linux)."""
    assert f"PASS ifaddr {NODE2}" in nsh(f"routetl ifaddr {alias}:0")
    assert f"PASS ifaddr {NODES[1]}" in nsh(f"routetl ifaddr {alias}")


@pytest.mark.xfail(
    strict=True,
    reason=(
        "net/netdev/netdev_ioctl.c:netdev_ifr_ioctl() returns "
        "0.0.0.0 for an alias slot without address"
    ),
)
def test_mrouter_alias_ifaddr_missing(alias: str) -> None:
    """``SIOCGIFADDR`` of an alias without address fails (Linux)."""
    out = nsh(f"routetl ifaddr {alias}:1")
    assert "FAIL ifaddr EADDRNOTAVAIL" in out, out


def test_mrouter_alias_ping(alias: str) -> None:
    """The added address answers ARP and echo, from that address.

    RFC 1122 3.2.2.6: "The IP source address in an ICMP Echo Reply MUST be
    the same as the specific-destination address (defined in Section
    3.2.1.3) of the corresponding ICMP Echo Request message."
    """
    assert _replies_from(1, NODE2)
    assert _replies_from(1, NODES[1])


def test_mrouter_alias_ping_other_interface(alias: str) -> None:
    """The added address is also reached from the other interface (Linux).

    Linux treats an address of any interface as local.
    """
    assert _replies_from(0, NODES[1])
    assert _replies_from(0, NODE2)


def test_mrouter_alias_forward(alias: str) -> None:
    """Unicast is forwarded from host A into the second subnet."""
    assert ping_ok(0, HOST2)
    with netns(1):
        server = TcpEchoServer(HOST2, 5810)
    with server, netns(0):
        assert host_tcp_echo_check(HOST2, 5810, 65536)


def test_mrouter_alias_udp_source(alias: str) -> None:
    """The node sends to the second subnet from its address there.

    Linux selects the source address of the subnet of the next hop.
    """
    with netns(1):
        server = UdpEchoServer(HOST2, 5811)
    with server:
        assert "PASS" in nettl_client(0, HOST2, True, 5811, 3)
        assert [peer[0] for peer in server.peers] == [NODE2]


def test_mrouter_alias_tcp_source(alias: str) -> None:
    """The node connects to the second subnet from its address there."""
    with netns(1):
        server = socket.create_server((HOST2, 5812))
    with server:
        server.settimeout(10)
        nsh(f"nettl -c {HOST2} -p 5812 -n 64 &")
        conn, peer = server.accept()
        with conn:
            conn.settimeout(10)
            while data := conn.recv(4096):
                conn.sendall(data)
    assert peer[0] == NODE2


@pytest.mark.xfail(
    strict=True,
    reason=(
        "net/inet/ipv4_getsockname.c:ipv4_udp_srcaddr() "
        "returns the primary address d_ipaddr"
    ),
)
def test_mrouter_alias_getsockname(alias: str) -> None:
    """``getsockname`` after a UDP ``connect`` gives the source (Linux)."""
    out = nsh(f"routetl srcaddr {HOST2}")
    assert f"PASS srcaddr {NODE2}" in out, out


def test_mrouter_alias_udp_server(alias: str) -> None:
    """A server bound to any address is reached on the added address."""
    nettl_server(0, True, 5813)
    with netns(1):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    with sock:
        sock.settimeout(5)
        sock.sendto(struct.pack(">I", 0) + b"x" * 60, (NODE2, 5813))
        data, peer = sock.recvfrom(2048)
        sock.sendto(struct.pack(">I", 0xFFFFFFFF), (NODE2, 5813))
    assert data.endswith(b"x" * 60)
    assert peer[0] == NODE2


def test_mrouter_alias_masquerade(alias: str) -> None:
    """NAT into the second subnet uses the node's address in it (Linux).

    Linux ``MASQUERADE`` selects the address for the next hop.
    """
    with netns(1):
        server = UdpEchoServer(HOST2, 5814)
    with server, masquerade(alias):
        with netns(0):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        with sock:
            sock.settimeout(5)
            sock.sendto(b"nat", (HOST2, 5814))
            assert sock.recv(64) == b"nat"
        assert [peer[0] for peer in server.peers] == [NODE2]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("10.52.0.255", id="primary"),
        pytest.param(
            "10.53.0.255",
            id="alias",
            marks=pytest.mark.xfail(
                strict=True,
                reason=(
                    "net/devif/ipv4_input.c:ipv4_in() checks the source "
                    "against d_ipaddr/d_netmask only"
                ),
            ),
        ),
    ],
)
def test_mrouter_alias_martian_source(alias: str, source: str) -> None:
    """A directed broadcast source of either subnet is discarded.

    RFC 1122 3.2.1.3: "A host MUST silently discard an incoming datagram
    containing an IP source address that is invalid by the rules of this
    section."
    """
    echo = struct.pack("!BBHHH", 8, 0, 0, 0x4242, 1) + b"martian!"
    echo = echo[:2] + struct.pack("!H", csum(echo)) + echo[4:]
    mac = node_mac_on(1)
    replies = []
    for src in (HOSTS[1], source):
        with link_capture(1) as cap:
            frame = eth(
                mac,
                cap.getsockname()[4],
                0x0800,
                ipv4_packet(src, NODES[1], 1, echo),
            )
            cap.send(frame)
            got = received_ipv4(cap, src=NODES[1])
            replies.append([p for p in got if p[9] == 1 and p[20] == 0])
    assert len(replies[0]) == 1
    assert replies[1] == []


@pytest.mark.xfail(
    strict=True,
    reason=(
        "net/netdev/netdev_ioctl.c:netdev_ifr_ioctl() drops the "
        ":0 suffix for SIOCSIFFLAGS and takes the interface down"
    ),
)
def test_mrouter_alias_down(alias: str) -> None:
    """``ifdown`` of an alias removes only that address (Linux).

    Linux ``SIOCSIFFLAGS`` on an alias without ``IFF_UP`` deletes the
    alias address; the interface stays up.
    """
    nsh(f"ifdown {alias}:0")
    assert ping_ok(1, NODES[1])
    assert host_ping(1, NODE2, count=1).returncode != 0


def test_mrouter_alias_delete(alias: str) -> None:
    """``SIOCDIFADDR`` of an alias removes only that address (Linux)."""
    assert "PASS deladdr" in nsh(f"routetl deladdr {alias}:0")
    assert f"inet addr:{NODE2}" not in nsh(f"ifconfig {alias}")
    assert ping_ok(1, NODES[1])
    assert host_ping(1, NODE2, count=1).returncode != 0


def test_mrouter_alias_second(alias: str) -> None:
    """Two aliases work side by side."""
    _alias(f"{alias}:1", NODE3)
    assert ping_ok(1, NODE2)
    assert ping_ok(1, NODE3)
    assert ping_ok(1, NODES[1])


@pytest.mark.xfail(
    strict=True,
    reason=(
        "net/netdev/netdev_ioctl.c:netdev_ifr_ioctl() clamps the "
        "alias index and overwrites the last address"
    ),
)
def test_mrouter_alias_table_full(alias: str) -> None:
    """An alias beyond the table size leaves the other addresses (Linux).

    ``CONFIG_NETDEV_MAX_IPv4_ADDR=3``: primary, ``:0`` and ``:1``.
    """
    _alias(f"{alias}:1", NODE3)
    _alias(f"{alias}:2", "10.55.0.10")
    assert ping_ok(1, NODES[1])
    assert ping_ok(1, NODE2)
    assert ping_ok(1, NODE3)
