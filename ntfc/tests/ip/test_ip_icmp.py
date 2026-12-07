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

"""ICMP and ICMPv6 error messages between a node and the host.

The host builds its packets by hand and sends them on the bridge with
an ``AF_PACKET`` socket (``ntfc/tests/_net_raw.py``), so every byte the
node quotes back in an error message is known.

- RFC 1122 4.1.3.1: "If a datagram arrives addressed to a UDP port for
  which there is no pending LISTEN call, UDP SHOULD send an ICMP Port
  Unreachable message."
- RFC 792, Destination Unreachable Message: type 3, code "3 = port
  unreachable", then "Internet Header + 64 bits of Original Data
  Datagram".
- RFC 4443 3.1: "A destination node SHOULD originate a Destination
  Unreachable message with Code 4 in response to a packet for which the
  transport protocol (e.g., UDP) has no listener, if that transport
  protocol has no alternative means to inform the sender."  The message
  carries "As much of invoking packet as possible without the ICMPv6
  packet exceeding the minimum IPv6 MTU".
- RFC 4443 2.4 (f): "an IPv6 node MUST limit the rate of ICMPv6 error
  messages it originates."
- RFC 8200 4: "If, as a result of processing a header, the destination
  node is required to proceed to the next header but the Next Header
  value in the current header is unrecognized by the node, it should
  discard the packet and send an ICMP Parameter Problem message to the
  source of the packet, with an ICMP Code value of 1 ("unrecognized Next
  Header type encountered") and the ICMP Pointer field containing the
  offset of the unrecognized value within the original packet."
- RFC 1122 4.1.3.3: "UDP MUST pass to the application layer all ICMP
  error messages that it receives from the IP layer."
"""

import re
import socket
import struct
from typing import Any, List

import pytest
from _net_common import (
    HOST_IP,
    HOST_IP6,
    NODE_IP6S,
    NODE_IPS,
    VERDICT_RE,
    pattern,
)
from _net_raw import (
    ETH_HDRLEN,
    ETH_P_IP,
    ETH_P_IPV6,
    HOST_MAC,
    BridgeCapture,
    icmpv6_csum_ok,
    inet_csum,
    mac_bytes,
    node_mac,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_UDP", "CONFIG_NET_ICMP"),
    pytest.mark.cmd_check("ping_main"),
    pytest.mark.usefixtures("host_resolved"),
]

NODE = 0
CLOSED_PORT = 5890  # no test binds it on the node or on the host
HOST_PORT = 40890
PAYLOAD_LEN = 32
IPPROTO_UNASSIGNED = 253  # RFC 3692 experimentation value, no protocol
ICMP_DEST_UNREACH = 3
ICMP_PORT_UNREACH = 3
ICMPV6_DEST_UNREACH = 1
ICMPV6_PORT_UNREACH = 4
ICMPV6_PARAM_PROBLEM = 4
ICMPV6_UNKNOWN_NEXTHDR = 1
IPV6_NEXTHDR_OFFSET = 6
FLOOD_COUNT = 200
FLOOD_INTERVAL = 0.005
FLOOD_MAX_ERRORS = FLOOD_COUNT // 2

ICMPV6_RATE_LIMIT_BUG = (
    "net/icmpv6/icmpv6_reply.c:87: icmpv6_reply() builds an error message "
    "on every call and nothing limits the rate (no token bucket, no "
    "counter, no Kconfig option); net/udp/udp_input.c:432 calls it for "
    "every datagram to a port without a listener"
)

IPV6_NEXTHDR_BUG = (
    "net/devif/ipv6_input.c:626: ipv6_in() drops a packet whose Next "
    "Header is not a known protocol ('default:' of the protocol switch, "
    "'goto drop') and never calls icmpv6_reply() with "
    "ICMPv6_PACKET_PARAM_PROBLEM"
)

UDP_ICMP_ERROR_BUG = (
    "net/icmp/icmp_input.c:398: icmp_input() looks at a Destination "
    "Unreachable message only for ICMP_FRAG_NEEDED (and only with "
    "CONFIG_NET_ICMP_PMTU_ENTRIES > 0), net/icmpv6/icmpv6_input.c has no "
    "case for ICMPv6_DEST_UNREACHABLE at all: a Port Unreachable is "
    "dropped and never reaches the UDP connection, so recv() and send() "
    "of a connected UDP socket never fail with ECONNREFUSED"
)


def _core() -> Any:
    """Return the NTFC core handler of the node under test.

    :return: ``ProductCore`` for core 0
    """
    return pytest.products[NODE].core(0)


