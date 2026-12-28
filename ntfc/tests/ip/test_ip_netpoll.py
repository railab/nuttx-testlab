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

"""UDP output of netpoll: SYSLOG over NETDEV and Note over NETDEV.

Both channels build their UDP/IPv4 datagrams themselves and hand them to
the driver, without the network stack.  The host records the frames of
the node on ``tl-tap0``.  The expected behaviour comes from the NuttX
documentation (``Documentation/os/drivers/special/syslog.rst``,
``Documentation/os/networking/note.rst``) and the headers from RFC 791
and RFC 768.
"""

import re
import struct
import time
from typing import Any, Iterator, List, Optional, Tuple

import pytest
from _net_common import NODE_IPS
from _net_frames import ETH_P_IP, IPPROTO_UDP, NODE_MACS, Frame, TapCapture

pytestmark = [
    pytest.mark.dep_config("CONFIG_SYSLOG_NETDEV"),
    pytest.mark.dep_config("CONFIG_DRIVERS_NOTENET"),
    pytest.mark.dep_config("CONFIG_TESTLAB_NETPOLLTL"),
]

NODE = 0
IFNAME = "eth0"
BROADCAST_MAC = b"\xff" * 6
BROADCAST_IP = "255.255.255.255"

#: ``CONFIG_SYSLOG_NETDEV_PORT``, the source and destination port.
SYSLOG_PORT = 6666
#: ``CONFIG_SYSLOG_NETDEV_WORK_DELAY`` in seconds.
SYSLOG_WORK_DELAY = 0.1
#: ``CONFIG_DRIVERS_NOTENET_PORT``.
NOTE_PORT = 50000
#: ``NOTE_START`` of ``enum note_type_e``.
NOTE_START = 1
#: ``CONFIG_NET_ETH_PKTSIZE``: the largest frame, without the FCS.
ETH_PKTSIZE = 1514
#: Margin for the QEMU emulation and the host capture.
SLACK = 0.4

ALPHABET = b"0123456789abcdefghijklmnopqrstuvwxyz"


class Udp:
    """One UDP/IPv4 datagram of the node."""

    def __init__(self, frame: Frame) -> None:
        """Parse the IPv4 and UDP headers of a frame.

        :param frame: frame with EtherType IPv4
        """
        ip = frame.payload
        self.frame = frame
        self.version = ip[0] >> 4
        self.ihl = (ip[0] & 0x0F) * 4
        (self.total,) = struct.unpack("!H", ip[2:4])
        self.proto = ip[9]
        self.src = ".".join(str(b) for b in ip[12:16])
        self.dst = ".".join(str(b) for b in ip[16:20])
        self.header = ip[: self.ihl]
        self.ip = ip[: self.total]
        udp = self.ip[self.ihl :]
        self.sport, self.dport, self.ulen, self.csum = struct.unpack(
            "!HHHH", udp[:8]
        )
        self.udp = udp
        self.data = udp[8 : self.ulen]


def _csum(data: bytes) -> int:
    """Return the Internet checksum of the data.

    :param data: bytes to sum
    :return: one's complement of the one's complement sum
    """
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def _ip_bytes(addr: str) -> bytes:
    """Return a dotted IPv4 address as 4 bytes.

    :param addr: dotted address
    :return: address in network byte order
    """
    return bytes(int(part) for part in addr.split("."))


def _datagrams(cap: TapCapture, port: int, since: int) -> List[Udp]:
    """Return the UDP datagrams of the node to a destination port.

    :param cap: running capture
    :param port: UDP destination port
    :param since: first frame index to look at
    :return: datagrams in capture order
    """
    out = []
    for frame in list(cap.frames[since:]):
        if frame.src != NODE_MACS[NODE] or frame.etype != ETH_P_IP:
            continue
        if len(frame.payload) < 28 or frame.payload[9] != IPPROTO_UDP:
            continue
        dgram = Udp(frame)
        if dgram.dport == port:
            out.append(dgram)
    return out


def _text(dgrams: List[Udp]) -> bytes:
    """Return the payloads of the datagrams, concatenated.

    :param dgrams: datagrams in capture order
    :return: concatenated UDP data
    """
    return b"".join(d.data for d in dgrams)


