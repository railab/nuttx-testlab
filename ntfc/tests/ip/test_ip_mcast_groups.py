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

"""Several multicast groups on one socket, and multicast loopback.

Node0 runs ``nettl -G``: one UDP socket that joins and leaves groups,
sets ``IP(V6)_MULTICAST_LOOP`` and sends to a group as the host tells it.
The host reads the node's IGMP/MLD messages from ``tl-tap0``.  The
bridge does no IGMP/MLD snooping while these tests run, so every host
datagram to a group reaches the node and only the node decides whether
its socket gets it.

The node is built with ``CONFIG_NET_MCAST_MAX_GROUPS=2``, net/Kconfig:
"Maximum number of multicast groups that a single UDP socket can join
simultaneously."

- RFC 1112, 7.2: "An incoming datagram destined to one of those groups
  is processed exactly the same way as datagrams destined to one of the
  host's individual addresses.  Incoming datagrams destined to groups
  to which the host does not belong are discarded without generating
  any error report or log entry."
  https://www.rfc-editor.org/rfc/rfc1112#section-7.2
- RFC 4291, 2.8: "A host is required to recognize the following
  addresses as identifying itself: ... The All-Nodes multicast addresses
  defined in Section 2.7.1.  The Solicited-Node multicast address for
  each of its unicast and anycast addresses.  Multicast addresses of
  all other groups to which the node belongs."
  https://www.rfc-editor.org/rfc/rfc4291#section-2.8
- RFC 3493, 5.2: "Note that to receive multicast datagrams a process
  must join the multicast group to which datagrams will be sent."
  https://www.rfc-editor.org/rfc/rfc3493#section-5.2
- RFC 2236, 3: "When a host joins a multicast group, it should
  immediately transmit an unsolicited Version 2 Membership Report for
  that group" and "When a host leaves a multicast group, if it was the
  last host to reply to a Query with a Membership Report for that
  group, it SHOULD send a Leave Group message to the all-routers
  multicast group (224.0.0.2)."
  https://www.rfc-editor.org/rfc/rfc2236#section-3
- RFC 3810, 2.2: "if the listening state of a node changes, the node
  immediately reports these changes through a State Change Report
  message."  https://www.rfc-editor.org/rfc/rfc3810#section-2.2
- RFC 1112, 6.2: "If the sending host is itself a member of the
  destination group on the outgoing interface, a copy of the outgoing
  datagram must be looped-back for local delivery, unless inhibited by
  the sender."  https://www.rfc-editor.org/rfc/rfc1112#section-6.2
- RFC 3493, 5.2, IPV6_MULTICAST_LOOP: "If a multicast datagram is sent
  to a group to which the sending host itself belongs (on the outgoing
  interface), a copy of the datagram is looped back by the IP layer for
  local delivery if this option is set to 1.  If this option is set to
  0 a copy is not looped back." and "If IPV6_MULTICAST_LOOP is not set,
  the default is 1".  https://www.rfc-editor.org/rfc/rfc3493#section-5.2

No standard gives the error of a join beyond the socket's limit or of
leaving a group that was never joined; Linux fails the first with
ENOBUFS and the second with EADDRNOTAVAIL.
"""

import re
import socket
import struct
import subprocess
import time
from typing import Any, Iterator, List, Optional, Tuple

import pytest
from _net_common import HOST_IP, HOST_IP6, NODE_IP6S, NODE_IPS
from _net_frames import (
    ETH_P_IP,
    ETH_P_IPV6,
    IPPROTO_HOPOPTS,
    IPPROTO_ICMPV6,
    IPPROTO_IGMP,
    IPPROTO_UDP,
    Frame,
    TapCapture,
    ip6_text,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_UDP"),
    pytest.mark.cmd_check("nettl_main"),
]

BRIDGE = "tl-br0"
NODE = 0
IFNAME = "eth0"
MAX_GROUPS = 2
PORT = 5240
VERDICT_RE = r"nettl: (PASS|FAIL) mcast[^\r\n]*[\r\n]"
EADDRNOTAVAIL = 99
ENOBUFS = 105

#: Three groups for the socket and one that nothing ever joins.
GROUPS = {
    False: ("239.42.1.1", "239.42.1.2", "239.42.1.3", "239.42.1.9"),
    True: ("ff12::4201", "ff12::4202", "ff12::4203", "ff12::4209"),
}

