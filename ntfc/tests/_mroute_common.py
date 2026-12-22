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

"""Multicast forwarding helpers: routing daemon, host sender and receiver.

The node runs ``routetl mrd``, controlled through ``/dev/routetl``. Host A
and host B are the namespaces of :mod:`_router_common`.
"""

import re
import socket
import struct
import time
from contextlib import contextmanager
from typing import Iterator, List, Optional, Tuple

from _net_frames import csum
from _router_common import HOSTS, HOSTS6, NODES, core, netns, nsh

GROUP = "239.1.1.1"
GROUP6 = "ff05::1:1"
HOST_IFS = ("tl-ra0", "tl-rb0")

#: Linux values missing from the ``socket`` module
IP_RECVTTL = 12
ETH_P_ALL = 0x0003

VERDICT_RE = r"routetl: (PASS|FAIL) {}[^\n]*\n"

#: (data, source address, TTL or hop limit)
Datagram = Tuple[bytes, str, int]


def mr(op: str, timeout: float = 15) -> str:
    """Run one operation in the node's routing daemon.

    :param op: operation line of ``routetl mrd``
    :param timeout: seconds to wait for its verdict
    :return: ``"PASS"`` or the errno name of the failure
    """
    verdict = VERDICT_RE.format(re.escape(op))
    ret = core().sendCommandReadUntilPattern(
        f'echo "{op}" > /dev/routetl', pattern=verdict, timeout=timeout
    )
    found = re.search(
        rf"routetl: (PASS|FAIL) {re.escape(op)}(?: (\w+))?\s*$",
        str(ret.output),
        re.MULTILINE,
    )
    assert found is not None, ret.output
    return "PASS" if found[1] == "PASS" else str(found[2])


@contextmanager
def daemon(ipv6: bool = False) -> Iterator[None]:
    """Run the routing daemon on the node for the block.

    :param ipv6: configure IPv6 multicast routing (MRT6_*)
    """
    ret = core().sendCommandReadUntilPattern(
        f"routetl mrd {'-6 ' if ipv6 else ''}&",
        pattern=r"routetl: (PASS ready|FAIL)[^\n]*\n",
        timeout=15,
    )
    assert "routetl: PASS ready" in str(ret.output), ret.output
    try:
        yield
    finally:
        core().sendCommandReadUntilPattern(
            'echo "quit" > /dev/routetl',
            pattern=r"routetl: PASS quit",
            timeout=15,
        )
        nsh("sleep 1")


def add_vifs(names: List[str]) -> None:
    """Make the daemon the multicast router of both node interfaces.

    Vif 0 is the A side, vif 1 the B side.

    :param names: node interface name per side
    """
    assert mr("init") == "PASS"
    for vif, name in enumerate(names):
        assert mr(f"addvif {vif} {name}") == "PASS"


def add_route(group: str, parent: int, ttls: str = "1,1") -> None:
    """Add a (*,G) entry.

    :param group: multicast group
    :param parent: vif the group arrives on
    :param ttls: TTL threshold of vif 0, vif 1, ...; 0 means not used
    """
    assert mr(f"addmfc {group} {parent} {ttls}") == "PASS"


class Receiver:
    """UDP socket of a host that joined a multicast group."""

    def __init__(self, side: int, group: str, port: int) -> None:
        """Bind and join on the host's interface.

        :param side: 0 for host A, 1 for host B
        :param group: IPv4 or IPv6 multicast group
        :param port: UDP port
        """
        self.ipv6 = ":" in group
        family = socket.AF_INET6 if self.ipv6 else socket.AF_INET
        with netns(side):
            self.sock = socket.socket(family, socket.SOCK_DGRAM)
            index = socket.if_nametoindex(HOST_IFS[side])
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((group, port))
        if self.ipv6:
            self.sock.setsockopt(
                socket.IPPROTO_IPV6,
                socket.IPV6_JOIN_GROUP,
                socket.inet_pton(family, group) + struct.pack("@I", index),
            )
            self.sock.setsockopt(
                socket.IPPROTO_IPV6, socket.IPV6_RECVHOPLIMIT, 1
            )
        else:
            self.sock.setsockopt(
                socket.IPPROTO_IP,
                socket.IP_ADD_MEMBERSHIP,
                socket.inet_aton(group) + socket.inet_aton(HOSTS[side]),
            )
            self.sock.setsockopt(socket.IPPROTO_IP, IP_RECVTTL, 1)

    def __enter__(self) -> "Receiver":
        """Return the joined socket.

        :return: this receiver
        """
        return self

    def __exit__(self, *args: object) -> None:
        """Leave the group and close."""
        self.sock.close()

    def datagrams(self, seconds: float = 1.5) -> List[Datagram]:
        """Collect what arrives within ``seconds``.

        :param seconds: time to wait
        :return: datagrams in order of arrival
        """
        found: List[Datagram] = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.sock.settimeout(max(0.01, end - time.monotonic()))
            try:
                data, anc, _flags, peer = self.sock.recvmsg(65535, 64)
            except socket.timeout:
                break
            ttl = next(struct.unpack("@i", item[2][:4])[0] for item in anc)
            found.append((data, peer[0], ttl))
        return found


