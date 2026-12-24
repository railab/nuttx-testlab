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

"""Host end of a PPP link on a serial line, written from the RFCs.

Framing: RFC 1662 (octet-stuffed, 16-bit FCS).  Link control: RFC 1661.
Address negotiation: RFC 1332.  Password authentication: RFC 1334.

Until :meth:`Peer.start` the peer only records frames and the test sends
what it wants.  Afterwards it negotiates by itself and passes IPv4
datagrams between the link and the TUN interface of ``testenv/ppp.sh``.
"""

import fcntl
import os
import queue
import select
import socket
import struct
import threading
import time
from typing import Callable, List, NamedTuple, Optional, Tuple

import serial

FLAG = 0x7E
ESCAPE = 0x7D

# Protocol field values

IPV4 = 0x0021
IPCP = 0x8021
LCP = 0xC021
PAP = 0xC023

# LCP codes (RFC 1661, 5); IPCP uses 1 to 7

CONF_REQ = 1
CONF_ACK = 2
CONF_NAK = 3
CONF_REJ = 4
TERM_REQ = 5
TERM_ACK = 6
CODE_REJ = 7
PROTO_REJ = 8
ECHO_REQ = 9
ECHO_REP = 10
DISCARD_REQ = 11

# PAP codes (RFC 1334, 2.2)

AUTH_REQ = 1
AUTH_ACK = 2
AUTH_NAK = 3

# LCP options (RFC 1661, 6; RFC 1662, 7.1)

OPT_MRU = 1
OPT_ACCM = 2
OPT_AUTH = 3
OPT_MAGIC = 5
OPT_PFC = 7
OPT_ACFC = 8

# IPCP options (RFC 1332, 3)

OPT_COMPRESSION = 2
OPT_ADDRESS = 3

#: Default Async-Control-Character-Map: every control character
ACCM_ALL = 0xFFFFFFFF

HOST_ADDR = "10.64.64.1"
NODE_ADDR = "10.64.64.2"
TUN_DEV = "tl-ppp0"

TUNSETIFF = 0x400454CA
IFF_TUN = 0x0001
IFF_NO_PI = 0x1000

#: Octets per second of a line with 115200 baud, 8N1
LINE_RATE = 11520

#: Octets written at once, the size of a UART FIFO
BURST = 16

#: Restart timer (RFC 1661, 4.6: "SHOULD default to three (3) seconds")
RESTART = 3.0


def _crc(data: bytes) -> int:
    """Return the 16-bit FCS register after ``data`` (RFC 1662, C.2).

    :param data: octets
    :return: register, preset to all ones, not complemented
    """
    reg = 0xFFFF
    for byte in data:
        reg ^= byte
        for _ in range(8):
            reg = (reg >> 1) ^ (0x8408 if reg & 1 else 0)
    return reg


#: Register over a good frame and its FCS (RFC 1662, C.2: PPPGOODFCS16)
GOOD_FCS = 0xF0B8


def fcs(data: bytes) -> bytes:
    """Return the FCS of ``data``, least significant octet first.

    :param data: address to information field
    :return: two octets
    """
    return struct.pack("<H", _crc(data) ^ 0xFFFF)


assert _crc(b"123456789" + fcs(b"123456789")) == GOOD_FCS


def stuff(data: bytes, escaped: Callable[[int], bool]) -> bytes:
    """Apply the transparency procedure (RFC 1662, 4.2).

    :param data: octets between two flags
    :param escaped: tells which octets to escape besides 0x7d and 0x7e
    :return: octets on the line
    """
    out = bytearray()
    for byte in data:
        if byte in (FLAG, ESCAPE) or escaped(byte):
            out += bytes([ESCAPE, byte ^ 0x20])
        else:
            out.append(byte)
    return bytes(out)


def is_control(byte: int) -> bool:
    """Tell if an octet is in the default ACCM.

    :param byte: octet
    :return: True for 0x00 to 0x1f
    """
    return byte < 0x20


