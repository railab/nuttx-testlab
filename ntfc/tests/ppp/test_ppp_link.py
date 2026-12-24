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

"""PPP client (``netutils/pppd``): framing, LCP, IPCP and PAP.

``ppptl pppd`` runs on the node end of the serial line, the host end is
:mod:`_ppp_peer`.  Every frame the peer takes into account has a good FCS.
Quotes are from RFC 1661 (LCP) unless another RFC is named.
"""

import socket
import struct
from typing import Iterator, List

import pytest
from _ppp_common import (
    HOST_DEV,
    PASSWORD,
    USER,
    KnownBugError,
    Link,
    bug,
    node,
)
from _ppp_peer import (
    AUTH_ACK,
    AUTH_NAK,
    AUTH_REQ,
    CODE_REJ,
    CONF_ACK,
    CONF_NAK,
    CONF_REJ,
    CONF_REQ,
    DISCARD_REQ,
    ECHO_REP,
    ECHO_REQ,
    ESCAPE,
    FLAG,
    HOST_ADDR,
    IPCP,
    IPV4,
    LCP,
    NODE_ADDR,
    OPT_ACCM,
    OPT_ACFC,
    OPT_ADDRESS,
    OPT_AUTH,
    OPT_COMPRESSION,
    OPT_MAGIC,
    OPT_MRU,
    OPT_PFC,
    PAP,
    PROTO_REJ,
    TERM_ACK,
    TERM_REQ,
    Frame,
    Peer,
    body,
    encode,
    fcs,
    is_control,
    option,
    options,
    packet,
    stuff,
)

pytestmark = [
    pytest.mark.cmd_check("ppptl_main"),
    pytest.mark.dep_config("CONFIG_NETUTILS_PPPD_PAP"),
]

MRU = option(OPT_MRU, struct.pack(">H", 1500))
ACCM_NONE = option(OPT_ACCM, bytes(4))
MAGIC = option(OPT_MAGIC, b"\x12\x34\x56\x78")
PFC = option(OPT_PFC)
ACFC = option(OPT_ACFC)
AUTH_PAP = option(OPT_AUTH, struct.pack(">H", PAP))
AUTH_CHAP = option(OPT_AUTH, b"\xc2\x23\x05")

#: LCP options no RFC assigns a meaning to
UNKNOWN = option(0x7B, b"\x01\x02\x03")
UNKNOWN2 = option(0x7C)

ADDRESS = option(OPT_ADDRESS, socket.inet_aton(HOST_ADDR))
#: RFC 1332, 4: Van Jacobson compression, 16 slots
COMPRESSION = option(OPT_COMPRESSION, b"\x00\x2d\x0f\x01")
#: RFC 1877: Primary DNS Server Address
DNS = option(0x81, socket.inet_aton(HOST_ADDR))

#: Protocol field of IPV6CP, which the node does not support
IPV6CP = 0x8057

XON = 0x11
XOFF = 0x13


ACK_OPTIONS_BUG = (
    "netutils/pppd/lcp.c: lcp_rx() checks only the Identifier of a "
    "Configure-Ack, not its options"
)
REJECT_BUG = (
    "netutils/pppd/lcp.c: lcp_rx() ignores the options of a "
    "Configure-Reject and lcp_task() always asks for the ACCM option "
    "again"
)
RENEGOTIATION_BUG = (
    "netutils/pppd/lcp.c: lcp_rx() clears only LCP_RX_UP on a "
    "Configure-Request; LCP_TX_UP stays set and lcp_task() sends no "
    "Configure-Request"
)
LENGTH_BUG = (
    "netutils/pppd/lcp.c: lcp_rx() uses the Length field without "
    "comparing it with the size of the frame or with the 4 octets of the "
    "header: len - 4 wraps around, or octets after the frame are parsed "
    "and sent"
)
OPTION_LENGTH_BUG = (
    "netutils/pppd/ppp.c: scan_packet() does not check the Length of an "
    "option: 0 moves bptr back to the Type and it loops forever, a too "
    "large one is accepted"
)
CODE_REJECT_BUG = (
    "netutils/pppd/lcp.c: lcp_rx() ignores a packet with an unknown Code"
)
PROTOCOL_ID_BUG = (
    "netutils/pppd/ppp.c: ppp_reject_protocol() does not set the "
    "Identifier: the assignment is commented out and an octet of the "
    "rejected frame is sent"
)
PROTOCOL_STATE_BUG = (
    "netutils/pppd/ppp.c: ppp_upcall() calls ppp_reject_protocol() in any "
    "state of LCP"
)
MRU_BUG = (
    "netutils/pppd/ppp_conf.h: PPP_RX_BUFFER_SIZE is 1024 and ahdlc.c: "
    "ahdlc_rx() drops a longer frame"
)
CONTROL_BUG = (
    "netutils/pppd/ahdlc.c: ahdlc_rx() stores unescaped control "
    "characters in the frame while its receiving ACCM is 0xffffffff"
)
HEADER_BUG = (
    "netutils/pppd/ahdlc.c: ahdlc_rx() skips every leading 0xff and 0x03 "
    "and takes the FCS as the Protocol field: the length wraps around and "
    "ppp.c: ppp_upcall() copies 65534 octets over ip_buf"
)
IPCP_ID_BUG = (
    "netutils/pppd/ipcp.c: ipcp_rx() skips the Identifier of a "
    "Configure-Ack"
)
IPCP_REJECT_BUG = (
    "netutils/pppd/ipcp.c: ipcp_rx() sets IPCP_IP_BIT on a "
    "Configure-Reject, but ipcp_task() does not look at it"
)
IPCP_CODE_BUG = (
    "netutils/pppd/ipcp.c: ipcp_rx() handles only the Configure codes"
)
IPCP_STATE_BUG = (
    "netutils/pppd/ppp.c: ppp_upcall() passes IPCP packets to ipcp_rx() "
    "in any phase of the link"
)
PAP_ID_BUG = (
    "netutils/pppd/pap.c: pap_task() sends ppp_id, which it does not change"
)