IGMP_V1_REPORT = 0x12
IGMP_V2_REPORT = 0x16
IGMP_LEAVE = 0x17
IGMP_V3_REPORT = 0x22
MLD_V1_REPORT = 131
MLD_DONE = 132
MLD_V2_REPORT = 143
MODE_IS_INCLUDE = 1
MODE_IS_EXCLUDE = 2
CHANGE_TO_INCLUDE = 3
CHANGE_TO_EXCLUDE = 4

MLD_REPORT_BUG = (
    "net/mld/mld_send.c:357: mld_send() reports a joined group in an "
    "MLDv2 record MODE_IS_INCLUDE with no sources, which means not "
    "listening (RFC 3810, 5.2.12)"
)

IPV6_MCAST_FILTER_BUG = (
    "net/devif/ipv6_input.c:390: ipv6_input() accepts every multicast "
    "destination and net/udp/udp_conn.c:550 udp_ipv6_active() gives it "
    "to any socket bound to the unspecified address, so a socket "
    "receives datagrams of groups it did not join or has left"
)

MLD_LEAVE_ERRNO_BUG = (
    "net/mld/mld_leave.c:210: mld_leavegroup() returns ENOENT for a "
    "group that was not joined, IPV6_LEAVE_GROUP fails with ENOENT "
    "instead of EADDRNOTAVAIL"
)

FAMILIES = [pytest.param(False, id="v4"), pytest.param(True, id="v6")]


def _v6_bug(reason: str) -> List[Any]:
    """Return the IP parameters with the IPv6 variant expected to fail.

    :param reason: NuttX bug the IPv6 variant fails on
    :return: ``parametrize`` values
    """
    mark = pytest.mark.xfail(strict=True, reason=reason)
    return [
        pytest.param(False, id="v4"),
        pytest.param(True, id="v6", marks=mark),
    ]


def _records(body: bytes, alen: int) -> List[Tuple[str, bytes]]:
    """Decode the group records of an IGMPv3 or MLDv2 report.

    :param body: report after its 8-octet header
    :param alen: address length, 4 or 16
    :return: ``("join" | "leave", group)`` for each record
    """
    out = []
    while len(body) >= 4 + alen:
        rtype, auxlen, nsrc = struct.unpack("!BBH", body[:4])
        group = body[4 : 4 + alen]
        listening = rtype in (MODE_IS_EXCLUDE, CHANGE_TO_EXCLUDE) or (
            rtype in (MODE_IS_INCLUDE, CHANGE_TO_INCLUDE) and nsrc > 0
        )
        if rtype <= CHANGE_TO_EXCLUDE:
            out.append(("join" if listening else "leave", group))
        body = body[4 + alen + nsrc * alen + auxlen * 4 :]
    return out


def _igmp_events(frame: Frame) -> List[Tuple[str, str]]:
    """Return the membership changes an IGMP message announces.

    :param frame: captured frame
    :return: ``("join" | "leave", group)`` list
    """
    pkt = frame.payload
    if frame.etype != ETH_P_IP or len(pkt) < 20 or pkt[9] != IPPROTO_IGMP:
        return []
    msg = pkt[(pkt[0] & 0x0F) * 4 :]
    if len(msg) < 8:
        return []
    events = []
    if msg[0] in (IGMP_V1_REPORT, IGMP_V2_REPORT):
        events = [("join", msg[4:8])]
    elif msg[0] == IGMP_LEAVE:
        events = [("leave", msg[4:8])]
    elif msg[0] == IGMP_V3_REPORT:
        events = _records(msg[8:], 4)
    return [(kind, socket.inet_ntoa(group)) for kind, group in events]


def _mld_events(frame: Frame) -> List[Tuple[str, str]]:
    """Return the listener changes an MLD message announces.

    :param frame: captured frame
    :return: ``("join" | "leave", group)`` list
    """
    pkt = frame.payload
    if frame.etype != ETH_P_IPV6 or len(pkt) < 48:
        return []
    nxt, msg = pkt[6], pkt[40:]
    if nxt == IPPROTO_HOPOPTS:
        nxt, msg = msg[0], msg[(msg[1] + 1) * 8 :]
    if nxt != IPPROTO_ICMPV6 or len(msg) < 8:
        return []
    events = []
    if msg[0] == MLD_V1_REPORT and len(msg) >= 24:
        events = [("join", msg[8:24])]
    elif msg[0] == MLD_DONE and len(msg) >= 24:
        events = [("leave", msg[8:24])]
    elif msg[0] == MLD_V2_REPORT:
        events = _records(msg[8:], 16)
    return [(kind, ip6_text(group)) for kind, group in events]


