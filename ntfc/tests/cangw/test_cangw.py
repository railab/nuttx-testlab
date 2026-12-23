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

"""CAN to CAN gateway (``CONFIG_NET_CANFORWARD``).

One node is the gateway: its ``can0`` and ``can1`` sit on two separate host
vcan buses.  Rules are managed with ``cangwtl``, which sends the netlink
requests of the Linux ``cangw`` tool, and the host checks what crosses from
one bus to the other.

The expected behaviour is that of the Linux CAN gateway (``net/can/gw.c``,
``include/uapi/linux/can/gw.h``, can-utils ``cangw``), quoted in the tests.
The flags that Linux does not have are checked against their description
in NuttX ``include/netpacket/cangw.h``.
"""

import errno
import re
import socket
import struct
import time
from typing import Any, Iterator, List, Optional, Tuple

import pytest
from _can_common import (
    cantl_cleanup,
    cantl_receiver_start,
    cantl_receiver_verdict,
    host_can_send,
)

pytestmark = pytest.mark.cmd_check("cangwtl_main")

SRC = "can0"
DST = "can1"

EFF = socket.CAN_EFF_FLAG
RTR = socket.CAN_RTR_FLAG
INV = 0x20000000
SFF_MASK = socket.CAN_SFF_MASK
EFF_MASK = socket.CAN_EFF_MASK

# struct rtcanmsg flags

ECHO = 0x0001
IIF_TX_OK = 0x0004
FD = 0x0008
DISABLED = 0x0010
ASYNC = 0x0020
NO_RECV = 0x0040
TX_FD = 0x0080
TX_BRS = 0x0100

CANFD_BRS = 0x01
CANFD_ESI = 0x02
CANFD_FDF = 0x04
CAN_MTU = 16
CANFD_MTU = 72

FRAME_GAP_S = 0.002
RX_TIMEOUT_S = 5.0
QUIET_S = 1.0

# Frames are read after all of them were sent: the host socket has to
# hold them (SO_RCVBUFFORCE, not in the socket module).

SO_RCVBUFFORCE = 33
RCVBUF = 4 * 1024 * 1024

VERDICT_RE = r"cangwtl: (PASS|FAIL) \w+ (n|errno)=(\d+)[\r\n]"

MODES = pytest.mark.parametrize("flags", [0, ASYNC], ids=["sync", "async"])

# A frame: (can_id, payload, CAN FD frame, CAN FD flags).  The payload of
# a remote frame only carries its length.

Frame = Tuple[int, bytes, bool, int]


def classic(can_id: int, data: bytes = b"\x11\x22\x33\x44") -> Frame:
    """Return a classic CAN frame.

    :param can_id: CAN ID with its flags
    :param data: payload
    :return: frame
    """
    return (can_id, data, False, 0)


def canfd(can_id: int, length: int, flags: int = 0) -> Frame:
    """Return a CAN FD frame.

    :param can_id: CAN ID with its flags
    :param length: payload length
    :param flags: ``CANFD_BRS`` and ``CANFD_ESI``
    :return: frame
    """
    return (can_id, bytes(range(1, length + 1)), True, flags)


FRAMES = [
    classic(0x123, bytes(range(8))),
    classic(0x124),
    classic(0x125, b"\x01\x02\x03"),
    classic(0x7FF, b""),
    classic(0x000),
    classic(RTR | 0x123, bytes(4)),
    classic(EFF | 0x123),
    classic(EFF | 0x12345123),
    classic(EFF | 0x12345678, bytes(range(8))),
    classic(EFF | RTR | 0x12345678, bytes(2)),
]


