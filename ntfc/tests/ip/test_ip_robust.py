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
"""Malformed input: the node returns the POSIX errno or keeps running.

The host builds the packets byte by byte and sends them on the bridge
with an ``AF_PACKET`` socket, so they never pass the host's own stack.
After every batch the node must still answer echo requests from the
host and still reach the host itself; where the standard requires an
answer to a well-formed message, that answer is checked too.

- RFC 8200, 4: "extension headers ... must be processed strictly in the
  order they appear"; 4.3: the Hop-by-Hop Options header "must be
  examined and processed by every node along a packet's delivery path".
  A header longer than the packet cannot be processed, the packet is
  discarded.
- RFC 4443, 4.2: "Every node MUST implement an ICMPv6 Echo responder
  function that receives Echo Requests and originates corresponding Echo
  Replies."
- RFC 3810, 5.2: Multicast Listener Report format, Number of Multicast
  Address Records and, per record, Aux Data Len and Number of Sources,
  which define where each record ends.
- RFC 2131, 4.3.1: a server receiving a DHCPDISCOVER "may respond with
  a DHCPOFFER message"; RFC 2132, 2: "All other options have a one-octet
  length field followed by the data"; the end option marks the end of
  the options field.
- POSIX sendmsg(): "[EINVAL] The sum of the iov_len values overflows an
  ssize_t."
  https://pubs.opengroup.org/onlinepubs/9799919799/functions/sendmsg.html
- RFC 9293, 3.10.7.4, Table 6: a segment of length 0 with a receive
  window > 0 is acceptable if "RCV.NXT =< SEG.SEQ < RCV.NXT+RCV.WND";
  "If an incoming segment is not acceptable, an acknowledgment should
  be sent in reply".
- RFC 4987, 3.4: "Once the entire backlog is exhausted, some
  implementations allow incoming SYNs to overwrite the oldest half-open
  TCB entry."  RFC 9293, 3.10.8: "For any state if the user timeout
  expires, flush all queues, ... delete the TCB, enter the CLOSED
  state, and return."
- RFC 1122, 4.2.2.13: "if new data is received after CLOSE is called,
  its TCP SHOULD send a RST to show that data was lost."
- RFC 9293, 3.10.7.4, TIME-WAIT: "The only thing that can arrive in
  this state is a retransmission of the remote FIN.  Acknowledge it,
  and restart the 2 MSL timeout."  LAST-ACK: "The only thing that can
  arrive in this state is an acknowledgment of our FIN.  If our FIN is
  now acknowledged, delete the TCB, enter the CLOSED state, and
  return."  3.5.2: "If the connection does not exist (CLOSED), then a
  reset is sent in response to any incoming segment except another
  reset."
"""

import re
import socket
import struct
import subprocess
import time
from typing import Any, Callable, List, NamedTuple, Optional, Tuple

import pytest
from _host_services import TcpEchoServer
from _net_common import (
    HOST_IP,
    HOST_IP6,
    NODE_IP6S,
    NODE_IPS,
    VERDICT_RE,
    host_tcp_echo_check,
    pattern,
    track_server,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_IPv6", "CONFIG_NET_UDP"),
    pytest.mark.cmd_check("nettl_main"),
]

BRIDGE = "tl-br0"
HOST_MAC = "52:54:00:2a:00:01"  # TL_BRIDGE_MAC in testenv/ip-pair.sh
NODE = 0
ETH_P_IPV6 = 0x86DD
NH_HOPOPTS = 0
NH_ICMPV6 = 58
NH_DSTOPTS = 60
ICMPV6_ECHO_REQUEST = 128
ICMPV6_ECHO_REPLY = 129
ICMPV6_MLDV2_REPORT = 143
MLD_ALL_V2_ROUTERS = "ff02::16"
ECHO_ID = 0x5242
MALFORMED_COUNT = 50
EINVAL = 22
_MAC_RE = re.compile(r"HWaddr ([0-9a-fA-F:]{17})")


def _core(node: int = NODE) -> Any:
    """Return the NTFC core handler of a node.

    :param node: product index
    :return: ``ProductCore`` for core 0
    """
    return pytest.products[node].core(0)


def _node_mac(node: int = NODE) -> bytes:
    """Return the MAC address of a node's eth0.

    :param node: product index
    :return: 6 bytes
    """
    ret = _core(node).sendCommandReadUntilPattern(
        "ifconfig eth0", pattern=r"HWaddr [0-9a-fA-F:]{17}", timeout=10
    )
    found = _MAC_RE.search(str(ret.output))
    assert found, f"no HWaddr: {ret.output}"
    return bytes.fromhex(found.group(1).replace(":", ""))


def _csum(data: bytes) -> int:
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


def _icmpv6(src: str, dst: str, body: bytes) -> bytes:
    """Fill in the ICMPv6 checksum (RFC 8200 8.1 pseudo-header).

    :param src: IPv6 source
    :param dst: IPv6 destination
    :param body: ICMPv6 message with a zero checksum field
    :return: the message with its checksum
    """
    pseudo = (
        socket.inet_pton(socket.AF_INET6, src)
        + socket.inet_pton(socket.AF_INET6, dst)
        + struct.pack("!IxxxB", len(body), NH_ICMPV6)
    )
    return body[:2] + struct.pack("!H", _csum(pseudo + body)) + body[4:]


def _frame6(
    dst_mac: bytes,
    src: str,
    dst: str,
    nxt: int,
    payload: bytes,
    payload_len: Optional[int] = None,
    hops: int = 64,
) -> bytes:
    """Build an Ethernet frame carrying an IPv6 packet.

    :param dst_mac: destination MAC
    :param src: IPv6 source
    :param dst: IPv6 destination
    :param nxt: Next Header of the IPv6 header
    :param payload: everything after the IPv6 header
    :param payload_len: Payload Length field (default the real length)
    :param hops: Hop Limit
    :return: frame
    """
    length = len(payload) if payload_len is None else payload_len
    ip6 = (
        struct.pack("!IHBB", 0x60000000, length, nxt, hops)
        + socket.inet_pton(socket.AF_INET6, src)
        + socket.inet_pton(socket.AF_INET6, dst)
    )
    eth = dst_mac + bytes.fromhex(HOST_MAC.replace(":", ""))
    return eth + struct.pack("!H", ETH_P_IPV6) + ip6 + payload


