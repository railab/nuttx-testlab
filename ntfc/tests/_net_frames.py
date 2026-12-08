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

"""Raw Ethernet frames on the host TAP of a QEMU node.

An ``AF_PACKET`` socket on the node's TAP (``tl-tap0`` for node0) sees
exactly the frames the node sends and delivers frames to the node only,
without the host bridge or the host IP stack in between.
"""

import socket
import struct
import threading
import time
from typing import Callable, List, NamedTuple, Optional

TAPS = ("tl-tap0", "tl-tap1")
NODE_MACS = (
    bytes.fromhex("5254002a0010"),
    bytes.fromhex("5254002a0011"),
)

ETH_P_ALL = 0x0003
ETH_P_IP = 0x0800
ETH_P_ARP = 0x0806
ETH_P_8021Q = 0x8100
ETH_P_IPV6 = 0x86DD

IPPROTO_HOPOPTS = 0
IPPROTO_ICMP = 1
IPPROTO_IGMP = 2
IPPROTO_UDP = 17
IPPROTO_ICMPV6 = 58

SOL_PACKET = 263
PACKET_AUXDATA = 8
TP_STATUS_VLAN_VALID = 0x10
_AUXDATA = struct.Struct("IIIHHHH")


class Frame(NamedTuple):
    """One captured Ethernet frame."""

    time: float  #: capture time (``time.monotonic()``)
    dst: bytes  #: destination MAC
    src: bytes  #: source MAC
    tci: Optional[int]  #: 802.1Q Tag Control Information, None if untagged
    etype: int  #: EtherType (after the 802.1Q tag, if any)
    payload: bytes  #: everything after the EtherType

    @property
    def vid(self) -> Optional[int]:
        """Return the VLAN Identifier, None for an untagged frame."""
        return None if self.tci is None else self.tci & 0x0FFF

    @property
    def pcp(self) -> Optional[int]:
        """Return the Priority Code Point, None for an untagged frame."""
        return None if self.tci is None else self.tci >> 13


def csum(data: bytes) -> int:
    """Return the Internet checksum of ``data``.

    :param data: bytes (padded to an even length)
    :return: 16-bit checksum
    """
    if len(data) % 2:
        data += b"\0"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF


def ip6(addr: str) -> bytes:
    """Convert an IPv6 address.

    :param addr: address text
    :return: 16 bytes
    """
    return socket.inet_pton(socket.AF_INET6, addr)


def ip6_text(addr: bytes) -> str:
    """Convert an IPv6 address.

    :param addr: 16 bytes
    :return: address text
    """
    return socket.inet_ntop(socket.AF_INET6, addr)


def eth(
    dst: bytes,
    src: bytes,
    etype: int,
    payload: bytes,
    tci: Optional[int] = None,
) -> bytes:
    """Build an Ethernet frame, with an 802.1Q tag when ``tci`` is given.

    :param dst: destination MAC
    :param src: source MAC
    :param etype: EtherType of the payload
    :param payload: frame payload
    :param tci: Tag Control Information (PCP, DEI, VID), None for untagged
    :return: frame
    """
    tag = b"" if tci is None else struct.pack("!HH", ETH_P_8021Q, tci)
    return dst + src + tag + struct.pack("!H", etype) + payload


def icmpv6(src: str, dst: str, body: bytes) -> bytes:
    """Fill in the ICMPv6 checksum (RFC 8200 8.1 pseudo-header).

    :param src: IPv6 source
    :param dst: IPv6 destination
    :param body: ICMPv6 message with a zero checksum field
    :return: the message with its checksum
    """
    pseudo = (
        ip6(src) + ip6(dst) + struct.pack("!IxxxB", len(body), IPPROTO_ICMPV6)
    )
    return body[:2] + struct.pack("!H", csum(pseudo + body)) + body[4:]


