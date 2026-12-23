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

"""GSM 07.10 multiplexer (3GPP TS 27.010 basic option) as responder.

The node's ``CONFIG_UART_GSMMUX_DEVNAME`` and the host's ``/dev/ttyTL1``
are the two ends of one serial line (``testenv/modbus-rtu.sh``).  The
host is the initiator (:mod:`_gsmmux_peer`), ``gsmtl`` holds the virtual
ports ``/dev/ttyGSM1`` (DLCI 1) and ``/dev/ttyGSM2`` (DLCI 2) on the
node.  ``CONFIG_UART_GSMMUX_BUFFER_SIZE`` is 31, the default N1 of the
basic option (clause 5.7.2), so no parameter negotiation is needed.
Quotes are from ETSI TS 127 010 V18.0.0 (3GPP TS 27.010 Release 18).
"""

import re
import time
from typing import Any, Dict, Iterator, List, Tuple

import pytest
from _gsmmux_peer import (
    CLD,
    DISC,
    DM,
    FCOFF,
    FCON,
    FLAG,
    MSC,
    MSG_CR,
    NSC,
    PF,
    PN,
    PSC,
    RLS,
    RPN,
    SABM,
    SNC,
    TEST,
    UA,
    UI,
    UIH,
    V24_FC,
    V24_READY,
    Frame,
    Peer,
    frame,
    message,
    msc_value,
)

pytestmark = [
    pytest.mark.cmd_check("gsmtl_main"),
    pytest.mark.dep_config("CONFIG_UART_GSMMUX"),
]

HOST_DEV = "/dev/ttyTL1"
APP = "gsmtl /dev/ttyGSM1 /dev/ttyGSM2"

#: Maximum information field, CONFIG_UART_GSMMUX_BUFFER_SIZE
N1 = 31

#: Bytes per DLC and direction of the bulk tests
BULK = 4096

#: Host send rate, the rate of a 115200 baud 8N1 line
LINE_RATE = 11520

STATUS_RE = r"gsmtl: PASS {}( p\d=\d+:[0-9a-f]{{8}}:[0-9a-f]*){{2}}[\r\n]"
PORT_RE = r"p(\d)=(\d+):([0-9a-f]{8}):([0-9a-f]*)"