def _echo_request(seq: int) -> bytes:
    """Build an ICMPv6 Echo Request with a zero checksum.

    :param seq: sequence number
    :return: message
    """
    return struct.pack("!BBHHH", ICMPV6_ECHO_REQUEST, 0, 0, ECHO_ID, seq)


def _hbh(nxt: int, ext_len: int, data_len: int = 6) -> bytes:
    """Build a Hop-by-Hop (or Destination) Options header.

    :param nxt: Next Header after this header
    :param ext_len: Hdr Ext Len field (units of 8 octets, not counting
     the first 8)
    :param data_len: bytes of PadN option data actually present
    :return: header bytes
    """
    padn = bytes([1, data_len - 2]) + bytes(data_len - 2)
    return bytes([nxt, ext_len]) + padn


class EchoCapture:
    """Count the Echo Replies the node sends to the host."""

    def __init__(self) -> None:
        """Open the capture socket."""
        self._sock = socket.socket(
            socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003)
        )
        self._sock.bind((BRIDGE, 0))
        self._sock.settimeout(0.2)

    def close(self) -> None:
        """Close the capture socket."""
        self._sock.close()

    def send(self, frame: bytes) -> None:
        """Send a frame on the bridge.

        :param frame: Ethernet frame
        """
        self._sock.send(frame)

    def replies(self, seconds: float) -> List[int]:
        """Collect Echo Reply sequence numbers for ``seconds``.

        :param seconds: capture time
        :return: sequence numbers of replies to :data:`ECHO_ID`
        """
        seqs = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                frame, addr = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            if addr[2] == socket.PACKET_OUTGOING or len(frame) < 62:
                continue
            (etype,) = struct.unpack("!H", frame[12:14])
            if etype != ETH_P_IPV6:
                continue
            hdr = _upper_layer(frame[14:])
            if hdr is None:
                continue
            msgtype, _code, _sum, ident, seq = struct.unpack("!BBHHH", hdr)
            if msgtype == ICMPV6_ECHO_REPLY and ident == ECHO_ID:
                seqs.append(seq)
        return seqs


def _upper_layer(packet: bytes) -> Optional[bytes]:
    """Return the first 8 bytes of the ICMPv6 header of an IPv6 packet.

    Hop-by-Hop and Destination Options headers in front of it are
    skipped (RFC 8200 4.3, 4.6: Hdr Ext Len in 8-octet units not
    counting the first 8).

    :param packet: IPv6 packet
    :return: ICMPv6 header, or None for other upper layers
    """
    nxt = packet[6]
    offset = 40
    while nxt in (NH_HOPOPTS, NH_DSTOPTS):
        if len(packet) < offset + 2:
            return None
        nxt = packet[offset]
        offset += (packet[offset + 1] + 1) * 8
    if nxt != NH_ICMPV6 or len(packet) < offset + 8:
        return None
    return packet[offset : offset + 8]


def _host_ping6(addr: str) -> bool:
    """Ping an address from the host.

    :param addr: IPv6 address on the bridge
    :return: True when 3 of 3 echo requests were answered
    """
    ret = subprocess.run(
        ["ping", "-6", "-n", "-q", "-c", "3", "-W", "2", "-I", BRIDGE, addr],
        capture_output=True,
        text=True,
        check=False,
    )
    return " 0% packet loss" in ret.stdout


def _node_ping6(node: int, addr: str) -> bool:
    """Ping ``addr`` from a node.

    :param node: product index
    :param addr: IPv6 destination
    :return: True when 3 of 3 echo requests were answered
    """
    core = _core(node)
    return (
        core.sendCommand(f"ping6 -c 3 {addr}", " 0% packet loss", timeout=30)
        == 0
    )


def _assert_alive(node: int = NODE) -> None:
    """Check that the node still answers and still reaches the host.

    :param node: product index
    """
    assert _host_ping6(NODE_IP6S[node]), "node stopped answering ping6"
    assert _node_ping6(node, HOST_IP6), "node cannot reach the host"


def _ext_cases() -> List[Tuple[str, bytes, Optional[int]]]:
    """Return the malformed extension header cases.

    :return: (name, payload after the IPv6 header, Payload Length)
    """
    echo = _icmpv6(HOST_IP6, NODE_IP6S[NODE], _echo_request(1))
    return [
        # Hop-by-Hop header claims 20 x 8 + 8 octets, packet has 8
        ("hbh-oversized", _hbh(NH_ICMPV6, 20) + echo, None),
        # Payload Length ends inside the 8-octet Hop-by-Hop header
        ("hbh-truncated", _hbh(NH_ICMPV6, 0) + echo, 4),
        # Destination Options header longer than the packet
        ("dstopts-oversized", _hbh(NH_ICMPV6, 255) + echo, None),
        # Hop-by-Hop header with no option bytes at all
        ("hbh-empty", bytes([NH_ICMPV6, 0]), None),
        # Two chained headers, the second beyond the packet
        ("chain-oversized", _hbh(NH_DSTOPTS, 0) + _hbh(NH_ICMPV6, 40), None),
    ]


@pytest.mark.cmd_check("ping6_main")
def test_ipv6_exthdr_bounds() -> None:
    """Extension headers beyond the packet are dropped, the node lives.

    RFC 8200 4 and 4.3 (header processing order, Hop-by-Hop on every
    node); RFC 4443 4.2 (echo responder).  Each malformed case is sent
    50 times to node0: no Echo Reply may come back for them, a
    well-formed request behind a Hop-by-Hop PadN option must be answered
    and the node must still ping and be pinged afterwards.
    """
    mac = _node_mac()
    # The node resolves the host first: the frames below are sent raw,
    # without Neighbor Discovery from the host.
    assert _node_ping6(NODE, HOST_IP6), "node cannot reach the host"
    assert _host_ping6(NODE_IP6S[NODE]), "node does not answer ping6"
    cap = EchoCapture()
    try:
        for name, payload, plen in _ext_cases():
            nxt = NH_DSTOPTS if name.startswith("dstopts") else NH_HOPOPTS
            frame = _frame6(mac, HOST_IP6, NODE_IP6S[NODE], nxt, payload, plen)
            for _ in range(MALFORMED_COUNT):
                cap.send(frame)
            replies = cap.replies(1.0)
            assert not replies, f"{name}: node answered {len(replies)}"
        good = _hbh(NH_ICMPV6, 0) + _icmpv6(
            HOST_IP6, NODE_IP6S[NODE], _echo_request(7)
        )
        frame = _frame6(mac, HOST_IP6, NODE_IP6S[NODE], NH_HOPOPTS, good)
        cap.send(frame)
        cap.send(frame)
        assert 7 in cap.replies(2.0), "no Echo Reply behind a PadN option"
    finally:
        cap.close()
    _assert_alive()