#: Address, control and more octets of 0xff and 0x03; the FCS of these is
#: 0x00 0x21, the Protocol field of an IP datagram
HEADERS = bytes.fromhex("ff03ff03ffffff03ffffff030303030303")
assert fcs(HEADERS) == struct.pack(">H", IPV4)


@pytest.fixture
def link() -> Iterator[Link]:
    """Run the PPP client on the node; the peer answers nothing.

    :return: the link
    """
    peer = Peer(HOST_DEV)
    try:
        link = Link(peer)
        try:
            yield link
        finally:
            link.close()
    finally:
        peer.close()


def answered(link: Link, ident: int, bad: str) -> List[Frame]:
    """Check that the node still answers a good Configure-Request.

    The node handles frames in order: whatever it sent for the frames
    before is received before the Configure-Ack.

    :param link: the link
    :param ident: Identifier of the Configure-Request
    :param bad: what was sent before, for the message
    :return: other frames received first, without the node's own requests
    """
    peer = link.peer
    start = peer.pos
    peer.send(LCP, CONF_REQ, ident, MRU)
    got = peer.wait(
        lambda f: f.proto == LCP and f.code == CONF_ACK and f.ident == ident
    )
    assert got, f"no Configure-Ack after {bad}"
    return [
        f
        for f in peer.seen(start)[: peer.pos - start - 1]
        if not (f.proto == LCP and f.code in (CONF_REQ, TERM_REQ, ECHO_REQ))
    ]


def lcp_open(link: Link, request: bytes = b"") -> None:
    """Open LCP by hand.

    :param link: the link
    :param request: Options field of the peer's Configure-Request
    """
    got = link.request()
    link.peer.send(LCP, CONF_REQ, 0x51, request)
    ack = link.peer.expect(LCP, CONF_ACK, CONF_NAK, CONF_REJ)
    assert (ack.code, ack.ident) == (CONF_ACK, 0x51), ack
    link.peer.send(LCP, CONF_ACK, got.ident, got.data)


def ipcp_open(link: Link, request: bytes = b"") -> None:
    """Open LCP and IPCP by the peer's automaton.

    :param link: the link
    :param request: Options field of the peer's LCP Configure-Request
    """
    link.peer.start(request)
    link.wait_open()
    link.peer.mark()


# LCP: Configure packets


def test_lcp_configure_request(link: Link) -> None:
    """The node asks for the link and repeats an unanswered request.

    5.1: "An implementation wishing to open a connection MUST transmit a
    Configure-Request."  4.6: "Expiration of the Restart timer causes a
    Timeout event, and retransmission of the corresponding
    Configure-Request".  RFC 1662, 7.1: "The default sending ACCM is
    0xffffffff".

    :param link: the link
    """
    first = link.request()
    options(first.data)
    second = link.request()
    assert second.data == first.data
    for got in (first, second):
        assert got.header
        assert not any(is_control(b) for b in got.raw), got.raw.hex()


@pytest.mark.parametrize(
    "request_options",
    [
        b"",
        MRU,
        ACCM_NONE,
        option(OPT_ACCM, b"\xff\xff\xff\xff"),
        MAGIC,
        PFC + ACFC,
        AUTH_PAP,
        ACFC + MAGIC + AUTH_PAP + MRU + PFC + ACCM_NONE,
    ],
    ids=["none", "mru", "accm-0", "accm-all", "magic", "pfc", "pap", "all"],
)
def test_lcp_configure_ack(link: Link, request_options: bytes) -> None:
    """Acceptable options are acknowledged unchanged.

    5.2: "If every Configuration Option received in a Configure-Request
    is recognizable and all values are acceptable, then the
    implementation MUST transmit a Configure-Ack.  The acknowledged
    Configuration Options MUST NOT be reordered or modified in any way."

    :param link: the link
    :param request_options: Options field
    """
    link.request()
    link.peer.send(LCP, CONF_REQ, 0xA5, request_options)
    got = link.peer.expect(LCP, CONF_ACK, CONF_NAK, CONF_REJ)
    assert (got.code, got.ident) == (CONF_ACK, 0xA5), got
    assert got.data == request_options