def body(proto: int, info: bytes) -> bytes:
    """Return a frame before the transparency procedure, without flags.

    :param proto: Protocol field
    :param info: Information field
    :return: address, control, protocol, information, FCS
    """
    data = b"\xff\x03" + struct.pack(">H", proto) + info
    return data + fcs(data)


def encode(
    proto: int,
    info: bytes,
    escaped: Callable[[int], bool] = is_control,
) -> bytes:
    """Encode one frame with both flags.

    :param proto: Protocol field
    :param info: Information field
    :param escaped: octets to escape, default ACCM if not given
    :return: octets on the line
    """
    flag = bytes([FLAG])
    return flag + stuff(body(proto, info), escaped) + flag


def packet(code: int, ident: int, data: bytes = b"") -> bytes:
    """Encode an LCP, IPCP or PAP packet.

    :param code: Code field
    :param ident: Identifier field
    :param data: Data field
    :return: packet
    """
    return struct.pack(">BBH", code, ident & 0xFF, len(data) + 4) + data


def option(kind: int, data: bytes = b"") -> bytes:
    """Encode a configuration option.

    :param kind: Type field
    :param data: Data field
    :return: option
    """
    return bytes([kind, len(data) + 2]) + data


def options(data: bytes) -> List[Tuple[int, bytes]]:
    """Decode a list of configuration options.

    :param data: Options field
    :return: (type, data) of each option
    """
    found = []
    while data:
        assert len(data) >= 2 and 2 <= data[1] <= len(data), data.hex()
        found.append((data[0], data[2 : data[1]]))
        data = data[data[1] :]
    return found


class Frame(NamedTuple):
    """One frame with a good FCS."""

    proto: int
    info: bytes
    #: octets between the flags as received
    raw: bytes
    #: True if the address and control fields are present
    header: bool

    @property
    def code(self) -> int:
        """Return the Code field.

        :return: code, -1 for an IP datagram
        """
        return self.info[0] if self.proto != IPV4 and self.info else -1

    @property
    def ident(self) -> int:
        """Return the Identifier field.

        :return: identifier
        """
        return self.info[1]

    @property
    def data(self) -> bytes:
        """Return the Data field, without padding.

        :return: octets
        """
        size: int = struct.unpack(">H", self.info[2:4])[0]
        assert 4 <= size <= len(self.info), self.info.hex()
        return self.info[4:size]


def decode(raw: bytes, accm: int = ACCM_ALL) -> Optional[Frame]:
    """Decode the octets between two flags.

    RFC 1662, 4.2: an octet below 0x20 that is flagged in the receiving
    ACCM is removed.

    :param raw: octets
    :param accm: receiving ACCM
    :return: frame, None if it is invalid
    """
    out = bytearray()
    pos = 0
    while pos < len(raw):
        byte = raw[pos]
        pos += 1
        if byte == ESCAPE:
            if pos == len(raw):
                return None
            out.append(raw[pos] ^ 0x20)
            pos += 1
        elif byte >= 0x20 or not accm >> byte & 1:
            out.append(byte)
    if len(out) < 4 or _crc(bytes(out)) != GOOD_FCS:
        return None
    data = bytes(out[:-2])
    header = data.startswith(b"\xff\x03")
    if header:
        data = data[2:]
    if len(data) < 2:
        return None
    return Frame(data[0] << 8 | data[1], data[2:], raw, header)


class _Layer:
    """Negotiation state of LCP or IPCP."""

    def __init__(self, proto: int, wanted: bytes) -> None:
        """Set up a layer.

        :param proto: Protocol field
        :param wanted: Options field of our Configure-Request
        """
        self.proto = proto
        self.wanted = wanted
        self.ident = 0
        self.reset()

    def reset(self) -> None:
        """Forget the negotiation."""
        self.request = self.wanted
        self.sent = 0.0
        self.acked = False
        self.acking = False

    @property
    def opened(self) -> bool:
        """Tell if both sides are configured.

        :return: True in the Opened state
        """
        return self.acked and self.acking