class Bus:
    """A host CAN_RAW socket on one vcan bus."""

    def __init__(self, ifname: str) -> None:
        """Bind to a bus, with CAN FD frames enabled.

        :param ifname: host interface
        """
        self.sock = socket.socket(
            socket.PF_CAN, socket.SOCK_RAW, socket.CAN_RAW
        )
        self.sock.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FD_FRAMES, 1)
        self.sock.setsockopt(socket.SOL_SOCKET, SO_RCVBUFFORCE, RCVBUF)
        self.sock.bind((ifname,))

    def send(self, frames: List[Frame]) -> None:
        """Send frames, ``FRAME_GAP_S`` apart.

        :param frames: frames to send
        """
        for can_id, data, fd, flags in frames:
            if fd:
                raw = struct.pack(
                    "=IBB2x64s", can_id, len(data), flags | CANFD_FDF, data
                )
            else:
                payload = b"" if can_id & RTR else data
                raw = struct.pack("=IB3x8s", can_id, len(data), payload)
            self.sock.send(raw)
            time.sleep(FRAME_GAP_S)

    def receive(self, count: int) -> List[Frame]:
        """Read ``count`` frames, then whatever follows within ``QUIET_S``.

        :param count: number of frames expected
        :return: all frames read
        """
        frames: List[Frame] = []
        while True:
            self.sock.settimeout(
                RX_TIMEOUT_S if len(frames) < count else QUIET_S
            )
            try:
                raw = self.sock.recv(CANFD_MTU)
            except TimeoutError:
                return frames

            can_id, length, flags = struct.unpack_from("=IBB", raw, 0)
            fd = len(raw) == CANFD_MTU
            data = bytes(length) if can_id & RTR else raw[8 : 8 + length]
            flags = flags & (CANFD_BRS | CANFD_ESI) if fd else 0
            frames.append((can_id, data, fd, flags))

    def close(self) -> None:
        """Close the socket."""
        self.sock.close()


def _core() -> Any:
    """Return the gateway node's core handler.

    :return: ``ProductCore`` of product 0
    """
    return pytest.products[0].core(0)


def cangwtl(args: str) -> Tuple[int, str]:
    """Run ``cangwtl`` on the node.

    :param args: command line arguments
    :return: ``(errno, output)``, errno 0 for PASS
    """
    ret = _core().sendCommandReadUntilPattern(
        f"cangwtl {args}", pattern=VERDICT_RE, timeout=20
    )
    found = re.search(VERDICT_RE, ret.output)
    assert found, f"no verdict from cangwtl {args}: {ret.output}"
    error = 0 if found.group(1) == "PASS" else int(found.group(3))
    return error, ret.output


def rule(
    cmd: str,
    src: str = SRC,
    dst: str = DST,
    flt: Optional[Tuple[int, int]] = None,
    flags: int = 0,
) -> int:
    """Send one rule request.

    :param cmd: ``add``, ``del`` or ``replace``
    :param src: source interface
    :param dst: destination interface
    :param flt: ``(can_id, can_mask)``
    :param flags: ``rtcanmsg`` flags
    :return: errno, 0 on success
    """
    args = f"{cmd} -s {src} -d {dst} -F 0x{flags:x}"
    if flt is not None:
        can_id, mask = flt
        sep = "~" if can_id & INV else ":"
        args += f" -f {can_id & ~INV:x}{sep}{mask:x}"
    return cangwtl(args)[0]


def add(
    flt: Optional[Tuple[int, int]] = None,
    flags: int = 0,
    src: str = SRC,
    dst: str = DST,
) -> None:
    """Add a rule that has to be accepted.

    :param flt: ``(can_id, can_mask)``
    :param flags: ``rtcanmsg`` flags
    :param src: source interface
    :param dst: destination interface
    """
    assert rule("add", src, dst, flt, flags) == 0


def linux_match(frame: Frame, flt: Tuple[int, int]) -> bool:
    """Apply a filter as Linux does (``net/can/af_can.c``).

    :param frame: received frame
    :param flt: ``(can_id, can_mask)``
    :return: True if the frame passes
    """
    can_id, mask = flt
    inverted = bool(can_id & INV)
    can_id &= ~INV
    if mask & EFF and not can_id & EFF:
        mask &= SFF_MASK | EFF | RTR
    return ((frame[0] & mask) == (can_id & mask)) != inverted