def _frame(node: bytes, ethertype: int, packet: bytes) -> bytes:
    """Put an IP packet into an Ethernet frame from the host to the node.

    :param node: node MAC address
    :param ethertype: ethertype of the packet
    :param packet: IP packet
    :return: frame
    """
    return node + mac_bytes(HOST_MAC) + struct.pack("!H", ethertype) + packet


def _udp(pseudo: bytes, dport: int, payload: bytes) -> bytes:
    """Build a UDP datagram from :data:`HOST_PORT`.

    :param pseudo: source and destination address bytes
    :param dport: destination port
    :param payload: UDP payload
    :return: UDP header and payload
    """
    length = 8 + len(payload)
    head = struct.pack("!HHH", HOST_PORT, dport, length)
    if len(pseudo) == 8:
        pseudo += struct.pack("!BBH", 0, socket.IPPROTO_UDP, length)
    else:
        pseudo += struct.pack("!IHBB", length, 0, 0, socket.IPPROTO_UDP)
    csum = inet_csum(pseudo + head + b"\x00\x00" + payload) or 0xFFFF
    return head + struct.pack("!H", csum) + payload


def _udp4_packet(dport: int, payload: bytes, ident: int = 1) -> bytes:
    """Build an IPv4 UDP packet from the host to the node.

    :param dport: destination port
    :param payload: UDP payload
    :param ident: IP identification
    :return: IPv4 packet
    """
    addrs = socket.inet_aton(HOST_IP) + socket.inet_aton(NODE_IPS[NODE])
    udp = _udp(addrs, dport, payload)
    head = struct.pack(
        "!BBHHHBBH", 0x45, 0, 20 + len(udp), ident, 0, 64, 17, 0
    )
    csum = inet_csum(head + addrs)
    return head[:10] + struct.pack("!H", csum) + addrs + udp


def _ipv6_packet(nxt: int, payload: bytes) -> bytes:
    """Build an IPv6 packet from the host to the node.

    :param nxt: Next Header value
    :param payload: everything after the IPv6 header
    :return: IPv6 packet
    """
    return (
        struct.pack("!IHBB", 0x60000000, len(payload), nxt, 64)
        + socket.inet_pton(socket.AF_INET6, HOST_IP6)
        + socket.inet_pton(socket.AF_INET6, NODE_IP6S[NODE])
        + payload
    )


def _udp6_packet(dport: int, payload: bytes) -> bytes:
    """Build an IPv6 UDP packet from the host to the node.

    :param dport: destination port
    :param payload: UDP payload
    :return: IPv6 packet
    """
    addrs = socket.inet_pton(socket.AF_INET6, HOST_IP6)
    addrs += socket.inet_pton(socket.AF_INET6, NODE_IP6S[NODE])
    return _ipv6_packet(socket.IPPROTO_UDP, _udp(addrs, dport, payload))


def _ipv4(frame: bytes) -> bytes:
    """Return the IPv4 packet of a frame without Ethernet padding.

    :param frame: Ethernet frame with an IPv4 packet
    :return: IPv4 packet, Total Length bytes long
    """
    (total,) = struct.unpack("!H", frame[ETH_HDRLEN + 2 : ETH_HDRLEN + 4])
    return frame[ETH_HDRLEN : ETH_HDRLEN + total]


def _ipv6(frame: bytes) -> bytes:
    """Return the IPv6 packet of a frame without Ethernet padding.

    :param frame: Ethernet frame with an IPv6 packet
    :return: IPv6 packet, header and Payload Length bytes
    """
    (length,) = struct.unpack("!H", frame[ETH_HDRLEN + 4 : ETH_HDRLEN + 6])
    return frame[ETH_HDRLEN : ETH_HDRLEN + 40 + length]


def _icmp_error_from_node(frame: bytes) -> bool:
    """Match an ICMP Destination Unreachable message from the node.

    :param frame: captured IPv4 frame
    :return: True for such a message
    """
    packet = _ipv4(frame)
    ihl = (packet[0] & 0x0F) * 4
    return (
        len(packet) >= ihl + 8
        and packet[9] == socket.IPPROTO_ICMP
        and packet[12:16] == socket.inet_aton(NODE_IPS[NODE])
        and packet[ihl] == ICMP_DEST_UNREACH
    )


def _icmpv6_error_from_node(frame: bytes) -> bool:
    """Match an ICMPv6 error message from the node.

    RFC 4443 2.1: error messages have message types 0 to 127.

    :param frame: captured IPv6 frame
    :return: True for such a message
    """
    packet = _ipv6(frame)
    return (
        len(packet) >= 48
        and packet[6] == socket.IPPROTO_ICMPV6
        and packet[8:24] == socket.inet_pton(socket.AF_INET6, NODE_IP6S[NODE])
        and packet[40] < 128
    )


