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

"""INPUT chain rules with the tcp ``--syn`` and the ``limit`` matches.

Semantics from iptables-extensions(8); the NuttX ``iptables`` command
documents the same options (Documentation/applications/system/iptables).
"""

import select
import socket
import struct
import time
from fractions import Fraction
from math import floor
from typing import Dict, Iterator, List, NamedTuple, Optional

import pytest
from _net_common import pattern
from _router_common import NODES, core, iptables, netns

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_IPFILTER", "CONFIG_SYSTEM_IPTABLES"),
    pytest.mark.usefixtures("router_ifs"),
]


#: Nanoseconds per second
NS_PER_S = 1_000_000_000


class Probe(NamedTuple):
    """One ICMP echo request and what became of it.

    The times are CLOCK_MONOTONIC nanoseconds read on the host before
    the request was sent and after its reply was read, so the node
    applied its rule to the request between the two.
    """

    sent: int
    replied: Optional[int]


@pytest.fixture
def rules() -> Iterator[List[str]]:
    """Delete the INPUT rules a test appended, in reverse order.

    :return: list the test fills with the appended rule specifications
    """
    added: List[str] = []
    yield added
    for rule in reversed(added):
        iptables(f"-D INPUT {rule}")


def _echo(sock: socket.socket, offset: int, nbytes: int) -> bool:
    """Echo ``nbytes`` of the nettl pattern over a connected socket.

    :param sock: TCP socket connected to a ``nettl -s`` server
    :param offset: stream offset of the first byte
    :param nbytes: bytes to send
    :return: True when every echoed byte matches
    """
    end = offset + nbytes
    while offset < end:
        chunk = pattern(offset, min(512, end - offset))
        sock.sendall(chunk)
        echo = b""
        while len(echo) < len(chunk):
            data = sock.recv(len(chunk) - len(echo))
            if not data:
                return False
            echo += data
        if echo != chunk:
            return False
        offset += len(chunk)
    return True