@pytest.mark.parametrize(
    "request_options, refused",
    [
        (UNKNOWN, UNKNOWN),
        (MRU + UNKNOWN + MAGIC, UNKNOWN),
        (UNKNOWN2 + PFC + UNKNOWN + ACFC, UNKNOWN2 + UNKNOWN),
    ],
    ids=["only", "between", "two"],
)
def test_lcp_configure_reject(
    link: Link, request_options: bytes, refused: bytes
) -> None:
    """Unknown options, and only those, are rejected.

    5.4: "If some Configuration Options received in a Configure-Request
    are not recognizable or are not acceptable for negotiation (as
    configured by a network administrator), then the implementation MUST
    transmit a Configure-Reject.  [...] All recognizable and negotiable
    Configuration Options are filtered out of the Configure-Reject, but
    otherwise the Configuration Options MUST NOT be reordered or modified
    in any way."

    :param link: the link
    :param request_options: Options field
    :param refused: Options field of the Configure-Reject
    """
    link.request()
    link.peer.send(LCP, CONF_REQ, 0x33, request_options)
    got = link.peer.expect(LCP, CONF_ACK, CONF_NAK, CONF_REJ)
    assert (got.code, got.ident) == (CONF_REJ, 0x33), got
    assert got.data == refused
    assert not answered(link, 0x34, "a Configure-Reject")


@pytest.mark.parametrize(
    "request_options",
    [AUTH_CHAP, MRU + AUTH_CHAP + PFC],
    ids=["only", "between"],
)
def test_lcp_configure_nak(link: Link, request_options: bytes) -> None:
    """CHAP is refused in favour of PAP, the only protocol of the node.

    5.3: "If every instance of the received Configuration Options is
    recognizable, but some values are not acceptable, then the
    implementation MUST transmit a Configure-Nak.  [...] Each
    Configuration Option which is allowed only a single instance MUST be
    modified to a value acceptable to the Configure-Nak sender."

    :param link: the link
    :param request_options: Options field
    """
    link.request()
    link.peer.send(LCP, CONF_REQ, 0x44, request_options)
    got = link.peer.expect(LCP, CONF_ACK, CONF_NAK, CONF_REJ)
    assert (got.code, got.ident) == (CONF_NAK, 0x44), got
    assert got.data == AUTH_PAP
    link.peer.send(LCP, CONF_REQ, 0x45, AUTH_PAP)
    got = link.peer.expect(LCP, CONF_ACK, CONF_NAK, CONF_REJ)
    assert (got.code, got.ident, got.data) == (CONF_ACK, 0x45, AUTH_PAP)


def test_lcp_accm_partial(link: Link) -> None:
    """A map of XON and XOFF only is accepted or answered with a Nak.

    5.3: "Each Configuration Option which is allowed only a single
    instance MUST be modified to a value acceptable to the Configure-Nak
    sender."

    :param link: the link
    """
    request = option(OPT_ACCM, struct.pack(">I", 1 << XON | 1 << XOFF))
    link.request()
    link.peer.send(LCP, CONF_REQ, 0x10, request)
    got = link.peer.expect(LCP, CONF_ACK, CONF_NAK, CONF_REJ)
    if got.code == CONF_NAK:
        assert [kind for kind, _ in options(got.data)] == [OPT_ACCM]
        request = got.data
        link.peer.send(LCP, CONF_REQ, 0x11, request)
        got = link.peer.expect(LCP, CONF_ACK, CONF_NAK, CONF_REJ)
    assert (got.code, got.data) == (CONF_ACK, request), got


def test_lcp_ack_wrong_identifier(link: Link) -> None:
    """A Configure-Ack with another Identifier does not open the link.

    5.2: "On reception of a Configure-Ack, the Identifier field MUST match
    that of the last transmitted Configure-Request.  [...] Invalid packets
    are silently discarded."

    :param link: the link
    """
    got = link.request()
    link.peer.send(LCP, CONF_ACK, got.ident + 1, got.data)
    assert not answered(link, 0x20, "a Configure-Ack with a wrong id")
    assert link.request().data == got.data


@bug(ACK_OPTIONS_BUG)
def test_lcp_ack_wrong_options(link: Link) -> None:
    """A Configure-Ack with other options does not open the link.

    5.2: "Additionally, the Configuration Options in a Configure-Ack MUST
    exactly match those of the last transmitted Configure-Request.
    Invalid packets are silently discarded."

    :param link: the link
    """
    got = link.request()
    link.peer.send(LCP, CONF_REQ, 0x20)
    link.peer.expect(LCP, CONF_ACK)
    link.peer.send(LCP, CONF_ACK, got.ident, got.data + MAGIC)
    after = link.peer.wait(lambda f: f.code == CONF_REQ, 15)
    assert after, "no Configure-Request"
    if after.proto == IPCP:
        raise KnownBugError("LCP opened by a Configure-Ack of other options")
    assert after.proto == LCP


def test_lcp_nak_received(link: Link) -> None:
    """The request after a Configure-Nak has a new Identifier.

    5.1: "The Identifier field MUST be changed whenever the contents of
    the Options field changes, and whenever a valid reply has been
    received for a previous request."

    :param link: the link
    """
    got = link.request()
    link.peer.send(LCP, CONF_NAK, got.ident, ACCM_NONE)
    again = link.request()
    assert again.ident != got.ident
    link.peer.send(LCP, CONF_REQ, 0x20)
    link.peer.expect(LCP, CONF_ACK)
    link.peer.send(LCP, CONF_ACK, again.ident, again.data)
    assert link.peer.expect(IPCP, CONF_REQ)