def _wait_data(
    cap: TapCapture, port: int, since: int, data: bytes, timeout: float
) -> Tuple[List[Udp], float]:
    """Wait until the datagrams on a port carry the data.

    :param cap: running capture
    :param port: UDP destination port
    :param since: first frame index to look at
    :param data: bytes the concatenated payloads must contain
    :param timeout: seconds to wait
    :return: datagrams so far, and the capture time of the last one
    """
    deadline = time.monotonic() + timeout
    while True:
        dgrams = _datagrams(cap, port, since)
        if data in _text(dgrams):
            return dgrams, dgrams[-1].frame.time
        if time.monotonic() >= deadline:
            return dgrams, 0.0
        time.sleep(0.02)


def _core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` for core 0
    """
    return pytest.products[NODE].core(0)


def _sh(cmd: str, timeout: int = 30) -> str:
    """Run an nsh command on the node and return its output.

    :param cmd: nsh command line
    :param timeout: seconds to wait for the next prompt
    :return: command output
    """
    ret = _core().sendCommandReadUntilPattern(
        cmd, pattern=r"nsh> ", timeout=timeout
    )
    return str(ret.output)


def _pattern(length: int, seed: int) -> bytes:
    """Return the bytes ``netpolltl write`` writes.

    :param length: number of bytes
    :param seed: pattern seed
    :return: byte i is ``ALPHABET[(i + seed) % 36]``
    """
    return bytes(ALPHABET[(i + seed) % len(ALPHABET)] for i in range(length))


def _write_log(length: int, seed: int, timeout: int = 30) -> float:
    """Write the pattern to ``/dev/log`` in one ``write()``.

    :param length: number of bytes
    :param seed: pattern seed
    :param timeout: seconds to wait for the verdict
    :return: host time when the verdict line was read
    """
    out = _sh(f"netpolltl write /dev/log {length} {seed}", timeout=timeout)
    now = time.monotonic()
    assert re.search(rf"netpolltl: PASS write n={length} ", out), out
    return now


@pytest.fixture(scope="module")
def cap() -> Iterator[TapCapture]:
    """Record the frames of the node for the whole module.

    :return: running capture
    """
    with TapCapture(NODE) as capture:
        yield capture


@pytest.fixture
def link_up() -> Iterator[None]:
    """Bring ``eth0`` up again after a test that takes it down."""
    yield
    _sh(f"ifup {IFNAME}")


def _check_headers(dgram: Udp, sport: Optional[int]) -> None:
    """Check the IPv4 and UDP headers of a datagram of the node.

    :param dgram: datagram
    :param sport: expected UDP source port, None if not specified
    """
    frame = dgram.frame
    assert frame.dst == BROADCAST_MAC, frame
    assert dgram.version == 4 and dgram.ihl >= 20, dgram.header.hex()
    assert dgram.proto == IPPROTO_UDP, dgram.header.hex()
    assert len(frame.payload) >= dgram.total, (len(frame.payload), dgram)
    assert _csum(dgram.header) == 0, dgram.header.hex()
    assert dgram.src == NODE_IPS[NODE], dgram.src
    assert dgram.dst == BROADCAST_IP, dgram.dst
    assert sport is None or dgram.sport == sport, dgram.sport
    assert dgram.ulen == dgram.total - dgram.ihl, (dgram.ulen, dgram.total)
    if dgram.csum != 0:
        pseudo = (
            _ip_bytes(dgram.src)
            + _ip_bytes(dgram.dst)
            + struct.pack("!BBH", 0, IPPROTO_UDP, dgram.ulen)
        )
        assert _csum(pseudo + dgram.udp[: dgram.ulen]) == 0, dgram.udp


def test_netpoll_syslog_datagram(cap: TapCapture) -> None:
    """A write to the SYSLOG device arrives as a UDP datagram.

    syslog.rst: "With ``CONFIG_SYSLOG_NETDEV``, SYSLOG output is sent to a
    remote host as UDP datagrams through netpoll";
    ``CONFIG_SYSLOG_NETDEV_IPADDR`` and ``CONFIG_SYSLOG_NETDEV_MAC`` are
    "the destination IP and MAC addresses, broadcast by default";
    ``CONFIG_SYSLOG_NETDEV_PORT`` is "the source and destination UDP port,
    6666 by default".

    RFC 791: the Header Checksum "is the 16 bit one's complement of the
    one's complement sum of all 16 bit words in the header"; Total Length
    "is the length of the datagram, measured in octets, including internet
    header and data".  RFC 768: Length "is the length in octets of this
    user datagram including this header and the data"; "An all zero
    transmitted checksum value means that the transmitter generated no
    checksum".

    :param cap: running capture
    """
    since = cap.mark()
    _write_log(64, 1)
    dgrams, _ = _wait_data(cap, SYSLOG_PORT, since, _pattern(64, 1), 5)
    assert _pattern(64, 1) in _text(dgrams), _text(dgrams)
    for dgram in dgrams:
        _check_headers(dgram, SYSLOG_PORT)


def test_netpoll_syslog_work_delay(cap: TapCapture) -> None:
    """Buffered SYSLOG output is sent within the work delay.

    syslog.rst: ``CONFIG_SYSLOG_NETDEV_WORK_DELAY`` is "the longest time in
    milliseconds that the output waits in the high priority work queue
    before it is sent, 100 by default".  The output must leave without
    any further write to the channel.

    :param cap: running capture
    """
    for seed in range(5):
        since = cap.mark()
        done = _write_log(16, 10 + seed)
        _, sent = _wait_data(
            cap, SYSLOG_PORT, since, _pattern(16, 10 + seed), 5
        )
        assert sent, f"write {seed} not sent"
        assert sent - done < SYSLOG_WORK_DELAY + SLACK, (seed, sent - done)


def test_netpoll_syslog_long_write(cap: TapCapture) -> None:
    """A write longer than one packet is sent whole, in order.

    syslog.rst: "Up to 2 full packets wait for the work; output that comes
    when they are full is dropped."  The write fits in these and the packet
    being filled.  The datagrams must not exceed the largest frame of the
    device (``CONFIG_NET_ETH_PKTSIZE``).

    :param cap: running capture
    """
    length = 4000
    since = cap.mark()
    _write_log(length, 3)
    dgrams, _ = _wait_data(cap, SYSLOG_PORT, since, _pattern(length, 3), 10)
    assert _pattern(length, 3) in _text(dgrams), len(_text(dgrams))
    assert len(dgrams) >= length // (ETH_PKTSIZE - 14 - 28), len(dgrams)
    for dgram in dgrams:
        assert 14 + dgram.total <= ETH_PKTSIZE, dgram.total
        _check_headers(dgram, SYSLOG_PORT)


@pytest.mark.usefixtures("link_up")
def test_netpoll_syslog_ifdown(cap: TapCapture) -> None:
    """SYSLOG output resumes after the interface goes down and up.

    syslog.rst: "The channel is bound to the device when the interface is
    brought up".  A write while the interface is down must still return;
    the output written after ``ifup`` must be sent.

    :param cap: running capture
    """
    _sh(f"ifdown {IFNAME}")
    _write_log(2000, 5)
    _sh(f"ifup {IFNAME}")
    since = cap.mark()
    _write_log(64, 6)
    dgrams, _ = _wait_data(cap, SYSLOG_PORT, since, _pattern(64, 6), 5)
    assert _pattern(64, 6) in _text(dgrams), _text(dgrams)


def test_netpoll_note_records(cap: TapCapture) -> None:
    """Note over NETDEV sends whole note records.

    note.rst: "Notes are sent as raw note records to
    ``CONFIG_DRIVERS_NOTENET_IPADDR`` / ``CONFIG_DRIVERS_NOTENET_MAC`` on
    UDP port ``CONFIG_DRIVERS_NOTENET_PORT`` (broadcast by default)."
    Each record starts with ``struct note_common_s``: ``nc_length``, the
    "Length of the note", then ``nc_type``.  The records of a datagram
    must fill it exactly, and starting ``netpolltl`` must give a
    ``NOTE_START`` record with its name.

    :param cap: running capture
    """
    since = cap.mark()
    out = _sh("netpolltl")
    assert "Usage:" in out, out
    deadline = time.monotonic() + 5
    while True:
        dgrams = _datagrams(cap, NOTE_PORT, since)
        records = []
        for dgram in dgrams:
            _check_headers(dgram, None)
            off = 0
            while off < len(dgram.data):
                length = dgram.data[off]
                assert length >= 4, (off, dgram.data.hex())
                records.append(dgram.data[off : off + length])
                off += length
            assert off == len(dgram.data), (off, dgram.data.hex())
        started = [r for r in records if r[1] == NOTE_START]
        if any(b"netpolltl" in r for r in started):
            return
        assert time.monotonic() < deadline, (len(dgrams), started)
        time.sleep(0.1)
