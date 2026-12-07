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

"""Raw packet sockets of a node against the host, on the wire.

Node 0 runs the ``nettl -K`` cases on ``eth0`` with frames of the IEEE
802 local experimental ethertype 0x88b5; the host sends and captures
them on the bridge.  Linux packet(7) defines the interface:

- "SOCK_RAW packets are passed to and from the device driver without
  any changes in the packet data.  When receiving a packet, the address
  is still parsed and passed in a standard sockaddr_ll address
  structure.  When transmitting a packet, the user-supplied buffer
  should contain the physical-layer header.  That packet is then queued
  unmodified to the network driver of the interface defined by the
  destination address."
- "When you send packets, it is enough to specify sll_family, sll_addr,
  sll_halen, sll_ifindex, and sll_protocol."
- "sll_addr sll_halen contain the physical-layer (e.g., IEEE 802.3)
  address and its size."
- "ENODEV Unknown device name or interface index specified in interface
  address."
"""

import re
import struct
from typing import Any, Dict

import pytest
from _net_common import VERDICT_RE, pattern
from _net_raw import HOST_MAC, BridgeCapture, mac_bytes, node_mac

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_PKT"),
    pytest.mark.cmd_check("nettl_main"),
]

NODE = 0
IFNAME = "eth0"
ETHERTYPE = 0x88B5  # NETTL_PKT_ETHERTYPE in apps/nettl/nettl_pkt.c
PAYLOAD_LEN = 100  # NETTL_PKT_PAYLOAD
BROADCAST = b"\xff" * 6
ENODEV = 19
EAGAIN = 11
POLLIN = 0x01
_FIELD_RE = re.compile(r"(\w+)=(\S+)")

E1000_FCS_BUG = (
    "drivers/net/e1000.c:1388: e1000_enable() sets RCTL without "
    "E1000_RCTL_SECRC, so the length of a received frame (rx->len, "
    "e1000_receive(), line 722) counts the 4-byte FCS and every frame "
    "goes up the stack 4 bytes too long"
)

SLL_PROTOCOL_BUG = (
    "net/pkt/pkt_recvmsg.c:212: pkt_recvfrom_sender() sets sll_protocol "
    "to pstate->pr_type, which is the socket type (SOCK_RAW = 3, host "
    "byte order), not the ethertype of the received frame"
)


def _core() -> Any:
    """Return the NTFC core handler of the node under test.

    :return: ``ProductCore`` for core 0
    """
    return pytest.products[NODE].core(0)


def _fields(output: str) -> Dict[str, str]:
    """Parse the ``key=value`` fields of the nettl verdict line.

    :param output: node output
    :return: fields of the verdict line, ``verdict`` is PASS or FAIL
    """
    found = re.search(VERDICT_RE, output)
    assert found, output
    fields = dict(_FIELD_RE.findall(found.group(0)))
    fields["verdict"] = found.group(1)
    return fields


def _case(name: str) -> Dict[str, str]:
    """Run a packet socket case on the node.

    :param name: ``nettl -K`` case
    :return: fields of the verdict line
    """
    ret = _core().sendCommandReadUntilPattern(
        f"nettl -K {name} -i {IFNAME}", pattern=VERDICT_RE, timeout=30
    )
    return _fields(ret.output)


def _receive_case(name: str) -> Dict[str, str]:
    """Run a receiving case: send one frame once the socket is bound.

    :param name: ``nettl -K`` case
    :return: fields of the verdict line
    """
    frame = (
        node_mac(_core(), IFNAME)
        + mac_bytes(HOST_MAC)
        + struct.pack("!H", ETHERTYPE)
        + pattern(0, PAYLOAD_LEN)
    )
    with BridgeCapture(ETHERTYPE) as cap:
        ret = _core().sendCommand(
            f"nettl -K {name} -i {IFNAME} -t 10 &",
            "nettl: bound 0",
            timeout=10,
        )
        assert ret == 0
        cap.send(frame)
        result = _core().readUntilPattern(VERDICT_RE, timeout=20)
    return _fields(result.output)


def test_pkt_sendto_unbound() -> None:
    """sendto() on an unbound raw socket puts the exact frame on the wire.

    packet(7): "When transmitting a packet, the user-supplied buffer
    should contain the physical-layer header.  That packet is then
    queued unmodified to the network driver of the interface defined by
    the destination address."  "When you send packets, it is enough to
    specify sll_family, sll_addr, sll_halen, sll_ifindex, and
    sll_protocol."  The node sends a 114-byte broadcast frame with a
    ``sockaddr_ll`` whose ``sll_ifindex`` is ``eth0``, on a socket that
    was never bound.  PASS: sendto() returns 114 and the host captures
    exactly one frame of the ethertype, byte for byte the frame the node
    built.
    """
    expected = (
        BROADCAST
        + node_mac(_core(), IFNAME)
        + struct.pack("!H", ETHERTYPE)
        + pattern(0, PAYLOAD_LEN)
    )
    with BridgeCapture(ETHERTYPE) as cap:
        fields = _case("sendto")
        frames = cap.frames(1, lambda frame: True)
    assert fields["verdict"] == "PASS", fields
    assert frames == [expected]