def _mld_report(records: bytes, nrecords: int) -> bytes:
    """Build an MLDv2 Report (RFC 3810 5.2) with the Router Alert option.

    :param records: Multicast Address Record bytes
    :param nrecords: Number of Multicast Address Records field
    :return: payload after the IPv6 header (Hop-by-Hop + ICMPv6)
    """
    body = struct.pack("!BBHHH", ICMPV6_MLDV2_REPORT, 0, 0, 0, nrecords)
    body += records
    src = "fe80::5054:ff:fe2a:1"
    icmp = _icmpv6(src, MLD_ALL_V2_ROUTERS, body)
    # Router Alert (RFC 2711): type 5, length 2, value 0 (MLD), + PadN
    hbh = bytes([NH_ICMPV6, 0, 5, 2, 0, 0, 1, 0])
    return hbh + icmp


def _mld_record(
    nsources: int, auxlen: int, sources: int, rectype: int = 1
) -> bytes:
    """Build one Multicast Address Record.

    :param nsources: Number of Sources field
    :param auxlen: Aux Data Len field (32-bit words)
    :param sources: source addresses actually appended
    :param rectype: Record Type (1 = MODE_IS_INCLUDE)
    :return: record bytes
    """
    group = socket.inet_pton(socket.AF_INET6, "ff12::42")
    return (
        struct.pack("!BBH", rectype, auxlen, nsources)
        + group
        + socket.inet_pton(socket.AF_INET6, HOST_IP6) * sources
    )


@pytest.mark.dep_config("CONFIG_NET_MLD")
@pytest.mark.cmd_check("ping6_main")
def test_mld_report_bounds() -> None:
    """MLDv2 Reports whose records run past the packet leave node0 alive.

    RFC 3810 5.2: the record count, Aux Data Len and Number of Sources
    fields define the records; records that extend beyond the message
    cannot be valid.  Each case is sent 50 times to ff02::16 (all MLDv2
    routers, which every MLDv2 node listens to); node0 must still ping
    and be pinged afterwards.
    """
    cases = [
        ("count-beyond", _mld_report(_mld_record(0, 0, 0), 4)),
        ("sources-beyond", _mld_report(_mld_record(65535, 0, 0), 1)),
        ("auxdata-beyond", _mld_report(_mld_record(0, 255, 0), 1)),
        ("record-truncated", _mld_report(_mld_record(0, 0, 0)[:6], 1)),
        ("short-report", _mld_report(b"", 1)[:12]),
    ]
    mac = bytes.fromhex("333300000016")  # RFC 2464 7: ff02::16
    cap = EchoCapture()
    try:
        for _name, payload in cases:
            frame = _frame6(
                mac,
                "fe80::5054:ff:fe2a:1",
                MLD_ALL_V2_ROUTERS,
                NH_HOPOPTS,
                payload,
                hops=1,
            )
            for _ in range(MALFORMED_COUNT):
                cap.send(frame)
            time.sleep(0.2)
    finally:
        cap.close()
    _assert_alive()


DHCP_MAGIC = b"\x63\x82\x53\x63"
DHCP_CLIENT_MAC = bytes.fromhex("02000000bad1")


def _dhcp_discover(options: bytes, xid: int) -> bytes:
    """Build a BOOTREQUEST with the broadcast flag and given options.

    :param options: bytes after the magic cookie
    :param xid: transaction id
    :return: DHCP message
    """
    return (
        bytes([1, 1, 6, 0])
        + struct.pack("!IHH", xid, 0, 0x8000)
        + bytes(16)
        + DHCP_CLIENT_MAC
        + bytes(10)
        + bytes(192)
        + DHCP_MAGIC
        + options
    )


def _dhcp_option(code: int, data: bytes) -> bytes:
    """Encode one DHCP option (RFC 2132 2).

    :param code: option code
    :param data: option data
    :return: option bytes
    """
    return bytes([code, len(data)]) + data


def _dhcp_cases() -> List[Tuple[str, bytes]]:
    """Return DISCOVER option fields with lengths beyond the field.

    :return: (name, options after the magic cookie)
    """
    discover = _dhcp_option(53, b"\x01")
    return [
        # message type option claims 200 bytes, 3 follow
        ("type-overrun", bytes([53, 200, 1]) + b"\xff"),
        # client id option runs past the end of the message
        ("clientid-overrun", discover + bytes([61, 255]) + bytes(8)),
        # length byte missing: option code is the last byte
        ("no-length", discover + bytes([55])),
        # no end option and the field filled to the last byte
        ("no-end", discover + bytes([12, 255]) + b"x" * 255),
        # overload option pointing at sname/file that hold no options
        ("overload", discover + _dhcp_option(52, b"\x03") + b"\xff"),
        # pad bytes only, no message type
        ("pad-only", bytes(300)),
    ]


def _dhcp_offer(sock: socket.socket, xid: int, timeout: float) -> bool:
    """Wait for a DHCPOFFER to ``xid``.

    :param sock: UDP socket bound to port 68 on the bridge
    :param xid: transaction id
    :param timeout: seconds
    :return: True when an OFFER with a non-zero yiaddr arrived
    """
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            data, _peer = sock.recvfrom(2048)
        except socket.timeout:
            continue
        if len(data) < 240 or data[0] != 2 or data[236:240] != DHCP_MAGIC:
            continue
        if struct.unpack("!I", data[4:8])[0] != xid:
            continue
        opts = data[240:]
        if 53 in opts and opts[opts.index(53) + 2] == 2:
            return data[16:20] != bytes(4)
    return False


