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

"""What the router must not forward: broadcasts and martian sources."""

from typing import List

import pytest
from _mroute_common import (
    GROUP,
    add_route,
    add_vifs,
    daemon,
    link_capture,
    node_mac_on,
    received_ipv4,
    udp_packet,
)
from _net_frames import eth
from _router_common import HOSTS, ping_ok

pytestmark = pytest.mark.dep_config("CONFIG_NET_IPFORWARD_MULTICAST")

PORT = 5802
GROUP_MAC = b"\x01\x00\x5e\x01\x01\x01"


def _inject(dst_mac: bytes, src: str, dst: str) -> List[bytes]:
    """Send a UDP datagram from host A; return what reaches host B.

    :param dst_mac: Ethernet destination
    :param src: IPv4 source
    :param dst: IPv4 destination
    :return: packets of that source and port seen on host B
    """
    packet = udp_packet(src, dst, PORT, b"martian")
    with link_capture(1) as out, link_capture(0) as cap:
        mac = cap.getsockname()[4]
        for _ in range(3):
            cap.send(eth(dst_mac, mac, 0x0800, packet))
        got = received_ipv4(out, src=src)
    return [p for p in got if p[9] == 17 and p[-7:] == b"martian"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "net/netforward/ipv4_forward.c:ipv4_forward_broadcast() "
        "also forwards 255.255.255.255"
    ),
)
def test_mrouter_limited_broadcast(router_ifs: List[str]) -> None:
    """A limited broadcast stays on its network.

    RFC 1812 5.3.5.1: "Limited broadcasts MUST NOT be forwarded."
    """
    assert ping_ok(0, "10.51.0.10")
    assert _inject(b"\xff" * 6, HOSTS[0], "255.255.255.255") == []


@pytest.mark.parametrize(
    "source",
    ["224.1.1.1", "255.255.255.255", "10.51.0.255"],
    ids=["multicast", "broadcast", "directed_broadcast"],
)
def test_mrouter_martian_source(router_ifs: List[str], source: str) -> None:
    """A group datagram with a source that is no host is discarded.

    RFC 1122 3.2.1.3: "A host MUST silently discard an incoming datagram
    containing an IP source address that is invalid by the rules of this
    section."
    """
    with daemon():
        add_vifs(router_ifs)
        add_route(GROUP, 0)
        assert len(_inject(GROUP_MAC, HOSTS[0], GROUP)) == 3
        assert _inject(GROUP_MAC, source, GROUP) == []


@pytest.mark.parametrize(
    "source",
    ["224.1.1.1", "255.255.255.255", "10.51.0.255"],
    ids=["multicast", "broadcast", "directed_broadcast"],
)
def test_mrouter_martian_unicast(router_ifs: List[str], source: str) -> None:
    """A unicast datagram with a source that is no host is not forwarded.

    RFC 1122 3.2.1.3, as above.
    """
    assert ping_ok(0, HOSTS[1])
    mac = node_mac_on(0)
    assert len(_inject(mac, HOSTS[0], HOSTS[1])) == 3
    assert _inject(mac, source, HOSTS[1]) == []