def check_forwarded(
    sent: List[Frame],
    expected: Optional[List[Frame]] = None,
    src: str = SRC,
    dst: str = DST,
) -> None:
    """Send frames on one bus and compare what arrives on the other.

    :param sent: frames to send
    :param expected: frames expected on ``dst``, default ``sent``
    :param src: bus to send on
    :param dst: bus to read
    """
    expected = sent if expected is None else expected
    tx = Bus(src)
    rx = Bus(dst)
    try:
        tx.send(sent)
        assert rx.receive(len(expected)) == expected
    finally:
        tx.close()
        rx.close()


@pytest.fixture(scope="module", autouse=True)
def gw_up() -> None:
    """Bring up both CAN interfaces of the gateway."""
    for ifname in (SRC, DST, "lo"):
        assert _core().sendCommand(f"ifup {ifname}", "OK", timeout=10) == 0


@pytest.fixture(autouse=True)
def no_rules() -> Iterator[None]:
    """Remove all rules after each test.

    A flush is what Linux offers; a delete with only the source interface
    removes what a NuttX without flush leaves behind.
    """
    yield
    cantl_cleanup()
    cangwtl("flush")
    for ifname in (SRC, DST, "lo"):
        cangwtl(f"del -s {ifname}")


def test_cangw_no_rule() -> None:
    """Without a rule nothing crosses from one bus to the other."""
    check_forwarded(FRAMES, expected=[])


@MODES
def test_cangw_forward(flags: int) -> None:
    """A rule without a filter forwards every frame unchanged, once.

    SFF, EFF and remote frames, DLC 0..8.  ``gw.h``: "Sets a CAN receive
    filter for the gateway job" (``CGW_FILTER``) is optional, and the
    all-zero filter passes every frame.
    """
    add(flags=flags)
    check_forwarded(FRAMES)


@MODES
def test_cangw_burst_order(flags: int) -> None:
    """300 frames of one rule arrive complete and in order."""
    add(flags=flags)
    check_forwarded(
        [
            classic(0x200 + (i & 7), struct.pack(">II", i, ~i & 0xFFFFFFFF))
            for i in range(300)
        ]
    )


def test_cangw_reverse_direction() -> None:
    """A rule forwards from its source to its destination only."""
    add()
    check_forwarded(FRAMES, expected=[], src=DST, dst=SRC)


@MODES
def test_cangw_both_directions_no_loop(flags: int) -> None:
    """With a rule in each direction a frame crosses exactly once.

    A forwarded frame is a transmission of the gateway, not a reception,
    so the rule of the other direction does not send it back.
    """
    add(flags=flags)
    add(flags=flags, src=DST, dst=SRC)
    for src, dst in ((SRC, DST), (DST, SRC)):
        back = Bus(src)
        try:
            check_forwarded(FRAMES, src=src, dst=dst)
            assert back.receive(len(FRAMES)) == FRAMES
        finally:
            back.close()


@pytest.mark.parametrize(
    "flt",
    [
        (0x123, SFF_MASK | EFF | RTR),
        (EFF | 0x12345678, EFF_MASK | EFF | RTR),
        (0x120, 0x7F0),
        (0x123 | INV, SFF_MASK),
        (EFF, EFF),
    ],
    ids=["sff", "eff", "masked", "inverted", "eff-only"],
)
def test_cangw_filter(flt: Tuple[int, int]) -> None:
    """Only the frames that pass the rule's filter are forwarded.

    SocketCAN, ``can.rst``: "A filter matches, when: <received_can_id> &
    mask == can_id & mask", inverted with ``CAN_INV_FILTER``.
    """
    add(flt)
    check_forwarded(FRAMES, [f for f in FRAMES if linux_match(f, flt)])