class Peer:
    """The host end of the line; a thread receives and negotiates."""

    def __init__(self, device: str) -> None:
        """Open the port and discard what is left on the line.

        :param device: host serial device
        """
        self.port = serial.Serial(device, 115200, timeout=0.3)
        while self.port.read(4096):
            pass
        self.port.timeout = 0.05
        self.lock = threading.Condition(threading.RLock())
        self.frames: List[Frame] = []
        self.pos = 0
        self.wire = bytearray()
        self.running = False
        self.cut = False
        self.credentials: Optional[Tuple[bytes, bytes]] = None
        self.filter: Callable[[bytes], bytes] = bytes
        self.escaped: Callable[[int], bool] = is_control
        self.accm = ACCM_ALL
        self.lcp = _Layer(LCP, b"")
        address = option(OPT_ADDRESS, socket.inet_aton(HOST_ADDR))
        self.ipcp = _Layer(IPCP, address)
        self.authorized = False
        self.tun = -1
        self.chunk = bytearray()
        self.queue: "queue.Queue[bytes]" = queue.Queue()
        self.stop = threading.Event()
        self.threads = [
            threading.Thread(target=self._drain, daemon=True),
            threading.Thread(target=self._feed, daemon=True),
        ]
        for thread in self.threads:
            thread.start()

    def close(self) -> None:
        """Stop the threads and close the port."""
        self.stop.set()
        for thread in self.threads:
            thread.join()
        self.port.close()
        if self.tun >= 0:
            os.close(self.tun)

    # Sending

    def write(self, data: bytes) -> None:
        """Queue raw octets for the line.

        :param data: octets
        """
        self.queue.put(data)

    def _feed(self) -> None:
        """Write the queue to the port at the rate of the line."""
        fd = self.port.fileno()
        free = time.monotonic()
        while not self.stop.is_set():
            try:
                data = self.queue.get(timeout=0.05)
            except queue.Empty:
                continue
            while data and not self.cut and not self.stop.is_set():
                if not select.select([], [fd], [], 0.05)[1]:
                    continue
                size = os.write(fd, data[:BURST])
                data = data[size:]
                free = max(free, time.monotonic()) + size / LINE_RATE
                time.sleep(max(0.0, free - time.monotonic()))

    def send(
        self, proto: int, code: int, ident: int, data: bytes = b""
    ) -> None:
        """Send a control packet.

        :param proto: Protocol field
        :param code: Code field
        :param ident: Identifier field
        :param data: Data field
        """
        self.write(encode(proto, packet(code, ident, data)))

    # Receiving

    def _drain(self) -> None:
        """Receive frames and run the restart timers."""
        while not self.stop.is_set():
            data = self.port.read(max(1, self.port.in_waiting))
            with self.lock:
                if self.cut:
                    self.chunk.clear()
                    continue
                self.wire += data
                for byte in data:
                    if byte != FLAG:
                        self.chunk.append(byte)
                    elif self.chunk:
                        self._frame(bytes(self.chunk))
                        self.chunk.clear()
                if self.running:
                    self._timers()
                self.lock.notify_all()

    def _frame(self, raw: bytes) -> None:
        """Handle the octets between two flags.

        :param raw: octets
        """
        frame = decode(raw, self.accm)
        if not frame:
            return
        self.frames.append(frame)
        if self.running:
            self._negotiate(frame)

    def wait(
        self, match: Callable[[Frame], bool], timeout: float = 10.0
    ) -> Optional[Frame]:
        """Return the next frame that matches.

        Frames up to the returned one are not looked at again.

        :param match: predicate
        :param timeout: seconds
        :return: frame, None on timeout
        """
        end = time.monotonic() + timeout
        with self.lock:
            pos = self.pos
            while True:
                while pos < len(self.frames):
                    pos += 1
                    if match(self.frames[pos - 1]):
                        self.pos = pos
                        return self.frames[pos - 1]
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self.lock.wait(left)

    def expect(self, proto: int, *codes: int, timeout: float = 10.0) -> Frame:
        """Return the next packet of a protocol with one of ``codes``.

        :param proto: Protocol field
        :param codes: accepted Code fields
        :param timeout: seconds
        :return: frame
        """
        start = self.pos
        got = self.wait(
            lambda f: f.proto == proto and f.code in codes, timeout
        )
        assert got, (
            f"no {proto:#06x} packet with code {codes}, got "
            f"{[(hex(f.proto), f.info[:32].hex()) for f in self.seen(start)]}"
        )
        return got

    def text(self, want: bytes, start: int = 0, timeout: float = 15.0) -> int:
        """Wait for octets outside of the framing, e.g. of a chat script.

        :param want: octets
        :param start: position on the line to search from
        :param timeout: seconds
        :return: position after them, -1 on timeout
        """
        with self.lock:
            self.lock.wait_for(
                lambda: self.wire.find(want, start) >= 0, timeout
            )
            pos = self.wire.find(want, start)
            return pos + len(want) if pos >= 0 else -1

    def seen(self, start: int = 0) -> List[Frame]:
        """Return the frames received since an index.

        :param start: index into the frames received so far
        :return: frames
        """
        with self.lock:
            return self.frames[start:]

    def mark(self) -> int:
        """Skip the frames received so far.

        :return: their number
        """
        with self.lock:
            self.pos = len(self.frames)
            return self.pos

    # Negotiating

    def start(
        self,
        lcp: bytes = b"",
        credentials: Optional[Tuple[bytes, bytes]] = None,
    ) -> None:
        """Negotiate by itself from now on.

        :param lcp: Options field of our LCP Configure-Request
        :param credentials: Peer-ID and Password to ask for with PAP
        """
        if credentials:
            lcp += option(OPT_AUTH, struct.pack(">H", PAP))
        with self.lock:
            self.credentials = credentials
            self.lcp.wanted = lcp
            self._down()
            self.running = True
            if self.frames and self.frames[-1].proto == LCP:
                self._negotiate(self.frames[-1])
        self.tun = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
        name = TUN_DEV.encode()
        fcntl.ioctl(
            self.tun,
            TUNSETIFF,
            struct.pack("16sH22x", name, IFF_TUN | IFF_NO_PI),
        )
        self.threads.append(threading.Thread(target=self._pump, daemon=True))
        self.threads[-1].start()

    def restart(self) -> None:
        """Lose all state and ask for a new link, like a restarted peer."""
        with self.lock:
            self._down()
            self._request(self.lcp)

    def restore(self) -> None:
        """Come back without any state and wait for the node."""
        with self.lock:
            self._down()
            self.cut = False
            self.running = True
            if self.frames and self.frames[-1].proto == LCP:
                self._negotiate(self.frames[-1])

    def terminate(self, ident: int) -> None:
        """Close the link.

        :param ident: Identifier of the Terminate-Request
        """
        with self.lock:
            self._down()
            self.send(LCP, TERM_REQ, ident)

    def wait_open(self, timeout: float = 40.0) -> bool:
        """Wait until IPCP is opened.

        :param timeout: seconds
        :return: True if it is
        """
        with self.lock:
            return self.lock.wait_for(lambda: self.ipcp.opened, timeout)

    def _down(self) -> None:
        """Return to the Link Establishment phase."""
        self.lcp.reset()
        self.ipcp.reset()
        self.authorized = False
        self.accm = ACCM_ALL
        self.escaped = is_control

    def _request(self, layer: _Layer) -> None:
        """Send a Configure-Request.

        :param layer: LCP or IPCP
        """
        layer.ident = (layer.ident + 1) & 0xFF
        layer.sent = time.monotonic()
        self.send(layer.proto, CONF_REQ, layer.ident, layer.request)

    def _timers(self) -> None:
        """Repeat an unanswered Configure-Request."""
        for layer in (self.lcp, self.ipcp):
            late = time.monotonic() - layer.sent > RESTART
            if layer.sent and late and not layer.acked:
                self._request(layer)

    def _negotiate(self, frame: Frame) -> None:
        """Answer one frame.

        :param frame: received frame
        """
        ready = self.lcp.opened and (self.authorized or not self.credentials)
        if frame.proto == LCP:
            self._link(frame)
        elif frame.proto == PAP and self.lcp.opened:
            self._authenticate(frame)
        elif frame.proto == IPCP and ready:
            self._configure(self.ipcp, frame)
        elif frame.proto == IPV4 and self.ipcp.opened and self.tun >= 0:
            try:
                os.write(self.tun, frame.info)
            except OSError:
                pass  # not an IP datagram; the traffic tests notice

    def _link(self, frame: Frame) -> None:
        """Handle an LCP packet.

        :param frame: received frame
        """
        if frame.code == TERM_REQ:
            self._down()
            self.send(LCP, TERM_ACK, frame.ident, frame.data)
        elif frame.code == ECHO_REQ and self.lcp.opened:
            self.send(LCP, ECHO_REP, frame.ident, bytes(4) + frame.data[4:])
        elif frame.code <= CONF_REJ:
            if frame.code == CONF_REQ and self.lcp.opened:
                self._down()
            before = self.lcp.opened
            self._configure(self.lcp, frame)
            if self.lcp.opened and not before:
                self._opened()

    def _opened(self) -> None:
        """Enter the next phase once LCP is opened."""
        for kind, data in options(self.lcp.request):
            if kind == OPT_ACCM:
                self.accm = struct.unpack(">I", data)[0]
        if not self.credentials:
            self._request(self.ipcp)

    def _configure(self, layer: _Layer, frame: Frame) -> None:
        """Handle a Configure packet.

        :param layer: LCP or IPCP
        :param frame: received frame
        """
        if frame.code == CONF_REQ:
            if not layer.sent:
                self._request(layer)
            code, data = self._judge(layer, frame.data)
            layer.acking = code == CONF_ACK
            self.send(layer.proto, code, frame.ident, data)
        elif frame.ident != layer.ident or layer.acked:
            return
        elif frame.code == CONF_ACK:
            layer.acked = frame.data == layer.request
        elif frame.code == CONF_REJ:
            refused = [kind for kind, _ in options(frame.data)]
            layer.request = b"".join(
                option(kind, data)
                for kind, data in options(layer.request)
                if kind not in refused
            )
            self._request(layer)
        elif frame.code == CONF_NAK:
            better = dict(options(frame.data))
            layer.request = b"".join(
                option(kind, better.get(kind, data))
                for kind, data in options(layer.request)
            )
            self._request(layer)

    def _judge(self, layer: _Layer, data: bytes) -> Tuple[int, bytes]:
        """Choose the reply to a Configure-Request.

        :param layer: LCP or IPCP
        :param data: Options field
        :return: code and Options field of the reply
        """
        known = {
            LCP: (OPT_MRU, OPT_ACCM, OPT_MAGIC, OPT_PFC, OPT_ACFC),
            IPCP: (OPT_ADDRESS,),
        }[layer.proto]
        unknown = [o for o in options(data) if o[0] not in known]
        if unknown:
            return CONF_REJ, b"".join(option(k, d) for k, d in unknown)
        address = socket.inet_aton(NODE_ADDR)
        if layer is self.ipcp and data != option(OPT_ADDRESS, address):
            return CONF_NAK, option(OPT_ADDRESS, address)
        return CONF_ACK, data

    def _authenticate(self, frame: Frame) -> None:
        """Handle a PAP packet.

        :param frame: received frame
        """
        if frame.code != AUTH_REQ or not self.credentials:
            return
        name, password = self.credentials
        want = bytes([len(name)]) + name + bytes([len(password)]) + password
        good = frame.data == want
        code = AUTH_ACK if good else AUTH_NAK
        self.send(PAP, code, frame.ident, b"\x05hello")
        if good and not self.authorized:
            self.authorized = True
            self._request(self.ipcp)

    def _pump(self) -> None:
        """Send the datagrams the host routes to the TUN interface."""
        while not self.stop.is_set():
            if not select.select([self.tun], [], [], 0.05)[0]:
                continue
            data = os.read(self.tun, 2048)
            with self.lock:
                if data[0] >> 4 == 4 and self.ipcp.opened:
                    line = encode(IPV4, data, self.escaped)
                    self.write(self.filter(line))
