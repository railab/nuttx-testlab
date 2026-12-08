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

"""IPv6 stateless address autoconfiguration of one node.

The node (``CONFIG_NET_ICMPv6_AUTOCONF``) autoconfigures ``eth0`` when it
boots.  Each scenario reboots the node while the host records its
frames on ``tl-tap0`` and, depending on the scenario, plays a router
(Router Advertisement for each Router Solicitation) or a node that
already owns the tentative link-local address (Neighbor Advertisement
for the Duplicate Address Detection probe).  The host kernel takes no
part: the router and the address owner exist only as raw frames.
"""

import ipaddress
import re
import struct
import time
from typing import Any, Iterator, List, NamedTuple, Optional

import pytest
from _net_frames import (
    ETH_P_IPV6,
    IPPROTO_ICMPV6,
    NODE_MACS,
    Frame,
    TapCapture,
    eth,
    icmpv6,
    ip6,
    ip6_text,
    ipv6,
    mcast_mac6,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_ICMPv6_AUTOCONF"),
]

NODE = 0
IFNAME = "eth0"

ND_RS = 133
ND_RA = 134
ND_NS = 135
ND_NA = 136
ECHO_REQUEST = 128
OPT_SLLA = 1
OPT_TLLA = 2
OPT_PREFIX = 3
OPT_RDNSS = 25
NA_SOLICITED = 0x40000000
NA_OVERRIDE = 0x20000000

UNSPECIFIED = "::"
ALL_NODES = "ff02::1"

#: Router that exists only in the frames of the host.
ROUTER_MAC = bytes.fromhex("02005e0000fe")
ROUTER_LL = "fe80::fe"
PREFIX = "fd00:42:0:1::"
PREFIX_LEN = 64
#: Not on the advertised prefix, so reached through the default router.
OFF_LINK = "fd00:99::1"
RDNSS = "fd00:53::53"

#: Node that already owns the tentative address of the node under test.
OWNER_MAC = bytes.fromhex("02005e0000dd")

_INET6_RE = re.compile(r"inet6 addr: ?([0-9a-fA-F:]+)/(\d+)")

DAD_NS_SLLA_BUG = (
    "net/icmpv6/icmpv6_solicit.c:118: icmpv6_solicit() adds the Source "
    "Link-Layer Address option to every Neighbor Solicitation, also to "
    "the Duplicate Address Detection probe sent from the unspecified "
    "address"
)

DAD_NA_BUG = (
    "net/icmpv6/icmpv6_input.c:349: icmpv6_input() drops a Neighbor "
    "Advertisement whose destination is not an address of the device; "
    "the advertisement for a Duplicate Address Detection probe goes to "
    "the all-nodes address (RFC 4861, 7.2.4), so icmpv6_autoconfig() "
    "never sees the conflict and assigns the address"
)


class Nd(NamedTuple):
    """One ICMPv6 message of the node."""

    time: float  #: capture time
    eth_dst: bytes  #: destination MAC
    src: str  #: IPv6 source
    dst: str  #: IPv6 destination
    hops: int  #: Hop Limit
    kind: int  #: ICMPv6 type
    body: bytes  #: ICMPv6 message

    @property
    def target(self) -> str:
        """Return the Target Address of an NS or NA."""
        return ip6_text(self.body[8:24])

    def options(self) -> List[int]:
        """Return the types of the options of an RS, NS or NA."""
        opts = self.body[8:] if self.kind == ND_RS else self.body[24:]
        types = []
        while len(opts) >= 8 and opts[1] > 0:
            types.append(opts[0])
            opts = opts[opts[1] * 8 :]
        return types


def _nd(frame: Frame) -> Optional[Nd]:
    """Decode an ICMPv6 message without extension headers.

    :param frame: captured frame
    :return: the message, None for any other frame
    """
    pkt = frame.payload
    if frame.etype != ETH_P_IPV6 or len(pkt) < 48:
        return None
    if pkt[6] != IPPROTO_ICMPV6:
        return None
    return Nd(
        frame.time,
        frame.dst,
        ip6_text(pkt[8:24]),
        ip6_text(pkt[24:40]),
        pkt[7],
        pkt[40],
        pkt[40:],
    )


