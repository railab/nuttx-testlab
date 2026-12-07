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

"""Raw Ethernet frames on the host bridge of the multi-node IP tests."""

import re
import socket
import struct
import time
from types import TracebackType
from typing import Any, Callable, List, Optional, Type

BRIDGE = "tl-br0"
HOST_MAC = "52:54:00:2a:00:01"  # TL_BRIDGE_MAC in testenv/ip-pair.sh
ETH_P_ALL = 0x0003
ETH_P_IP = 0x0800
ETH_P_IPV6 = 0x86DD
ETH_HDRLEN = 14
_MAC_RE = re.compile(r"HWaddr ([0-9a-fA-F:]{17})")


def mac_bytes(mac: str) -> bytes:
    """Convert a MAC address string.

    :param mac: ``aa:bb:cc:dd:ee:ff``
    :return: the six address bytes
    """
    return bytes.fromhex(mac.replace(":", ""))


def node_mac(core: Any, ifname: str = "eth0") -> bytes:
    """Read the MAC address of a node interface.

    :param core: NTFC core handler of the node
    :param ifname: interface name
    :return: the six address bytes
    """
    ret = core.sendCommandReadUntilPattern(
        f"ifconfig {ifname}", pattern=_MAC_RE.pattern, timeout=10
    )
    found = _MAC_RE.search(ret.output)
    assert found, ret.output
    return mac_bytes(found.group(1))


def inet_csum(data: bytes) -> int:
    """Return the Internet checksum (RFC 1071) of ``data``.

    :param data: bytes to sum
    :return: 16-bit one's complement of the one's complement sum
    """
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def icmpv6_csum_ok(packet: bytes) -> bool:
    """Check the checksum of an ICMPv6 message without extension headers.

    :param packet: IPv6 packet, the ICMPv6 message right after the header
    :return: True when the checksum over the pseudo-header (RFC 8200
     8.1) and the message is correct
    """
    body = packet[40:]
    pseudo = packet[8:40] + struct.pack("!IHBB", len(body), 0, 0, 58)
    return inet_csum(pseudo + body) == 0


class BridgeCapture:
    """Send and capture Ethernet frames on the host bridge."""

    def __init__(self, ethertype: int = ETH_P_ALL) -> None:
        """Open the socket; frames are queued from now on.

        :param ethertype: ethertype to capture (default: all)
        """
        self._sock = socket.socket(
            socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ethertype)
        )
        self._sock.bind((BRIDGE, ethertype))
        self._sock.settimeout(0.1)

    def __enter__(self) -> "BridgeCapture":
        """Return the open capture.

        :return: this capture
        """
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        """Close the socket.

        :param exc_type: exception type, if any
        :param exc: exception, if any
        :param tb: traceback, if any
        """
        self._sock.close()

    def send(self, frame: bytes) -> None:
        """Send a frame on the bridge.

        :param frame: Ethernet frame
        """
        self._sock.send(frame)

    def frames(
        self,
        seconds: float,
        match: Callable[[bytes], bool],
        outgoing: bool = False,
        count: Optional[int] = None,
    ) -> List[bytes]:
        """Collect the queued and arriving frames that ``match`` accepts.

        :param seconds: capture time
        :param match: frame filter
        :param outgoing: collect the frames the host sent instead of the
         frames it received
        :param count: stop early after this many frames
        :return: matching frames in order of arrival
        """
        found: List[bytes] = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if count is not None and len(found) >= count:
                break
            self._sock.settimeout(min(0.1, max(0.001, end - time.monotonic())))
            try:
                frame, addr = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            sent = addr[2] == socket.PACKET_OUTGOING
            if sent == outgoing and len(frame) >= ETH_HDRLEN and match(frame):
                found.append(frame)
        return found