@pytest.mark.dep_config("CONFIG_NETUTILS_DHCPD", "CONFIG_NET_BROADCAST")
@pytest.mark.cmd_check("dhcpd_start_main")
@pytest.mark.cmd_check("dhcpd_stop_main")
@pytest.mark.cmd_check("ping_main")
def test_dhcpd_option_bounds() -> None:
    """node0's DHCP server ignores option fields that overrun the message.

    RFC 2132 2: options carry a one-octet length followed by the data;
    RFC 2131 4.3.1: a server answers a DHCPDISCOVER with a DHCPOFFER.
    Each malformed DISCOVER is sent 20 times; none may be answered with
    an OFFER, a well-formed DISCOVER from the same client must then get
    an OFFER, and node0 must still answer ping.
    """
    core = _core()
    assert core.sendCommand("dhcpd_start eth0", timeout=10) == 0
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(
            socket.SOL_SOCKET, socket.SO_BINDTODEVICE, BRIDGE.encode()
        )
        sock.bind(("", 68))
        sock.settimeout(0.2)
        xid = 0x1000
        for name, options in _dhcp_cases():
            xid += 1
            for _ in range(20):
                sock.sendto(
                    _dhcp_discover(options, xid), ("255.255.255.255", 67)
                )
            assert not _dhcp_offer(sock, xid, 1.0), f"{name}: OFFER sent"
        xid += 1
        good = _dhcp_option(53, b"\x01") + b"\xff"
        sock.sendto(_dhcp_discover(good, xid), ("255.255.255.255", 67))
        assert _dhcp_offer(sock, xid, 5.0), "no OFFER for a valid DISCOVER"
    finally:
        sock.close()
        core.sendCommand("dhcpd_stop", timeout=10)
    assert (
        core.sendCommand(f"ping -c 3 {HOST_IP}", " 0% packet loss", timeout=30)
        == 0
    )


def test_sendmsg_iov_overflow() -> None:
    """sendmsg() with iov_len values that overflow ssize_t fails EINVAL.

    POSIX sendmsg(): "[EINVAL] The sum of the iov_len values overflows an
    ssize_t."  node0 ``nettl -c <host> -u -I``: sendmsg() of a 2-element
    iov (SSIZE_MAX + 16 bytes) on a UDP socket returns -1 with errno
    EINVAL.
    """
    ret = _core().sendCommandReadUntilPattern(
        f"nettl -c {HOST_IP} -u -I -p 5300",
        pattern=r"nettl: (PASS|FAIL) tx=[^\r\n]*[\r\n]",
        timeout=20,
    )
    found = re.search(r"nettl: (PASS|FAIL) [^\r\n]*", str(ret.output))
    assert found, ret.output
    verdict = found.group(0)
    assert verdict.startswith("nettl: PASS"), verdict
    assert f"iov={EINVAL}" in verdict, verdict


ETH_P_IP = 0x0800
ETH_P_ARP = 0x0806
SOL_PACKET = 263
PACKET_ADD_MEMBERSHIP = 1
PACKET_MR_PROMISC = 1
TCP_FIN = 0x01
TCP_SYN = 0x02
TCP_RST = 0x04
TCP_PSH = 0x08
TCP_ACK = 0x10
TCP_PEER_IP = "10.42.0.77"  # no host or node address
TCP_PEER_MAC = bytes.fromhex("02005e00004d")
TCP_PEER_ISS = 1000
TCP_PORT = 5330


class Segment(NamedTuple):
    """A TCP segment from the node to the scripted peer."""

    flags: int
    seq: int
    ack: int
    win: int
    length: int
    dst: str
    port: int