def _messages(frames: List[Frame], kind: int) -> List[Nd]:
    """Return the node's ICMPv6 messages of one type.

    :param frames: captured frames
    :param kind: ICMPv6 type
    :return: messages in capture order
    """
    found = [_nd(frame) for frame in frames]
    return [msg for msg in found if msg is not None and msg.kind == kind]


def _dump(frames: List[Frame]) -> str:
    """Describe the node's ICMPv6 messages for an assertion message.

    :param frames: captured frames
    :return: one line per message
    """
    lines = []
    start = frames[0].time if frames else 0.0
    for frame in frames:
        msg = _nd(frame)
        if msg is not None:
            lines.append(
                f"{msg.time - start:7.3f} type {msg.kind} "
                f"{msg.src} > {msg.dst} hops {msg.hops}"
            )
    return "\n".join(lines)


def _solicited_node(addr: str) -> str:
    """Return the solicited-node multicast address of an address.

    :param addr: unicast IPv6 address
    :return: ``ff02::1:ffXX:XXXX`` (RFC 4291, 2.7.1)
    """
    return ip6_text(ip6("ff02::1:ff00:0")[:13] + ip6(addr)[13:])


def _ra(rdnss: bool) -> bytes:
    """Build the Router Advertisement of the host router.

    :param rdnss: add a Recursive DNS Server option (RFC 8106, 5.1)
    :return: frame for all nodes
    """
    body = struct.pack("!BBHBBHII", ND_RA, 0, 0, 64, 0, 1800, 0, 0)
    body += struct.pack("!BB6s", OPT_SLLA, 1, ROUTER_MAC)
    body += struct.pack(
        "!BBBBIII16s",
        OPT_PREFIX,
        4,
        PREFIX_LEN,
        0xC0,  # on-link, autonomous address-configuration
        86400,
        14400,
        0,
        ip6(PREFIX),
    )
    if rdnss:
        body += struct.pack("!BBHI16s", OPT_RDNSS, 3, 0, 1800, ip6(RDNSS))
    pkt = ipv6(
        ROUTER_LL,
        ALL_NODES,
        IPPROTO_ICMPV6,
        icmpv6(ROUTER_LL, ALL_NODES, body),
        255,
    )
    return eth(mcast_mac6(ALL_NODES), ROUTER_MAC, ETH_P_IPV6, pkt)


def _na(src_mac: bytes, src: str, dst: str, target: str, flags: int) -> bytes:
    """Build a Neighbor Advertisement with a Target Link-Layer option.

    :param src_mac: MAC of the advertising node
    :param src: IPv6 source
    :param dst: IPv6 destination
    :param target: Target Address
    :param flags: Router, Solicited and Override flags
    :return: frame
    """
    body = struct.pack("!BBHI16s", ND_NA, 0, 0, flags, ip6(target))
    body += struct.pack("!BB6s", OPT_TLLA, 1, src_mac)
    pkt = ipv6(src, dst, IPPROTO_ICMPV6, icmpv6(src, dst, body), 255)
    dst_mac = mcast_mac6(dst) if dst.startswith("ff") else NODE_MACS[NODE]
    return eth(dst_mac, src_mac, ETH_P_IPV6, pkt)


def _ns(target: str) -> bytes:
    """Build a Neighbor Solicitation of the host router for an address.

    :param target: Target Address
    :return: frame for the solicited-node address of the target
    """
    dst = _solicited_node(target)
    body = struct.pack("!BBHI16s", ND_NS, 0, 0, 0, ip6(target))
    body += struct.pack("!BB6s", OPT_SLLA, 1, ROUTER_MAC)
    pkt = ipv6(
        ROUTER_LL, dst, IPPROTO_ICMPV6, icmpv6(ROUTER_LL, dst, body), 255
    )
    return eth(mcast_mac6(dst), ROUTER_MAC, ETH_P_IPV6, pkt)


