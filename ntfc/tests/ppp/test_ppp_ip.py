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

"""IPv4 over the PPP client (``netutils/pppd``).

``ppptl pppd`` runs on the node end of the serial line.  The peer
(:mod:`_ppp_peer`) passes the datagrams to the host's TUN interface
``tl-ppp0`` (``testenv/ppp.sh``), so the host's own IP stack answers.
"""

import struct
import subprocess
from typing import Iterator

import pytest
from _host_services import TcpEchoServer, UdpEchoServer
from _net_common import (
    host_tcp_echo_check,
    host_udp_echo_check,
    nettl_client,
    nettl_server,
)
from _ppp_common import (
    HOST_DEV,
    PASSWORD,
    USER,
    KnownBugError,
    Link,
    bug,
    node,
    script,
)
from _ppp_peer import (
    CONF_REQ,
    HOST_ADDR,
    IPV4,
    LCP,
    NODE_ADDR,
    OPT_ACCM,
    OPT_ACFC,
    OPT_MRU,
    OPT_PFC,
    TERM_ACK,
    Peer,
    option,
)

pytestmark = [
    pytest.mark.cmd_check("ppptl_main"),
    pytest.mark.dep_config("CONFIG_NETUTILS_PPPD_PAP"),
]

#: LCP options that change the framing of the node's datagrams
COMPACT = option(OPT_ACCM, bytes(4)) + option(OPT_PFC) + option(OPT_ACFC)
OPTIONS = pytest.mark.parametrize(
    "lcp", [b"", COMPACT], ids=["default", "compact"]
)

TCP_BYTES = 16384
UDP_COUNT = 40
UDP_LEN = 200

#: ICMP data of the smallest and the largest datagram, MTU 296
PING_SIZES = [1, 56, 268]


MRU_BUG = (
    "netutils/pppd/lcp.c: lcp_rx() stores the MRU of the peer in "
    "ppp_tx_mru, which nothing reads: datagrams are sent up to the MTU of "
    "the TUN interface"
)


@pytest.fixture
def peer() -> Iterator[Peer]:
    """Open the host end of the line.

    :return: peer
    """
    peer = Peer(HOST_DEV)
    try:
        yield peer
    finally:
        peer.close()


@pytest.fixture
def link(peer: Peer) -> Iterator[Link]:
    """Run the PPP client on the node.

    :param peer: host end of the line
    :return: the link
    """
    link = Link(peer)
    try:
        yield link
    finally:
        link.close()


def ping(size: int = 56, count: int = 3) -> None:
    """Ping the host from the node.

    :param size: ICMP data octets
    :param count: number of requests
    """
    node(
        f"ping -c {count} -s {size} -W 5000 {HOST_ADDR}",
        rf"{count} packets transmitted, {count} received",
        40,
    )