@pytest.mark.xfail(
    strict=True,
    reason="net/netforward/can_forward.c: add_cangw_rule() hashes a rule "
    "whose mask covers the ID bits but not CAN_EFF_FLAG/CAN_RTR_FLAG by "
    "its can_id, and can_forward() looks it up by the hash of the whole "
    "received can_id, so frames that differ only outside the mask miss it",
)
@pytest.mark.parametrize(
    "flt",
    [(0x123, SFF_MASK), (EFF | 0x12345678, EFF | EFF_MASK)],
    ids=["sff", "eff"],
)
def test_cangw_filter_id_mask_only(flt: Tuple[int, int]) -> None:
    """A mask of ID bits only also passes remote (and extended) frames.

    ``can.rst``: "A filter matches, when: <received_can_id> & mask ==
    can_id & mask".  ``cangw -f 123:7FF`` therefore forwards the data
    frame 0x123, the remote frame 0x123 and extended IDs ending in 0x123.
    """
    add(flt)
    check_forwarded(FRAMES, [f for f in FRAMES if linux_match(f, flt)])


def test_cangw_two_rules_two_copies() -> None:
    """Every matching rule forwards the frame.

    Each Linux gateway job registers its own receive filter
    (``cgw_register_filter()``), so an exact and a masked rule that both
    match send two copies.
    """
    add((0x123, SFF_MASK | EFF | RTR))
    add((0x120, 0x7F0))
    frame = classic(0x123)
    check_forwarded([frame], [frame, frame])


@MODES
def test_cangw_local_delivery(flags: int) -> None:
    """Sockets on the source interface still receive routed frames.

    A Linux gateway job is one more receiver of the source interface
    (``can_rx_register()``), next to the sockets.
    """
    add(flags=flags)
    rx = Bus(DST)
    try:
        cantl_receiver_start(0, 20, can_id=0x123, endpoint=SRC)
        host_can_send(20, can_id=0x123, gap_s=FRAME_GAP_S)
        assert "PASS rx=20 lost=0 err=0" in cantl_receiver_verdict(0)
        assert len(rx.receive(20)) == 20
    finally:
        rx.close()


def test_cangw_no_recv() -> None:
    """``CGW_FLAGS_CAN_NO_RECV``: forwarded, not delivered locally.

    ``netpacket/cangw.h``: "do NOT deliver locally".
    """
    add((0x123, SFF_MASK | EFF | RTR), flags=NO_RECV)
    rx = Bus(DST)
    try:
        cantl_receiver_start(0, 5, can_id=0x123, timeout=5, endpoint=SRC)
        host_can_send(5, can_id=0x123, gap_s=FRAME_GAP_S)
        assert "rx=0 " in cantl_receiver_verdict(0)
        assert len(rx.receive(5)) == 5

        # A frame that no rule matches is received as usual

        cantl_receiver_start(0, 5, can_id=0x456, endpoint=SRC)
        host_can_send(5, can_id=0x456, gap_s=FRAME_GAP_S)
        assert "PASS rx=5 " in cantl_receiver_verdict(0)
    finally:
        rx.close()


def test_cangw_no_echo() -> None:
    """Without ``CGW_FLAGS_CAN_ECHO`` forwarded frames are not looped back.

    ``gw.c`` sends with ``can_send(nskb, gwj->flags &
    CGW_FLAGS_CAN_ECHO)``: sockets of the gateway on the destination
    interface do not see the frame.
    """
    add()
    rx = Bus(DST)
    try:
        cantl_receiver_start(0, 5, can_id=0x123, timeout=5, endpoint=DST)
        host_can_send(5, can_id=0x123, gap_s=FRAME_GAP_S)
        assert "rx=0 " in cantl_receiver_verdict(0)
        assert len(rx.receive(5)) == 5
    finally:
        rx.close()