class Link:
    """What the host does on the link while the node autoconfigures."""

    def __init__(
        self, router: bool = False, rdnss: bool = False, owner: bool = False
    ) -> None:
        """Select the host's roles.

        :param router: answer Router Solicitations with an RA
        :param rdnss: put a Recursive DNS Server option in the RA
        :param owner: answer Duplicate Address Detection probes
        """
        self.router = router
        self.rdnss = rdnss
        self.owner = owner
        self.ra_times: List[float] = []
        self.na_times: List[float] = []

    def __call__(self, frame: Frame) -> List[bytes]:
        """Answer one frame of the node.

        :param frame: frame of the node
        :return: frames to send to the node
        """
        msg = _nd(frame)
        if msg is None:
            return []
        if msg.kind == ND_RS and self.router:
            self.ra_times.append(frame.time)
            return [_ra(self.rdnss)]
        if msg.kind != ND_NS:
            return []
        if msg.src == UNSPECIFIED and self.owner:
            self.na_times.append(frame.time)
            return [
                _na(OWNER_MAC, msg.target, ALL_NODES, msg.target, NA_OVERRIDE)
            ]
        if msg.target == ROUTER_LL and self.router:
            flags = NA_SOLICITED | NA_OVERRIDE | 0x80000000
            return [_na(ROUTER_MAC, ROUTER_LL, msg.src, ROUTER_LL, flags)]
        return []


class Boot(NamedTuple):
    """A boot of the node on the host's link."""

    cap: TapCapture  #: capture, still running
    link: Link  #: the host's roles

    @property
    def frames(self) -> List[Frame]:
        """Return the frames of the node since it booted."""
        return list(self.cap.frames)

    def tentative(self) -> str:
        """Return the link-local address the node probed for duplicates."""
        probes = [
            msg
            for msg in _messages(self.frames, ND_NS)
            if msg.src == UNSPECIFIED
        ]
        assert (
            probes
        ), f"no Neighbor Solicitation from ::\n{_dump(self.frames)}"
        return probes[0].target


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


def _addresses() -> List[ipaddress.IPv6Address]:
    """Return the IPv6 addresses of the node's eth0.

    :return: addresses ``ifconfig`` shows
    """
    out = _sh(f"ifconfig {IFNAME}")
    return [ipaddress.IPv6Address(addr) for addr, _ in _INET6_RE.findall(out)]


def _boot(link: Link, quiet: float) -> Boot:
    """Reboot the node and record its autoconfiguration.

    :param link: the host's roles
    :param quiet: return after the node sent no Router or Neighbor
     Solicitation for this many seconds
    :return: the boot, its capture still running
    """
    cap = TapCapture(NODE, link)
    try:
        assert pytest.products[NODE].reboot(), "reboot failed"
        booted = time.monotonic()
        while True:
            sent = _messages(cap.frames, ND_RS) + _messages(cap.frames, ND_NS)
            last = max([msg.time for msg in sent] + [booted])
            if time.monotonic() - last >= quiet:
                break
            time.sleep(0.2)
    except BaseException:
        cap.close()
        raise
    return Boot(cap, link)


class Scenes:
    """The boot the node is in: one scenario at a time.

    The host's roles of a scenario end when the next scenario starts,
    so the router of one boot never answers the node of another.
    """

    name: Optional[str] = None
    boot: Optional[Boot] = None

    @classmethod
    def enter(cls, name: str, link: Link, quiet: float) -> Boot:
        """Return the boot of a scenario, rebooting the node to enter it.

        :param name: scenario name
        :param link: the host's roles in the scenario
        :param quiet: see :func:`_boot`
        :return: the boot
        """
        if cls.name != name or cls.boot is None:
            cls.leave()
            cls.boot = _boot(link, quiet)
            cls.name = name
        return cls.boot

    @classmethod
    def leave(cls) -> None:
        """End the current scenario: the host leaves the link."""
        if cls.boot is not None:
            cls.boot.cap.close()
        cls.name = None
        cls.boot = None


@pytest.fixture(scope="module", autouse=True)
def scenes() -> Iterator[None]:
    """End the last scenario and boot the node once more, alone."""
    yield
    Scenes.leave()
    assert pytest.products[NODE].reboot(), "reboot failed"