@bug(REJECT_BUG)
def test_lcp_reject_received(link: Link) -> None:
    """A rejected option is not requested again.

    5.4: "Reception of a valid Configure-Reject indicates that when a new
    Configure-Request is sent, it MUST NOT include any of the
    Configuration Options listed in the Configure-Reject."

    :param link: the link
    """
    got = link.request()
    asked = options(got.data)
    assert asked, "the node requests no option"
    link.peer.send(LCP, CONF_REJ, got.ident, option(*asked[0]))
    again = link.request()
    assert again.ident != got.ident
    if asked[0][0] in [kind for kind, _ in options(again.data)]:
        raise KnownBugError(f"rejected {asked[0]} requested again")


@bug(RENEGOTIATION_BUG)
def test_lcp_renegotiation(link: Link) -> None:
    """A Configure-Request on an open link starts a new negotiation.

    3.4: "The receipt of the LCP Configure-Request causes a return to the
    Link Establishment phase from the Network-Layer Protocol phase or
    Authentication phase."  4.1, state Opened, RCR+: "tld,scr,sca/8": a
    Configure-Request and a Configure-Ack are sent.

    :param link: the link
    """
    ipcp_open(link)
    link.peer.running = False
    link.peer.send(LCP, CONF_REQ, 0x77, MRU)
    got = link.peer.expect(LCP, CONF_ACK)
    assert (got.ident, got.data) == (0x77, MRU)
    start = link.peer.pos
    after = link.peer.wait(lambda f: f.code == CONF_REQ, 15)
    seen = [f for f in link.peer.seen(start) if f.proto == LCP]
    if after and after.proto == IPCP and not seen:
        raise KnownBugError("no Configure-Request, LCP regarded as open")
    assert after and after.proto == LCP, after


# LCP: malformed packets


@bug(LENGTH_BUG)
@pytest.mark.parametrize(
    "length", [0, 3, 200], ids=["zero", "short", "beyond"]
)
def test_lcp_invalid_length(link: Link, length: int) -> None:
    """A Configure-Request with an invalid Length is discarded.

    5: "When a packet is received with an invalid Length field, the packet
    is silently discarded without affecting the automaton."

    :param link: the link
    :param length: Length field of a packet of 8 octets
    """
    link.request()
    bad = struct.pack(">BBH", CONF_REQ, 0x60, length) + MRU
    link.peer.write(encode(LCP, bad))
    with link.survives():
        got = answered(link, 0x61, f"Length {length}")
    if got:
        raise KnownBugError(f"answered with {[f.info.hex() for f in got]}")


@bug(OPTION_LENGTH_BUG)
@pytest.mark.parametrize("size", [0, 40], ids=["zero", "beyond"])
def test_lcp_invalid_option_length(link: Link, size: int) -> None:
    """The node survives an option with an invalid Length.

    5.1: "Upon reception of a Configure-Request, an appropriate reply MUST
    be transmitted", here to the good request that follows.  6: "When the
    Data field is indicated by the Length to extend beyond the end of the
    Information field, the entire packet is silently discarded without
    affecting the automaton."

    :param link: the link
    :param size: Length field of the option
    """
    link.request()
    bad = bytes([OPT_MRU, size]) + b"\x05\xdc"
    link.peer.send(LCP, CONF_REQ, 0x60, bad)
    with link.survives():
        got = answered(link, 0x61, f"option Length {size}")
    if size and got:
        raise KnownBugError(f"answered with {[f.info.hex() for f in got]}")


def test_lcp_padding(link: Link) -> None:
    """Octets after the Length are ignored.

    5: "Octets outside the range of the Length field are treated as
    padding and are ignored on reception."

    :param link: the link
    """
    link.request()
    info = packet(CONF_REQ, 0x62, MAGIC) + UNKNOWN + bytes(8)
    link.peer.write(encode(LCP, info))
    got = link.peer.expect(LCP, CONF_ACK, CONF_NAK, CONF_REJ)
    assert (got.code, got.ident, got.data) == (CONF_ACK, 0x62, MAGIC)


# LCP: other codes


def test_lcp_terminate_request(link: Link) -> None:
    """Terminate-Request is acknowledged, with and without data.

    5.5: "Upon reception of a Terminate-Request, a Terminate-Ack MUST be
    transmitted."  "On reception, the Identifier field of the
    Terminate-Request is copied into the Identifier field of the
    Terminate-Ack packet."

    :param link: the link
    """
    lcp_open(link)
    link.peer.send(LCP, TERM_REQ, 0x42, b"bye")
    assert link.peer.expect(LCP, TERM_ACK).ident == 0x42


@bug(CODE_REJECT_BUG)
def test_lcp_code_reject(link: Link) -> None:
    """An unknown Code is reported.

    5.6: "Reception of a LCP packet with an unknown Code indicates that
    the peer is operating with a different version.  This MUST be reported
    back to the sender of the unknown Code by transmitting a Code-Reject."

    :param link: the link
    """
    lcp_open(link)
    bad = packet(0x7F, 0x42, b"what")
    link.peer.write(encode(LCP, bad))
    link.peer.send(LCP, ECHO_REQ, 0x43, bytes(4))
    got = link.peer.expect(LCP, CODE_REJ, ECHO_REP)
    if got.code == ECHO_REP:
        raise KnownBugError("no Code-Reject")
    assert got.data == bad