@pytest.mark.xfail(
    strict=True,
    reason="net/netforward/can_forward.c: can_dev_forward() ignores "
    "CGW_FLAGS_CAN_ECHO, which netlink_add_cangw_rule() accepts",
)
def test_cangw_echo() -> None:
    """``CGW_FLAGS_CAN_ECHO`` loops forwarded frames back to local sockets.

    ``cangw``: "-e  (echo sent frames - recommended on vcanx)";
    ``gw.c``: ``can_send(nskb, gwj->flags & CGW_FLAGS_CAN_ECHO)``.
    """
    add(flags=ECHO)
    cantl_receiver_start(0, 5, can_id=0x123, timeout=5, endpoint=DST)
    host_can_send(5, can_id=0x123, gap_s=FRAME_GAP_S)
    assert "PASS rx=5 " in cantl_receiver_verdict(0)


@pytest.mark.skip(
    reason="crash: netfwd_forward() notifies the receiving device from "
    "can_input(), netdev_upper_txavail() then runs "
    "netdev_upper_txavail_work() inline, which asserts d_buf == NULL",
)
def test_cangw_same_interface() -> None:
    """With ``CGW_FLAGS_CAN_IIF_TX_OK`` a frame goes back to its bus.

    ``gw.c``: "is sending the skb back to the incoming interface
    intended?"
    """
    add(flags=IIF_TX_OK, dst=SRC)
    frame = classic(0x123)
    rx = Bus(SRC)
    tx = Bus(SRC)
    try:
        tx.send([frame])
        assert rx.receive(2) == [frame, frame]
    finally:
        rx.close()
        tx.close()


def test_cangw_disable_enable() -> None:
    """A disabled rule forwards nothing until it is enabled again.

    ``netpacket/cangw.h``: ``CGW_FLAGS_CAN_DISABLED`` "rule is
    disabled"; NuttX changes it with an ``NLM_F_REPLACE`` request.
    """
    flt = (0x123, SFF_MASK | EFF | RTR)
    frame = classic(0x123)
    add(flt, flags=DISABLED)
    check_forwarded([frame], [])
    assert rule("replace", flt=flt) == 0
    check_forwarded([frame])
    assert rule("replace", flt=flt, flags=DISABLED) == 0
    check_forwarded([frame], [])


def test_cangw_delete() -> None:
    """Deleting a rule stops it and leaves the other rules alone."""
    first = (0x123, SFF_MASK | EFF | RTR)
    second = (0x124, SFF_MASK | EFF | RTR)
    add(first)
    add(second)
    frames = [classic(0x123), classic(0x124)]
    check_forwarded(frames)
    assert rule("del", flt=first) == 0
    check_forwarded(frames, frames[1:])


@pytest.mark.xfail(
    strict=True,
    reason="net/netforward/can_forward.c: remove_cangw_rule() removes "
    "every matching rule, not only the first one",
)
def test_cangw_delete_first_match_only() -> None:
    """A delete removes one of two identical rules.

    ``gw.c`` ``cgw_remove_job()``: "remove only the first matching
    entry".
    """
    flt = (0x123, SFF_MASK | EFF | RTR)
    add(flt)
    add(flt)
    assert rule("del", flt=flt) == 0
    check_forwarded([classic(0x123)])


@pytest.mark.xfail(
    strict=True,
    reason="net/netforward/can_forward.c: cangw_rule_match() takes a "
    "request without CGW_FILTER as matching every filter",
)
def test_cangw_delete_unfiltered_keeps_filtered() -> None:
    """A delete without a filter does not remove a filtered rule.

    ``gw.c`` ``cgw_remove_job()`` removes the entry whose interfaces and
    filter are identical (``memcmp(&gwj->ccgw, &ccgw, sizeof(ccgw))``).
    """
    add((0x123, SFF_MASK | EFF | RTR))
    add()
    assert rule("del") == 0
    check_forwarded([classic(0x123)])


@pytest.mark.xfail(
    strict=True,
    reason="net/netlink/netlink_route.c: netlink_remove_cangw_rule() "
    "returns ENOENT for a rule that does not exist",
)
def test_cangw_delete_missing_rule() -> None:
    """Deleting a rule that does not exist fails with ``EINVAL``.

    ``gw.c`` ``cgw_remove_job()``: ``err = -EINVAL;`` unless an entry
    matches.
    """
    assert rule("del", flt=(0x123, SFF_MASK)) == errno.EINVAL


