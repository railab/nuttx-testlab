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

"""IEEE 802.1Q VLAN interfaces of node0 on the ip-pair bridge.

Node0 creates ``eth0.<vid>`` with the nsh command ``vconfig add
iface-name vlan-id [pcp [rx-type [rx-priority]]]``; the host has a VLAN
interface with the same VID on ``tl-br0``.  The frames of the node are
read from ``tl-tap0``.

IEEE Std 802.1Q, 9.3 to 9.6 (tag format, not quoted here): a tagged
frame carries the Tag Protocol Identifier 0x8100 and the Tag Control
Information after the source address; the TCI is the Priority Code
Point (3 bits), the Drop Eligible Indicator (1 bit) and the VLAN
Identifier (12 bits).  A frame belongs to the VLAN its VID names, an
untagged frame to none of the VLAN interfaces.

The VLAN interface keeps the MTU of ``eth0`` (1500), drivers/net/vlan.c
vlan_register(): "Copy MTU from the real device".  The largest ICMP
echo and UDP payload of one IP packet is then 1472 octets, in a tagged
frame of 1518 octets.
"""

import re
import socket
import struct
import subprocess
import time
from typing import Any, Iterator, List

import pytest
from _host_services import UdpEchoServer
from _net_common import host_udp_echo_check, nettl_client, nettl_server
from _net_frames import (
    ETH_P_ARP,
    ETH_P_IP,
    IPPROTO_ICMP,
    IPPROTO_UDP,
    NODE_MACS,
    Frame,
    TapCapture,
    eth,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_VLAN", "CONFIG_NET_UDP"),
]

BRIDGE = "tl-br0"
NODE = 0
MTU = 1500
MAX_PAYLOAD = MTU - 20 - 8  # IPv4 and ICMP or UDP header
NETTL_HDR = 4  # nettl UDP sequence number

VID = 42
HOST_VLAN_IP = "10.43.0.1"
NODE_VLAN_IP = "10.43.0.10"

PCP_VID = 43
PCP = 5
HOST_PCP_IP = "10.44.0.1"
NODE_PCP_IP = "10.44.0.10"

#: VLAN of node0 without a host interface, and a VID nothing uses.
QUIET_VID = 44
UNUSED_VID = 45
QUIET_PEER_IP = "10.45.0.1"
QUIET_NODE_IP = "10.45.0.10"
QUIET_PEER_MAC = bytes.fromhex("02005e00002d")
BROADCAST_MAC = b"\xff" * 6
ARP_COUNT = 10

_RX_RE = re.compile(r"RX: Received[^\r\n]*[\r\n]+\s+([0-9a-fA-F]{8}) ")


def _core() -> Any:
    """Return the NTFC core handler of node0.

    :return: ``ProductCore`` for core 0
    """
    return pytest.products[NODE].core(0)


def _sh(cmd: str, timeout: int = 30) -> str:
    """Run an nsh command on node0 and return its output.

    :param cmd: nsh command line
    :param timeout: seconds to wait for the next prompt
    :return: command output
    """
    ret = _core().sendCommandReadUntilPattern(
        cmd, pattern=r"nsh> ", timeout=timeout
    )
    return str(ret.output)


def _run(*args: str) -> None:
    """Run a host command.

    :param args: command and arguments
    """
    subprocess.run(args, check=True, capture_output=True)


def _host_vlan(vid: int, addr: str) -> str:
    """Create a host VLAN interface on the bridge.

    :param vid: VLAN Identifier
    :param addr: host address on the VLAN (/24)
    :return: interface name
    """
    name = f"tl-vlan{vid}"
    subprocess.run(["ip", "link", "del", name], capture_output=True)
    link = ["ip", "link", "add", "link", BRIDGE, "name", name]
    _run(*link, "type", "vlan", "id", str(vid))
    _run("sysctl", "-qw", f"net.ipv6.conf.{name}.disable_ipv6=1")
    _run("ip", "addr", "add", f"{addr}/24", "brd", "+", "dev", name)
    _run("ip", "link", "set", name, "up")
    return name


def _node_vlan(vid: int, addr: str, pcp: str = "") -> str:
    """Create a VLAN interface on node0's eth0.

    :param vid: VLAN Identifier
    :param addr: node address on the VLAN (/24)
    :param pcp: Priority Code Point argument of vconfig, default none
    :return: interface name
    """
    name = f"eth0.{vid}"
    out = _sh(f"vconfig add eth0 {vid} {pcp}".rstrip())
    assert "Failed" not in out and "nsh:" not in out, out
    _sh(f"ifconfig {name} {addr} netmask 255.255.255.0")
    _sh(f"ifup {name}")
    out = _sh(f"ifconfig {name}")
    assert addr in out, out
    return name


def _node_vlan_remove(name: str) -> None:
    """Remove a VLAN interface of node0.

    :param name: interface name
    """
    _sh(f"ifdown {name}")
    _sh(f"vconfig rem {name}")