def _events(cap: TapCapture, since: int = 0) -> List[Tuple[str, str]]:
    """Return the membership changes the node announced.

    :param cap: capture of the node's frames
    :param since: first frame index to look at
    :return: ``("join" | "leave", group)`` list, in capture order
    """
    out: List[Tuple[str, str]] = []
    for frame in list(cap.frames[since:]):
        out += _igmp_events(frame) + _mld_events(frame)
    return out


def _wait_event(
    cap: TapCapture, kind: str, group: str, since: int = 0
) -> bool:
    """Wait up to 5 s for the node to announce a membership change.

    :param cap: capture of the node's frames
    :param kind: ``join`` or ``leave``
    :param group: group address
    :param since: first frame index to look at
    :return: True when the announcement was captured
    """
    want = (kind, group)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if want in _events(cap, since):
            return True
        time.sleep(0.1)
    return False


def _probe_sent(cap: TapCapture, group: str, since: int) -> bool:
    """Wait up to 3 s for the node's probe datagram to a group.

    :param cap: capture of the node's frames
    :param group: destination group
    :param since: first frame index to look at
    :return: True when the datagram was captured
    """

    def match(frame: Frame) -> bool:
        pkt = frame.payload
        if frame.etype == ETH_P_IP and len(pkt) >= 29:
            return (
                pkt[9] == IPPROTO_UDP
                and socket.inet_ntoa(pkt[16:20]) == group
                and pkt[(pkt[0] & 0x0F) * 4 + 8 :][:1] == b"P"
            )
        if frame.etype == ETH_P_IPV6 and len(pkt) >= 49:
            return (
                pkt[6] == IPPROTO_UDP
                and pkt[24:40] == socket.inet_pton(socket.AF_INET6, group)
                and pkt[48:49] == b"P"
            )
        return False

    return cap.wait(match, 3, since) is not None


class McastSocket:
    """The ``nettl -G`` socket of node0 and the host socket that drives it."""

    def __init__(self, ipv6: bool, port: int) -> None:
        """Start ``nettl -G`` on node0 and open the host socket.

        :param ipv6: IPv6 instead of IPv4
        :param port: UDP port of the node socket
        """
        self.ipv6 = ipv6
        self.port = port
        self.node = NODE_IP6S[NODE] if ipv6 else NODE_IPS[NODE]
        self.running = False
        fam = socket.AF_INET6 if ipv6 else socket.AF_INET
        self._sock = socket.socket(fam, socket.SOCK_DGRAM)
        self._sock.bind((HOST_IP6 if ipv6 else HOST_IP, 0))
        if ipv6:
            self._index = socket.if_nametoindex(BRIDGE)
            self._sock.setsockopt(
                socket.IPPROTO_IPV6,
                socket.IPV6_MULTICAST_IF,
                struct.pack("@I", self._index),
            )
        else:
            self._sock.setsockopt(
                socket.IPPROTO_IP,
                socket.IP_MULTICAST_IF,
                socket.inet_aton(HOST_IP),
            )
        opts = "-6 " if ipv6 else ""
        ret = self._core().sendCommand(
            f"nettl -G {IFNAME} {opts}-p {port} -t 60 &",
            "mcast listening",
            timeout=10,
        )
        assert ret == 0, "nettl -G did not start"
        self.running = True

    @staticmethod
    def _core() -> Any:
        """Return the NTFC core handler of node0.

        :return: ``ProductCore`` for core 0
        """
        return pytest.products[NODE].core(0)

    def _dest(self, addr: str) -> Tuple[Any, ...]:
        """Return the ``sendto()`` address of the node socket.

        :param addr: node or group address
        :return: socket address
        """
        if self.ipv6 and addr.startswith("ff"):
            return (addr, self.port, 0, self._index)
        return (addr, self.port)

    def _exchange(self, addr: str, data: bytes, timeout: float) -> bytes:
        """Send a datagram to the node socket and return the answer.

        :param addr: node or group address
        :param data: datagram
        :param timeout: seconds to wait for the answer
        :return: answer, empty on timeout
        """
        self._sock.settimeout(timeout)
        self._sock.sendto(data, self._dest(addr))
        try:
            return self._sock.recv(256)
        except socket.timeout:
            return b""

    def cmd(self, text: str) -> str:
        """Run a command on the node socket.

        :param text: command, see apps/nettl/nettl_mcast.c
        :return: answer of the node, empty on timeout
        """
        return self._exchange(self.node, text.encode(), 5).decode()

    def join(self, group: str) -> str:
        """Make the node socket join a group.

        :param group: group address
        :return: ``J ok`` or ``J err <errno>``
        """
        return self.cmd(f"J{group}")

    def leave(self, group: str) -> str:
        """Make the node socket leave a group.

        :param group: group address
        :return: ``L ok`` or ``L err <errno>``
        """
        return self.cmd(f"L{group}")

    def probes(self) -> int:
        """Return the number of probes the node socket received.

        :return: probe count
        """
        found = re.fullmatch(r"C (\d+)", self.cmd("C"))
        assert found, "no probe count"
        return int(found.group(1))

    def receives(self, group: str) -> bool:
        """Send a datagram to a group and wait 1 s for the node's echo.

        :param group: destination group
        :return: True when the node socket received and echoed it
        """
        data = f"E{group} {time.monotonic()}".encode()
        return self._exchange(group, data, 1) == data

    def close(self) -> Optional[str]:
        """Stop ``nettl -G`` and close the host socket.

        :return: verdict (``PASS`` or ``FAIL``), None without a verdict
        """
        verdict = None
        if self.running:
            self._sock.settimeout(1)
            self._sock.sendto(b"Q", self._dest(self.node))
            out = self._core().readUntilPattern(VERDICT_RE, timeout=10)
            found = re.search(VERDICT_RE, str(out.output))
            verdict = found.group(1) if found else None
            self.running = False
        self._sock.close()
        return verdict