def ipv6(src: str, dst: str, nxt: int, payload: bytes, hops: int) -> bytes:
    """Build an IPv6 packet.

    :param src: source address
    :param dst: destination address
    :param nxt: Next Header
    :param payload: everything after the IPv6 header
    :param hops: Hop Limit
    :return: packet
    """
    return (
        struct.pack("!IHBB", 0x60000000, len(payload), nxt, hops)
        + ip6(src)
        + ip6(dst)
        + payload
    )


def mcast_mac6(addr: str) -> bytes:
    """Return the Ethernet address of an IPv6 multicast address.

    :param addr: IPv6 multicast address
    :return: ``33:33`` followed by the last four address octets
    """
    return b"\x33\x33" + ip6(addr)[12:]


class TapCapture:
    """Record the frames a node sends, and inject frames to it."""

    def __init__(
        self,
        node: int = 0,
        responder: Optional[Callable[[Frame], List[bytes]]] = None,
    ) -> None:
        """Open the socket on the node's TAP and start the receive thread.

        :param node: product index
        :param responder: called for each frame of the node (in the
         receive thread); the frames it returns are sent to the node
        """
        self.frames: List[Frame] = []
        self._responder = responder
        self._stop = threading.Event()
        self._sock = socket.socket(
            socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL)
        )
        self._sock.setsockopt(SOL_PACKET, PACKET_AUXDATA, 1)
        self._sock.bind((TAPS[node], 0))
        self._sock.settimeout(0.1)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def __enter__(self) -> "TapCapture":
        """Return the running capture.

        :return: self
        """
        return self

    def __exit__(self, *args: object) -> None:
        """Stop the capture.

        :param args: exception information (unused)
        """
        self.close()

    @staticmethod
    def _parse(data: bytes, ancdata: List[tuple]) -> Frame:
        """Parse a received frame.

        The kernel moves an 802.1Q tag out of the frame into the
        auxiliary data; a tag left in the frame is parsed as well.

        :param data: frame as received
        :param ancdata: ancillary data of ``recvmsg()``
        :return: parsed frame
        """
        tci = None
        for level, kind, cdata in ancdata:
            if level == SOL_PACKET and kind == PACKET_AUXDATA:
                aux = _AUXDATA.unpack(cdata[: _AUXDATA.size])
                if aux[0] & TP_STATUS_VLAN_VALID:
                    tci = aux[5]
        (etype,) = struct.unpack("!H", data[12:14])
        payload = data[14:]
        if tci is None and etype == ETH_P_8021Q and len(payload) >= 4:
            tci, etype = struct.unpack("!HH", payload[:4])
            payload = payload[4:]
        return Frame(
            time.monotonic(), data[:6], data[6:12], tci, etype, payload
        )

    def _loop(self) -> None:
        """Receive frames until stopped."""
        while not self._stop.is_set():
            try:
                data, ancdata, _, addr = self._sock.recvmsg(4096, 256)
            except socket.timeout:
                continue
            except OSError:
                break
            if addr[2] == socket.PACKET_OUTGOING or len(data) < 14:
                continue
            frame = self._parse(data, ancdata)
            self.frames.append(frame)
            if self._responder is not None:
                for reply in self._responder(frame):
                    self.send(reply)

    def send(self, frame: bytes) -> None:
        """Send a frame to the node.

        :param frame: Ethernet frame
        """
        self._sock.send(frame)

    def mark(self) -> int:
        """Return the number of frames captured so far.

        :return: index of the next frame
        """
        return len(self.frames)

    def wait(
        self,
        match: Callable[[Frame], bool],
        timeout: float,
        since: int = 0,
    ) -> Optional[Frame]:
        """Wait for a frame of the node.

        :param match: frame predicate
        :param timeout: seconds to wait
        :param since: first frame index to look at
        :return: first matching frame, None on timeout
        """
        deadline = time.monotonic() + timeout
        while True:
            for frame in list(self.frames[since:]):
                if match(frame):
                    return frame
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)

    def close(self) -> None:
        """Stop the receive thread and close the socket."""
        self._stop.set()
        self._thread.join()
        self._sock.close()