class TcpPeer:
    """A TCP peer on the bridge with an address the host does not own.

    The host stack never sees its segments, so it sends no RST; the peer
    answers the node's ARP requests itself.
    """

    def __init__(
        self,
        node_mac: bytes,
        port: int = TCP_PORT,
        sport: int = TCP_PORT + 1,
        ips: Tuple[str, ...] = (TCP_PEER_IP,),
        ports: Tuple[int, ...] = (),
    ) -> None:
        """Open a promiscuous capture socket on the bridge.

        :param node_mac: MAC address of node0
        :param port: node0 port of the connection
        :param sport: peer port of the connection
        :param ips: peer addresses: ARP is answered and segments are
         captured for each of them, the first is the source of
         :meth:`send`
        :param ports: node0 ports whose segments are captured, ``port``
         when empty
        """
        self._node_mac = node_mac
        self.port = port
        self.sport = sport
        self._ips = ips
        self._ports = ports or (port,)
        self._sock = socket.socket(
            socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003)
        )
        self._sock.bind((BRIDGE, 0))
        mreq = struct.pack(
            "iHH8s", socket.if_nametoindex(BRIDGE), PACKET_MR_PROMISC, 0, b""
        )
        self._sock.setsockopt(SOL_PACKET, PACKET_ADD_MEMBERSHIP, mreq)
        self._sock.settimeout(0.1)

    def close(self) -> None:
        """Close the capture socket."""
        self._sock.close()

    def send(
        self,
        seq: int,
        ack: int,
        flags: int,
        payload: bytes = b"",
        spoof: Optional[Tuple[str, int, int]] = None,
    ) -> None:
        """Send a TCP segment to node0.

        :param seq: SEG.SEQ
        :param ack: SEG.ACK
        :param flags: TCP flags
        :param payload: segment data
        :param spoof: source address, source port and node0 port instead
         of those of the connection
        """
        addr, sport, dport = spoof or (self._ips[0], self.sport, self.port)
        src = socket.inet_aton(addr)
        dst = socket.inet_aton(NODE_IPS[NODE])
        tcp = (
            struct.pack(
                "!HHIIBBHHH",
                sport,
                dport,
                seq & 0xFFFFFFFF,
                ack & 0xFFFFFFFF,
                5 << 4,
                flags,
                65535,
                0,
                0,
            )
            + payload
        )
        pseudo = src + dst + struct.pack("!xBH", socket.IPPROTO_TCP, len(tcp))
        tcp = tcp[:16] + struct.pack("!H", _csum(pseudo + tcp)) + tcp[18:]
        ip4 = struct.pack(
            "!BBHHHBBH4s4s",
            0x45,
            0,
            20 + len(tcp),
            0,
            0,
            64,
            socket.IPPROTO_TCP,
            0,
            src,
            dst,
        )
        ip4 = ip4[:10] + struct.pack("!H", _csum(ip4)) + ip4[12:]
        eth = self._node_mac + TCP_PEER_MAC + struct.pack("!H", ETH_P_IP)
        self._sock.send(eth + ip4 + tcp)

    def _arp_reply(self, frame: bytes) -> None:
        """Answer an ARP request for the peer address.

        :param frame: received Ethernet frame
        """
        op, sha, spa, tpa = struct.unpack("!6xH6s4s6x4s", frame[14:42])
        if op != 1 or socket.inet_ntoa(tpa) not in self._ips:
            return
        arp = struct.pack(
            "!HHBBH6s4s6s4s", 1, ETH_P_IP, 6, 4, 2, TCP_PEER_MAC, tpa, sha, spa
        )
        self._sock.send(
            sha + TCP_PEER_MAC + struct.pack("!H", ETH_P_ARP) + arp
        )

    def _segment(self, frame: bytes) -> Optional[Segment]:
        """Return the TCP segment of a frame from node0 to the peer.

        :param frame: received Ethernet frame
        :return: segment, or None for other frames
        """
        dst = socket.inet_ntoa(frame[30:34])
        if (
            len(frame) < 54
            or frame[23] != socket.IPPROTO_TCP
            or dst not in self._ips
        ):
            return None
        ihl = (frame[14] & 15) * 4
        (total,) = struct.unpack("!H", frame[16:18])
        tcp = 14 + ihl
        sport, seq, ack, off, flags, win = struct.unpack(
            "!H2xIIBBH", frame[tcp : tcp + 16]
        )
        if sport not in self._ports:
            return None
        length = total - ihl - (off >> 4) * 4
        return Segment(flags, seq, ack, win, length, dst, sport)

    def receive(
        self, seconds: float, until: Optional[Callable[[Segment], bool]] = None
    ) -> List[Segment]:
        """Collect the segments of node0 for ``seconds``.

        :param seconds: capture time
        :param until: stop at the first segment for which it is true
        :return: segments
        """
        segs: List[Segment] = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                frame, addr = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            if addr[2] == socket.PACKET_OUTGOING or len(frame) < 42:
                continue
            (etype,) = struct.unpack("!H", frame[12:14])
            if etype == ETH_P_ARP:
                self._arp_reply(frame)
                continue
            seg = self._segment(frame) if etype == ETH_P_IP else None
            if seg is not None:
                segs.append(seg)
                if until is not None and until(seg):
                    break
        return segs


def _tcp_connect(
    peer: TcpPeer, options: str, after: Optional[List[Segment]] = None
) -> Tuple[int, int, int]:
    """Start ``nettl -s`` on node0 and open a connection from the peer.

    :param peer: scripted peer
    :param options: further ``nettl -s`` options
    :param after: gets the segments node0 sent in the second after the
     handshake
    :return: RCV.NXT and SND.NXT of node0 after the handshake, and the
     window of its SYN-ACK
    """
    ret = _core().sendCommand(
        f"nettl -s -p {peer.port} {options} &", "listening", timeout=10
    )
    assert ret == 0
    peer.send(TCP_PEER_ISS, 0, TCP_SYN)
    segs = peer.receive(5, lambda s: (s.flags & TCP_SYN) != 0)
    synack = [s for s in segs if s.flags == TCP_SYN | TCP_ACK]
    assert synack, f"no SYN-ACK: {segs}"
    rcv_nxt = TCP_PEER_ISS + 1
    node_nxt = synack[0].seq + 1
    peer.send(rcv_nxt, node_nxt, TCP_ACK)
    segs = peer.receive(1)
    if after is not None:
        after.extend(segs)
    return rcv_nxt, node_nxt, synack[0].win


def _empty_segment_replies(offset: Callable[[int], int]) -> List[Segment]:
    """Send node0 an empty ACK at RCV.NXT + ``offset(RCV.WND)``.

    A scripted peer connects to ``nettl -s`` on node0, sends the empty
    segment and resets the connection.

    :param offset: SEG.SEQ - RCV.NXT as a function of RCV.WND
    :return: segments node0 sent in the second after the segment
    """
    peer = TcpPeer(_node_mac())
    try:
        rcv_nxt, node_nxt, rcv_wnd = _tcp_connect(peer, "-t 10")
        assert rcv_wnd > 1000, f"window {rcv_wnd}"
        peer.send(rcv_nxt + offset(rcv_wnd), node_nxt, TCP_ACK)
        replies = peer.receive(1)
        peer.send(rcv_nxt, node_nxt, TCP_RST)
    finally:
        peer.close()
    _assert_alive()
    return replies


@pytest.mark.dep_config("CONFIG_NET_TCP")
def test_tcp_empty_segment_in_window() -> None:
    """An empty segment inside the receive window gets no ACK.

    RFC 9293, 3.10.7.4, Table 6: a segment of length 0 with a receive
    window > 0 is acceptable if "RCV.NXT =< SEG.SEQ < RCV.NXT+RCV.WND";
    only "If an incoming segment is not acceptable, an acknowledgment
    should be sent in reply".  A scripted peer sends node0 an empty ACK
    with SEG.SEQ = RCV.NXT + 1000 on an established connection: node0
    sends nothing within 1 s and still answers ping6.
    """
    replies = _empty_segment_replies(lambda wnd: 1000)
    assert not replies, f"acceptable empty segment answered: {replies}"


@pytest.mark.dep_config("CONFIG_NET_TCP")
def test_tcp_empty_segment_beyond_window() -> None:
    """An empty segment beyond the receive window gets an ACK.

    RFC 9293, 3.10.7.4: "If an incoming segment is not acceptable, an
    acknowledgment should be sent in reply", <SEQ=SND.NXT><ACK=RCV.NXT>
    <CTL=ACK>.  A scripted peer sends node0 an empty ACK with SEG.SEQ =
    RCV.NXT + RCV.WND + 1000: node0 answers with an ACK of RCV.NXT within
    1 s and still answers ping6.
    """
    replies = _empty_segment_replies(lambda wnd: wnd + 1000)
    acks = [
        s
        for s in replies
        if s.flags & TCP_ACK and s.ack == TCP_PEER_ISS + 1 and s.length == 0
    ]
    assert acks, f"no ACK for an unacceptable segment: {replies}"