def send_group(
    side: int,
    group: str,
    port: int,
    data: bytes,
    ttl: int = 8,
    count: int = 3,
) -> None:
    """Send UDP datagrams from a host to a multicast group.

    :param side: 0 for host A, 1 for host B
    :param group: IPv4 or IPv6 multicast group
    :param port: destination port
    :param data: payload
    :param ttl: TTL or hop limit
    :param count: number of datagrams
    """
    ipv6 = ":" in group
    family = socket.AF_INET6 if ipv6 else socket.AF_INET
    with netns(side):
        sock = socket.socket(family, socket.SOCK_DGRAM)
        index = socket.if_nametoindex(HOST_IFS[side])
    with sock:
        if ipv6:
            sock.bind((HOSTS6[side], 0))
            sock.setsockopt(
                socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, index
            )
            sock.setsockopt(
                socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, ttl
            )
        else:
            sock.setsockopt(
                socket.IPPROTO_IP,
                socket.IP_MULTICAST_IF,
                socket.inet_aton(HOSTS[side]),
            )
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, ttl)
        for _ in range(count):
            sock.sendto(data, (group, port))
            time.sleep(0.05)


def forwarded(
    src: int,
    group: str,
    port: int,
    data: bytes = b"mroute",
    ttl: int = 8,
) -> List[Datagram]:
    """Send three datagrams from one host; return what the other one got.

    :param src: side of the sender
    :param group: multicast group
    :param port: UDP port
    :param data: payload
    :param ttl: TTL or hop limit of the sender
    :return: datagrams the other host received
    """
    with Receiver(1 - src, group, port) as rx:
        send_group(src, group, port, data, ttl)
        return rx.datagrams()


def ipv4_packet(src: str, dst: str, proto: int, payload: bytes) -> bytes:
    """Build an IPv4 packet with TTL 8.

    :param src: source address
    :param dst: destination address
    :param proto: protocol number
    :param payload: everything after the header
    :return: packet
    """
    head = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        20 + len(payload),
        0x1234,
        0,
        8,
        proto,
        0,
        socket.inet_aton(src),
        socket.inet_aton(dst),
    )
    return head[:10] + struct.pack("!H", csum(head)) + head[12:] + payload


def udp_packet(src: str, dst: str, port: int, data: bytes) -> bytes:
    """Build an IPv4/UDP packet (UDP checksum 0).

    :param src: source address
    :param dst: destination address
    :param port: source and destination port
    :param data: payload
    :return: packet
    """
    udp = struct.pack("!HHHH", port, port, 8 + len(data), 0) + data
    return ipv4_packet(src, dst, 17, udp)


def node_mac_on(side: int) -> bytes:
    """Return the Ethernet address of the node's interface on a side.

    :param side: 0 for host A, 1 for host B
    :return: MAC address the host resolves for the node
    """
    with netns(side):
        with open("/proc/thread-self/net/arp", encoding="ascii") as arp:
            rows = [line.split() for line in arp]
    mac = next(row[3] for row in rows if row[0] == NODES[side])
    return bytes.fromhex(mac.replace(":", ""))


@contextmanager
def link_capture(side: int) -> Iterator[socket.socket]:
    """Open a packet socket on a host's interface.

    :param side: 0 for host A, 1 for host B
    """
    with netns(side):
        sock = socket.socket(
            socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL)
        )
        sock.bind((HOST_IFS[side], ETH_P_ALL))
    with sock:
        yield sock


def received_ipv4(
    sock: socket.socket, seconds: float = 1.5, src: Optional[str] = None
) -> List[bytes]:
    """Collect the IPv4 packets that arrive on a packet socket.

    :param sock: socket from :func:`link_capture`
    :param seconds: capture time
    :param src: keep only this source address
    :return: IPv4 packets (without the Ethernet header)
    """
    found: List[bytes] = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        sock.settimeout(max(0.01, end - time.monotonic()))
        try:
            frame, addr = sock.recvfrom(4096)
        except socket.timeout:
            break
        if addr[2] == socket.PACKET_OUTGOING or frame[12:14] != b"\x08\x00":
            continue
        packet = frame[14:]
        if src is None or socket.inet_ntoa(packet[12:16]) == src:
            found.append(packet)
    return found