@pytest.mark.xfail(
    strict=True,
    reason="net/netlink/netlink_route.c: netlink_remove_cangw_rule() "
    "looks up interface index 0 and returns ENODEV",
)
def test_cangw_flush() -> None:
    """``cangw -F`` removes the rules of all interfaces.

    ``gw.c``: "two interface indices both set to 0 => remove all
    entries".
    """
    add()
    add(src=DST, dst=SRC)
    assert cangwtl("flush")[0] == 0
    check_forwarded(FRAMES, [])
    check_forwarded(FRAMES, [], src=DST, dst=SRC)


@pytest.mark.parametrize(
    "args",
    ["add -s 99 -d can1", "add -s can0 -d 99"],
    ids=["source", "destination"],
)
def test_cangw_add_bad_interface(args: str) -> None:
    """An interface of a rule has to exist, else ``ENODEV``.

    ``gw.c`` ``cgw_create_job()``: ``err = -ENODEV;`` unless both
    interface indices are found.
    """
    assert cangwtl(args)[0] == errno.ENODEV


def test_cangw_receive_only_rule() -> None:
    """A rule without a destination is accepted and forwards nothing.

    NuttX extension, ``netlink_add_cangw_rule()``: "a rule without a
    destination is a valid receive-only rule".
    """
    assert cangwtl(f"add -s {SRC}")[0] == 0
    check_forwarded(FRAMES, expected=[])


@pytest.mark.xfail(
    strict=True,
    reason="net/netlink/netlink_route.c: netlink_add_cangw_rule() does not "
    "check that the interfaces are CAN interfaces",
)
@pytest.mark.parametrize(
    "args",
    ["add -s lo -d can1", "add -s can0 -d lo"],
    ids=["source", "destination"],
)
def test_cangw_add_not_can(args: str) -> None:
    """A non CAN interface is refused with ``ENODEV``.

    ``gw.c`` ``cgw_create_job()``: ``if (gwj->src.dev->type !=
    ARPHRD_CAN) goto out;`` with ``err = -ENODEV``, same for the
    destination.
    """
    assert cangwtl(args)[0] == errno.ENODEV


@pytest.mark.xfail(
    strict=True,
    reason="net/netlink/netlink_route.c: netlink_add_cangw_rule() accepts "
    "the same source and destination without CGW_FLAGS_CAN_IIF_TX_OK",
)
def test_cangw_add_same_interface_refused() -> None:
    """Source equal to destination needs ``CGW_FLAGS_CAN_IIF_TX_OK``.

    ``gw.c``: "is sending the skb back to the incoming interface
    intended?", else ``err = -EINVAL``.
    """
    assert rule("add", dst=SRC) == errno.EINVAL


@pytest.mark.xfail(
    strict=True,
    reason="net/netlink/netlink_route.c: netlink_new_can_route() returns "
    "EAFNOSUPPORT for an unknown gateway type",
)
def test_cangw_add_bad_type() -> None:
    """An unknown gateway type is refused with ``EINVAL``.

    ``gw.c``: "so far we only support CAN -> CAN routings", ``return
    -EINVAL``.
    """
    assert cangwtl("add -s can0 -d can1 -g 9")[0] == errno.EINVAL


def test_cangw_destination_down() -> None:
    """Frames for a down destination are dropped, not kept.

    ``gw.c``: ``if (!(gwj->dst.dev->flags & IFF_UP)) {
    gwj->dropped_frames++;``.  Once the interface is up again the rule
    forwards the new frames only.
    """
    add()
    add(flags=ASYNC, flt=(0x124, SFF_MASK | EFF | RTR))
    assert _core().sendCommand(f"ifdown {DST}", "OK", timeout=10) == 0
    try:
        check_forwarded(FRAMES, [])
        late = Bus(DST)
    finally:
        assert _core().sendCommand(f"ifup {DST}", "OK", timeout=10) == 0

    try:
        assert late.receive(0) == []
    finally:
        late.close()

    check_forwarded([classic(0x123)])