@pytest.fixture(scope="module")
def vlan() -> Iterator[None]:
    """VLAN 42 between node0 and the host for the tests of this module."""
    host = _host_vlan(VID, HOST_VLAN_IP)
    name = _node_vlan(VID, NODE_VLAN_IP)
    yield
    _node_vlan_remove(name)
    subprocess.run(["ip", "link", "del", host], check=False)


@pytest.fixture
def cap() -> Iterator[TapCapture]:
    """Capture node0's frames for the duration of the test.

    :return: running capture
    """
    with TapCapture(NODE) as capture:
        yield capture


def _host_ping(addr: str, size: int) -> bool:
    """Ping from the host with DF set and require 0% loss.

    :param addr: destination
    :param size: ICMP data size
    :return: True if 5 of 5 echo requests were answered
    """
    cmd = ["ping", "-n", "-q", "-c", "5", "-i", "0.2", "-W", "2"]
    cmd += ["-M", "do", "-s", str(size), addr]
    ret = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return " 0% packet loss" in ret.stdout


def _node_ping(addr: str, size: int) -> bool:
    """Ping from node0 and require 0% loss.

    :param addr: destination
    :param size: ICMP data size
    :return: True if 5 of 5 echo requests were answered
    """
    ret = _core().sendCommand(
        f"ping -c 5 -s {size} {addr}", " 0% packet loss", timeout=30
    )
    return bool(ret == 0)


def _ipv4_from(cap: TapCapture, src: str, proto: int) -> List[Frame]:
    """Return node0's IPv4 frames of one source address and protocol.

    :param cap: capture
    :param src: IPv4 source address
    :param proto: IPv4 protocol
    :return: frames in capture order
    """
    return [
        frame
        for frame in list(cap.frames)
        if frame.etype == ETH_P_IP
        and len(frame.payload) >= 20
        and frame.payload[9] == proto
        and socket.inet_ntoa(frame.payload[12:16]) == src
    ]


def _full_size(frame: Frame) -> bool:
    """Check the IPv4 Total Length of a frame against the MTU.

    :param frame: IPv4 frame
    :return: True when the packet fills the MTU
    """
    return bool(struct.unpack("!H", frame.payload[2:4])[0] == MTU)


def _assert_tagged(frames: List[Frame], vid: int, pcp: int) -> None:
    """Require full-size frames, all with the 802.1Q tag of a VLAN.

    :param frames: node0's frames
    :param vid: expected VLAN Identifier
    :param pcp: expected Priority Code Point
    """
    assert len(frames) >= 5, f"{len(frames)} frames"
    tags = {(frame.vid, frame.pcp) for frame in frames}
    assert tags == {(vid, pcp)}, f"(VID, PCP) of the frames: {tags}"
    assert all(_full_size(frame) for frame in frames), "short packet"


def test_vlan_ping_host_to_node(vlan: None, cap: TapCapture) -> None:
    """Host pings node0's VLAN address with the largest payload.

    The echo replies of the node carry VID 42 and PCP 0 (vconfig
    without a pcp argument) and fill the MTU.
    """
    assert _host_ping(NODE_VLAN_IP, MAX_PAYLOAD), "ping loss"
    _assert_tagged(_ipv4_from(cap, NODE_VLAN_IP, IPPROTO_ICMP), VID, 0)


@pytest.mark.cmd_check("ping_main")
def test_vlan_ping_node_to_host(vlan: None, cap: TapCapture) -> None:
    """Node0 pings the host's VLAN address with the largest payload.

    The echo requests of the node carry VID 42 and PCP 0 and fill the
    MTU.
    """
    assert _node_ping(HOST_VLAN_IP, MAX_PAYLOAD), "ping loss"
    _assert_tagged(_ipv4_from(cap, NODE_VLAN_IP, IPPROTO_ICMP), VID, 0)


@pytest.mark.cmd_check("nettl_main")
def test_vlan_udp_host_to_node(vlan: None, cap: TapCapture) -> None:
    """Host UDP client to nettl on node0 over the VLAN, largest payload.

    50 datagrams of 1472 octets are echoed intact; the echoes carry
    VID 42 and fill the MTU.
    """
    nettl_server(NODE, True, 5250, NODE_VLAN_IP)
    assert host_udp_echo_check(
        NODE_VLAN_IP, 5250, 50, length=MAX_PAYLOAD - NETTL_HDR
    )
    _assert_tagged(_ipv4_from(cap, NODE_VLAN_IP, IPPROTO_UDP), VID, 0)