def test_lcp_protocol_reject(link: Link) -> None:
    """A packet of an unsupported protocol is returned.

    5.7: "If the LCP automaton is in the Opened state, then this MUST be
    reported back to the peer by transmitting a Protocol-Reject."

    :param link: the link
    """
    lcp_open(link)
    info = packet(CONF_REQ, 0x42, option(1, bytes(range(8))))
    link.peer.write(encode(IPV6CP, info))
    got = link.peer.expect(LCP, PROTO_REJ)
    assert got.data == struct.pack(">H", IPV6CP) + info


@bug(PROTOCOL_ID_BUG)
def test_lcp_protocol_reject_identifier(link: Link) -> None:
    """Each Protocol-Reject has another Identifier.

    5.7: "The Identifier field MUST be changed for each Protocol-Reject
    sent."

    :param link: the link
    """
    lcp_open(link)
    idents = []
    for _ in range(2):
        link.peer.write(encode(IPV6CP, packet(CONF_REQ, 0x42)))
        idents.append(link.peer.expect(LCP, PROTO_REJ).ident)
    if idents[0] == idents[1]:
        raise KnownBugError(f"identifiers {idents}")


@bug(PROTOCOL_STATE_BUG)
def test_lcp_protocol_reject_not_opened(link: Link) -> None:
    """No Protocol-Reject is sent before LCP is opened.

    3.4: "Any non-LCP packets received during this phase MUST be silently
    discarded."  5.7: "Protocol-Reject packets can only be sent in the LCP
    Opened state."

    :param link: the link
    """
    link.request()
    link.peer.write(encode(IPV6CP, packet(CONF_REQ, 0x42)))
    got = answered(link, 0x43, "a packet of an unknown protocol")
    if [f.code for f in got] == [PROTO_REJ]:
        raise KnownBugError("Protocol-Reject in the establishment phase")
    assert not got


@pytest.mark.parametrize(
    "data",
    [b"", b"x", bytes(range(256)), bytes(range(256)) * 3],
    ids=["0", "1", "256", "768"],
)
def test_lcp_echo_reply(link: Link, data: bytes) -> None:
    """Echo-Request is answered with its Identifier and Data.

    5.8: "Upon reception of an Echo-Request in the LCP Opened state, an
    Echo-Reply MUST be transmitted."  "Until the Magic-Number
    Configuration Option has been successfully negotiated, the
    Magic-Number MUST be transmitted as zero."  The node does not
    negotiate its own.

    :param link: the link
    :param data: Data field
    """
    lcp_open(link, MAGIC)
    link.peer.send(LCP, ECHO_REQ, 0x99, MAGIC[2:] + data)
    got = link.peer.expect(LCP, ECHO_REP)
    assert got.ident == 0x99
    assert got.data == bytes(4) + data


def test_lcp_echo_not_opened(link: Link) -> None:
    """Echo-Request before LCP is opened gets no reply.

    5.8: "Echo-Request and Echo-Reply packets MUST only be sent in the LCP
    Opened state."

    :param link: the link
    """
    link.request()
    link.peer.send(LCP, ECHO_REQ, 0x99, bytes(4))
    assert not answered(link, 0x43, "Echo-Request")


def test_lcp_echo_request(link: Link) -> None:
    """The node's own Echo-Requests change Identifier after a reply.

    5.8: "On transmission, the Identifier field MUST be changed whenever
    the content of the Data field changes, and whenever a valid reply has
    been received for a previous request."  "[...] the Magic-Number MUST
    be transmitted as zero."

    :param link: the link
    """
    ipcp_open(link)
    first = link.peer.expect(LCP, ECHO_REQ, timeout=60)
    second = link.peer.expect(LCP, ECHO_REQ, timeout=60)
    assert first.data[:4] == second.data[:4] == bytes(4)
    assert first.ident != second.ident


def test_lcp_discard_request(link: Link) -> None:
    """Discard-Request gets no answer.

    5.9: "On reception, the receiver MUST silently discard any
    Discard-Request that it receives."

    :param link: the link
    """
    lcp_open(link)
    link.peer.send(LCP, DISCARD_REQ, 0x42, bytes(4) + b"discard")
    link.peer.send(LCP, ECHO_REQ, 0x43, bytes(4))
    start = link.peer.pos
    assert link.peer.expect(LCP, ECHO_REP).ident == 0x43
    got = [f for f in link.peer.seen(start) if f.proto == LCP]
    assert [f.code for f in got] == [ECHO_REP], got


@bug(MRU_BUG)
def test_lcp_full_mru(link: Link) -> None:
    """A packet of 1500 octets is received.

    6.1: "The default value is 1500 octets.  If smaller packets are
    requested, an implementation MUST still be able to receive the full
    1500 octet information field in case link synchronization is lost."

    :param link: the link
    """
    lcp_open(link)
    data = bytes(i * 7 & 0xFF for i in range(1500 - 8))
    link.peer.send(LCP, ECHO_REQ, 0x42, bytes(4) + data)
    link.peer.send(LCP, ECHO_REQ, 0x43, bytes(4))
    got = link.peer.expect(LCP, ECHO_REP)
    if got.ident == 0x43:
        raise KnownBugError("frame of 1500 octets dropped")
    assert got.data == bytes(4) + data