@pytest.mark.xfail(
    strict=True,
    reason="net/netlink/netlink_route.c: netlink_list_route() has no "
    "AF_CAN dump (and RTM_GETROUTE is compiled out without "
    "CONFIG_NET_ROUTE), the rules cannot be listed",
)
def test_cangw_list() -> None:
    """``cangw -L`` shows each rule with its filter and frame count.

    ``gw.c``: "Dump information about all CAN gateway jobs, in response
    to RTM_GETROUTE", with ``CGW_HANDLED``.
    """
    add((0x123, SFF_MASK | EFF | RTR))
    check_forwarded([classic(0x123)] * 3)
    error, output = cangwtl("list")
    assert error == 0
    assert "id=00000123 mask=c00007ff handled=3" in output


@pytest.mark.xfail(
    strict=True,
    reason="net/netlink/netlink_route.c: netlink_add_cangw_rule() ignores "
    "the CGW_MOD_* attributes and reports success",
)
def test_cangw_modify_data() -> None:
    """``CGW_MOD_SET`` replaces the data of a forwarded frame.

    ``gw.h``: "Specifies a modification that's done to a received CAN
    frame before it is send out to the destination interface."
    """
    new = bytes.fromhex("a1a2a3a4a5a6a7a8")
    assert cangwtl(f"add -s can0 -d can1 -m {new.hex()}")[0] == 0
    check_forwarded([classic(0x123, bytes(range(8)))], [classic(0x123, new)])


FD_FRAMES = [
    canfd(0x123, 8),
    canfd(0x124, 12, CANFD_BRS),
    canfd(EFF | 0x12345678, 64, CANFD_BRS),
    canfd(0x125, 64),
]


@MODES
def test_cangw_fd_rule(flags: int) -> None:
    """A ``CGW_FLAGS_CAN_FD`` rule forwards CAN FD frames unchanged.

    ``gw.c``: "process strictly Classic CAN or CAN FD frames".
    """
    add(flags=FD | flags)
    check_forwarded(FD_FRAMES)


@pytest.mark.xfail(
    strict=True,
    reason="net/netforward/can_forward.c: can_forward() does not look at "
    "CGW_FLAGS_CAN_FD, a rule forwards classic and CAN FD frames alike",
)
@pytest.mark.parametrize("flags", [0, FD], ids=["classic-rule", "fd-rule"])
def test_cangw_frame_type_strict(flags: int) -> None:
    """A rule forwards one frame type only.

    ``gw.c``: "process strictly Classic CAN or CAN FD frames": a rule
    with ``CGW_FLAGS_CAN_FD`` takes CAN FD frames, one without it classic
    frames.
    """
    add(flags=flags)
    frames = [classic(0x123), canfd(0x124, 12)]
    check_forwarded(frames, [f for f in frames if f[2] == bool(flags)])


@pytest.mark.xfail(
    strict=True,
    reason="net/netforward/can_forward.c: can_dev_forward() sets CANFD_FDF "
    "in the cloned frame but leaves its length CAN_MTU, the driver "
    "(ctucanfd_sock_transmit()) takes the frame type from the length and "
    "sends a classic frame",
)
@pytest.mark.parametrize(
    "flags, brs",
    [(TX_FD, 0), (TX_FD | TX_BRS, CANFD_BRS)],
    ids=["fd", "brs"],
)
def test_cangw_tx_fd(flags: int, brs: int) -> None:
    """``CGW_FLAGS_CAN_TX_FD`` sends a classic frame as a CAN FD frame.

    ``netpacket/cangw.h``: "upgrade to CAN FD on TX" and, with
    ``CGW_FLAGS_CAN_TX_BRS``, "enable BRS when upgrading to FD".
    """
    add(flags=flags)
    data = bytes(range(8))
    check_forwarded([classic(0x123, data)], [(0x123, data, True, brs)])