@pytest.mark.dep_config("CONFIG_NET_TCP")
def test_tcp_empty_segment_acks_data() -> None:
    """An empty in-window segment that acknowledges data is not answered.

    RFC 9293, 3.10.7.4, Table 6: a segment of length 0 with a receive
    window > 0 is acceptable if "RCV.NXT =< SEG.SEQ < RCV.NXT+RCV.WND";
    only "If an incoming segment is not acceptable, an acknowledgment
    should be sent in reply".  Fifth, check the ACK field: "If SND.UNA <
    SEG.ACK =< SND.NXT, then set SND.UNA <- SEG.ACK."  "Any segments on
    the retransmission queue that are thereby entirely acknowledged are
    removed."  A scripted peer sends 100 bytes to node0 ``nettl -s``,
    which echoes them; the peer then sends an empty segment with SEG.SEQ
    = RCV.NXT + 1000 and SEG.ACK = the end of the echo: node0 sends
    nothing for twice the initial retransmission timeout
    (``CONFIG_NET_TCP_RTO`` half seconds) and still answers ping6.
    """
    rto = int(_core().conf.kv_check("CONFIG_NET_TCP_RTO") or 3) / 2
    data = pattern(0, 100)
    peer = TcpPeer(_node_mac())
    try:
        rcv_nxt, node_nxt, rcv_wnd = _tcp_connect(peer, "-t 10")
        assert rcv_wnd > 1100, f"window {rcv_wnd}"
        peer.send(rcv_nxt, node_nxt, TCP_ACK | TCP_PSH, data)
        echoed = 0
        end = time.monotonic() + 5
        while echoed < len(data) and time.monotonic() < end:
            for seg in peer.receive(0.5):
                if seg.length > 0 and seg.seq == node_nxt + echoed:
                    echoed += seg.length
        assert echoed == len(data), f"echoed {echoed} of {len(data)}"
        rcv_nxt += len(data)
        peer.send(rcv_nxt + 1000, node_nxt + echoed, TCP_ACK)
        replies = peer.receive(2 * rto)
        peer.send(rcv_nxt, node_nxt + echoed, TCP_RST)
    finally:
        peer.close()
    _assert_alive()
    rexmit = [s for s in replies if s.length > 0]
    assert not rexmit, f"acknowledged data sent again: {rexmit}"
    assert not replies, f"acceptable empty segment answered: {replies}"


SYN_FLOOD_IPS = ("10.42.0.80", "10.42.0.81", "10.42.0.82", "10.42.0.83")
SYN_FLOOD_PORTS = (5332, 5333)
SYN_FLOOD_BACKLOG = 8
SYN_FLOOD_ECHO_PORT = 5334
TIME_WAIT_PORT = 5335
LAST_ACK_PORT = 5337
ECHO_BYTES = 1000
SERVER_VERDICT_RE = r"nettl: (PASS|FAIL) rx=\d+ err=\d+[\r\n]"


def _kv_int(name: str, default: int) -> int:
    """Return an integer option of the node0 configuration.

    :param name: Kconfig option
    :param default: Kconfig default, used when the option is not set
    :return: value
    """
    value = _core().conf.kv_check(name)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _idle(peer: TcpPeer, until: float) -> List[Segment]:
    """Capture until a time, sending ``echo`` to every node each 20 s.

    NTFC reboots a node that prints nothing for 180 s.

    :param peer: scripted peer
    :param until: ``time.monotonic()`` at the end
    :return: segments node0 sent
    """
    segs: List[Segment] = []
    while time.monotonic() < until:
        segs += peer.receive(min(20.0, until - time.monotonic()))
        for product in pytest.products:
            product.core(0).sendCommand("echo", timeout=10)
    return segs


def _synack_lifetime() -> float:
    """Return how long node0 sends the SYN-ACK of an unanswered SYN.

    Kconfig help: ``NET_TCP_RTO`` (half seconds) "When the same data
    packet is retransmitted multiple times due to timeout, the RTO will
    be doubled. but the maximum RTO is NET_TCP_RTO * 16";
    ``NET_TCP_MAXSYNRTX``: "The number of times that ... the SYN-ACK of a
    connection that a listener accepts, is sent again when no answer
    comes."

    :return: seconds from the first SYN-ACK to the end of the last wait
    """
    rto = _kv_int("CONFIG_NET_TCP_RTO", 3) / 2
    tries = _kv_int("CONFIG_NET_TCP_MAXSYNRTX", 5) + 1
    return sum(min(rto * 2**i, rto * 16) for i in range(tries))


def _server_verdict() -> str:
    """Wait for the verdict of a background nettl server on node0.

    :return: verdict line or empty string
    """
    ret = _core().readUntilPattern(SERVER_VERDICT_RE, timeout=20)
    found = re.search(SERVER_VERDICT_RE, str(ret.output))
    return found.group(0).rstrip("\r\n") if found else ""


def _node_connect(port: int) -> str:
    """Run a ``nettl`` echo client on node0 to a host echo server.

    :param port: host server port
    :return: verdict line or the output
    """
    with TcpEchoServer(HOST_IP, port, close_after=ECHO_BYTES):
        ret = _core().sendCommandReadUntilPattern(
            f"nettl -c {HOST_IP} -p {port} -n {ECHO_BYTES}",
            pattern=VERDICT_RE,
            timeout=30,
        )
    found = re.search(VERDICT_RE, str(ret.output))
    return found.group(0).strip() if found else str(ret.output)