@pytest.fixture
def alone() -> Boot:
    """Boot the node on a link without a router.

    The capture ends after 10 s without a solicitation.

    :return: the boot
    """
    return Scenes.enter("alone", Link(), 10)


@pytest.fixture
def routed() -> Boot:
    """Boot the node on a link with the host router.

    :return: the boot
    """
    return Scenes.enter("routed", Link(router=True, rdnss=True), 10)


@pytest.fixture
def duplicate() -> Boot:
    """Boot the node on a link where its link-local address is taken.

    :return: the boot
    """
    return Scenes.enter("duplicate", Link(owner=True), 5)


def _advertises(boot: Boot, address: str) -> bool:
    """Solicit an address as the host router and wait 3 s for the answer.

    :param boot: current boot
    :param address: Target Address of the Neighbor Solicitation
    :return: True when the node sent a Neighbor Advertisement for it
    """
    mark = boot.cap.mark()
    boot.cap.send(_ns(address))

    def advertised(frame: Frame) -> bool:
        msg = _nd(frame)
        return msg is not None and msg.kind == ND_NA and msg.target == address

    return boot.cap.wait(advertised, 3, mark) is not None


def test_autoconf_dad_single_probe(alone: Boot) -> None:
    """The node sends one Neighbor Solicitation for its tentative address.

    RFC 4862, 5.1: "DupAddrDetectTransmits  The number of consecutive
    Neighbor Solicitation messages sent while performing Duplicate
    Address Detection on a tentative address. ... A value of one
    indicates a single transmission with no follow-up retransmissions.
    Default: 1".  The probed address is link-local.
    https://www.rfc-editor.org/rfc/rfc4862#section-5.1
    """
    target = alone.tentative()
    assert ipaddress.IPv6Address(target).is_link_local, target
    probes = [
        msg for msg in _messages(alone.frames, ND_NS) if msg.src == UNSPECIFIED
    ]
    assert len(probes) == 1, _dump(alone.frames)


def test_autoconf_dad_probe_format(alone: Boot) -> None:
    """The Duplicate Address Detection probe has the required fields.

    RFC 4862, 5.4.2: "The solicitation's Target Address is set to the
    address being checked, the IP source is set to the unspecified
    address, and the IP destination is set to the solicited-node
    multicast address of the target address."
    RFC 4861, 7.1.1 (valid solicitation): "The IP Hop Limit field has a
    value of 255".
    https://www.rfc-editor.org/rfc/rfc4862#section-5.4.2
    """
    target = alone.tentative()
    probe = [
        msg for msg in _messages(alone.frames, ND_NS) if msg.src == UNSPECIFIED
    ][0]
    assert probe.dst == _solicited_node(target), probe.dst
    assert probe.eth_dst == mcast_mac6(probe.dst), probe.eth_dst.hex()
    assert probe.hops == 255


@pytest.mark.xfail(strict=True, reason=DAD_NS_SLLA_BUG)
def test_autoconf_dad_probe_no_slla(alone: Boot) -> None:
    """The probe carries no Source Link-Layer Address option.

    RFC 4861, 4.3: "Source link-layer address  The link-layer address
    for the sender.  MUST NOT be included when the source IP address is
    the unspecified address."
    https://www.rfc-editor.org/rfc/rfc4861#section-4.3
    """
    probe = [
        msg for msg in _messages(alone.frames, ND_NS) if msg.src == UNSPECIFIED
    ][0]
    assert OPT_SLLA not in probe.options(), probe.options()


def test_autoconf_rs_stops_after_ra(routed: Boot) -> None:
    """The node sends no Router Solicitation after the router answered.

    RFC 4861, 6.3.7: "Once the host sends a Router Solicitation, and
    receives a valid Router Advertisement with a non-zero Router
    Lifetime, the host MUST desist from sending additional
    solicitations on that interface".  The capture covers 10 s after
    the advertisement.
    https://www.rfc-editor.org/rfc/rfc4861#section-6.3.7
    """
    times = [msg.time for msg in _messages(routed.frames, ND_RS)]
    assert times and routed.link.ra_times, _dump(routed.frames)
    answered = routed.link.ra_times[0]
    late = [when - answered for when in times if when > answered]
    assert not late, f"Router Solicitations {late} s after the RA"