@pytest.mark.cmd_check("nettl_main")
def test_vlan_udp_node_to_host(vlan: None, cap: TapCapture) -> None:
    """Node0 UDP client to a host echo server over the VLAN.

    50 datagrams of 1472 octets come back intact (``nettl: PASS``);
    the datagrams of the node carry VID 42 and fill the MTU.
    """
    with UdpEchoServer(HOST_VLAN_IP, 5251):
        verdict = nettl_client(
            NODE,
            HOST_VLAN_IP,
            True,
            5251,
            50,
            length=MAX_PAYLOAD - NETTL_HDR,
        )
    assert verdict.startswith("nettl: PASS"), verdict
    frames = [
        frame
        for frame in _ipv4_from(cap, NODE_VLAN_IP, IPPROTO_UDP)
        if _full_size(frame)
    ]
    _assert_tagged(frames, VID, 0)


@pytest.mark.cmd_check("ping_main")
def test_vlan_pcp(vlan: None, cap: TapCapture) -> None:
    """A VLAN created with a PCP sends every frame with that PCP.

    ``vconfig add eth0 43 5``: node0 pings the host over VLAN 43 with
    the largest payload; every frame of the node on VID 43 has PCP 5.
    """
    host = _host_vlan(PCP_VID, HOST_PCP_IP)
    name = _node_vlan(PCP_VID, NODE_PCP_IP, str(PCP))
    try:
        assert _node_ping(HOST_PCP_IP, MAX_PAYLOAD), "ping loss"
    finally:
        _node_vlan_remove(name)
        subprocess.run(["ip", "link", "del", host], check=False)
    _assert_tagged(_ipv4_from(cap, NODE_PCP_IP, IPPROTO_ICMP), PCP_VID, PCP)
    pcps = {frame.pcp for frame in cap.frames if frame.vid == PCP_VID}
    assert pcps == {PCP}, f"PCP of the VID {PCP_VID} frames: {pcps}"


def _rx_frames(name: str) -> int:
    """Return the received frame count of an interface of node0.

    :param name: interface name
    :return: ``RX: Received`` of ``ifconfig``
    """
    out = _sh(f"ifconfig {name}")
    found = _RX_RE.search(out)
    assert found, out
    return int(found.group(1), 16)


def _arp_request(tci: Any) -> bytes:
    """Build a broadcast ARP request for the quiet VLAN address of node0.

    :param tci: Tag Control Information, None for an untagged frame
    :return: frame, padded to the minimum frame size
    """
    arp = struct.pack(
        "!HHBBH6s4s6s4s",
        1,
        ETH_P_IP,
        6,
        4,
        1,
        QUIET_PEER_MAC,
        socket.inet_aton(QUIET_PEER_IP),
        bytes(6),
        socket.inet_aton(QUIET_NODE_IP),
    )
    return eth(BROADCAST_MAC, QUIET_PEER_MAC, ETH_P_ARP, arp + bytes(18), tci)


def _arp_replies(cap: TapCapture) -> List[Frame]:
    """Return node0's ARP replies for its quiet VLAN address.

    :param cap: capture
    :return: frames in capture order
    """
    return [
        frame
        for frame in list(cap.frames)
        if frame.etype == ETH_P_ARP
        and frame.src == NODE_MACS[NODE]
        and len(frame.payload) >= 28
        and frame.payload[6:8] == b"\x00\x02"
        and socket.inet_ntoa(frame.payload[14:18]) == QUIET_NODE_IP
    ]


def _send_requests(cap: TapCapture, tci: Any) -> None:
    """Send the ARP requests to node0 and give it 1 s to handle them.

    :param cap: capture
    :param tci: Tag Control Information, None for untagged frames
    """
    for _ in range(ARP_COUNT):
        cap.send(_arp_request(tci))
        time.sleep(0.02)
    time.sleep(1)


@pytest.mark.dep_config("CONFIG_NETDEV_STATISTICS")
def test_vlan_isolation(vlan: None, cap: TapCapture) -> None:
    """Only frames tagged with its VID reach a VLAN interface.

    ``eth0.44`` of node0 has no peer.  Ten broadcast ARP requests for
    its address are sent to the node untagged, ten with VID 45 (no such
    VLAN) and ten with VID 42 (another VLAN of the node): the received
    frame count of ``eth0.44`` does not change and the node sends
    nothing with VID 44.  Ten requests with VID 44 then raise the count
    by ten and are all answered with VID 44.
    """
    name = _node_vlan(QUIET_VID, QUIET_NODE_IP)
    try:
        before = _rx_frames(name)
        for tci in (None, UNUSED_VID, VID):
            _send_requests(cap, tci)
        leaked = _rx_frames(name) - before
        sent = [frame for frame in cap.frames if frame.vid == QUIET_VID]
        _send_requests(cap, QUIET_VID)
        counted = _rx_frames(name) - before - leaked
    finally:
        _node_vlan_remove(name)
    assert leaked == 0, f"{leaked} frames of other VLANs received"
    assert not sent, f"{len(sent)} frames sent with VID {QUIET_VID}"
    assert counted == ARP_COUNT, f"{counted} of {ARP_COUNT} frames counted"
    replies = _arp_replies(cap)
    assert len(replies) == ARP_COUNT, f"{len(replies)} ARP replies"
    assert {frame.vid for frame in replies} == {QUIET_VID}