@pytest.mark.dep_config("CONFIG_NET_TCP", "CONFIG_NET_TCPBACKLOG")
@pytest.mark.usefixtures("reboot_after_failure")
def test_tcp_syn_flood() -> None:
    """A SYN flood leaves the listeners and connect() of node0 working.

    RFC 4987, 3.4: "Once the entire backlog is exhausted, some
    implementations allow incoming SYNs to overwrite the oldest half-open
    TCB entry.  This works under the assumption that legitimate
    connections can be fully established in less time than the backlog
    can be filled by incoming attack SYNs."  RFC 9293, 3.10.8, USER
    TIMEOUT: "For any state if the user timeout expires, flush all
    queues, ... delete the TCB, enter the CLOSED state, and return": no
    RST.  Two node0 servers listen with a backlog of 8; a scripted peer
    sends them more SYNs than both backlogs and the connection pool
    hold, from 4 addresses the host does not own, and never answers the
    SYN-ACKs.  Then a host connection to each server and a node0
    connection to the host connect and echo 1000 bytes.  Until the
    SYN-ACK retries end (``NET_TCP_RTO``, ``NET_TCP_MAXSYNRTX``) node0
    sends no RST to the spoofed sources; both servers then echo 7 more
    host connections each and pass.
    """
    count = (
        _kv_int("CONFIG_NET_TCP_PREALLOC_CONNS", 8)
        + len(SYN_FLOOD_PORTS) * SYN_FLOOD_BACKLOG
        + 8
    )
    for port in SYN_FLOOD_PORTS:
        assert (
            _core().sendCommand(
                f"nettl -s -C {SYN_FLOOD_BACKLOG} -p {port} -t 300 &",
                "listening",
                timeout=10,
            )
            == 0
        )
        track_server(NODE_IPS[0], port, False)
    peer = TcpPeer(_node_mac(), ips=SYN_FLOOD_IPS, ports=SYN_FLOOD_PORTS)
    try:
        start = time.monotonic()
        for i in range(count):
            spoof = (
                SYN_FLOOD_IPS[i % len(SYN_FLOOD_IPS)],
                40000 + i,
                SYN_FLOOD_PORTS[i % len(SYN_FLOOD_PORTS)],
            )
            peer.send(TCP_PEER_ISS, 0, TCP_SYN, spoof=spoof)
        segs = peer.receive(2)
        echoed = [
            host_tcp_echo_check(NODE_IPS[0], port, ECHO_BYTES)
            for port in SYN_FLOOD_PORTS
        ]
        client = _node_connect(SYN_FLOOD_ECHO_PORT)
        segs += _idle(peer, start + _synack_lifetime() + 5)
    finally:
        peer.close()
    assert [s for s in segs if s.flags == TCP_SYN | TCP_ACK], "no SYN-ACK"
    assert echoed == [True, True], "host connection failed in the flood"
    assert client.startswith("nettl: PASS"), client
    rst = [s for s in segs if s.flags & TCP_RST]
    assert not rst, f"RST to spoofed sources: {rst}"
    for port in SYN_FLOOD_PORTS:
        for _ in range(SYN_FLOOD_BACKLOG - 1):
            assert host_tcp_echo_check(NODE_IPS[0], port, ECHO_BYTES)
        rx = SYN_FLOOD_BACKLOG * ECHO_BYTES
        assert _server_verdict() == f"nettl: PASS rx={rx} err=0"
    _assert_alive()


def _node_fin(peer: TcpPeer, rcv_nxt: int, segs: List[Segment]) -> int:
    """Acknowledge the data of node0 until its FIN arrives.

    :param peer: scripted peer
    :param rcv_nxt: SND.NXT of the peer
    :param segs: segments node0 sent so far
    :return: sequence number of the FIN
    """
    end = time.monotonic() + 10
    while True:
        for seg in segs:
            if seg.length > 0:
                peer.send(rcv_nxt, seg.seq + seg.length, TCP_ACK)
            if seg.flags & TCP_FIN:
                return seg.seq + seg.length
        assert time.monotonic() < end, "no FIN from node0"
        segs = peer.receive(
            0.5, lambda s: s.length > 0 or (s.flags & TCP_FIN) != 0
        )


def _tcp_listed(peer: TcpPeer) -> bool:
    """Return True when node0 lists the connection to the peer.

    :param peer: scripted peer
    :return: True when ``/proc/net/tcp`` has a row with its address
    """
    ret = _core().sendCommandReadUntilPattern(
        "cat /proc/net/tcp", pattern=r"nsh> ", timeout=10
    )
    remote = rf"{re.escape(TCP_PEER_IP)}:{peer.sport}\s"
    return bool(re.search(remote, str(ret.output)))


def _bind_noreuse(port: int) -> bool:
    """Bind a node0 TCP server to a port without ``SO_REUSEADDR``.

    :param port: node0 port
    :return: True when the server listens
    """
    ret = _core().sendCommandReadUntilPattern(
        f"nettl -s -U -p {port} -t 10 &",
        pattern=r"listening|bind failed",
        timeout=10,
    )
    if "listening" not in str(ret.output):
        return False
    track_server(NODE_IPS[0], port, False)
    return True


def _data_after_close(ack_fin: bool) -> None:
    """Send data to node0 after it closed the connection.

    node0 ``nettl -s -w -n 1`` sends one byte and closes; the peer
    acknowledges the byte and, with ``ack_fin``, the FIN, then sends 100
    bytes.  node0 must answer with a RST within 2 s and send no FIN in
    the 10 s after it; the connection must be gone from
    ``/proc/net/tcp`` and a node0 server must bind the port without
    ``SO_REUSEADDR``.

    :param ack_fin: acknowledge the FIN (FIN-WAIT-2) or not (FIN-WAIT-1)
    """
    peer = TcpPeer(_node_mac())
    try:
        segs: List[Segment] = []
        rcv_nxt, _, _ = _tcp_connect(peer, "-w -n 1 -t 10", segs)
        snd_una = _node_fin(peer, rcv_nxt, segs)
        if ack_fin:
            snd_una += 1
            peer.send(rcv_nxt, snd_una, TCP_ACK)
        peer.send(rcv_nxt, snd_una, TCP_ACK | TCP_PSH, pattern(0, 100))
        replies = peer.receive(2, lambda s: (s.flags & TCP_RST) != 0)
        later = peer.receive(10)
        listed = _tcp_listed(peer)
        bound = _bind_noreuse(TCP_PORT)
        peer.send(rcv_nxt + 100, snd_una, TCP_RST)
    finally:
        peer.close()
    _assert_alive()
    assert [s for s in replies if s.flags & TCP_RST], f"no RST: {replies}"
    fins = [s for s in later if s.flags & TCP_FIN]
    assert not fins, f"FIN sent after the RST: {fins}"
    assert not listed, "connection still in /proc/net/tcp"
    assert bound, "port still in use"