def _core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` for product 0, core 0
    """
    return pytest.products[0].core(0)


def node(cmd: str, pattern: str, timeout: int = 15) -> str:
    """Send a line to the node console and wait for a pattern.

    :param cmd: shell or ``gsmtl`` command
    :param pattern: regular expression to wait for
    :param timeout: seconds
    :return: node output
    """
    ret = _core().sendCommandReadUntilPattern(
        cmd, pattern=pattern, timeout=timeout
    )
    out = str(ret.output)
    assert re.search(pattern, out), f"{cmd!r}: {out!r}"
    return out


def fnv(data: bytes) -> int:
    """Return the FNV-1a hash ``gsmtl`` reports.

    :param data: bytes
    :return: 32-bit hash
    """
    value = 2166136261
    for byte in data:
        value = ((value ^ byte) * 16777619) & 0xFFFFFFFF
    return value


def pattern(n: int) -> bytes:
    """Return the bytes ``gsmtl`` writes.

    :param n: length
    :return: pattern bytes, every value of an octet
    """
    return bytes((i * 7 + 13) & 0xFF for i in range(n))


def status(what: str = "status") -> Dict[int, Tuple[int, int, bytes]]:
    """Return what the virtual ports received.

    :param what: ``status`` or ``quit``
    :return: ``{DLCI: (count, FNV-1a, first bytes)}``
    """
    out = node(what[0], STATUS_RE.format(what))
    line = out[out.rindex(f"gsmtl: PASS {what}") :]
    return {
        int(p): (int(n), int(h, 16), bytes.fromhex(head))
        for p, n, h, head in re.findall(PORT_RE, line)
    }


def expect_rx(dlci: int, data: bytes, timeout: float = 10) -> None:
    """Wait until a virtual port received exactly ``data``.

    :param dlci: DLCI of the port
    :param data: every byte the port received
    :param timeout: seconds
    """
    end = time.monotonic() + timeout
    while True:
        count, value, head = status()[dlci]
        if count >= len(data) or time.monotonic() > end:
            break
        time.sleep(0.2)
    assert (count, value) == (len(data), fnv(data)), (
        f"ttyGSM{dlci} got {count} bytes {head!r}, "
        f"want {len(data)} bytes {data[:64]!r}"
    )


def node_write(dlci: int, n: int) -> None:
    """Make ``gsmtl`` write ``n`` pattern bytes to a virtual port.

    :param dlci: DLCI of the port
    :param n: number of bytes
    """
    node(f"w {dlci} {n}", r"gsmtl: queued")


@pytest.fixture
def mux() -> Iterator[Peer]:
    """Run ``gsmtl`` on the node and give the host end of the line.

    :return: host peer
    """
    node(APP, r"gsmtl: ready")
    peer = None
    try:
        peer = Peer(HOST_DEV)
        # End any frame a former test left unfinished
        peer.write(bytes([FLAG]) * (3 * N1))
        peer.collect(0.3)
        yield peer
    finally:
        if peer:
            peer.close()
        status("quit")


def one_response(mux: Peer, dlci: int) -> Frame:
    """Return the response frame of a DLC.

    :param mux: host peer
    :param dlci: DLCI
    :return: the frame
    """
    got = mux.response(dlci)
    assert got, f"no response on DLCI {dlci}"
    return got


@pytest.mark.parametrize("dlci", [0, 1, 2])
def test_gsmmux_sabm_ua(mux: Peer, dlci: int) -> None:
    """SABM establishes a DLC.

    Clause 5.4.1: "If the responding station is ready to establish the
    connection it will reply with a UA frame with the F-bit set to 1."
    Table 1: a response from the responder has C/R = 1.

    :param mux: host peer
    :param dlci: DLCI
    """
    mux.send(dlci, SABM | PF)
    got = one_response(mux, dlci)
    assert (got.ctrl, got.pf, got.cr, got.info) == (UA, 1, 1, b""), got


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_read_frame() drops every frame whose "
    "DLCI is above the channel count, so no DM is sent",
)
def test_gsmmux_sabm_unknown_dlc(mux: Peer) -> None:
    """SABM for a DLC the node does not have is refused.

    Clause 5.4.1: "If the responding station is not ready or unwilling to
    establish the particular DLC it will reply with a DM frame with the
    F-bit set to 1."

    :param mux: host peer
    """
    mux.establish(0)
    mux.send(5, SABM | PF)
    got = one_response(mux, 5)
    assert (got.ctrl, got.pf) == (DM, 1), got


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_handle_frame() answers SABM without the "
    "P bit with UA",
)
def test_gsmmux_sabm_without_poll(mux: Peer) -> None:
    """SABM with the P bit clear is discarded.

    Clause 5.4.4.1: "In the case where a SABM or DISC command with the P
    bit set to 0 is received then the received frame shall be discarded."

    :param mux: host peer
    """
    mux.send(1, SABM)
    assert mux.response(1, 1.0) is None


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_handle_frame() answers DISC with DM on an "
    "established DLC",
)
@pytest.mark.parametrize("dlci", [0, 1])
def test_gsmmux_disc(mux: Peer, dlci: int) -> None:
    """DISC releases an established DLC.

    Clause 5.4.2: "Confirmation of the DLC release is signalled by the
    other station sending a UA frame with the F-bit set to 1."  Clause
    5.3.4 allows DISC on DLCI 0 (multiplexer close down).

    :param mux: host peer
    :param dlci: DLCI
    """
    mux.establish(0)
    if dlci:
        mux.establish(dlci)
    mux.send(dlci, DISC | PF)
    got = one_response(mux, dlci)
    assert (got.ctrl, got.pf) == (UA, 1), got


def test_gsmmux_disc_disconnected(mux: Peer) -> None:
    """DISC on a DLC that was never established gets DM.

    Clause 5.4.2: "If the station receiving the DISC command is already in
    a disconnected mode it will send a DM response."

    :param mux: host peer
    """
    mux.establish(0)
    mux.send(2, DISC | PF)
    got = one_response(mux, 2)
    assert (got.ctrl, got.pf) == (DM, 1), got


def test_gsmmux_host_to_node(mux: Peer) -> None:
    """Each DLC carries every octet value to its own port only.

    Clause 5.4.3.1: "Once a UI or UIH frame has been correctly received,
    the contents of its I-field is passed to the convergence layer."
    Clause 5.2.6: "In this case, opening flag and closing flags may appear
    in the Information field of the frame."

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    mux.establish(2)
    sent = {1: bytes(range(256)), 2: bytes(range(255, -1, -1))}
    for off in range(0, 256, N1):
        for dlci, data in sent.items():
            mux.send(dlci, UIH, data[off : off + N1])
    for dlci, data in sent.items():
        expect_rx(dlci, data)


@pytest.mark.parametrize("dlci", [1, 2])
def test_gsmmux_node_to_host(mux: Peer, dlci: int) -> None:
    """A port's output arrives in UIH frames of its DLC, at most N1 long.

    Clause 5.4.3.1: "The maximum length of the information field in UI or
    UIH frames shall be parameter N1".  Clause 5.2.1.6: the FCS of a UIH
    frame covers "the address, control and length fields only" (checked
    on every received frame).

    :param mux: host peer
    :param dlci: DLCI
    """
    mux.establish(0)
    mux.establish(dlci)
    node_write(dlci, 512)
    frames = [f for f in mux.collect(3) if f.dlci]
    assert {(f.dlci, f.ctrl) for f in frames} == {(dlci, UIH)}
    assert max(len(f.info) for f in frames) <= N1
    assert b"".join(f.info for f in frames) == pattern(512)


def _node_frames(mux: Peer) -> List[Frame]:
    """Return the data frames of a short node write on DLCI 1.

    :param mux: host peer
    :return: frames
    """
    mux.establish(0)
    mux.establish(1)
    node_write(1, 16)
    frames = [f for f in mux.collect(1) if f.dlci == 1]
    assert b"".join(f.info for f in frames) == pattern(16)
    return frames


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_send_data() sends the responder's data "
    "with GSMMUX_CMD, C/R = 1",
)
def test_gsmmux_data_cr_bit(mux: Peer) -> None:
    """Data frames of the responder have C/R = 0.

    Clause 5.4.3.1: "The frames sent by the initiating station have the
    C/R bit set to 1 and those sent by the responding station have the C/R
    bit set to 0."

    :param mux: host peer
    """
    assert {f.cr for f in _node_frames(mux)} == {0}


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_send_packet() sets the P/F bit in every "
    "frame",
)
def test_gsmmux_data_poll_bit(mux: Peer) -> None:
    """Data frames have P = 0.

    Clause 5.4.3.1: "Both stations set the P-bit to 0."

    :param mux: host peer
    """
    assert {f.pf for f in _node_frames(mux)} == {0}


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c sends no MSC command of its own",
)
def test_gsmmux_msc_before_data(mux: Peer) -> None:
    """The node sends MSC for a new DLC before its first data.

    Clause 5.4.6.3.7: "This command shall be sent prior to any user data
    after a creation of a DLC."

    :param mux: host peer
    """
    mux.establish(0)
    mux.send(1, SABM | PF)
    assert one_response(mux, 1).ctrl == UA
    node_write(1, 16)
    before = []
    for got in mux.collect(1.5):
        if got.dlci == 1:
            break
        before.append(got.info)
    assert any(i[:1] == bytes([MSC | MSG_CR]) for i in before), before


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_handle_dlci0() sends the MSC command back "
    "unchanged, its C/R bit still says command",
)
@pytest.mark.parametrize("breaks", [b"", b"\x03"], ids=["plain", "break"])
def test_gsmmux_msc_response(mux: Peer, breaks: bytes) -> None:
    """MSC is answered with an MSC response.

    Clause 5.4.6.3.7: "When a DTE or DCE receives a Modem Command it
    always sends a Response back." and "in a Response it is copy of the
    V.24 signals that are received from the Command frame that shall be
    returned."  Clause 5.4.6.2: "If the C/R bit is set to 1 the message is
    a command, if it is set to 0 the message is a response."

    :param mux: host peer
    :param breaks: optional break signal octet
    """
    mux.establish(0)
    mux.send(1, SABM | PF)
    assert one_response(mux, 1).ctrl == UA
    value = msc_value(1) + breaks
    mux.command(MSC, value)
    responses = [m for m in mux.messages() if not m[0] & MSG_CR]
    assert [(t, v[:2]) for t, v in responses] == [(MSC, value[:2])]


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_handle_dlci0() masks the C/R bit and "
    "answers MSC responses too",
)
def test_gsmmux_msc_response_not_answered(mux: Peer) -> None:
    """An MSC response gets no answer.

    Clause 5.4.6.2: "Messages always exist in pairs; a command message and
    a corresponding response message."

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    mux.send(0, UIH, message(MSC, msc_value(1), command=False))
    assert mux.messages() == []


#: Control commands with the response their clause demands
COMMANDS = {
    # 5.4.6.3.2: "the other station replies with a power saving control
    # response."
    "psc": (PSC, b""),
    # 5.8.2: the close-down message is acknowledged; 5.4.6.3.3
    "cld": (CLD, b""),
    # 5.4.6.3.4: "The opposite entity shall respond with exactly the same
    # value bytes."
    "test": (TEST, b"tl\xf9\x00ping"),
    # 5.4.6.3.5, 5.4.6.3.6 and 5.4.6.2
    "fcon": (FCON, b""),
    "fcoff": (FCOFF, b""),
}


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_handle_dlci0() ignores every message but "
    "MSC",
)
@pytest.mark.parametrize("name", list(COMMANDS))
def test_gsmmux_control_response(mux: Peer, name: str) -> None:
    """A control command gets its response.

    Clause 5.4.6.2: "Messages always exist in pairs; a command message and
    a corresponding response message. [...] A response message has the
    same T bits as the command that provoked it."  Test (5.4.6.3.4): "The
    opposite entity shall respond with exactly the same value bytes."

    :param mux: host peer
    :param name: :data:`COMMANDS` key
    """
    mtype, value = COMMANDS[name]
    mux.establish(0)
    mux.command(mtype, value)
    assert mux.messages() == [(mtype, value)]


#: Optional commands: a response of their own, or NSC
OPTIONAL = {
    "pn": (PN, bytes([1, 0, 7, 10, N1, 0, 3, 2])),
    "rpn": (RPN, bytes([0x07])),
    "rls": (RLS, bytes([0x07, 0x00])),
    "snc": (SNC, bytes([0x07])),
    # No message type of clause 5.4.6.3
    "unknown": (0xF1, b""),
}


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_handle_dlci0() never sends NSC",
)
@pytest.mark.parametrize("name", list(OPTIONAL))
def test_gsmmux_nsc(mux: Peer, name: str) -> None:
    """An unsupported command gets NSC, a supported one its response.

    Clause 5.4.6.3.8: "This response is sent whenever a command type is
    not supported by the receiving entity." and "The value octet contains
    the Command Type of the non supported command."

    :param mux: host peer
    :param name: :data:`OPTIONAL` key
    """
    mtype, value = OPTIONAL[name]
    mux.establish(0)
    mux.command(mtype, value)
    got = mux.messages()
    nsc = [(NSC, bytes([mtype | MSG_CR]))]
    own = name != "unknown" and [t for t, _ in got] == [mtype]
    assert got == nsc or own, got


@pytest.mark.parametrize(
    "stop",
    [
        pytest.param(
            "fcoff",
            marks=pytest.mark.xfail(
                strict=True,
                reason="uart_gsmmux.c gsmmux_handle_dlci0() ignores FCoff",
            ),
        ),
        pytest.param(
            "msc-fc",
            marks=pytest.mark.xfail(
                strict=True,
                reason="uart_gsmmux.c gsmmux_handle_dlci0() ignores the FC "
                "bit of MSC",
            ),
        ),
    ],
)
def test_gsmmux_flow_control(mux: Peer, stop: str) -> None:
    """A stopped DLC sends no data.

    FCoff, clause 5.4.6.3.6: "The opposite entity is not allowed to
    transmit frames except on the control channel (DLC=0)."  MSC, clause
    5.4.6.3.7: "Flow Control (FC). The bit is set to 1(one) when the
    device is unable to accept frames."

    :param mux: host peer
    :param stop: how the host stops the node
    """
    mux.establish(0)
    mux.establish(1)
    if stop == "fcoff":
        mux.command(FCOFF)
    else:
        mux.command(MSC, msc_value(1, V24_READY | V24_FC))
    mux.messages(0.5)
    node_write(1, 16)
    sent = mux.data(1)
    if stop == "fcoff":
        mux.command(FCON)
    else:
        mux.command(MSC, msc_value(1))
    assert sent == b""


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c keeps no DLC state and delivers data of a DLC "
    "that was never established",
)
def test_gsmmux_data_before_sabm(mux: Peer) -> None:
    """Data for a disconnected DLC is not accepted.

    Clause 5.3.3: "When in disconnected mode no commands are accepted
    until the disconnected mode is terminated by the receipt of a SABM
    command."

    :param mux: host peer
    """
    mux.establish(0)
    mux.send(2, UIH, b"closed")
    mux.establish(1)
    mux.send(1, UIH, b"open")
    expect_rx(1, b"open")
    assert status()[2][0] == 0


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c keeps no DLC state and sends the data of a port "
    "whose DLC was never established",
)
def test_gsmmux_no_data_without_dlc(mux: Peer) -> None:
    """The node sends no data on a DLC that is not established.

    Clause 5.4.1: "Once a DLC has been established the stations are both
    said to be in a connected mode, for the particular DLC, and transfer
    of information may commence."

    :param mux: host peer
    """
    mux.establish(0)
    node_write(2, 16)
    assert mux.data(2) == b""


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_read_frame() leaves the information field "
    "out of the FCS of UI frames too, so it drops valid UI frames",
)
def test_gsmmux_ui_frame(mux: Peer) -> None:
    """A UI frame with a correct FCS is delivered.

    Clause 5.3.6: "For the UI frame, the FCS shall be calculated over all
    fields (Address, Control, Length Indicator, Information)."  UI is
    optional; the NuttX documentation says received UI frames are
    accepted as data.

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    mux.send(1, UI, b"ui-data")
    mux.send(1, UIH, b"uih")
    expect_rx(1, b"ui-datauih")


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_read_frame() leaves the information field "
    "out of the FCS of UI frames and takes a header-only FCS",
)
def test_gsmmux_ui_bad_fcs(mux: Peer) -> None:
    """A UI frame whose FCS does not cover its information is discarded.

    Clause 5.2.3: "Invalid frames shall be discarded without notification
    to the sender.", one condition being "indicates presence of a
    transmission error in that the FCS check fails".

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    mux.send(1, UI, b"damaged", fcs_info=False)
    mux.send(1, UIH, b"good")
    expect_rx(1, b"good")


@pytest.mark.parametrize(
    "bad",
    [
        "fcs",
        pytest.param(
            "no-closing-flag",
            marks=pytest.mark.xfail(
                strict=True,
                reason="uart_gsmmux.c gsmmux_read_frame() delivers a frame "
                "before the closing flag if the read ends after the FCS",
            ),
        ),
    ],
)
def test_gsmmux_invalid_frame(mux: Peer, bad: str) -> None:
    """An invalid frame is discarded without an answer.

    Clause 5.2.3: "Invalid frames shall be discarded without notification
    to the sender.", for a frame that "is not properly bounded by two
    flags" or "the FCS check fails".

    :param mux: host peer
    :param bad: what is wrong with the frames
    """
    mux.establish(0)
    mux.establish(1)
    if bad == "fcs":
        mux.send(1, UIH, b"bad", fcs_error=0x01)
        mux.send(1, DISC | PF, fcs_error=0x80)
    else:
        for data in (frame(1, UIH, b"bad"), frame(1, DISC | PF)):
            # Let the node read the frame up to its FCS first
            mux.write(data[:-1])
            time.sleep(0.2)
            mux.write(b"\x00")
    assert mux.collect(1) == []
    mux.send(1, UIH, b"good")
    expect_rx(1, b"good")


def test_gsmmux_interframe_flags(mux: Peer) -> None:
    """Flags between frames are accepted.

    Clause 5.2.5: "The receiver shall also operate correctly if the time
    between frames is filled with flag characters."

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    for data in (b"one", b"two"):
        mux.write(bytes([FLAG]) * 3)
        mux.send(1, UIH, data)
    expect_rx(1, b"onetwo")


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_read_frame() waits for a new flag after "
    "the closing one and loses a frame that shares it",
)
def test_gsmmux_shared_flag(mux: Peer) -> None:
    """The closing flag of a frame opens the next one.

    Clause 5.2.6.1: "The closing flag may also be the opening flag of the
    following frame."

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    items = [b"%02d" % i for i in range(20)]
    mux.write(bytes([FLAG]) + b"".join(frame(1, UIH, i)[1:] for i in items))
    expect_rx(1, b"".join(items), timeout=3)


@pytest.mark.xfail(
    strict=True,
    reason="uart_gsmmux.c gsmmux_read_frame() ignores the EA bit of the "
    "address field",
)
def test_gsmmux_address_extension(mux: Peer) -> None:
    """A frame with a longer address field is discarded.

    Clause 5.2.1.2: "When the EA bit is set to 0, it signifies that
    another octet of the address field follows."  Clause 5.2.3: a frame
    that "contains an address field with more than one octet" is invalid,
    and "Invalid frames shall be discarded".

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    mux.send(1, UIH, b"extended", ea=0)
    mux.send(1, UIH, b"good")
    expect_rx(1, b"good")


@pytest.mark.parametrize(
    "size",
    [
        pytest.param(
            0,
            marks=pytest.mark.skip(
                reason="uart_gsmmux.c gsmmux_read_frame(): a two-octet "
                "length of 0 never ends the data state, which writes past "
                "the receive buffer without limit"
            ),
        ),
        1,
        N1,
    ],
)
def test_gsmmux_two_octet_length(mux: Peer, size: int) -> None:
    """A two-octet length indicator is understood.

    Clause 5.2.1.5: "When the EA bit is set to 0, it signifies that a
    second octet of the length field follows."

    :param mux: host peer
    :param size: information field length
    """
    mux.establish(0)
    mux.establish(1)
    mux.send(1, UIH, pattern(size), long_length=True)
    mux.send(1, UIH, b"next")
    expect_rx(1, pattern(size) + b"next")


@pytest.mark.parametrize(
    "size",
    [
        pytest.param(
            N1 + 1,
            marks=pytest.mark.xfail(
                strict=True,
                reason="uart_gsmmux.c gsmmux_read_frame() overwrites the "
                "state it set for a too long one-octet length and delivers "
                "the frame",
            ),
        ),
        pytest.param(
            100,
            marks=pytest.mark.skip(
                reason="uart_gsmmux.c gsmmux_read_frame(): a one-octet "
                "length above N1 writes past the receive buffer (heap "
                "corruption)"
            ),
        ),
    ],
)
def test_gsmmux_oversize_frame(mux: Peer, size: int) -> None:
    """A frame longer than N1 does not reach the port.

    Clause 5.4.3.1: "The maximum length of the information field in UI or
    UIH frames shall be parameter N1".  As Linux ``n_gsm`` does, the
    frame is dropped and the link goes on.

    :param mux: host peer
    :param size: information field length
    """
    mux.establish(0)
    mux.establish(1)
    mux.send(1, UIH, pattern(size))
    mux.send(1, UIH, b"next")
    expect_rx(1, b"next")


def test_gsmmux_bulk_to_node(mux: Peer) -> None:
    """Interleaved frames of two DLCs arrive complete and in order.

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    mux.establish(2)
    sent = {1: pattern(BULK), 2: pattern(BULK)[::-1]}
    for off in range(0, BULK, N1):
        for dlci, data in sent.items():
            chunk = frame(dlci, UIH, data[off : off + N1])
            mux.write(chunk)
            time.sleep(len(chunk) / LINE_RATE)
    for dlci, data in sent.items():
        expect_rx(dlci, data, timeout=30)


def test_gsmmux_bulk_from_node(mux: Peer) -> None:
    """Both ports write at once; no byte is lost or crosses over.

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    mux.establish(2)
    node_write(1, BULK)
    node_write(2, BULK)
    got: Dict[int, bytearray] = {1: bytearray(), 2: bytearray()}
    while min(len(d) for d in got.values()) < BULK:
        recv = mux.recv(5)
        if not recv:
            break
        if recv.dlci:
            assert len(recv.info) <= N1
            got[recv.dlci] += recv.info
    for dlci, data in got.items():
        assert bytes(data) == pattern(BULK), f"DLCI {dlci}: {len(data)}"


def test_gsmmux_reopen(mux: Peer) -> None:
    """The multiplexer works again after every port was closed.

    Closing the last virtual port closes the physical one; the next open
    takes it again (NuttX documentation of the multiplexer).

    :param mux: host peer
    """
    mux.establish(0)
    mux.establish(1)
    mux.send(1, UIH, b"first")
    expect_rx(1, b"first")
    status("quit")
    node(APP, r"gsmtl: ready")
    mux.establish(0)
    mux.establish(1)
    mux.send(1, UIH, b"second")
    expect_rx(1, b"second")
    node_write(1, 16)
    assert mux.data(1) == pattern(16)