def _host_port_unreachable(frame: bytes) -> bool:
    """Match a Port Unreachable message that the host sends to the node.

    :param frame: captured frame the host sent
    :return: True for an ICMP or ICMPv6 Port Unreachable message
    """
    (ethertype,) = struct.unpack("!H", frame[12:14])
    if ethertype == ETH_P_IP:
        packet = _ipv4(frame)
        ihl = (packet[0] & 0x0F) * 4
        return (
            len(packet) >= ihl + 8
            and packet[9] == socket.IPPROTO_ICMP
            and packet[ihl] == ICMP_DEST_UNREACH
            and packet[ihl + 1] == ICMP_PORT_UNREACH
        )
    if ethertype == ETH_P_IPV6:
        packet = _ipv6(frame)
        return (
            len(packet) >= 48
            and packet[6] == socket.IPPROTO_ICMPV6
            and packet[40] == ICMPV6_DEST_UNREACH
            and packet[41] == ICMPV6_PORT_UNREACH
        )
    return False


def _assert_alive() -> None:
    """Check that the node still answers on its console."""
    assert _core().sendCommand("echo tl-alive", "tl-alive", timeout=10) == 0


@pytest.fixture
def host_resolved() -> None:
    """Make the node resolve the link-layer address of the host.

    An error message to an unresolved address would wait for the
    address resolution.
    """
    core = _core()
    assert core.sendCommand(f"ping -c 1 {HOST_IP}", " 0% packet loss") == 0
    if core.conf.kv_check("CONFIG_NET_IPv6"):
        ret = core.sendCommand(f"ping6 -c 1 {HOST_IP6}", " 0% packet loss")
        assert ret == 0


def test_udp_closed_port_unreachable() -> None:
    """A UDP datagram to a closed port gets an ICMP Port Unreachable.

    RFC 1122 4.1.3.1: "If a datagram arrives addressed to a UDP port for
    which there is no pending LISTEN call, UDP SHOULD send an ICMP Port
    Unreachable message."  RFC 792: type 3, code "3 = port unreachable",
    followed by "Internet Header + 64 bits of Original Data Datagram".
    PASS: one ICMP type 3 code 3 message from the node with a correct
    checksum, quoting the IP header and the UDP header of the datagram.
    """
    packet = _udp4_packet(CLOSED_PORT, pattern(0, PAYLOAD_LEN))
    mac = node_mac(_core())
    with BridgeCapture(ETH_P_IP) as cap:
        cap.send(_frame(mac, ETH_P_IP, packet))
        errors = cap.frames(3, _icmp_error_from_node, count=1)
    assert len(errors) == 1
    reply = _ipv4(errors[0])
    icmp = reply[(reply[0] & 0x0F) * 4 :]
    assert icmp[1] == ICMP_PORT_UNREACH
    assert inet_csum(icmp) == 0
    assert icmp[8:36] == packet[:28]
    _assert_alive()


@pytest.mark.dep_config("CONFIG_NET_IPv6", "CONFIG_NET_ICMPv6")
def test_udp6_closed_port_unreachable() -> None:
    """A UDP datagram to a closed port gets an ICMPv6 Port Unreachable.

    RFC 4443 3.1: "A destination node SHOULD originate a Destination
    Unreachable message with Code 4 in response to a packet for which
    the transport protocol (e.g., UDP) has no listener, if that
    transport protocol has no alternative means to inform the sender."
    The message carries "As much of invoking packet as possible without
    the ICMPv6 packet exceeding the minimum IPv6 MTU".  PASS: one
    ICMPv6 type 1 code 4 message from the node with a correct checksum,
    quoting the whole 80-byte datagram.
    """
    packet = _udp6_packet(CLOSED_PORT, pattern(0, PAYLOAD_LEN))
    mac = node_mac(_core())
    with BridgeCapture(ETH_P_IPV6) as cap:
        cap.send(_frame(mac, ETH_P_IPV6, packet))
        errors = cap.frames(3, _icmpv6_error_from_node, count=1)
    assert len(errors) == 1
    reply = _ipv6(errors[0])
    assert reply[40] == ICMPV6_DEST_UNREACH
    assert reply[41] == ICMPV6_PORT_UNREACH
    assert icmpv6_csum_ok(reply)
    assert reply[48:] == packet
    _assert_alive()


def _flood_errors(mac: bytes) -> List[bytes]:
    """Send the flood to the closed port and capture the error messages.

    :param mac: node MAC address
    :return: frames with ICMPv6 error messages from the node
    """
    errors: List[bytes] = []
    with BridgeCapture(ETH_P_IPV6) as cap:
        for seq in range(FLOOD_COUNT):
            payload = struct.pack("!I", seq) + pattern(seq, PAYLOAD_LEN)
            cap.send(
                _frame(mac, ETH_P_IPV6, _udp6_packet(CLOSED_PORT, payload))
            )
            errors += cap.frames(FLOOD_INTERVAL, _icmpv6_error_from_node)
        errors += cap.frames(2, _icmpv6_error_from_node)
    return errors