@pytest.mark.dep_config("CONFIG_NET_TCP", "CONFIG_NET_STATISTICS")
def test_tcp_data_after_close_fin_wait_1() -> None:
    """Data after close() in FIN-WAIT-1 gets a RST and ends the connection.

    RFC 1122, 4.2.2.13: "if new data is received after CLOSE is called,
    its TCP SHOULD send a RST to show that data was lost."  RFC 9293,
    3.10.5, ABORT in FIN-WAIT-1: "Send a reset segment", "all segments
    queued for transmission (except for the RST formed above) or
    retransmission should be flushed.  Delete the TCB, enter CLOSED
    state, and return."  POSIX bind(): "[EADDRINUSE] The specified
    address is already in use."  The peer does not acknowledge the FIN
    of node0 before it sends data.
    """
    _data_after_close(False)


@pytest.mark.dep_config("CONFIG_NET_TCP", "CONFIG_NET_STATISTICS")
def test_tcp_data_after_close_fin_wait_2() -> None:
    """Data after close() in FIN-WAIT-2 gets a RST and ends the connection.

    RFC 1122, 4.2.2.13: "if new data is received after CLOSE is called,
    its TCP SHOULD send a RST to show that data was lost."  RFC 9293,
    3.10.5, ABORT in FIN-WAIT-2: "Send a reset segment", "Delete the TCB,
    enter CLOSED state, and return."  POSIX bind(): "[EADDRINUSE] The
    specified address is already in use."  The peer acknowledges the FIN
    of node0 before it sends data.
    """
    _data_after_close(True)


@pytest.mark.dep_config("CONFIG_NET_TCP")
def test_tcp_time_wait_dup_fin() -> None:
    """A FIN retransmitted in TIME-WAIT is acknowledged and restarts 2 MSL.

    RFC 9293, 3.10.7.4, TIME-WAIT: "The only thing that can arrive in
    this state is a retransmission of the remote FIN.  Acknowledge it,
    and restart the 2 MSL timeout."  node0 ``nettl -s -w -n 1`` closes
    first; the peer acknowledges its FIN and sends its own, which node0
    acknowledges (TIME-WAIT).  The peer sends the same FIN again 0.7 and
    1.4 times ``NET_TCP_WAIT_TIMEOUT`` after the first: within 2 s each
    gets an ACK of the FIN and no RST.
    """
    timeout = _kv_int("CONFIG_NET_TCP_WAIT_TIMEOUT", 120)
    peer = TcpPeer(_node_mac(), port=TIME_WAIT_PORT, sport=TIME_WAIT_PORT + 1)
    replies: List[List[Segment]] = []
    try:
        segs: List[Segment] = []
        rcv_nxt, _, _ = _tcp_connect(peer, "-w -n 1 -t 10", segs)
        snd_una = _node_fin(peer, rcv_nxt, segs) + 1
        peer.send(rcv_nxt, snd_una, TCP_ACK)
        start = time.monotonic()
        for factor in (0, 0.7, 1.4):
            _idle(peer, start + factor * timeout)
            peer.send(rcv_nxt, snd_una, TCP_FIN | TCP_ACK)
            replies.append(peer.receive(2))
    finally:
        peer.close()
    _assert_alive()
    for factor, segs in zip((0, 0.7, 1.4), replies):
        rst = [s for s in segs if s.flags & TCP_RST]
        assert not rst, f"RST for the FIN at {factor} x 2 MSL: {rst}"
        acks = [
            s
            for s in segs
            if s.flags == TCP_ACK and s.ack == rcv_nxt + 1 and not s.length
        ]
        assert acks, f"no ACK for the FIN at {factor} x 2 MSL: {segs}"


@pytest.mark.dep_config("CONFIG_NET_TCP")
def test_tcp_last_ack_needs_fin_ack() -> None:
    """In LAST-ACK only an ACK of the FIN of node0 closes the connection.

    RFC 9293, 3.10.7.4, LAST-ACK: "The only thing that can arrive in this
    state is an acknowledgment of our FIN.  If our FIN is now
    acknowledged, delete the TCB, enter the CLOSED state, and return."
    3.5.2: "If the connection does not exist (CLOSED), then a reset is
    sent in response to any incoming segment except another reset."  The
    peer closes first; node0 ``nettl -s`` echoes nothing, closes and
    sends its FIN (LAST-ACK).  An ACK of SND.UNA, below the FIN, leaves
    the connection: the ACK of the FIN after it gets no RST.  The
    connection is then CLOSED: one more ACK gets a RST.
    """
    peer = TcpPeer(_node_mac(), port=LAST_ACK_PORT, sport=LAST_ACK_PORT + 1)
    try:
        rcv_nxt, node_nxt, _ = _tcp_connect(peer, "-t 10")
        peer.send(rcv_nxt, node_nxt, TCP_FIN | TCP_ACK)
        rcv_nxt += 1
        segs = peer.receive(5, lambda s: (s.flags & TCP_FIN) != 0)
        fins = [s for s in segs if s.flags & TCP_FIN]
        assert fins, f"no FIN from node0: {segs}"
        snd_una = fins[0].seq
        peer.send(rcv_nxt, snd_una, TCP_ACK)
        below = peer.receive(0.5, lambda s: (s.flags & TCP_RST) != 0)
        peer.send(rcv_nxt, snd_una + 1, TCP_ACK)
        fin_acked = peer.receive(2, lambda s: (s.flags & TCP_RST) != 0)
        peer.send(rcv_nxt, snd_una + 1, TCP_ACK)
        closed = peer.receive(2, lambda s: (s.flags & TCP_RST) != 0)
    finally:
        peer.close()
    _assert_alive()
    rst = [s for s in below + fin_acked if s.flags & TCP_RST]
    assert not rst, f"connection closed by an ACK below the FIN: {rst}"
    assert [s for s in closed if s.flags & TCP_RST], f"no RST: {closed}"