def test_autoconf_prefix_address(routed: Boot) -> None:
    """The node forms an address from the advertised prefix.

    RFC 4862, 5.5.3 d): "form an address (and add it to the list) by
    combining the advertised prefix with an interface identifier of the
    link".  The interface identifier is the one of the node's
    link-local address.  ``ifconfig`` shows the address and the node
    answers a Neighbor Solicitation for it.
    https://www.rfc-editor.org/rfc/rfc4862#section-5.5.3
    """
    identifier = ip6(routed.tentative())[8:]
    address = ip6_text(ip6(PREFIX)[:8] + identifier)
    addresses = _addresses()
    assert ipaddress.IPv6Address(address) in addresses, addresses
    assert _advertises(routed, address), f"no NA for {address}"


def test_autoconf_link_local_kept(routed: Boot) -> None:
    """The node keeps its link-local address next to the formed address.

    RFC 4291, 2.8: "A host is required to recognize the following
    addresses as identifying itself: ... Its required Link-Local
    address for each interface."  After the Router Advertisement the
    node still answers a Neighbor Solicitation for the link-local
    address it probed at boot.
    https://www.rfc-editor.org/rfc/rfc4291#section-2.8
    """
    address = routed.tentative()
    assert _advertises(routed, address), f"no NA for {address}"


@pytest.mark.cmd_check("ping6_main")
def test_autoconf_default_router(routed: Boot) -> None:
    """The node sends off-link packets to the advertising router.

    RFC 4861, 6.3.4: "If the address is not already present in the
    host's Default Router List, and the advertisement's Router Lifetime
    is non-zero, create a new entry in the list".  An echo request for
    an address outside the advertised prefix goes to the router's MAC.
    https://www.rfc-editor.org/rfc/rfc4861#section-6.3.4
    """
    mark = routed.cap.mark()
    _sh(f"ping6 -c 1 {OFF_LINK}")

    def echo(frame: Frame) -> bool:
        msg = _nd(frame)
        return (
            msg is not None
            and msg.kind == ECHO_REQUEST
            and msg.dst == OFF_LINK
        )

    request = routed.cap.wait(echo, 5, mark)
    assert request, f"no echo request for {OFF_LINK}"
    assert request.dst == ROUTER_MAC, request.dst.hex()


def _owned(frames: List[Frame], address: str, since: float) -> List[Nd]:
    """Return the node's messages that use an address as their own.

    :param frames: captured frames
    :param address: IPv6 address
    :param since: capture time to start at
    :return: messages sent from the address or advertising it
    """
    found = [_nd(frame) for frame in frames]
    return [
        msg
        for msg in found
        if msg is not None
        and msg.time > since
        and (
            msg.src == address or (msg.kind == ND_NA and msg.target == address)
        )
    ]


@pytest.mark.xfail(strict=True, reason=DAD_NA_BUG)
def test_autoconf_dad_conflict(duplicate: Boot) -> None:
    """A tentative address another node advertises is not assigned.

    RFC 4862, 5.4.4: "If the target address is tentative, the tentative
    address is not unique." and 5.4.5: "A tentative address that is
    determined to be a duplicate as described above MUST NOT be
    assigned to an interface".  The host answers the node's probe as
    RFC 4861, 7.2.4 requires: "If the source of the solicitation is the
    unspecified address, the node MUST set the Solicited flag to zero
    and multicast the advertisement to the all-nodes address."
    ``ifconfig`` does not show the address, the node sends nothing from
    it and does not answer a Neighbor Solicitation for it.
    https://www.rfc-editor.org/rfc/rfc4862#section-5.4.5
    """
    address = duplicate.tentative()
    assert duplicate.link.na_times, "probe not answered"
    answered = _advertises(duplicate, address)
    addresses = _addresses()
    assert ipaddress.IPv6Address(address) not in addresses, addresses
    assert not answered, f"NA for {address}"
    used = _owned(duplicate.frames, address, duplicate.link.na_times[0])
    assert not used, _dump(duplicate.frames)