def test_lcp_framing_after_options(link: Link) -> None:
    """LCP keeps the default framing once options are negotiated.

    5: "Regardless of which Configuration Options are enabled, all LCP
    Link Configuration, Link Termination, and Code-Reject packets (codes 1
    through 7) are always sent as if no Configuration Options were
    negotiated."

    :param link: the link
    """
    ipcp_open(link, ACCM_NONE + PFC + ACFC)
    link.peer.running = False
    link.peer.send(LCP, TERM_REQ, 0x07)
    got = link.peer.expect(LCP, TERM_ACK)
    assert got.header
    assert not any(is_control(b) for b in got.raw), got.raw.hex()


# RFC 1662: framing


def test_frame_bad_fcs(link: Link) -> None:
    """A frame with a wrong FCS is discarded, the next one is handled.

    RFC 1662, C: "A good frame is indicated by this "good FCS" value."

    :param link: the link
    """
    link.request()
    data = bytearray(body(LCP, packet(CONF_REQ, 0x21, MRU)))
    data[-1] ^= 0x01
    flag = bytes([FLAG])
    link.peer.write(flag + stuff(bytes(data), is_control) + flag)
    data[-1] ^= 0x01
    data[5] ^= 0x80
    link.peer.write(flag + stuff(bytes(data), is_control) + flag)
    assert not answered(link, 0x22, "a bad FCS")


def test_frame_escaped_octets(link: Link) -> None:
    """Every octet a transmitter may escape is unescaped.

    RFC 1662, 4.2: "Receiving implementations MUST correctly process all
    Control Escape sequences."  7.1: "The transmitter MAY also send octets
    with values in the range 0x40 through 0xff (except 0x5e) in Control
    Escape format."

    :param link: the link
    """
    lcp_open(link)
    data = bytes(4) + bytes(range(256))
    link.peer.write(
        encode(
            LCP,
            packet(ECHO_REQ, 0x42, data),
            lambda b: b < 0x20 or (b >= 0x40 and b != 0x5E),
        )
    )
    got = link.peer.expect(LCP, ECHO_REP)
    assert (got.ident, got.data) == (0x42, data)


@bug(CONTROL_BUG)
def test_frame_inserted_control(link: Link) -> None:
    """Control characters the line inserts are removed.

    RFC 1662, 4.2: "On reception, prior to FCS computation, each octet
    with value less than hexadecimal 0x20 is checked.  If it is flagged in
    the receiving ACCM, it is simply removed (it may have been inserted by
    intervening data communications equipment)."  The node asks for the
    map 0xffffffff.

    :param link: the link
    """
    link.request()
    line = encode(LCP, packet(CONF_REQ, 0x21, MRU))
    link.peer.write(line[:9] + bytes([XOFF, XON]) + line[9:])
    link.peer.send(LCP, CONF_REQ, 0x22, MRU)
    got = link.peer.expect(LCP, CONF_ACK)
    if got.ident == 0x22:
        raise KnownBugError("frame with an inserted XOFF, XON dropped")
    assert (got.ident, got.data) == (0x21, MRU)


def test_frame_abort(link: Link) -> None:
    """A frame that ends with the escape octet is discarded.

    RFC 1662, 4.3: "Frames which are too short (less than 4 octets when
    using the 16-bit FCS), or which end with a Control Escape octet
    followed immediately by a closing Flag Sequence, [...] are silently
    discarded".

    :param link: the link
    """
    link.request()
    line = encode(LCP, packet(CONF_REQ, 0x21, MRU))
    link.peer.write(line[:-1] + bytes([ESCAPE, FLAG]))
    assert not answered(link, 0x22, "an aborted frame")


def test_frame_shared_flag(link: Link) -> None:
    """Frames that share one flag are all handled.

    RFC 1662, 3.1: "Only one Flag Sequence is required between two frames.
    Two consecutive Flag Sequences constitute an empty frame, which is
    silently discarded, and not counted as a FCS error."

    :param link: the link
    """
    lcp_open(link)
    line = bytes([FLAG] * 5)
    for ident in range(5):
        line += encode(LCP, packet(ECHO_REQ, ident, bytes(4)))[1:]
    link.peer.write(line)
    for ident in range(5):
        assert link.peer.expect(LCP, ECHO_REP).ident == ident


@pytest.mark.parametrize("data", [b"", b"\xff\x03"], ids=["fcs", "header"])
def test_frame_short(link: Link, data: bytes) -> None:
    """A frame of nothing but an FCS is discarded.

    RFC 1662, 4.3: "Frames which are too short (less than 4 octets when
    using the 16-bit FCS) [...] are silently discarded".  With the address
    and control fields the frame has no Protocol field.

    :param link: the link
    :param data: octets before the FCS
    """
    ipcp_open(link)
    # The last good frame is an IP datagram
    node(f"ping -c 1 -W 5000 {HOST_ADDR}", r"1 received")
    link.peer.mark()
    flag = bytes([FLAG])
    link.peer.write(flag + stuff(data + fcs(data), is_control) + flag)
    link.peer.send(LCP, ECHO_REQ, 0x42, bytes(4))
    got = link.peer.wait(lambda f: f.code == ECHO_REP and f.ident == 0x42)
    assert got, "no Echo-Reply after a frame without Protocol"