@pytest.mark.xfail(strict=True, reason=ICMPV6_RATE_LIMIT_BUG)
@pytest.mark.dep_config("CONFIG_NET_IPv6", "CONFIG_NET_ICMPv6")
def test_icmpv6_error_rate_limit() -> None:
    """A stream of datagrams to a closed port gets rate-limited errors.

    RFC 4443 2.4 (f): "an IPv6 node MUST limit the rate of ICMPv6 error
    messages it originates.  This situation may occur when a source
    sending a stream of erroneous packets fails to heed the resulting
    ICMPv6 error messages."  The recommended token bucket limits "the
    average rate of transmission to N" and allows "up to B error
    messages to be transmitted in a burst".  The host sends 200
    datagrams, 5 ms apart, to a closed port and ignores the errors.
    PASS: the node answers with at least one and at most 100 ICMPv6
    error messages.
    """
    errors = _flood_errors(node_mac(_core()))
    _assert_alive()
    assert 1 <= len(errors) <= FLOOD_MAX_ERRORS, len(errors)


@pytest.mark.xfail(strict=True, reason=IPV6_NEXTHDR_BUG)
@pytest.mark.dep_config("CONFIG_NET_IPv6", "CONFIG_NET_ICMPv6")
def test_ipv6_unknown_next_header() -> None:
    """An unrecognized Next Header gets a Parameter Problem, code 1.

    RFC 8200 4: "If, as a result of processing a header, the destination
    node is required to proceed to the next header but the Next Header
    value in the current header is unrecognized by the node, it should
    discard the packet and send an ICMP Parameter Problem message to the
    source of the packet, with an ICMP Code value of 1 ("unrecognized
    Next Header type encountered") and the ICMP Pointer field containing
    the offset of the unrecognized value within the original packet."
    RFC 4443 3.4: "it MUST discard the packet and SHOULD originate an
    ICMPv6 Parameter Problem message to the packet's source".  The host
    sends an IPv6 packet with Next Header 253.  PASS: one ICMPv6 type 4
    code 1 message from the node with a correct checksum, Pointer 6 (the
    Next Header field of the IPv6 header), quoting the packet.
    """
    packet = _ipv6_packet(IPPROTO_UNASSIGNED, pattern(0, PAYLOAD_LEN))
    mac = node_mac(_core())
    with BridgeCapture(ETH_P_IPV6) as cap:
        cap.send(_frame(mac, ETH_P_IPV6, packet))
        errors = cap.frames(3, _icmpv6_error_from_node, count=1)
    _assert_alive()
    assert len(errors) == 1
    reply = _ipv6(errors[0])
    assert reply[40] == ICMPV6_PARAM_PROBLEM
    assert reply[41] == ICMPV6_UNKNOWN_NEXTHDR
    assert struct.unpack("!I", reply[44:48])[0] == IPV6_NEXTHDR_OFFSET
    assert icmpv6_csum_ok(reply)
    assert reply[48:] == packet


@pytest.mark.xfail(strict=True, reason=UDP_ICMP_ERROR_BUG)
@pytest.mark.cmd_check("nettl_main")
@pytest.mark.parametrize("ipv6", [False, True], ids=["v4", "v6"])
def test_udp_connected_refused(ipv6: bool) -> None:
    """A connected UDP socket learns that the peer port is closed.

    RFC 1122 4.1.3.3: "UDP MUST pass to the application layer all ICMP
    error messages that it receives from the IP layer."  POSIX names no
    errno for it on send() or recv(); Linux udp(7): "ECONNREFUSED No
    receiver was associated with the destination address.  This might
    be caused by a previous packet sent over the socket."  The node
    connects a UDP socket to a closed host port and sends a datagram;
    the host answers with a Port Unreachable message.  PASS: the
    following recv() or send() on the socket fails with ECONNREFUSED.
    """
    addr = f"{HOST_IP6} -6" if ipv6 else HOST_IP
    with BridgeCapture() as cap:
        ret = _core().sendCommandReadUntilPattern(
            f"nettl -c {addr} -u -x -p {CLOSED_PORT} -l 16 -t 2",
            pattern=VERDICT_RE,
            timeout=30,
        )
        unreachable = cap.frames(
            1, _host_port_unreachable, outgoing=True, count=1
        )
    found = re.search(VERDICT_RE, ret.output)
    assert found, ret.output
    assert len(unreachable) == 1, "host sent no Port Unreachable"
    assert found.group(0).startswith("nettl: PASS"), found.group(0)