@pytest.fixture(scope="module", autouse=True)
def flooding_bridge() -> Iterator[None]:
    """Turn IGMP/MLD snooping of the host bridge off for this module."""
    cmd = ["ip", "link", "set", BRIDGE, "type", "bridge", "mcast_snooping"]
    subprocess.run(cmd + ["0"], check=True)
    yield
    subprocess.run(cmd + ["1"], check=True)


@pytest.fixture
def cap(ipv6: bool) -> Iterator[TapCapture]:
    """Capture node0's frames for the duration of the test.

    :param ipv6: the test's IP parameter
    :return: running capture
    """
    _skip_unless(ipv6)
    with TapCapture(NODE) as capture:
        yield capture


@pytest.fixture
def msock(ipv6: bool, cap: TapCapture) -> Iterator[Any]:
    """Run ``nettl -G`` on node0.

    :param ipv6: the test's IP parameter
    :param cap: capture, started before the node socket exists
    :return: :class:`McastSocket`
    """
    sock = McastSocket(ipv6, PORT)
    yield sock
    assert sock.close() == "PASS", "nettl -G failed"


def _skip_unless(ipv6: bool) -> None:
    """Skip unless the node has IGMP (IPv4) or MLD (IPv6) and two groups.

    :param ipv6: IPv6 variant
    """
    conf = pytest.products[NODE].core(0).conf
    option = "CONFIG_NET_MLD" if ipv6 else "CONFIG_NET_IGMP"
    if not conf.kv_check(option):
        pytest.skip(f"no {option}")
    groups = conf.kv_check("CONFIG_NET_MCAST_MAX_GROUPS")
    if str(groups) != str(MAX_GROUPS):
        pytest.skip(f"CONFIG_NET_MCAST_MAX_GROUPS is not {MAX_GROUPS}")


def _join_two(msock: McastSocket, ipv6: bool) -> Tuple[str, str]:
    """Make the node socket join the first two groups.

    :param msock: node socket
    :param ipv6: IPv6 variant
    :return: the two groups
    """
    first, second = GROUPS[ipv6][:2]
    assert msock.join(first) == "J ok"
    assert msock.join(second) == "J ok"
    return first, second


@pytest.mark.parametrize("ipv6", _v6_bug(MLD_REPORT_BUG))
def test_mcast_groups_join_reports(
    ipv6: bool, cap: TapCapture, msock: McastSocket
) -> None:
    """One socket joins two groups: the node reports both.

    RFC 2236, 3 (unsolicited Membership Report on a join) and RFC 3810,
    2.2 (State Change Report), quoted in the module docstring.
    """
    for group in _join_two(msock, ipv6):
        assert _wait_event(cap, "join", group), f"no report for {group}"


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mcast_groups_receive(
    ipv6: bool, cap: TapCapture, msock: McastSocket
) -> None:
    """One socket joins two groups: datagrams to both groups arrive.

    RFC 1112, 7.2 and RFC 4291, 2.8, quoted in the module docstring.
    """
    first, second = _join_two(msock, ipv6)
    for _ in range(3):
        assert msock.receives(first), f"no datagram from {first}"
        assert msock.receives(second), f"no datagram from {second}"