@bug(HEADER_BUG)
def test_frame_header_octets(link: Link) -> None:
    """A frame of 0xff and 0x03 octets only is no IP datagram.

    2: "[...] all Protocols MUST be assigned such that the least
    significant bit of the most significant octet equals "0".  Frames
    received which don't comply with these rules MUST be treated as having
    an unrecognized Protocol."  Here the Protocol field starts with 0xff
    or 0x03.

    :param link: the link
    """
    ipcp_open(link)
    flag = bytes([FLAG])
    data = HEADERS + fcs(HEADERS)
    link.peer.write(flag + stuff(data, is_control) + flag)
    link.peer.send(LCP, ECHO_REQ, 0x42, bytes(4))
    with link.survives():
        got = link.peer.wait(lambda f: f.code == ECHO_REP and f.ident == 0x42)
        assert got, "no Echo-Reply after a frame of 0xff and 0x03"


# RFC 1332: IPCP


def test_ipcp_address(link: Link) -> None:
    """The node asks for an address and uses the one it is given.

    RFC 1332, 3.3: "If all four octets are set to zero, it indicates a
    request that the peer provide the IP-Address information."  "The peer
    can provide this information by NAKing the option, and returning a
    valid IP-address."  RFC 1661, 5.1: "The Identifier field MUST be
    changed whenever the contents of the Options field changes".

    :param link: the link
    """
    lcp_open(link)
    first = link.peer.expect(IPCP, CONF_REQ)
    assert options(first.data) == [(OPT_ADDRESS, bytes(4))]
    address = option(OPT_ADDRESS, socket.inet_aton(NODE_ADDR))
    link.peer.send(IPCP, CONF_NAK, first.ident, address)
    second = link.peer.expect(IPCP, CONF_REQ)
    assert second.data == address
    assert second.ident != first.ident
    link.peer.send(IPCP, CONF_ACK, second.ident, second.data)
    link.peer.send(IPCP, CONF_REQ, 0x31, ADDRESS)
    got = link.peer.expect(IPCP, CONF_ACK, CONF_NAK, CONF_REJ)
    assert (got.code, got.ident, got.data) == (CONF_ACK, 0x31, ADDRESS)
    node("ifconfig ppp0", rf"inet addr:{NODE_ADDR} DRaddr:{HOST_ADDR}")


@pytest.mark.parametrize(
    "request_options, refused",
    [
        (COMPRESSION + ADDRESS, COMPRESSION),
        (ADDRESS + DNS, DNS),
        (DNS + ADDRESS + COMPRESSION, DNS + COMPRESSION),
    ],
    ids=["compression", "dns", "both"],
)
def test_ipcp_configure_reject(
    link: Link, request_options: bytes, refused: bytes
) -> None:
    """Options the node does not support, and only those, are rejected.

    5.4 (see :func:`test_lcp_configure_reject`); RFC 1332, 2: "The IP
    Control Protocol is exactly the same as the Link Control Protocol".

    :param link: the link
    :param request_options: Options field
    :param refused: Options field of the Configure-Reject
    """
    lcp_open(link)
    link.peer.expect(IPCP, CONF_REQ)
    link.peer.send(IPCP, CONF_REQ, 0x31, request_options)
    got = link.peer.expect(IPCP, CONF_ACK, CONF_NAK, CONF_REJ)
    assert (got.code, got.ident, got.data) == (CONF_REJ, 0x31, refused)


@bug(IPCP_ID_BUG)
def test_ipcp_ack_wrong_identifier(link: Link) -> None:
    """A Configure-Ack with another Identifier is discarded.

    5.2: "On reception of a Configure-Ack, the Identifier field MUST match
    that of the last transmitted Configure-Request.  [...] Invalid packets
    are silently discarded."  The unanswered request is repeated.

    :param link: the link
    """
    lcp_open(link)
    got = link.peer.expect(IPCP, CONF_REQ)
    link.peer.send(IPCP, CONF_ACK, got.ident + 1, got.data)
    again = link.peer.wait(
        lambda f: f.proto == IPCP and f.code == CONF_REQ, 15
    )
    if not again:
        raise KnownBugError("IPCP opened by a Configure-Ack of another id")


@bug(IPCP_REJECT_BUG)
def test_ipcp_reject_received(link: Link) -> None:
    """A rejected IP-Address option is not requested again.

    5.4: "Reception of a valid Configure-Reject indicates that when a new
    Configure-Request is sent, it MUST NOT include any of the
    Configuration Options listed in the Configure-Reject."

    :param link: the link
    """
    lcp_open(link)
    got = link.peer.expect(IPCP, CONF_REQ)
    link.peer.send(IPCP, CONF_REJ, got.ident, got.data)
    again = link.peer.expect(IPCP, CONF_REQ)
    if OPT_ADDRESS in [kind for kind, _ in options(again.data)]:
        raise KnownBugError("rejected IP-Address requested again")


@bug(IPCP_CODE_BUG)
def test_ipcp_terminate_request(link: Link) -> None:
    """IPCP can be closed by the peer.

    5.5: "Upon reception of a Terminate-Request, a Terminate-Ack MUST be
    transmitted."  RFC 1332, 2: "The IP Control Protocol is exactly the
    same as the Link Control Protocol".

    :param link: the link
    """
    ipcp_open(link)
    link.peer.running = False
    link.peer.send(IPCP, TERM_REQ, 0x42)
    link.peer.send(LCP, ECHO_REQ, 0x43, bytes(4))
    got = link.peer.wait(lambda f: f.code in (TERM_ACK, ECHO_REP))
    assert got
    if got.proto == LCP:
        raise KnownBugError("no Terminate-Ack for IPCP")
    assert (got.code, got.ident) == (TERM_ACK, 0x42)