def host_ping(size: int = 56, count: int = 3) -> None:
    """Ping the node from the host.

    :param size: ICMP data octets
    :param count: number of requests
    """
    ret = subprocess.run(
        ["ping", "-c", str(count), "-s", str(size), "-W", "5", NODE_ADDR],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert f" {count} received" in ret.stdout, ret.stdout + ret.stderr


def echo_both_ways(port: int) -> None:
    """Echo a TCP stream with each side as the client.

    :param port: first of two ports
    """
    with TcpEchoServer(HOST_ADDR, port):
        verdict = nettl_client(0, HOST_ADDR, False, port, TCP_BYTES)
    assert "PASS" in verdict, verdict
    nettl_server(0, False, port + 1, NODE_ADDR)
    assert host_tcp_echo_check(NODE_ADDR, port + 1, TCP_BYTES)


@pytest.mark.parametrize("size", PING_SIZES)
def test_ppp_ping(link: Link, size: int) -> None:
    """ICMP echo passes in both directions.

    RFC 1332, 2.1: "Exactly one IP packet is encapsulated in the
    Information field of PPP Data Link Layer frames where the Protocol
    field indicates type hex 0021 (Internet Protocol)."

    :param link: the link
    :param size: ICMP data octets
    """
    link.peer.start()
    link.wait_open()
    ping(size)
    host_ping(size)
    for got in link.peer.seen():
        if got.proto == IPV4:
            total = struct.unpack(">H", got.info[2:4])[0]
            assert total == len(got.info), got.info.hex()


@pytest.mark.cmd_check("nettl_main")
@OPTIONS
def test_ppp_tcp(link: Link, lcp: bytes) -> None:
    """TCP streams with every octet value arrive intact.

    :param link: the link
    :param lcp: LCP options of the peer
    """
    link.peer.start(lcp)
    link.wait_open()
    echo_both_ways(5601)


@pytest.mark.cmd_check("nettl_main")
@OPTIONS
def test_ppp_udp(link: Link, lcp: bytes) -> None:
    """UDP datagrams are echoed intact, each side as the client.

    :param link: the link
    :param lcp: LCP options of the peer
    """
    link.peer.start(lcp)
    link.wait_open()
    with UdpEchoServer(HOST_ADDR, 5611):
        verdict = nettl_client(0, HOST_ADDR, True, 5611, UDP_COUNT, UDP_LEN)
    assert "PASS" in verdict, verdict
    nettl_server(0, True, 5612, NODE_ADDR)
    assert host_udp_echo_check(NODE_ADDR, 5612, UDP_COUNT, UDP_LEN, 10)


@bug(MRU_BUG)
def test_ppp_mru(link: Link) -> None:
    """No datagram is longer than the MRU of the peer.

    RFC 1332, 2.1: "The maximum length of an IP packet transmitted over a
    PPP link is the same as the maximum length of the Information field of
    a PPP data link layer frame.  Larger IP datagrams must be fragmented as
    necessary."

    :param link: the link
    """
    link.peer.start(option(OPT_MRU, struct.pack(">H", 128)))
    link.wait_open()
    node(f"ping -c 1 -s 200 -W 3000 {HOST_ADDR}", r"packets transmitted", 20)
    sizes = [len(f.info) for f in link.peer.seen() if f.proto == IPV4]
    if max(sizes, default=0) > 128:
        raise KnownBugError(f"datagram of {max(sizes)} octets, MRU 128")


@pytest.mark.cmd_check("nettl_main")
def test_ppp_tcp_line_errors(link: Link) -> None:
    """TCP recovers from corrupted frames, none is delivered.

    Every tenth datagram to the node has one octet changed.

    :param link: the link
    """
    sent = 0

    def corrupt(line: bytes) -> bytes:
        nonlocal sent
        sent += 1
        if sent % 10:
            return line
        pos = len(line) // 2
        return line[:pos] + bytes([line[pos] ^ 0x01]) + line[pos + 1 :]

    link.peer.start()
    link.wait_open()
    link.peer.filter = corrupt
    echo_both_ways(5621)
    assert sent >= 10


# Ending and reopening the link


def test_ppp_peer_terminates(link: Link) -> None:
    """The node opens a new link after the peer closed the old one.

    RFC 1661, 5.5: "Upon reception of a Terminate-Request, a Terminate-Ack
    MUST be transmitted."

    :param link: the link
    """
    link.peer.start()
    link.wait_open()
    ping()
    link.peer.terminate(0x42)
    assert link.peer.expect(LCP, TERM_ACK).ident == 0x42
    link.request()
    link.wait_open()
    ping()
    host_ping()


def test_ppp_peer_restarts(link: Link) -> None:
    """The link comes back when the peer lost its state.

    RFC 1661, 3.4: "The receipt of the LCP Configure-Request causes a
    return to the Link Establishment phase from the Network-Layer Protocol
    phase or Authentication phase."

    :param link: the link
    """
    link.peer.start()
    link.wait_open()
    ping()
    link.peer.restart()
    link.wait_open()
    ping()
    host_ping()


def test_ppp_line_loss(link: Link) -> None:
    """The link comes back after the line was dead in both directions.

    :param link: the link
    """
    link.peer.start()
    link.wait_open()
    ping()
    link.peer.cut = True
    node(f"ping -c 10 -W 500 {HOST_ADDR}", r"10 packets transmitted", 40)
    link.peer.restore()
    link.wait_open(180)
    ping()
    host_ping()


@pytest.mark.cmd_check("nettl_main")
def test_ppp_pap_traffic(link: Link) -> None:
    """Datagrams pass on a link opened with a name and password.

    :param link: the link
    """
    link.peer.start(credentials=(USER.encode(), PASSWORD.encode()))
    link.wait_open()
    echo_both_ways(5631)


# Chat scripts of the client


def test_ppp_scripts(peer: Peer) -> None:
    """The connect script runs before LCP, both run again on a new link.

    ``include/netutils/pppd.h``: ``connect_script``,
    ``disconnect_script``.

    :param peer: host end of the line
    """
    connect = script(r'"" ATD*99# CONNECT \c')
    disconnect = script(r'"" ATH OK \c')
    link = Link(peer, f"-c {connect} -d {disconnect} ")
    try:
        pos = 0
        for resume in (peer.start, peer.restore):
            for command, answer in (
                (b"ATH\r", b"\r\nOK\r\n"),
                (b"ATD*99#\r", b"\r\nCONNECT\r\n"),
            ):
                pos = peer.text(command, pos, 30)
                assert pos >= 0, f"{command!r} not sent"
                early = [f for f in peer.seen(peer.pos) if f.code == CONF_REQ]
                assert not early, "negotiation before the script ended"
                peer.write(answer)
            resume()
            link.wait_open()
            ping()
            peer.mark()
            with peer.lock:
                pos = len(peer.wire)
            peer.terminate(0x42)
            peer.running = False
            peer.expect(LCP, TERM_ACK)
    finally:
        link.close()


def test_ppp_connect_script_retried(peer: Peer) -> None:
    """A connect script that failed is run again.

    :param peer: host end of the line
    """
    connect = script(r'TIMEOUT 2 "" ATD*99# CONNECT \c')
    link = Link(peer, f"-c {connect} ")
    try:
        pos = peer.text(b"ATD*99#\r", 0, 30)
        assert pos >= 0, "connect script not run"
        peer.write(b"\r\nNO CARRIER\r\n")
        pos = peer.text(b"ATD*99#\r", pos, 60)
        assert pos >= 0, "connect script not repeated"
        assert not [f for f in peer.seen() if f.code == CONF_REQ]
        peer.write(b"\r\nCONNECT\r\n")
        peer.start()
        link.wait_open()
        ping()
    finally:
        link.close()