def _connect(port: int, timeout: float) -> socket.socket:
    """Open a TCP connection from host A to the node's A address.

    :param port: node port
    :param timeout: connect and I/O timeout in seconds
    :return: connected socket
    """
    with netns(0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((NODES[0], port))
    except OSError:
        sock.close()
        raise
    return sock


def test_filter_syn_drop(rules: List[str]) -> None:
    """A ``--syn`` DROP rule blocks new connections, not open ones.

    iptables-extensions(8), tcp, ``--syn``: "Only match TCP packets with
    the SYN bit set and the ACK,RST and FIN bits cleared.  Such packets
    are used to request TCP connection initiation; for example, blocking
    such packets coming in an interface will prevent incoming TCP
    connections, but outgoing TCP connections will be unaffected."

    A connection opened before the rule carries no such segment, so it
    keeps echoing; a connect() after the rule gets no answer.
    """
    port = 5760
    ret = core().sendCommand(
        f"nettl -s -C 2 -p {port} -t 30 &", "listening", timeout=10
    )
    assert ret == 0
    first = _connect(port, 10)
    with first:
        assert _echo(first, 0, 16 * 1024)
        rule = f"-p tcp --syn --dport {port} -j DROP"
        iptables(f"-A INPUT {rule}")
        rules.append(rule)
        with pytest.raises(socket.timeout):
            _connect(port, 3).close()
        assert _echo(first, 16 * 1024, 16 * 1024)
        iptables(f"-D INPUT {rule}")
        rules.remove(rule)
        second = _connect(port, 10)
        with second:
            assert _echo(second, 0, 16 * 1024)


def _checksum(data: bytes) -> int:
    """Return the Internet checksum (RFC 1071) of ``data``.

    :param data: bytes, even length
    :return: 16-bit checksum
    """
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def _echo_request(ident: int, seq: int) -> bytes:
    """Build an ICMP echo request.

    :param ident: identifier
    :param seq: sequence number
    :return: ICMP message
    """
    data = pattern(seq, 32)
    head = struct.pack("!BBHHH", 8, 0, 0, ident, seq)
    csum = _checksum(head + data)
    return struct.pack("!BBHHH", 8, 0, csum, ident, seq) + data


def _read_reply(sock: socket.socket, ident: int) -> Optional[int]:
    """Read one packet from a raw ICMP socket.

    :param sock: raw ICMP socket with a packet queued
    :param ident: identifier of the requests
    :return: sequence number of an echo reply, None for other packets
    """
    packet = sock.recv(2048)
    icmp = packet[(packet[0] & 0x0F) * 4 :]
    kind, _code, _csum, got_ident, seq = struct.unpack("!BBHHH", icmp[:8])
    return seq if kind == 0 and got_ident == ident else None


def _probe(addr: str, ident: int, count: int, gap_s: float) -> List[Probe]:
    """Send echo requests from host A at a fixed pace.

    Reads replies between the requests and for 2 s after the last one.

    :param addr: destination address
    :param ident: identifier, different for each run
    :param count: requests to send
    :param gap_s: time between two requests in seconds
    :return: one entry per request, in the order sent
    """
    sent: List[int] = []
    replies: Dict[int, int] = {}
    with netns(0):
        sock = socket.socket(
            socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP
        )
    with sock:
        start = time.monotonic()
        due = start
        while True:
            if len(sent) < count and time.monotonic() >= due:
                sent.append(time.monotonic_ns())
                sock.sendto(_echo_request(ident, len(sent) - 1), (addr, 0))
                last = len(sent) == count
                due = start + (len(sent) - 1) * gap_s + (2 if last else gap_s)
            wait = due - time.monotonic()
            if len(sent) == count and (wait <= 0 or len(replies) == count):
                break
            if select.select([sock], [], [], max(wait, 0))[0]:
                seq = _read_reply(sock, ident)
                if seq is not None:
                    replies.setdefault(seq, time.monotonic_ns())
    return [Probe(when, replies.get(i)) for i, when in enumerate(sent)]


def _check_bucket(probes: List[Probe], rate: Fraction, burst: int) -> int:
    """Compare which requests matched with a token bucket.

    The bucket starts full with ``burst`` tokens and gains ``rate``
    tokens per second up to ``burst``; a request matches, and is
    answered, if it can take a token.  The node decided on request i at
    an unknown time between ``sent`` and ``replied``, so every bound uses
    the end of that interval that favours the node, plus one tick of the
    node's clock:

    - Requests i to j that matched took at most ``burst`` tokens plus
      those gained from the decision on i to the decision on j.
    - Request j may stay unanswered only if less than one token is left.
      The bucket was last full at some matched request k, and since then
      it gained tokens until the decision on j, so requests k to j - 1
      took at least ``burst`` and the whole tokens gained.

    :param probes: requests in the order sent, bucket full before them
    :param rate: tokens per second
    :param burst: size of the bucket
    :return: number of requests answered
    """
    tick_ns = int(core().conf.kv_check("CONFIG_USEC_PER_TICK")) * 1000
    hits = [(p.sent, p.replied) for p in probes if p.replied is not None]
    assert hits and probes[0].replied is not None, "first request dropped"
    for i, (since, _) in enumerate(hits):
        for j, (_, until) in enumerate(hits[i:], start=i):
            most = burst + rate * (until - since + tick_ns) / NS_PER_S
            assert j - i + 1 <= most, (
                f"{j - i + 1} requests matched in {(until - since) / 1e9} s, "
                f"at most {float(most)} allowed; {len(hits)} of "
                f"{len(probes)} matched in all"
            )
    for j, probe in enumerate(probes):
        if probe.replied is not None:
            continue
        before = [until for since, until in hits if since < probe.sent]
        spare = [
            burst
            + max(0, floor(rate * (probe.sent - until - tick_ns) / NS_PER_S))
            - (len(before) - k)
            for k, until in enumerate(before)
        ]
        assert min(spare) <= 0, (
            f"request {j} dropped after {len(before)} matched, "
            f"{min(spare)} more have to match before"
        )
    return len(hits)


def _add_limit(rules: List[str], chain_rule: str, limit: str) -> None:
    """Accept echo requests up to a limit and drop the others.

    :param rules: list of the ``rules`` fixture
    :param chain_rule: match of both rules
    :param limit: arguments of the limit match
    """
    for rule in (
        f"{chain_rule} -m limit {limit} -j ACCEPT",
        f"{chain_rule} -j DROP",
    ):
        iptables(f"-A INPUT {rule}")
        rules.append(rule)


@pytest.mark.parametrize(
    ("limit", "rate", "burst"),
    [
        ("--limit 5/second --limit-burst 5", Fraction(5), 5),
        ("--limit 120/minute --limit-burst 10", Fraction(2), 10),
        ("--limit 10", Fraction(10), 5),
    ],
    ids=["second", "minute", "no-burst"],
)
def test_filter_limit(
    rules: List[str], limit: str, rate: Fraction, burst: int
) -> None:
    """The limit match lets through what its token bucket allows.

    iptables-extensions(8), limit: "This module matches at a limited
    rate using a token bucket filter.  A rule using this extension will
    match until this limit is reached."  ``--limit``: "Maximum average
    matching rate: specified as a number, with an optional `/second',
    `/minute', `/hour', or `/day' suffix".
    ``--limit-burst``: "Maximum initial number of packets to match: this
    number gets recharged by one every time the limit specified above is
    not reached, up to this number; the default is 5."

    Host A sends 200 echo requests 20 ms apart to the node, which
    answers all of them without the rules.  With the rules the answers
    have to fit the bucket at every request, see :func:`_check_bucket`.
    """
    free = _probe(NODES[0], 0x4C00, 50, 0.02)
    assert all(p.replied is not None for p in free), "lost without rules"
    _add_limit(rules, "-p icmp --icmp-type 8", limit)
    probes = _probe(NODES[0], 0x4C01, 200, 0.02)
    count = _check_bucket(probes, rate, burst)
    print(f"{count} of {len(probes)} answered")


def test_filter_limit_recharge(rules: List[str]) -> None:
    """An idle bucket recharges up to the burst and not above it.

    iptables-extensions(8), limit, ``--limit-burst``: "Maximum initial
    number of packets to match: this number gets recharged by one every
    time the limit specified above is not reached, up to this number".

    Limit 5/second, burst 5: host A empties the bucket, sends nothing
    for 3 s (15 packets at the rate) and then sends 50 requests at once.
    The answers have to fit a full bucket of 5 again.
    """
    _add_limit(
        rules, "-p icmp --icmp-type 8", "--limit 5/second --limit-burst 5"
    )
    first = _probe(NODES[0], 0x4C02, 50, 0.002)
    assert any(p.replied is None for p in first), "bucket not emptied"
    _check_bucket(first, Fraction(5), 5)
    time.sleep(3)
    again = _probe(NODES[0], 0x4C03, 50, 0.002)
    _check_bucket(again, Fraction(5), 5)