@bug(IPCP_CODE_BUG)
def test_ipcp_code_reject(link: Link) -> None:
    """An unknown IPCP Code is reported.

    5.6: "This MUST be reported back to the sender of the unknown Code by
    transmitting a Code-Reject."  RFC 1332, 2: "Other Codes should be
    treated as unrecognized and should result in Code-Rejects."

    :param link: the link
    """
    lcp_open(link)
    link.peer.expect(IPCP, CONF_REQ)
    bad = packet(ECHO_REQ, 0x42, bytes(4))
    link.peer.write(encode(IPCP, bad))
    link.peer.send(LCP, ECHO_REQ, 0x43, bytes(4))
    got = link.peer.wait(lambda f: f.code in (CODE_REJ, ECHO_REP))
    assert got
    if got.proto == LCP:
        raise KnownBugError("no Code-Reject for IPCP")
    assert (got.code, got.data) == (CODE_REJ, bad)


@bug(IPCP_STATE_BUG)
def test_ipcp_before_lcp(link: Link) -> None:
    """IPCP is not answered while the link is being established.

    3.4: "Any non-LCP packets received during this phase MUST be silently
    discarded."

    :param link: the link
    """
    link.request()
    link.peer.send(IPCP, CONF_REQ, 0x31, ADDRESS)
    got = answered(link, 0x43, "IPCP")
    if [(f.proto, f.code) for f in got] == [(IPCP, CONF_ACK)]:
        raise KnownBugError("IPCP answered before LCP is opened")
    assert not got


# RFC 1334: PAP


def pap_request(link: Link, timeout: float = 15.0) -> Frame:
    """Wait for the next Authenticate-Request.

    :param link: the link
    :param timeout: seconds
    :return: frame
    """
    got = link.peer.expect(PAP, AUTH_REQ, timeout=timeout)
    user, password = USER.encode(), PASSWORD.encode()
    assert got.data == (
        bytes([len(user)]) + user + bytes([len(password)]) + password
    )
    return got


@pytest.mark.parametrize(
    "message",
    [b"", b"Welcome", b"x" * 255],
    ids=["none", "text", "255"],
)
def test_pap_accepted(link: Link, message: bytes) -> None:
    """IPCP starts once the node's name and password are accepted.

    RFC 1334, 2.2.1: "The link peer MUST transmit a PAP packet with the
    Code field set to 1 (Authenticate-Request) during the Authentication
    phase."  2.2.2: "The Message field is zero or more octets, and its
    contents are implementation dependent.  It is intended to be human
    readable, and MUST NOT affect operation of the protocol."

    :param link: the link
    :param message: Message field of the Authenticate-Ack
    """
    lcp_open(link, AUTH_PAP)
    got = pap_request(link)
    assert not [f for f in link.peer.seen() if f.proto == IPCP]
    data = bytes([len(message)]) + message
    link.peer.send(PAP, AUTH_ACK, got.ident, data)
    assert link.peer.expect(IPCP, CONF_REQ)


def test_pap_repeated(link: Link) -> None:
    """An unanswered Authenticate-Request is repeated.

    RFC 1334, 2.2.1: "The Authenticate-Request packet MUST be repeated
    until a valid reply packet is received, or an optional retry counter
    expires."

    :param link: the link
    """
    lcp_open(link, AUTH_PAP)
    pap_request(link)
    pap_request(link)


@bug(PAP_ID_BUG)
def test_pap_identifier(link: Link) -> None:
    """Each Authenticate-Request has another Identifier.

    RFC 1334, 2.2.1: "The Identifier field MUST be changed each time an
    Authenticate-Request packet is issued."

    :param link: the link
    """
    lcp_open(link, AUTH_PAP)
    idents = [pap_request(link).ident, pap_request(link).ident]
    if idents[0] == idents[1]:
        raise KnownBugError(f"identifiers {idents}")


def test_pap_refused(link: Link) -> None:
    """After an Authenticate-Nak IPCP does not start, a new link does.

    3.5: "Advancement from the Authentication phase to the Network-Layer
    Protocol phase MUST NOT occur until authentication has completed."
    The peer then accepts the same name and password.

    :param link: the link
    """
    lcp_open(link, AUTH_PAP)
    got = pap_request(link)
    link.peer.send(PAP, AUTH_NAK, got.ident, b"\x06Denied")
    link.request()
    assert not [f for f in link.peer.seen() if f.proto == IPCP]
    link.peer.start(credentials=(USER.encode(), PASSWORD.encode()))
    link.wait_open()


@bug(IPCP_STATE_BUG)
def test_pap_ipcp_before_auth(link: Link) -> None:
    """IPCP is not answered during authentication.

    3.5: "Only Link Control Protocol, authentication protocol, and link
    quality monitoring packets are allowed during this phase.  All other
    packets received during this phase MUST be silently discarded."

    :param link: the link
    """
    lcp_open(link, AUTH_PAP)
    pap_request(link)
    link.peer.send(IPCP, CONF_REQ, 0x31, ADDRESS)
    link.peer.send(LCP, ECHO_REQ, 0x43, bytes(4))
    got = link.peer.wait(
        lambda f: (f.proto, f.code) in ((IPCP, CONF_ACK), (LCP, ECHO_REP))
    )
    assert got
    if got.proto == IPCP:
        raise KnownBugError("IPCP answered before authentication")