def test_pkt_sendto_bad_ifindex() -> None:
    """sendto() to an interface index without a device fails with ENODEV.

    packet(7): "ENODEV Unknown device name or interface index specified
    in interface address."  PASS: sendto() with a ``sll_ifindex`` that
    ``if_indextoname()`` does not know returns -1 with ENODEV, and the
    host captures no frame of the ethertype.
    """
    with BridgeCapture(ETHERTYPE) as cap:
        fields = _case("badif")
        frames = cap.frames(1, lambda frame: True)
    assert int(fields["errno"]) == ENODEV, fields
    assert fields["verdict"] == "PASS", fields
    assert frames == []


def test_pkt_recv_timeout() -> None:
    """recv() on an idle socket fails with EAGAIN after SO_RCVTIMEO.

    POSIX 2.10.16: "The SO_RCVTIMEO option is an option to set a timeout
    value for input operations."  "If a receive operation has blocked
    for this much time without receiving additional data, it shall
    return with a partial count or errno shall be set to [EAGAIN] or
    [EWOULDBLOCK] if no data were received."  The socket is bound to
    ``eth0`` and the test ethertype, which nobody sends, with a timeout
    of 500 ms.  PASS: recv() returns -1 with EAGAIN, not earlier than
    500 ms (one 10 ms tick allowed) and not later than 1000 ms.
    """
    fields = _case("rcvtimeo")
    assert int(fields["errno"]) == EAGAIN, fields
    assert fields["verdict"] == "PASS", fields


def test_pkt_poll_before_bind() -> None:
    """poll() that waits on a socket before bind() sees the frame after.

    POSIX poll(): "POLLIN Data other than high-priority data may be read
    without blocking."  packet(7): "To get packets only from a specific
    interface use bind(2) specifying an address in a struct sockaddr_ll
    to bind the packet socket to an interface."  One thread waits in
    poll(POLLIN) on the unbound socket, another binds it to ``eth0``
    300 ms later; then the host sends one frame of the ethertype to the
    node.  PASS: poll() returns 1 with POLLIN and a non-blocking
    recvfrom() returns the bytes of the frame.
    """
    fields = _receive_case("pollbind")
    assert int(fields["poll"]) == 1, fields
    assert int(fields["revents"], 16) & POLLIN, fields
    assert fields["verdict"] == "PASS", fields


def test_pkt_recvfrom_source_address() -> None:
    """recvfrom() returns the MAC address of the sender in sll_addr.

    packet(7): "When receiving a packet, the address is still parsed
    and passed in a standard sockaddr_ll address structure."  "sll_addr
    sll_halen contain the physical-layer (e.g., IEEE 802.3) address and
    its size."  The host sends one frame of the ethertype from its
    bridge address to the node.  PASS: recvfrom() returns the frame
    with ``sll_halen`` 6 and ``sll_addr`` the host MAC address.
    """
    fields = _receive_case("recvfrom")
    assert fields["verdict"] == "PASS", fields
    assert int(fields["halen"]) == 6, fields
    assert fields["from"] == HOST_MAC, fields


def test_pkt_recvfrom_frame_length(request: pytest.FixtureRequest) -> None:
    """recvfrom() returns the frame with the length the host sent.

    packet(7): "SOCK_RAW packets are passed to and from the device
    driver without any changes in the packet data."  The host sends one
    114-byte frame of the ethertype to the node.  PASS: recvfrom()
    returns 114.
    """
    if _core().conf.kv_check("CONFIG_NET_E1000"):
        request.applymarker(
            pytest.mark.xfail(strict=True, reason=E1000_FCS_BUG)
        )
    fields = _receive_case("recvfrom")
    assert fields["verdict"] == "PASS", fields
    assert int(fields["ret"]) == len(BROADCAST) * 2 + 2 + PAYLOAD_LEN, fields


@pytest.mark.xfail(strict=True, reason=SLL_PROTOCOL_BUG)
def test_pkt_recvfrom_protocol() -> None:
    """recvfrom() returns the ethertype of the frame in sll_protocol.

    packet(7): "sll_protocol is the standard ethernet protocol type in
    network byte order as defined in the <linux/if_ether.h> include
    file."  The host sends one frame of ethertype 0x88b5 to the node.
    PASS: recvfrom() returns the frame with ``sll_protocol``
    ``htons(0x88b5)``.
    """
    fields = _receive_case("recvfrom")
    assert fields["verdict"] == "PASS", fields
    assert int(fields["proto"], 16) == ETHERTYPE, fields