@pytest.mark.parametrize("ipv6", _v6_bug(IPV6_MCAST_FILTER_BUG))
def test_mcast_groups_not_joined(
    ipv6: bool, cap: TapCapture, msock: McastSocket
) -> None:
    """A datagram to a group the socket did not join does not arrive.

    RFC 1112, 7.2 and RFC 3493, 5.2, quoted in the module docstring.
    The socket has two other groups, which do arrive.
    """
    first, second = _join_two(msock, ipv6)
    assert msock.receives(first) and msock.receives(second)
    assert not msock.receives(GROUPS[ipv6][2]), "datagram of another group"


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mcast_groups_leave_one_report(
    ipv6: bool, cap: TapCapture, msock: McastSocket
) -> None:
    """Leaving one of two groups announces the leave of that group only.

    RFC 2236, 3 (Leave Group) and RFC 3810, 2.2 (State Change Report),
    quoted in the module docstring.  The joins are 3 s old, so their
    reports are no longer repeated.
    """
    first, second = _join_two(msock, ipv6)
    time.sleep(3)
    mark = cap.mark()
    assert msock.leave(first) == "L ok"
    assert _wait_event(cap, "leave", first, mark), f"no leave of {first}"
    time.sleep(2)
    left = {group for kind, group in _events(cap, mark) if kind == "leave"}
    assert len(left) == 1, f"left {left}"


@pytest.mark.parametrize("ipv6", _v6_bug(IPV6_MCAST_FILTER_BUG))
def test_mcast_groups_leave_one_receive(
    ipv6: bool, cap: TapCapture, msock: McastSocket
) -> None:
    """After leaving one of two groups only the other one still arrives.

    RFC 1112, 7.2 and RFC 3493, 5.2, quoted in the module docstring.
    """
    first, second = _join_two(msock, ipv6)
    assert msock.receives(first) and msock.receives(second)
    assert msock.leave(first) == "L ok"
    for _ in range(3):
        assert not msock.receives(first), f"datagram from {first}"
        assert msock.receives(second), f"no datagram from {second}"


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mcast_groups_limit(
    ipv6: bool, cap: TapCapture, msock: McastSocket
) -> None:
    """A join beyond CONFIG_NET_MCAST_MAX_GROUPS fails with ENOBUFS.

    The socket keeps its two groups, and a group can be joined again
    after one was left.
    """
    first, second = _join_two(msock, ipv6)
    third = GROUPS[ipv6][2]
    assert msock.join(third) == f"J err {ENOBUFS}"
    assert msock.receives(first) and msock.receives(second)
    assert msock.leave(first) == "L ok"
    assert msock.join(third) == "J ok"
    assert msock.receives(third), "no datagram of the third group"


@pytest.mark.parametrize("ipv6", _v6_bug(MLD_LEAVE_ERRNO_BUG))
def test_mcast_leave_not_member(
    ipv6: bool, cap: TapCapture, msock: McastSocket
) -> None:
    """Leaving a group that was never joined fails with EADDRNOTAVAIL.

    The group the socket did join still arrives.
    """
    first = GROUPS[ipv6][0]
    assert msock.join(first) == "J ok"
    assert msock.leave(GROUPS[ipv6][3]) == f"L err {EADDRNOTAVAIL}"
    assert msock.receives(first), f"no datagram from {first}"


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mcast_loop_default(
    ipv6: bool, cap: TapCapture, msock: McastSocket
) -> None:
    """A member socket receives the datagram it sends to its group.

    RFC 1112, 6.2 and RFC 3493, 5.2, quoted in the module docstring;
    the socket never set the loop option.
    """
    group = GROUPS[ipv6][0]
    assert msock.join(group) == "J ok"
    mark = cap.mark()
    assert msock.cmd(f"S{group}") == "S ok"
    assert _probe_sent(cap, group, mark), "datagram not sent to the link"
    time.sleep(1)
    assert msock.probes() == 1


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mcast_loop_disabled(
    ipv6: bool, cap: TapCapture, msock: McastSocket
) -> None:
    """With the loop option 0 the sender does not receive its datagram.

    RFC 1112, 6.2 ("unless inhibited by the sender") and RFC 3493, 5.2,
    quoted in the module docstring.  The datagram still goes out to the
    link, and with the option back at 1 it is looped back again.
    """
    group = GROUPS[ipv6][0]
    assert msock.join(group) == "J ok"
    assert msock.cmd("O0") == "O ok"
    mark = cap.mark()
    assert msock.cmd(f"S{group}") == "S ok"
    assert _probe_sent(cap, group, mark), "datagram not sent to the link"
    time.sleep(1)
    assert msock.probes() == 0
    assert msock.cmd("O1") == "O ok"
    assert msock.cmd(f"S{group}") == "S ok"
    time.sleep(1)
    assert msock.probes() == 1
